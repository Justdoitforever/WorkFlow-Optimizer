"""Driver-based, fully linked three-statement forecast (blueprint 4.1-4.3, 4.5).

Drivers per forecast year and case -> income statement, balance sheet, cash flow statement and schedules
(``erw.engine.model3``), plus unlevered free cash flow, net debt and diluted shares for Stage 5.
Everything is recomputed from ``schedules.base`` (the reported base year), ``schedules.settings`` and
``assumptions``; ``recalc`` writes ``statements`` and ``model_checks`` and flags assumptions far outside
history. The Stage 4 approval rule recomputes too, so stale statements cannot be approved.

Older payloads keep working: a base without the linked-model detail maps onto the same lines
(``model3.opening``), and older drivers (``opex_pct``, ``da_pct``, ``nwc_pct``, ``payout_pct``) are used
whenever the detailed ones (R&D / SG&A %, depreciation % PP&E, DSO / DIO / DPO, dividends / buybacks %)
are absent.
"""

from __future__ import annotations

import copy
from typing import Any

from erw.engine import (
    bank_model,
    calibration,
    driver_tree,
    latest,
    model3,
    non_gaap,
    quarters,
    retail_model,
    saas_model,
    shocks,
)

DRIVERS: dict[str, tuple[str, str]] = {
    k: (s.label, s.kind)
    for k, s in {
        **model3.BANK_DRIVER_SPECS,
        **model3.SAAS_DRIVER_SPECS,
        **model3.RETAIL_DRIVER_SPECS,
        **model3.DRIVER_SPECS,
    }.items()
}
# outlier tolerance beyond the historical range, per kind (days in days, the rest in fraction points)
TOLERANCE = {"growth": 0.10, "margin": 0.05, "rate": 0.03, "payout": 0.25, "days": 20.0}
TERMINAL_GROWTH = 0.03
CASES = ("base", "upside", "downside")
# alternatives: the first group whose drivers are all present drives that part of the model
GROUPS: dict[str, list[list[str]]] = {
    "revenue": [["revenue_growth"]],  # or every segment's growth (see complete())
    "margin": [["gross_margin", "rd_pct", "sga_pct"], ["gross_margin", "opex_pct"], ["ebit_margin"]],
    "tax": [["tax_rate"]],
    "capex": [["capex_pct"]],
    "da": [["dep_rate"], ["da_pct"]],
    "working_capital": [["dso"], ["dio"], ["dpo"], ["nwc_pct"]],
    "payout": [["dividend_pct", "buyback_pct"], ["payout_pct"]],
    "interest": [["debt_rate", "cash_yield"]],
}


def detailed(base: dict[str, Any]) -> bool:
    return model3.is_detailed(base)


def required_drivers(base: dict[str, Any]) -> list[str]:
    """The drivers the model is built from for this base year, in display order (what the agent proposes).

    Detailed bases get one driver per forecast line (segments, R&D / SG&A, SBC, PP&E and intangibles,
    days, debt schedule, dividends and buybacks, shares); older bases the original summary drivers."""
    if bank_model.is_bank(base):
        return bank_model.required_drivers(base, base.get("capital"))
    if saas_model.is_saas(base):
        return saas_model.required_drivers(base)
    if retail_model.is_retail(base):
        return retail_model.required_drivers(base)
    has = lambda k: base.get(k) is not None  # noqa: E731
    gross = has("gross_profit")
    out: list[str] = [f"{model3.SEG_PREFIX}{s['line_id']}" for s in model3.base_segments(base)]
    out.append("revenue_growth")
    if not detailed(base):
        margin = ["gross_margin", "opex_pct"] if gross else ["ebit_margin"]
        return [
            "revenue_growth",
            *margin,
            "tax_rate",
            "da_pct",
            "capex_pct",
            "nwc_pct",
            "payout_pct",
            "debt_rate",
            "cash_yield",
        ]
    if gross:
        out.append("gross_margin")
        if has("rd") and has("sga"):
            out += ["rd_pct", "sga_pct", "other_opex_pct"]
        else:
            out.append("opex_pct")
    else:
        out.append("ebit_margin")
    out += ["sbc_pct", "tax_rate", "capex_pct"]
    out += ["dep_rate"] if has("ppe") else ["da_pct"]
    if base.get("intangibles"):
        out.append("amort_rate")
    if any(has(k) for k in ("receivables", "inventory", "payables")):
        # days only for the balances the company reports (no inventory days for a software company)
        out += [
            d for d, k in (("dso", "receivables"), ("dio", "inventory"), ("dpo", "payables")) if base.get(k)
        ]
        if base.get("other_current_assets") is not None:
            out += ["other_ca_pct", "other_cl_pct"]
    else:
        out.append("nwc_pct")
    out += ["debt_rate", "cash_yield", "debt_issuance", "debt_repayment", "dividend_pct", "buyback_pct"]
    if base.get("diluted_shares"):
        out += ["buyback_price", "dilution_pct"]
    return out


# ------------------------------------------------------------------ default assumptions
def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


# driver -> (fallback, lo, hi, history key: avg3 | last)
DEFAULTS: dict[str, tuple[float, float, float, str]] = {
    "gross_margin": (0.40, 0.0, 0.95, "avg3"),
    # operating costs / revenue: the last year is the run-rate a broker starts from (operating leverage
    # moves these steadily; a 3-year average puts back costs the company has already grown out of)
    "opex_pct": (0.20, 0.0, 0.9, "last"),
    "rd_pct": (0.10, 0.0, 0.6, "last"),
    "sga_pct": (0.10, 0.0, 0.6, "last"),
    "other_opex_pct": (0.0, -0.2, 0.5, "last"),
    "ebit_margin": (0.10, -0.5, 0.8, "avg3"),
    "sbc_pct": (0.0, 0.0, 0.4, "avg3"),
    "tax_rate": (0.21, 0.0, 0.35, "avg3"),
    "da_pct": (0.03, 0.0, 0.3, "avg3"),
    "capex_pct": (0.04, 0.0, 0.4, "avg3"),
    "dep_rate": (0.15, 0.0, 0.6, "avg3"),
    "amort_rate": (0.20, 0.0, 0.6, "avg3"),
    "dso": (45.0, 0.0, 365.0, "avg3"),
    "dio": (60.0, 0.0, 730.0, "avg3"),
    "dpo": (45.0, 0.0, 365.0, "avg3"),
    "other_ca_pct": (0.03, -0.5, 1.0, "last"),
    "other_cl_pct": (0.08, -0.5, 1.0, "last"),
    "nwc_pct": (0.10, -0.5, 1.0, "last"),
    "payout_pct": (0.0, 0.0, 1.5, "avg3"),
    "dividend_pct": (0.0, 0.0, 1.5, "avg3"),
    "buyback_pct": (0.0, 0.0, 1.5, "avg3"),
    "debt_rate": (0.045, 0.0, 0.15, "avg3"),
    "cash_yield": (0.03, 0.0, 0.10, "avg3"),
}
# ratios of two flows: their default starts from the latest twelve months when the current year's quarters
# are reported (erw.engine.latest). Days and other balance ratios keep the fiscal year end (seasonal
# quarter-end balances); rates on opening balances keep the fiscal year (an average over nine months is not
# a year's).
LATEST_DRIVERS = frozenset(
    {
        "gross_margin",
        "opex_pct",
        "rd_pct",
        "sga_pct",
        "other_opex_pct",
        "ebit_margin",
        "sbc_pct",
        "tax_rate",
        "da_pct",
        "capex_pct",
        "payout_pct",
        "dividend_pct",
        "buyback_pct",
    }
)
DEFAULT_NOTES = {
    "debt_rate": "Default 4.5% on opening debt (no interest expense in the history).",
    "cash_yield": "Default 3% on opening cash and marketable securities.",
    "debt_issuance": "No new debt by default: add planned issuance ($M).",
    "debt_repayment": "No repayment by default: add scheduled maturities ($M).",
    "dilution_pct": "New shares from stock compensation, % of opening shares.",
}


def pretax_stands_in(base: dict[str, Any], rates: dict[str, Any]) -> bool:
    """The model's one margin is the pre-tax margin: no gross profit build, no operating margin history."""
    return (
        base.get("gross_profit") is None and not rates.get("ebit_margin") and bool(rates.get("pretax_margin"))
    )


def default_value(driver: str, base: dict[str, Any], rates: dict[str, Any]) -> tuple[float, str]:
    """(default value, how it was set) for a flat driver."""
    if driver in ("debt_issuance", "debt_repayment"):
        return 0.0, "Default: none"
    if driver == "buyback_price":
        eps = base.get("eps_diluted")
        if not eps and base.get("net_income") and base.get("diluted_shares"):
            eps = base["net_income"] / base["diluted_shares"]
        if eps and eps > 0:
            return round(eps * 30, 2), (
                "No share price could be read: placeholder 30x last diluted EPS. Add the share price under "
                "Add inputs (e.g. “share price 245.10 on 2026-11-20”) and run the agent again"
            )
        eq, sh = base.get("equity"), base.get("diluted_shares")
        if eq and sh:
            return round(max(eq / sh, 0.01) * 3, 2), "Placeholder 3x book value per share: replace"
        return 0.0, "No share data"
    if driver == "dilution_pct":
        r = rates.get("share_change")
        if r:
            # net change = issuance - buybacks; gross issuance is at least the net increase
            return round(_clip(max(r["avg3"], 0.0) + 0.005, 0.0, 0.05), 4), "3-yr net share change + 0.5%"
        return 0.01, "Default 1%"
    if driver in ("debt_rate", "cash_yield") and base.get("interest_in_operations"):
        return 0.0, "Financial company: interest is in revenue and operating costs, not financing"
    if driver in ("debt_rate", "cash_yield") and pretax_stands_in(base, rates):
        # the margin is the pre-tax margin, which is after interest: a default rate would take it twice
        return 0.0, "The margin is the pre-tax margin, which is already after interest: none added"
    if driver == "debt_rate":
        # a captive finance arm: its interest is an operating cost, so the rate charged below operating
        # income is the rest of the company's interest over all debt (erw.engine.captive)
        from erw.engine import captive

        own = captive.product_interest_rate(base)
        if own is not None:
            return own
    fallback, lo, hi, key = DEFAULTS.get(driver, (0.0, -1e9, 1e9, "avg3"))
    hist = rates.get(driver)
    if driver == "buyback_pct" and hist and rates.get("dividend_pct"):
        return _buyback_share(hist, rates, base, lo, hi, key)
    if not hist:
        # no reported history: borrow a related ratio, or leave the line out (zero) rather than invent it
        alt = {"ebit_margin": "pretax_margin", "capex_pct": "da_pct"}.get(driver)
        if alt and rates.get(alt):
            v = _clip(rates[alt]["avg3"], lo, hi)
            why = {
                "ebit_margin": "Pre-tax margin, 3-yr average (no operating income reported)",
                "capex_pct": "Capex = D&A, 3-yr average (no capex reported)",
            }[driver]
            return round(v, 4), why
        if driver in ("nwc_pct", "other_ca_pct", "other_cl_pct", "capex_pct", "sbc_pct"):
            return 0.0, "Not reported: left at zero"
    if hist:
        raw, method = latest.level(hist, key)
        v = _clip(raw, lo, hi)
        if v != raw:
            method += f", capped to {lo:g}..{hi:g}"
        return round(v, 4), method
    return fallback, "Default (no history)"


def _buyback_share(
    hist: dict[str, Any], rates: dict[str, Any], base: dict[str, Any], lo: float, hi: float, key: str
) -> tuple[float, str]:
    """Buybacks as a share of net income, no more than free cash flow can pay after the dividend (net
    income where the filings give no free cash flow). A company that paid out more did so from its cash or
    by borrowing; held for five years with no new debt in the defaults, that drives cash below zero."""
    raw, method = latest.level(hist, key)
    v = _clip(raw, lo, hi)
    if v != raw:
        method += f", capped to {lo:g}..{hi:g}"
    dividend, _ = default_value("dividend_pct", base, rates)
    fcf = (rates.get("fcf_to_ni") or {}).get("avg3")
    source = fcf if fcf is not None else 1.0
    room = max(source - dividend, 0.0)
    if v > room:
        paid = f"free cash flow ({fcf:.0%} of net income)" if fcf is not None else "net income"
        method += (
            f" was {v:.0%}, held at {room:.0%}: with dividends of {dividend:.0%} more than that is above "
            f"{paid} and would have to be borrowed"
        )
        v = room
    return round(v, 4), method


def _growth_path(g0: float, n: int) -> list[float]:
    return [round(g0 + (TERMINAL_GROWTH - g0) * (i + 1) / n, 4) for i in range(n)]


def _segment_growth(base: dict[str, Any], rates: dict[str, Any], g_total: float) -> dict[str, float | None]:
    """Each segment's last-year growth (from the history table rates); None when the segment has no prior
    year (the caller then uses total growth and says so)."""
    out: dict[str, float | None] = {}
    for s in model3.base_segments(base):
        r = (base.get("segment_growth") or {}).get(s["line_id"])
        out[s["line_id"]] = _clip(float(r), -0.5, 1.5) if isinstance(r, (int, float)) else None
    return out


def revenue_spread(rates: dict[str, Any]) -> dict[str, Any]:
    """Upside / downside spread on revenue growth from the company's own history (driver_tree.spread_of)."""
    by_year = {
        str(k): float(v) for k, v in ((rates.get("revenue_growth") or {}).get("by_year") or {}).items()
    }
    return driver_tree.spread_of([("revenue growth", by_year, True)])


def buyback_prices(price: float, growth: list[float]) -> list[float]:
    """The price shares are bought back at each forecast year: today's share price grown with the case's
    revenue (a constant price-to-sales multiple), so a growing company does not buy back at today's price
    for five years, nor at a multiple of earnings nobody pays (dress rehearsal 2: 30x EPS gave $501 for a
    $245 share)."""
    out, p = [], price
    for g in growth:
        p *= 1 + max(g, -0.5)
        out.append(round(p, 2))
    return out


def margin_path(driver: str, base: dict[str, Any], rates: dict[str, Any], n: int) -> tuple[list[float], str]:
    """(value per forecast year, how it was set) of the margin the model is built on (gross margin, or the
    operating margin where no gross profit is reported).

    It starts at the latest reported level (the latest twelve months, else the last fiscal year) and moves
    in equal steps to the three-period average, reached in the final year: the run-rate first, the normal
    level later, as an analyst would set it, and no jump between the year in progress and the next. With no
    history, or the two levels equal, it is the flat default.

    This is not an accuracy gain: on the back-test's 300 forecasts (docs/backtest.md) neither this path,
    the flat average nor the latest level held was better two or more years ahead by more than noise."""
    normal, method = default_value(driver, base, rates)
    hist = rates.get(driver)
    flat = [round(normal, 4)] * n
    if not hist or n < 2:
        return flat, method
    _fallback, lo, hi, _key = DEFAULTS.get(driver, (0.0, -1e9, 1e9, "avg3"))
    raw, how = latest.level(hist, "last")
    start = _clip(raw, lo, hi)
    if abs(start - normal) < 5e-5:
        return flat, method
    vals = [round(start + (normal - start) * i / (n - 1), 4) for i in range(n)]
    return vals, f"{how}, moving to the normal level by the final year ({method})"


def default_cases(
    base: dict[str, Any],
    rates: dict[str, Any],
    price: dict[str, Any] | None = None,
    capital: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Base, upside and downside assumption sets anchored on history. Starting points, not views:
    growth fades from the last reported year to 3% by the final year; ratios use the 3-year average (or
    last year where noted), each with the method shown. ``price``: the current share price
    ({value, date, source}) for the buyback price; without one the buyback price is a labelled
    placeholder. A bank (``base["template"] == "bank"``) gets the bank template's drivers
    (``erw.engine.bank_model``); ``capital`` = ``schedules.bank_capital`` adds the CET1 target."""
    if bank_model.is_bank(base):
        return bank_model.default_cases(base, rates, price, capital)
    if saas_model.is_saas(base):
        general = default_cases(saas_model.general_base(base), rates, price, capital)
        return saas_model.default_cases(base, rates, price, general)
    if retail_model.is_retail(base):
        general = default_cases(retail_model.general_base(base), rates, price, capital)
        return retail_model.default_cases(base, rates, price, general)
    periods: list[str] = base["periods"]
    n = len(periods)
    g0 = _clip(rates["revenue_growth"]["last"], -0.20, 0.50) if rates.get("revenue_growth") else 0.05
    growth = _growth_path(g0, n)
    seg_g = _segment_growth(base, rates, g0)
    # a cyclical industry (industry library ``growth_default``): the through-cycle rate, not last year's
    cycle_rule = base.get("growth_rule")
    cycle = driver_tree.through_cycle(
        list((rates.get("revenue_growth") or {}).get("by_year", {}).values()), cycle_rule
    )
    if cycle:
        growth = driver_tree.cycle_path(g0, cycle[0], n, cycle_rule)
    margin_key = "gross_margin" if base.get("gross_profit") is not None else "ebit_margin"
    spread = revenue_spread(rates)
    sv, step = float(spread["value"]), driver_tree.steps_only(base)
    up_m, down_m = driver_tree.CASE_MARGIN_SHIFT["upside"], driver_tree.CASE_MARGIN_SHIFT["downside"]
    shifts = {
        "base": ([0.0] * n, 0.0, "Base case: history-anchored defaults."),
        "upside": (
            [driver_tree.case_shift("upside", i, n, sv, step) for i in range(n)],
            up_m,
            f"Upside: growth {driver_tree.spread_note(spread, periods, step)}; margin {up_m:+.0%}.",
        ),
        "downside": (
            [driver_tree.case_shift("downside", i, n, sv, step) for i in range(n)],
            down_m,
            f"Downside: growth {driver_tree.spread_note(spread, periods, step)}; margin {down_m:+.0%}.",
        ),
    }
    out: list[dict[str, Any]] = []
    for case, (g_shift, m_shift, case_note) in shifts.items():
        for driver in required_drivers(base):
            hist = rates.get(driver)
            if driver == "revenue_growth":
                vals = [round(g + s, 4) for g, s in zip(growth, g_shift, strict=True)]
                method = f"Last year's growth {g0:.1%} fading to {TERMINAL_GROWTH:.0%}"
                why = (
                    f"Last reported growth {g0:.1%} fading to {TERMINAL_GROWTH:.0%} by {periods[-1]}. "
                    "Replace with guidance and your driver build (units x price, subscribers x ARPU, ...)."
                )
                if cycle:
                    method = f"{cycle[1]}, fading to {TERMINAL_GROWTH:.0%}"
                    why = (
                        f"{method}; {driver_tree.cycle_note(cycle_rule, g0)}: "
                        f"{(cycle_rule or {}).get('why') or 'the industry follows a cycle'}. Replace with "
                        "guidance, orders and backlog."
                    )
            elif driver == "buyback_price" and price and (price.get("value") or 0) > 0:
                p0 = float(price["value"])
                vals = buyback_prices(p0, [g + s for g, s in zip(growth, g_shift, strict=True)])
                when = f"{price.get('date') or 'latest'}, {price.get('source') or 'source'}"
                method = f"Share price ${p0:,.2f} ({when}) grown with the case's revenue"
                why = (
                    "Buybacks at today's share price, rising each year with revenue (a constant "
                    "price-to-sales multiple). Replace with your own view of the price."
                )
            elif driver.startswith(model3.SEG_PREFIX):
                own = seg_g.get(driver.removeprefix(model3.SEG_PREFIX))
                sg = own if own is not None else g0
                vals = [round(g + s, 4) for g, s in zip(_growth_path(sg, n), g_shift, strict=True)]
                method = (
                    f"Segment's last growth {sg:.1%} fading to {TERMINAL_GROWTH:.0%}"
                    if own is not None
                    else f"No prior year for this segment: company growth {sg:.1%} fading to "
                    f"{TERMINAL_GROWTH:.0%}"
                )
                if cycle:
                    seg_cycle = driver_tree.through_cycle(
                        list((hist or {}).get("by_year", {}).values()), cycle_rule
                    )
                    own_years = len((hist or {}).get("by_year", {})) >= int(
                        (cycle_rule or {}).get("min_years", 3)
                    )
                    sc = seg_cycle if seg_cycle and own_years else cycle
                    seg_path = driver_tree.cycle_path(sg, sc[0], n, cycle_rule)
                    vals = [round(g + s, 4) for g, s in zip(seg_path, g_shift, strict=True)]
                    method = (
                        f"{sc[1]}, fading to {TERMINAL_GROWTH:.0%}"
                        if sc is seg_cycle
                        else f"Too few reported years for this segment: the company's. {sc[1]}, fading to "
                        f"{TERMINAL_GROWTH:.0%}"
                    )
                why = f"{model3.spec(driver, base).label}: {method}."
            else:
                v, method = default_value(driver, base, rates)
                vals = [round(v, 4)] * n
                if driver == margin_key:
                    vals, method = margin_path(driver, base, rates, n)
                if driver == margin_key and m_shift:
                    # the case's margin stays inside the company's own range (calibration.case_range)
                    rng = calibration.case_range(
                        hist, model3.spec(driver, base).kind, label=model3.spec(driver, base).label
                    )
                    vals, held = calibration.hold([round(x + m_shift, 4) for x in vals], vals, rng)
                    method += calibration.held_note(periods, held, rng)
                why = DEFAULT_NOTES.get(driver, "")
            kind = model3.spec(driver, base).kind
            if hist and kind != "days":
                basis = (
                    f"History {hist['min']:.1%} to {hist['max']:.1%}, "
                    f"3-yr avg {hist['avg3']:.1%}, last {hist['last']:.1%}."
                )
            elif hist:
                basis = f"History {hist['min']:.0f} to {hist['max']:.0f} days, 3-yr avg {hist['avg3']:.0f}."
            else:
                basis = "" if driver.startswith(model3.SEG_PREFIX) else "No reported history for this driver."
            out.append(
                {
                    "driver": driver,
                    "case": case,
                    "values": dict(zip(periods, vals, strict=True)),
                    "rationale": " ".join(x for x in (case_note, why, basis) if x),
                    "method": method,
                    "evidence_ids": [],
                    "is_outlier": False,
                    "outlier_justification": "",
                }
            )
    return out


# ------------------------------------------------------------------ projection
def settings_of(payload_or_schedules: dict[str, Any]) -> dict[str, Any]:
    sched = payload_or_schedules.get("schedules", payload_or_schedules) or {}
    return {**model3.DEFAULT_SETTINGS, **(sched.get("settings") or {})}


def project(
    base: dict[str, Any], drivers: dict[str, dict[str, float]], settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    """One case. ``drivers``: driver -> period -> value. Returns statements with the base year first."""
    if bank_model.is_bank(base):
        return bank_model.project(base, drivers, settings)
    if saas_model.is_saas(base):
        return saas_model.project(base, drivers, settings)
    if retail_model.is_retail(base):
        return retail_model.project(base, drivers, settings)
    return model3.project(base, drivers, settings)


def can_project(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> bool:
    """Revenue and a margin are enough to project; everything else defaults to zero / held flat."""
    if bank_model.is_bank(base):
        return bank_model.can_project(base, drivers)
    if saas_model.is_saas(base):
        return saas_model.can_project(base, drivers)
    if retail_model.is_retail(base):
        return retail_model.can_project(base, drivers)
    revenue = "revenue_growth" in drivers or model3.segments_active(base, drivers)
    margin = ("gross_margin" in drivers) or ("ebit_margin" in drivers)
    return revenue and margin


def scale_growth(drivers: dict[str, dict[str, float]], k: float) -> dict[str, dict[str, float]]:
    """Copy with every revenue growth driver (total and segments) multiplied by ``k``."""
    if "loan_growth" in drivers:  # the bank template: loans, deposits and fees
        return bank_model.scale_growth(drivers, k)
    if any(d in model3.SAAS_DRIVER_SPECS for d in drivers):  # the SaaS template: the revenue build's levers
        return saas_model.scale_growth(drivers, k)
    if retail_model.is_retail_drivers(drivers):  # the retail template: comparable sales and new stores
        return retail_model.scale_growth(drivers, k)
    d = copy.deepcopy(drivers)
    for key in d:
        if key == "revenue_growth" or key.startswith(model3.SEG_PREFIX):
            d[key] = {p: v * k for p, v in d[key].items()}
    return d


def shift_margin(drivers: dict[str, dict[str, float]], dm: float) -> dict[str, dict[str, float]]:
    """Copy with the operating margin shifted by ``dm`` (decimal points) through the cost driver in use."""
    if "efficiency_ratio" in drivers:  # the bank template: through the efficiency ratio
        return bank_model.shift_margin(drivers, dm)
    if any(d in model3.SAAS_DRIVER_SPECS for d in drivers):  # the SaaS template: through sales and marketing
        return saas_model.shift_margin(drivers, dm)
    d = copy.deepcopy(drivers)
    if "gross_margin" not in d:
        key, sign = "ebit_margin", 1.0
    elif "sga_pct" in d:
        key, sign = "sga_pct", -1.0
    else:
        key, sign = "opex_pct", -1.0
    d[key] = {p: v + sign * dm for p, v in d.get(key, {}).items()} or d.get(key, {})
    return d


# ------------------------------------------------------------------ checks + recalc
def _drivers_by_case(assumptions: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, float]]]:
    out: dict[str, dict[str, dict[str, float]]] = {}
    for a in assumptions:
        out.setdefault(a.get("case", "base"), {})[a["driver"]] = {
            k: float(v) for k, v in a.get("values", {}).items() if isinstance(v, (int, float))
        }
    return out


def complete(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> bool:
    """Every part of the model has a driver for every year (one of each group's alternatives)."""
    if bank_model.is_bank(base):
        return bank_model.complete(base, drivers)
    if saas_model.is_saas(base):
        return saas_model.complete(base, drivers)
    if retail_model.is_retail(base):
        return retail_model.complete(base, drivers)
    periods = base["periods"]

    def full(keys: list[str]) -> bool:
        return all(all(p in drivers.get(k, {}) for p in periods) for k in keys)

    for name, alternatives in GROUPS.items():
        if name == "revenue":
            segs = [f"{model3.SEG_PREFIX}{s['line_id']}" for s in model3.base_segments(base)]
            if not (full(["revenue_growth"]) or (segs and full(segs))):
                return False
            continue
        if not any(full(a) for a in alternatives):
            return False
    return True


def model_checks(
    base: dict[str, Any], by_case: dict[str, dict[str, dict[str, float]]], statements: dict[str, Any]
) -> dict[str, bool]:
    ok = {
        "all_drivers_complete": bool(by_case)
        and "base" in by_case
        and all(complete(base, d) for d in by_case.values())
    }
    for name in bank_model.CHECKS if bank_model.is_bank(base) else model3.CHECKS:
        ok[name] = all(all(st.get("checks", {}).get(name, [True])) for st in statements.values())
    return ok


def flag_outliers(
    assumptions: list[dict[str, Any]], rates: dict[str, Any], base: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Rows with ``is_outlier`` set where a value lies far outside the company's history. Total revenue
    growth is not flagged in a case whose segments drive revenue: the model does not read it there."""
    unused = {
        c
        for c, drivers in _drivers_by_case(assumptions).items()
        if model3.segments_active(base or {}, drivers)
    }
    out = []
    for a in assumptions:
        a = dict(a)
        hist = rates.get(a["driver"])
        if a["driver"] == "revenue_growth" and a.get("case", "base") in unused:
            hist = None
        kind = DRIVERS.get(a["driver"], ("", "rate"))[1]
        if hist and kind in TOLERANCE:
            low = min(hist["min"], TERMINAL_GROWTH) if kind == "growth" else hist["min"]  # fading is normal
            lo, hi = low - TOLERANCE[kind], hist["max"] + TOLERANCE[kind]
            a["is_outlier"] = any(
                not (lo <= float(v) <= hi)
                for v in a.get("values", {}).values()
                if isinstance(v, (int, float))
            )
        else:
            a["is_outlier"] = False
        out.append(a)
    return out


def with_years(payload: dict[str, Any], years: int) -> dict[str, Any]:
    """Payload with ``years`` forecast years: new years copy each driver's last value; growth for added
    years holds the final rate. Settings record the choice."""
    out = copy.deepcopy(payload)
    sched = out.setdefault("schedules", {})
    base = sched.get("base")
    if not base:
        return out
    years = max(1, min(int(years), 15))
    first = int(str(base["fy_end"])[:4]) if base.get("fy_end") else int(base["periods"][0][2:6]) - 1
    periods = [f"FY{first + i}E" for i in range(1, years + 1)]
    base["periods"] = periods
    for a in out.get("assumptions") or []:
        vals = a.get("values") or {}
        last = next((vals[p] for p in reversed(sorted(vals)) if isinstance(vals[p], (int, float))), None)
        a["values"] = {p: vals.get(p, last) for p in periods if vals.get(p, last) is not None}
    sched["settings"] = {**(sched.get("settings") or {}), "years": years}
    return out


def recalc(payload: dict[str, Any]) -> dict[str, Any]:
    """Copy of a Stage 4 payload with statements, model checks and outlier flags recomputed. Active driver
    trees (``schedules.driver_trees``) first rewrite the revenue (and mix margin) drivers they own. Upside
    and downside cases built from risks (``schedules.case_shocks``, erw.engine.shocks) are then derived from
    the finished base case."""
    payload, held = shocks.detach(payload)
    # a year-in-progress block for a year that is no longer the first forecast year is never applied
    payload = quarters.retire_stale(payload)
    pre = (payload.get("schedules") or {}).get("base")
    # a bank's forecast runs on loans, deposits and the margin, and a SaaS forecast on its revenue build
    # (ARR, retention, RPO, mix): segment revenue trees do not drive them
    own_build = (
        bank_model.is_bank(pre)
        or retail_model.is_retail(pre)
        or (saas_model.is_saas(pre) and (pre or {}).get("saas", {}).get("revenue_mode") != "total")
    )
    out = dict(payload) if own_build else driver_tree.compile_into(dict(payload))
    schedules = out.get("schedules") or {}
    base = schedules.get("base")
    if not base:
        out["statements"], out["model_checks"] = {}, {}
        return out
    rates = schedules.get("base_rates") or {}
    assumptions = flag_outliers(list(out.get("assumptions") or []), rates, base)
    by_case = _drivers_by_case(assumptions)
    estimates = driver_tree.current_estimates(out, list(by_case))
    if own_build and saas_model.is_saas(base):  # the year to date, as the driver trees set it for the others
        assumptions = saas_model.apply_current_year(base, assumptions, estimates)
        by_case = _drivers_by_case(assumptions)
    if retail_model.is_retail(base):
        assumptions = retail_model.apply_current_year(base, assumptions, estimates)
        by_case = _drivers_by_case(assumptions)
    if bank_model.is_bank(base):  # a bank's own lines: interest, fees, costs, provisions and balances
        from erw.engine import bank_year

        assumptions = bank_year.apply_current_year(
            base,
            assumptions,
            schedules.get("current_year") or {},
            out.get("guidance_track") or [],
            rates,
            schedules.get("bank_capital") or {},
        )
        by_case = _drivers_by_case(assumptions)
    if not bank_model.is_bank(base) and not saas_model.is_saas(base):
        # costs, interest, tax and shares of the year in progress, from its reported quarters
        from erw.engine import year_in_progress

        out = year_in_progress.apply({**out, "assumptions": assumptions}, estimates, settings_of(schedules))
        schedules = out["schedules"]
        assumptions = flag_outliers(out["assumptions"], rates, base)
        by_case = _drivers_by_case(assumptions)
        if year_in_progress.OTHER not in by_case.get("base", {}):
            for rows in held.values():  # the cases copied it from the base case, which has none now
                rows.pop(year_in_progress.OTHER, None)
    if held:  # after every step that sets the base case: the risks are moves from its finished drivers
        out = shocks.apply({**out, "assumptions": assumptions}, held, estimates.get("base"))
        schedules = out["schedules"]
        assumptions = [
            f if a.get("case") in held else a
            for a, f in zip(out["assumptions"], flag_outliers(out["assumptions"], rates), strict=True)
        ]
        by_case = _drivers_by_case(assumptions)
    settings = settings_of(schedules)
    if bank_model.is_bank(base):
        settings["capital"] = schedules.get("bank_capital") or {}
        base = {**base, "capital": settings["capital"]}  # Stage 5 reads CET1 / RWA from the base
    statements = {
        case: project(base, drivers, settings)
        for case, drivers in by_case.items()
        if can_project(base, drivers)
    }
    non_gaap.attach(statements, schedules.get("non_gaap"))  # reconciliation layer on each case
    out["assumptions"] = assumptions
    out["statements"] = statements
    out["model_checks"] = model_checks(base, by_case, statements)
    sched = dict(schedules)
    sched["base"] = base
    sched["scenario_checks"] = scenario_checks(statements, rates, street_half_range(schedules))
    block = schedules.get("current_year") or {}
    if block.get("quarters"):
        sched["quarters"] = {
            case: quarters.next_quarters(block, _annual(st, "revenue"), out.get("guidance_track") or [])
            for case, st in statements.items()
        }
    else:
        sched.pop("quarters", None)
    # the year to date the forecast could not use, against what the annual forecast leaves for the rest
    check = quarters.year_check(block, _annual(statements["base"], "revenue")) if "base" in statements else ""
    if check:
        sched["year_check"] = check
    else:
        sched.pop("year_check", None)
    sched.pop("year_implied", None)
    if (block.get("profit") or {}).get("lines") and "base" in statements:
        from erw.engine import year_in_progress

        left = year_in_progress.implied(sched, statements["base"], out.get("guidance_track") or [])
        if left:
            sched["year_implied"] = left  # what the year leaves for the quarters still to come
    out["schedules"] = sched
    return out


SCENARIO_LINES = (
    ("revenue", "Revenue"),
    ("operating_income", "Operating income"),
    ("ppnr", "Pre-provision net revenue"),  # banks (erw.engine.bank_model)
    ("eps_diluted", "EPS"),
)


def _annual(st: dict[str, Any], line: str) -> dict[str, float]:
    cols = list(st.get("periods") or [])
    vals = list((st.get("income_statement") or {}).get(line) or [])
    return {
        p: float(v)
        for p, v in zip(cols, vals, strict=False)
        if str(p).endswith("E") and isinstance(v, (int, float))
    }


def street_half_range(schedules: dict[str, Any]) -> float | None:
    """The widest brokers' half-range of growth any active revenue build carries (``street_range``)."""
    vals = [
        float(t["street_range"]["half_range"])
        for t in driver_tree.trees_of(schedules)
        if t.get("active", True)
        and driver_tree._f((t.get("street_range") or {}).get("half_range")) is not None
    ]
    return max(vals) if vals else None


def spread_check(
    statements: dict[str, Any], rates: dict[str, Any] | None, street_half: float | None = None
) -> dict[str, Any] | None:
    """A warning when the revenue spread collapses. From the second forecast year on, upside minus downside
    revenue (as a share of base) is compared with what the company's own numbers imply over that many
    years: the larger of its revenue growth volatility (standard deviation, capped as the case spreads are)
    and the brokers' half-range, x the square root of the years, x one half (the cases' offsets fade to half
    by the last year). The first year is left out: it is usually mostly reported or guided. With neither a
    growth history (three years) nor a brokers' range there is no basis and no check."""
    by_year = {
        str(k): float(v)
        for k, v in (((rates or {}).get("revenue_growth") or {}).get("by_year") or {}).items()
    }
    sd = driver_tree.sd_growth(by_year, rates=True)
    b, u, d = (_annual(statements.get(c) or {}, "revenue") for c in ("base", "upside", "downside"))
    bases = []
    if sd is not None:
        bases.append(
            (
                min(sd[0], driver_tree.SPREAD_CAP),
                f"revenue growth volatility {sd[0]:.1%} a year, {sd[1][0]}-{sd[1][-1]}",
            )
        )
    if street_half:
        bases.append(
            (min(street_half, driver_tree.SPREAD_CAP), f"the brokers' growth range +/-{street_half:.1%}")
        )
    if not bases or not b or not u or not d:
        return None
    sigma, basis = max(bases, key=lambda x: x[0])
    periods = sorted(b, key=driver_tree.fy)
    for t, p in enumerate(periods, start=1):
        if t == 1 or p not in u or p not in d or not b[p]:
            continue
        spread = (u[p] - d[p]) / b[p]
        need = sigma * t**0.5 / 2
        if spread >= need:
            continue
        o0, o1, o2 = (
            _annual(statements.get(c) or {}, "operating_income").get(p)
            for c in ("base", "upside", "downside")
        )
        oi_txt = ""
        if o0 is not None and o1 is not None and o2 is not None and o0 > 0:
            oi_txt = (
                f"; operating income {o1 / o0 - 1:+.1%} / {o2 / o0 - 1:+.1%}, so mostly margins "
                "separate the cases"
            )
        return {
            "case": "both",
            "kind": "spread",
            "line": "revenue",
            "periods": [p],
            "spread": round(spread, 6),
            "expected": round(need, 6),
            "message": f"Revenue spread collapsed: in {p} upside and downside revenue are "
            f"{u[p] / b[p] - 1:+.1%} / {d[p] / b[p] - 1:+.1%} from base{oi_txt}. The gap ({spread:.1%}) is "
            f"narrower than {need:.1%}, what {t} years of the company's own uncertainty imply ({basis}). "
            "Move the revenue drivers in the cases (growth, net new ARR, units, segment growth), not only "
            "margins.",
        }
    return None


def scenario_checks(
    statements: dict[str, Any], rates: dict[str, Any] | None = None, street_half: float | None = None
) -> list[dict[str, Any]]:
    """Warnings (never blocking) where the cases cross: upside below base or downside above base on
    revenue, operating income or EPS in a forecast year (usually an edit made to one case only); and, with
    the base-year ``rates``, where the revenue spread collapses (spread_check)."""
    base = statements.get("base")
    if not base:
        return []
    out: list[dict[str, Any]] = []
    collapsed = spread_check(statements, rates, street_half)
    if collapsed:
        out.append(collapsed)
    for line, label in SCENARIO_LINES:
        b = _annual(base, line)
        for case, wrong in (("upside", "below"), ("downside", "above")):
            st = statements.get(case)
            if not st:
                continue
            c = _annual(st, line)
            bad = [
                p
                for p in b
                if p in c
                and (
                    c[p] < b[p] - 1e-6 * max(1.0, abs(b[p]))
                    if wrong == "below"
                    else c[p] > b[p] + 1e-6 * max(1.0, abs(b[p]))
                )
            ]
            if bad:
                p = bad[0]
                out.append(
                    {
                        "case": case,
                        "line": line,
                        "periods": bad,
                        "message": f"{case.capitalize()} {label.lower()} is {wrong} base in {', '.join(bad)} "
                        f"({p}: {c[p]:,.2f} vs {b[p]:,.2f}). Usually an edit made to one case only: apply it "
                        "to all cases, or set the case as an offset from base.",
                    }
                )
    return out
