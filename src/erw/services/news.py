"""News alerts: a regular look for new public information on every company the analyst follows.

**Whose news.** Every company with a research run (which includes everything on the Coverage tab) and
every ticker on the watchlist (:func:`watch_add`, checked against SEC EDGAR's company list).

**Sources.** SEC EDGAR (the company's filing list, then the filings themselves) and the company's own
investor-relations site (:mod:`erw.ingest.ir_news`, only where robots.txt and the terms of use allow it).
Nothing else.

**The window.** Each company is checked from its last *successful* check (:data:`OVERLAP_DAYS` earlier, so
a filing accepted late that day is not missed), or :data:`FIRST_LOOKBACK_DAYS` back the first time. A
computer that was off for a week, or a check that failed, is therefore caught up by the next check.

**What is found.** :mod:`erw.ingest.news_events` says what each filing or release is and how much it
matters. Filings the alerts do not follow (prospectus supplements, Form 144, routine Form 4s) are counted
in the company's notes, not listed. The same event filed as an 8-K and posted as a press release is one
item (:func:`same_event`).

**When a source cannot be read** the company's check is stored as failed with the error, its earlier
successful check date is kept (so nothing in between is lost), and no reader says "no news" for it. An
unreadable document gives an item with its headline and link and ``summary.status = "unavailable"`` with
the reason. An unreadable investor-relations site is a note on the company; EDGAR's items still stand.

**The schedule** (:func:`plan`): daily or weekly, decided from the stored time of the last successful run,
so it also works out what to do when the app starts after days off. The thread that calls it lives in
:mod:`erw.services.news_schedule`.
"""

from __future__ import annotations

import hashlib
import html as html_lib
import os
import re
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select

from erw.db.tables import ResearchRunRow, StageOutputRow
from erw.db.tables_news import NewsCompanyRow, NewsItemRow, NewsStateRow, NewsWatchRow
from erw.domain.models import utcnow
from erw.ingest import news_events as ne
from erw.services import news_summary as ns

FIRST_LOOKBACK_DAYS = 95  # a company's first check reads its last quarter ...
FIRST_UNREAD_DAYS = 14  # ... but only the last two weeks of it count as unread alerts
OVERLAP_DAYS = 1
MAX_8K = 20  # filings read per company and check; the rest are listed without a summary
MAX_FORM4 = 30
MAX_HOLDER = 20
MAX_OLDER_FILES = 3
DEDUPE_DAYS = 3

DAILY, WEEKLY = "daily", "weekly"
# "daily" is 20 hours, not 24: a check at 9:10 one morning should not block the one at 9:00 the next
INTERVAL_S = {DAILY: 20 * 3600, WEEKLY: 7 * 86400 - 4 * 3600}
RETRY_S = 15 * 60  # after a run in which nothing could be read (offline at start-up)
RETRY_FAILED_S = 3600  # companies that failed while others were read
CLAIM_S = 10 * 60  # a run whose last sign of life (one per company) is older than this has died

EDGAR, IR = "edgar", "ir"
_TICKER = re.compile(r"[A-Z][A-Z0-9]{0,5}(?:[.\-][A-Z0-9]{1,2})?")
# 8-K kinds summarised from the filing's own item text rather than an attached press release
_SECTION_FIRST = {
    "executive_change",
    "board_change",
    "auditor_change",
    "material_agreement",
    "financing",
    "restatement",
    "impairment",
    "bylaws",
    "vote_results",
    "delisting",
    "bankruptcy",
    "cyber_incident",
    "equity_issuance",
    "change_of_control",
}
_NO_SUMMARY = {
    "annual_report": "The alert does not summarise a 10-K: Stage 2 reads its business description and "
    "Stage 3 its audited figures.",
    "quarterly_report": "The alert does not summarise a 10-Q: Stage 3 reads its figures from SEC's XBRL "
    "data when you run the update. The earnings release for the same period carries the headline figures.",
    "proxy": "The alert does not summarise a proxy statement: Stage 2's governance reader reads the board, "
    "pay and holders from it.",
    "merger_filing": "The alert does not summarise a merger filing: open it for the terms.",
    "late_filing": "A notice that a periodic report will be filed late: open it for the company's reason.",
    "tender_offer": "The alert does not summarise tender-offer documents: open the filing for the terms.",
    "delisting": "Open the filing for the exchange's notice.",
}

_LOCK = threading.Lock()  # one check at a time in this process


# ------------------------------------------------------------------ small state
def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=utcnow().tzinfo)


def get_state(session_factory: Any, key: str, default: Any = None) -> Any:
    with session_factory() as s:
        row = s.get(NewsStateRow, key)
        return default if row is None or row.value is None else row.value


def set_state(session_factory: Any, key: str, value: Any, now: datetime | None = None) -> None:
    with session_factory.begin() as s:
        row = s.get(NewsStateRow, key)
        if row is None:
            s.add(NewsStateRow(key=key, value=value, updated_at=now or utcnow()))
        else:
            row.value, row.updated_at = value, now or utcnow()


def frequency(session_factory: Any) -> str:
    f = get_state(session_factory, "frequency", DAILY)
    return f if f in INTERVAL_S else DAILY


def set_frequency(session_factory: Any, value: str) -> str:
    value = value if value in INTERVAL_S else DAILY
    set_state(session_factory, "frequency", value)
    return value


def last_run(session_factory: Any) -> dict[str, Any]:
    return dict(get_state(session_factory, "last_run", {}) or {})


def _iso(dt: datetime | None) -> str:
    return dt.isoformat() if dt else ""


def _parse(value: Any) -> datetime | None:
    try:
        return _aware(datetime.fromisoformat(str(value))) if value else None
    except ValueError:
        return None


# ------------------------------------------------------------------ the schedule
def plan(
    freq: str, last: dict[str, Any], last_ok: str, now: datetime, running: dict[str, Any] | None = None
) -> str:
    """What the scheduler should do now: "all" (a full check is due), "failed" (retry the companies
    that could not be read last time) or "" (nothing).

    ``last``: the last run's record ({finished, ok, failed}); ``last_ok``: when a run last succeeded;
    ``running``: another process's claim, honoured for :data:`CLAIM_S`."""
    if _alive(running, now):
        return ""
    ok_at = _parse(last_ok)
    finished = _parse(last.get("finished"))
    if ok_at is None or (now - ok_at).total_seconds() >= INTERVAL_S.get(freq, INTERVAL_S[DAILY]):
        # due (or never run). After a run that read nothing, wait a little before trying again.
        if finished is not None and not last.get("ok") and (now - finished).total_seconds() < RETRY_S:
            return ""
        return "all"
    if last.get("failed") and finished is not None and (now - finished).total_seconds() >= RETRY_FAILED_S:
        return "failed"
    return ""


def _alive(claim: dict[str, Any] | None, now: datetime) -> bool:
    beat = _parse((claim or {}).get("beat") or (claim or {}).get("started"))
    return beat is not None and (now - beat).total_seconds() < CLAIM_S


def since_for(ok_at: datetime | None, now: datetime) -> str:
    """The first filing date a check covers: from the last successful check (with an overlap), or
    :data:`FIRST_LOOKBACK_DAYS` back when the company has never been read."""
    ok_at = _aware(ok_at)
    start = (
        ok_at - timedelta(days=OVERLAP_DAYS)
        if ok_at is not None
        else now - timedelta(days=FIRST_LOOKBACK_DAYS)
    )
    return start.date().isoformat()


# ------------------------------------------------------------------ whose news
@dataclass
class Tracked:
    ticker: str
    name: str = ""
    cik: str = ""
    covered: bool = False  # has a completed run (it is on the Coverage tab)
    has_run: bool = False
    watch: bool = False

    @property
    def why(self) -> str:
        if self.covered:
            return "covered"
        return "in research" if self.has_run else "watchlist"


def norm_ticker(text: str | None) -> str:
    t = (text or "").strip().upper().lstrip("$")
    return t if _TICKER.fullmatch(t) else ""


def tracked(session_factory: Any) -> list[Tracked]:
    """Every company whose news is followed: those with a research run and the watchlist. No payload is
    loaded: tickers, stored names and whether Stage 6 is approved."""
    out: dict[str, Tracked] = {}
    with session_factory() as s:
        runs = s.execute(select(ResearchRunRow.run_id, ResearchRunRow.ticker)).all()
        stage6: dict[str, tuple[int, str]] = {}
        for run_id, version, status in s.execute(
            select(StageOutputRow.run_id, StageOutputRow.version, StageOutputRow.status).where(
                StageOutputRow.stage == 6
            )
        ):
            if run_id not in stage6 or version > stage6[run_id][0]:
                stage6[run_id] = (version, status)
        for run_id, ticker in runs:
            t = norm_ticker(ticker)
            if not t:
                continue
            co = out.setdefault(t, Tracked(t))
            co.has_run = True
            co.covered = co.covered or stage6.get(run_id, (0, ""))[1] == "approved"
        for w in s.scalars(select(NewsWatchRow)):
            co = out.setdefault(w.ticker, Tracked(w.ticker))
            co.watch = True
            co.name, co.cik = co.name or w.name, co.cik or w.cik
        for c in s.scalars(select(NewsCompanyRow)):
            if c.ticker in out:
                out[c.ticker].name = out[c.ticker].name or c.name
                out[c.ticker].cik = out[c.ticker].cik or c.cik
    return sorted(out.values(), key=lambda c: c.ticker)


def _client(client: Any) -> Any:
    if client is not None:
        return client
    from erw.ingest.sec import default_client

    return default_client()


def lookup(client: Any, ticker: str) -> tuple[Any | None, list[Any]]:
    """(the company SEC EDGAR lists under exactly this ticker, other matches of the search). Raises
    :class:`erw.ingest.sec.SecError` when EDGAR cannot be read."""
    matches = list(client.search(ticker))
    for m in matches:
        if m.ticker.upper() == ticker:
            return m, matches
    # EDGAR's search shows one ticker per company: a second share class is in the company's own record
    for m in matches[:3]:
        if not m.ticker:
            continue
        tickers = [str(t).upper() for t in client.submissions(m.cik).get("tickers") or []]
        if ticker in tickers:
            return type(m)(cik=m.cik, name=m.name, ticker=ticker), matches
    return None, matches


def watch_add(session_factory: Any, text: str | None, client: Any = None) -> tuple[bool, str]:
    """Add a ticker to the watchlist. (added, message). Nothing is added unless SEC EDGAR lists a company
    under exactly that ticker; when EDGAR cannot be read nothing is added and the message says so."""
    from erw.ingest.sec import SecError

    raw = (text or "").strip()
    ticker = norm_ticker(raw)
    if not ticker:
        return False, (
            f"“{raw}” is not a ticker. Type the ticker symbol (for example ADBE), not the company name."
            if raw
            else "Type a ticker to add."
        )
    now = {c.ticker: c for c in tracked(session_factory)}
    if ticker in now and now[ticker].watch:
        return False, f"{ticker} is already on the watchlist."
    if ticker in now and now[ticker].has_run:
        return False, f"{ticker} already has a research run, so its news is followed. Nothing was added."
    try:
        match, others = lookup(_client(client), ticker)
    except SecError as exc:
        return (
            False,
            f"SEC EDGAR could not be read ({exc}), so {ticker} could not be checked. Nothing was added.",
        )
    except Exception as exc:  # noqa: BLE001 - offline, a broken answer: say so, add nothing
        return False, (
            f"SEC EDGAR could not be read ({type(exc).__name__}: {exc}), so {ticker} could not be checked. "
            "Nothing was added."
        )
    if match is None:
        near = next((m for m in others if m.ticker), None)
        hint = f" The closest company EDGAR lists is {near.name} ({near.ticker})." if near else ""
        return False, f"SEC EDGAR lists no company under the ticker {ticker}. Nothing was added.{hint}"
    with session_factory.begin() as s:
        s.add(NewsWatchRow(ticker=ticker, cik=match.cik, name=match.name, added_at=utcnow()))
    return True, f"{ticker} ({match.name}) added to the watchlist. Its news is read at the next check."


def watch_remove(session_factory: Any, ticker: str) -> bool:
    ticker = norm_ticker(ticker)
    with session_factory.begin() as s:
        row = s.get(NewsWatchRow, ticker)
        if row is None:
            return False
        s.delete(row)
    if ticker not in {c.ticker for c in tracked(session_factory)}:
        with session_factory.begin() as s:  # no run either: its news is no longer followed
            s.execute(delete(NewsItemRow).where(NewsItemRow.ticker == ticker))
            s.execute(delete(NewsCompanyRow).where(NewsCompanyRow.ticker == ticker))
    return True


# ------------------------------------------------------------------ items
@dataclass
class Item:
    item_id: str
    ticker: str
    kind: str
    importance: int
    headline: str
    event_date: str
    source: str = EDGAR
    form: str = ""
    accession: str = ""
    url: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    found_at: datetime | None = None
    read_at: datetime | None = None
    dismissed_at: datetime | None = None

    @property
    def major(self) -> bool:
        return self.importance >= ne.MAJOR_FROM

    @property
    def label(self) -> str:
        return str(
            self.detail.get("label") or (ne.EVENTS[self.kind].label if self.kind in ne.EVENTS else self.kind)
        )

    @property
    def tags(self) -> list[str]:
        return [str(t) for t in self.detail.get("tags") or [self.kind]]

    @property
    def summary(self) -> dict[str, Any]:
        return dict(self.detail.get("summary") or {})


def item_id(ticker: str, key: str) -> str:
    return "n_" + hashlib.sha1(f"{ticker}|{key}".encode(), usedforsecurity=False).hexdigest()[:20]


def _to_item(r: NewsItemRow) -> Item:
    return Item(
        item_id=r.item_id,
        ticker=r.ticker,
        kind=r.kind,
        importance=r.importance,
        headline=r.headline,
        event_date=r.event_date,
        source=r.source,
        form=r.form,
        accession=r.accession,
        url=r.url,
        detail=dict(r.detail or {}),
        found_at=r.found_at,
        read_at=r.read_at,
        dismissed_at=r.dismissed_at,
    )


_STOP = set(
    "the a an and of to for in on at by with its from as is are was inc corp corporation company co "
    "announces announced announce reports reported report today new".split()
)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in _STOP}


def similar(a: str, b: str) -> float:
    """Share of words two headlines have in common (Jaccard), ignoring filler."""
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0


def _days(a: str, b: str) -> int:
    try:
        return abs((datetime.fromisoformat(a) - datetime.fromisoformat(b)).days)
    except ValueError:
        return 10**6


_GENERIC_KINDS = {"press_release", "disclosure", "other"}


def same_event(a: Item, b: Item) -> bool:
    """Whether an EDGAR item and an investor-relations release are the same event: same company, dates
    within :data:`DEDUPE_DAYS`, and either the same specific kind of event or headlines that mostly share
    their words. Two generic items ("press release", "company disclosure") need the shared headline."""
    if a.ticker != b.ticker or a.source == b.source or _days(a.event_date, b.event_date) > DEDUPE_DAYS:
        return False
    heads_a = [a.headline, *(str(x.get("headline") or "") for x in a.detail.get("also") or [])]
    heads_a.append(str(a.detail.get("release_headline") or ""))
    heads_b = [b.headline, str(b.detail.get("release_headline") or "")]
    if max(similar(x, y) for x in heads_a for y in heads_b) >= 0.5:
        return True
    specific = (set(a.tags) & set(b.tags)) - _GENERIC_KINDS
    return bool(specific)


def _merge_ir_into(edgar: Item, ir: Item) -> None:
    also = [x for x in edgar.detail.get("also") or [] if x.get("url") != ir.url]
    also.append({"source": IR, "url": ir.url, "headline": ir.headline, "date": ir.event_date})
    edgar.detail["also"] = also
    # the analyst's decisions on the release carry over to the merged item
    edgar.read_at = edgar.read_at or ir.read_at
    edgar.dismissed_at = edgar.dismissed_at or ir.dismissed_at


def merge(found: list[Item], stored: list[Item]) -> tuple[list[Item], list[str]]:
    """(items to store, ids of stored items to delete). ``found``: this check's items for one company;
    ``stored``: what the database holds for it. An investor-relations release that is the same event as an
    EDGAR item (found now or stored earlier) becomes a second link on that item; an EDGAR item that
    arrives after its press release replaces the release and keeps its read state."""
    by_id = {i.item_id: i for i in stored}
    out: dict[str, Item] = {}
    drop: list[str] = []
    for it in sorted(found, key=lambda i: i.source != EDGAR):  # EDGAR first
        old = by_id.get(it.item_id)
        if old is not None:
            it.read_at, it.dismissed_at, it.found_at = old.read_at, old.dismissed_at, old.found_at
            if old.detail.get("also") and not it.detail.get("also"):
                it.detail["also"] = old.detail["also"]
            if old.summary.get("tone") and not it.summary.get("tone"):
                it.detail.setdefault("summary", {})["tone"] = old.summary["tone"]
        if it.source == IR:
            twin = next(
                (
                    e
                    for e in [*out.values(), *(s for s in stored if s.item_id not in out)]
                    if e.source == EDGAR and same_event(e, it)
                ),
                None,
            )
            if twin is not None:
                _merge_ir_into(twin, it)
                out[twin.item_id] = twin
                if old is not None:
                    drop.append(old.item_id)
                continue
        else:
            for s_ in stored:
                if s_.source == IR and s_.item_id not in drop and same_event(it, s_):
                    _merge_ir_into(it, s_)
                    drop.append(s_.item_id)
        out[it.item_id] = it
    return list(out.values()), drop


# ------------------------------------------------------------------ reading EDGAR
@dataclass(frozen=True)
class Row:
    form: str
    filed: str
    accession: str
    items: str = ""
    primary: str = ""
    report_date: str = ""
    description: str = ""


def _rows(block: dict[str, Any]) -> list[Row]:
    forms = block.get("form") or []
    n = len(forms)

    def col(key: str) -> list[Any]:
        return list(block.get(key) or []) + [""] * n

    filed, acc, items, primary, report, desc = (
        col("filingDate"),
        col("accessionNumber"),
        col("items"),
        col("primaryDocument"),
        col("reportDate"),
        col("primaryDocDescription"),
    )
    return [
        Row(
            str(forms[i] or "").strip(),
            str(filed[i] or ""),
            str(acc[i] or ""),
            str(items[i] or ""),
            str(primary[i] or ""),
            str(report[i] or ""),
            str(desc[i] or ""),
        )
        for i in range(n)
        if filed[i] and acc[i]
    ]


def filings_in_window(client: Any, sub: dict[str, Any], since: str) -> tuple[list[Row], str]:
    """(filings filed on or after ``since``, newest first; a note when EDGAR's list does not reach back
    that far). EDGAR's "recent" list holds about 1,000 filings; a company that files hundreds of
    prospectus supplements a month needs the older pages too."""
    filings = sub.get("filings") or {}
    rows = _rows(filings.get("recent") or {})
    note = ""
    oldest = min((r.filed for r in rows), default="")
    if rows and oldest > since:
        older = [f for f in filings.get("files") or [] if str(f.get("filingTo") or "") >= since]
        for f in older[:MAX_OLDER_FILES]:
            name = str(f.get("name") or "")
            if not re.fullmatch(r"[A-Za-z0-9._-]+\.json", name):
                continue
            block = client.get_json(
                f"https://data.sec.gov/submissions/{name}",
                "submissions_" + name.removesuffix(".json"),
                6 * 3600,
            )
            more = _rows(block)
            rows += more
            oldest = min([oldest, *(r.filed for r in more)])
        if oldest > since and (len(older) > MAX_OLDER_FILES or not older and filings.get("files")):
            note = (
                f"SEC EDGAR's filing list was read back to {oldest} only: filings from {since} to then "
                "were not checked."
            )
    seen: set[str] = set()
    out = []
    for r in sorted(rows, key=lambda r: (r.filed, r.accession), reverse=True):
        if r.filed >= since and r.accession not in seen:
            seen.add(r.accession)
            out.append(r)
    return out, note


_BLOCK_TAG = re.compile(r"(?i)</?(?:p|div|tr|li|br|h[1-6]|table|td)\b[^>]*>")


def plain(html: str) -> str:
    """HTML as text with a line per block (the 8-K's own text, where "Item 5.02" starts a line)."""
    body = re.sub(r"(?is)<(script|style|head|ix:header)[^>]*>.*?</\1>", " ", html)
    body = _BLOCK_TAG.sub("\n", body)
    body = html_lib.unescape(re.sub(r"<[^>]+>", " ", body)).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in body.split("\n")]
    return "\n".join(ln for ln in lines if ln)


RULES = 2  # the version of the insider and holder ranking an item was stored under
_RERANK = {"insider_trade", "insider_cluster", "new_holder", "holder_update"}


def _raw_name(primary: str) -> str:
    """The data file behind a rendered form ("xslF345X06/form4.xml" -> "form4.xml")."""
    return primary.rsplit("/", 1)[-1] if primary.lower().startswith("xsl") else primary


def _doc(client: Any, cik: str, accession: str, name: str) -> str:
    from erw.ingest import earnings_release as er

    return er._get(client, cik, accession, name)


def _summary(lines: list[str], source: str) -> dict[str, Any]:
    return {"status": "ok", "sentences": lines, "from": source}


def _unavailable(why: str) -> dict[str, Any]:
    return {"status": "unavailable", "why": why}


def _eight_k(client: Any, co: Tracked, row: Row, module_id: str | None, read: bool) -> tuple[Item, str]:
    """(the item for one 8-K, the press-release text read from it for finding the IR site)."""
    from erw.ingest import earnings_release as er
    from erw.ingest.sec import filing_url

    codes = [c for c in ne.items_of(row.items) if c != "9.01"]
    sections: dict[str, str] = {}
    parts: list[Any] = []
    errors: list[str] = []
    if read:
        if row.primary:
            try:
                sections = ns.item_sections(plain(_doc(client, co.cik, row.accession, row.primary)))
            except Exception as exc:  # noqa: BLE001 - reported on the item, never guessed around
                errors.append(f"the filing's text could not be read ({exc})")
        try:
            mat = er.material(
                client, co.cik, er.ReleaseRef(row.filed, row.accession, row.items, row.primary), co.name
            )
            parts = list(mat.parts) if mat is not None else []
        except Exception as exc:  # noqa: BLE001
            errors.append(f"its press-release exhibit could not be read ({exc})")
    release = parts[0].text if parts else ""
    release_head = release_raw = ""
    if parts:
        try:  # the exhibit as written: its headline, and the contact lines that name the IR site
            release_raw = plain(_doc(client, co.cik, row.accession, parts[0].url.rsplit("/", 1)[-1]))
            # (an exhibit that opens with a logo or a table gives none: the prose's first line then)
            release_head = ns.headline_of(release_raw) or ns.headline_of(release)
        except Exception:  # noqa: BLE001 - the headline is a nicety; the item keeps its own
            release_head = release_raw = ""
    main_first = ne.classify_filing(row.form, row.items)
    assert main_first is not None
    if main_first.kind == "executive_change":
        text = sections.get("5.02", "")  # only what the company wrote under the item names who changed
    else:
        own = "\n\n".join(v for k, v in sections.items() if k != "2.02")
        # the release's opening only: deep in a release or a slide deck every topic's words turn up
        text = "\n\n".join(x for x in (release_head, own, release[:800]) if x)
    ev = ne.classify_filing(row.form, row.items, text, module_id)
    assert ev is not None
    titles = "; ".join(f"Item {c} {ne.ITEM_TITLES.get(c, '')}".strip() for c in codes) or "no item listed"
    headline = (
        release_head if release_head and ev.kind not in _SECTION_FIRST else f"{ev.label}: 8-K ({titles})"
    )
    summary: dict[str, Any]
    if not read:
        summary = _unavailable(
            f"more than {MAX_8K} filings were new for this company, and only the newest {MAX_8K} are read "
            "in one check"
        )
    else:
        own_text = "\n\n".join(sections.get(c, "") for c in codes if sections.get(c))
        order = [(own_text, "the 8-K's own text"), (release, "the press release attached to the 8-K")]
        if ev.kind not in _SECTION_FIRST:
            order.reverse()
        lines: list[str] = []
        used = ""
        for body, label in order:
            lines = ns.key_sentences(body, ev.kind) if body else []
            if lines:
                used = label
                break
        if lines and "guidance" in ev.tags and ev.kind != "guidance" and release:
            extra = [s for s in ns.key_sentences(release, "guidance", 3) if s not in lines][:2]
            lines += [s for s in extra if re.search(r"guidance|outlook|expect", s, re.I)]
        if lines:
            summary = _summary(lines, used)
        else:
            summary = _unavailable(
                "; ".join(errors)
                if errors
                else "the filing has no prose to quote (its exhibits are tables or images)"
            )
    detail: dict[str, Any] = {
        "label": ev.label,
        "tags": ev.tags,
        "items": codes,
        "summary": summary,
        "release_headline": release_head,
    }
    if ev.industry is not None:
        detail["industry"] = {k: ev.industry.get(k) for k in ("key", "label", "affects")}
    if ev.refined:
        detail["refined"] = True
    item = Item(
        item_id=item_id(co.ticker, row.accession),
        ticker=co.ticker,
        kind=ev.kind,
        importance=ev.importance,
        headline=headline,
        event_date=row.filed,
        form=row.form,
        accession=row.accession,
        url=filing_url(co.cik, row.accession, row.primary)
        if row.primary
        else filing_url(co.cik, row.accession),
        detail=detail,
    )
    return item, release_raw or release


def _form_item(co: Tracked, row: Row, ev: ne.Event) -> Item:
    from erw.ingest.sec import filing_url

    period = f" for the period to {row.report_date}" if row.report_date else ""
    return Item(
        item_id=item_id(co.ticker, row.accession),
        ticker=co.ticker,
        kind=ev.kind,
        importance=ev.importance,
        headline=f"{ev.label}{period} ({row.form})" if row.form not in ev.label else f"{ev.label}{period}",
        event_date=row.filed,
        form=row.form,
        accession=row.accession,
        url=filing_url(co.cik, row.accession, row.primary)
        if row.primary
        else filing_url(co.cik, row.accession),
        detail={
            "label": ev.label,
            "tags": ev.tags,
            "summary": {"status": "none", "why": _NO_SUMMARY.get(ev.kind, "Open the filing to read it.")},
        },
    )


class CompanySize:
    """The company's shares outstanding, read once per check from SEC's XBRL data (the cover of the
    latest 10-K or 10-Q), so an insider trade can be sized against the company. When it cannot be read
    nothing is assumed: ``shares`` stays None and ``why`` says what failed."""

    def __init__(self, client: Any, cik: str) -> None:
        self._client, self._cik = client, cik
        self._done = False
        self.shares: float | None = None
        self.as_of = ""
        self.why = ""

    def _read(self) -> None:
        self._done = True
        url = (
            f"https://data.sec.gov/api/xbrl/companyconcept/CIK{self._cik}/dei/"
            "EntityCommonStockSharesOutstanding.json"
        )
        try:
            data = self._client.get_json(url, f"shares_out_{self._cik}", 7 * 86400)
            facts = [
                f for f in (data.get("units") or {}).get("shares") or [] if f.get("val") and f.get("end")
            ]
        except Exception as exc:  # noqa: BLE001 - reported, never guessed around
            self.why = f"SEC's share count could not be read ({type(exc).__name__}: {exc})"
            return
        if not facts:
            self.why = "SEC's data gives no single count of shares outstanding (several share classes)"
            return
        last = max(facts, key=lambda f: (str(f["end"]), str(f.get("filed") or "")))
        self.shares, self.as_of = float(last["val"]), str(last["end"])

    def market_value(self, price: float) -> float | None:
        if not self._done:
            self._read()
        return self.shares * price if self.shares and price > 0 else None


def _insider_item(
    client: Any, co: Tracked, row: Row, size: CompanySize | None = None
) -> tuple[Item | None, str]:
    """(the item, or None for a foreign Form 4, a grant or a small trade; an error when it could not
    be read)."""
    from erw.ingest.sec import filing_url

    try:
        f = ne.insider_filing(_doc(client, co.cik, row.accession, _raw_name(row.primary)))
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"
    if f is None:
        return None, "the form is not in SEC's ownership data format"
    if f.issuer_cik != co.cik or not f.open_market or not f.listed:
        return None, ""  # the company's own filing about another issuer, a grant, or a small trade
    value = size.market_value(f.price) if size is not None else None
    buy_at, sell_at = ne.insider_thresholds(value)
    importance = f.rank(value)
    lines = ne.insider_lines(f)
    at = (buy_at if f.insider else sell_at) if f.buying else sell_at
    if value is not None and size is not None:
        basis = (
            f"For this company a {'purchase' if f.buying else 'sale'} counts as large from {ne.money(at)}: "
            f"its market value is about {ne.money(value)} ({size.shares:,.0f} shares outstanding at "
            f"{size.as_of}, at this trade's price)."
        )
    else:
        why = size.why if size is not None and size.why else "the company's share count was not read"
        basis = (
            f"The trade could not be sized against the company ({why}), so the fixed threshold of "
            f"{ne.money(at)} was used."
        )
    lines.append(basis)
    if f.planned:
        lines.append("A sale under a trading plan or to cover an option exercise is listed as routine.")
    ev = ne.EVENTS["insider_trade"]
    large = "Large insider" if importance >= ne.MAJOR else "Insider"
    return (
        Item(
            item_id=item_id(co.ticker, row.accession),
            ticker=co.ticker,
            kind=ev.key,
            importance=importance,
            headline=ne.insider_headline(f),
            event_date=row.filed,
            form=row.form,
            accession=row.accession,
            url=filing_url(co.cik, row.accession, row.primary),
            detail={
                "label": f"{large} purchase" if f.buying else f"{large} sale",
                "tags": [ev.key],
                "summary": _summary(lines, "the Form 4's own data"),
                "bought_usd": f.bought_usd,
                "sold_usd": f.sold_usd,
                "owner": f.owner,
                "insider": f.insider,
                "planned": f.planned,
                "traded": f.last or row.filed,
                "rules": RULES,
            },
        ),
        "",
    )


def _trade_of(it: Item) -> ne.Trade | None:
    """An insider item as a cluster candidate: an officer's or director's own decision to trade."""
    d = it.detail
    if it.kind != "insider_trade" or not d.get("insider") or d.get("planned") or not d.get("owner"):
        return None
    bought, sold = float(d.get("bought_usd") or 0), float(d.get("sold_usd") or 0)
    buying = bought >= sold
    if (bought if buying else sold) < (ne.CLUSTER_BUY_USD if buying else ne.SELL_FLOOR_USD):
        return None
    return ne.Trade(
        it.item_id, str(d["owner"]), str(d.get("traded") or it.event_date)[:10], buying, max(bought, sold)
    )


def cluster_items(co: Tracked, found: list[Item], stored: list[Item]) -> list[Item]:
    """One major item per cluster of insiders trading the same way (and its members, now notable:
    the cluster is the alert). ``found``: this check's items; ``stored``: the database's. Returns the
    items to store on top of ``found``: cluster items, and stored members whose rank changed."""
    by_id = {i.item_id: i for i in stored}
    by_id.update({i.item_id: i for i in found})
    trades = [t for t in (_trade_of(i) for i in by_id.values()) if t is not None]
    out: list[Item] = []
    found_ids = {i.item_id for i in found}
    for group in ne.clusters(trades):
        members = [by_id[t.key] for t in group]
        buying = group[0].buying
        cid = item_id(co.ticker, f"cluster-{'buy' if buying else 'sell'}-{members[0].item_id}")
        total = sum(t.usd for t in group)
        owners = list(dict.fromkeys(t.owner for t in group))
        days = (date.fromisoformat(group[-1].date) - date.fromisoformat(group[0].date)).days
        newest = max(members, key=lambda i: i.event_date)
        old = by_id.get(cid)
        item = Item(
            item_id=cid,
            ticker=co.ticker,
            kind="insider_cluster",
            importance=ne.MAJOR,
            headline=(
                f"{len(owners)} insiders {'bought' if buying else 'sold'} {ne.money(total)} of shares "
                f"within {max(days, 1)} day{'s' if days > 1 else ''}"
            ),
            event_date=newest.event_date,
            form="4",
            accession=newest.accession,
            url=newest.url,
            detail={
                "label": "Several insiders buying" if buying else "Several insiders selling",
                "tags": ["insider_cluster"],
                "members": [m.item_id for m in members],
                "summary": _summary(
                    [f"{t.date}: {by_id[t.key].headline}." for t in group]
                    + [
                        f"Counted together: {ne.CLUSTER_MIN} or more officers or directors trading the same "
                        f"way within {ne.CLUSTER_DAYS} days, outside trading plans and option exercises."
                    ],
                    "the Form 4s' own data",
                ),
                "rules": RULES,
            },
        )
        if old is not None:
            item.found_at, item.dismissed_at = old.found_at, old.dismissed_at
            same = list(old.detail.get("members") or []) == item.detail["members"]
            item.read_at = old.read_at if same else None  # another insider joined: worth a second look
        out.append(item)
        for m in members:
            if m.importance != ne.NOTABLE or m.detail.get("cluster") != cid:
                m.importance = ne.NOTABLE
                m.detail = {
                    **m.detail,
                    "cluster": cid,
                    "label": str(m.detail.get("label", "")).replace("Large insider", "Insider"),
                }
                if m.item_id not in found_ids:
                    out.append(m)
    return out


def _holder_key(h: ne.HolderFiling | None, holders: list[str]) -> str:
    if h is not None and h.filer_cik:
        return h.filer_cik
    return re.sub(r"\W+", " ", holders[-1]).strip().casefold() if holders else ""


def _holder_item(
    client: Any, co: Tracked, row: Row, stakes: dict[str, float] | None = None
) -> tuple[Item | None, str]:
    """(the item for a Schedule 13D or 13G about this company, an error when it could not be read).
    ``stakes``: the last stake known per holder, updated here, so an amendment can say how far it moved.

    What counts as major is read from the filing itself: a 13D (the holder may seek to influence the
    company), a first 13G that is not filed under Rule 13d-1(b) (the paragraph for banks, advisers and
    funds holding in the ordinary course, which index managers use), and an amendment that moves the
    stake by :data:`erw.ingest.news_events.LARGE_STAKE_CHANGE` points or more. No list of manager names
    is used."""
    from erw.ingest.sec import filing_url

    stakes = stakes if stakes is not None else {}
    schedule = ne.holder_form(row.form)
    amended = ne.is_amendment(row.form)
    holders: list[str] = []
    lines: list[str] = []
    h: ne.HolderFiling | None = None
    try:
        xml = _doc(client, co.cik, row.accession, _raw_name(row.primary)) if row.primary else ""
        h = ne.holder_filing(xml)
        if h is not None:
            if h.issuer_cik != co.cik:
                return None, ""  # the company reporting its own stake in another issuer
            holders = h.holders
            stake = []
            if h.percent is not None:
                stake.append(f"{h.percent:g}% of the class")
            if h.shares is not None:
                stake.append(f"{h.shares:,.0f} shares")
            if holders:
                lines.append("Reporting persons: " + "; ".join(holders[:6]) + ".")
            if stake:
                lines.append("Stake reported: " + ", ".join(stake) + ".")
            if h.event_date:
                lines.append(f"Date of the event that required the filing: {h.event_date}.")
        else:
            index = _doc(client, co.cik, row.accession, f"{row.accession}-index.htm")
            parties = ne.index_parties(index)
            subjects = {cik for _n, cik in parties.get("subject", [])}
            if not subjects:
                return None, "the filing's index page names no subject company"
            if co.cik not in subjects:
                return None, ""
            holders = [n for n, _c in parties.get("filed by", [])]
            if holders:
                lines.append("Filed by: " + "; ".join(holders[:6]) + ".")
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"
    who = holders[-1] if holders else "A holder"
    key = _holder_key(h, holders)
    percent = h.percent if h is not None else None
    before = stakes.get(key) if key else None
    if key and percent is not None:
        stakes[key] = percent
    rule = h.rule if h is not None else ""
    passive = ""
    if schedule == "13G":
        if rule == "b":
            passive = (
                "Filed under Rule 13d-1(b): a bank, adviser or fund holding the shares in the ordinary "
                "course of business (the paragraph index and other asset managers file under)."
            )
        elif rule == "c":
            passive = "Filed under Rule 13d-1(c): a passive holder that is not a bank, adviser or fund."
        elif rule == "d":
            passive = (
                "Filed under Rule 13d-1(d): a holder exempt from the other paragraphs, usually from "
                "before the listing."
            )
        else:
            passive = (
                "The filing does not say under which paragraph of Rule 13d-1 it is made, so it is not "
                "known to be an institution's routine holding."
            )
    if amended:
        kind = "holder_update"
        label = f"Schedule {schedule} amendment"
        moved = abs(percent - before) if percent is not None and before is not None else None
        if moved is not None and moved >= ne.LARGE_STAKE_CHANGE:
            importance = ne.MAJOR
            label = "Large change in a holder's stake"
        else:
            importance = ne.NOTABLE if schedule == "13D" else ne.ROUTINE
        now_at = f": {percent:g}% of the class" if percent is not None else ""
        was = f" (was {before:g}%)" if before is not None and percent is not None else ""
        headline = f"{who} amended its Schedule {schedule}{now_at}{was}"
        if before is None:
            lines.append(
                "The stake before this amendment is not known to this check (no earlier schedule from "
                "this holder was read), so the size of the change is not stated."
            )
        else:
            lines.append(f"Stake in the holder's previous schedule read here: {before:g}% of the class.")
    else:
        kind = "new_holder"
        stake_txt = f", {percent:g}% of the class" if percent is not None else ""
        if schedule == "13D":
            importance = ne.MAJOR
            headline = f"{who} filed a new Schedule 13D (an active holder{stake_txt})"
            label = "New Schedule 13D holder"
        elif rule in ("b", "d"):
            importance = ne.NOTABLE
            what = "an institution's passive holding" if rule == "b" else "an existing holder"
            headline = f"{who} filed a new Schedule 13G ({what}{stake_txt})"
            label = (
                "New Schedule 13G (passive institution)"
                if rule == "b"
                else "New Schedule 13G (exempt holder)"
            )
        else:
            importance = ne.MAJOR
            headline = f"{who} filed a new Schedule 13G (a new holder above 5%{stake_txt})"
            label = "New Schedule 13G holder"
    if passive:
        lines.append(passive)
    return (
        Item(
            item_id=item_id(co.ticker, row.accession),
            ticker=co.ticker,
            kind=kind,
            importance=importance,
            headline=headline,
            event_date=row.filed,
            form=row.form,
            accession=row.accession,
            url=filing_url(co.cik, row.accession, row.primary)
            if row.primary
            else filing_url(co.cik, row.accession),
            detail={
                "label": label,
                "tags": [kind],
                "schedule": schedule,
                "holder": key,
                "percent": percent,
                "rule": rule,
                "summary": _summary(lines, "the schedule's own data")
                if lines
                else _unavailable("the schedule is not filed as structured data"),
                "rules": RULES,
            },
        ),
        "",
    )


def _latest_release_text(client: Any, co: Tracked, sub: dict[str, Any]) -> list[str]:
    """The company's newest results release (cached once read): where most companies print the address
    of their investor-relations site, when EDGAR's record has none."""
    from erw.ingest import earnings_release as er

    for ref in er.result_filings(sub, 2):
        mat = er.material(client, co.cik, ref, co.name)
        if mat is not None and mat.parts:
            name = mat.parts[0].url.rsplit("/", 1)[-1]
            return [plain(_doc(client, co.cik, ref.accession, name))]
    return []


def _ir_items(
    client: Any,
    ir: Any,
    co: Tracked,
    sub: dict[str, Any],
    texts: list[str],
    since: str,
    until: str,
    module_id: str | None,
) -> tuple[list[Item], str]:
    """(press releases on the company's investor-relations site, the site's status in one sentence)."""
    from erw.ingest import ir_news, ir_site

    try:
        candidates = ir_site.ir_candidates(sub, texts)
        if not candidates:
            candidates = ir_site.ir_candidates(sub, _latest_release_text(client, co, sub))
        res = ir_news.releases(ir, candidates, since=since, until=until)
    except Exception as exc:  # noqa: BLE001 - the site's failure is a note; EDGAR's items stand
        return [], f"Investor-relations site not read: {type(exc).__name__}: {exc}."
    out = []
    for rel in res.releases:
        ev = ne.classify_release(rel.headline, "", module_id)
        detail: dict[str, Any] = {"label": ev.label, "tags": ev.tags, "summary": {"status": "pending"}}
        if ev.industry is not None:
            detail["industry"] = {k: ev.industry.get(k) for k in ("key", "label", "affects")}
        out.append(
            Item(
                item_id=item_id(co.ticker, rel.url),
                ticker=co.ticker,
                kind=ev.kind,
                importance=ev.importance,
                headline=rel.headline,
                event_date=rel.date,
                source=IR,
                url=rel.url,
                detail=detail,
            )
        )
    return out, res.status()


def _summarise_release(ir: Any, it: Item) -> None:
    """Read a stored-to-be press release's page for its key sentences."""
    from erw.ingest import ir_news

    try:
        lines = ns.key_sentences(ir_news.release_text(ir, it.url), it.kind)
    except Exception as exc:  # noqa: BLE001
        it.detail["summary"] = _unavailable(f"the release's page could not be read ({exc})")
        return
    it.detail["summary"] = (
        _summary(lines, "the press release on the company's investor-relations site")
        if lines
        else _unavailable("the release's page has no prose to quote (it may be drawn by JavaScript)")
    )


def _drop_headline_line(it: Item) -> None:
    """The headline is already shown above the summary: do not quote it again as a key sentence."""
    summary = it.detail.get("summary")
    if not isinstance(summary, dict) or summary.get("status") != "ok":
        return

    def key(text: str) -> str:
        return re.sub(r"\W+", " ", text).strip().casefold()

    kept = [s for s in summary["sentences"] if key(s) != key(it.headline)]
    if kept and len(kept) != len(summary["sentences"]):
        summary["sentences"] = kept


def _add_tone(items: list[Item], backend: Any) -> None:
    todo = [
        it
        for it in items
        if it.summary.get("status") == "ok"
        and not it.summary.get("tone")
        and (set(it.tags) & ns.TONE_KINDS or it.detail.get("industry"))
    ]
    if not todo or backend is None:
        return
    lines = [s for it in todo for s in it.summary["sentences"]]
    try:
        marks = ns.tone(lines, backend)
    except Exception:  # noqa: BLE001 - no model, no tone: nothing is said about tone
        return
    if len(marks) != len(lines):
        return
    at = 0
    for it in todo:
        n = len(it.summary["sentences"])
        it.detail["summary"]["tone"] = marks[at : at + n]
        at += n


@dataclass
class CompanyCheck:
    ticker: str
    ok: bool = False
    error: str = ""
    since: str = ""
    notes: list[str] = field(default_factory=list)
    new_items: int = 0
    name: str = ""
    cik: str = ""
    sic: str = ""


def collect(
    co: Tracked, client: Any, ir: Any, since: str, until: str, stakes: dict[str, float] | None = None
) -> tuple[list[Item], list[str], dict[str, Any]]:
    """Read one company's sources: (items, notes, the company's EDGAR record). Raises when EDGAR's filing
    list cannot be read: then nothing is known about the window and nothing is returned."""
    from erw.ingest import industry_library as lib

    sub = client.submissions(co.cik, max_age_s=0)
    module = lib.module_for_sic(str(sub.get("sic") or ""))
    module_id = module.id if module else None
    rows, gap = filings_in_window(client, sub, since)
    notes = [gap] if gap else []
    items: list[Item] = []
    texts: list[str] = []
    skipped: Counter[str] = Counter()
    unread: Counter[str] = Counter()
    n8k = n4 = 0
    size = CompanySize(client, co.cik)
    stakes = dict(stakes or {})
    holder_rows: list[Row] = []
    for row in rows:
        form = row.form.upper()
        if form in ne.EIGHT_K:
            n8k += 1
            it, release = _eight_k(client, co, row, module_id, read=n8k <= MAX_8K)
            items.append(it)
            if release:
                texts.append(release)
        elif form in ne.INSIDER_FORMS:
            n4 += 1
            if n4 > MAX_FORM4:
                unread["Form 4"] += 1
                continue
            got, err = _insider_item(client, co, row, size)
            if got is not None:
                items.append(got)
            elif err:
                unread["Form 4"] += 1
                notes.append(f"A Form 4 filed {row.filed} could not be read ({err}): it is not listed.")
            else:
                skipped["Form 4 (no large open-market trade)"] += 1
        elif ne.holder_form(form):
            holder_rows.append(row)
        else:
            ev = ne.classify_filing(form, row.items)
            if ev is None:
                skipped[row.form] += 1
            else:
                items.append(_form_item(co, row, ev))
    if len(holder_rows) > MAX_HOLDER:
        unread["Schedule 13D/13G"] += len(holder_rows) - MAX_HOLDER
    # oldest first, so an amendment is compared with the holder's schedule before it
    for row in sorted(holder_rows[:MAX_HOLDER], key=lambda r: (r.filed, r.accession)):
        got, err = _holder_item(client, co, row, stakes)
        if got is not None:
            items.append(got)
        elif err:
            unread["Schedule 13D/13G"] += 1
            notes.append(f"A {row.form} filed {row.filed} could not be read ({err}): it is not listed.")
        else:
            skipped[f"{row.form} about another company"] += 1
    if size.why and any(i.kind == "insider_trade" for i in items):
        notes.append(f"Insider trades were ranked against fixed dollar thresholds: {size.why}.")
    for what, n in unread.items():
        if not any(what in x for x in notes) or n > 1:
            notes.append(
                f"{n} {what} filing(s) in the window were not read (more than one check reads, or EDGAR "
                "refused them): large trades or new holders among them are not listed."
            )
    if skipped:
        top = ", ".join(f"{n} × {f}" for f, n in skipped.most_common(5))
        notes.append(f"{sum(skipped.values())} routine filing(s) since {since} are not listed ({top}).")
    if ir is not None:
        found, status = _ir_items(client, ir, co, sub, texts, since, until, module_id)
        items += found
        notes.append(status)
    else:
        notes.append("Investor-relations site not read: the reader is turned off (ERW_IR_SITE=0).")
    return items, notes, sub


def check_company(
    session_factory: Any,
    co: Tracked,
    client: Any = None,
    ir: Any = None,
    *,
    now: datetime | None = None,
    tone_backend: Any = None,
) -> CompanyCheck:
    """Look for one company's news since its last successful check and store what is found. Never
    raises: a failure is stored as a failed check with the error, and the earlier successful check date
    is kept so the next check covers the gap."""
    now = now or utcnow()
    client = _client(client)
    with session_factory() as s:
        row = s.get(NewsCompanyRow, co.ticker)
        ok_at = row.ok_at if row is not None else None
        co.cik = co.cik or (row.cik if row is not None else "")
        co.name = co.name or (row.name if row is not None else "")
    chk = CompanyCheck(co.ticker, since=since_for(ok_at, now), name=co.name, cik=co.cik)
    with session_factory() as s:
        stored = [_to_item(r) for r in s.scalars(select(NewsItemRow).where(NewsItemRow.ticker == co.ticker))]
    # Insider and holder items ranked by an earlier version of the rules are read again, once.
    stale = [i.event_date for i in stored if i.kind in _RERANK and i.detail.get("rules") != RULES]
    if stale and ok_at is not None:
        chk.since = min(chk.since, min(stale))
    stakes: dict[str, float] = {}
    for it in sorted(stored, key=lambda i: i.event_date):
        if it.detail.get("holder") and it.detail.get("percent") is not None and it.event_date < chk.since:
            stakes[str(it.detail["holder"])] = float(it.detail["percent"])
    items: list[Item] = []
    try:
        if not co.cik:
            match, _others = lookup(client, co.ticker)
            if match is None:
                raise LookupError(f"SEC EDGAR lists no company under the ticker {co.ticker}")
            co.cik, co.name = match.cik, co.name or match.name
            chk.cik, chk.name = co.cik, co.name
        items, chk.notes, sub = collect(co, client, ir, chk.since, now.date().isoformat(), stakes)
        chk.name = chk.name or str(sub.get("name") or "")
        chk.sic = f"{sub.get('sic') or ''} {sub.get('sicDescription') or ''}".strip()
        chk.ok = True
    except Exception as exc:  # noqa: BLE001 - offline, EDGAR refused, an unknown ticker: "could not check"
        chk.ok, chk.error, items = False, f"{type(exc).__name__}: {exc}", []
    if chk.ok:
        keep, drop = merge(items, stored)
        keep += cluster_items(co, keep, [i for i in stored if i.item_id not in drop])
        have = {i.item_id for i in stored}
        fresh = [i for i in keep if i.item_id not in have]
        for it in keep:
            if it.source == IR and it.summary.get("status") == "pending" and ir is not None:
                _summarise_release(ir, it)
        # the first look at a company, or a second reading under new rules: older news is background
        if ok_at is None or stale:
            cut = (now - timedelta(days=FIRST_UNREAD_DAYS)).date().isoformat()
            for it in fresh:
                if it.event_date < cut:
                    it.read_at = now
        for it in fresh:
            _drop_headline_line(it)
        _add_tone(fresh, tone_backend)
        chk.new_items = len(fresh)
        _store_items(session_factory, keep, drop, now)
    _store_check(session_factory, chk, now)
    return chk


def _store_items(session_factory: Any, items: list[Item], drop: list[str], now: datetime) -> None:
    with session_factory.begin() as s:
        if drop:
            s.execute(delete(NewsItemRow).where(NewsItemRow.item_id.in_(drop)))
        for it in items:
            row = s.get(NewsItemRow, it.item_id)
            values = {
                "ticker": it.ticker,
                "kind": it.kind,
                "importance": it.importance,
                "headline": it.headline[:1000],
                "event_date": it.event_date,
                "source": it.source,
                "form": it.form,
                "accession": it.accession,
                "url": it.url,
                "detail": it.detail,
                "read_at": it.read_at,
                "dismissed_at": it.dismissed_at,
            }
            if row is None:
                s.add(NewsItemRow(item_id=it.item_id, found_at=it.found_at or now, **values))
            else:
                for k, v in values.items():
                    setattr(row, k, v)


def _store_check(session_factory: Any, chk: CompanyCheck, now: datetime) -> None:
    with session_factory.begin() as s:
        row = s.get(NewsCompanyRow, chk.ticker)
        if row is None:
            row = NewsCompanyRow(ticker=chk.ticker, cik="", name="", sic="", notes=[], since="")
            s.add(row)
        row.cik, row.name, row.sic = chk.cik or row.cik, chk.name or row.name, chk.sic or row.sic
        row.ok, row.error, row.checked_at = chk.ok, chk.error, now
        if chk.ok:
            # a failed check keeps the earlier window and notes: what was known then still stands
            row.ok_at, row.since, row.notes = now, chk.since, chk.notes


# ------------------------------------------------------------------ the whole check
def _default_ir() -> Any:
    if os.environ.get("ERW_IR_SITE", "1") == "0":
        return None
    from erw.ingest import ir_site

    return ir_site.default_reader()


def _default_tone() -> Any:
    if os.environ.get("ERW_NEWS_TONE", "1") == "0":
        return None
    try:
        from erw.nlp import finbert

        return finbert.default_backend() if finbert.available() else None
    except Exception:  # noqa: BLE001
        return None


_DEFAULT: Any = object()


def run_check(
    session_factory: Any,
    client: Any = None,
    ir: Any = _DEFAULT,
    *,
    now: Callable[[], datetime] = utcnow,
    only: str = "all",
    trigger: str = "schedule",
    tone_backend: Any = _DEFAULT,
) -> dict[str, Any]:
    """Check every tracked company (``only="failed"``: those whose last check failed) and record the run.
    Returns the run's record; ``{"skipped": ...}`` when another check is running."""
    if not _LOCK.acquire(blocking=False):
        return {"skipped": "a check is already running"}
    try:
        started = now()
        claim = get_state(session_factory, "running")
        if _alive(claim, started) and claim.get("pid") != os.getpid():
            return {"skipped": "a check is already running in another copy of the app"}
        companies = tracked(session_factory)
        if only == "failed":
            with session_factory() as s:
                bad = {r.ticker for r in s.scalars(select(NewsCompanyRow)) if not r.ok}
            companies = [c for c in companies if c.ticker in bad]
        record: dict[str, Any] = {
            "started": _iso(started),
            "trigger": trigger,
            "only": only,
            "companies": len(companies),
            "failed": [],
            "new_items": 0,
        }

        def beat(done: int, ticker: str = "") -> None:
            claim = {"pid": os.getpid(), "started": _iso(started), "beat": _iso(now())}
            set_state(
                session_factory, "running", {**claim, "done": done, "total": len(companies), "ticker": ticker}
            )

        beat(0)
        try:
            client = _client(client)
            ir = _default_ir() if ir is _DEFAULT else ir
            tone_backend = _default_tone() if tone_backend is _DEFAULT else tone_backend
            first_error = ""
            for n, co in enumerate(companies, 1):
                beat(n - 1, co.ticker)
                chk = check_company(session_factory, co, client, ir, now=now(), tone_backend=tone_backend)
                if chk.ok:
                    record["new_items"] += chk.new_items
                else:
                    record["failed"].append(co.ticker)
                    first_error = first_error or chk.error
            read = len(companies) - len(record["failed"])
            record["ok"] = read > 0 or not companies
            if not record["ok"]:
                record["error"] = f"none of the {len(companies)} companies could be read ({first_error})"
        except Exception as exc:  # noqa: BLE001 - recorded: the bubble shows the check failed
            record["ok"], record["error"] = False, f"{type(exc).__name__}: {exc}"
        finally:
            finished = now()
            record["finished"] = _iso(finished)
            set_state(session_factory, "last_run", record)
            if record.get("ok") and only == "all":
                set_state(session_factory, "last_ok", _iso(finished))
            set_state(session_factory, "running", None)
        return record
    finally:
        _LOCK.release()


def running(session_factory: Any, now: datetime | None = None) -> dict[str, Any] | None:
    """The check in progress ({done, total, ticker}), or None."""
    claim = get_state(session_factory, "running")
    return dict(claim) if _alive(claim, now or utcnow()) else None


# ------------------------------------------------------------------ what the bubble shows
@dataclass
class CompanyStatus:
    ticker: str
    name: str
    why: str
    watch: bool
    checked_at: datetime | None = None
    ok_at: datetime | None = None
    ok: bool | None = None  # None: never checked
    error: str = ""
    since: str = ""
    notes: list[str] = field(default_factory=list)

    def sentence(self) -> str:
        """The company's check in one sentence. A failed or missing check never reads as "no news"."""
        if self.ok is None:
            return "Not checked yet: its news is read at the next check."
        if not self.ok:
            last = (
                f" Last read successfully {self.ok_at:%Y-%m-%d %H:%M} UTC."
                if self.ok_at
                else " Never read successfully."
            )
            why = self.error or "no answer"
            return f"Could not be checked ({why}).{last} Nothing is said about news since then."
        return f"Checked {self.checked_at:%Y-%m-%d %H:%M} UTC, for filings and releases since {self.since}."


def statuses(session_factory: Any) -> list[CompanyStatus]:
    companies = tracked(session_factory)
    with session_factory() as s:
        rows = {r.ticker: r for r in s.scalars(select(NewsCompanyRow))}
    out = []
    for c in companies:
        r = rows.get(c.ticker)
        st = CompanyStatus(c.ticker, c.name or (r.name if r else ""), c.why, c.watch)
        if r is not None and r.checked_at is not None:
            st.checked_at, st.ok_at, st.ok = _aware(r.checked_at), _aware(r.ok_at), bool(r.ok)
            st.error, st.since, st.notes = r.error, r.since, list(r.notes or [])
        out.append(st)
    return out


def items(
    session_factory: Any, *, routine: bool = False, dismissed: bool = False, limit: int = 300
) -> list[Item]:
    """Stored items of tracked companies, newest first. ``routine``: include items below "major";
    ``dismissed``: include dismissed ones."""
    wanted = {c.ticker for c in tracked(session_factory)}
    if not wanted:
        return []
    q = select(NewsItemRow).where(NewsItemRow.ticker.in_(wanted))
    if not routine:
        q = q.where(NewsItemRow.importance >= ne.MAJOR_FROM)
    if not dismissed:
        q = q.where(NewsItemRow.dismissed_at.is_(None))
    q = q.order_by(NewsItemRow.event_date.desc(), NewsItemRow.importance.desc(), NewsItemRow.item_id).limit(
        limit
    )
    with session_factory() as s:
        return [_to_item(r) for r in s.scalars(q)]


def get_item(session_factory: Any, item_id_: str) -> Item | None:
    with session_factory() as s:
        row = s.get(NewsItemRow, item_id_)
        return _to_item(row) if row is not None else None


def unread_count(session_factory: Any) -> int:
    """Major items not yet read or dismissed, for companies still followed: the number on the badge.
    Three small queries, no payloads: this runs on every page's badge refresh."""
    with session_factory() as s:
        followed = {norm_ticker(t) for (t,) in s.execute(select(ResearchRunRow.ticker).distinct())}
        followed |= {t for (t,) in s.execute(select(NewsWatchRow.ticker))}
        followed.discard("")
        if not followed:
            return 0
        return int(
            s.scalar(
                select(func.count())
                .select_from(NewsItemRow)
                .where(
                    NewsItemRow.importance >= ne.MAJOR_FROM,
                    NewsItemRow.read_at.is_(None),
                    NewsItemRow.dismissed_at.is_(None),
                    NewsItemRow.ticker.in_(followed),
                )
            )
            or 0
        )


def mark_read(session_factory: Any, ids: list[str] | None = None, now: datetime | None = None) -> int:
    """Mark items read (all unread ones when ``ids`` is None). Returns how many changed."""
    with session_factory.begin() as s:
        q = select(NewsItemRow).where(NewsItemRow.read_at.is_(None))
        if ids is not None:
            q = q.where(NewsItemRow.item_id.in_(ids))
        rows = list(s.scalars(q))
        for r in rows:
            r.read_at = now or utcnow()
        return len(rows)


def mark_unread(session_factory: Any, item_id_: str) -> None:
    with session_factory.begin() as s:
        row = s.get(NewsItemRow, item_id_)
        if row is not None:
            row.read_at = None


def dismiss(session_factory: Any, item_id_: str, undo: bool = False, now: datetime | None = None) -> None:
    with session_factory.begin() as s:
        row = s.get(NewsItemRow, item_id_)
        if row is not None:
            row.dismissed_at = None if undo else (now or utcnow())
            row.read_at = row.read_at or (now or utcnow())


def status_line(session_factory: Any, now: datetime | None = None) -> tuple[str, bool]:
    """(when the news was last checked and how it went, whether that is a problem). Reads the stored
    run record and company rows: no network."""
    now = now or utcnow()
    last = last_run(session_factory)
    busy = running(session_factory, now)
    if busy is not None:
        at = f" ({busy.get('done', 0)} of {busy.get('total', 0)} companies read)" if busy.get("total") else ""
        return f"Checking for news now{at}…", False
    finished = _parse(last.get("finished"))
    if finished is None:
        return "The news has not been checked yet.", True
    when = f"{finished:%Y-%m-%d %H:%M} UTC"
    if not last.get("ok"):
        ok_at = _parse(get_state(session_factory, "last_ok"))
        before = f" The last successful check was {ok_at:%Y-%m-%d %H:%M} UTC." if ok_at else ""
        return (
            f"The last check ({when}) failed: {last.get('error') or 'no source could be read'}.{before} "
            "Nothing is said about news since then.",
            True,
        )
    failed = list(last.get("failed") or [])
    n = int(last.get("companies") or 0)
    if failed:
        return (
            f"Last check {when}: {n - len(failed)} of {n} companies read; could not be checked: "
            f"{', '.join(failed)}.",
            True,
        )
    return f"Last check {when}: all {n} compan{'y' if n == 1 else 'ies'} read.", False


__all__ = [
    "DAILY",
    "WEEKLY",
    "CompanyCheck",
    "CompanyStatus",
    "Item",
    "Tracked",
    "check_company",
    "collect",
    "dismiss",
    "filings_in_window",
    "frequency",
    "get_item",
    "items",
    "last_run",
    "lookup",
    "mark_read",
    "mark_unread",
    "merge",
    "norm_ticker",
    "plan",
    "run_check",
    "running",
    "same_event",
    "set_frequency",
    "since_for",
    "status_line",
    "statuses",
    "tracked",
    "unread_count",
    "watch_add",
    "watch_remove",
]
