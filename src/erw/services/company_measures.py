"""The measures the company itself reports: the one place that says "the company reports it".

Design: docs/design/company-first-industry-fit.md, step 1. Whatever its industry code says, a measure the
company gives in its own filings, or states on its calls and in its decks, applies to it. This module
builds that list for a run from what the workbench already holds:

* **filings** (Stage 3 facts): segment / product / geography members with a revenue figure (``seg.*``),
  and every company line of its statements, including company-specific XBRL concepts (``kpi.*`` /
  ``fin.*``, named by the shared vocabulary :mod:`erw.ingest.kpi_vocab`);
* **Stage 3 lines the analyst accepted** from an import or an upload;
* **the company's own documents** in the run's store (earnings calls, conference transcripts, decks):
  the KPIs it states and the lines it guides on.

A broker's table is never a source here: brokers reprint figures and print the same rows for everyone.

Each measure keeps where it was seen. It is ``reported`` when a filing gives it, when it is a known
measure the company states, or when the company states it in two or more documents or periods; otherwise
``mentioned`` (one passing remark is not enough to switch a measure on).

* **what management names in its filings** (:mod:`erw.ingest.filing_kpis`, design step 2): the key
  metrics its 10-K / 10-Q MD&A names, the operating-measure rows of its tables there and in its earnings
  release, and the measures those texts state. Read from EDGAR when an agent runs (:func:`refresh_filings`)
  and cached per company; every other reader uses the cache.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from erw.ingest import kpi_vocab as kv

COMPANY_DOC_TYPES = ("earnings_call", "conference_transcript", "company_presentation")
SOURCE_LABEL = {
    "filing_segment": "segment in its filings",
    "filing_line": "line in its filings",
    "filing_extension": "company-specific line in its filings",
    "stage3": "Stage 3 line",
    "mdna_kpi": "named a key metric in its MD&A",
    "mdna_table": "table in its MD&A",
    "mdna_text": "stated in its MD&A",
    "release_kpi": "key metric in its earnings release",
    "release_table": "table in its earnings release",
    "release_text": "stated in its earnings release",
    "call": "earnings call",
    "transcript": "conference transcript",
    "deck": "company presentation",
}
FILING_SOURCES = (
    "filing_segment",
    "filing_line",
    "filing_extension",
    "mdna_kpi",
    "mdna_table",
    "release_kpi",
    "release_table",
)
STANDARD_PREFIXES = ("us-gaap", "srt", "dei", "ifrs-full", "country", "stpr")
REVENUE_CONCEPT = re.compile(r"revenue|sales", re.I)


@dataclass
class Sighting:
    source: str  # a SOURCE_LABEL key
    ref: str  # the filing line id, or the document's file name
    period: str = ""
    quote: str = ""
    page: int | None = None


@dataclass
class CompanyMeasure:
    key: str  # seg.<name> | kpi.<name> | fin.<name>
    label: str
    unit: str = ""
    segment: str = ""  # the member it belongs to ("" = the company as a whole)
    status: str = "mentioned"  # reported | mentioned
    sightings: list[Sighting] = field(default_factory=list)

    @property
    def periods(self) -> list[str]:
        return sorted({s.period for s in self.sightings if s.period})

    def why(self) -> str:
        """One line on where the company gives it."""
        kinds = list(dict.fromkeys(SOURCE_LABEL.get(s.source, s.source) for s in self.sightings))
        n = len(self.periods)
        return ", ".join(kinds) + (f" ({n} period{'s' if n != 1 else ''})" if n else "")

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "periods": self.periods, "why": self.why()}


def base_key(metric: str) -> str:
    """A measure's key without its growth suffix (growth of a measure is the same measure)."""
    return re.sub(r"_growth$", "", metric or "")


def _label_key(label: str) -> str:
    """The ``kpi.`` / ``fin.`` / ``seg.`` key a printed label gets ("" for a standard line or no measure)."""
    from erw.ingest import research_extract as rx

    std, _basis = rx.metric_of(label)
    if std.startswith(("kpi.", "seg.", "fin.")):
        return base_key(std)
    if std:
        return ""  # a standard line (revenue, EPS, margins): always applies, not part of this list
    return base_key(kv.canonical(label))


def _add(out: dict[str, CompanyMeasure], key: str, label: str, unit: str, segment: str, s: Sighting) -> None:
    if not key:
        return
    m = out.setdefault(key, CompanyMeasure(key, label, unit, segment))
    if not any((x.source, x.ref, x.period) == (s.source, s.ref, s.period) for x in m.sightings):
        m.sightings.append(s)


# ------------------------------------------------------------------ sources
def from_facts(facts: list[dict[str, Any]]) -> dict[str, CompanyMeasure]:
    """Measures in the run's Stage 3 facts (the company's filings, plus lines the analyst accepted)."""
    from erw.ingest import research_extract as rx
    from erw.ingest.company_identity import TOTAL_LIKE

    out: dict[str, CompanyMeasure] = {}
    for f in facts or []:
        item = str(f.get("line_item") or "")
        label = str(f.get("line_label") or "").strip()
        period = str(f.get("period") or "")
        unit = str(f.get("unit") or "")
        if not item or not label:
            continue
        parts = item.split(".")
        if item.startswith("co.segments."):
            # co.segments.<axis>.<concept>[.<prefix>.<member>]: a member line of the company's own XBRL
            member = re.split(r"\s*[:|–—]\s*|\s+-\s+", label)[0].strip()
            member = re.sub(r"\s*\[member\]\s*$|\s+member$", "", member, flags=re.I)
            concept = parts[3] if len(parts) > 3 else ""
            if len(parts) < 5 or TOTAL_LIKE.match(member) or not REVENUE_CONCEPT.search(concept):
                continue  # a heading, a total, or a segment's cost / profit line (not a measure name)
            slug = rx.segment_slug(member)
            if slug:
                _add(out, f"seg.{slug}", member, unit, member, Sighting("filing_segment", item, period))
        elif item.startswith("co.") and len(parts) >= 4:
            # co.<statement>.<prefix>.<concept>: a company line of its own statements
            source = "filing_line" if parts[2] in STANDARD_PREFIXES else "filing_extension"
            _add(out, _label_key(label), label, unit, "", Sighting(source, item, period))
        elif f.get("statement") == "segments" or item.startswith(("doc.", "imp.", "user.")):
            # a Segments & KPIs line the analyst accepted from an upload or an import
            _add(out, _label_key(label), label, unit, "", Sighting("stage3", item, period))
    return out


def from_documents(recs: list[dict[str, Any]]) -> dict[str, CompanyMeasure]:
    """Measures the company states in its own documents (calls, transcripts, decks) in the run's store."""
    out: dict[str, CompanyMeasure] = {}
    kinds = {"earnings_call": "call", "conference_transcript": "transcript", "company_presentation": "deck"}
    for rec in recs or []:
        source = kinds.get(rec.get("doc_type", ""))
        if not source:
            continue
        ref = rec.get("filename") or rec.get("doc_id", "")
        for st in rec.get("statements") or []:
            key = base_key(str(st.get("metric") or ""))
            if not key.startswith(("kpi.", "seg.", "fin.")):
                continue
            _add(
                out,
                key,
                str(st.get("label") or key),
                str(st.get("unit") or ""),
                "",
                Sighting(
                    source, ref, str(st.get("period") or ""), str(st.get("quote") or ""), st.get("page")
                ),
            )
    return out


def from_filings(found: list[Any]) -> dict[str, CompanyMeasure]:
    """Measures management names, tabulates or states in its MD&A and earnings releases
    (:class:`erw.ingest.filing_kpis.Found`)."""
    out: dict[str, CompanyMeasure] = {}
    suffix = {"named": "kpi", "table": "table", "stated": "text"}
    for f in found or []:
        source = ("mdna" if f.source == "mdna" else "release") + "_" + suffix.get(f.kind, "text")
        ref = f"{f.form} {f.accession}".strip()
        _add(out, base_key(f.key), f.label, "", "", Sighting(source, ref, f.period, f.quote))
    return out


def build(
    facts: list[dict[str, Any]] | None = None,
    recs: list[dict[str, Any]] | None = None,
    found: list[Any] | None = None,
) -> list[CompanyMeasure]:
    """The company's measure set from its Stage 3 facts, its own documents and what its filings name
    (``found``), reported ones first."""
    merged = from_facts(facts or [])
    for part in (from_filings(found or []), from_documents(recs or [])):
        for key, m in part.items():
            if key in merged:
                for s in m.sightings:
                    _add(merged, key, m.label, m.unit, m.segment, s)
            else:
                merged[key] = m
    for m in merged.values():
        filed = any(s.source in FILING_SOURCES or s.source == "stage3" for s in m.sightings)
        known = kv.family_of(m.key) is not None or m.key.startswith("seg.")
        seen = {(s.ref, s.period) for s in m.sightings}
        m.status = "reported" if filed or known or len(seen) >= 2 else "mentioned"
    return sorted(merged.values(), key=lambda m: (m.status != "reported", m.key))


def reported_keys(measures: list[CompanyMeasure]) -> set[str]:
    return {m.key for m in measures if m.status == "reported"}


# ------------------------------------------------------------------ for a run
def _parts(run_id: str | None, session_factory: Any = None) -> dict[str, dict[str, Any]]:
    """The run's stage payloads ({} when the run or the database is absent)."""
    if not run_id:
        return {}
    try:
        if session_factory is None:
            from erw.config import settings
            from erw.db.session import get_sessionmaker

            url = settings().db_url
            if url.startswith("sqlite:///") and not Path(url.removeprefix("sqlite:///")).exists():
                return {}  # no database yet: never create one just to look
            session_factory = get_sessionmaker()
        from erw.services.company_context import run_payloads

        return run_payloads(session_factory, run_id)
    except Exception:  # noqa: BLE001 - no run context means "filings not known"
        return {}


def stage3_facts(run_id: str | None, session_factory: Any = None) -> list[dict[str, Any]]:
    """The run's Stage 3 facts (approved, else the latest draft); [] when the run or database is absent."""
    return list((_parts(run_id, session_factory).get("history") or {}).get("facts") or [])


def _cik(company: dict[str, Any], ticker: str, client: Any) -> str:
    cik = str(company.get("cik") or "").strip()
    if cik:
        return cik
    tk = str(company.get("ticker") or ticker or "").strip()
    match = client.resolve(tk) if tk else None
    return str(match.cik) if match else ""


def filing_found(run_id: str | None, session_factory: Any = None, client: Any = None) -> list[Any]:
    """What the company's filings name (the cache :func:`refresh_filings` wrote); no network for the
    filings themselves. [] when the run has no SEC company or nothing was read yet."""
    parts = _parts(run_id, session_factory)
    if not parts:
        return []
    try:
        from erw.ingest import filing_kpis as fk
        from erw.ingest.sec import default_client

        client = client or default_client()
        company = (parts.get("brief") or {}).get("company") or {}
        cik = _cik(company, str((parts.get("run") or {}).get("ticker") or ""), client)
        return fk.cached(client, cik) if cik else []
    except Exception:  # noqa: BLE001 - offline or not an SEC filer: the other sources still count
        return []


def refresh_filings(company: dict[str, Any], ticker: str = "", client: Any = None) -> tuple[list[Any], str]:
    """Read the company's latest 10-K, 10-Qs and earnings releases for the KPIs it names (EDGAR; cached,
    and re-read only when a new filing has arrived). Returns (found, note); the note says why nothing
    could be read ("" when fine). ``company``: the brief's company ({cik, ticker, name})."""
    try:
        from erw.ingest import filing_kpis as fk
        from erw.ingest.sec import default_client

        client = client or default_client()
        cik = _cik(company, ticker, client)
        if not cik:
            return (
                [],
                "The company was not found on SEC EDGAR, so the key metrics in its filings were not read.",
            )
        return fk.refresh(client, cik), ""
    except Exception as exc:  # noqa: BLE001 - shown to the analyst; the run goes on without it
        return [], f"The key metrics in the company's filings could not be read ({str(exc)[:160]})."


def for_run(
    run_id: str | None,
    *,
    facts: list[dict[str, Any]] | None = None,
    base: Path | None = None,
    session_factory: Any = None,
) -> list[CompanyMeasure]:
    """The measure set of a run. ``facts``: its Stage 3 facts when the caller has them (an agent's
    context); otherwise they are read from the run's stage outputs."""
    from erw.services import research_docs as docs

    if facts is None:
        facts = stage3_facts(run_id, session_factory)
    found = filing_found(run_id, session_factory) if base is None else []
    return build(facts, docs.own_documents(run_id, base, with_text=False), found)


__all__ = [
    "COMPANY_DOC_TYPES",
    "CompanyMeasure",
    "Sighting",
    "base_key",
    "build",
    "filing_found",
    "for_run",
    "from_documents",
    "from_facts",
    "from_filings",
    "refresh_filings",
    "reported_keys",
    "stage3_facts",
]
