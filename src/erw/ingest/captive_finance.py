"""A captive finance arm, separated from the business that makes the product.

A maker that lends to its own customers (machinery, trucks, cars) consolidates the finance arm: its
receivables, the debt that funds them and the interest on that debt. Analysts value the two apart: the
product business on its own debt and earnings, the finance arm on book value or its own earnings. Taking
consolidated debt against consolidated EBITDA overstates leverage, and charging a borrowing rate on all
debt below operating income counts the finance arm's interest twice (it is already an operating cost).

This module reads the split from the company's own tagged data: the figures a filing reports for a member
that names the finance arm ("Financial Products", "Financial Services") on the product, segment,
consolidation or legal-entity axis. Nothing is estimated:

* the finance arm's debt is the sum of the debt lines tagged to it; the product business's debt is the
  lines tagged to the other members of the same axis, or consolidated debt less the finance arm's;
* the split is used only when the parts add up to the consolidated figure (``TOLERANCE``);
* a company whose filing names a finance arm but does not tag its debt gets ``available = False`` and the
  reason, so the caller keeps the consolidated treatment and says so.

Which member names mean "finance arm" comes from the industry library (``captive_finance``), not from a
company list, so a truck maker and a car maker are read the same way as a machinery maker.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.ingest import industry_library
from erw.ingest.filing import InstanceFact

AXES = (
    "srt:ProductOrServiceAxis",
    "us-gaap:StatementBusinessSegmentsAxis",
    "srt:ConsolidationItemsAxis",
    "dei:LegalEntityAxis",
)
# a second dimension that only says "this is a segment figure" does not make the fact a breakdown
MARKERS = {
    ("srt:ConsolidationItemsAxis", "us-gaap:OperatingSegmentsMember"),
    ("srt:ConsolidationItemsAxis", "us-gaap:ReportableSegmentsMember"),
}
TOLERANCE = 0.02  # parts against the consolidated figure
M = 1e6

# debt classes: a total is the sum of one line per class (the first concept found in each)
DEBT_TOTAL = ("DebtLongtermAndShorttermCombinedAmount", "DebtAndCapitalLeaseObligations")
DEBT_CLASSES: dict[str, tuple[str, ...]] = {
    "short_term": ("ShortTermBorrowings", "CommercialPaper", "OtherShortTermBorrowings"),
    "current_long_term": (
        "LongTermDebtAndCapitalLeaseObligationsCurrent",
        "LongTermDebtCurrent",
    ),
    "long_term": (
        "LongTermDebtAndCapitalLeaseObligations",
        "LongTermDebtNoncurrent",
    ),
}
DEBT_WHOLE_LONG = ("LongTermDebt",)  # current + non-current in one line
INTEREST = re.compile(
    r"^(?:FinancingInterestExpense|InterestExpense(?:Debt|Nonoperating|Operating|Borrowings)?|"
    r"Interest(?:And\w*)?(?:Borrowing|Debt)\w*Expense\w*)$"
)
REVENUE = re.compile(r"^(?:Revenues|RevenueNotFromContractWithCustomer|FinancialServicesRevenue)$")
PROFIT = re.compile(
    r"^(?:OperatingIncomeLoss|IncomeLossFromContinuingOperationsBeforeIncomeTaxes\w*|SegmentProfit\w*|"
    r"IncomeLossFromContinuingOperationsBeforeInvestmentIncomeAndIncomeTaxes)$"
)
SIMPLE = {"Assets": "assets", "Liabilities": "liabilities", "StockholdersEquity": "equity"}
RECEIVABLES = re.compile(
    r"^(?:NotesReceivableNet|FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss|"
    r"NotesAndLoansReceivableNetNoncurrent|FinancingReceivableNetOfDeferredIncome|"
    r"FinanceReceivablesNet\w*)$"
)
CASH = ("CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsAndShortTermInvestments")


def _local(qname: str) -> str:
    return qname.split(":")[-1]


def _words(member: str) -> str:
    name = re.sub(r"(Segment)?Member$", "", _local(member))
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()


def rules() -> dict[str, Any]:
    """The library's rules for recognising a finance arm (``captive_finance``)."""
    return industry_library.captive_finance()


def is_excluding(member: str) -> bool:
    """A member that means "everything except ..." (its figures are not one business's)."""
    return bool(re.search(r"exclud|other than|all other|eliminat", _words(member)))


def is_elimination(member: str) -> bool:
    return bool(re.search(r"eliminat|reconcil|adjustment", _words(member)))


def is_finance_member(member: str, label: str = "") -> bool:
    r = rules()
    text = f"{_words(member)} | {label.lower()}"
    if any(re.search(w, text) for w in r.get("not_words") or ()):
        return False
    return any(re.search(w, text) for w in r.get("member_words") or ())


@dataclass
class Split:
    """One balance-sheet date's split ($ millions). ``finance`` / ``product`` hold only what was tagged."""

    end: str
    label: str  # the finance arm as the filing names it
    available: bool  # the debt split was read and adds up
    finance: dict[str, float] = field(default_factory=dict)
    product: dict[str, float] = field(default_factory=dict)
    consolidated: dict[str, float] = field(default_factory=dict)
    why: str = ""  # when not available: what the filing lacks
    notes: list[str] = field(default_factory=list)
    members: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "end": self.end,
            "label": self.label,
            "available": self.available,
            "finance": dict(self.finance),
            "product": dict(self.product),
            "consolidated": dict(self.consolidated),
            "why": self.why,
            "notes": list(self.notes),
        }


def _own_dim(f: InstanceFact) -> tuple[str, str] | None:
    """The fact's one breakdown dimension on a split axis, ignoring a segment marker."""
    dims = [d for d in f.dims if d not in MARKERS]
    if len(dims) != 1 or dims[0][0] not in AXES:
        return None
    return dims[0]


def _classes(vals: dict[str, float]) -> dict[str, float]:
    """Debt by class from the debt lines of one member (or of the consolidated statements): ``total`` when
    one line gives all of it, else ``short_term`` / ``current_long_term`` / ``long_term`` (or ``long`` when
    current and non-current long-term debt are one line)."""
    for c in DEBT_TOTAL:
        if c in vals:
            return {"total": vals[c]}
    out: dict[str, float] = {}
    for name, concepts in DEBT_CLASSES.items():
        hit = next((x for x in concepts if x in vals), None)
        if hit is not None:
            out[name] = vals[hit]
    if "long_term" not in out and "current_long_term" not in out:
        hit = next((x for x in DEBT_WHOLE_LONG if x in vals), None)
        if hit is not None:
            out["long"] = vals[hit]
    return out


def _debt(vals: dict[str, float]) -> float | None:
    parts = _classes(vals)
    return sum(parts.values()) if parts else None


def _first(vals: dict[str, float], rx: re.Pattern[str]) -> float | None:
    hits = [(c, v) for c, v in vals.items() if rx.match(c)]
    if not hits:
        return None
    return max(hits, key=lambda cv: abs(cv[1]))[1]


def read(facts: list[InstanceFact], labels: dict[str, dict[str, str]] | None = None) -> dict[str, Split]:
    """The finance-arm split at each date the filing reports it: ``{period end: Split}``.

    An empty dict means the filing names no finance arm. A ``Split`` with ``available = False`` means it
    names one but the debt split cannot be read from the tagged data (``why`` says what is missing)."""
    labels = labels or {}

    def label_of(member: str) -> str:
        lab = labels.get(member) or {}
        for role in ("terseLabel", "label", "verboseLabel"):
            for k, v in lab.items():
                if k.endswith(role) and v:
                    return str(v)
        return ""

    by_member: dict[tuple[str, str, str], dict[str, float]] = {}  # (axis, member, end) -> concept -> $M
    plain: dict[str, dict[str, float]] = {}  # end -> concept -> $M (no dimensions)
    for f in facts:
        if f.unit != "USD":
            continue
        c = _local(f.concept)
        if not f.dims:
            plain.setdefault(f.end, {})[c] = f.value / M
            continue
        d = _own_dim(f)
        if d is None:
            continue
        slot = by_member.setdefault((d[0], d[1], f.end), {})
        # a plain member fact wins over the same concept carrying a segment marker
        if c not in slot or len(f.dims) == 1:
            slot[c] = f.value / M
    fin_members = sorted({(a, m) for (a, m, _e) in by_member if is_finance_member(m, label_of(m))})
    if not fin_members:
        return {}
    out: dict[str, Split] = {}
    ends = sorted({e for (_a, _m, e) in by_member if "Assets" in plain.get(e, {})})
    fin_names = tuple(m for _a, m in fin_members)
    for end in ends:
        cons = plain.get(end, {})
        fin: dict[str, float] = {}
        fin_parts: dict[str, float] = {}
        used_axis = ""
        names: list[str] = []
        for axis, member in fin_members:
            vals = by_member.get((axis, member, end))
            if not vals:
                continue
            names.append(label_of(member) or _words(member).title())
            parts = _classes(vals)
            if parts and not fin_parts:
                fin_parts, used_axis = parts, axis
                fin["debt"] = round(sum(parts.values()), 3)
            for key, rx in (("interest", INTEREST), ("revenue", REVENUE), ("profit", PROFIT)):
                v = _first(vals, rx)
                if v is not None and key not in fin:
                    fin[key] = v
            v = _first(vals, RECEIVABLES)
            if v is not None and "receivables" not in fin:
                fin["receivables"] = v
            for concept, key in SIMPLE.items():
                if concept in vals and key not in fin:
                    fin[key] = vals[concept]
        if not names:
            continue
        label = names[0]
        consolidated: dict[str, float] = {}
        for c in CASH:
            if c in cons:
                consolidated["cash"] = cons[c]
                break
        if "equity" not in fin and "assets" in fin and "liabilities" in fin:
            fin["equity"] = round(fin["assets"] - fin["liabilities"], 3)

        def no(why: str) -> Split:
            return Split(end, label, False, fin, {}, consolidated, why=why, members=fin_names)  # noqa: B023

        if not fin_parts:
            what = ", ".join(f"{k} ${v:,.0f}m" for k, v in fin.items() if k in ("revenue", "assets"))
            out[end] = no(
                f"the filing names a finance arm ({label}{': ' + what if what else ''}) but does not tag "
                "its debt apart from the company's"
            )
            continue
        if not ({"total", "long_term", "long"} & set(fin_parts)):
            # only short-term borrowings (or a current portion) are tagged to the arm: part of its debt
            out[end] = no(
                f"only {' and '.join(k.replace('_', ' ') for k in fin_parts)} debt is tagged to {label} at "
                "this date, not its long-term debt, so its debt is incomplete and the split is not used"
            )
            continue
        # the other businesses on the same axis, class by class; a class the consolidated statements do not
        # show as one line (the face statement lists it by business) is the sum of the businesses
        others: dict[str, float] = {}
        for (a, m, e), vals in by_member.items():
            # "company excluding the finance arm" is the product business; eliminations are not a business
            if a == used_axis and e == end and (a, m) not in fin_members and not is_elimination(m):
                for k, v in _classes(vals).items():
                    others[k] = others.get(k, 0.0) + v
        cons_parts = _classes(cons)
        notes: list[str] = []
        total = 0.0
        problem = ""
        by_business: list[str] = []
        for k, fv in fin_parts.items():
            ov = others.get(k, 0.0)
            if k in cons_parts:
                cv = cons_parts[k]
                if fv > cv * (1 + TOLERANCE) + 0.5:
                    problem = (
                        f"the {k.replace('_', ' ')} debt tagged to {label} (${fv:,.0f}m) is more than the "
                        f"consolidated line (${cv:,.0f}m)"
                    )
                    break
                if k in others and abs(fv + ov - cv) > TOLERANCE * max(cv, 1.0) + 0.5:
                    notes.append(
                        f"{k.replace('_', ' ').capitalize()} debt by business (${fv + ov:,.0f}m) differs "
                        f"from the consolidated line (${cv:,.0f}m); the consolidated line is used."
                    )
                total += cv
            else:
                total += fv + ov
                by_business.append(k.replace("_", " "))
        for k, cv in cons_parts.items():
            if k not in fin_parts:
                total += cv  # a class the finance arm has none of
        if problem:
            out[end] = no(problem + ", so the split is not used")
            continue
        liabilities = cons.get("Liabilities")
        if liabilities is not None and total > liabilities * (1 + TOLERANCE):
            out[end] = no(
                f"debt by business adds up to ${total:,.0f}m, more than total liabilities "
                f"(${liabilities:,.0f}m), so the split is not used"
            )
            continue
        if by_business:
            notes.append(
                "The balance sheet reports "
                + ", ".join(by_business)
                + " debt by business only; consolidated debt is the sum of the businesses."
            )
        consolidated["debt"] = round(total, 3)
        product: dict[str, float] = {"debt": round(max(total - fin["debt"], 0.0), 3)}
        for (a, m, e), vals in by_member.items():
            if e != end or (a, m) in fin_members:
                continue
            v = _first(vals, INTEREST)
            # interest the filing reports for "everything but the finance arm"
            if v is not None and is_excluding(m) and "interest" not in product:
                product["interest"] = v
            if a == used_axis and "cash" not in product and not is_excluding(m):
                for c in CASH:
                    if c in vals:
                        product["cash"] = vals[c]
                        break
        if "interest" not in product:
            whole = _first(cons, INTEREST)
            if whole is not None and "interest" in fin and whole > fin["interest"]:
                product["interest"] = round(whole - fin["interest"], 3)
                consolidated["interest"] = whole
        if product["debt"] <= 0.5 and product.get("interest", 0.0) > 0.5:
            out[end] = no(
                f"interest of ${product['interest']:,.0f}m is reported outside {label} but no debt is tagged "
                "outside it, so the split of debt is incomplete and is not used"
            )
            continue
        out[end] = Split(end, label, True, fin, product, consolidated, notes=notes, members=fin_names)
    return out


def latest(splits: dict[str, Split]) -> Split | None:
    return splits[max(splits)] if splits else None


def is_lender_arm(split: Split | None, revenue: float | None) -> bool:
    """A finance arm beside a product business, not a financial company: the arm's revenue is a minority
    of the company's (``max_revenue_share`` in the library). Unknown revenue counts as a captive."""
    if split is None:
        return False
    cap = float(rules().get("max_revenue_share") or 0.5)
    rev = split.finance.get("revenue")
    return not (rev and revenue and rev / revenue > cap)


__all__ = ["AXES", "Split", "is_finance_member", "is_lender_arm", "latest", "read", "rules"]
