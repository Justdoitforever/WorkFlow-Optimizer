"""Stage 4 adjustable inputs: specs (ranges, steps, units), payload helpers, and the shared CAPM / WACC
maths for reading discount inputs.

Stage 4 is the forecast, so its sliders are operating drivers only: forecast drivers per case (revenue
growth path, margins, capex, D&A, working capital, operating tax rate, payout, interest rate on debt,
interest on cash), written into ``assumptions`` and recomputed by ``erw.engine.forecast.recalc``, plus
the case weights.

The discount-rate, capital-structure and terminal-value inputs (risk-free, beta, ERP, size premium,
marginal cost of debt and tax shield, target debt weight, terminal beta, terminal growth, exit multiple)
belong to Stage 5, which prices the forecast: they are set on the Stage 5 page next to the WACC x growth
sensitivity, and changing them does not reopen the forecast. Older forecasts may still carry them in
``discount_inputs``; ``discount_inputs`` and ``rates`` read those, and Stage 5 layers them under its own.

Values are stored as fractions (0.05 = 5%); specs carry a display ``scale`` (100 for percentages) so
sliders and boxes show familiar numbers. Pure functions, no Dash.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any

from erw.engine import driver_tree, model3
from erw.engine import valuation as val
from erw.engine.forecast import CASES, default_value, required_drivers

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
    "financing": "Debt schedule and share count",
    "bank": "Bank: balance sheet, margin, costs and credit",
    "saas": "Software / SaaS: ARR, retention, mix, costs and billings",
    "retail": "Retail: comparable sales, stores, other income and cost leverage",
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
        help="R&D + SG&A + other. Moving it scales each line in proportion; the lines have their own "
        "sliders.",
    ),
    InputSpec("rd_pct", "R&D % revenue", "margins", 0, 60, 0.25),
    InputSpec("sga_pct", "SG&A % revenue", "margins", 0, 60, 0.25),
    InputSpec(
        "other_opex_pct",
        "Other operating expenses % revenue",
        "margins",
        -20,
        50,
        0.25,
        help="Operating expenses outside R&D and SG&A (negative for net operating income).",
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
    InputSpec(
        "sbc_pct",
        "Stock-based compensation % revenue",
        "margins",
        0,
        30,
        0.25,
        help="Inside the costs above; added back in cash from operations, credited to paid-in capital.",
    ),
    InputSpec("capex_pct", "Capex % revenue", "reinvestment", 0, 30, 0.25),
    InputSpec(
        "dep_rate",
        "Depreciation % opening PP&E",
        "reinvestment",
        0,
        60,
        0.5,
        help="PP&E roll-forward: closing = opening + capex - depreciation.",
    ),
    InputSpec(
        "amort_rate",
        "Amortization % opening intangibles",
        "reinvestment",
        0,
        60,
        0.5,
        help="Intangibles roll-forward: closing = opening - amortization (no new acquisitions).",
    ),
    InputSpec("dso", "Receivable days (DSO)", "reinvestment", 0, 180, 1, scale=1.0, unit="days"),
    InputSpec("dio", "Inventory days (DIO)", "reinvestment", 0, 365, 1, scale=1.0, unit="days"),
    InputSpec("dpo", "Payable days (DPO)", "reinvestment", 0, 180, 1, scale=1.0, unit="days"),
    InputSpec("other_ca_pct", "Other current assets % revenue", "reinvestment", -20, 80, 0.5),
    InputSpec("other_cl_pct", "Other current liabilities % revenue", "reinvestment", -20, 80, 0.5),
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
    InputSpec(
        "tax_rate",
        "Effective (operating) tax rate",
        "tax_capital",
        0,
        40,
        0.5,
        help="Cash taxes in the forecast. The marginal rate for the debt tax shield is set in Stage 5.",
    ),
    InputSpec(
        "payout_pct",
        "Buybacks + dividends % net income",
        "tax_capital",
        0,
        150,
        1,
        help="Cash returned to shareholders. Moving it scales dividends and buybacks in proportion.",
    ),
    InputSpec("dividend_pct", "Dividends % net income", "tax_capital", 0, 150, 1),
    InputSpec("buyback_pct", "Buybacks % net income", "tax_capital", 0, 150, 1),
    InputSpec(
        "debt_rate",
        "Interest rate on debt",
        "tax_capital",
        0,
        15,
        0.25,
        help="The company's current borrowing cost, for interest expense. Stage 5 sets the marginal "
        "cost of debt for WACC and checks it against this.",
    ),
    InputSpec("cash_yield", "Interest earned on cash", "tax_capital", 0, 10, 0.25),
    # $M and $/share inputs: the box takes the wide range; the slider's range is set per company
    # (``bounds``) from the base-year debt, revenue and the buyback price placeholder
    InputSpec(
        "other_income",
        "Other income and minority interests, pre-tax",
        "financing",
        -1_000_000,
        1_000_000,
        1,
        scale=1.0,
        unit="$M",
        help="What net income of the year in progress needs beside operating income, interest and tax, from "
        "the reported quarters. Later years assume none.",
    ),
    InputSpec(
        "debt_issuance",
        "Debt issued per year",
        "financing",
        0,
        1_000_000,
        1,
        scale=1.0,
        unit="$M",
        help="New borrowing each forecast year.",
    ),
    InputSpec(
        "debt_repayment",
        "Debt repaid per year",
        "financing",
        0,
        1_000_000,
        1,
        scale=1.0,
        unit="$M",
        help="Scheduled maturities; capped at the debt outstanding.",
    ),
    InputSpec(
        "buyback_price",
        "Buyback price",
        "financing",
        0,
        1_000_000,
        0.5,
        scale=1.0,
        unit="$/sh",
        help="Average price paid for repurchased shares; sets how many shares buybacks retire.",
    ),
    InputSpec(
        "dilution_pct",
        "New shares issued % opening shares",
        "financing",
        -10,
        10,
        0.1,
        help="Gross issuance from stock compensation and option exercises.",
    ),
    # the bank template (erw.engine.bank_model); growth keys fade to their final-year rate like segments
    InputSpec("loan_growth", "Loan growth, first forecast year", "bank", -20, 40, 0.25),
    InputSpec("deposit_growth", "Deposit growth, first forecast year", "bank", -20, 40, 0.25),
    InputSpec("fee_growth", "Fee income growth, first forecast year", "bank", -30, 50, 0.5),
    InputSpec(
        "nim",
        "Net interest margin",
        "bank",
        0,
        8,
        0.01,
        help="Net interest income / average earning assets (cash, securities, loans, other earning assets).",
    ),
    # the spread build: yields on assets and costs of funding (NIM is then an output)
    InputSpec(
        "loan_yield",
        "Yield on loans",
        "bank",
        0,
        15,
        0.01,
        help="Interest and fees on loans / average net loans.",
    ),
    InputSpec(
        "other_yield",
        "Yield on cash, securities and other earning assets",
        "bank",
        0,
        15,
        0.01,
        help="Interest on everything but loans / average cash, securities and other earning assets.",
    ),
    InputSpec(
        "asset_yield",
        "Yield on earning assets",
        "bank",
        0,
        15,
        0.01,
        help="Interest income / average earning assets (the filing does not split out interest on loans).",
    ),
    InputSpec(
        "nib_share",
        "Noninterest-bearing deposits % deposits",
        "bank",
        0,
        80,
        0.25,
        help="The share of deposits that pays no interest.",
    ),
    InputSpec(
        "deposit_cost",
        "Cost of interest-bearing deposits",
        "bank",
        0,
        10,
        0.01,
        help="Interest on deposits / average interest-bearing deposits.",
    ),
    InputSpec(
        "funding_cost",
        "Cost of borrowings and other funding",
        "bank",
        0,
        15,
        0.01,
        help="Interest expense other than on deposits / average long-term and short-term borrowings.",
    ),
    InputSpec(
        "cost_of_funds",
        "Cost of funds (deposits and borrowings)",
        "bank",
        0,
        10,
        0.01,
        help="Interest expense / average deposits and borrowings (the filing does not split out interest on "
        "deposits).",
    ),
    InputSpec("efficiency_ratio", "Efficiency ratio (expense / revenue)", "bank", 20, 100, 0.25),
    InputSpec("nco_rate", "Net charge-offs % average loans", "bank", 0, 8, 0.01),
    InputSpec("reserve_ratio", "Allowance % gross loans", "bank", 0, 8, 0.01),
    InputSpec("credit_cost", "Provision % average loans", "bank", 0, 8, 0.01),
    InputSpec("cash_pct_deposits", "Cash % deposits", "bank", 0, 60, 0.5),
    InputSpec("securities_pct_deposits", "Investment securities % deposits", "bank", 0, 100, 0.5),
    InputSpec("cet1_target", "CET1 target (limits buybacks)", "bank", 4, 20, 0.1),
    # the SaaS template (erw.engine.saas_model). Each company's revenue build uses one growth driver, one
    # retention rate and one conversion ratio of its own kind (ARR, revenue, cRPO, customers or subscription
    # revenue): one slider each, set on that driver (SAAS_ALIAS). Growth and retention fade from the first
    # forecast year to the row's final-year rate; the other rates are set flat. Rarer drivers (revenue per
    # customer, services growth, cost per employee) are edited in the grid.
    InputSpec(
        "saas_growth",
        "Revenue build growth driver, first forecast year",
        "saas",
        -20,
        100,
        0.25,
        help="New-logo ARR, ARR, cRPO, customer or subscription growth: whichever builds the revenue.",
    ),
    InputSpec(
        "saas_retention",
        "Net revenue retention, first forecast year",
        "saas",
        70,
        180,
        0.5,
        help="Shown only when the company reports it (ARR-based or revenue-based).",
    ),
    InputSpec(
        "arr_grr",
        "Gross revenue retention (ARR)",
        "saas",
        50,
        100,
        0.25,
        help="Shown only when the company reports it; churn = opening ARR x (1 - GRR).",
    ),
    InputSpec(
        "saas_coverage",
        "Revenue / average ARR, or opening cRPO / revenue",
        "saas",
        30,
        150,
        0.5,
    ),
    InputSpec("subscription_gm", "Subscription gross margin", "saas", 0, 98, 0.25),
    InputSpec("services_gm", "Services gross margin", "saas", -100, 90, 0.5),
    InputSpec("sm_pct", "Sales and marketing % revenue", "saas", 0, 100, 0.25),
    InputSpec("ga_pct", "General and administrative % revenue", "saas", 0, 60, 0.25),
    InputSpec("cap_software_pct", "Capitalised software % revenue", "saas", 0, 20, 0.1),
    InputSpec("deferred_pct", "Current deferred revenue % revenue", "saas", 0, 200, 0.5),
    InputSpec(
        "buyback_fcf_pct",
        "Buybacks % free cash flow",
        "saas",
        0,
        100,
        1,
        help="Share repurchases as a share of the year's free cash flow; none in a year FCF is negative.",
    ),
    # the retail template (erw.engine.retail_model)
    InputSpec(
        "retail_comp",
        "Comparable sales growth, first forecast year",
        "retail",
        -20,
        25,
        0.25,
        help="With segments: their average; moving it moves every segment by the same points. Single "
        "segments are in the year-by-year grid.",
    ),
    InputSpec("noncomp_growth", "Growth from new stores and other, first year", "retail", -15, 25, 0.25),
    InputSpec("net_new_stores", "Net new stores a year", "retail", -500, 1500, 5, scale=1.0, unit="stores"),
    InputSpec("new_store_productivity", "New-store sales % of an average store", "retail", 0, 150, 5),
    InputSpec(
        "other_income_growth",
        "Membership, credit and other income growth, first year",
        "retail",
        -20,
        30,
        0.5,
    ),
    InputSpec(
        "fixed_cost_share",
        "Fixed share of operating costs",
        "retail",
        0,
        80,
        1,
        help="Costs that do not move with sales: they take a larger share when comparable sales are weak.",
    ),
    InputSpec("leverage_point", "Comparable sales that hold the cost ratio", "retail", 0, 8, 0.25),
    InputSpec("weight_base", "Base case weight", "weights", 0, 100, 5, per_case=False),
    InputSpec("weight_upside", "Upside case weight", "weights", 0, 100, 5, per_case=False),
    InputSpec("weight_downside", "Downside case weight", "weights", 0, 100, 5, per_case=False),
]
SPEC = {s.key: s for s in SPECS}
# a SaaS slider -> the drivers it sets, the first the case has (one per company's revenue build)
SAAS_ALIAS: dict[str, tuple[str, ...]] = {
    "saas_growth": (
        "new_logo_pct",
        "arr_growth",
        "new_customer_pct",
        "crpo_growth",
        "customer_growth",
        "subscription_growth",
    ),
    "saas_retention": ("arr_nrr", "rev_nrr"),
    "saas_coverage": ("arr_conversion", "crpo_coverage"),
}


def alias_driver(drivers: Any, key: str) -> str | None:
    """The driver a SaaS slider sets for this company (the first of SAAS_ALIAS[key] in ``drivers``)."""
    return next((d for d in SAAS_ALIAS.get(key, ()) if d in drivers), None)


# One growth slider per reported revenue segment (driver ``seg:<line_id>``): first-year growth, fading in a
# straight line to the segment's final-year rate. The key is the driver itself, so one shared spec.
SEG_PREFIX = "seg:"
SEG_SPEC = InputSpec(
    "seg",
    "Segment revenue growth, first forecast year",
    "revenue",
    -50,
    150,
    0.5,
    help="Fades in a straight line to this segment's final-year rate (set single years in the grid).",
)
DRIVER_KEYS = (
    "gross_margin",
    "opex_pct",
    "rd_pct",
    "sga_pct",
    "other_opex_pct",
    "ebit_margin",
    "sbc_pct",
    "capex_pct",
    "dep_rate",
    "amort_rate",
    "da_pct",
    "dso",
    "dio",
    "dpo",
    "other_ca_pct",
    "other_cl_pct",
    "nwc_pct",
    "tax_rate",
    "payout_pct",
    "dividend_pct",
    "buyback_pct",
    "debt_rate",
    "cash_yield",
    "other_income",
    "debt_issuance",
    "debt_repayment",
    "buyback_price",
    "dilution_pct",
    "nim",
    "loan_yield",
    "other_yield",
    "asset_yield",
    "nib_share",
    "deposit_cost",
    "funding_cost",
    "cost_of_funds",
    "efficiency_ratio",
    "nco_rate",
    "reserve_ratio",
    "credit_cost",
    "cash_pct_deposits",
    "securities_pct_deposits",
    "cet1_target",
    "arr_grr",
    "arr_conversion",
    "crpo_coverage",
    "subscription_gm",
    "services_gm",
    "sm_pct",
    "ga_pct",
    "cap_software_pct",
    "deferred_pct",
    "buyback_fcf_pct",
    "cost_per_head_growth",
    "net_new_stores",
    "new_store_productivity",
    "fixed_cost_share",
    "leverage_point",
)
# bank and SaaS growth drivers: the slider sets the first forecast year, fading to the row's final-year rate
FADE_KEYS = (
    "loan_growth",
    "deposit_growth",
    "fee_growth",
    "arr_growth",
    "arr_nrr",
    "new_logo_pct",
    "rev_nrr",
    "new_customer_pct",
    "crpo_growth",
    "customer_growth",
    "arpu_growth",
    "subscription_growth",
    "services_growth",
    "comp_sales",
    "noncomp_growth",
    "other_income_growth",
)
TREE_METHOD = driver_tree.TREE_METHOD  # rows a driver tree compiles; sliders leave them


def spec_of(key: str) -> InputSpec:
    """The spec for a slider key, segment growth keys (``seg:<line_id>``) included."""
    if key.startswith(SEG_PREFIX):
        return SEG_SPEC
    return SPEC[key]


# A summary slider over detailed drivers: reading sums them; writing scales each in proportion
COMPOSITE = {
    "opex_pct": ("rd_pct", "sga_pct", "other_opex_pct"),
    "payout_pct": ("dividend_pct", "buyback_pct"),
}
# Discount-rate and terminal keys: Stage 5 inputs, read here only from older forecasts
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

# Defaults and sources are Stage 5's (erw.engine.valuation.DEFAULT_INPUTS), so both pages start from the
# same numbers and Stage 5's source checks recognise untouched defaults.
DEFAULT_DISCOUNT: dict[str, dict[str, Any]] = {
    k: copy.deepcopy(v)
    for k, v in val.DEFAULT_INPUTS.items()
    if k in val.DISCOUNT_KEYS and isinstance(v, dict)
}
DEFAULT_WEIGHTS = {"base": 0.5, "upside": 0.25, "downside": 0.25}


# ------------------------------------------------------------------ slider <-> box helpers
def to_display(key: str, value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value) * spec_of(key).scale, 4)


def from_display(key: str, shown: Any) -> float | None:
    """Box or slider value (display units) -> stored fraction, clamped to the spec's range."""
    if shown is None or shown == "":
        return None
    try:
        v = float(shown)
    except (TypeError, ValueError):
        return None
    s = spec_of(key)
    v = max(s.lo, min(s.hi, v))
    return round(v / s.scale, 6)


def sync(key: str, slider: Any, box: Any, changed: str) -> tuple[float | None, float | None]:
    """Keep a slider and its box equal: the one that changed wins; out-of-range typing is clamped."""
    stored = from_display(key, box if changed == "box" else slider)
    shown = to_display(key, stored)
    return shown, shown


def marks(key: str, lo: float | None = None, hi: float | None = None) -> dict[float, str]:
    s = spec_of(key)
    lo = s.lo if lo is None else lo
    hi = s.hi if hi is None else hi
    pts = [lo, (lo + hi) / 2, hi]
    if s.unit == "$/sh":
        return {p: f"${p:,.4g}" for p in pts}
    if s.unit == "$M":
        return {p: f"{p:,.0f}" for p in pts}
    return {p: f"{p:g}{s.unit}" for p in pts}


def _nice(x: float) -> float:
    """Smallest 1 / 2 / 2.5 / 5 x 10^n at or above ``x`` (x > 0)."""
    e = 10 ** math.floor(math.log10(x))
    return next((m * e for m in (1, 2, 2.5, 5) if m * e >= x - 1e-9), 10 * e)


def bounds(payload: dict[str, Any], key: str, current: float | None = None) -> tuple[float, float, float]:
    """Slider (lo, hi, step) in display units. Fixed for % and day inputs; for $M and $/share inputs the
    range follows the company (base-year debt and revenue; the buyback price placeholder) and widens to
    take in the current value. The box still accepts anything in the spec's wide range."""
    s = spec_of(key)
    if s.unit not in ("$M", "$/sh"):
        return s.lo, s.hi, s.step
    base = (payload.get("schedules") or {}).get("base") or {}
    if s.unit == "$M":
        ref = max(float(base.get("debt") or 0.0), 0.1 * float(base.get("revenue") or 0.0), 10.0)
        hi = _nice(max(ref, 1.5 * abs(current or 0.0)))
        return (-hi if s.lo < 0 else 0.0), hi, max(_nice(hi / 400), 1.0)
    ref = 3 * max(default_value("buyback_price", base, {})[0], 5.0) if base else 100.0
    hi = _nice(max(ref, 1.5 * (current or 0.0)))
    return 0.0, hi, max(_nice(hi / 1000), 0.01)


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


def rates(
    inputs: dict[str, Any], market_debt_weight: float | None = None, base: dict[str, Any] | None = None
) -> dict[str, float | None]:
    """Cost of equity (CAPM + size premium), after-tax cost of debt, WACC and terminal WACC, computed by
    Stage 5's ``wacc_rates`` on ``merge_inputs({}, base, inputs)`` so the two pages cannot drift.

    Debt weight: the target when one is set; else ``market_debt_weight`` if given; else Stage 5's market
    weights, which need a share price, so at Stage 4 (no price yet) the WACC is all-equity.
    """
    stage4 = {k: v for k, v in (inputs or {}).items() if k in val.DISCOUNT_KEYS}
    if market_debt_weight is not None and _val(stage4, "target_debt_weight") is None:
        stage4["target_debt_weight"] = {"value": market_debt_weight}
    merged = val.merge_inputs({}, base, stage4)
    r: dict[str, float | None] = dict(val.wacc_rates(merged))
    r["terminal_growth"] = _val(merged, "terminal_growth")
    return r


def warnings(payload: dict[str, Any]) -> list[str]:
    """Guard-rails shown next to the Stage 4 inputs (discount-rate checks are Stage 5's)."""
    out = []
    weights = payload.get("case_weights") or {}
    if weights and abs(sum(weights.values()) - 1.0) > 1e-6:
        out.append(f"Case weights sum to {sum(weights.values()):.0%}, not 100%.")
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
    keys = {"weight_base", "weight_upside", "weight_downside"}
    if base:
        need = set(required_drivers(base))
        if base.get("template") == "bank":
            return keys | (need & {*DRIVER_KEYS, *FADE_KEYS})
        if base.get("template") == "retail":
            return keys | {"retail_comp"} | (need & {*DRIVER_KEYS, *FADE_KEYS} & set(SPEC))
        if base.get("template") == "saas":
            # the SaaS build's own drivers; one revenue-growth slider only when revenue is the general line
            # (S&M and G&A replace SG&A, so no opex total; buybacks follow free cash flow, so no payout total)
            if "revenue_growth" in need:
                keys |= {"growth_y1", "growth_final"}
            keys |= {k for k in SAAS_ALIAS if alias_driver(need, k)}
            return keys | (need & {*DRIVER_KEYS, *FADE_KEYS} & set(SPEC))
        keys |= {"growth_y1", "growth_final"} | (need & set(DRIVER_KEYS))
        keys |= {k for k, parts in COMPOSITE.items() if need & set(parts)}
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
    growth_keys = [k for k in vals if k.startswith("seg:")]
    if periods and growth_keys and not growth:
        out["growth_y1"] = _blend(vals, growth_keys, periods[0])
        out["growth_final"] = _blend(vals, growth_keys, periods[-1])
    for k in DRIVER_KEYS:
        v = vals.get(k) or {}
        parts = [p for p in COMPOSITE.get(k, ()) if p in vals]
        if periods and parts:
            out[k] = round(sum((vals[p] or {}).get(periods[0]) or 0.0 for p in parts), 6)
        elif periods and v:
            out[k] = v.get(periods[0])
    for k in growth_keys:
        out[k] = (vals[k] or {}).get(periods[0]) if periods else None
    for k in FADE_KEYS:
        out[k] = (vals.get(k) or {}).get(periods[0]) if periods and vals.get(k) else None
    for k in SAAS_ALIAS:
        d = alias_driver(vals, k)
        out[k] = out.get(d) if d else None
    comps = _comps(vals)
    out["retail_comp"] = _blend(vals, comps, periods[0]) if periods and comps else None
    weights = payload.get("case_weights") or DEFAULT_WEIGHTS
    for c in CASES:
        out[f"weight_{c}"] = weights.get(c, 0.0)
    return out


def _comps(vals: dict[str, Any]) -> list[str]:
    """The comparable-sales drivers of a retail case: the company's, or one per segment."""
    return [k for k in vals if k == "comp_sales" or k.startswith(model3.COMP_PREFIX)]


def _blend(vals: dict[str, dict[str, float]], keys: list[str], period: str) -> float | None:
    got = [float(v) for k in keys if isinstance(v := vals[k].get(period), (int, float))]
    return round(sum(got) / len(got), 6) if got else None


def write(payload: dict[str, Any], case: str, key: str, value: float | None) -> dict[str, Any]:
    """Payload with one input changed. Driver inputs set every forecast year of the case (revenue growth
    fades linearly from the first-year to the final-year rate); case weights go to ``case_weights``.
    Discount-rate and terminal keys are Stage 5's and are ignored here."""
    if key in SAAS_ALIAS:  # the driver this company's revenue build uses
        d = alias_driver(_case_values(payload, case), key)
        if d is None:
            return copy.deepcopy(payload)
        key = d
    out = copy.deepcopy(payload)
    periods = ((out.get("schedules") or {}).get("base") or {}).get("periods") or []
    if key == "retail_comp":
        comp = read(out, case)["retail_comp"]
        if value is None or comp is None or not periods:
            return out
        n = len(periods)
        for d in _comps(_case_values(out, case)):
            path = _case_values(out, case)[d]
            # the move fades to nothing by the last year, so each segment keeps its own long-run rate
            out = _set_driver(
                out,
                case,
                d,
                {
                    p: round(
                        float(path.get(p) or 0.0) + (value - comp) * (1 - i / (n - 1) if n > 1 else 1.0), 6
                    )
                    for i, p in enumerate(periods)
                },
            )
        return out
    owned = tree_owned(out, case)
    if key in ("growth_y1", "growth_final") and value is not None:
        cur = read(out, case)
        y1 = value if key == "growth_y1" else (cur["growth_y1"] or 0.0)
        yn = value if key == "growth_final" else (cur["growth_final"] or 0.0)
        path = _fade(y1, yn, periods)
        # segment models: every segment follows the same path (fine-tune segments in their own sliders or
        # the grid); rows a driver tree sets are left to the revenue build
        for seg in [k for k in _case_values(out, case) if k.startswith(SEG_PREFIX) and k not in owned]:
            out = _set_driver(out, case, seg, dict(path))
        if "revenue_growth" in owned:
            return out
        return _set_driver(out, case, "revenue_growth", path)
    if key in owned:
        return out
    if (key.startswith(SEG_PREFIX) or key in FADE_KEYS) and value is not None:
        cur_vals = _case_values(out, case).get(key) or {}
        final = cur_vals.get(periods[-1]) if periods else None
        yn = float(final) if isinstance(final, (int, float)) and len(periods) > 1 else value
        return _set_driver(out, case, key, _fade(value, yn, periods))
    vals = _case_values(out, case)
    parts = [p for p in COMPOSITE.get(key, ()) if p in vals]
    if parts and value is not None:
        for p in periods:
            now: dict[str, float] = {k: float((vals[k] or {}).get(p) or 0.0) for k in parts}
            total = sum(now.values())
            for k in parts:
                share = now[k] / total if total else (1.0 if k == parts[0] else 0.0)
                vals[k] = {**(vals[k] or {}), p: round(value * share, 6)}
        for k in parts:
            out = _set_driver(out, case, k, vals[k])
        return out
    if key in DRIVER_KEYS and value is not None:
        return _set_driver(out, case, key, {p: value for p in periods})
    if key.startswith("weight_") and value is not None:
        weights = dict(out.get("case_weights") or DEFAULT_WEIGHTS)
        weights[key.removeprefix("weight_")] = value
        out["case_weights"] = weights
    return out


def _fade(y1: float, yn: float, periods: list[str]) -> dict[str, float]:
    n = len(periods)
    return {p: round(y1 + (yn - y1) * (i / (n - 1) if n > 1 else 0.0), 6) for i, p in enumerate(periods)}


def tree_owned(payload: dict[str, Any], case: str) -> set[str]:
    """Drivers of this case set by an active driver tree (method "Driver tree ..."): the revenue build
    owns them, so sliders show them read-only and never write them."""
    return {
        a["driver"]
        for a in payload.get("assumptions") or []
        if a.get("case") == case and str(a.get("method") or "").startswith(TREE_METHOD)
    }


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
    sched = payload.get("schedules") or {}
    rates_ = sched.get("base_rates") or {}
    driver = "revenue_growth" if key in ("growth_y1", "growth_final") else key
    if key.startswith(SEG_PREFIX):
        g = ((sched.get("base") or {}).get("segment_growth") or {}).get(key.removeprefix(SEG_PREFIX))
        return f"History: last year's growth {g:.1%}" if isinstance(g, (int, float)) else ""
    if driver in rates_:
        r = rates_[driver]
        if SPEC.get(key) and SPEC[key].unit == "days":
            return (
                f"History: 3-yr avg {r['avg3']:.0f}, last {r['last']:.0f}, "
                f"range {r['min']:.0f} to {r['max']:.0f} days"
            )
        return (
            f"History: 3-yr avg {r['avg3']:.1%}, last {r['last']:.1%}, range {r['min']:.1%} to {r['max']:.1%}"
        )
    return ""


# ------------------------------------------------------------------ Stage 5 sliders
# The discount-rate and terminal inputs as Stage 5 sliders, keyed the Stage 5 way (``tax_rate`` is the
# debt-shield rate). Display units match the Stage 5 rates table: % rows x100, x rows as is.
RATE_GROUPS = {"discount": "Discount rate & capital structure", "terminal": "Terminal value"}
RATE_SPECS: list[InputSpec] = [
    InputSpec(
        "risk_free", "Risk-free rate (10-year government yield)", "discount", 0, 10, 0.05, per_case=False
    ),
    InputSpec("erp", "Equity risk premium", "discount", 2, 10, 0.1, per_case=False),
    InputSpec(
        "beta",
        "Equity beta (forecast period)",
        "discount",
        0.3,
        3.0,
        0.05,
        scale=1.0,
        unit="",
        per_case=False,
        help="Regression or bottom-up (peer unlevered beta relevered).",
    ),
    InputSpec(
        "size_premium",
        "Size / company-specific premium",
        "discount",
        0,
        6,
        0.1,
        per_case=False,
        help="Added to the cost of equity; 0 for large caps.",
    ),
    InputSpec(
        "cost_of_debt",
        "Pre-tax cost of debt (marginal)",
        "discount",
        0,
        15,
        0.05,
        per_case=False,
        help="Yield on the company's bonds, or risk-free + credit spread. Checked against Stage 4's rate.",
    ),
    InputSpec(
        "tax_rate",
        "Tax rate for the debt shield",
        "discount",
        0,
        40,
        0.5,
        per_case=False,
        help="Marginal tax rate.",
    ),
    InputSpec(
        "target_debt_weight",
        "Target debt / (debt + equity)",
        "discount",
        0,
        80,
        0.5,
        per_case=False,
        help="Leave the box empty to use market weights from the share price and debt.",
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
        help="Below the terminal WACC, and no higher than the forecast's final-year growth.",
    ),
    InputSpec(
        "exit_multiple",
        "Exit multiple",
        "terminal",
        3,
        40,
        0.5,
        scale=1.0,
        unit="x",
        per_case=False,
        help="EV / EBIT or EV / EBITDA, as chosen under Market data and timing.",
    ),
]
RATE_SPEC = {s.key: s for s in RATE_SPECS}


def rate_marks(key: str) -> dict[float, str]:
    s = RATE_SPEC[key]
    return {p: f"{p:g}{s.unit}" for p in (s.lo, (s.lo + s.hi) / 2, s.hi)}


def clamp_rate(key: str, shown: Any) -> float | None:
    """A Stage 5 slider or box value in display units, clamped to its range (None if unusable)."""
    if shown is None or shown == "":
        return None
    try:
        v = float(shown)
    except (TypeError, ValueError):
        return None
    s = RATE_SPEC[key]
    return round(max(s.lo, min(s.hi, v)), 6)
