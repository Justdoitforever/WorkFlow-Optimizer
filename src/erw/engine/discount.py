"""Stage 4 adjustable inputs: specs (ranges, steps, units), CAPM / WACC maths and payload helpers.

Two kinds of input live on the Stage 4 page:

* forecast drivers per case (revenue growth path, margins, capex, D&A, working capital, tax, payout,
  interest), written into ``assumptions`` and recomputed by ``erw.engine.forecast.recalc``;
* discount-rate and capital-structure inputs (risk-free, beta, ERP, size premium, cost of debt, tax
  shield, target debt weight, terminal growth, exit multiple), stored in ``discount_inputs`` with the
  same ``{value, source, claim_type}`` entries as Stage 5's ``erw.engine.valuation.DEFAULT_INPUTS`` so
  Stage 5 can layer them under its own inputs; plus the case weights.

Values are stored as fractions (0.05 = 5%); specs carry a display ``scale`` (100 for percentages) so
sliders and boxes show familiar numbers. Pure functions, no Dash.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from erw.engine.forecast import CASES, required_drivers

ANALYST_SOURCE = "Analyst (Stage 4 inputs)"


@dataclass(frozen=True)
class InputSpec:
    key: str
    label: str
    group: str
    lo: float  # display units
    hi: float
    step: float
    scale: float = 100.0  # stored fraction x scale = display value
    unit: str = "%"
    per_case: bool = True
    help: str = ""


GROUPS = {
    "revenue": "Revenue",
    "margins": "Margins",
    "reinvestment": "Capex, D&A and working capital",
    "tax_capital": "Tax, payout and interest",
    "discount": "Discount rate & capital structure",
    "terminal": "Terminal value",
    "weights": "Case weights",
}

SPECS: list[InputSpec] = [
    InputSpec(
        "growth_y1",
        "Revenue growth, first forecast year",
        "revenue",
        -30,
        100,
        0.5,
        help="Years in between fade in a straight line to the final-year rate.",
    ),
    InputSpec(
        "growth_final",
        "Revenue growth, final forecast year",
        "revenue",
        -10,
        25,
        0.25,
        help="Should approach long-run nominal GDP growth (2-4%) by the end of the forecast.",
    ),
    InputSpec("gross_margin", "Gross margin", "margins", 0, 95, 0.5),
    InputSpec(
        "opex_pct",
        "Operating expenses % revenue",
        "margins",
        0,
        80,
        0.5,
        help="R&D + SG&A. Operating margin = gross margin - opex.",
    ),
    InputSpec(
        "ebit_margin",
        "Operating (EBIT) margin",
        "margins",
        -30,
        80,
        0.5,
        help="Used when the company does not report gross profit.",
    ),
    InputSpec("capex_pct", "Capex % revenue", "reinvestment", 0, 30, 0.25),
    InputSpec(
        "da_pct",
        "D&A % revenue",
        "reinvestment",
        0,
        20,
        0.25,
        help="Over time D&A converges toward maintenance capex.",
    ),
    InputSpec(
        "nwc_pct",
        "Net working capital % revenue",
        "reinvestment",
        -30,
        60,
        0.5,
        help="Receivables + inventory - payables, as % of revenue.",
    ),
    InputSpec("tax_rate", "Effective tax rate", "tax_capital", 0, 40, 0.5),
    InputSpec(
        "payout_pct",
        "Buybacks + dividends % net income",
        "tax_capital",
        0,
        150,
        1,
        help="Cash returned to shareholders; drives the cash balance and share count story.",
    ),
    InputSpec("debt_rate", "Interest rate on debt", "tax_capital", 0, 15, 0.25),
    InputSpec("cash_yield", "Interest earned on cash", "tax_capital", 0, 10, 0.25),
    # discount rate & capital structure (one set for all cases)
    InputSpec(
        "risk_free", "Risk-free rate (10-year government bond)", "discount", 0, 10, 0.05, per_case=False
    ),
    InputSpec(
        "beta",
        "Equity beta",
        "discount",
        0.3,
        3.0,
        0.05,
        scale=1.0,
        unit="",
        per_case=False,
        help="Regression or bottom-up (peer unlevered beta relevered).",
    ),
    InputSpec("erp", "Equity risk premium", "discount", 2, 10, 0.1, per_case=False),
    InputSpec(
        "size_premium",
        "Size / company-specific premium",
        "discount",
        0,
        6,
        0.1,
        per_case=False,
        help="Optional add-on for small or idiosyncratic companies; 0 for large caps.",
    ),
    InputSpec(
        "cost_of_debt",
        "Pre-tax cost of debt",
        "discount",
        0,
        15,
        0.05,
        per_case=False,
        help="Yield on the company's bonds or risk-free + credit spread.",
    ),
    InputSpec(
        "tax_shield",
        "Tax rate for the debt shield",
        "discount",
        0,
        40,
        0.5,
        per_case=False,
        help="Marginal tax rate; Stage 5 calls this tax_rate.",
    ),
    InputSpec(
        "target_debt_weight",
        "Target debt / (debt + equity)",
        "discount",
        0,
        80,
        0.5,
        per_case=False,
        help="Capital structure for WACC. Leave at the market weight Stage 5 computes, or set a target.",
    ),
    InputSpec(
        "terminal_beta",
        "Terminal (mature) beta",
        "terminal",
        0.5,
        2.0,
        0.05,
        scale=1.0,
        unit="",
        per_case=False,
        help="Beta drifts toward 1 as growth matures; sets the terminal WACC.",
    ),
    InputSpec(
        "terminal_growth",
        "Terminal growth rate",
        "terminal",
        0,
        6,
        0.1,
        per_case=False,
        help="Must stay below the terminal WACC.",
    ),
    InputSpec(
        "exit_multiple",
        "Exit multiple (EV / EBIT)",
        "terminal",
        3,
        40,
        0.5,
        scale=1.0,
        unit="x",
        per_case=False,
    ),
    InputSpec("weight_base", "Base case weight", "weights", 0, 100, 5, per_case=False),
    InputSpec("weight_upside", "Upside case weight", "weights", 0, 100, 5, per_case=False),
    InputSpec("weight_downside", "Downside case weight", "weights", 0, 100, 5, per_case=False),
]
SPEC = {s.key: s for s in SPECS}
DRIVER_KEYS = (
    "gross_margin",
    "opex_pct",
    "ebit_margin",
    "capex_pct",
    "da_pct",
    "nwc_pct",
    "tax_rate",
    "payout_pct",
    "debt_rate",
    "cash_yield",
)
DISCOUNT_KEYS = (
    "risk_free",
    "beta",
    "erp",
    "size_premium",
    "cost_of_debt",
    "tax_shield",
    "target_debt_weight",
    "terminal_beta",
    "terminal_growth",
    "exit_multiple",
)
# Stage 4 key -> Stage 5 (erw.engine.valuation.DEFAULT_INPUTS) key, where they differ
STAGE5_KEY = {"tax_shield": "tax_rate"}

# Mirrors Stage 5's defaults so both pages start from the same numbers.
DEFAULT_DISCOUNT: dict[str, dict[str, Any]] = {
    "risk_free": {
        "value": 0.045,
        "source": "Default: enter the current 10-year Treasury yield",
        "claim_type": "reported_fact",
    },
    "beta": {
        "value": 1.2,
        "source": "Default: enter a regression or bottom-up beta",
        "claim_type": "analyst_assumption",
    },
    "erp": {
        "value": 0.05,
        "source": "Default: enter your equity risk premium and its source",
        "claim_type": "analyst_assumption",
    },
    "size_premium": {"value": 0.0, "source": "Default: none (large cap)", "claim_type": "analyst_assumption"},
    "cost_of_debt": {
        "value": 0.05,
        "source": "Default: enter the pre-tax cost of debt",
        "claim_type": "analyst_assumption",
    },
    "tax_rate": {
        "value": 0.21,
        "source": "Default: US federal statutory rate",
        "claim_type": "analyst_assumption",
    },
    "target_debt_weight": {
        "value": None,
        "source": "Default: market weights (computed in Stage 5)",
        "claim_type": "analyst_assumption",
    },
    "terminal_beta": {
        "value": 1.0,
        "source": "Default: beta drifts toward 1 at maturity",
        "claim_type": "analyst_assumption",
    },
    "terminal_growth": {
        "value": 0.03,
        "source": "Default: long-run nominal GDP growth",
        "claim_type": "analyst_assumption",
    },
    "exit_multiple": {
        "value": 12.0,
        "source": "Default: enter a peer-based exit multiple",
        "claim_type": "analyst_assumption",
    },
}
DEFAULT_WEIGHTS = {"base": 0.5, "upside": 0.25, "downside": 0.25}


# ------------------------------------------------------------------ slider <-> box helpers
def to_display(key: str, value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value) * SPEC[key].scale, 4)


def from_display(key: str, shown: Any) -> float | None:
    """Box or slider value (display units) -> stored fraction, clamped to the spec's range."""
    if shown is None or shown == "":
        return None
    try:
        v = float(shown)
    except (TypeError, ValueError):
        return None
    s = SPEC[key]
    v = max(s.lo, min(s.hi, v))
    return round(v / s.scale, 6)


def sync(key: str, slider: Any, box: Any, changed: str) -> tuple[float | None, float | None]:
    """Keep a slider and its box equal: the one that changed wins; out-of-range typing is clamped."""
    stored = from_display(key, box if changed == "box" else slider)
    shown = to_display(key, stored)
    return shown, shown


def marks(key: str) -> dict[float, str]:
    s = SPEC[key]
    unit = s.unit if s.unit != "%" else "%"
    pts = [s.lo, (s.lo + s.hi) / 2, s.hi]
    return {p: f"{p:g}{unit}" for p in pts}


# ------------------------------------------------------------------ CAPM / WACC
def _val(d: dict[str, Any], key: str) -> float | None:
    v = d.get(key)
    if isinstance(v, dict):
        v = v.get("value")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def discount_inputs(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Stored discount inputs over the defaults, keyed the Stage 5 way (tax_rate for the shield)."""
    out = copy.deepcopy(DEFAULT_DISCOUNT)
    for k, v in (payload.get("discount_inputs") or {}).items():
        if isinstance(v, dict):
            out[k] = {**out.get(k, {}), **v}
        elif v is not None:
            out[k] = {**out.get(k, {}), "value": v}
    return out


def rates(inputs: dict[str, Any], market_debt_weight: float | None = None) -> dict[str, float | None]:
    """Cost of equity (CAPM + size premium), after-tax cost of debt, WACC and terminal WACC.

    Debt weight: the target when one is set, else ``market_debt_weight`` (Stage 5 computes it from
    price, shares and debt), else 0.
    """
    rf, beta, erp = _val(inputs, "risk_free") or 0.0, _val(inputs, "beta") or 1.0, _val(inputs, "erp") or 0.0
    size = _val(inputs, "size_premium") or 0.0
    kd, tax = _val(inputs, "cost_of_debt") or 0.0, _val(inputs, "tax_rate") or 0.0
    tbeta = _val(inputs, "terminal_beta") or 1.0
    target = _val(inputs, "target_debt_weight")
    w_d = target if target is not None else (market_debt_weight or 0.0)
    ke, ke_t, kd_at = rf + beta * erp + size, rf + tbeta * erp + size, kd * (1 - tax)
    return {
        "cost_of_equity": ke,
        "terminal_cost_of_equity": ke_t,
        "after_tax_cost_of_debt": kd_at,
        "debt_weight": w_d,
        "equity_weight": 1 - w_d,
        "wacc": (1 - w_d) * ke + w_d * kd_at,
        "terminal_wacc": (1 - w_d) * ke_t + w_d * kd_at,
        "terminal_growth": _val(inputs, "terminal_growth"),
    }


def warnings(payload: dict[str, Any]) -> list[str]:
    """Guard-rails shown next to the inputs (the Stage 4 approval rule enforces the terminal one)."""
    inp = discount_inputs(payload)
    r = rates(inp)
    out = []
    g, tw = r["terminal_growth"], r["terminal_wacc"]
    if g is not None and tw is not None and g >= tw:
        out.append(
            f"Terminal growth {g:.1%} is not below the terminal WACC {tw:.1%}: the perpetuity value breaks."
        )
    weights = payload.get("case_weights") or {}
    if weights and abs(sum(weights.values()) - 1.0) > 1e-6:
        out.append(f"Case weights sum to {sum(weights.values()):.0%}, not 100%.")
    rf, ke = _val(inp, "risk_free") or 0.0, r["cost_of_equity"] or 0.0
    if ke > 0.20:
        out.append(f"Cost of equity {ke:.1%} is unusually high (check beta, ERP and premium).")
    if _val(inp, "cost_of_debt") is not None and (_val(inp, "cost_of_debt") or 0.0) < rf:
        out.append("Pre-tax cost of debt is below the risk-free rate.")
    outliers = sorted(
        {
            a["driver"]
            for a in payload.get("assumptions") or []
            if a.get("is_outlier") and not str(a.get("outlier_justification") or "").strip()
        }
    )
    if outliers:
        out.append(
            "Outside history without a reason (add one in the year-by-year grid): " + ", ".join(outliers)
        )
    return out


# ------------------------------------------------------------------ payload <-> inputs
def _case_values(payload: dict[str, Any], case: str) -> dict[str, dict[str, float]]:
    return {
        a["driver"]: a.get("values") or {} for a in payload.get("assumptions") or [] if a.get("case") == case
    }


def available(payload: dict[str, Any]) -> set[str]:
    """Keys that apply to this company's model (gross margin + opex, or EBIT margin)."""
    base = (payload.get("schedules") or {}).get("base") or {}
    keys = set(DISCOUNT_KEYS) | {"weight_base", "weight_upside", "weight_downside"}
    if base:
        keys |= {"growth_y1", "growth_final"} | (set(required_drivers(base)) & set(DRIVER_KEYS))
    return keys


def read(payload: dict[str, Any], case: str) -> dict[str, float | None]:
    """Stored value (fraction) for every spec key, for the given case."""
    vals = _case_values(payload, case)
    periods = ((payload.get("schedules") or {}).get("base") or {}).get("periods") or []
    out: dict[str, float | None] = {k: None for k in SPEC}
    growth = vals.get("revenue_growth") or {}
    if periods and growth:
        out["growth_y1"] = growth.get(periods[0])
        out["growth_final"] = growth.get(periods[-1])
    for k in DRIVER_KEYS:
        v = vals.get(k) or {}
        if periods and v:
            out[k] = v.get(periods[0])
    inp = discount_inputs(payload)
    for k in DISCOUNT_KEYS:
        out[k] = _val(inp, STAGE5_KEY.get(k, k))
    weights = payload.get("case_weights") or DEFAULT_WEIGHTS
    for c in CASES:
        out[f"weight_{c}"] = weights.get(c, 0.0)
    return out


def write(payload: dict[str, Any], case: str, key: str, value: float | None) -> dict[str, Any]:
    """Payload with one input changed. Driver inputs set every forecast year of the case (revenue growth
    fades linearly from the first-year to the final-year rate); discount inputs go to
    ``discount_inputs``; case weights to ``case_weights``."""
    out = copy.deepcopy(payload)
    periods = ((out.get("schedules") or {}).get("base") or {}).get("periods") or []
    if key in ("growth_y1", "growth_final") and value is not None:
        cur = read(out, case)
        y1 = value if key == "growth_y1" else (cur["growth_y1"] or 0.0)
        yn = value if key == "growth_final" else (cur["growth_final"] or 0.0)
        n = len(periods)
        path = {p: round(y1 + (yn - y1) * (i / (n - 1) if n > 1 else 0.0), 6) for i, p in enumerate(periods)}
        return _set_driver(out, case, "revenue_growth", path)
    if key in DRIVER_KEYS and value is not None:
        return _set_driver(out, case, key, {p: value for p in periods})
    if key in DISCOUNT_KEYS:
        k5 = STAGE5_KEY.get(key, key)
        inputs = dict(out.get("discount_inputs") or {})
        prev = dict(DEFAULT_DISCOUNT.get(k5, {}))
        prev.update(inputs.get(k5) or {})
        prev.update(value=value, source=ANALYST_SOURCE if value is not None else prev.get("source", ""))
        inputs[k5] = prev
        out["discount_inputs"] = inputs
        return out
    if key.startswith("weight_") and value is not None:
        weights = dict(out.get("case_weights") or DEFAULT_WEIGHTS)
        weights[key.removeprefix("weight_")] = value
        out["case_weights"] = weights
    return out


def _set_driver(payload: dict[str, Any], case: str, driver: str, values: dict[str, float]) -> dict[str, Any]:
    assumptions = []
    found = False
    for a in payload.get("assumptions") or []:
        if a.get("case") == case and a.get("driver") == driver:
            a = dict(a, values=dict(values))
            found = True
        assumptions.append(a)
    if not found and values:
        assumptions.append(
            {
                "driver": driver,
                "case": case,
                "values": dict(values),
                "rationale": ANALYST_SOURCE,
                "evidence_ids": [],
                "is_outlier": False,
                "outlier_justification": "",
            }
        )
    payload["assumptions"] = assumptions
    return payload


def history_hint(payload: dict[str, Any], key: str) -> str:
    """Short 'where the default comes from' line for an input."""
    rates_ = (payload.get("schedules") or {}).get("base_rates") or {}
    driver = "revenue_growth" if key in ("growth_y1", "growth_final") else key
    if driver in rates_:
        r = rates_[driver]
        return (
            f"History: 3-yr avg {r['avg3']:.1%}, last {r['last']:.1%}, range {r['min']:.1%} to {r['max']:.1%}"
        )
    if key in DISCOUNT_KEYS:
        src = (discount_inputs(payload).get(STAGE5_KEY.get(key, key)) or {}).get("source", "")
        return f"Source: {src}" if src else ""
    return ""
