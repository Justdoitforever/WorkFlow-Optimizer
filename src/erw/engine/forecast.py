"""Driver-based, integrated forecast (blueprint 4.1-4.3, 4.5).

Drivers per forecast year and case -> income statement, cash flow and balance sheet, plus unlevered
free cash flow for Stage 5. Everything is recomputed from ``schedules.base`` (the reported base year)
and ``assumptions``; ``recalc`` writes ``statements`` and ``model_checks`` and flags assumptions far
outside history. The Stage 4 approval rule recomputes too, so stale statements cannot be approved.

Balance sheet (simplified, always balances by construction and is checked anyway):
    cash + net working capital + other net operating assets = debt + equity
    other net assets roll forward with capex - D&A; debt is held flat; equity with net income - payout.
"""

from __future__ import annotations

from typing import Any

# driver -> (label, kind) ; kind drives display and outlier tolerance
DRIVERS: dict[str, tuple[str, str]] = {
    "revenue_growth": ("Revenue growth", "growth"),
    "gross_margin": ("Gross margin", "margin"),
    "opex_pct": ("Operating expenses % revenue", "margin"),
    "ebit_margin": ("Operating margin", "margin"),
    "tax_rate": ("Tax rate", "rate"),
    "da_pct": ("D&A % revenue", "rate"),
    "capex_pct": ("Capex % revenue", "rate"),
    "nwc_pct": ("Net working capital % revenue", "rate"),
    "payout_pct": ("Buybacks + dividends % net income", "payout"),
    "debt_rate": ("Interest rate on debt", "rate"),
    "cash_yield": ("Interest earned on cash", "rate"),
}
TOLERANCE = {"growth": 0.10, "margin": 0.05, "rate": 0.03, "payout": 0.25}
COMMON = [
    "revenue_growth",
    "tax_rate",
    "da_pct",
    "capex_pct",
    "nwc_pct",
    "payout_pct",
    "debt_rate",
    "cash_yield",
]
TERMINAL_GROWTH = 0.03
CASES = ("base", "upside", "downside")


def required_drivers(base: dict[str, Any]) -> list[str]:
    """Gross margin + opex when the company reports gross profit, else operating margin."""
    margin = ["gross_margin", "opex_pct"] if base.get("gross_profit") is not None else ["ebit_margin"]
    return COMMON[:1] + margin + COMMON[1:]


# ------------------------------------------------------------------ default assumptions
def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _rate(rates: dict[str, Any], name: str, default: float, lo: float, hi: float, key: str = "avg3") -> float:
    r = rates.get(name)
    return round(_clip(r[key], lo, hi), 4) if r else default


def default_cases(base: dict[str, Any], rates: dict[str, Any]) -> list[dict[str, Any]]:
    """Base, upside and downside assumption sets anchored on history. Starting points, not views:
    growth fades from the last reported year to 3% by year 5; margins and ratios use the 3-year average."""
    periods: list[str] = base["periods"]
    n = len(periods)
    g0 = _rate(rates, "revenue_growth", 0.05, -0.20, 0.50, key="last")
    growth = [round(g0 + (TERMINAL_GROWTH - g0) * (i + 1) / n, 4) for i in range(n)]
    flat = {
        "gross_margin": _rate(rates, "gross_margin", 0.40, 0.0, 0.95),
        "opex_pct": _rate(rates, "opex_pct", 0.20, 0.0, 0.9),
        "ebit_margin": _rate(rates, "ebit_margin", 0.10, -0.5, 0.8),
        "tax_rate": _rate(rates, "tax_rate", 0.21, 0.0, 0.35),
        "da_pct": _rate(rates, "da_pct", 0.03, 0.0, 0.3),
        "capex_pct": _rate(rates, "capex_pct", 0.04, 0.0, 0.4),
        "nwc_pct": _rate(rates, "nwc_pct", 0.10, -0.5, 1.0, key="last"),
        "payout_pct": _rate(rates, "payout_pct", 0.0, 0.0, 1.5),
        "debt_rate": 0.045,
        "cash_yield": 0.03,
    }
    why = {
        "revenue_growth": f"Last reported growth {g0:.1%} fading to {TERMINAL_GROWTH:.0%} by {periods[-1]}. "
        "Replace with guidance and your driver build (units x price, subscribers x ARPU, ...).",
        "debt_rate": "Default 4.5% on debt held flat.",
        "cash_yield": "Default 3% earned on cash.",
    }
    margin_key = "gross_margin" if base.get("gross_profit") is not None else "ebit_margin"
    shifts = {
        "base": ([0.0] * n, 0.0, "Base case: history-anchored defaults."),
        "upside": (
            [0.05 - 0.01 * i for i in range(n)],
            0.02,
            "Upside: growth +5pp fading to +1pp, margin +2pp.",
        ),
        "downside": (
            [-0.10 + 0.02 * i for i in range(n)],
            -0.03,
            "Downside: growth -10pp fading to -2pp, margin -3pp.",
        ),
    }
    out: list[dict[str, Any]] = []
    for case, (g_shift, m_shift, case_note) in shifts.items():
        for driver in required_drivers(base):
            if driver == "revenue_growth":
                vals = [round(g + s, 4) for g, s in zip(growth, g_shift, strict=True)]
            else:
                v = flat[driver] + (m_shift if driver == margin_key else 0.0)
                vals = [round(v, 4)] * n
            hist = rates.get(driver)
            basis = (
                f"History {hist['min']:.1%} to {hist['max']:.1%}, "
                f"3-yr avg {hist['avg3']:.1%}, last {hist['last']:.1%}."
                if hist
                else "No reported history for this driver: default."
            )
            out.append(
                {
                    "driver": driver,
                    "case": case,
                    "values": dict(zip(periods, vals, strict=True)),
                    "rationale": " ".join(x for x in (case_note, why.get(driver, ""), basis) if x),
                    "evidence_ids": [],
                    "is_outlier": False,
                    "outlier_justification": "",
                }
            )
    return out


# ------------------------------------------------------------------ projection
def _r(v: float) -> float:
    return round(v, 2)


def project(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> dict[str, Any]:
    """One case. ``drivers``: driver -> period -> value. Returns statements with the base year first."""
    periods: list[str] = base["periods"]
    use_gross = "gross_margin" in drivers
    rev, cash, debt = base["revenue"], base["cash"], base["debt"]
    equity, nwc, other = base["equity"], base["nwc"], base["other_net_assets"]
    cols = [base["label"], *periods]
    inc: dict[str, list[float | None]] = {
        k: []
        for k in (
            "revenue",
            "gross_profit",
            "operating_expenses",
            "operating_income",
            "net_interest",
            "pretax_income",
            "income_tax",
            "net_income",
        )
    }
    cf: dict[str, list[float | None]] = {
        k: []
        for k in (
            "net_income",
            "da",
            "change_nwc",
            "cash_from_operations",
            "capex",
            "payout",
            "net_change_cash",
        )
    }
    bs: dict[str, list[float | None]] = {
        k: []
        for k in ("cash", "net_working_capital", "other_net_assets", "total_net_assets", "debt", "equity")
    }
    fcf: list[float | None] = []
    # base year (reported) column
    for k, v in (
        ("revenue", rev),
        ("gross_profit", base.get("gross_profit")),
        ("operating_income", base.get("operating_income")),
        ("net_income", base.get("net_income")),
    ):
        inc[k].append(v)
    gp0, oi0 = base.get("gross_profit"), base.get("operating_income")
    inc["operating_expenses"].append(_r(gp0 - oi0) if gp0 is not None and oi0 is not None else None)
    for k in ("net_interest", "pretax_income", "income_tax"):
        inc[k].append(None)
    for k in cf:
        cf[k].append(base.get(k) if k in ("net_income", "da", "capex") else None)
    for k, v in (
        ("cash", cash),
        ("net_working_capital", nwc),
        ("other_net_assets", other),
        ("total_net_assets", cash + nwc + other),
        ("debt", debt),
        ("equity", equity),
    ):
        bs[k].append(_r(v))
    fcf.append(None)
    for p in periods:
        d = {k: v.get(p, 0.0) for k, v in drivers.items()}
        prev_rev, prev_cash, prev_nwc = rev, cash, nwc
        rev = prev_rev * (1 + d.get("revenue_growth", 0.0))
        if use_gross:
            gp = rev * d.get("gross_margin", 0.0)
            opex = rev * d.get("opex_pct", 0.0)
            ebit = gp - opex
        else:
            gp, ebit = None, rev * d.get("ebit_margin", 0.0)
            opex = None
        da, capex = rev * d.get("da_pct", 0.0), rev * d.get("capex_pct", 0.0)
        net_interest = prev_cash * d.get("cash_yield", 0.0) - debt * d.get("debt_rate", 0.0)
        pretax = ebit + net_interest
        tax = max(pretax, 0.0) * d.get("tax_rate", 0.0)
        ni = pretax - tax
        nwc = rev * d.get("nwc_pct", 0.0)
        dnwc = nwc - prev_nwc
        cfo = ni + da - dnwc
        payout = max(ni, 0.0) * d.get("payout_pct", 0.0)
        cash = prev_cash + cfo - capex - payout
        other = other + capex - da
        equity = equity + ni - payout
        nopat = ebit * (1 - d.get("tax_rate", 0.0))
        for k, v in (
            ("revenue", rev),
            ("gross_profit", gp),
            ("operating_expenses", opex),
            ("operating_income", ebit),
            ("net_interest", net_interest),
            ("pretax_income", pretax),
            ("income_tax", tax),
            ("net_income", ni),
        ):
            inc[k].append(None if v is None else _r(v))
        for k, v in (
            ("net_income", ni),
            ("da", da),
            ("change_nwc", dnwc),
            ("cash_from_operations", cfo),
            ("capex", capex),
            ("payout", payout),
            ("net_change_cash", cash - prev_cash),
        ):
            cf[k].append(_r(v))
        for k, v in (
            ("cash", cash),
            ("net_working_capital", nwc),
            ("other_net_assets", other),
            ("total_net_assets", cash + nwc + other),
            ("debt", debt),
            ("equity", equity),
        ):
            bs[k].append(_r(v))
        fcf.append(_r(nopat + da - capex - dnwc))
    return {
        "periods": cols,
        "units": "$ millions",
        "income_statement": inc,
        "cash_flow": cf,
        "balance_sheet": bs,
        "unlevered_fcf": fcf,
    }


# ------------------------------------------------------------------ checks + recalc
def _drivers_by_case(assumptions: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, float]]]:
    out: dict[str, dict[str, dict[str, float]]] = {}
    for a in assumptions:
        out.setdefault(a.get("case", "base"), {})[a["driver"]] = {
            k: float(v) for k, v in a.get("values", {}).items()
        }
    return out


def model_checks(
    base: dict[str, Any], by_case: dict[str, dict[str, dict[str, float]]], statements: dict[str, Any]
) -> dict[str, bool]:
    need = required_drivers(base)
    periods = base["periods"]
    complete = (
        bool(by_case)
        and "base" in by_case
        and all(all(p in drivers.get(k, {}) for k in need for p in periods) for drivers in by_case.values())
    )
    balances = ties = fcf_ok = no_negative_cash = True
    for case, st in statements.items():
        bs, cf, inc = st["balance_sheet"], st["cash_flow"], st["income_statement"]
        d = by_case[case]
        for i in range(1, len(st["periods"])):
            assets = bs["cash"][i] + bs["net_working_capital"][i] + bs["other_net_assets"][i]
            balances &= abs(assets - bs["debt"][i] - bs["equity"][i]) < 1.0
            ties &= abs(bs["cash"][i] - bs["cash"][i - 1] - cf["net_change_cash"][i]) < 1.0
            ties &= (
                abs(
                    cf["cash_from_operations"][i]
                    - cf["capex"][i]
                    - cf["payout"][i]
                    - cf["net_change_cash"][i]
                )
                < 1.0
            )
            p = st["periods"][i]
            nopat = inc["operating_income"][i] * (1 - d.get("tax_rate", {}).get(p, 0.0))
            fcf_ok &= (
                abs(nopat + cf["da"][i] - cf["capex"][i] - cf["change_nwc"][i] - st["unlevered_fcf"][i]) < 1.0
            )
            no_negative_cash &= bs["cash"][i] >= 0
    return {
        "all_drivers_complete": complete,
        "balance_sheet_balances": balances,
        "cash_roll_forward_ties": ties,
        "fcf_reconciles": fcf_ok,
        "cash_never_negative": no_negative_cash,
    }


def flag_outliers(assumptions: list[dict[str, Any]], rates: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for a in assumptions:
        a = dict(a)
        hist = rates.get(a["driver"])
        kind = DRIVERS.get(a["driver"], ("", "rate"))[1]
        if hist:
            low = min(hist["min"], TERMINAL_GROWTH) if kind == "growth" else hist["min"]  # fading is normal
            lo, hi = low - TOLERANCE[kind], hist["max"] + TOLERANCE[kind]
            a["is_outlier"] = any(not (lo <= float(v) <= hi) for v in a.get("values", {}).values())
        else:
            a["is_outlier"] = False
        out.append(a)
    return out


def recalc(payload: dict[str, Any]) -> dict[str, Any]:
    """Copy of a Stage 4 payload with statements, model checks and outlier flags recomputed."""
    out = dict(payload)
    schedules = out.get("schedules") or {}
    base = schedules.get("base")
    if not base:
        out["statements"], out["model_checks"] = {}, {}
        return out
    rates = schedules.get("base_rates") or {}
    assumptions = flag_outliers(list(out.get("assumptions") or []), rates)
    by_case = _drivers_by_case(assumptions)
    need = required_drivers(base)
    statements = {
        case: project(base, drivers) for case, drivers in by_case.items() if all(k in drivers for k in need)
    }
    out["assumptions"] = assumptions
    out["statements"] = statements
    out["model_checks"] = model_checks(base, by_case, statements)
    return out
