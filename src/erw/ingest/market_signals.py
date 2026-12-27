"""Market signals from free official sources: who is buying and selling the company's shares.

* **Insider transactions**: Form 4 filings on SEC EDGAR (the issuer's own filing list), open-market
  purchases and sales over the last 180 days. Grants, option exercises, tax withholding and gifts are not
  buying or selling decisions and are left out.
* **Institutional ownership**: the SEC's quarterly Form 13F data sets (every manager's reported holdings),
  the last two quarters compared for the managers that filed in both.
* **Short interest**: FINRA's consolidated short interest file (twice a month, no key).

Each function returns one :class:`Signal` with the reading, its date and its source. A source that cannot
be read raises (``SecError`` / ``SourceError``); a source that was read and holds nothing usable for the
company raises :class:`NoData` with the reason. Nothing here guesses: a Form 4 about another issuer, a
FINRA row for another symbol and a 13F issuer name that fits more than one security are all refused.
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from erw.ingest.sec import SecError, filing_url, pad_cik
from erw.ingest.sources.base import Http, SourceError, core_name, same_company

FORM4_DAYS = 180
FORM4_MAX = 80  # filings read per company; more than this in the window is said in the reading
SEC_13F_PAGE = "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets"
FINRA_URL = "https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest"
FINRA_PAGE = "https://www.finra.org/finra-data/browse-catalog/equity-short-interest/data"


class NoData(RuntimeError):
    """The source was read and has nothing usable for this company; the message says why."""


@dataclass
class Signal:
    key: str  # insider_transactions | institutional_ownership | short_interest
    name: str
    reading: str  # one sentence, with the date it is as of
    as_of: str
    source: str
    url: str
    value: float | None = None  # the headline figure (net insider buying in USD, shares held, shares short)
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _usd(v: float) -> str:
    v = abs(v)
    if v >= 1e9:
        return f"${v / 1e9:,.1f} billion"
    if v >= 1e6:
        return f"${v / 1e6:,.1f} million"
    return f"${v:,.0f}"


def _shares(v: float) -> str:
    v = abs(v)
    return f"{v / 1e6:,.1f} million" if v >= 1e6 else f"{v:,.0f}"


def _people(n: int) -> str:
    return "1 insider" if n == 1 else f"{n} insiders"


# ------------------------------------------------------------------ insider transactions (Form 4)
def _text(node: ElementTree.Element | None, path: str) -> str:
    found = node.find(path) if node is not None else None
    return (found.text or "").strip() if found is not None else ""


def parse_form4(xml: str, cik: str) -> list[dict[str, Any]]:
    """The open-market purchases (code P) and sales (code S) of the issuer's shares in one Form 4, each
    marked as an officer's or director's (``insider``) or a large holder's.
    Raises ``NoData`` when the form is about another issuer."""
    try:
        root = ElementTree.fromstring(xml)  # noqa: S314 - SEC's own ownership XML
    except ElementTree.ParseError as exc:
        raise SourceError(f"Form 4 is not readable XML: {exc}") from exc
    issuer = _text(root, "issuer/issuerCik")
    if not issuer or pad_cik(issuer) != pad_cik(cik):
        raise NoData(f"Form 4 is about another issuer (CIK {issuer or 'missing'})")
    owners = [_text(o, "reportingOwnerId/rptOwnerName") for o in root.findall("reportingOwner")]
    owner = " / ".join(o for o in owners if o) or "unnamed"
    plan = _text(root, "aff10b5One").lower() in ("1", "true")
    yes = ("1", "true")
    # an officer or director of the company; otherwise a holder of more than 10% (or another filer)
    insider = any(
        _text(o, f"reportingOwnerRelationship/{role}").lower() in yes
        for o in root.findall("reportingOwner")
        for role in ("isDirector", "isOfficer")
    )
    out = []
    for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = _text(t, "transactionCoding/transactionCode")
        if code not in ("P", "S"):
            continue
        try:
            shares = float(_text(t, "transactionAmounts/transactionShares/value"))
        except ValueError:
            continue
        try:
            price: float | None = float(_text(t, "transactionAmounts/transactionPricePerShare/value"))
        except ValueError:
            price = None
        out.append(
            {
                "owner": owner,
                "code": code,
                "date": _text(t, "transactionDate/value"),
                "shares": shares,
                "price": price,
                "plan": plan,
                "insider": insider,
            }
        )
    return out


def _form4_xml(client: Any, cik: str, accession: str, document: str) -> str:
    path = Path(client.cache_dir) / "sec" / "form4" / f"{accession}.xml"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    text = bytes(client.fetch_raw(filing_url(cik, accession, document.split("/")[-1]))).decode(
        "utf-8", "replace"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text


def insider_transactions(
    cik: str, client: Any, today: date | None = None, days: int = FORM4_DAYS, max_filings: int = FORM4_MAX
) -> Signal:
    """Open-market insider buying and selling from the Form 4s filed in the last ``days`` days."""
    today = today or date.today()
    start = (today - timedelta(days=days)).isoformat()
    recent = (client.submissions(cik).get("filings") or {}).get("recent") or {}
    forms = list(recent.get("form") or [])
    filed = list(recent.get("filingDate") or [])
    rows = [
        (filed[i], recent["accessionNumber"][i], recent["primaryDocument"][i])
        for i in range(len(forms))
        if forms[i] == "4" and filed[i] >= start
    ]
    rows.sort(reverse=True)
    url = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={pad_cik(cik)}&type=4&owner=only&count=40"
    source = "SEC EDGAR Form 4 filings"
    if forms and filed and min(filed) > start and len(forms) >= 1000:
        # EDGAR's recent list holds 1,000 filings; when they do not reach back over the window, the
        # count of Form 4s in it would be short
        raise NoData(f"EDGAR's recent filing list does not reach back {days} days for this company")
    read = rows[:max_filings]
    trades: list[dict[str, Any]] = []
    other_issuer = 0
    for _, accession, document in read:
        try:
            trades += parse_form4(_form4_xml(client, cik, accession, document), cik)
        except NoData:
            other_issuer += 1

    def total(ts: list[dict[str, Any]]) -> float:
        return sum(t["shares"] * t["price"] for t in ts if t["price"])

    def side(who: bool, code: str) -> list[dict[str, Any]]:
        return [t for t in trades if t["insider"] is who and t["code"] == code]

    def phrase(ts_sold: list[dict[str, Any]], ts_bought: list[dict[str, Any]], one: str, many: str) -> str:
        def count(ts: list[dict[str, Any]]) -> str:
            n = len({t["owner"] for t in ts})
            return f"1 {one}" if n == 1 else f"{n} {many}"

        parts = []
        if ts_sold:
            s = f"sold {_usd(total(ts_sold))} of shares in the open market ({count(ts_sold)}"
            under_plan = total([t for t in ts_sold if t["plan"]])
            if under_plan:
                s += f"; {_usd(under_plan)} under 10b5-1 trading plans"
            parts.append(s + ")")
        if ts_bought:
            parts.append(f"bought {_usd(total(ts_bought))} ({count(ts_bought)})")
        else:
            parts.append("made no open-market purchase")
        return " and ".join(parts)

    buys, sells = side(True, "P"), side(True, "S")
    holder_buys, holder_sells = side(False, "P"), side(False, "S")
    bought, sold = total(buys), total(sells)
    planned = total([t for t in sells if t["plan"]])
    unpriced = sum(1 for t in trades if not t["price"])
    window = f"In the {days} days to {today.isoformat()}"
    if not rows:
        reading = f"{window}, no Form 4 was filed for the company's shares"
    elif not trades:
        reading = (
            f"{window}, officers, directors and holders of more than 10% made no open-market purchase or "
            f"sale ({len(read)} Form 4 filings: grants, option exercises, tax withholding or gifts only)"
        )
    else:
        reading = f"{window}, officers and directors "
        reading += (
            phrase(sells, buys, "person", "people")
            if buys or sells
            else "made no open-market purchase or sale"
        )
        if holder_buys or holder_sells:
            reading += "; holders of more than 10% " + phrase(holder_sells, holder_buys, "holder", "holders")
        reading += f"; from {len(read)} Form 4 filings, grants, option exercises and tax withholding left out"
    if len(rows) > len(read):
        reading += f" (the most recent {len(read)} of {len(rows)} filings read)"
    if unpriced:
        reading += f" ({unpriced} transaction(s) without a price not counted in the dollar figures)"
    return Signal(
        key="insider_transactions",
        name="Insider transactions",
        reading=reading + ".",
        as_of=today.isoformat(),
        source=source,
        url=url,
        value=bought - sold,
        detail={
            "days": days,
            "filings": len(rows),
            "filings_read": len(read),
            "bought_usd": bought,
            "sold_usd": sold,
            "sold_under_plans_usd": planned,
            "buyers": sorted({t["owner"] for t in buys}),
            "sellers": sorted({t["owner"] for t in sells}),
            "holders_bought_usd": total(holder_buys),
            "holders_sold_usd": total(holder_sells),
            "large_holders": sorted({t["owner"] for t in holder_buys + holder_sells}),
            "other_issuer_forms": other_issuer,
        },
    )


# ------------------------------------------------------------------ short interest (FINRA)
def short_interest(
    ticker: str, http: Http, today: date | None = None, shares_outstanding: float | None = None
) -> Signal:
    """The latest FINRA short interest for the symbol, against the report before and a year earlier."""
    today = today or date.today()
    symbol = ticker.strip().upper()
    if not symbol:
        raise NoData("no ticker to look up short interest with")
    body = json.dumps(
        {
            "limit": 100,
            "compareFilters": [{"compareType": "EQUAL", "fieldName": "symbolCode", "fieldValue": symbol}],
            "dateRangeFilters": [
                {
                    "fieldName": "settlementDate",
                    "startDate": (today - timedelta(days=430)).isoformat(),
                    "endDate": today.isoformat(),
                }
            ],
        }
    ).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    raw = http.get(FINRA_URL, provider="finra", max_age_s=12 * 3600, data=body, headers=headers)
    try:
        rows = json.loads(raw or b"[]")
    except ValueError as exc:
        http.forget(FINRA_URL, provider="finra", data=body)
        raise SourceError(f"FINRA short interest: the answer is not JSON ({exc})") from exc
    if not isinstance(rows, list):
        http.forget(FINRA_URL, provider="finra", data=body)
        raise SourceError(f"FINRA short interest: unexpected answer ({str(rows)[:120]})")
    rows = [
        r
        for r in rows
        if isinstance(r, dict)
        and str(r.get("symbolCode") or "").upper() == symbol
        and r.get("settlementDate")
        and isinstance(r.get("currentShortPositionQuantity"), (int, float))
    ]
    if not rows:
        raise NoData(f"FINRA lists no short interest for {symbol} in the last 14 months")
    rows.sort(key=lambda r: str(r["settlementDate"]))
    last = rows[-1]
    when = str(last["settlementDate"])
    if (today - date.fromisoformat(when)).days > 75:
        raise NoData(f"FINRA's latest short interest for {symbol} is from {when}: too old to show as current")
    short = float(last["currentShortPositionQuantity"])
    reading = f"{_shares(short)} shares sold short at the {when} settlement"
    share = None
    if shares_outstanding and shares_outstanding > 0:
        share = short / shares_outstanding
        reading += f" ({share:.1%} of shares outstanding)"
    cover = last.get("daysToCoverQuantity")
    if isinstance(cover, (int, float)) and cover > 0:
        reading += f", {cover:.1f} days of average volume to cover"
    changes = []
    prev = rows[-2] if len(rows) > 1 else None
    if prev and prev["currentShortPositionQuantity"]:
        ch = short / float(prev["currentShortPositionQuantity"]) - 1
        changes.append(f"{ch:+.1%} on the report before ({prev['settlementDate']})")
    target = date.fromisoformat(when) - timedelta(days=365)
    year = min(rows, key=lambda r: abs((date.fromisoformat(str(r["settlementDate"])) - target).days))
    year_change = None
    if (
        abs((date.fromisoformat(str(year["settlementDate"])) - target).days) <= 20
        and year["currentShortPositionQuantity"]
    ):
        year_change = short / float(year["currentShortPositionQuantity"]) - 1
        changes.append(f"{year_change:+.1%} on a year earlier")
    if changes:
        reading += "; " + " and ".join(changes)
    return Signal(
        key="short_interest",
        name="Short interest",
        reading=reading + ".",
        as_of=when,
        source=f"FINRA consolidated short interest ({symbol}, {last.get('issueName') or 'no issue name'})",
        url=FINRA_PAGE,
        value=short,
        detail={
            "shares_short": short,
            "share_of_outstanding": share,
            "days_to_cover": cover,
            "change_1y": year_change,
            "issue_name": last.get("issueName"),
        },
    )


# ------------------------------------------------------------------ institutional ownership (13F)
Download = Callable[[str, Path], None]
_MONTHS = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}
_BUILDING: set[str] = set()
_BUILD_LOCK = threading.Lock()


def _iso(d: str) -> str:
    """ "30-SEP-2026" -> "2026-09-30"."""
    m = re.fullmatch(r"(\d{2})-([A-Z]{3})-(\d{4})", d.strip().upper())
    return f"{m.group(3)}-{_MONTHS[m.group(2)]:02d}-{m.group(1)}" if m and m.group(2) in _MONTHS else ""


def sec_download(client: Any) -> Download:
    """Stream a large SEC file to disk (a 13F data set is about 100 MB: never held in memory)."""

    def download(url: str, dest: Path) -> None:
        req = urllib.request.Request(url, headers={"User-Agent": client.user_agent})  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=60) as resp, dest.open("wb") as f:  # noqa: S310
                shutil.copyfileobj(resp, f, 1 << 20)
        except urllib.error.HTTPError as exc:
            raise SecError(f"SEC returned HTTP {exc.code} for {url}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SecError(f"Could not download {url}: {exc}") from exc

    return download


def data_sets(client: Any, max_age_s: float = 86400) -> list[str]:
    """The URLs of the SEC's Form 13F data sets, newest first (the list is kept for a day)."""
    path = Path(client.cache_dir) / "sec" / "13f" / "index.json"
    if path.is_file() and time.time() - path.stat().st_mtime < max_age_s:
        return list(json.loads(path.read_text(encoding="utf-8")))
    page = bytes(client.fetch_raw(SEC_13F_PAGE)).decode("utf-8", "replace")
    urls = []
    for href in re.findall(r'href="([^"]+form13f\.zip)"', page):
        url = href if href.startswith("http") else "https://www.sec.gov" + href
        if url not in urls:
            urls.append(url)
    if len(urls) < 2:
        raise SecError(
            f"The SEC's Form 13F data sets page lists {len(urls)} data set(s): cannot compare quarters"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(urls), encoding="utf-8")
    return urls


def _rows(z: zipfile.ZipFile, name: str) -> Any:
    member = next((n for n in z.namelist() if n.upper().endswith(name)), None)
    if member is None:
        raise SecError(f"The 13F data set has no {name}")
    f = io.TextIOWrapper(z.open(member), encoding="utf-8", errors="replace", newline="")
    return csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE)


def build_index(zip_path: Path, db_path: Path) -> None:
    """One data set as a small SQLite index: shares per security and manager for the quarter most of its
    filings report, original 13F-HR filings only (amendments are left out)."""
    part = db_path.with_suffix(".part")
    part.unlink(missing_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        subs = [r for r in _rows(z, "SUBMISSION.TSV") if r.get("SUBMISSIONTYPE") == "13F-HR"]
        counts: dict[str, int] = {}
        for r in subs:
            counts[r["PERIODOFREPORT"]] = counts.get(r["PERIODOFREPORT"], 0) + 1
        if not counts:
            raise SecError(f"{zip_path.name} holds no 13F-HR filing")
        period = max(counts, key=lambda p: counts[p])
        latest: dict[str, tuple[str, str]] = {}  # manager CIK -> (filing date, accession)
        for r in subs:
            if r["PERIODOFREPORT"] == period and r["CIK"].strip().isdigit():
                key = (_iso(r["FILING_DATE"]), r["ACCESSION_NUMBER"])
                if key > latest.get(r["CIK"], ("", "")):
                    latest[r["CIK"]] = key
        accession = {acc: int(cik) for cik, (_, acc) in latest.items()}
        names = {
            accession[r["ACCESSION_NUMBER"]]: r.get("FILINGMANAGER_NAME") or ""
            for r in _rows(z, "COVERPAGE.TSV")
            if r["ACCESSION_NUMBER"] in accession
        }
        db = sqlite3.connect(part)
        try:
            db.executescript(
                "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;"
                "CREATE TABLE raw(cusip TEXT, cik INTEGER, shares INTEGER, value INTEGER, name TEXT);"
                "CREATE TABLE managers(cik INTEGER PRIMARY KEY, name TEXT);"
                "CREATE TABLE holdings(cusip TEXT, cik INTEGER, shares INTEGER, value INTEGER, "
                "PRIMARY KEY (cusip, cik)) "
                "WITHOUT ROWID;"
                "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);"
            )
            db.executemany(
                "INSERT INTO managers VALUES (?, ?)", [(int(c), names.get(int(c), "")) for c in latest]
            )
            db.execute("INSERT INTO meta VALUES ('period', ?)", (_iso(period),))
            batch: list[tuple[str, int, int, int, str]] = []
            for r in _rows(z, "INFOTABLE.TSV"):
                cik = accession.get(r["ACCESSION_NUMBER"])
                if cik is None or r.get("SSHPRNAMTTYPE") != "SH" or (r.get("PUTCALL") or "").strip():
                    continue
                try:
                    shares = int(float(r["SSHPRNAMT"]))
                except (TypeError, ValueError):
                    continue
                try:
                    value = int(float(r.get("VALUE") or 0))
                except ValueError:
                    value = 0
                batch.append((r["CUSIP"].strip().upper(), cik, shares, value, r.get("NAMEOFISSUER") or ""))
                if len(batch) >= 50000:
                    db.executemany("INSERT INTO raw VALUES (?, ?, ?, ?, ?)", batch)
                    batch = []
            db.executemany("INSERT INTO raw VALUES (?, ?, ?, ?, ?)", batch)
            db.executescript(
                "INSERT INTO holdings SELECT cusip, cik, SUM(shares), SUM(value) FROM raw "
                "GROUP BY cusip, cik;"
                "CREATE TABLE issuers AS SELECT cusip, UPPER(name) AS name, COUNT(*) AS n FROM raw "
                "GROUP BY cusip, UPPER(name);"
                "CREATE INDEX issuers_name ON issuers(name);"
                "DROP TABLE raw;"
            )
            db.commit()
            db.execute("VACUUM")
        finally:
            db.close()
    part.replace(db_path)


def _index_path(client: Any, url: str) -> Path:
    return Path(client.cache_dir) / "sec" / "13f" / (url.rsplit("/", 1)[-1].removesuffix(".zip") + ".sqlite")


def _prepare(client: Any, urls: list[str], download: Download) -> None:
    for url in urls:
        db_path = _index_path(client, url)
        if db_path.is_file():
            continue
        db_path.parent.mkdir(parents=True, exist_ok=True)
        zip_path = db_path.with_suffix(".zip")
        try:
            download(url, zip_path)
            build_index(zip_path, db_path)
        finally:
            zip_path.unlink(missing_ok=True)


def prepare_in_background(client: Any, urls: list[str], download: Download) -> bool:
    """Start building the missing indexes on a background thread; False when one is already running."""
    key = "|".join(urls)
    with _BUILD_LOCK:
        if key in _BUILDING:
            return False
        _BUILDING.add(key)

    def work() -> None:
        try:
            _prepare(client, urls, download)
        except Exception:  # noqa: BLE001, S110 - the next call finds no index, tries again and reports
            pass
        finally:
            with _BUILD_LOCK:
                _BUILDING.discard(key)

    threading.Thread(target=work, name="erw-13f-index", daemon=True).start()
    return True


def _issuer_cusip(db: sqlite3.Connection, company: str) -> str:
    """The CUSIP of the company's most widely held security, found by the issuer name the managers
    report. Refused when the name fits securities of more than one issuer."""
    core = core_name(company)
    first = core.split(" ")[0].upper() if core else ""
    if not first:
        raise NoData("no company name to find the 13F holdings with")
    found = db.execute("SELECT cusip, name, n FROM issuers WHERE name LIKE ?", (first + "%",)).fetchall()
    by_issuer: dict[str, int] = {}
    for cusip, name, n in found:
        if len(cusip) == 9 and same_company(name, core):
            by_issuer[cusip[:6]] = by_issuer.get(cusip[:6], 0) + n
    if not by_issuer:
        raise NoData(f"no 13F holding is reported under the name {company!r}")
    issuer = max(by_issuer, key=lambda k: by_issuer[k])
    if by_issuer[issuer] < 0.9 * sum(by_issuer.values()):
        raise NoData(
            f"the name {company!r} fits securities of more than one issuer in the 13F data "
            f"(CUSIP prefixes {', '.join(sorted(by_issuer))}): not matched"
        )
    row = db.execute(
        "SELECT cusip FROM holdings WHERE cusip LIKE ? GROUP BY cusip ORDER BY COUNT(*) DESC LIMIT 1",
        (issuer + "%",),
    ).fetchone()
    if row is None:
        raise NoData(f"no 13F share holding is reported for {company!r}")
    return str(row[0])


def _clean(rows: list[tuple[int, int, int]]) -> tuple[dict[int, int], set[int]]:
    """Holdings by manager, and the managers whose row cannot be right: the value they report per share
    is more than three times, or less than a third of, the median across all holders (shares and value
    swapped: one such filing moved a company's total by a third)."""
    prices = sorted(v / s for _, s, v in rows if s > 0 and v > 0)
    if not prices:
        return {k: s for k, s, _ in rows}, set()
    median = prices[len(prices) // 2]
    odd = set()
    for k, s, v in rows:
        # a value per share a thousand times too small is the old reporting unit (thousands of dollars):
        # the share count is still right
        if v > 0 and not (median / 3 <= v / s <= median * 3 or median / 3000 <= v / s <= median / 333):
            odd.add(k)
        elif v <= 0 and s * median >= 10000:
            odd.add(k)
    return {k: s for k, s, _ in rows}, odd


def institutional_ownership(
    company: str,
    client: Any,
    download: Download | None = None,
    background: bool = False,
    min_holders: int = 5,
) -> Signal:
    """Shares held by 13F filers at the latest quarter end against the quarter before, for the managers
    that filed in both. The first call for a new quarter builds an index from the SEC's data set (about
    100 MB each); with ``background`` that happens on a thread and this call raises ``NoData`` meanwhile."""
    urls = data_sets(client)[:2]
    download = download or sec_download(client)
    if any(not _index_path(client, u).is_file() for u in urls):
        if background:
            prepare_in_background(client, urls, download)
            raise NoData(
                "the SEC's Form 13F data sets for the last two quarters are being downloaded and indexed "
                "(once per quarter, a few minutes); run the agent again then"
            )
        _prepare(client, urls, download)
    new = sqlite3.connect(_index_path(client, urls[0]))
    old = sqlite3.connect(_index_path(client, urls[1]))
    try:
        period = str(new.execute("SELECT value FROM meta WHERE key='period'").fetchone()[0])
        before = str(old.execute("SELECT value FROM meta WHERE key='period'").fetchone()[0])
        if not before < period:
            raise NoData(
                f"the two latest 13F data sets do not cover consecutive quarters ({before}, {period})"
            )
        cusip = _issuer_cusip(new, company)
        query = "SELECT cik, shares, value FROM holdings WHERE cusip = ? AND shares > 0"
        now, odd_now = _clean(new.execute(query, (cusip,)).fetchall())
        then, odd_then = _clean(old.execute(query, (cusip,)).fetchall())
        odd = odd_now | odd_then  # left out of both quarters, so the change is like for like
        now = {k: v for k, v in now.items() if k not in odd}
        then = {k: v for k, v in then.items() if k not in odd}
        if len(now) < min_holders:
            raise NoData(f"only {len(now)} 13F filer(s) report holding CUSIP {cusip}: too few to read")
        filed_now = {r[0] for r in new.execute("SELECT cik FROM managers")}
        filed_then = {r[0] for r in old.execute("SELECT cik FROM managers")}
        both = filed_now & filed_then
        names = dict(new.execute("SELECT cik, name FROM managers").fetchall())
    finally:
        new.close()
        old.close()
    total = float(sum(now.values()))
    like_now = float(sum(v for k, v in now.items() if k in both))
    like_then = float(sum(v for k, v in then.items() if k in both))
    moves = {k: now.get(k, 0) - then.get(k, 0) for k in both if k in now or k in then}
    opened = sum(1 for k in both if k in now and k not in then)
    closed = sum(1 for k in both if k in then and k not in now)
    added = sum(1 for k, v in moves.items() if v > 0) - opened
    cut = sum(1 for k, v in moves.items() if v < 0) - closed
    reading = f"{len(now):,} 13F filers held {_shares(total)} shares at {period}"
    left_out = (
        f", and {len(odd)} filer(s) whose reported value does not fit the share price the others report"
        if odd
        else ""
    )
    change = None
    # a security few filers held the quarter before has a new CUSIP (a reorganisation, a new listing): the
    # earlier holdings sit under another number, so the two quarters cannot be compared
    comparable = len(then) >= 0.5 * len(now)
    if not comparable:
        moves, opened, added, cut, closed = {}, 0, 0, 0, 0
        reading += (
            f"; no comparison with {before}: only {len(then):,} filers reported this CUSIP then (a new "
            "CUSIP or listing)"
        )
    elif like_then > 0:
        change = like_now / like_then - 1
        reading += (
            f"; the managers that filed for both quarters hold {change:+.1%} against {before} "
            f"({opened} opened a position, {added} added, {cut} reduced, {closed} sold out)"
        )

    def top(sign: int) -> str:
        ranked = sorted(moves.items(), key=lambda kv: -sign * kv[1])[:3]
        return ", ".join(
            f"{(names.get(k) or f'CIK {k}').title()} ({v / 1e6:+,.1f} million)"
            for k, v in ranked
            if sign * v > 0
        )

    if top(1):
        reading += f". Largest increases: {top(1)}"
    if top(-1):
        reading += f". Largest cuts: {top(-1)}"
    return Signal(
        key="institutional_ownership",
        name="Institutional ownership (13F)",
        reading=reading + ". Original 13F-HR filings only; options and amendments left out" + left_out + ".",
        as_of=period,
        source=f"SEC Form 13F data sets, CUSIP {cusip} ({', '.join(u.rsplit('/', 1)[-1] for u in urls)})",
        url=SEC_13F_PAGE,
        value=total,
        detail={
            "cusip": cusip,
            "period": period,
            "previous_period": before,
            "holders": len(now),
            "shares": total,
            "like_for_like_change": change,
            "opened": opened,
            "added": added,
            "reduced": cut,
            "sold_out": closed,
            "filers_left_out": len(odd),
            "comparable": comparable,
        },
    )
