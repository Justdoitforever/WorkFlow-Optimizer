"""Segment, product and geographic lines from a company's own XBRL (dimensional facts), for the Stage 3
Segments & KPIs tab (design: docs/design/stage3-company-statements.md, step 5).

companyfacts has no dimensional facts, so these come from the filings' instances. A fact is a segment
fact when, apart from the "operating segments" marker (``srt:ConsolidationItemsAxis`` =
``us-gaap:OperatingSegmentsMember``), it has exactly one dimension on one of:

* ``us-gaap:StatementBusinessSegmentsAxis`` - reportable segments (NVDA Compute & Networking / Graphics;
  JPM CCB / CIB / AWM with their full P&L and ROE),
* ``srt:ProductOrServiceAxis`` - products, markets or revenue types (NVDA Data Center / Gaming; COST
  net sales vs membership fees, fresh food, non-foods),
* ``srt:StatementGeographicalAxis`` - geography.

Only members with a figure for the latest fiscal year are kept (no discontinued members), largest first;
members labelled "total" are kept as subtotals. Revenue lines are checked against total revenue.

Which axes, members and measures appear comes from each company's own filings, so a bank, a retailer and a
chip maker each get their own lines. The order is stable from run to run and follows the company. Revenue
and the common P&L measures come in ``SEGMENT_MEASURES`` order, and the company's other segment measures
(NVDA depreciation and "other segment items", JPM return on equity) come in the order its latest annual
report tags them (``presented_order``). Members are ordered by size, then the same filing order, then by
name, so nothing depends on Python's per-process hash order.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.ingest.filing import InstanceFact
from erw.ingest.xbrl import ReportedFact, _chosen, select

AXES: dict[str, tuple[str, str]] = {
    "us-gaap:StatementBusinessSegmentsAxis": ("segment", "by segment"),
    "srt:ProductOrServiceAxis": ("product", "by product or service"),
    "srt:StatementGeographicalAxis": ("geography", "by geography"),
}
SEGMENT_MARKER = ("srt:ConsolidationItemsAxis", "us-gaap:OperatingSegmentsMember")
REVENUE = (
    "us-gaap:RevenuesNetOfInterestExpense",
    "us-gaap:Revenues",
    "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
    "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
    "us-gaap:SalesRevenueNet",
)
# besides revenue, what a reportable segment shows (in this order when present)
SEGMENT_MEASURES = (
    "us-gaap:InterestIncomeExpenseNet",
    "us-gaap:NoninterestIncome",
    "us-gaap:ProvisionForLoanLeaseAndOtherLosses",
    "us-gaap:NoninterestExpense",
    "us-gaap:OperatingIncomeLoss",
    "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "us-gaap:NetIncomeLoss",
)
MAX_EXTRA_MEASURES = 6  # company-specific segment measures (e.g. JPM return on equity) per axis
ANNUAL_FORMS = ("10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A")


@dataclass(frozen=True)
class Report:
    accession: str
    form: str
    filed: str
    facts: list[InstanceFact]


@dataclass
class SegmentLine:
    line_id: str
    label: str
    depth: int
    style: str  # heading | item | subtotal | ratio
    concept: str
    member: str = ""
    axis: str = ""
    parent: str = ""
    unit: str = "USD"


@dataclass
class Segments:
    lines: list[SegmentLine] = field(default_factory=list)
    facts: list[tuple[SegmentLine, ReportedFact]] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)


def segment_dim(f: InstanceFact) -> tuple[str, str] | None:
    """(axis, member) when ``f`` is a single-dimension segment / product / geography fact."""
    dims = [d for d in f.dims if d != SEGMENT_MARKER]
    if len(dims) == 1 and dims[0][0] in AXES:
        return dims[0]
    return None


def presented_order(reports: list[Report]) -> dict[str, int]:
    """Rank of each segment concept and member by where the company's filings first tag it: the latest
    annual report first (its segment note), then the other reports, newest first."""
    annual = sorted((r for r in reports if r.form in ANNUAL_FORMS), key=lambda r: (r.filed, r.accession))
    rest = sorted(reports, key=lambda r: (r.filed, r.accession), reverse=True)
    rank: dict[str, int] = {}
    for rep in annual[-1:] + rest:
        for f in rep.facts:
            dim = segment_dim(f)
            if dim is None:
                continue
            rank.setdefault(f.concept, len(rank))
            rank.setdefault(dim[1], len(rank))
    return rank


def clean_label(text: str) -> str:
    t = re.sub(r"\s*\[(Member|Domain|Axis|Abstract|Line Items)\]\s*$", "", text).strip()
    return re.sub(r"\s+(Segment|Member)$", "", t).strip() or text


def _local(qname: str) -> str:
    return qname.split(":", 1)[-1]


def _words(qname: str) -> str:
    name = re.sub(r"(Member|Axis)$", "", _local(qname))
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).strip()


def _label(qname: str, labels: dict[str, dict[str, str]]) -> str:
    known = labels.get(qname, {})
    for role in ("terseLabel", "label", "verboseLabel"):
        if known.get(role):
            return clean_label(known[role])
    if qname.startswith("country:"):
        return _local(qname)
    return _words(qname)


def _line_id(axis_word: str, concept: str, member: str = "") -> str:
    base = f"co.segments.{axis_word}.{_local(concept)}"
    return (base + (f".{member.replace(':', '.')}" if member else "")).lower()


def segments(
    reports: list[Report],
    labels: dict[str, dict[str, str]],
    fy_ends: list[str],
    quarter_ends: list[str],
    cik: Any,
    total_revenue: dict[str, float] | None = None,
) -> Segments:
    """Segment lines (a heading per measure and axis, a line per member) with their values."""
    out = Segments()
    if not fy_ends:
        return out
    latest = fy_ends[-1]
    rank = presented_order(reports)

    def order(name: str) -> tuple[int, str]:
        return (rank.get(name, len(rank)), name)

    # (axis, concept, member) -> companyfacts-shaped rows
    rows: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    units: dict[str, str] = {}
    for rep in reports:
        for f in rep.facts:
            dim = segment_dim(f)
            if dim is None or not f.start:
                continue  # instants (segment assets) are not shown
            row = {"start": f.start, "end": f.end, "val": f.value, "form": rep.form, "accn": rep.accession}
            row["filed"] = rep.filed
            rows.setdefault((dim[0], f.concept, dim[1]), []).append(row)
            units.setdefault(f.concept, f.unit)
    for axis, (word, by) in AXES.items():
        # members and measures with a figure for the latest fiscal year
        latest_val: dict[tuple[str, str], float] = {}
        for (ax, concept, member), rs in rows.items():
            if ax != axis:
                continue
            for r in sorted(rs, key=lambda r: r["filed"]):
                if r["end"] == latest and 350 <= _days(r["start"], r["end"]) <= 380:
                    latest_val[(concept, member)] = float(r["val"])
        if not latest_val:
            continue
        concepts = {c for c, _ in latest_val}
        revenue = next((c for c in REVENUE if c in concepts), None)
        measures = [revenue] if revenue else []
        if word == "segment":
            measures += [c for c in SEGMENT_MEASURES if c in concepts and c != revenue]
            count = {c: sum(1 for cc, _ in latest_val if cc == c) for c in concepts}
            extra = sorted(
                (
                    c
                    for c in concepts
                    if c not in measures and units.get(c) in ("USD", "pure") and count[c] >= 2
                ),
                key=lambda c: (-count[c], *order(c)),
            )[:MAX_EXTRA_MEASURES]
            measures += sorted(extra, key=order)  # as the company presents them
        for concept in measures:
            members = sorted(
                (m for c, m in latest_val if c == concept),
                key=lambda m: (-abs(latest_val[(concept, m)]), *order(m)),
            )
            if len(members) < 2:
                continue
            unit = "pure" if units.get(concept) == "pure" else "USD"
            head = SegmentLine(
                _line_id(word, concept), f"{_label(concept, labels)} {by}", 0, "heading", concept, axis=axis
            )
            out.lines.append(head)
            totals = [m for m in members if "total" in _label(m, labels).lower()]
            vals = {m: latest_val[(concept, m)] for m in members}
            kids = nesting([m for m in members if m not in totals], vals)
            nested = {k for ks in kids.values() for k in ks}
            top = [m for m in members if m not in totals and m not in nested]
            placed: list[tuple[str, int, str]] = []  # (member, depth, parent member)
            for m in top:
                placed.append((m, 1, ""))
                placed.extend((k, 2, m) for k in kids.get(m, []))
            placed.extend((m, 1, "") for m in totals)
            for member, depth, parent_member in placed:
                style = (
                    "ratio"
                    if unit == "pure"
                    else "subtotal"
                    if member in totals or member in kids
                    else "item"
                )
                line = SegmentLine(
                    _line_id(word, concept, member),
                    _label(member, labels),
                    depth,
                    style,
                    concept,
                    member,
                    axis,
                    _line_id(word, concept, parent_member) if parent_member else head.line_id,
                    unit,
                )
                out.lines.append(line)
                chosen = _chosen(
                    [(concept, rows[(axis, concept, member)])], line.line_id, line.label, "flow", unit, cik
                )
                out.facts.extend((line, f) for f in select(chosen, "flow", fy_ends, quarter_ends))
            if concept == revenue and total_revenue and total_revenue.get(latest):
                share = sum(vals[m] for m in top) / total_revenue[latest]
                verdict = "add up to" if abs(share - 1) <= 0.005 else "cover"
                split = sum(1 for m in top if m in kids)
                out.checks.append(
                    f"{head.label}: the {len(top)} lines {verdict} {share:.1%} of "
                    f"FY{latest[:4]} total revenue"
                    + (f"; {split} of them split further below" if split else "")
                )
    return out


def nesting(members: list[str], vals: dict[str, float], tolerance: float = 0.001) -> dict[str, list[str]]:
    """Members that are the sum of other members on the same axis (NVDA Data Center = Compute +
    Networking; COST Net sales = food, non-foods, fresh, ancillary): parent -> children, largest first.
    A member is a child of at most one parent."""
    from itertools import combinations

    out: dict[str, list[str]] = {}
    taken: set[str] = set()
    for m in sorted(members, key=lambda x: -abs(vals[x])):
        if m in taken:
            continue
        others = [
            o for o in members if o != m and o not in taken and o not in out and abs(vals[o]) < abs(vals[m])
        ]
        others = others[:14]
        found: tuple[str, ...] = ()
        for size in range(2, len(others) + 1):
            for combo in combinations(others, size):
                if abs(sum(vals[o] for o in combo) - vals[m]) <= tolerance * max(abs(vals[m]), 1.0):
                    found = combo
                    break
            if found:
                break
        if found:
            out[m] = sorted(found, key=lambda x: -abs(vals[x]))
            taken.update(found)
    return out


def _days(start: str, end: str) -> int:
    from datetime import date

    return (date.fromisoformat(end) - date.fromisoformat(start)).days
