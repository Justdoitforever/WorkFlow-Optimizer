"""Each company's own statements: its lines, order, headings and subtotals from its latest 10-K, with
values for every year and quarter shown (design: docs/design/stage3-company-statements.md, step 3).

* Structure: ``erw.ingest.filing.structure`` on the latest annual report (10-K / 20-F / 40-F).
* Lines whose concept is one of the standard lines (``erw.ingest.xbrl.LINE_ITEMS``) keep their standard
  key, so Stages 4 and 5 still find revenue, cash, debt ...; they take the company's label and place.
* Every other line becomes a company line ``co.<statement>.<prefix>.<concept>``.
* Values: companyfacts for us-gaap concepts (full history); company extension concepts
  (``nvda:...``) are only in the filings themselves, so they come from the XBRL instances of the latest
  annual reports and 10-Qs. Periods follow the same calendar as the standard lines
  (``erw.ingest.xbrl.calendar`` / ``select``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from erw.ingest.filing import (
    ANNUAL_FORMS,
    QUARTERLY_FORMS,
    FilingStructure,
    InstanceFact,
    StatementLine,
    filing_instance,
    filing_labels,
    latest_filings,
    structure,
)
from erw.ingest.sec import SecClient, SecError, filing_url, pad_cik
from erw.ingest.segments import Report, segments
from erw.ingest.xbrl import LINE_ITEMS, ReportedFact, _chosen, calendar, extract, select

FACE = {"income": "income", "balance": "balance", "cash_flow": "cash_flow"}
# a standard key's own statement (standard keys only replace company lines on that statement)
STD_STATEMENT = {
    **{
        k: "income"
        for k in ("revenue", "cogs", "gross_profit", "rd", "sga", "total_opex", "operating_income")
    },
    **{
        k: "income" for k in ("interest_expense", "other_income", "pretax_income", "income_tax", "net_income")
    },
    **{k: "income" for k in ("eps_diluted", "diluted_shares")},
    **{k: "cash_flow" for k in ("cfo", "capex", "da", "sbc", "buybacks", "dividends", "cfi", "cff")},
    **{
        k: "balance"
        for k in (
            "total_assets",
            "total_liabilities",
            "equity",
            "cash",
            "debt",
            "inventory",
            "receivables",
            "payables",
            "securities",
            "current_assets",
            "ppe",
            "goodwill",
            "intangibles",
            "current_liabilities",
            "current_debt",
            "long_term_debt",
        )
    },
}


def concept_keys() -> dict[str, str]:
    """us-gaap concept -> standard key. A concept listed for several keys goes to the key that lists it
    first (``LongTermDebtNoncurrent`` -> ``long_term_debt``, not the broader ``debt``)."""
    first: dict[str, str] = {}
    any_: dict[str, str] = {}
    for key, _label, concepts, _kind, _unit in LINE_ITEMS:
        for i, c in enumerate(concepts):
            name = f"us-gaap:{c}"
            if i == 0:
                first.setdefault(name, key)
            any_.setdefault(name, key)
    return {**any_, **first}


@dataclass
class CompanyLine:
    line_id: str
    statement: str
    label: str
    depth: int
    order: int
    style: str  # heading | item | subtotal | per_share | shares
    kind: str  # flow | stock
    concept: str
    standard: bool  # line_id is a standard key
    extension: bool
    parent: str = ""  # line_id of the nearest heading / subtotal above it in the filing
    sign: int = 1  # -1: the filing shows it negated (an outflow / decrease), so it displays in brackets
    merged: bool = False  # a company tag found to be a standard line (see _merge_standard)

    def as_line(self) -> dict[str, Any]:
        return {
            "line_id": self.line_id,
            "statement": self.statement,
            "label": self.label,
            "depth": self.depth,
            "order": self.order,
            "style": self.style,
            "kind": self.kind,
            "concept": self.concept,
            "sign": self.sign,
            "status": "approved",
        }


@dataclass
class CompanyStatements:
    filing: FilingStructure
    lines: dict[str, list[CompanyLine]] = field(default_factory=dict)  # statement -> lines in order
    facts: list[tuple[CompanyLine, ReportedFact]] = field(default_factory=list)  # company lines only
    reports: dict[str, str] = field(default_factory=dict)  # statement -> R-file URL
    notes: list[str] = field(default_factory=list)
    checks: dict[str, list[str]] = field(default_factory=dict)  # statement -> check sentences


def _company_id(statement: str, concept: str) -> str:
    prefix, _, name = concept.partition(":")
    return f"co.{statement}.{prefix}.{name}".lower()


def _unit_and_style(
    concept: str, gaap: dict[str, Any], inst_units: dict[str, str], total: bool
) -> tuple[str, str]:
    units = (
        set(gaap.get(concept.split(":", 1)[-1], {}).get("units", {}))
        if concept.startswith("us-gaap:")
        else set()
    )
    units |= {inst_units[concept]} if concept in inst_units else set()
    if "USD/shares" in units or any(u.endswith("/shares") for u in units):
        return "USD/shares", "per_share"
    if units == {"shares"}:
        return "shares", "shares"
    return "USD", "subtotal" if total else "item"


def _rows_from_instance(
    facts: list[InstanceFact], form: str, accn: str, filed: str
) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for f in facts:
        if f.dims:
            continue
        row: dict[str, Any] = {"end": f.end, "val": f.value, "form": form, "accn": accn, "filed": filed}
        if f.start:
            row["start"] = f.start
        out.setdefault(f.concept, []).append(row)
    return out


def company_statements(
    client: SecClient,
    cik: str | int,
    companyfacts: dict[str, Any],
    years: int = 5,
    quarters: int = 8,
    annual_reports: int = 3,
    quarterly_reports: int = 4,
) -> CompanyStatements:
    """The latest annual report's face statements as company lines, and values for the company lines."""
    c = pad_cik(cik)
    sub = client.submissions(c)
    annual = latest_filings(sub, ANNUAL_FORMS, n=annual_reports)
    if not annual:
        raise SecError("No 10-K / 20-F / 40-F in the company's recent filings")
    accn, form = annual[0]
    fs = structure(client, c, accn, form)
    out = CompanyStatements(fs)
    gaap = companyfacts.get("facts", {}).get("us-gaap", {})
    fy_ends, quarter_ends = calendar(companyfacts, years, quarters)
    std_facts = extract(companyfacts, years=years, quarters=quarters)
    std_of = standard_concepts(std_facts)
    std_values: dict[str, dict[tuple[str, str], float]] = {}
    for f in std_facts:
        std_values.setdefault(f.key, {})[(f.period_type, f.end)] = f.value

    # company extension concepts and segment (dimensional) facts are not in companyfacts: read them from
    # the filings' own instances
    recent = sub.get("filings", {}).get("recent", {})
    filed_on = dict(zip(recent.get("accessionNumber", []), recent.get("filingDate", []), strict=False))
    inst_rows: dict[str, list[dict[str, Any]]] = {}
    inst_units: dict[str, str] = {}
    loaded: list[Report] = []
    for r_accn, r_form in annual + latest_filings(sub, QUARTERLY_FORMS, n=quarterly_reports):
        try:
            inst = filing_instance(client, c, r_accn)
        except SecError as exc:
            out.notes.append(f"{r_form} {r_accn}: {exc}")
            continue
        loaded.append(Report(r_accn, r_form, filed_on.get(r_accn, ""), inst))
        for concept, rows in _rows_from_instance(inst, r_form, r_accn, filed_on.get(r_accn, "")).items():
            inst_rows.setdefault(concept, []).extend(rows)
        for fact in inst:
            inst_units.setdefault(fact.concept, fact.unit)

    for kind in FACE:
        st = fs.statement(kind)
        if st is None:
            out.notes.append(f"{fs.form} {accn} has no {kind.replace('_', ' ')} statement in its XBRL")
            continue
        out.reports[kind] = filing_url(c, accn, st.report) if st.report else fs.url
        used: set[str] = set()
        lines: list[CompanyLine] = []
        ids: dict[str, str] = {}  # concept -> line_id, for parents
        for ln in st.lines:
            line = _line(kind, ln, std_of, used, gaap, inst_units)
            if line is None:
                continue
            line.parent = ids.get(ln.parent, "")
            line.sign = -1 if ln.negated and line.style == "item" else 1
            ids[ln.concept] = line.line_id
            line.order = len(lines)
            lines.append(line)
            if line.standard or line.style == "heading":
                continue
            rows = (
                gaap.get(ln.concept.split(":", 1)[-1], {}).get("units", {})
                if ln.concept.startswith("us-gaap:")
                else {}
            )
            unit = (
                "USD/shares" if line.style == "per_share" else "shares" if line.style == "shares" else "USD"
            )
            cands = [(ln.concept, list(rows.get(unit, [])) + inst_rows.get(ln.concept, []))]
            chosen = _chosen(cands, line.line_id, line.label, line.kind, unit, c)
            for rf in select(chosen, line.kind, fy_ends, quarter_ends):
                out.facts.append((line, rf))
        _merge_standard(kind, lines, out.facts, std_values, used)
        out.lines[kind] = lines
    _add_segments(out, client, c, accn, loaded, fy_ends, quarter_ends, std_values)
    # merged lines keep their own figures for the periods the standard tag has none (JPM interest expense)
    out.facts = [
        (ln, f)
        for ln, f in out.facts
        if not ln.standard or (ln.merged and (f.period_type, f.end) not in std_values.get(ln.line_id, {}))
    ]
    return out


def _add_segments(
    out: CompanyStatements,
    client: SecClient,
    cik: str,
    accn: str,
    loaded: list[Report],
    fy_ends: list[str],
    quarter_ends: list[str],
    std_values: dict[str, dict[tuple[str, str], float]],
) -> None:
    """Segment / product / geography lines on the Segments & KPIs tab, as company lines."""
    try:
        labs = filing_labels(client, cik, accn)
    except SecError:
        labs = {}
    revenue = {end: v for (ptype, end), v in std_values.get("revenue", {}).items() if ptype == "FY"}
    seg = segments(loaded, labs, fy_ends, quarter_ends, cik, revenue)
    if not seg.lines:
        return
    by_id: dict[str, CompanyLine] = {}
    lines: list[CompanyLine] = []
    for i, s in enumerate(seg.lines):
        line = CompanyLine(
            s.line_id,
            "segments",
            s.label,
            s.depth,
            i,
            s.style,
            "flow",
            s.member or s.concept,
            False,
            not s.member.startswith(("us-gaap:", "srt:", "country:")) if s.member else False,
            parent=s.parent,
        )
        by_id[s.line_id] = line
        lines.append(line)
    out.lines["segments"] = lines
    out.facts.extend((by_id[s.line_id], f) for s, f in seg.facts)
    out.checks["segments"] = seg.checks
    out.reports.setdefault("segments", out.filing.url)


def standard_concepts(std_facts: list[ReportedFact]) -> dict[str, str]:
    """Concept -> standard key, only for the concepts the standard lines' values actually came from (a
    line tagged with a standard key's second-choice concept is a different figure, e.g. NVDA's
    "Other income, net" vs "Total other income, net")."""
    pref = concept_keys()
    keys: dict[str, set[str]] = {}
    for f in std_facts:
        keys.setdefault(f.concept, set()).add(f.key)
    return {c: pref[c] if pref.get(c) in ks else sorted(ks)[0] for c, ks in keys.items()}


def _merge_standard(
    statement: str,
    lines: list[CompanyLine],
    facts: list[tuple[CompanyLine, ReportedFact]],
    std_values: dict[str, dict[tuple[str, str], float]],
    used: set[str],
    tolerance: float = 0.001,
) -> None:
    """A company line with the same figures as a standard line the layout doesn't place yet is that
    standard line under another tag (JPMorgan's "Total net revenue" vs ``Revenues``): give it the
    standard key, so the forecast keeps reading it and the statement shows it once."""
    vals: dict[str, dict[tuple[str, str], float]] = {}
    for ln, f in facts:
        if ln.statement == statement and not ln.standard:
            vals.setdefault(ln.line_id, {})[(f.period_type, f.end)] = f.value
    renamed: dict[str, str] = {}
    for line in lines:
        if line.standard or line.style == "heading" or line.line_id not in vals:
            continue
        mine = vals[line.line_id]
        for key, theirs in std_values.items():
            if key in used or STD_STATEMENT.get(key) != statement:
                continue
            common = [p for p in mine if p in theirs]
            if len(common) >= 2 and all(
                abs(mine[p] - theirs[p]) <= tolerance * max(abs(theirs[p]), 1.0) for p in common
            ):
                renamed[line.line_id] = key
                line.line_id, line.standard, line.merged = key, True, True
                used.add(key)
                break
    for line in lines:
        line.parent = renamed.get(line.parent, line.parent)


def _line(
    statement: str,
    ln: StatementLine,
    std_of: dict[str, str],
    used: set[str],
    gaap: dict[str, Any],
    inst_units: dict[str, str],
) -> CompanyLine | None:
    kind = "stock" if statement == "balance" else "flow"
    if ln.abstract:
        return CompanyLine(
            _company_id(statement, ln.concept),
            statement,
            ln.label,
            ln.depth,
            0,
            "heading",
            kind,
            ln.concept,
            False,
            ln.extension,
        )
    std = std_of.get(ln.concept)
    if statement == "cash_flow" and ln.concept in ("us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss"):
        std = "cf_net_income"
    elif std and STD_STATEMENT.get(std) != statement:
        std = None
    if std in used:
        std = None
    _unit, style = _unit_and_style(ln.concept, gaap, inst_units, ln.total)
    if std:
        used.add(std)
        return CompanyLine(std, statement, ln.label, ln.depth, 0, style, kind, ln.concept, True, False)
    line_id = _company_id(statement, ln.concept)
    if line_id in used:
        return None  # the same concept twice on one statement (e.g. a total repeated): keep the first
    used.add(line_id)
    return CompanyLine(
        line_id, statement, ln.label, ln.depth, 0, style, kind, ln.concept, False, ln.extension
    )
