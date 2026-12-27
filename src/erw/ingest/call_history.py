"""Five years of a company's call material on SEC EDGAR, for the competitor scan. Free; SEC only.

What EDGAR holds, by filing:

* **8-K Item 2.02** (results): the earnings press release, and for some companies the CFO commentary,
  the prepared remarks or the call transcript itself, as EX-99 exhibits.
* **8-K Item 7.01** (Regulation FD): investor-day and conference material. Kept only when an exhibit is
  a transcript or prepared remarks; slide decks and other press releases are left out.
* **Form 425** (communications about a merger): companies often file the transcript of the deal call.
  Same rule: transcripts and prepared remarks only.

EDGAR's ``submissions`` file lists about the last 1,000 filings. A company that files a lot (a bank's
note offerings) runs through that in under a year, so the older pages it names (``filings.files``) are
read too, back to the start of the window. A page that cannot be read is reported with the date the
listing stops at; it is never taken to mean the company filed nothing before then.

Fetched files are cached under ``data/cache/sec/archive/<accession>/`` (shared with
:mod:`erw.ingest.earnings_release`); older submission pages are cached for 30 days (they do not change).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from erw.ingest import earnings_release as er
from erw.ingest.sec import SecClient, SecError, filing_url

PAGE_URL = "https://data.sec.gov/submissions/{name}"
PAGE_MAX_AGE_S = 30 * 86400
YEARS = 5
MAX_RESULTS = 28  # results 8-Ks read (five years is 20; a few more cover an 8-K/A or a pre-announcement)
MAX_OTHER = 40  # Item 7.01 and Form 425 filings read, newest first
RESULTS, REG_FD, MERGER = "results", "reg_fd", "merger"
WHY_LABEL = {RESULTS: "SEC 8-K Item 2.02", REG_FD: "SEC 8-K Item 7.01", MERGER: "SEC Form 425"}


@dataclass(frozen=True)
class HistoryRef:
    filed: str
    accession: str
    form: str
    why: str  # results | reg_fd | merger
    primary: str = ""


@dataclass
class Listing:
    refs: list[HistoryRef] = field(default_factory=list)
    listed_from: str = ""  # the oldest filing date the listing reached
    notes: list[str] = field(default_factory=list)
    complete: bool = True  # False when an older page could not be read


def _rows(page: dict[str, Any]) -> list[dict[str, str]]:
    forms = page.get("form") or []
    cols = ("form", "filingDate", "accessionNumber", "items", "primaryDocument")
    get = {c: page.get(c) or [""] * len(forms) for c in cols}
    return [{c: str(get[c][i] or "") for c in cols} for i in range(len(forms))]


def _why(row: dict[str, str]) -> str:
    form = row["form"].upper()
    items = [x.strip() for x in row["items"].split(",")]
    if form in er.FORMS and er.ITEM in items:
        return RESULTS
    if form in er.FORMS and "7.01" in items:
        return REG_FD
    if form == "425":
        return MERGER
    return ""


def since_date(years: int = YEARS, today: date | None = None) -> str:
    """The window's first day: ``years`` years back, plus a quarter so the oldest quarter's call is in."""
    day = today or date.today()
    return (day - timedelta(days=round(365.25 * years) + 92)).isoformat()


def listing(client: SecClient, submissions: dict[str, Any], since: str) -> Listing:
    """Every results 8-K, Item 7.01 8-K and Form 425 filed on or after ``since``, newest first."""
    filings = submissions.get("filings") or {}
    rows = _rows(filings.get("recent") or {})
    out = Listing()
    oldest = min((r["filingDate"] for r in rows if r["filingDate"]), default="")
    if oldest and oldest > since:
        for page in filings.get("files") or []:
            name = str(page.get("name") or "")
            if not name or str(page.get("filingTo") or "9999") < since:
                continue
            try:
                data = client.get_json(
                    PAGE_URL.format(name=name), "submissions_page_" + name[:-5], PAGE_MAX_AGE_S
                )
            except SecError as exc:
                out.complete = False
                out.notes.append(
                    f"SEC EDGAR's older filing list ({name}) could not be read ({exc}), so filings before "
                    f"{oldest} were not checked. That is not the same as there being none."
                )
                break
            more = _rows(data if isinstance(data, dict) else {})
            rows += more
            oldest = min([oldest, *(r["filingDate"] for r in more if r["filingDate"])])
            if oldest <= since:
                break
    out.listed_from = max(oldest, since) if oldest else ""
    seen: set[str] = set()
    for r in rows:
        why = _why(r)
        if not why or r["filingDate"] < since or r["accessionNumber"] in seen:
            continue
        seen.add(r["accessionNumber"])
        out.refs.append(
            HistoryRef(r["filingDate"], r["accessionNumber"], r["form"], why, r["primaryDocument"])
        )
    out.refs.sort(key=lambda x: x.filed, reverse=True)
    return out


# ------------------------------------------------------------------ reading one filing
_TRANSCRIPT_HINT = re.compile(r"\boperator\b", re.I)


def transcript_text(html: str) -> str:
    """A transcript exhibit as lines: every block kept (speaker lines are short), tables and the legal
    legend left out. :func:`erw.ingest.earnings_release.prose` would drop the short speaker lines."""
    parser = er._Prose()
    parser.feed(html)
    parser.close()
    out: list[str] = []
    for text, in_table in parser.blocks:
        text = text.strip()
        if not text or (in_table and len(text.split()) < 12) or er._LEGAL.search(text):
            continue
        if out and out[-1] == text:
            continue
        out.append(text)
    return "\n".join(out)


def _documents(index_html: str, ref: HistoryRef) -> list[er.Exhibit]:
    docs = er.exhibits(index_html)
    if ref.why == MERGER and ref.primary and not any(d.name == ref.primary for d in docs):
        docs.insert(0, er.Exhibit(type="425", name=ref.primary, description="Form 425"))
    return docs


def read(client: SecClient, cik: str, ref: HistoryRef, company: str = "") -> er.Material | None:
    """One filing's call material, or None when it has none worth reading (a slide deck, a non-results
    release). Raises :class:`SecError` when nothing was read because EDGAR refused or failed."""
    index = er._get(client, cik, ref.accession, f"{ref.accession}-index.htm")
    parts: list[er.Part] = []
    refused: SecError | None = None
    for ex in _documents(index, ref):
        if ex.size > er.MAX_EXHIBIT_BYTES or len(parts) >= er.MAX_EXHIBITS:
            continue
        try:
            raw = er._get(client, cik, ref.accession, ex.name)
        except SecError as exc:
            refused = exc
            continue
        html = ex.name.lower().endswith((".htm", ".html"))
        plain = er._TAG.sub(" ", raw) if html else raw
        if _TRANSCRIPT_HINT.search(plain) and er._QA.search(plain):
            text = transcript_text(raw) if html else raw
        else:
            text = er.prose(raw) if html else raw
        if len(text.split()) < 60:
            continue
        kind, label = er.exhibit_kind(ex, text)
        if ref.why != RESULTS and kind == er.RELEASE:
            continue  # a Regulation FD or merger press release: not call material
        parts.append(er.Part(label=label, kind=kind, text=text, url=filing_url(cik, ref.accession, ex.name)))
    if not parts:
        if refused is not None:
            raise refused
        return None
    rank = {er.TRANSCRIPT: 0, er.REMARKS: 1, er.RELEASE: 2}
    kind = min((p.kind for p in parts), key=lambda k: rank[k])
    period = (
        next((p for p in (er.period_of(part.text) for part in parts) if p), "") if ref.why == RESULTS else ""
    )
    what = " and ".join(dict.fromkeys(p.label.lower() for p in parts))
    source = (
        f"{company or 'Company'} {period + ' ' if period else ''}{what}, {ref.filed} ({WHY_LABEL[ref.why]})"
    )
    mat = er.Material(
        kind=kind,
        call_date=ref.filed,
        source=source,
        parts=parts,
        period=period,
        url=filing_url(cik, ref.accession),
        accession=ref.accession,
    )
    if ref.why == RESULTS and kind == er.RELEASE and not er.is_results(mat):
        return None
    return mat


@dataclass
class History:
    materials: list[er.Material] = field(default_factory=list)
    since: str = ""
    listed_from: str = ""
    notes: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)  # filing dates that could not be read
    read: int = 0  # filings looked at


def history(
    client: SecClient,
    cik: str,
    submissions: dict[str, Any],
    *,
    years: int = YEARS,
    company: str = "",
    today: date | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> History:
    """The company's call material on EDGAR over the last ``years`` years, newest first. Never raises
    for one filing: a filing EDGAR would not serve is listed in ``failed``. Raises :class:`SecError`
    only when every filing failed (EDGAR unreachable), so "could not read" is never "files nothing"."""
    since = since_date(years, today)
    lst = listing(client, submissions, since)
    results = [r for r in lst.refs if r.why == RESULTS][:MAX_RESULTS]
    others = [r for r in lst.refs if r.why != RESULTS][:MAX_OTHER]
    todo = sorted(results + others, key=lambda r: r.filed, reverse=True)
    out = History(since=since, listed_from=lst.listed_from, notes=list(lst.notes))
    last_error: SecError | None = None
    for n, ref in enumerate(todo, 1):
        if progress:
            progress(n, len(todo))
        out.read += 1
        try:
            mat = read(client, cik, ref, company)
        except SecError as exc:
            last_error = exc
            out.failed.append(ref.filed)
            continue
        if mat is not None:
            out.materials.append(mat)
    if todo and len(out.failed) == len(todo) and last_error is not None:
        raise last_error
    if out.failed:
        out.notes.append(
            f"{len(out.failed)} of {len(todo)} filings could not be read from SEC EDGAR "
            f"({', '.join(out.failed[:6])}{'…' if len(out.failed) > 6 else ''}); they are left out, not "
            "read as naming no one."
        )
    return out


__all__ = [
    "MERGER",
    "REG_FD",
    "RESULTS",
    "YEARS",
    "History",
    "HistoryRef",
    "Listing",
    "history",
    "listing",
    "read",
    "since_date",
    "transcript_text",
]
