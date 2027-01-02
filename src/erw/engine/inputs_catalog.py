"""Stage 4 slider catalogue: which adjustable inputs apply to this company, which are shown, and adding or
removing one.

Every driver the linked model reads has a slider (``erw.engine.discount.SPECS`` plus one growth slider per
reported revenue segment, key ``seg:<line_id>``). Each key gets a status for the run's base year, decided
by detection, never by company or sector name:

* ``relevant``: the company reports the line, or the base year needs it (``forecast.required_drivers``,
  history in ``schedules.base_rates``, a non-zero base balance). Shown by default.
* ``optional``: the model would use it, but nothing reported calls for it (no dividends paid, no debt).
  Behind the "Add slider" picker.
* ``na``: the model cannot use it for this company (inventory days without inventory, gross margin without
  gross profit, interest on debt for a bank whose interest is in operations). Listed in the picker with the
  reason, not addable.

The analyst's choice is kept in the payload, additively: ``schedules.inputs_shown = {added: [...],
removed: [...]}``. Payloads without it show the relevant set. Removing a slider only hides it (its values
stay in the model and the grid); adding one for a driver the cases have no rows for creates the rows in
every case, defaulted from history (or zero), with the method shown. Pure functions, no Dash.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from erw.engine import discount as disc
from erw.engine import model3
from erw.engine.forecast import CASES, DEFAULTS, default_cases, default_value, required_drivers

SHOWN_KEY = "inputs_shown"
# drivers whose generic default (no history) is a sensible starting point rather than an invented line
KEEP_DEFAULT = {"gross_margin", "ebit_margin", "tax_rate", "debt_rate", "cash_yield"}
WEIGHT_KEYS = ("weight_base", "weight_upside", "weight_downside")
GROWTH_KEYS = ("growth_y1", "growth_final")


@dataclass(frozen=True)
class Status:
    state: str  # relevant | optional | na
    reason: str


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _sched(payload: dict[str, Any]) -> dict[str, Any]:
    return payload.get("schedules") or {}


def _base(payload: dict[str, Any]) -> dict[str, Any]:
    return _sched(payload).get("base") or {}


def _case_drivers(payload: dict[str, Any], case: str = "base") -> set[str]:
    return {a["driver"] for a in payload.get("assumptions") or [] if a.get("case") == case}


def segment_keys(payload: dict[str, Any]) -> list[str]:
    """Growth slider keys for the base year's reported segments, in reported order."""
    return [f"{disc.SEG_PREFIX}{s['line_id']}" for s in model3.base_segments(_base(payload))]


def catalog(payload: dict[str, Any]) -> list[str]:
    """Every slider key for this payload, in panel order (segments after the total growth sliders)."""
    keys = [s.key for s in disc.SPECS]
    i = keys.index("growth_final") + 1
    return keys[:i] + segment_keys(payload) + keys[i:]


def _paid(rates: dict[str, Any], base: dict[str, Any], rate: str, flow: str) -> bool:
    hist = rates.get(rate) or {}
    return any((v or 0) > 0 for v in (hist.get("by_year") or {}).values()) or bool(_f(base.get(flow)))


def status(payload: dict[str, Any]) -> dict[str, Status]:
    """Status of every catalogue key for this payload's base year (see the module doc)."""
    base = _base(payload)
    rates = _sched(payload).get("base_rates") or {}
    out: dict[str, Status] = {k: Status("relevant", "Case weights") for k in WEIGHT_KEYS}
    keys = [k for k in catalog(payload) if k not in WEIGHT_KEYS]
    if not base:
        out.update({k: Status("na", "No base year yet: run the Stage 4 agent") for k in keys})
        return out
    have = _case_drivers(payload)
    need = set(required_drivers(base))
    bank_keys = {s.key for s in disc.SPECS if s.group == "bank"}
    saas_keys = {s.key for s in disc.SPECS if s.group == "saas"}
    retail_keys = {s.key for s in disc.SPECS if s.group == "retail"}
    if base.get("template") == "retail":
        # the retail forecast template (erw.engine.retail_model): its sales build and cost leverage, plus the
        # general model's other drivers; what the company does not disclose has no slider
        avail = disc.available(payload)
        for k in keys:
            out[k] = (
                Status("relevant", "Drives the retail forecast")
                if k in avail or k in need or k in have
                else Status("na", "Not part of this company's retail forecast")
            )
        return out
    if base.get("template") == "saas":
        # the SaaS forecast template (erw.engine.saas_model): its revenue build and cost lines, plus the
        # general model's other drivers; a measure the company does not report has no slider
        avail = disc.available(payload)
        for k in keys:
            out[k] = (
                Status("relevant", "Drives the SaaS forecast")
                if k in avail or k in need or k in have
                else Status("na", "Not part of this company's SaaS forecast")
            )
        return out
    if base.get("template") == "bank":
        # the bank forecast template (erw.engine.bank_model): its own drivers, nothing industrial
        for k in keys:
            out[k] = (
                Status("relevant", "Drives the bank forecast")
                if k in need or k in have
                else Status("na", "Not part of the bank forecast template")
            )
        return out
    if not model3.is_detailed(base):
        # older bases (no balance-sheet detail): today's summary drivers only
        avail = disc.available(payload)
        for k in keys:
            out[k] = (
                Status("relevant", "Drives this older model")
                if k in avail
                else Status(
                    "na", "Older forecast without balance-sheet detail: re-accept the Stage 3 base year"
                )
            )
        return out

    def has(k: str) -> bool:
        return base.get(k) is not None

    gross = "gross_margin" in have or (has("gross_profit") and "ebit_margin" not in have)
    detail_opex = bool({"rd_pct", "sga_pct"} & have) or {"rd_pct", "sga_pct"} <= need
    banklike = bool(base.get("interest_in_operations"))
    debt = _f(base.get("debt")) or 0.0
    cash = (_f(base.get("cash")) or 0.0) + (_f(base.get("securities")) or 0.0)
    shares = bool(_f(base.get("diluted_shares")))
    pays_div = _paid(rates, base, "dividend_pct", "dividends")
    pays_bb = _paid(rates, base, "buyback_pct", "buybacks")
    reported = {
        "dso": ("receivables", "receivables"),
        "dio": ("inventory", "inventory"),
        "dpo": ("payables", "payables"),
    }

    def rel(why: str) -> Status:
        return Status("relevant", why)

    def opt(why: str) -> Status:
        return Status("optional", why)

    def na(why: str) -> Status:
        return Status("na", why)

    for k in keys:
        if k in bank_keys:
            out[k] = na("Bank forecast template only")
        elif k in retail_keys:
            out[k] = na("Retail forecast template only")
        elif k in saas_keys:
            out[k] = na("SaaS forecast template only")
        elif k in GROWTH_KEYS:
            out[k] = rel("Revenue growth path")
        elif k.startswith(disc.SEG_PREFIX):
            out[k] = (
                rel("The company reports revenue by segment")
                if k in have or k in need
                else opt("Segment reported; revenue is modelled in total")
            )
        elif k == "gross_margin":
            out[k] = (
                rel("Gross profit reported")
                if gross
                else na("No gross profit reported: operating margin drives costs")
            )
        elif k == "ebit_margin":
            out[k] = (
                na("Gross margin and operating expenses drive costs")
                if gross
                else rel("Drives costs (no gross profit reported)")
            )
        elif k == "opex_pct":
            out[k] = (
                rel("Operating expenses below gross profit")
                if gross
                else na("No gross profit reported: operating margin drives costs")
            )
        elif k in ("rd_pct", "sga_pct", "other_opex_pct"):
            line = {"rd_pct": "rd", "sga_pct": "sga", "other_opex_pct": ""}[k]
            if not gross:
                out[k] = na("No gross profit reported: operating margin drives costs")
            elif detail_opex:
                out[k] = rel("Operating expense line the model forecasts")
            elif line and has(line):
                out[k] = opt("Reported; operating expenses are modelled as one line (adding splits them)")
            else:
                out[k] = opt("Not reported separately (adding splits operating expenses)")
        elif k == "sbc_pct":
            out[k] = (
                rel("Stock-based compensation reported")
                if rates.get(k) or _f(base.get("sbc"))
                else opt("No stock-based compensation reported")
            )
        elif k == "tax_rate":
            out[k] = rel("Income tax")
        elif k == "capex_pct":
            reports = rates.get("capex_pct") or rates.get("da_pct") or _f(base.get("capex")) or has("ppe")
            out[k] = rel("Capex / PP&E reported") if reports else opt("No capex or PP&E reported")
        elif k == "dep_rate":
            out[k] = (
                rel("PP&E reported: depreciation on opening PP&E")
                if has("ppe")
                else na("No PP&E reported: D&A % revenue drives D&A")
            )
        elif k == "da_pct":
            out[k] = (
                na("PP&E reported: depreciation % opening PP&E drives D&A")
                if has("ppe")
                else rel("D&A % revenue (no PP&E reported)")
            )
        elif k == "amort_rate":
            out[k] = (
                rel("Intangible assets reported")
                if _f(base.get("intangibles"))
                else na("No intangible assets reported")
            )
        elif k in reported:
            line = reported[k][0]
            out[k] = (
                rel(f"{line.capitalize()} reported")
                if _f(base.get(line))
                else na(f"No {reported[k][1]} reported")
            )
        elif k in ("other_ca_pct", "other_cl_pct"):
            line = "other_current_assets" if k == "other_ca_pct" else "other_current_liabilities"
            out[k] = (
                rel("Reported on the balance sheet") if has(line) else na("Not reported on the balance sheet")
            )
        elif k == "nwc_pct":
            out[k] = (
                rel("Working capital in one line (no detail reported)")
                if k in need
                else na("Working capital is forecast line by line (days, other current items)")
            )
        elif k in ("debt_rate", "cash_yield"):
            if banklike:
                out[k] = na("Financial company: interest is in revenue and operating costs, not financing")
            elif k == "debt_rate":
                out[k] = rel("Debt outstanding") if debt or rates.get(k) else opt("No debt in the base year")
            else:
                out[k] = rel("Cash and securities held") if cash else opt("No cash in the base year")
        elif k == "other_income":
            set_now = any(a.get("driver") == k for a in payload.get("assumptions") or [])
            out[k] = (
                rel("Set from the reported quarters of the year in progress")
                if set_now
                else na("Only in a year in progress whose profit is set from its reported quarters")
            )
        elif k in ("debt_issuance", "debt_repayment"):
            out[k] = rel("Debt outstanding") if debt else opt("No debt in the base year")
        elif k == "dividend_pct":
            out[k] = rel("Dividends paid") if pays_div else opt("No dividends paid in the history")
        elif k == "buyback_pct":
            out[k] = rel("Shares repurchased") if pays_bb else opt("No buybacks in the history")
        elif k == "payout_pct":
            out[k] = (
                rel("Dividends and buybacks together")
                if pays_div or pays_bb
                else opt("No dividends or buybacks in the history")
            )
        elif k == "buyback_price":
            if not shares:
                out[k] = na("No diluted share count reported")
            else:
                out[k] = rel("Shares repurchased") if pays_bb else opt("No buybacks in the history")
        elif k == "dilution_pct":
            out[k] = rel("Diluted share count reported") if shares else na("No diluted share count reported")
        else:
            out[k] = opt("")
    return out


def choice(payload: dict[str, Any]) -> dict[str, list[str]]:
    got = _sched(payload).get(SHOWN_KEY) or {}
    return {
        "added": [str(k) for k in got.get("added") or []],
        "removed": [str(k) for k in got.get("removed") or []],
    }


def shown(payload: dict[str, Any]) -> list[str]:
    """Keys shown, in panel order: relevant + added - removed, never a key the model cannot use."""
    st = status(payload)
    ch = choice(payload)
    keys = []
    for k in catalog(payload):
        s = st.get(k)
        if s is None or s.state == "na":
            continue
        if (s.state == "relevant" or k in ch["added"]) and k not in ch["removed"]:
            keys.append(k)
    return keys


def hidden(payload: dict[str, Any]) -> list[tuple[str, Status]]:
    """Keys not shown (the picker's list), in panel order, with their status."""
    st = status(payload)
    on = set(shown(payload))
    return [(k, st[k]) for k in catalog(payload) if k not in on and k in st]


def _record(payload: dict[str, Any], key: str, add: bool) -> dict[str, Any]:
    out = copy.deepcopy(payload)
    sched = out.setdefault("schedules", {})
    ch = choice(out)
    added = [k for k in ch["added"] if k != key]
    removed = [k for k in ch["removed"] if k != key]
    relevant = status(out).get(key, Status("optional", "")).state == "relevant"
    if add and not relevant:
        added.append(key)
    if not add and relevant:
        removed.append(key)
    sched[SHOWN_KEY] = {"added": added, "removed": removed}
    return out


def remove(payload: dict[str, Any], key: str) -> dict[str, Any]:
    """Hide a slider. Its assumption rows stay (the model and the grid keep using them)."""
    return _record(payload, key, add=False)


def add(payload: dict[str, Any], key: str) -> dict[str, Any]:
    """Show a slider; create its assumption rows in every case when they are missing so the model uses it.
    Keys the model cannot use for this company are refused (payload unchanged)."""
    st = status(payload).get(key)
    if st is None or st.state == "na":
        return payload
    return ensure_rows(_record(payload, key, add=True), key)


# ------------------------------------------------------------------ assumption rows for an added slider
def _drivers_for(payload: dict[str, Any], key: str) -> list[str]:
    """Drivers a slider key needs rows for, so the model actually uses it."""
    have = _case_drivers(payload)
    if key in GROWTH_KEYS:
        return [] if "revenue_growth" in have else ["revenue_growth"]
    if key.startswith(disc.SEG_PREFIX):
        return segment_keys(payload)  # segments drive revenue only when every segment has a row
    if key in ("opex_pct", "rd_pct", "sga_pct", "other_opex_pct"):
        if key == "opex_pct" and not ({"rd_pct", "sga_pct"} & have):
            return ["opex_pct"]
        if key == "opex_pct":
            return []
        return ["rd_pct", "sga_pct", "other_opex_pct"]
    if key in ("payout_pct", "dividend_pct", "buyback_pct"):
        if key == "payout_pct" and not ({"dividend_pct", "buyback_pct"} & have):
            return ["payout_pct"]
        return [] if key == "payout_pct" else ["dividend_pct", "buyback_pct"]
    if key in WEIGHT_KEYS:
        return []
    return [key]


def _history_or_zero(driver: str, base: dict[str, Any], rates: dict[str, Any]) -> tuple[float, str]:
    """History when the company reports the line; zero for a line it does not report (never a generic
    fallback); the forecast's own defaults for rates, debt flows and share inputs."""
    if rates.get(driver) or driver not in DEFAULTS or driver in KEEP_DEFAULT:
        return default_value(driver, base, rates)
    return 0.0, "Not reported: starts at zero"


def ensure_rows(payload: dict[str, Any], key: str) -> dict[str, Any]:
    """Create the missing assumption rows a slider key needs, in every case.

    Detailed lines that split a summary line keep its total: adding R&D or SG&A to a case modelled with
    one operating-expense line sets R&D and SG&A from history (zero if not reported) and other operating
    expenses to the rest; dividends / buybacks split total payout the same way."""
    base = _base(payload)
    if not base:
        return payload
    out = copy.deepcopy(payload)
    rates = _sched(out).get("base_rates") or {}
    periods: list[str] = base.get("periods") or []
    drivers = _drivers_for(out, key)
    defaults = {(a["driver"], a["case"]): a for a in default_cases(base, rates)} if drivers else {}
    assumptions = list(out.get("assumptions") or [])
    for case in CASES:
        have = {a["driver"]: a for a in assumptions if a.get("case") == case}
        if not have:
            continue  # a case the analyst has not built
        missing = [d for d in drivers if d not in have]
        if not missing:
            continue
        summary = {"rd_pct": "opex_pct", "sga_pct": "opex_pct", "other_opex_pct": "opex_pct"}
        summary |= {"dividend_pct": "payout_pct", "buyback_pct": "payout_pct"}
        rest = {"opex_pct": "other_opex_pct", "payout_pct": "buyback_pct"}
        for d in missing:
            total_key = summary.get(d)
            total = (have.get(total_key) or {}).get("values") if total_key else None
            if total and total_key and d == rest[total_key]:
                parts = [p for p in drivers if p != d]
                vals: dict[str, float] = {}
                for p in periods:
                    used = sum(float(((have.get(x) or {}).get("values") or {}).get(p) or 0.0) for x in parts)
                    vals[p] = round(float(total.get(p) or 0.0) - used, 6)
                label = "operating expenses" if total_key == "opex_pct" else "payout"
                method = f"Rest of total {label} (total kept)"
            elif (d, case) in defaults and not total:
                row = defaults[(d, case)]
                assumptions.append({**row, "rationale": f"Added with its slider. {row['rationale']}".strip()})
                have[d] = assumptions[-1]
                continue
            else:
                v, method = _history_or_zero(d, base, rates)
                vals = {p: round(v, 6) for p in periods}
            row = {
                "driver": d,
                "case": case,
                "values": vals,
                "rationale": f"Added with its slider. {method}.",
                "method": method,
                "evidence_ids": [],
                "is_outlier": False,
                "outlier_justification": "",
            }
            assumptions.append(row)
            have[d] = row
    out["assumptions"] = assumptions
    return out
