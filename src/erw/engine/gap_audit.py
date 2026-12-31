"""Stage 3 gap audit: what the drafted statements are missing or get wrong, found the same way for any
company (design: the ADBE dress rehearsal, docs/reviews/adbe-dress-rehearsal.md).

Run by the Stage 3 agent after it drafts the statements; every gap becomes a proposal the analyst decides
(a line to add, a line to move) or a flag when only the analyst can settle it:

* ``filed_measures``: figures the company files in XBRL that no line uses and that are a measure of its
  industry (the industry library's KPI families: RPO for any company, deposits for a bank, stores for a
  retailer). The filing's own label decides the match, the company's industry decides whether it applies;
  nothing here names a company.
* ``footing``: the income statement must add up (revenue - cost of revenue = gross profit; operating
  income + other income - interest = pre-tax income; pre-tax - tax = net income). When "other income" is
  already the total of everything non-operating, interest expense counted again explains the gap, and
  the fix (show interest as part of other income) is proposed.
* ``coverage``: lines with quarter figures but no full year (a figure taken from an earnings call only).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.ingest.xbrl import LINE_ITEMS, ReportedFact, _chosen, select

# an XBRL label part that is a movement, a valuation or a disclosure detail, never the measure itself
# ("accrued": income earned and not yet received is a balance-sheet item about the measure; without it
# "Accrued Investment Income Receivable" stood for an insurer's net investment income, which was then
# never proposed)
NOT_THE_MEASURE = re.compile(
    r"\b(increase|decrease|payments?|proceeds|repayments?|fair value|gains?|loss(es)?|allowance|"
    r"percent(age)?|rate|interest( and fee)? (income|expense)|comprehensive|disclosure|weighted|average|"
    r"amortization|accumulated|impairment|tax(es)?|expense|cost|accrued)\b"
)
LABEL_PARTS = 2  # the measure is named in the first parts of a label ("Revenue, Remaining Performance ...")
UNIT_SCALE = {"USD": 1_000_000}


@dataclass
class FiledMeasure:
    family: str  # kpi. / fin. key of the industry library's family
    family_label: str
    concept: str
    label: str  # the filing's own label
    unit: str
    facts: list[ReportedFact] = field(default_factory=list)
    # the run's own line for this measure read from a document (an earnings call's "RPO"): the filed
    # figures go on it, so the measure is one line with its full history, not two
    line_item: str = ""
    line_label: str = ""


def _used_concepts(rows: list[dict[str, Any]]) -> set[str]:
    used = {c for _, _, concepts, _, _ in LINE_ITEMS for c in concepts}
    for r in rows:
        used |= set(re.findall(r"us-gaap:(\w+)", str(r.get("source") or "")))
    return used


def _measure_part(label: str, pattern: str) -> bool:
    parts = [p.strip().lower() for p in label.split(",") if p.strip()]
    if any(NOT_THE_MEASURE.search(p) for p in parts):
        return False
    return any(re.search(pattern, p) for p in parts[:LABEL_PARTS])


def filed_measures(
    companyfacts: dict[str, Any],
    rows: list[dict[str, Any]],
    industry: str,
    fy_ends: list[str],
    quarter_ends: list[str],
) -> list[FiledMeasure]:
    """Industry measures the company files in XBRL that no line of the run uses (``rows``: the run's fact
    rows, approved and proposed). One concept per measure, the largest; reported in the latest fiscal
    year; not the same figure as a line the run already has."""
    from erw.ingest import kpi_vocab as kv

    if not fy_ends:
        return []
    cik = companyfacts.get("cik", 0)
    gaap = companyfacts.get("facts", {}).get("us-gaap", {})
    used = _used_concepts(rows)
    have = {
        (str(r.get("period", "")).split("..")[-1].removeprefix("at ").strip(), round(float(r["value"]), 1))
        for r in rows
        if isinstance(r.get("value"), (int, float))
    }

    def family(concept: str) -> Any:
        label = str((gaap.get(concept) or {}).get("label") or concept)
        return next((f for f in kv.all_families() if _measure_part(label, f.pattern)), None)

    # a measure the run already shows from the filings (total deposits on a bank's balance sheet) is not
    # proposed again as one of its parts ("Deposits, Domestic")
    shown = {f.key for f in (family(c) for c in used if c in gaap) if f is not None}
    from_docs: dict[str, tuple[str, str]] = {}
    for r in rows:
        label = str(r.get("line_label") or "")
        if label and "us-gaap:" not in str(r.get("source") or ""):
            from_docs.setdefault(kv.canonical(label), (str(r["line_item"]), label))
    best: dict[str, FiledMeasure] = {}
    size: dict[str, float] = {}
    for concept, body in gaap.items():
        if concept in used:
            continue
        label = str(body.get("label") or concept)
        fam = family(concept)
        if fam is None or fam.key in shown or not kv.applies(fam.key, industry).applies:
            continue
        units = body.get("units") or {}
        unit = "USD" if "USD" in units else next((u for u in units if u not in ("pure", "USD/shares")), "")
        if not unit:
            continue
        rows_ = units[unit]
        kind = "flow" if any("start" in r for r in rows_) else "stock"
        facts = select(
            _chosen([(concept, rows_)], concept, label, kind, unit, cik), kind, fy_ends, quarter_ends
        )
        latest = [f for f in facts if f.end == fy_ends[-1] and (kind == "stock" or f.period_type == "FY")]
        if not latest:
            continue
        v = latest[-1].value
        if (fy_ends[-1], round(v / UNIT_SCALE.get(unit, 1), 1)) in have:
            continue  # the same figure as a line already there
        if abs(v) <= size.get(fam.key, -1.0):
            continue
        size[fam.key] = abs(v)
        doc_line, doc_label = from_docs.get(fam.key, ("", ""))
        best[fam.key] = FiledMeasure(fam.key, fam.label, concept, label, unit, facts, doc_line, doc_label)
    return sorted(best.values(), key=lambda m: m.family)


# ------------------------------------------------------------------ footing
# the lines each check adds up
CHECK_ITEMS = {
    "gross_profit": ("revenue", "cogs", "gross_profit"),
    "pretax": ("operating_income", "other_income", "interest_expense", "pretax_income"),
    "net_income": ("pretax_income", "income_tax", "net_income"),
}


@dataclass
class FootingGap:
    check: str  # gross_profit | pretax | net_income
    text: str
    fix: list[dict[str, Any]] = field(default_factory=list)  # line edits that make it add up, if known
    years: list[str] = field(default_factory=list)


def _annual(rows: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for r in rows:
        period = str(r.get("period") or "")
        if r.get("status", "approved") == "rejected" or not period.startswith("FY ") or ".." not in period:
            continue
        if isinstance(r.get("value"), (int, float)):
            out.setdefault(period, {})[str(r["line_item"])] = float(r["value"])
    return out


def _year(period: str) -> str:
    return "FY" + period.split("..")[-1][:4]


def footing(
    rows: list[dict[str, Any]], lines: list[dict[str, Any]] | None = None, tolerance: float = 0.005
) -> list[FootingGap]:
    """Income-statement checks per fiscal year on the run's facts ($ millions). ``lines``: the run's line
    edits; interest expense placed under other income is part of it, not counted again. A total the
    company's calculation linkbase defines (a line has it as ``calc_parent``) is checked by
    ``subtotal_gaps`` with the filing's own lines, so it is not raised here a second time."""
    years = _annual(rows)
    gaps: list[FootingGap] = []
    by_filing = {
        str(p)
        for ln in lines or []
        if ln.get("status", "approved") != "rejected"
        for p in [
            ln.get("calc_parent"),
            *[a.get("parent") for a in ln.get("calc_alt") or [] if isinstance(a, dict)],
        ]
        if p
    }
    inside = any(
        ln.get("line_id") == "interest_expense"
        and "other_income" in (ln.get("parent"), ln.get("calc_parent"))
        for ln in lines or []
        if ln.get("status", "approved") != "rejected"
    )
    interest = 0.0 if inside else 1.0

    def tol(v: dict[str, float]) -> float:
        return max(tolerance * abs(v.get("revenue") or 0.0), 1.0)

    def misses(need: tuple[str, ...], residual: Any) -> tuple[list[str], list[str], list[str]]:
        bad: list[str] = []
        ok: list[str] = []
        texts: list[str] = []
        for p, v in sorted(years.items()):
            if not all(k in v for k in need):
                continue
            r = residual(v)
            (ok if abs(r) <= tol(v) else bad).append(p)
            if abs(r) > tol(v):
                texts.append(f"{_year(p)} off by {r:,.0f}")
        return bad, ok, texts

    bad, _, texts = misses(
        ("revenue", "cogs", "gross_profit"), lambda v: v["revenue"] - v["cogs"] - v["gross_profit"]
    )
    if bad:
        gaps.append(
            FootingGap(
                "gross_profit",
                "Revenue - cost of revenue does not equal gross profit: " + "; ".join(texts) + ".",
                years=[_year(p) for p in bad],
            )
        )
    need = ("operating_income", "other_income", "interest_expense", "pretax_income")
    bad, ok, texts = misses(
        need,
        lambda v: (
            v["operating_income"] + v["other_income"] - interest * v["interest_expense"] - v["pretax_income"]
        ),
    )
    if bad:
        # "other income" already the whole non-operating total: operating income + it = pre-tax every year
        alt_bad, alt_ok, _ = misses(
            need, lambda v: v["operating_income"] + v["other_income"] - v["pretax_income"]
        )
        if alt_ok and not alt_bad:
            gaps.append(
                FootingGap(
                    "pretax",
                    "Operating income + other income - interest expense does not equal pre-tax income ("
                    + "; ".join(texts)
                    + "), but operating income + other income does, in every year: the filing's other "
                    "income / (expense) is already the total of non-operating items, interest expense "
                    "included. Showing interest expense as part of it makes the statement add up.",
                    fix=[
                        {"line_id": "interest_expense", "statement": "income", "parent": "other_income"},
                        {"line_id": "interest_expense", "label": "of which: interest expense"},
                        {"line_id": "other_income", "label": "Total non-operating income / (expense), net"},
                    ],
                    years=[_year(p) for p in bad],
                )
            )
        else:
            gaps.append(
                FootingGap(
                    "pretax",
                    "Operating income + other income - interest expense does not equal pre-tax income: "
                    + "; ".join(texts)
                    + ". A non-operating line is missing or counted twice; check the filing's income "
                    "statement.",
                    years=[_year(p) for p in bad],
                )
            )
    bad, _, texts = misses(
        ("pretax_income", "income_tax", "net_income"),
        lambda v: v["pretax_income"] - v["income_tax"] - v["net_income"],
    )
    if bad:
        gaps.append(
            FootingGap(
                "net_income",
                "Pre-tax income - income tax does not equal net income: "
                + "; ".join(texts)
                + ". Equity-method income, discontinued operations or minority interests sit between them; "
                "add the line from the filing so the forecast carries it.",
                years=[_year(p) for p in bad],
            )
        )
    total_of = {"gross_profit": "gross_profit", "pretax": "pretax_income", "net_income": "net_income"}
    return [g for g in gaps if total_of[g.check] not in by_filing]


# ------------------------------------------------------------------ coverage
def quarter_only(rows: list[dict[str, Any]]) -> list[tuple[str, list[str]]]:
    """(line label, its periods) for lines with quarter figures but no full year."""
    periods: dict[str, set[str]] = {}
    label: dict[str, str] = {}
    for r in rows:
        if r.get("status", "approved") == "rejected" or not isinstance(r.get("value"), (int, float)):
            continue
        key = str(r.get("line_item") or "")
        periods.setdefault(key, set()).add(str(r.get("period") or ""))
        label.setdefault(key, str(r.get("line_label") or key))
    out = []
    for key, ps in periods.items():
        flows = [p for p in ps if not p.startswith("at ")]
        if not flows or any(p.startswith(("FY", "12M")) for p in flows):
            continue
        if all(p.startswith(("Q", "3M")) for p in flows):
            out.append((label[key], sorted(flows)))
    return sorted(out)


# ------------------------------------------------------------------ subtotals (calculation linkbase)
STATEMENT_TITLES = {
    "income": "income statement",
    "balance": "balance sheet",
    "cash_flow": "cash flow statement",
}


def subtotal_gaps(rows: list[dict[str, Any]], lines: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """(flag title, explanation) for each subtotal of the company's own statements that does not equal the
    sum of its lines (``calc_parent`` / ``weight`` from the filing's calculation linkbase) in some fiscal
    year. Usually a line the company showed in that year's filing but no longer shows, or a line hidden in
    the run; the figures themselves are the filed ones."""
    from erw.engine import statements as S

    annual = S.build(rows, "annual", include_proposed=True, lines=lines)
    bad: dict[tuple[str, str], list[S.SubtotalCheck]] = {}
    for c in S.subtotal_checks(annual, lines):
        if not c.ok:
            bad.setdefault((c.statement, c.key), []).append(c)
    out = []
    for (statement, _key), checks in bad.items():
        first = checks[0]
        years = "; ".join(f"{c.column} off by {c.gap:,.0f}" for c in checks)
        where = STATEMENT_TITLES.get(statement, statement)
        out.append(
            (
                f"{first.label} on the {where} does not equal the sum of its lines: "
                + ", ".join(c.column for c in checks),
                f"{first.label} as filed vs the sum of the lines the filing adds into it ("
                + ", ".join(first.lines[:12])
                + f"): {years}. The filed subtotal is right; a line the company showed in that year's "
                "filing is not on the statement (or a line was hidden). Add it from the filing, or note why.",
            )
        )
    return out
