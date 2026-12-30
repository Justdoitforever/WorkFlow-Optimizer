"""Peers the analyst adds in Stage 2: who the company is, and its financial data.

Two jobs, both from free SEC EDGAR data through the shared ``SecClient`` (rate-limited, cached, declared
User-Agent from ``ERW_SEC_USER_AGENT``):

1. ``lookup(query)``: recognise a ticker or a company name the analyst typed.

   * **data**: a company that files annual reports with the SEC (10-K, or 20-F / 40-F for a foreign
     company). Its financials can be loaded.
   * **no_data**: a company we can identify but that files no financial statements with the SEC: a
     private company or one listed only abroad (from the name table ``company_aliases.json``), or an SEC
     registrant with no annual report (a foreign company whose US shares are over-the-counter ADRs).
   * **unrecognized**: nothing matched. Close matches are offered; the name can still be kept as typed.

   Names resolve against SEC's ``company_tickers.json`` (every share class is a row; the company is its
   CIK), then the name table, then EDGAR's company search (which also knows registrants with no ticker).

2. ``ensure(peers)``: load each public peer's financials in the background (``peer_fundamentals`` over
   XBRL company facts, plus the last share price from the app's free price source when it is on), one
   company at a time, and keep the result per company under ``data/cache/peers/<CIK>.json``. Adding the
   same company to another run reads the file. ``state(peer)`` is what the peer's row shows meanwhile.

Nothing here writes to a run: the Stage 2 draft keeps only who the peer is. Stage 5 reads the same
per-company file (``comps_row_for``) when its agent builds the comps table.

Turn the background loading off with ``ERW_PEER_FETCH=0`` (the tests do).
"""

from __future__ import annotations

import difflib
import json
import os
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from erw.agents.stage2_peers import Company, TickerBook, _words, aliases, core_words
from erw.domain.stages.stage2_business import has_financials
from erw.ingest.peer_fundamentals import ANNUAL, fundamentals, with_trailing_multiples
from erw.ingest.sec import SecClient, SecError, default_client, pad_cik
from erw.services.bounded import Bounded

DATA, NO_DATA, UNRECOGNIZED, AMBIGUOUS = "data", "no_data", "unrecognized", "ambiguous"
NOT_IN_COMPS = "Kept as a named competitor; not used in valuation comps."
FRESH_SECONDS = 7 * 86400  # a company's file is reloaded in the background after a week
RETRY_SECONDS = 120  # a failed load is tried again after this long
RECORD_VERSION = 4  # raise when the figures kept in a company's file change: older files reload
MAX_OPTIONS = 5
TICKERISH = re.compile(r"[A-Za-z]{1,6}(?:[.\-][A-Za-z]{1,2})?")
OTC = {"OTC", "OTCBB", "PINK", "NONE", ""}


def enabled() -> bool:
    return os.environ.get("ERW_PEER_FETCH", "1").strip().lower() not in ("0", "false", "no", "off")


# ------------------------------------------------------------------ recognising a company
@dataclass(frozen=True)
class Lookup:
    query: str
    recognition: str  # data | no_data | unrecognized | ambiguous
    name: str = ""
    ticker: str = ""  # the SEC-listed ticker; kept on a no_data company only to say what it is
    cik: str = ""
    note: str = ""  # the message for the peer's row
    options: tuple[Company, ...] = ()  # close matches ("Did you mean ...?")

    @property
    def usable(self) -> bool:
        return self.recognition == DATA


_books: Bounded[str, tuple[float, TickerBook | None]] = Bounded(2)  # one per cache folder
_books_lock = threading.Lock()


def book(client: SecClient | None = None, max_age: float = 3600.0) -> TickerBook | None:
    """SEC's list of listed companies, indexed; kept in memory for an hour per cache folder."""
    client = client or _client()
    key = str(client.cache_dir)
    with _books_lock:
        got = _books.get(key)
        if got and time.time() - got[0] < max_age and got[1] is not None:
            return got[1]
    loaded = TickerBook.load(client)
    with _books_lock:
        _books[key] = (time.time(), loaded)
    return loaded


def _ticker_key(text: str) -> str:
    return text.strip().upper().replace(".", "-")  # SEC writes share classes "BRK-B"


def _match(q: str, bk: TickerBook | None) -> tuple[Company | None, list[Company]]:
    """(the company, other candidates). A ticker typed in capitals is a ticker; otherwise a name is
    tried first ("Ford" is Ford Motor, not the ticker FORD), then the ticker. Part of a name ("Ford",
    "Tencent") is never taken as the company by itself: the companies it starts are offered instead,
    because the one meant may be a different company, or not listed at all."""
    low = q.lower().replace("’", "'")
    tickerish = bool(TICKERISH.fullmatch(q))
    if bk is not None and tickerish and (q.isupper() or "." in q or "-" in q):
        hit = bk.by_ticker.get(_ticker_key(q))
        if hit:
            return hit, []
    alias = aliases().get(low)
    if alias:
        listed = bk.by_ticker.get(str(alias.get("ticker") or "").upper()) if bk else None
        if listed:
            return listed, []
        if not alias.get("ticker"):
            return Company("", str(alias["name"]), "", "alias"), []
    if bk is None:
        return None, []
    cw = core_words(q)
    key = " ".join(cw)
    if key and key in bk.by_core:
        return bk.by_core[key], []
    by_ticker = bk.by_ticker.get(_ticker_key(q)) if tickerish else None
    want = set(cw)
    # every listed company whose name has all the words typed, largest first (the list's own order)
    cands = [c for k, c in bk.by_core.items() if want <= set(k.split())][: MAX_OPTIONS + 1] if cw else []
    if by_ticker and (not cands or any(c.cik == by_ticker.cik for c in cands)):
        return by_ticker, [c for c in cands if c.cik != by_ticker.cik][:MAX_OPTIONS]
    if cands:
        return None, ([by_ticker] if by_ticker else []) + cands[:MAX_OPTIONS]
    return None, []


def close_matches(q: str, bk: TickerBook | None) -> list[Company]:
    """Companies whose name is nearly what was typed (a misspelling), largest first within each kind."""
    if bk is None:
        return []
    cw = core_words(q)
    key = " ".join(cw)
    out: list[Company] = []
    for k in difflib.get_close_matches(key, list(bk.by_core), n=MAX_OPTIONS, cutoff=0.8):
        out.append(bk.by_core[k])
    if cw:
        for first in difflib.get_close_matches(cw[0], list(bk.by_first), n=3, cutoff=0.8):
            out.append(bk.by_first[first][0])
    for k in difflib.get_close_matches(q.lower(), list(aliases()), n=2, cutoff=0.8):
        a = aliases()[k]
        listed = bk.by_ticker.get(str(a.get("ticker") or "").upper())
        out.append(listed or Company("", str(a["name"]), "", "alias"))
    seen: set[str] = set()
    uniq = []
    for c in out:
        k = c.cik or c.key
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    return uniq[:MAX_OPTIONS]


def _search(q: str, client: SecClient) -> tuple[Company | None, list[Company]]:
    """EDGAR's company search: finds registrants that have no ticker. A hit counts only when its name
    is the name typed (less "Inc", "Corp"); the rest are offered as close matches."""
    try:
        hits = client.search(q)[:8]
    except SecError:
        return None, []
    want = core_words(q)
    others = []
    for h in hits:
        comp = Company(h.ticker.upper(), h.name, h.cik, "search")
        if core_words(h.name) == want:
            return comp, []
        if want and set(want) <= set(_words(h.name)):
            others.append(comp)
    listed = [c for c in others if c.ticker]  # people and trusts share names with companies
    return None, (listed or others)[:MAX_OPTIONS]


def _profile(client: SecClient, cik: str) -> dict[str, Any] | None:
    """What the company's EDGAR record says: which annual report it files, where it is, old names."""
    try:
        sub = client.submissions(cik)
    except SecError:
        return None
    forms = [str(f) for f in ((sub.get("filings") or {}).get("recent") or {}).get("form") or []]
    annual = next((f for f in forms if f in ANNUAL), "")
    business = (sub.get("addresses") or {}).get("business") or {}
    country = str(business.get("stateOrCountryDescription") or "")
    # EDGAR's codes: a US state is two letters ("WA"); a foreign country has a digit ("2M" Germany)
    foreign = any(ch.isdigit() for ch in str(business.get("stateOrCountry") or ""))
    exchanges = [str(e or "").upper() for e in sub.get("exchanges") or []]
    return {
        "name": str(sub.get("name") or ""),
        "annual": annual.removesuffix("/A"),
        "tickers": [str(t).upper() for t in sub.get("tickers") or []],
        "exchange_listed": any(e not in OTC for e in exchanges),
        "otc": bool(exchanges) and all(e in OTC for e in exchanges),
        "country": country,
        "foreign": foreign or annual.startswith(("20-F", "40-F")),
        "former": [str(n.get("name") or "") for n in sub.get("formerNames") or [] if n.get("name")][:2],
    }


LEGAL_FORMS = {"inc", "corp", "co", "ltd", "plc", "llc", "lp", "new"}


def _title(name: str) -> str:
    """SEC writes many names in capitals ("MICROSOFT CORP"): show them in ordinary case. Short words
    stay as they are ("SAP SE"), since most are initials."""
    name = re.sub(r"\s*/[A-Z]*/?\s*$", "", name).strip()  # "TOYOTA MOTOR CORP/", "X CORP /NEW/"
    if not name.isupper():
        return name
    small = {"of", "and", "the", "for", "in", "de"}
    out = []
    for i, w in enumerate(name.split()):
        bare = w.strip(".,").lower()
        if bare in small and i:
            out.append(w.lower())
        elif len(bare) <= 3 and bare not in LEGAL_FORMS:
            out.append(w)
        else:
            out.append(w.capitalize())
    return " ".join(out)


display_name = _title


def lookup(query: str, client: SecClient | None = None) -> Lookup:
    """Recognise a ticker or company name. Raises ``ValueError`` on an empty query."""
    q = " ".join((query or "").split()).strip(" .,")
    if not q:
        raise ValueError("Enter a ticker or a company name.")
    client = client or _client()
    bk = book(client)
    comp, options = _match(q, bk)
    if comp is None and not options:
        comp, options = _search(q, client)
    if comp is None:
        options = options or close_matches(q, bk)
        if options:
            return Lookup(
                q,
                AMBIGUOUS,
                note=f"“{q}” is not one company's ticker or name on SEC's list of listed companies. "
                "Did you mean one of these?",
                options=tuple(options),
            )
        if bk is None:  # without the list, "not found" does not mean "not listed": say so
            return Lookup(
                q,
                UNRECOGNIZED,
                name=q,
                note=f"“{q}” could not be checked: SEC's list of listed companies could not be read "
                "just now, and EDGAR's company search found no match. Try again in a moment, or keep "
                "the name as typed.",
            )
        return Lookup(
            q,
            UNRECOGNIZED,
            name=q,
            note=f"Not recognized: “{q}” matches no company on SEC's list of listed companies or in "
            "EDGAR's company search, and nothing close to it. A private company, or one listed only "
            "outside the US, would not be there.",
        )
    typed = bk.by_ticker.get(_ticker_key(q)) if bk and TICKERISH.fullmatch(q) else None
    ticker = _ticker_key(q) if typed and typed.cik == comp.cik else comp.ticker  # keep the class typed
    return _classify(q, Company(ticker, comp.name, comp.cik, comp.how), tuple(options), client)


def pick(ticker: str, name: str, cik: str, client: SecClient | None = None) -> Lookup:
    """The analyst chose one of the close matches offered."""
    return _classify(name or ticker, Company(ticker.upper(), name, cik, "picked"), (), client or _client())


def _classify(q: str, comp: Company, options_t: tuple[Company, ...], client: SecClient) -> Lookup:
    """Whether a company we have identified has financial data with the SEC, and why not if not."""
    if not comp.cik:  # from the name table: known, and known not to be SEC-listed
        return Lookup(
            q,
            NO_DATA,
            name=comp.name,
            note=f"Recognized: {comp.name}, a private company or one not listed in the US (it is not on "
            f"SEC's list of listed companies), so it files no financial statements with the SEC and no "
            f"financial data is available. {NOT_IN_COMPS}",
        )
    cik = pad_cik(comp.cik)
    prof = _profile(client, cik)
    name = _title((prof or {}).get("name") or comp.name)
    ticker = comp.ticker
    if prof is None:
        if not comp.ticker:
            return Lookup(q, AMBIGUOUS, note=f"SEC EDGAR could not be reached to check “{q}”. Try again.")
        return Lookup(
            q,
            DATA,
            name,
            ticker,
            cik,
            f"Recognized: {name} ({ticker}) on SEC's list of listed companies. Its filings could not be "
            "checked just now; the data load will say what is there.",
            options_t,
        )
    if prof["annual"] and not ticker:
        return Lookup(
            q,
            NO_DATA,
            name,
            "",
            cik,
            f"Recognized: {name} (SEC CIK {int(cik)}). It files {prof['annual']} annual reports with the "
            "SEC but has no listed shares (no ticker), so there is no market price to build a multiple "
            f"from. {NOT_IN_COMPS}",
            options_t,
        )
    if prof["annual"] or (ticker and prof["exchange_listed"]):
        files = f"files {prof['annual']} annual reports" if prof["annual"] else "exchange-listed SEC filer"
        where = f", {prof['country']}" if prof["foreign"] and prof["country"] else ""
        parts = [f"Recognized: {name} ({ticker or 'no ticker'}{where}), {files} with the SEC."]
        if prof["annual"] in ("20-F", "40-F"):
            parts.append(
                "A foreign company: its statements may be under IFRS and in its own currency; the row "
                "says what was loaded."
            )
        others = [t for t in prof["tickers"] if t != ticker]
        if others:
            parts.append(
                f"Other tickers of the same company: {', '.join(others[:3])} (other share classes or "
                "securities; one set of financials)."
            )
        former = [_title(n) for n in prof["former"] if core_words(n) != core_words(name)]
        if former:
            parts.append(f"Formerly {' and '.join(n.rstrip('.') for n in former)}.")
        return Lookup(q, DATA, name, ticker, cik, " ".join(parts), options_t)
    where = f", {prof['country']}" if prof["foreign"] and prof["country"] else ""
    why = "it has filed no annual report (10-K, 20-F or 40-F) with the SEC"
    if ticker and prof["otc"]:
        why += (
            f"; its US ticker {ticker} trades over the counter (usually an ADR of a company listed "
            "abroad), which carries no duty to report to the SEC"
        )
    return Lookup(
        q,
        NO_DATA,
        name,
        ticker,
        cik,
        f"Recognized: {name} (SEC CIK {int(cik)}{where}), but no financial data is available: {why}. "
        f"{NOT_IN_COMPS}",
        options_t,
    )


def keep_as_typed(query: str) -> Lookup:
    """The analyst keeps a name nothing matched (a private or foreign competitor)."""
    q = " ".join((query or "").split()).strip(" .,")
    if not q:
        raise ValueError("Enter a ticker or a company name.")
    return Lookup(
        q,
        UNRECOGNIZED,
        name=q,
        note="Not recognized by the SEC's company lists; kept as you typed it. If it is private or "
        f"listed only outside the US, that is why. No financial data is available. {NOT_IN_COMPS}",
    )


# ------------------------------------------------------------------ a company's data file
_client_lock = threading.Lock()
_shared: Bounded[str, SecClient] = Bounded(4)


def _client() -> SecClient:
    """One client per cache folder for the whole process, so its rate limit covers every caller."""
    fresh = default_client()
    key = f"{fresh.cache_dir}|{fresh.user_agent}"
    with _client_lock:
        return _shared.setdefault(key, fresh)


def _file(cache_dir: Path, cik: str) -> Path:
    return cache_dir / "peers" / f"{pad_cik(cik)}.json"


_memo: Bounded[str, tuple[float, dict[str, Any]]] = Bounded(64)  # peers of the runs in use


def cached(cik: str, cache_dir: Path | None = None) -> dict[str, Any] | None:
    """The company's stored record, or None. Re-read only when the file changed."""
    if not cik:
        return None
    path = _file(cache_dir or _client().cache_dir, cik)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    got = _memo.get(str(path))
    if got and got[0] == mtime:
        return got[1]
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict):
        return None
    _memo[str(path)] = (mtime, rec)
    return rec


def _price(ticker: str) -> dict[str, Any]:
    """The last share price from the app's free price source (``market_data.price_history``; off with
    ``ERW_PRICE_HISTORY=0``): {last, last_date, source}, or {} when there is none."""
    from erw.ingest import market_data as md

    try:
        return md.price_history(ticker, "1y", "1d") or {}
    except Exception:  # noqa: BLE001 - an optional source: no price means no price multiples
        return {}


def _price_splits(ticker: str) -> list[tuple[str, float]]:
    """The splits the price source lists: a second witness to the filings, never evidence by itself. []
    when it cannot say (no key, a failure): the filings alone then decide."""
    from erw.ingest import market_data as md
    from erw.ingest import prices_tiingo

    if not (ticker and md.prices_enabled() and prices_tiingo.enabled()):
        return []
    try:
        return prices_tiingo.splits(ticker)
    except Exception:  # noqa: BLE001 - an optional source
        return []


def _market(f: dict[str, Any], ticker: str) -> dict[str, Any]:
    """Last price and trailing multiples (``peer_fundamentals.with_trailing_multiples``), where they can
    be trusted: the statements are in US dollars, the US share is the ordinary share (not an ADR), and
    the share count has not changed sharply since the fiscal year (a split would put the price and the
    per-share figures on different bases). ``priced`` says a price was looked for."""
    h = _price(ticker) if ticker else {}
    price = h.get("last")
    if not price:
        return {"priced": False, "note": "No share price (the free price source is off or has none)."}
    out: dict[str, Any] = {
        "priced": True,
        "price": price,
        "price_date": h.get("last_date", ""),
        "price_source": h.get("source", ""),
    }
    cover, diluted = f.get("shares"), f.get("diluted_shares")
    if f.get("currency") != "USD":
        out["note"] = (
            f"Price multiples not computed: the statements are in {f.get('currency')} and the US price "
            "is in dollars."
        )
    elif str(f.get("form") or "").startswith("20-F"):
        out["note"] = (
            "Price multiples not computed: a 20-F filer's US share is often an ADR standing for a "
            "different number of ordinary shares."
        )
    elif f.get("basis_unclear"):
        out["note"] = f"Price multiples not computed: {f['basis_unclear']}."
    elif not (cover or diluted):
        out["note"] = "Price multiples not computed: no share count in the filings."
    elif cover and diluted and not (0.67 <= cover / diluted <= 1.5):
        out["note"] = (
            "Price multiples not computed: the share count changed sharply since the fiscal year "
            "(a split or a large issue), so the price and the per-share figures are on different bases."
        )
    if out.get("note"):
        return out
    basis = {**f, "shares": cover or diluted}
    if f.get("operating_income") is None:
        # a bank or an insurer: debt is its raw material, so enterprise value says nothing
        basis["net_debt"] = None
    priced = with_trailing_multiples(basis, price, out["price_date"], out["price_source"])
    out.update({k: priced[k] for k in MARKET_KEYS if priced.get(k) is not None})
    return out


MARKET_KEYS = ("market_cap", "ev", "pe_ttm", "ev_sales_ttm", "ev_ebitda_ttm", "p_b_ttm")


def fetch(cik: str, ticker: str = "", client: SecClient | None = None) -> dict[str, Any]:
    """Load one company now and store its record. Raises ``SecError`` when EDGAR cannot be reached
    (nothing is stored then, so the next try starts clean)."""
    client = client or _client()
    cik = pad_cik(cik)
    rec: dict[str, Any] = {"cik": cik, "ticker": ticker.upper(), "fetched": time.time(), "v": RECORD_VERSION}
    try:
        cf = client.companyfacts(cik)
    except SecError as exc:
        if "HTTP 404" not in str(exc):
            raise
        cf = None
    f = fundamentals(cf, ticker, _price_splits(ticker)) if cf else None
    if f is None:
        rec.update(
            status=NO_DATA,
            name=str((cf or {}).get("entityName") or ""),
            message="No usable financial data: the SEC has no XBRL annual statements for this company"
            + (" (it has no company-facts file)." if cf is None else " (no annual revenue is tagged)."),
        )
    else:
        market = _market(f, ticker)
        rec.update(status="loaded", name=f["name"], data=f, market=market, message=f["coverage"])
    path = _file(client.cache_dir, cik)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(rec), encoding="utf-8")
    tmp.replace(path)
    return rec


def _stale(rec: dict[str, Any] | None) -> bool:
    """No file, a file older than ``FRESH_SECONDS``, or one written by an older version of this code."""
    if rec is None or rec.get("v") != RECORD_VERSION:
        return True
    return time.time() - float(rec.get("fetched") or 0) > FRESH_SECONDS


def comps_row(rec: dict[str, Any] | None) -> dict[str, Any] | None:
    """The record as one row of Stage 5's peer table (``inputs.peer_set``): the latest year's figures and
    ratios, and the trailing multiples when a price was available. The year-by-year history stays in
    the company's file."""
    if not rec or rec.get("status") != "loaded" or not isinstance(rec.get("data"), dict):
        return None
    row = {k: v for k, v in rec["data"].items() if k not in ("history", "coverage", "years")}
    market = rec.get("market") or {}
    for k in ("price", "price_date", "price_source", *MARKET_KEYS):
        if market.get(k) is not None:
            row[k] = market[k]
    if market.get("note") and market.get("price") is not None:
        row["price_note"] = market["note"]
    row["basis_checked"] = True  # its share figures and price are on one basis, or it says why not
    row["priced"] = bool(market.get("priced"))  # Stage 5 fetches a row again only when this is missing
    if market.get("price") is not None:
        row["source"] = f"{row.get('source', 'SEC')}; price {market['price_date']} {market['price_source']}"
    return row


# ticker -> CIK, learned from peers, the ticker list and loads
_cik_of: Bounded[str, str] = Bounded(20_000)


def cik_for(ticker: str, client: SecClient | None = None, load: bool = True) -> str:
    t = _ticker_key(ticker)
    if t in _cik_of:
        return _cik_of[t]
    if not load:
        return ""
    bk = book(client)
    hit = bk.by_ticker.get(t) if bk else None
    if hit:
        _cik_of[t] = pad_cik(hit.cik)
    elif bk is None:  # the ticker list could not be read: ask EDGAR's search for this one ticker
        try:
            m = (client or _client()).resolve(ticker)
        except SecError:
            m = None
        if m and m.ticker.upper() == t:
            _cik_of[t] = pad_cik(m.cik)
    return _cik_of.get(t, "")


def comps_row_for(ticker: str, client: SecClient | None = None) -> dict[str, Any] | None:
    """Stage 5's peer row for a ticker: from the company's file when it is fresh, else loaded now."""
    client = client or _client()
    cik = cik_for(ticker, client)
    if not cik:
        return None
    rec = cached(cik, client.cache_dir)
    if _stale(rec):
        rec = fetch(cik, ticker, client)
    row = comps_row(rec)
    if row:
        row["ticker"] = _ticker_key(ticker)
    return row


# ------------------------------------------------------------------ background loading
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="peer-data")  # one EDGAR call at a time
_jobs_lock = threading.Lock()
_running: dict[str, Future[Any]] = {}  # ticker -> the load in progress
_failed: Bounded[str, tuple[float, str]] = Bounded(512)  # ticker -> (when, why)


def _load(ticker: str, cik: str, client: SecClient | None) -> None:
    try:
        cik = cik or cik_for(ticker, client)
        if not cik:
            raise SecError(f"{ticker} is not on SEC's list of listed companies")
        _cik_of[_ticker_key(ticker)] = pad_cik(cik)
        rec = cached(cik, (client or _client()).cache_dir)
        if _stale(rec):
            fetch(cik, ticker, client)
        with _jobs_lock:
            _failed.pop(ticker, None)
    except Exception as exc:  # noqa: BLE001 - shown on the peer's row; the next try starts clean
        with _jobs_lock:
            _failed[ticker] = (time.time(), str(exc)[:200])
    finally:
        with _jobs_lock:
            _running.pop(ticker, None)


def _needs_load(ticker: str, cik: str, cache_dir: Path) -> bool:
    cik = cik or _cik_of.get(ticker, "")
    return _stale(cached(cik, cache_dir) if cik else None)


def ensure(peers: list[dict[str, Any]], client: SecClient | None = None) -> int:
    """Start a background load for every public peer whose file is missing or old. Returns how many
    loads are now waiting or running. Never blocks; does nothing when ``ERW_PEER_FETCH=0``."""
    if not enabled():
        return 0
    cache_dir = (client or _client()).cache_dir
    for p in peers:
        if not isinstance(p, dict) or not has_financials(p):
            continue
        ticker = _ticker_key(str(p.get("ticker") or ""))
        cik = str(p.get("cik") or "")
        if cik:
            _cik_of.setdefault(ticker, pad_cik(cik))
        with _jobs_lock:
            if ticker in _running:
                continue
            failed = _failed.get(ticker)
            if failed and time.time() - failed[0] < RETRY_SECONDS:
                continue
            if not _needs_load(ticker, cik, cache_dir):
                continue
            _running[ticker] = _pool.submit(_load, ticker, cik, client)
    with _jobs_lock:
        return len(_running)


def wait(timeout: float = 30.0) -> None:
    """Block until the loads in progress finish (tests)."""
    with _jobs_lock:
        jobs = list(_running.values())
    for j in jobs:
        j.result(timeout=timeout)


def state(peer: dict[str, Any], cache_dir: Path | None = None) -> dict[str, Any]:
    """What a peer's row shows about its data: ``status`` is loaded | no_data | fetching | failed | none
    (none: not a public peer, or loading is off and nothing is stored), with a plain ``text``."""
    if not has_financials(peer):
        return {"status": "none", "text": ""}
    ticker = _ticker_key(str(peer.get("ticker") or ""))
    cik = str(peer.get("cik") or "") or _cik_of.get(ticker, "")
    rec = cached(cik, cache_dir) if cik else None
    with _jobs_lock:
        running = ticker in _running
        failed = _failed.get(ticker)
    if rec is not None:
        if rec.get("status") == "loaded":
            market = rec.get("market") or {}
            price = (
                f" Price {market['price']:,.2f} on {market['price_date']} ({market['price_source']})."
                if market.get("price") is not None
                else ""
            )
            note = f" {market['note']}" if market.get("note") and market.get("price") is not None else ""
            basis = (rec.get("data") or {}).get("basis_note")
            note += f" {basis[0].upper()}{basis[1:]}." if basis else ""
            return {
                "status": "loaded",
                "text": f"Data loaded: {rec.get('message', '')}.{price}{note}",
                "span": (rec.get("data") or {}).get("span", ""),
            }
        return {"status": NO_DATA, "text": str(rec.get("message") or "No usable financial data.")}
    if running:
        return {"status": "fetching", "text": "Fetching financial data from SEC EDGAR…"}
    if failed:
        return {
            "status": "failed",
            "text": f"Data not loaded: {failed[1]}. It is tried again when the page is next refreshed.",
        }
    if enabled():
        return {"status": "fetching", "text": "Fetching financial data from SEC EDGAR…"}
    return {"status": "none", "text": ""}


def states(peers: list[Any], cache_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """``state`` for every peer, keyed by its ``item_id``."""
    return {
        str(p.get("item_id") or ""): state(p, cache_dir)
        for p in peers
        if isinstance(p, dict) and p.get("item_id")
    }


def reset() -> None:
    """Forget everything kept in memory (tests)."""
    with _jobs_lock:
        _running.clear()
        _failed.clear()
    _cik_of.clear()
    _memo.clear()
    with _books_lock:
        _books.clear()
    with _client_lock:
        _shared.clear()
