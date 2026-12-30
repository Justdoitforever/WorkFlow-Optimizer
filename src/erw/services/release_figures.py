"""What a company's latest earnings releases and filings say in figures, read once for the agents.

One call (:func:`read`) fetches the company's latest results 8-Ks from SEC EDGAR and reads, from their
press-release exhibits:

* **statements**: the income statement, balance sheet and cash flow rows of the newest release, for the
  periods the run does not hold yet (``erw.ingest.release_tables``: a row is used only when a comparative
  column equals a figure already filed), as Stage 3 fact rows marked "earnings release, unaudited";
* **KPIs**: the values of the industry's measures (``erw.ingest.kpi_values``, wordings from the industry
  library), from each of the latest releases and from the MD&A text of the latest annual and quarterly
  reports, each with its period end and source sentence;
* **guidance**: the newest release's guidance / targets / outlook (``erw.ingest.release_guidance``) in the
  shape of Stage 4's ``guidance_track``.

Who uses it: the Stage 3 agent ``sec-earnings-release`` (statements and KPIs) and the Stage 4 agent
``release-guidance`` (guidance); the earnings-update flow can call :func:`read` for the same result.

When EDGAR cannot be read the result carries ``error`` and nothing else: no figure is taken from anywhere
else. Everything a release prints that was not used is in ``left_out`` with the reason.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.ingest import earnings_release as er
from erw.ingest import kpi_values as kvv
from erw.ingest import release_guidance as rg
from erw.ingest import release_tables as rt
from erw.ingest.sec import SecClient, SecError, filing_url

RELEASES = 5  # a year of quarters and the same quarter a year earlier
ANNUAL_REPORTS = 2
QUARTERLY_REPORTS = 3

__all__ = ["Figures", "Release", "kpi_fact_rows", "read"]


@dataclass
class Release:
    accession: str
    filed: str
    exhibit: str
    url: str
    form: str = "8-K"
    period: rt.Period | None = None
    closes_year: bool = False
    facts: list[dict[str, Any]] = field(default_factory=list)
    kpis: list[kvv.Value] = field(default_factory=list)
    guidance: list[dict[str, Any]] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)

    @property
    def title(self) -> str:
        what = "Earnings release" if self.form == "8-K" else f"Form {self.form}"
        return f"{what} filed {self.filed} ({self.form} {self.accession})"

    @property
    def source(self) -> str:
        return f"{self.form} {self.accession} filed {self.filed}"


@dataclass
class Figures:
    releases: list[Release] = field(default_factory=list)  # newest first; then the filings read for KPIs
    notes: list[str] = field(default_factory=list)
    error: str = ""  # EDGAR could not be read: nothing was read, nothing is proposed

    @property
    def latest(self) -> Release | None:
        return next((r for r in self.releases if r.form == "8-K"), None)

    @property
    def facts(self) -> list[dict[str, Any]]:
        return [f for r in self.releases for f in r.facts]

    @property
    def kpis(self) -> list[tuple[Release, kvv.Value]]:
        """One value per measure and period: the newest document that states it."""
        seen: set[tuple[str, str, str]] = set()
        out = []
        for r in self.releases:
            for v in r.kpis:
                key = (v.key, v.kind, v.end)
                if key not in seen:
                    seen.add(key)
                    out.append((r, v))
        return out

    @property
    def guidance(self) -> list[dict[str, Any]]:
        latest = self.latest
        return list(latest.guidance) if latest else []


def _company_words(name: str) -> frozenset[str]:
    stop = {"inc", "corp", "corporation", "company", "co", "holdings", "group", "the", "plc", "ltd", "and"}
    return frozenset(w for w in re.findall(r"[a-z]+", name.lower()) if w not in stop and len(w) > 2)


def read(
    client: SecClient,
    cik: str,
    companyfacts: dict[str, Any],
    yardstick: list[dict[str, Any]],
    *,
    industry: str = "",
    company: str = "",
    segments: tuple[str, ...] = (),
    releases: int = RELEASES,
    filings: bool = True,
) -> Figures:
    """Read the company's latest releases (see the module text). ``yardstick``: fact rows for what the
    company has filed (the run's Stage 3 facts and the XBRL facts), which release rows are tied to.
    ``industry``: the industry-library module whose measures are read as KPIs ("" = none)."""
    from erw.ingest.kpi_templates import template_by_id
    from erw.ingest.xbrl import calendar

    out = Figures()
    try:
        sub = client.submissions(cik)
        fy_ends, q_ends = calendar(companyfacts, years=5, quarters=8)
        cal = rt.Calendar(tuple(fy_ends), tuple(q_ends))
        refs = er.result_filings(sub, releases)
        if not refs:
            out.notes.append("The company has filed no results 8-K (Item 2.02) that EDGAR lists.")
        known = rt.filed(yardstick, companyfacts)
        tpl = template_by_id(industry) if industry else None
        own = _company_words(company or str(sub.get("name") or ""))
        for n, ref in enumerate(refs):
            index = er._get(client, cik, ref.accession, f"{ref.accession}-index.htm")
            shown = [e for e in er.exhibits(index)]
            small = [e for e in shown if not e.size or e.size <= er.MAX_EXHIBIT_BYTES][: er.MAX_EXHIBITS]
            if n == 0:
                for e in shown:
                    if e not in small:
                        out.notes.append(
                            f"{e.type} {e.name} of the {ref.filed} release is not read "
                            f"({e.size / 1e6:.1f} MB: a financial supplement larger than the reader takes)."
                        )
            for e in small:
                html = er._get(client, cik, ref.accession, e.name)
                rel = Release(ref.accession, ref.filed, e.name, filing_url(cik, ref.accession, e.name))
                rel.period, rel.closes_year = rt.report_period(html, cal)
                upto = rel.period.end if rel.period else ""
                if n == 0:
                    if rel.period is None:
                        if e is small[0]:
                            out.notes.append(
                                f"The period the {ref.filed} release reports could not be read from "
                                f"{e.name}: its statements were not read."
                            )
                    elif rel.period.end <= known.latest:
                        out.notes.append(
                            f"The {ref.filed} release reports the period ended {rel.period.end}, which the "
                            "run already holds from a filing: its statements add nothing new."
                        )
                    else:
                        tables = rt.fin_tables(html, cal)
                        res = rt.tie(tables, known, upto)
                        rel.facts = rt.fact_rows(res, known, rel.source, rel.url)
                        rel.left_out += res.left_out
                        if not rel.facts and e is small[0]:
                            out.notes.append(
                                f"No statement row of the {ref.filed} release ({e.name}) could be tied to a "
                                "filed figure: nothing was read from its statements."
                            )
                    g = rg.read(html, cal, rel.period, tpl)
                    for row in g.rows:
                        row.update(
                            {"report_date": ref.filed, "doc_title": rel.title, "page": None, "cited_by": ""}
                        )
                    rel.guidance = g.rows
                    rel.left_out += [f"guidance: {x}" for x in g.left_out]
                if tpl is not None and rel.period is not None:
                    doc = kvv.Doc(rel.period, rel.closes_year, cal, own, segments)
                    got = kvv.read(html, tpl, doc, upto)
                    rel.kpis = got.values
                    rel.left_out += [f"KPI: {x}" for x in got.left_out]
                out.releases.append(rel)
        if tpl is not None and filings:
            out.releases += _filing_kpis(client, cik, sub, tpl, cal, own, segments, out.notes)
        if tpl is None:
            out.notes.append(
                "No industry module is set for this company, so no industry measures were looked for in "
                "the releases (the statements and the guidance were)."
            )
    except SecError as exc:
        return Figures(
            error=(
                f"SEC EDGAR could not be read ({exc}), so the earnings release was not read: no release "
                "figure, KPI or guidance is proposed, and nothing was filled in from another source."
            )
        )
    return out


def _filing_kpis(
    client: SecClient,
    cik: str,
    sub: dict[str, Any],
    tpl: Any,
    cal: rt.Calendar,
    own: frozenset[str],
    segments: tuple[str, ...],
    notes: list[str],
) -> list[Release]:
    """KPI values in the MD&A text of the latest annual and quarterly reports (their tables are not read).
    A report that cannot be fetched is named in ``notes`` and adds nothing; the others are still read."""
    from erw.agents.stage2_sources import filing_text
    from erw.ingest import filing_kpis as fk

    out = []
    for f in fk._pick_filings(sub, ANNUAL_REPORTS, QUARTERLY_REPORTS, 0):
        if not f["document"] or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", f["period"] or ""):
            continue
        accn = f["accession"]
        try:
            whole = filing_text(client, filing_url(cik, accn, f["document"]), f"doc_{accn}")
        except SecError as exc:
            notes.append(
                f"The {f['form']} for the period ended {f['period']} could not be read ({exc}): no KPI "
                "value was taken from it."
            )
            continue
        text = fk.mdna(whole, f["form"])
        if not text:
            continue
        annual = f["kind"] == "annual"
        period = rt.Period("FY" if annual else "Q", f["period"], "")
        filed = _filed_date(sub, accn)
        rel = Release(accn, filed, f["document"], filing_url(cik, accn, f["document"]), form=f["form"])
        rel.period = period
        got = kvv.read_text(text, tpl, kvv.Doc(period, False, cal, own, segments), period.end)
        rel.kpis = got.values
        rel.left_out = [f"KPI: {x}" for x in got.left_out]
        out.append(rel)
    return out


def _filed_date(sub: dict[str, Any], accession: str) -> str:
    recent = (sub.get("filings") or {}).get("recent") or {}
    for a, d in zip(recent.get("accessionNumber") or [], recent.get("filingDate") or [], strict=False):
        if a == accession:
            return str(d)
    return ""


UNITS = {"usd_m": ("USD", 1_000_000), "pct": ("pure", 1), "usd": ("USD/shares", 1), "count": ("count", 1)}


def kpi_fact_rows(figures: Figures, names: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Stage 3 fact rows for the KPI values (lines on the Segments & KPIs tab, ``doc.segments.<measure>``,
    the same lines an uploaded transcript's KPIs go to)."""
    rows = []
    for rel, v in figures.kpis:
        unit, scale = UNITS.get(v.unit, ("count", 1))
        slug = v.key.split(".", 1)[1]
        where = "table" if v.where == "table" else "text"
        rows.append(
            {
                "line_item": f"doc.segments.{slug}",
                "period": v.period,
                "value": v.value,
                "unit": unit,
                "scale": scale,
                "source": f"{rel.source}; {rel.exhibit} ({where}): “{v.quote[:200]}”; {rel.url}",
                "status": "approved",
                "line_label": (names or {}).get(v.key) or v.label,
                "statement": "segments",
                "parent": "",
                "kind": "stock" if v.kind == "I" else "flow",
                "style": "ratio" if unit == "pure" else "per_share" if unit == "USD/shares" else "item",
            }
        )
    return rows
