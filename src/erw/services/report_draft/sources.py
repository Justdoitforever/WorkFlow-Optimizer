"""What the drafting engine reads, loaded once per agent run (the only module here that does I/O).

* the approved Stage 1-5 payloads, through the exhibit layer's :class:`ReportData` (history, forecast,
  valuation, Street estimates and broker views, reported KPIs, prices);
* the company's latest 10-K on SEC EDGAR, split into Item 1 (Business), Item 1A (Risk Factors), Item 7
  (MD&A) and the Competition passage, and its latest proxy statement (DEF 14A);
* the dates of its past earnings releases (8-K Item 2.02), for the next results date;
* the run's own uploaded documents (broker reports, call transcripts), with their page text.

A source that cannot be read is recorded in :attr:`Sources.problems` with the source and the error. The
sections that need it then say so and propose nothing from it: nothing is guessed in its place (the
owner's rule, AGENTS.md).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from erw.domain.models import StageId
from erw.services.report_draft.writer import Refs


@dataclass
class FilingDoc:
    form: str
    filed: str
    url: str
    accession: str = ""
    text: str = ""
    parts: dict[str, str] = field(default_factory=dict)  # 10-K: business, risk, mdna, competition

    @property
    def label(self) -> str:
        return f"{self.form} filed {self.filed}"


@dataclass
class Sources:
    company: str
    ticker: str
    as_of: date
    data: Any  # erw.exhibits.data.ReportData
    refs: Refs = field(default_factory=Refs)
    brief: dict[str, Any] = field(default_factory=dict)  # the approved Stage 1 brief
    tenk: FilingDoc | None = None
    proxy: FilingDoc | None = None
    earnings_dates: list[str] = field(default_factory=list)  # past 8-K Item 2.02 filing dates, ISO
    docs: list[dict[str, Any]] = field(default_factory=list)  # the run company's own documents
    problems: list[str] = field(default_factory=list)  # "<source>: <error>" for each unreadable source
    notes: list[str] = field(default_factory=list)  # figures left out on purpose, with the reason
    edgar_checked: bool = False  # EDGAR was asked (False: no ticker / CIK to ask with)
    # an earnings-update run: the filings it reacts to and the earlier approved run's history, forecast,
    # valuation and view (erw.services.update_run.context), plus this run's approved history; else None
    update: dict[str, Any] | None = None
    # the stock splits Stage 3 restated history for (erw.ingest.share_splits.note); "" when none
    share_basis_note: str = ""
    # growth that includes a deal: what Stage 4 started from and why (erw.engine.history.prefer_organic,
    # deal_notes), carried on the approved forecast's base year
    growth_notes: list[str] = field(default_factory=list)
    inherited: dict[str, Any] = field(default_factory=dict, repr=False)  # the approved payloads
    _short: dict[int, str] = field(default_factory=dict, repr=False, compare=False)

    @property
    def short(self) -> str:
        """The company's name as prose uses it ("Adobe Inc." -> "Adobe")."""
        from erw.services.report_draft.text import names_of

        names = [n for n in names_of(self.company, self.ticker) if not n.isupper() or len(n) > 5]
        name = names[-1] if names else (self.company or self.ticker or "The company")
        key = id(self.tenk)
        if key in self._short:
            return self._short[key]
        if self.tenk and names:
            # EDGAR's upper-case names come out as "Jpmorgan": use the casing the 10-K itself uses
            text = (self.tenk.parts.get("business") or "")[:20000]
            seen = re.findall(rf"\b{re.escape(name)}\b", text, flags=re.I)
            if seen and name not in seen:
                name = max(sorted(set(seen)), key=seen.count)
        self._short[key] = name
        return name

    def problem(self, source: str) -> str:
        """The recorded problem for a source ("10-K", "DEF 14A", "8-K"), or ""."""
        return next((p for p in self.problems if p.startswith(source)), "")


def load(
    run_id: str | None,
    inherited: dict[str, Any],
    view: dict[str, Any] | None = None,
    *,
    refs: Refs | None = None,
    context: dict[str, Any] | None = None,
    client: Any = None,
    edgar: bool = True,
) -> Sources:
    """Everything the drafting engine reads for one run. ``client``: a SecClient (default: the app's);
    ``edgar=False`` skips EDGAR (recorded as a problem, so nothing is drafted from it)."""
    from erw.exhibits import data as exdata

    brief = inherited.get(StageId.BRIEF.key) or {}
    company = brief.get("company") or {}
    ticker = str(company.get("ticker") or "").upper()
    if context is None:
        context = exdata.load_context(ticker, run_id) if ticker else {}
    d = exdata.gather(inherited, view or {}, **context)
    as_of = d.as_of_date()
    src = Sources(
        company=str(company.get("name") or ticker or ""),
        ticker=ticker,
        as_of=as_of,
        data=d,
        refs=refs or Refs(),
        brief=brief,
        inherited=inherited,
    )
    from erw.ingest import share_splits

    src.share_basis_note = share_splits.note((inherited.get(StageId.HISTORY.key) or {}).get("share_basis"))
    fc_base = ((inherited.get(StageId.FORECAST.key) or {}).get("schedules") or {}).get("base") or {}
    src.growth_notes = [str(n) for n in fc_base.get("growth_notes") or []]
    try:
        from erw.services import research_docs

        src.docs = research_docs.own_documents(run_id) if run_id else []
    except Exception as exc:  # noqa: BLE001 - a store problem is reported, not guessed around
        src.problems.append(f"Uploaded documents: could not be read ({type(exc).__name__}: {exc})")
    if run_id and str((view or {}).get("layout") or "") == "earnings_update":
        try:
            from erw.services import update_run

            src.update = update_run.context(run_id)
            if src.update is not None:
                src.update["history"] = inherited.get(StageId.HISTORY.key) or {}
        except Exception as exc:  # noqa: BLE001 - reported: the note then compares with nothing
            src.problems.append(f"Earlier approved run: could not be read ({type(exc).__name__}: {exc})")
    if edgar:
        read_edgar(src, company, client)
    else:
        src.problems.append("10-K: SEC EDGAR was not asked (offline)")
        src.problems.append("DEF 14A: SEC EDGAR was not asked (offline)")
    return src


_HEAD = {
    "business": (r"item\s*1\s*[.:\-–—]?\s*business\.?", r"item\s*1a\s*[.:\-–—]?\s*risk\s*factors\.?"),
    "risk": (
        r"item\s*1a\s*[.:\-–—]?\s*risk\s*factors\.?",
        r"item\s*(?:1b|1c|2)\s*[.:\-–—]?\s*[a-z][a-z ,]*\.?",
    ),
    "mdna": (
        r"item\s*7\s*[.:\-–—]?\s*management.s\s*discussion[^\n]{0,80}",
        r"item\s*(?:7a|8)\s*[.:\-–—]?\s*[a-z][^\n]{0,80}",
    ),
}


def tenk_parts(text: str) -> dict[str, str]:
    """Item 1, 1A and 7 of a 10-K and the Competition passage. A part starts at a heading that stands on
    its own line (a cross-reference such as 'see "Item 1A. Risk Factors," ...' inside a paragraph does
    not count) and runs to the next item heading; the longest such span wins (the table of contents is
    short). Falls back to the Stage 2 splitter where no standalone heading is found."""
    import re

    from erw.agents.stage2_sources import sections

    out = sections(text)
    for name, (start, end) in _HEAD.items():
        best = ""
        for m in re.finditer(rf"(?im)^[ \t]*{start}[ \t]*$", text):
            nxt = re.search(rf"(?im)^[ \t]*{end}[ \t]*$", text[m.end() :])
            span = text[m.start() : m.end() + (nxt.start() if nxt else min(len(text) - m.end(), 400_000))]
            if len(span) > len(best):
                best = span
        if len(best) > 2000:
            out[name] = best
    return out


def read_edgar(src: Sources, company: dict[str, Any], client: Any = None) -> None:
    """The latest 10-K and DEF 14A texts and past earnings-release dates, each failure recorded."""
    from erw.agents.stage2_sources import filing_text
    from erw.ingest.sec import SecError, filing_url, pad_cik

    query = str(company.get("cik") or company.get("ticker") or "").strip()
    if not query:
        src.problems.append("10-K: no ticker or CIK in the brief to look the company up on SEC EDGAR")
        src.problems.append("DEF 14A: no ticker or CIK in the brief to look the company up on SEC EDGAR")
        return
    try:
        if client is None:
            from erw.ingest.sec import default_client

            client = default_client()
        match = client.resolve(query)
        if match is None:
            raise SecError(f"no EDGAR company matches {query!r}")
        sub = client.submissions(match.cik)
    except Exception as exc:  # noqa: BLE001 - any EDGAR failure: report it, draft nothing from EDGAR
        msg = f"could not reach SEC EDGAR ({type(exc).__name__}: {exc})"
        src.problems += [f"10-K: {msg}", f"DEF 14A: {msg}", f"8-K: {msg}"]
        return
    src.edgar_checked = True
    cik = pad_cik(sub.get("cik") or match.cik)
    recent = (sub.get("filings") or {}).get("recent") or {}
    forms = list(recent.get("form") or [])

    def col(name: str, i: int) -> str:
        vals = recent.get(name) or []
        return str(vals[i]) if i < len(vals) and vals[i] is not None else ""

    def latest(*want: str) -> FilingDoc | None:
        for i, f in enumerate(forms):
            if f in want:
                acc = col("accessionNumber", i)
                return FilingDoc(
                    f, col("filingDate", i), filing_url(cik, acc, col("primaryDocument", i)), acc
                )
        return None

    src.earnings_dates = sorted(
        {col("filingDate", i) for i, f in enumerate(forms) if f == "8-K" and "2.02" in col("items", i)}
    )
    tenk = latest("10-K", "10-K405")
    if tenk is None:
        src.problems.append("10-K: SEC EDGAR lists no 10-K in the company's recent filings")
    else:
        try:
            text = filing_text(client, tenk.url, f"doc_{tenk.accession}")
            tenk.parts = tenk_parts(text)
            tenk.text = text  # the whole filing: Item 1C, Item 3 and the auditor's report (ESG section)
            if not tenk.parts.get("business"):
                src.problems.append(f"10-K: Item 1 (Business) was not found in the {tenk.label} text")
            src.tenk = tenk
        except Exception as exc:  # noqa: BLE001 - reported, never guessed around
            src.problems.append(f"10-K: could not read the {tenk.label} text ({type(exc).__name__}: {exc})")
    proxy = latest("DEF 14A")
    if proxy is None:
        src.problems.append("DEF 14A: SEC EDGAR lists no proxy statement in the company's recent filings")
    else:
        try:
            proxy.text = filing_text(client, proxy.url, f"doc_{proxy.accession}")
            src.proxy = proxy
        except Exception as exc:  # noqa: BLE001 - reported, never guessed around
            src.problems.append(
                f"DEF 14A: could not read the proxy statement filed {proxy.filed} ({type(exc).__name__}: "
                f"{exc})"
            )
