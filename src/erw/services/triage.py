"""Order pending proposals by how much they matter, and group them for review.

Each pending proposal gets a ``Triage``:

* **impact** (1 low - 3 high): how much the item drives the forecast and valuation. Revenue, profit lines,
  cash from operations, capex, EPS and segment lines are high; cost lines, share count, cash, debt and the
  main balance-sheet totals are medium; other balance-sheet and cash-flow detail lines are low. Flags take
  their own severity; a statement layout is medium for the income statement and segments, low otherwise.
  For other stages, a target whose name speaks of revenue, margins, growth, FCF, WACC, terminal value or
  multiples is high, anything else medium.
* **change**: the largest relative difference between a proposed figure and the value already in the
  draft for the same line and period (None when the draft has no value there yet).
* **risk**: the claim type. ``ai_generated``, ``analyst_judgment`` and ``analyst_assumption`` need a person.

Groups, in the order shown:

1. ``judgment`` - "Needs your judgment": risky claim types, and flags of medium or high severity.
2. ``check`` - "Check numbers": figures that differ from SEC XBRL, and other medium / high impact items.
3. ``low`` - "Low impact": the rest.
4. ``verified`` - "Matches SEC XBRL": verified reported facts, accepted together with "Accept verified".

Within a group: differences from SEC first, then by impact, then by size of change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.domain.models import ClaimType, Proposal
from erw.services.verify import ProposalCheck, fact_rows

GROUPS: list[tuple[str, str, str]] = [
    ("judgment", "Needs your judgment", "Assumptions, judgments, AI drafts and serious flags"),
    (
        "check",
        "Check numbers",
        "Figures that differ from SEC, or that SEC can't confirm, on lines that drive the model",
    ),
    ("low", "Low impact", "Minor balance-sheet and cash-flow lines, low-severity flags"),
    (
        "verified",
        "Matches SEC XBRL",
        "Every figure equals the SEC companyfacts value: accept them with one click",
    ),
]
GROUP_LABEL = {k: label for k, label, _ in GROUPS}

RISKY = {ClaimType.AI_GENERATED, ClaimType.ANALYST_JUDGMENT, ClaimType.ANALYST_ASSUMPTION}
HIGH_ITEMS = {
    "revenue", "gross_profit", "operating_income", "net_income", "eps_diluted", "cfo", "capex", "fcf",
    "ebitda", "ebit", "cogs",
}  # fmt: skip
MEDIUM_ITEMS = {
    "rd", "sga", "total_opex", "da", "sbc", "income_tax", "pretax_income", "interest_expense", "other_income",
    "diluted_shares", "cash", "securities", "debt", "long_term_debt", "current_debt", "total_assets",
    "total_liabilities", "equity", "inventory", "receivables", "payables", "buybacks", "dividends",
    "cfi", "cff",
}  # fmt: skip
HIGH_WORDS = re.compile(
    r"revenue|margin|growth|fcf|free_cash|wacc|terminal|multiple|price_target|segment", re.I
)
SEVERITY = {"high": 3, "medium": 2, "low": 1}


def item_impact(line_item: str, statement: str = "") -> int:
    if line_item in HIGH_ITEMS:
        return 3
    if line_item in MEDIUM_ITEMS:
        return 2
    if line_item.startswith("co.segments") or statement == "segments":
        return 3
    if line_item.startswith("co.income") or statement == "income":
        return 2
    return 1


def impact(p: Proposal) -> tuple[int, str]:
    """(1-3, short reason) for one proposal."""
    rows = fact_rows(p.proposed_value)
    if rows:
        best = max(rows, key=lambda r: item_impact(str(r.get("line_item")), str(r.get("statement") or "")))
        level = item_impact(str(best.get("line_item")), str(best.get("statement") or ""))
        name = str(best.get("line_label") or best.get("line_item"))
        return level, name
    v = p.proposed_value
    path = p.target_path.replace("[]", "")
    if path == "flags" and isinstance(v, dict):
        sev = str(v.get("severity") or "low")
        return SEVERITY.get(sev, 2), f"{sev} flag"
    if path == "lines" and isinstance(v, list) and v and isinstance(v[0], dict):
        st = str(v[0].get("statement") or "")
        return (2 if st in ("income", "segments") else 1), f"{st.replace('_', ' ')} layout"
    if HIGH_WORDS.search(path):
        return 3, path
    return 2, path


def _current_values(payload: dict[str, Any], path: str) -> dict[tuple[str, str], float]:
    node: Any = payload
    for key in path.replace("[]", "").split("."):
        node = node.get(key) if isinstance(node, dict) else None
    out: dict[tuple[str, str], float] = {}
    for r in node if isinstance(node, list) else []:
        if isinstance(r, dict) and isinstance(r.get("value"), (int, float)) and r.get("line_item"):
            out[(str(r["line_item"]), str(r.get("period")))] = float(r["value"])
    return out


def change(p: Proposal, payload: dict[str, Any]) -> float | None:
    """Largest |proposed / current - 1| over figures the draft already has; None when it has none."""
    rows = fact_rows(p.proposed_value)
    if rows:
        cur = _current_values(payload, p.target_path)
        best: float | None = None
        for r in rows:
            old = cur.get((str(r.get("line_item")), str(r.get("period"))))
            if old is None or not isinstance(r.get("value"), (int, float)):
                continue
            d = abs(float(r["value"]) - old) / abs(old) if old else (0.0 if r["value"] == 0 else 1.0)
            best = d if best is None else max(best, d)
        return best
    node: Any = payload
    for key in p.target_path.replace("[]", "").split("."):
        node = node.get(key) if isinstance(node, dict) else None
    v = p.proposed_value
    if isinstance(node, (int, float)) and isinstance(v, (int, float)) and not isinstance(v, bool):
        return abs(v - node) / abs(node) if node else (0.0 if v == 0 else 1.0)
    return None


@dataclass
class Triage:
    proposal: Proposal
    group: str
    impact: int
    impact_reason: str
    change: float | None
    check: ProposalCheck | None
    reasons: list[str] = field(default_factory=list)

    @property
    def score(self) -> float:
        differs = 1 if self.check is not None and self.check.status == "differs" else 0
        risky = 1 if self.proposal.claim_type in RISKY else 0
        return differs * 1000 + risky * 500 + self.impact * 100 + min((self.change or 0.0) * 100, 99)


def triage(p: Proposal, payload: dict[str, Any], check: ProposalCheck | None) -> Triage:
    level, why = impact(p)
    ch = change(p, payload)
    reasons = [f"{['', 'low', 'medium', 'high'][level]} impact: {why}"]
    if ch is not None and ch >= 0.0005:
        reasons.append(f"{ch:.1%} off the current value")
    elif ch is None and fact_rows(p.proposed_value):
        reasons.append("new figures")
    if p.claim_type in RISKY:
        reasons.append(p.claim_type.value.replace("_", " "))
    v = p.proposed_value
    serious_flag = (
        p.target_path.replace("[]", "") == "flags"
        and isinstance(v, dict)
        and v.get("severity") in ("high", "medium")
    )
    if check is not None and check.verified:
        group = "verified"
    elif p.claim_type in RISKY or serious_flag:
        group = "judgment"
    elif (check is not None and check.status == "differs") or level >= 2:
        group = "check"
    else:
        group = "low"
    return Triage(p, group, level, why, ch, check, reasons)


def triage_all(
    proposals: list[Proposal], payload: dict[str, Any], checks: dict[str, ProposalCheck]
) -> dict[str, list[Triage]]:
    """Pending proposals by group (every group key present), each sorted most important first."""
    out: dict[str, list[Triage]] = {k: [] for k, _, _ in GROUPS}
    for p in proposals:
        if p.decision is None:
            t = triage(p, payload, checks.get(p.proposal_id))
            out[t.group].append(t)
    for items in out.values():
        items.sort(key=lambda t: -t.score)
    return out
