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

import re
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from erw.ingest.filing import (
    ANNUAL_FORMS,
    QUARTERLY_FORMS,
    FilingStructure,
    InstanceFact,
    Statement,
    StatementLine,
    filing_instance,
    filing_labels,
    latest_filings,
    structure,
)
from erw.ingest.model_tags import NON_GAAP, model_key
from erw.ingest.sec import SecClient, SecError, filing_url, pad_cik
from erw.ingest.segments import Report, clean_label, segments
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
    # the calculation linkbase: the line this one adds into (a line id) and with which weight (+1 / -1)
    calc_parent: str = ""
    weight: float = 0.0
    model_key: str = ""  # the model input this line feeds (erw.ingest.model_tags), "" for none
    dims: dict[str, str] = field(default_factory=dict)  # axis -> member, for a face-statement member line
    historic: bool = False  # shown only in an earlier annual report (its years need it to add up)
    # how an earlier annual report added up a subtotal this line is part of: [{set, parent, weight}]
    calc_alt: list[dict[str, Any]] = field(default_factory=list)

    def tags(self) -> dict[str, Any]:
        """The additive fields a line and its facts carry (only those set)."""
        out: dict[str, Any] = {}
        if self.calc_parent:
            out["calc_parent"], out["weight"] = self.calc_parent, self.weight
        if self.model_key:
            out["model_key"] = self.model_key
            if self.model_key in NON_GAAP:
                out["non_gaap"] = True
        if self.dims:
            out["dims"] = dict(self.dims)
        if self.calc_alt:
            out["calc_alt"] = [dict(a) for a in self.calc_alt]
        return out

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
            **self.tags(),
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


def _member_id(statement: str, concept: str, member: str) -> str:
    """``co.income.m.us-gaap.revenues.adbe.subscriptionrevenuemember``."""
    return f"co.{statement}.m.{concept.replace(':', '.')}.{member.replace(':', '.')}".lower()


def _days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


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
    annual_reports: int | None = None,  # default: years - 1 (a 10-K shows two balance sheets)
    quarterly_reports: int = 8,  # each 10-Q gives its quarter and the prior year's: 8 quarters
) -> CompanyStatements:
    """The latest annual report's face statements as company lines, and values for the company lines."""
    c = pad_cik(cik)
    sub = client.submissions(c)
    filed_on = _filed_dates(sub, companyfacts)
    annual = _latest(sub, companyfacts, ANNUAL_FORMS, annual_reports or max(years - 1, 1), filed_on)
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
    inst_rows: dict[str, list[dict[str, Any]]] = {}
    inst_units: dict[str, str] = {}
    dim_rows: dict[tuple[str, str, str], list[dict[str, Any]]] = {}  # (concept, axis, member) -> rows
    loaded: list[Report] = []
    for r_accn, r_form in annual + _latest(sub, companyfacts, QUARTERLY_FORMS, quarterly_reports, filed_on):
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
            if len(fact.dims) == 1:
                row = {"end": fact.end, "val": fact.value, "form": r_form, "accn": r_accn}
                row["filed"] = filed_on.get(r_accn, "")
                if fact.start:
                    row["start"] = fact.start
                dim_rows.setdefault((fact.concept, *fact.dims[0]), []).append(row)
    try:
        labs = filing_labels(client, c, accn)
    except SecError as exc:
        labs = {}
        out.notes.append(f"{fs.form} {accn}: labels not read ({exc}); member names are spelled out")

    by_lower: dict[str, list[str]] = {}
    for concept in inst_rows:
        by_lower.setdefault(concept.lower(), []).append(concept)

    # the earlier annual reports' statements: lines the company showed then but no longer shows (a
    # noncontrolling interest bought out, a discontinued item) are needed for those years to add up
    older: list[FilingStructure] = []
    for o_accn, o_form in annual[1:]:
        try:
            older.append(structure(client, c, o_accn, o_form))
        except SecError as exc:
            out.notes.append(
                f"{o_form} {o_accn}: statement layout not read ({exc}); lines shown only in that year's "
                "filing are missing, so its subtotals may not add up"
            )

    for kind in FACE:
        st = fs.statement(kind)
        if st is None:
            out.notes.append(f"{fs.form} {accn} has no {kind.replace('_', ' ')} statement in its XBRL")
            continue
        out.reports[kind] = filing_url(c, accn, st.report) if st.report else fs.url
        earlier = [(o.accession, o.statement(kind)) for o in older]
        filed, historic = _merged_lines(st, [old for _, old in earlier])
        used: set[str] = set()
        lines: list[CompanyLine] = []
        ids: dict[str, str] = {}  # concept -> line_id, for parents
        # the cash flow's net income is the parent's (NetIncomeLoss) when shown; including noncontrolling
        # interests (ProfitLoss) only when that is the one shown
        shown = {ln.concept for ln in filed}
        cf_net_income = "us-gaap:NetIncomeLoss" if "us-gaap:NetIncomeLoss" in shown else "us-gaap:ProfitLoss"
        for ln in filed:
            line = _line(kind, ln, std_of, used, gaap, inst_units, cf_net_income)
            if line is None:
                continue
            line.parent = ids.get(ln.parent, "")
            line.sign = -1 if ln.negated and line.style == "item" else 1
            line.historic = ln.concept in historic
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
            # the same tag in another letter case (a company recasing its own tag) is the same line
            same = [k for k in by_lower.get(ln.concept.lower(), [ln.concept])]
            cands = [(ln.concept, list(rows.get(unit, [])) + [r for k in same for r in inst_rows.get(k, [])])]
            chosen = _chosen(cands, line.line_id, line.label, line.kind, unit, c)
            for rf in select(chosen, line.kind, fy_ends, quarter_ends):
                out.facts.append((line, rf))
        lines = _with_members(
            kind, st.members, lines, dim_rows, inst_rows, labs, fy_ends, quarter_ends, c, out
        )
        _merge_standard(kind, lines, out.facts, std_values, used)
        lines, aliases = _drop_retagged(lines, out, std_values)
        _calc_and_tags(kind, st, lines, [(a, old) for a, old in earlier if old is not None], aliases)
        out.lines[kind] = lines
    _add_segments(out, labs, loaded, fy_ends, quarter_ends, std_values)
    # merged lines keep their own figures for the periods the standard tag has none (JPM interest expense)
    out.facts = [
        (ln, f)
        for ln, f in out.facts
        if not ln.standard or (ln.merged and (f.period_type, f.end) not in std_values.get(ln.line_id, {}))
    ]
    return out


def _filed_dates(sub: dict[str, Any], companyfacts: dict[str, Any]) -> dict[str, str]:
    """Accession -> filing date, from the submissions list and from companyfacts."""
    recent = sub.get("filings", {}).get("recent", {})
    out = dict(zip(recent.get("accessionNumber", []), recent.get("filingDate", []), strict=False))
    for _concept, body in companyfacts.get("facts", {}).get("us-gaap", {}).items():
        for rows in (body.get("units") or {}).values():
            for r in rows:
                if r.get("accn") and r.get("filed"):
                    out.setdefault(str(r["accn"]), str(r["filed"]))
    return out


def _latest(
    sub: dict[str, Any],
    companyfacts: dict[str, Any],
    forms: tuple[str, ...],
    n: int,
    filed_on: dict[str, str],
) -> list[tuple[str, str]]:
    """The latest ``n`` filings of ``forms``, newest first. The submissions list holds only the last
    ~1,000 filings, which for a company filing many prospectuses (a bank) is a few months: companyfacts
    names the filing behind every figure, so the earlier 10-Ks and 10-Qs are found there."""
    found = dict(latest_filings(sub, forms, n=n))
    if len(found) < n:
        for _concept, body in companyfacts.get("facts", {}).get("us-gaap", {}).items():
            for rows in (body.get("units") or {}).values():
                for r in rows:
                    if r.get("form") in forms and r.get("accn"):
                        found.setdefault(str(r["accn"]), str(r["form"]))
    ranked = sorted(found.items(), key=lambda kv: filed_on.get(kv[0], ""), reverse=True)
    return ranked[:n]


def _merged_lines(latest: Statement, older: list[Statement | None]) -> tuple[list[StatementLine], set[str]]:
    """The latest statement's lines plus each line only an earlier annual report showed, placed after the
    line it followed there (and under the same heading when that is still shown), and the concepts that
    came from earlier reports only."""
    lines = list(latest.lines)
    historic: set[str] = set()
    for old in older:
        if old is None:
            continue
        for i, ol in enumerate(old.lines):
            # concepts compare without case: a company may recase its own tag between years
            concepts = [ln.concept.lower() for ln in lines]
            if ol.concept.lower() in concepts or ol.abstract:
                continue
            anchor = next(
                (
                    old.lines[j].concept.lower()
                    for j in range(i - 1, -1, -1)
                    if old.lines[j].concept.lower() in concepts
                ),
                "",
            )
            pos = concepts.index(anchor) + 1 if anchor else 0
            parent = next((ln.concept for ln in lines if ln.concept.lower() == ol.parent.lower()), "")
            depth = next((ln.depth + 1 for ln in lines if ln.concept == parent), 0) if parent else 0
            lines.insert(pos, replace(ol, parent=parent, depth=depth))
            historic.add(ol.concept)
    return [replace(ln, order=i) for i, ln in enumerate(lines)], historic


def _drop_retagged(
    lines: list[CompanyLine],
    out: CompanyStatements,
    std_values: dict[str, dict[tuple[str, str], float]],
) -> tuple[list[CompanyLine], dict[str, CompanyLine]]:
    """An earlier report's line whose figures equal a line still shown in every period both have is that
    line under its old tag (pre-tax income tagged two ways over the years): keep the current one. Also
    returns old concept -> the line kept for it, so earlier reports' subtotals still find their lines."""
    vals: dict[str, dict[tuple[str, str], float]] = {k: dict(v) for k, v in std_values.items()}
    for ln, f in out.facts:
        vals.setdefault(ln.line_id, {})[(f.period_type, f.end)] = f.value
    current = [ln for ln in lines if not ln.historic and ln.style != "heading"]
    drop: set[str] = set()
    aliases: dict[str, CompanyLine] = {}
    moved: dict[str, CompanyLine] = {}  # current line id -> the standard line that takes its place
    into: dict[str, CompanyLine] = {}  # dropped line id -> the line that keeps its figures
    for ln in lines:
        mine = vals.get(ln.line_id, {})
        if not ln.historic or not mine:
            continue
        for o in current:
            theirs = vals.get(o.line_id, {})
            common = [p for p in mine if p in theirs]
            if (
                o.line_id in drop
                or not common
                or not any(mine[p] for p in common)  # all zero says nothing
                or not all(abs(mine[p] - theirs[p]) <= 1e-6 * max(abs(mine[p]), 1.0) for p in common)
            ):
                continue
            if ln.standard and not o.standard:
                # the standard line (which the forecast reads) stays, with the current label and place
                ln.label, ln.depth, ln.parent, ln.historic = o.label, o.depth, o.parent, False
                drop.add(o.line_id)
                aliases[o.concept] = ln
                moved[o.line_id] = ln
                into[o.line_id] = ln
                ln.merged = True  # its figures under the newer tag fill the years the standard tag lacks
            else:
                drop.add(ln.line_id)
                aliases[ln.concept] = o
                into[ln.line_id] = o
            break
    if drop:
        # the dropped tag's figures fill the periods the kept line has none for (older years)
        kept_facts: list[tuple[CompanyLine, ReportedFact]] = []
        for ln, f in out.facts:
            if ln.line_id not in drop:
                kept_facts.append((ln, f))
                continue
            target = into.get(ln.line_id)
            if target is not None and (f.period_type, f.end) not in vals.get(target.line_id, {}):
                vals.setdefault(target.line_id, {})[(f.period_type, f.end)] = f.value
                kept_facts.append((target, f))
        out.facts = kept_facts
    kept: list[CompanyLine] = []
    for ln in lines:
        if ln.line_id in moved:
            kept.append(moved[ln.line_id])
        elif ln.line_id not in drop and ln not in moved.values():
            kept.append(ln)
    renamed = {old: new.line_id for old, new in moved.items()}
    for i, ln in enumerate(kept):
        ln.order = i
        ln.parent = renamed.get(ln.parent, ln.parent)
    return kept, aliases


def _with_members(
    statement: str,
    members: dict[str, list[str]],
    lines: list[CompanyLine],
    dim_rows: dict[tuple[str, str, str], list[dict[str, Any]]],
    inst_rows: dict[str, list[dict[str, Any]]],
    labs: dict[str, dict[str, str]],
    fy_ends: list[str],
    quarter_ends: list[str],
    cik: str,
    out: CompanyStatements,
    tolerance: float = 0.005,
) -> list[CompanyLine]:
    """A face statement's member lines (ADBE: Subscription / Product / Services and other under Revenue;
    COST: net sales and membership fees) right under the line they split. A split is shown only when its
    members add up to the line's own figure for the latest fiscal year: anything else (consolidated VIEs
    shown beside the total, a partial "of which") is not a split of the line, so it is left out."""
    if not members or not fy_ends:
        return lines
    latest = fy_ends[-1]
    kind = "stock" if statement == "balance" else "flow"

    def latest_value(rows: list[dict[str, Any]]) -> float | None:
        vals = [
            float(r["val"])
            for r in sorted(rows, key=lambda r: str(r.get("filed", "")))
            if r["end"] == latest
            and (kind == "stock" or 350 <= _days(str(r.get("start") or latest), latest) <= 380)
        ]
        return vals[-1] if vals else None

    result: list[CompanyLine] = []
    for line in lines:
        result.append(line)
        if line.style not in ("item", "subtotal"):
            continue
        total = latest_value(inst_rows.get(line.concept, []))
        if total is None:
            continue
        for axis, ms in members.items():
            shown = [
                (m, v)
                for m in ms
                if (v := latest_value(dim_rows.get((line.concept, axis, m), []))) is not None
            ]
            if len(shown) < 2 or abs(sum(v for _, v in shown) - total) > tolerance * max(abs(total), 1.0):
                continue
            for m, _v in shown:
                known = labs.get(m, {})
                label = clean_label(
                    known.get("terseLabel")
                    or known.get("label")
                    or re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", m.split(":", 1)[-1].removesuffix("Member"))
                )
                ml = CompanyLine(
                    _member_id(statement, line.concept, m),
                    statement,
                    label,
                    line.depth + 1,
                    0,
                    "item",
                    kind,
                    line.concept,
                    False,
                    not m.startswith(("us-gaap:", "srt:", "country:")),
                    parent=line.line_id,
                    sign=line.sign,
                    calc_parent=line.line_id,
                    weight=1.0,
                    dims={axis: m},
                )
                result.append(ml)
                rows = dim_rows[(line.concept, axis, m)]
                chosen = _chosen([(line.concept, rows)], ml.line_id, label, kind, "USD", cik)
                out.facts.extend((ml, rf) for rf in select(chosen, kind, fy_ends, quarter_ends))
            break  # one split per line: the first axis whose members add up to it
    for i, ln in enumerate(result):
        ln.order = i
    return result


def _calc_and_tags(
    statement: str,
    latest: Statement,
    lines: list[CompanyLine],
    earlier: list[tuple[str, Statement]] | None = None,
    aliases: dict[str, CompanyLine] | None = None,
) -> None:
    """Each line's calculation parent (as a line id) and weight from the latest report's calculation
    linkbase, and the model key it feeds. Only subtotals whose children are all on the statement get
    calculation children (diluted shares = basic + dilutive securities, the latter only in a note, is not
    checked here). Where an earlier report added a subtotal up differently (net income before a
    noncontrolling interest was bought out), its way is kept as ``calc_alt`` so those years are checked
    the way they were filed. A line whose calculation parent feeds the same key is part of that total, so
    it carries no key of its own (no double counting)."""
    by_concept = {
        ln.concept: ln
        for ln in lines
        if not ln.dims and ln.style in ("item", "subtotal")  # money lines only (not EPS / shares)
    }
    for concept, ln in (aliases or {}).items():
        by_concept.setdefault(concept, ln)

    def links(st: Statement) -> list[tuple[CompanyLine, CompanyLine, float]]:
        found = []
        for f in st.lines:
            ln = by_concept.get(f.concept)
            parent = by_concept.get(f.calc_parent) if f.calc_parent else None
            kids = st.calc_children.get(f.calc_parent, [])
            if ln is not None and parent is not None and f.weight and all(k in by_concept for k in kids):
                found.append((ln, parent, f.weight))
        return found

    main = links(latest)
    kids_of: dict[str, set[str]] = {}
    for ln, parent, weight in main:
        ln.calc_parent, ln.weight = parent.line_id, weight
        kids_of.setdefault(parent.line_id, set()).add(ln.line_id)
    for accn, old in earlier or []:
        theirs: dict[str, list[tuple[CompanyLine, float]]] = {}
        for ln, parent, weight in links(old):
            theirs.setdefault(parent.line_id, []).append((ln, weight))
        for parent_id, kids in theirs.items():
            if {k.line_id for k, _ in kids} == kids_of.get(parent_id, set()):
                continue  # added up the same way as now
            for k, weight in kids:
                k.calc_alt.append({"set": accn, "parent": parent_id, "weight": weight})
    for ln in lines:
        if ln.style == "heading" or ln.dims:
            continue
        key = model_key(statement, ln.concept, ln.label)
        ln.model_key = "" if key == ln.line_id else key  # a standard line feeds its key already
    by_id = {ln.line_id: ln for ln in lines}
    for ln in lines:
        p = by_id.get(ln.calc_parent)
        if ln.model_key and p is not None and ln.model_key in (p.model_key, p.line_id):
            ln.model_key = ""


def _add_segments(
    out: CompanyStatements,
    labs: dict[str, dict[str, str]],
    loaded: list[Report],
    fy_ends: list[str],
    quarter_ends: list[str],
    std_values: dict[str, dict[tuple[str, str], float]],
) -> None:
    """Segment / product / geography lines on the Segments & KPIs tab, as company lines."""
    cik = out.filing.cik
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
        if line.standard or line.style == "heading" or line.dims or line.line_id not in vals:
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
        line.calc_parent = renamed.get(line.calc_parent, line.calc_parent)


def _line(
    statement: str,
    ln: StatementLine,
    std_of: dict[str, str],
    used: set[str],
    gaap: dict[str, Any],
    inst_units: dict[str, str],
    cf_net_income: str = "us-gaap:NetIncomeLoss",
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
    if statement == "cash_flow" and ln.concept == cf_net_income:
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
