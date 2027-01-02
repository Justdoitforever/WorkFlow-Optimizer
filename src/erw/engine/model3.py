"""Linked three-statement model: income statement, balance sheet and cash flow statement, projected year by
year from the reported base year and a driver per forecast line.

Money in $ millions, shares in millions, per-share values in $.

Order of calculation in each forecast year (the Excel export, ``erw.export.excel``, writes the same
formulas in the same order, so the workbook and the app agree):

1. Revenue: by segment (``seg:<line_id>`` growth; an "other / reconciling" remainder grows with the
   segments) when the case has segment drivers, else total revenue growth.
2. Costs: gross margin; R&D, SG&A and other operating expense as % of revenue (or total opex %, or an
   EBIT margin when the company reports no gross profit). Stock-based compensation (% revenue) and D&A
   are inside those costs, as companies report them; they are memo lines on the income statement.
3. PP&E roll-forward: capex (% revenue), depreciation (% of opening net PP&E); intangibles amortise at a
   % of the opening balance. Bases without PP&E detail use D&A % revenue.
4. Working capital: receivables (DSO on revenue), inventory (DIO) and payables (DPO) on cost of revenue,
   other current assets / liabilities as % of revenue (or net working capital % revenue for older bases).
5. Interest: on opening balances (debt x rate, cash and securities x yield, revolver x revolver rate), so
   nothing is circular. ``interest_basis = "average"`` uses average balances instead; Python iterates to
   convergence (the workbook then holds the converged interest as values, never a circular reference).
6. Tax on positive pre-tax income; net income.
7. Capital: debt issuance and repayment ($M), dividends and buybacks (% net income), shares bought back
   at the buyback price, new shares from dilution (% of opening shares). Other comprehensive income is
   held flat; SBC is credited to paid-in capital; retained earnings = opening + net income - dividends -
   buybacks.
8. Cash flow from the income statement and balance-sheet changes; ending cash goes to the balance sheet.
   With a minimum cash balance set, a revolver draws (or repays) to keep cash at that minimum.

Checks per year: the balance sheet balances, cash ties (opening cash + net change = balance-sheet cash),
retained earnings roll forward, unlevered free cash flow reconciles, cash is never negative.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

DAYS = 365.0
SEG_PREFIX = "seg:"


@dataclass(frozen=True)
class DriverSpec:
    label: str
    kind: str  # growth | margin | rate | payout | days | money | price
    group: str  # revenue | costs | capital_assets | working_capital | financing


DRIVER_SPECS: dict[str, DriverSpec] = {
    "revenue_growth": DriverSpec("Revenue growth", "growth", "revenue"),
    "gross_margin": DriverSpec("Gross margin", "margin", "costs"),
    "rd_pct": DriverSpec("R&D % revenue", "margin", "costs"),
    "sga_pct": DriverSpec("SG&A % revenue", "margin", "costs"),
    "other_opex_pct": DriverSpec("Other operating expense % revenue", "margin", "costs"),
    "opex_pct": DriverSpec("Operating expenses % revenue", "margin", "costs"),
    "ebit_margin": DriverSpec("Operating margin", "margin", "costs"),
    "sbc_pct": DriverSpec("Stock-based compensation % revenue", "rate", "costs"),
    "tax_rate": DriverSpec("Tax rate", "rate", "costs"),
    "capex_pct": DriverSpec("Capex % revenue", "rate", "capital_assets"),
    "dep_rate": DriverSpec("Depreciation % opening PP&E", "rate", "capital_assets"),
    "amort_rate": DriverSpec("Amortization % opening intangibles", "rate", "capital_assets"),
    "da_pct": DriverSpec("D&A % revenue", "rate", "capital_assets"),
    "dso": DriverSpec("Receivable days (DSO)", "days", "working_capital"),
    "dio": DriverSpec("Inventory days (DIO)", "days", "working_capital"),
    "dpo": DriverSpec("Payable days (DPO)", "days", "working_capital"),
    "other_ca_pct": DriverSpec("Other current assets % revenue", "rate", "working_capital"),
    "other_cl_pct": DriverSpec("Other current liabilities % revenue", "rate", "working_capital"),
    "nwc_pct": DriverSpec("Net working capital % revenue", "rate", "working_capital"),
    "debt_rate": DriverSpec("Interest rate on debt", "rate", "financing"),
    "cash_yield": DriverSpec("Interest earned on cash", "rate", "financing"),
    # only in a forecast whose year in progress is set from its quarters (erw.engine.year_in_progress)
    "other_income": DriverSpec(
        "Other income (expense) and minority interests, pre-tax ($M)", "money", "financing"
    ),
    "debt_issuance": DriverSpec("Debt issued ($M)", "money", "financing"),
    "debt_repayment": DriverSpec("Debt repaid ($M)", "money", "financing"),
    "dividend_pct": DriverSpec("Dividends % net income", "payout", "financing"),
    "buyback_pct": DriverSpec("Buybacks % net income", "payout", "financing"),
    "payout_pct": DriverSpec("Buybacks + dividends % net income", "payout", "financing"),
    "buyback_price": DriverSpec("Buyback price ($ per share)", "price", "financing"),
    "dilution_pct": DriverSpec("New shares issued % opening shares", "rate", "financing"),
    # the SaaS template's hooks into this model (erw.engine.saas_model); absent from every other forecast
    "deferred_pct": DriverSpec("Current deferred revenue % revenue", "rate", "working_capital"),
    "buyback_fcf_pct": DriverSpec("Buybacks % free cash flow", "payout", "financing"),
}
# the bank template's drivers (erw.engine.bank_model); fee lines are "fee:<line_id>"
FEE_PREFIX = "fee:"
BANK_DRIVER_SPECS: dict[str, DriverSpec] = {
    "loan_growth": DriverSpec("Loan growth (gross loans)", "growth", "balance_sheet"),
    "deposit_growth": DriverSpec("Deposit growth", "growth", "balance_sheet"),
    "cash_pct_deposits": DriverSpec("Cash and deposits at banks % deposits", "rate", "balance_sheet"),
    "securities_pct_deposits": DriverSpec("Investment securities % deposits", "rate", "balance_sheet"),
    "other_growth": DriverSpec("Other assets and liabilities growth", "growth", "balance_sheet"),
    "lt_debt_growth": DriverSpec("Long-term borrowings growth", "growth", "balance_sheet"),
    "nim": DriverSpec("Net interest margin (NII / average earning assets)", "margin", "income"),
    "loan_yield": DriverSpec("Yield on loans", "rate", "income"),
    "other_yield": DriverSpec("Yield on cash, securities and other earning assets", "rate", "income"),
    "asset_yield": DriverSpec("Yield on earning assets", "rate", "income"),
    "nib_share": DriverSpec("Noninterest-bearing deposits % deposits", "rate", "balance_sheet"),
    "deposit_cost": DriverSpec("Cost of interest-bearing deposits", "rate", "income"),
    "funding_cost": DriverSpec("Cost of borrowings and other funding", "rate", "income"),
    "cost_of_funds": DriverSpec("Cost of funds (deposits and borrowings)", "rate", "income"),
    "fee_growth": DriverSpec("Fee (noninterest) income growth", "growth", "income"),
    "efficiency_ratio": DriverSpec("Efficiency ratio (noninterest expense / revenue)", "margin", "costs"),
    "nco_rate": DriverSpec("Net charge-offs % average loans", "rate", "credit"),
    "reserve_ratio": DriverSpec("Allowance % gross loans", "rate", "credit"),
    "credit_cost": DriverSpec("Provision % average loans", "rate", "credit"),
    "preferred_dividends": DriverSpec("Preferred dividends ($M)", "money", "capital"),
    "cet1_target": DriverSpec("CET1 target ratio (limits buybacks)", "rate", "capital"),
}
# the SaaS template's drivers (erw.engine.saas_model)
SAAS_DRIVER_SPECS: dict[str, DriverSpec] = {
    "arr_nrr": DriverSpec("Net revenue retention (ARR)", "rate", "saas_revenue"),
    "arr_grr": DriverSpec("Gross revenue retention (ARR)", "rate", "saas_revenue"),
    "new_logo_pct": DriverSpec("New-logo ARR % beginning ARR", "growth", "saas_revenue"),
    "arr_growth": DriverSpec("Net new ARR % beginning ARR (ARR growth)", "growth", "saas_revenue"),
    "arr_conversion": DriverSpec("Revenue / average ARR", "rate", "saas_revenue"),
    "rev_nrr": DriverSpec("Net revenue retention (revenue)", "rate", "saas_revenue"),
    "new_customer_pct": DriverSpec("Revenue from new customers % last year", "growth", "saas_revenue"),
    "crpo_growth": DriverSpec("Current RPO growth", "growth", "saas_revenue"),
    "crpo_coverage": DriverSpec("Opening current RPO / revenue", "rate", "saas_revenue"),
    "customer_growth": DriverSpec("Customer growth", "growth", "saas_revenue"),
    "arpu_growth": DriverSpec("Revenue per customer growth", "growth", "saas_revenue"),
    "subscription_growth": DriverSpec("Subscription revenue growth", "growth", "saas_revenue"),
    "services_growth": DriverSpec("Services revenue growth", "growth", "saas_revenue"),
    "subscription_gm": DriverSpec("Subscription gross margin", "margin", "costs"),
    "services_gm": DriverSpec("Services gross margin", "margin", "costs"),
    "sm_pct": DriverSpec("Sales and marketing % revenue", "margin", "costs"),
    "ga_pct": DriverSpec("General and administrative % revenue", "margin", "costs"),
    "cap_software_pct": DriverSpec("Capitalised software % revenue", "rate", "capital_assets"),
    "cost_per_head_growth": DriverSpec("Operating cost per employee growth", "growth", "costs"),
}
# the retail template's drivers (erw.engine.retail_model); a segment's are "comp:<id>" and "nonc:<id>"
COMP_PREFIX, NONCOMP_PREFIX = "comp:", "nonc:"
RETAIL_DRIVER_SPECS: dict[str, DriverSpec] = {
    "comp_sales": DriverSpec("Comparable sales growth", "growth", "retail_revenue"),
    "net_new_stores": DriverSpec("Net new stores", "count", "retail_revenue"),
    "new_store_productivity": DriverSpec("New-store sales / average store", "ratio", "retail_revenue"),
    "noncomp_growth": DriverSpec("Growth from new stores and other", "growth", "retail_revenue"),
    "other_income_growth": DriverSpec(
        "Membership, credit and other income growth", "growth", "retail_revenue"
    ),
    "fixed_cost_share": DriverSpec("Fixed share of operating costs", "rate", "costs"),
    "leverage_point": DriverSpec("Comparable sales that hold the cost ratio", "rate", "costs"),
}
GROUP_LABELS = {
    "revenue": "Revenue",
    "costs": "Costs, SBC and tax",
    "capital_assets": "Capex, PP&E and intangibles",
    "working_capital": "Working capital",
    "financing": "Debt, interest, payout and shares",
    "balance_sheet": "Loans, deposits and balance sheet",
    "income": "Net interest income and fees",
    "credit": "Credit losses",
    "capital": "Capital, payout and shares",
    "saas_revenue": "Revenue build (ARR, retention, RPO, customers)",
    "retail_revenue": "Sales build (comparable sales, stores, other income)",
}
DEFAULT_SETTINGS: dict[str, Any] = {
    "years": 5,
    "min_cash": None,  # $M; set to turn on the revolver
    "revolver_rate": 0.07,
    "interest_basis": "opening",  # opening | average
}


def spec(driver: str, base: dict[str, Any] | None = None) -> DriverSpec:
    if driver.startswith(SEG_PREFIX):
        label = segment_label(base or {}, driver)
        return DriverSpec(f"Growth: {label}", "growth", "revenue")
    if driver.startswith(FEE_PREFIX):
        line_id = driver.removeprefix(FEE_PREFIX)
        fees = ((base or {}).get("bank") or {}).get("fee_lines") or []
        label = next((str(f.get("label") or line_id) for f in fees if f.get("line_id") == line_id), line_id)
        return DriverSpec(f"Growth: {label}", "growth", "income")
    if driver.startswith((COMP_PREFIX, NONCOMP_PREFIX)):
        sid = driver.split(":", 1)[1]
        segs = ((base or {}).get("retail") or {}).get("segments") or []
        seg: dict[str, Any] = next((s for s in segs if s.get("id") == sid), {})
        name = str(seg.get("label") or sid)
        what = (
            "comparable sales"
            if driver.startswith(COMP_PREFIX)
            else ("new stores and other growth" if seg.get("comp") else "sales growth")
        )
        return DriverSpec(f"{name}: {what}", "growth", "retail_revenue")
    if driver in RETAIL_DRIVER_SPECS:
        return RETAIL_DRIVER_SPECS[driver]
    if driver in DRIVER_SPECS:
        return DRIVER_SPECS[driver]
    if driver in SAAS_DRIVER_SPECS:
        return SAAS_DRIVER_SPECS[driver]
    return BANK_DRIVER_SPECS.get(driver, DriverSpec(driver, "rate", "costs"))


def segment_label(base: dict[str, Any], driver: str) -> str:
    line_id = driver.removeprefix(SEG_PREFIX)
    for s in base.get("segments") or []:
        if s.get("line_id") == line_id:
            return str(s.get("label") or line_id)
    return line_id


# ------------------------------------------------------------------ opening balance sheet
BS_ASSETS = [
    "cash",
    "securities",
    "receivables",
    "inventory",
    "other_current_assets",
    "ppe",
    "goodwill",
    "intangibles",
    "other_noncurrent_assets",
]
BS_LIABS = ["payables", "other_current_liabilities", "debt", "revolver", "other_noncurrent_liabilities"]
BS_EQUITY = ["paid_in_capital", "retained_earnings", "aoci"]


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def is_detailed(base: dict[str, Any]) -> bool:
    return base.get("model") == "linked-v1"


def opening(base: dict[str, Any]) -> dict[str, float]:
    """The base-year balance sheet with every model line, balanced.

    Detailed bases: the unmodelled remainder of total assets is "other non-current assets", and total
    liabilities are total assets - equity (the reported figure is only used for the base-year check in
    Stage 3), so the opening balance sheet always balances. Older bases (cash, net working capital, other
    net assets, debt, equity) map onto the same lines: net working capital is "other current assets" and
    other net assets "PP&E and other"."""
    b = {k: 0.0 for k in (*BS_ASSETS, *BS_LIABS, *BS_EQUITY)}
    b["deferred_revenue"] = 0.0  # only the SaaS template carries it as its own line (deferred_line)
    cash, debt = _f(base.get("cash")) or 0.0, _f(base.get("debt")) or 0.0
    equity = _f(base.get("equity")) or 0.0
    b["cash"], b["debt"] = cash, debt
    if not is_detailed(base):
        b["other_current_assets"] = _f(base.get("nwc")) or 0.0
        other = _f(base.get("other_net_assets"))
        b["ppe"] = other if other is not None else equity + debt - cash - b["other_current_assets"]
        b["retained_earnings"] = equity
        return b
    for k in (
        "securities",
        "receivables",
        "inventory",
        "other_current_assets",
        "ppe",
        "goodwill",
        "intangibles",
        "payables",
        "other_current_liabilities",
        "paid_in_capital",
        "aoci",
    ):
        b[k] = _f(base.get(k)) or 0.0
    known = sum(b[k] for k in BS_ASSETS if k != "other_noncurrent_assets")
    total_assets = _f(base.get("total_assets"))
    if total_assets is None:
        tl = _f(base.get("total_liabilities"))
        total_assets = (tl + equity) if tl is not None else known
    b["other_noncurrent_assets"] = total_assets - known
    if _f(base.get("ppe")) is None:
        # no PP&E reported: the remainder rolls forward with capex - D&A
        b["ppe"], b["other_noncurrent_assets"] = b["other_noncurrent_assets"], 0.0
    liabilities = total_assets - equity
    b["other_noncurrent_liabilities"] = liabilities - b["payables"] - b["other_current_liabilities"] - debt
    b["retained_earnings"] = equity - b["paid_in_capital"] - b["aoci"]
    if deferred_line(base):
        # current deferred revenue out of other current liabilities, as its own working-capital line
        dr = float(base["deferred_revenue_current"])
        b["deferred_revenue"], b["other_current_liabilities"] = dr, b["other_current_liabilities"] - dr
    return b


def deferred_line(base: dict[str, Any]) -> bool:
    """The SaaS template models current deferred revenue as its own line (erw.engine.saas_model)."""
    return (
        base.get("template") == "saas"
        and is_detailed(base)
        and _f(base.get("deferred_revenue_current")) is not None
    )


def sbc_shares(base: dict[str, Any]) -> bool:
    """The SaaS template issues shares for stock-based compensation at the share price (SBC / price)."""
    return base.get("template") == "saas"


def base_segments(base: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in base.get("segments") or [] if _f(s.get("value")) is not None]


def segments_active(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> bool:
    segs = base_segments(base)
    return bool(segs) and all(f"{SEG_PREFIX}{s['line_id']}" in drivers for s in segs)


# ------------------------------------------------------------------ the projection
IS_LINES = [
    "revenue",
    "cogs",
    "gross_profit",
    "rd",
    "sga",
    "other_opex",
    "operating_expenses",
    "operating_income",
    "interest_income",
    "interest_expense",
    "net_interest",
    "pretax_income",
    "income_tax",
    "net_income",
    "sbc",
    "da",
    "ebitda",
    "diluted_shares",
    "eps_diluted",
    "dps",
]
BS_LINES = [
    *BS_ASSETS[:5],
    "total_current_assets",
    *BS_ASSETS[5:],
    "total_assets",
    "payables",
    "other_current_liabilities",
    "total_current_liabilities",
    "debt",
    "revolver",
    "other_noncurrent_liabilities",
    "total_liabilities",
    *BS_EQUITY,
    "equity",
    "liabilities_and_equity",
    "net_debt",
]
CF_LINES = [
    "net_income",
    "da",
    "sbc",
    "change_receivables",
    "change_inventory",
    "change_payables",
    "change_other_wc",
    "cash_from_operations",
    "capex",
    "cash_from_investing",
    "debt_issuance",
    "debt_repayment",
    "revolver_draw",
    "dividends",
    "buybacks",
    "cash_from_financing",
    "net_change_cash",
    "beginning_cash",
    "ending_cash",
    "change_nwc",
    "payout",
]


def _d(drivers: dict[str, dict[str, float]], key: str, period: str, default: float = 0.0) -> float:
    v = drivers.get(key, {}).get(period)
    return float(v) if isinstance(v, (int, float)) else default


WC_KEYS = ("receivables", "inventory", "payables", "other_current_assets", "other_current_liabilities")


def _year(
    base: dict[str, Any],
    drivers: dict[str, dict[str, float]],
    p: str,
    prev: dict[str, float],
    settings: dict[str, Any],
    interest_guess: tuple[float, float] | None,
) -> dict[str, float]:
    """One forecast year. ``prev`` holds the opening balances (and prior revenue / segments / shares).
    ``interest_guess`` = (interest income, interest expense) to use instead of opening-balance interest
    (average-balance iteration)."""
    y: dict[str, float] = {}
    # 1) revenue
    if segments_active(base, drivers):
        total_prev, total = 0.0, 0.0
        for s in base_segments(base):
            k = f"_seg:{s['line_id']}"
            v = prev[k] * (1 + _d(drivers, f"{SEG_PREFIX}{s['line_id']}", p))
            y[k] = v
            total_prev += prev[k]
            total += v
        other = prev["_seg_other"] * (total / total_prev if total_prev else 1.0)
        y["_seg_other"] = other
        rev = total + other
    else:
        rev = prev["revenue"] * (1 + _d(drivers, "revenue_growth", p))
        for k in [k for k in prev if k.startswith("_seg:") or k == "_seg_other"]:
            y[k] = prev[k] * (rev / prev["revenue"] if prev["revenue"] else 1.0)
    y["revenue"] = rev
    # 2) costs
    if "gross_margin" in drivers:
        gp = rev * _d(drivers, "gross_margin", p)
        cogs = rev - gp
        if "rd_pct" in drivers or "sga_pct" in drivers:
            rd = rev * _d(drivers, "rd_pct", p)
            sga = rev * _d(drivers, "sga_pct", p)
            other_opex = rev * _d(drivers, "other_opex_pct", p)
        else:
            rd = sga = 0.0
            other_opex = rev * _d(drivers, "opex_pct", p)
        opex = rd + sga + other_opex
        ebit = gp - opex
        y.update(cogs=cogs, gross_profit=gp, rd=rd, sga=sga, other_opex=other_opex, operating_expenses=opex)
    else:
        ebit = rev * _d(drivers, "ebit_margin", p)
        cogs = rev - ebit  # all operating costs, for inventory and payable days
        y.update(cogs=cogs)
    y["operating_income"] = ebit
    y["sbc"] = rev * _d(drivers, "sbc_pct", p)
    # 3) PP&E and intangibles
    capex = rev * _d(drivers, "capex_pct", p)
    if "dep_rate" in drivers:
        dep = prev["ppe"] * _d(drivers, "dep_rate", p)
    else:
        dep = rev * _d(drivers, "da_pct", p)
    amort = prev["intangibles"] * _d(drivers, "amort_rate", p)
    y["capex"], y["depreciation"], y["amortization"] = capex, dep, amort
    y["ppe"] = prev["ppe"] + capex - dep
    y["intangibles"] = prev["intangibles"] - amort
    y["da"] = dep + amort
    y["ebitda"] = ebit + dep + amort
    # 4) working capital
    # days on revenue (receivables) or cost of revenue (inventory, payables); a balance without a driver
    # is held at its base-year % of revenue
    for k, drv, on in (("receivables", "dso", rev), ("inventory", "dio", cogs), ("payables", "dpo", cogs)):
        y[k] = on * _d(drivers, drv, p) / DAYS if drv in drivers else rev * prev[f"_pct_{k}"]
    if "nwc_pct" in drivers and not ("other_ca_pct" in drivers or "dso" in drivers):
        # older bases: net working capital in one line
        y["other_current_assets"] = rev * _d(drivers, "nwc_pct", p)
        y["other_current_liabilities"] = prev["other_current_liabilities"]
    else:
        for k, drv in (
            ("other_current_assets", "other_ca_pct"),
            ("other_current_liabilities", "other_cl_pct"),
        ):
            y[k] = rev * _d(drivers, drv, p) if drv in drivers else rev * prev[f"_pct_{k}"]
    # current deferred revenue (SaaS template): % of revenue; every other model carries none
    if "deferred_pct" in drivers:
        y["deferred_revenue"] = rev * _d(drivers, "deferred_pct", p)
    else:
        y["deferred_revenue"] = rev * prev.get("_pct_deferred_revenue", 0.0)
    y["change_nwc"] = _nwc(y) - _nwc(prev)  # increase = cash out
    # 5) debt schedule
    issued = _d(drivers, "debt_issuance", p)
    repaid = min(_d(drivers, "debt_repayment", p), prev["debt"] + issued)
    y["debt_issuance"], y["debt_repayment"] = issued, repaid
    y["debt"] = prev["debt"] + issued - repaid
    # interest on opening balances, or the average-balance guess
    if interest_guess is None:
        y["interest_income"] = (prev["cash"] + prev["securities"]) * _d(drivers, "cash_yield", p)
        y["interest_expense"] = prev["debt"] * _d(drivers, "debt_rate", p) + prev["revolver"] * float(
            settings.get("revolver_rate") or 0.0
        )
    else:
        y["interest_income"], y["interest_expense"] = interest_guess
    y["net_interest"] = y["interest_income"] - y["interest_expense"]
    # 6) tax, net income
    y["other_income"] = _d(drivers, "other_income", p)
    pretax = ebit + y["net_interest"] + y["other_income"]
    tax_rate = _d(drivers, "tax_rate", p)
    y["pretax_income"] = pretax
    y["income_tax"] = max(pretax, 0.0) * tax_rate
    ni = pretax - y["income_tax"]
    y["net_income"] = ni
    # 7) cash from operations (it does not depend on the payout)
    y["change_receivables"] = -(y["receivables"] - prev["receivables"])
    y["change_inventory"] = -(y["inventory"] - prev["inventory"])
    y["change_payables"] = y["payables"] - prev["payables"]
    y["change_other_wc"] = -(
        (y["other_current_assets"] - prev["other_current_assets"])
        - (y["other_current_liabilities"] - prev["other_current_liabilities"])
    )
    y["change_deferred_revenue"] = y["deferred_revenue"] - prev.get("deferred_revenue", 0.0)
    cfo = (
        ni
        + y["da"]
        + y["sbc"]
        + y["change_receivables"]
        + y["change_inventory"]
        + y["change_payables"]
        + y["change_other_wc"]
        + y["change_deferred_revenue"]
    )
    y["cash_from_operations"] = cfo
    # 8) payout and shares
    if "dividend_pct" in drivers or "buyback_pct" in drivers:
        div = max(ni, 0.0) * _d(drivers, "dividend_pct", p)
        bb = max(ni, 0.0) * _d(drivers, "buyback_pct", p)
    else:
        div, bb = 0.0, max(ni, 0.0) * _d(drivers, "payout_pct", p)
    if "buyback_fcf_pct" in drivers:  # SaaS template: buybacks from free cash flow (operations - capex)
        bb += max(cfo - capex, 0.0) * _d(drivers, "buyback_fcf_pct", p)
    y["dividends"], y["buybacks"], y["payout"] = div, bb, div + bb
    shares0 = prev.get("shares")
    if shares0:
        price = _d(drivers, "buyback_price", p)
        repurchased = bb / price if price > 0 else 0.0
        issued_sh = shares0 * _d(drivers, "dilution_pct", p)
        if sbc_shares(base):  # shares granted as stock compensation, at the share price
            issued_sh += y["sbc"] / price if price > 0 else 0.0
        shares = shares0 + issued_sh - repurchased
        y["shares_issued"], y["shares_repurchased"], y["shares"] = issued_sh, repurchased, shares
        avg = (shares0 + shares) / 2
        y["diluted_shares"] = avg
        y["eps_diluted"] = ni / avg if avg else 0.0
        y["dps"] = div / avg if avg else 0.0
    # equity
    y["paid_in_capital"] = prev["paid_in_capital"] + y["sbc"]
    y["retained_earnings"] = prev["retained_earnings"] + ni - div - bb
    y["aoci"] = prev["aoci"]
    for k in ("securities", "goodwill", "other_noncurrent_assets", "other_noncurrent_liabilities"):
        y[k] = prev[k]
    y["cash_from_investing"] = -capex
    pre_revolver = issued - repaid - div - bb
    cash_before = prev["cash"] + cfo - capex + pre_revolver
    min_cash = _f(settings.get("min_cash"))
    draw = 0.0
    if min_cash is not None:
        draw = max(min_cash - cash_before, -prev["revolver"])
    y["revolver_draw"] = draw
    y["revolver"] = prev["revolver"] + draw
    y["cash_from_financing"] = pre_revolver + draw
    y["net_change_cash"] = cfo - capex + pre_revolver + draw
    y["beginning_cash"] = prev["cash"]
    y["cash"] = prev["cash"] + y["net_change_cash"]
    y["ending_cash"] = y["cash"]
    y["unlevered_fcf"] = ebit * (1 - tax_rate) + y["da"] - capex - y["change_nwc"]
    return y


def _totals(y: dict[str, float]) -> None:
    y["total_current_assets"] = sum(y[k] for k in BS_ASSETS[:5])
    y["total_assets"] = y["total_current_assets"] + sum(y[k] for k in BS_ASSETS[5:])
    dr = y.get("deferred_revenue", 0.0)
    y["total_current_liabilities"] = y["payables"] + y["other_current_liabilities"] + dr
    y["total_liabilities"] = sum(y[k] for k in BS_LIABS) + dr
    y["equity"] = sum(y[k] for k in BS_EQUITY)
    y["liabilities_and_equity"] = y["total_liabilities"] + y["equity"]
    y["net_debt"] = y["debt"] + y["revolver"] - y["cash"] - y["securities"]


def _solve_year(
    base: dict[str, Any],
    drivers: dict[str, dict[str, float]],
    p: str,
    prev: dict[str, float],
    settings: dict[str, Any],
) -> tuple[dict[str, float], int]:
    """One year; with average-balance interest, iterate interest <-> balances to a fixed point."""
    y = _year(base, drivers, p, prev, settings, None)
    if settings.get("interest_basis") != "average":
        return y, 0
    rr = float(settings.get("revolver_rate") or 0.0)
    for i in range(1, 101):
        inc = (
            (prev["cash"] + y["cash"] + prev["securities"] + y["securities"])
            / 2
            * _d(drivers, "cash_yield", p)
        )
        exp = (prev["debt"] + y["debt"]) / 2 * _d(drivers, "debt_rate", p) + (
            prev["revolver"] + y["revolver"]
        ) / 2 * rr
        if abs(inc - y["interest_income"]) < 1e-7 and abs(exp - y["interest_expense"]) < 1e-7:
            return y, i
        y = _year(base, drivers, p, prev, settings, (inc, exp))
    return y, 100


def base_column(base: dict[str, Any]) -> dict[str, float | None]:
    """The reported base year on the model's lines (None where the history has no figure)."""
    b: dict[str, Any] = dict(opening(base))
    rev = _f(base.get("revenue"))
    gp, oi = _f(base.get("gross_profit")), _f(base.get("operating_income"))
    b.update(
        revenue=rev,
        gross_profit=gp,
        cogs=_f(base.get("cogs"))
        if _f(base.get("cogs")) is not None
        else (rev - gp if rev is not None and gp is not None else None),
        rd=_f(base.get("rd")),
        sga=_f(base.get("sga")),
        operating_expenses=gp - oi if gp is not None and oi is not None else None,
        operating_income=oi,
        net_income=_f(base.get("net_income")),
        pretax_income=_f(base.get("pretax_income")),
        income_tax=_f(base.get("income_tax")),
        interest_expense=_f(base.get("interest_expense")),
        sbc=_f(base.get("sbc")),
        da=_f(base.get("da")),
        capex=_f(base.get("capex")),
        dividends=_f(base.get("dividends")),
        buybacks=_f(base.get("buybacks")),
        diluted_shares=_f(base.get("diluted_shares")),
        eps_diluted=_f(base.get("eps_diluted")),
        ending_cash=b["cash"],
    )
    if b.get("rd") is not None and b.get("sga") is not None and b["operating_expenses"] is not None:
        b["other_opex"] = b["operating_expenses"] - b["rd"] - b["sga"]
    if oi is not None and b["da"] is not None:
        b["ebitda"] = oi + b["da"]
    _totals(b)  # type: ignore[arg-type]
    return b


def project(
    base: dict[str, Any], drivers: dict[str, dict[str, float]], settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    """One case: ``drivers`` = driver -> period -> value. Statements with the base year first."""
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    periods: list[str] = list(base["periods"])
    open_bs = opening(base)
    prev: dict[str, float] = dict(open_bs)
    rev0 = _f(base.get("revenue")) or 0.0
    prev["revenue"] = rev0
    prev["_base_revenue"] = rev0
    for k in WC_KEYS:
        prev[f"_pct_{k}"] = open_bs[k] / rev0 if rev0 else 0.0
    prev["_pct_deferred_revenue"] = open_bs["deferred_revenue"] / rev0 if rev0 else 0.0
    seg_total = 0.0
    for s in base_segments(base):
        prev[f"_seg:{s['line_id']}"] = float(s["value"])
        seg_total += float(s["value"])
    if base_segments(base):
        prev["_seg_other"] = rev0 - seg_total
    shares = _f(base.get("basic_shares")) or _f(base.get("diluted_shares"))
    if shares:
        prev["shares"] = shares
    years: list[dict[str, float]] = []
    iterations = 0
    for p in periods:
        y, it = _solve_year(base, drivers, p, prev, settings)
        iterations = max(iterations, it)
        _totals(y)
        years.append(y)
        nxt = dict(y)
        nxt["_base_revenue"] = rev0
        for k in (*WC_KEYS, "deferred_revenue"):
            nxt[f"_pct_{k}"] = prev[f"_pct_{k}"]
        prev = nxt
    b0 = base_column(base)
    cols = [base.get("label", "Base"), *periods]

    def row(key: str, base_val: Any = "__base__") -> list[float | None]:
        first = b0.get(key) if base_val == "__base__" else base_val
        vals = [y.get(key) for y in years]
        return [_r(first), *[_r(v) for v in vals]]

    gross = "gross_margin" in drivers
    detail_opex = gross and ("rd_pct" in drivers or "sga_pct" in drivers)
    inc = {k: row(k) for k in IS_LINES}
    if not gross:
        for k in ("gross_profit", "operating_expenses", "rd", "sga", "other_opex"):
            inc[k] = [inc[k][0], *[None] * len(periods)]
        inc["cogs"] = [inc["cogs"][0], *[None] * len(periods)]
    elif not detail_opex:
        for k in ("rd", "sga", "other_opex"):
            inc[k] = [inc[k][0], *[None] * len(periods)]
    if not shares:
        for k in ("diluted_shares", "eps_diluted", "dps"):
            inc[k] = [inc[k][0], *[None] * len(periods)]
    if "other_income" in drivers:
        at = list(inc)
        at.insert(at.index("pretax_income"), "other_income")
        inc["other_income"] = row("other_income", None)
        inc = {k: inc[k] for k in at}
    bs = {k: row(k) for k in BS_LINES}
    cf = {k: row(k, None) for k in CF_LINES}
    for k in ("net_income", "da", "sbc", "capex", "dividends", "buybacks", "ending_cash"):
        cf[k][0] = _r(b0.get(k))
    cf["capex"] = [None if v is None else -v for v in cf["capex"]]  # cash out, shown negative
    cf["dividends"] = [None if v is None else -v for v in cf["dividends"]]
    cf["buybacks"] = [None if v is None else -v for v in cf["buybacks"]]
    cf["debt_repayment"] = [None if v is None else -v for v in cf["debt_repayment"]]
    if deferred_line(base):
        i = BS_LINES.index("other_current_liabilities")
        bs = {
            **{k: bs[k] for k in BS_LINES[:i]},
            "deferred_revenue": row("deferred_revenue"),
            **{k: bs[k] for k in BS_LINES[i:]},
        }
        cf_rows = list(cf)
        cf_rows.insert(cf_rows.index("change_other_wc") + 1, "change_deferred_revenue")
        cf["change_deferred_revenue"] = row("change_deferred_revenue", None)
        cf = {k: cf[k] for k in cf_rows}
    segments_out: dict[str, Any] = {}
    if base_segments(base):
        segments_out = {
            "lines": [
                {
                    "line_id": s["line_id"],
                    "label": s.get("label") or s["line_id"],
                    "values": [_r(float(s["value"])), *[_r(y[f"_seg:{s['line_id']}"]) for y in years]],
                }
                for s in base_segments(base)
            ],
            "other": [_r(prev_other) for prev_other in [rev0 - seg_total, *[y["_seg_other"] for y in years]]],
            "active": segments_active(base, drivers),
        }
    sched = {
        "ppe": {
            "opening": [None, *[_r(v) for v in [open_bs["ppe"], *[y["ppe"] for y in years[:-1]]]]],
            "capex": [None, *[_r(y["capex"]) for y in years]],
            "depreciation": [None, *[_r(y["depreciation"]) for y in years]],
            "closing": [_r(open_bs["ppe"]), *[_r(y["ppe"]) for y in years]],
        },
        "intangibles": {
            "opening": [
                None,
                *[_r(v) for v in [open_bs["intangibles"], *[y["intangibles"] for y in years[:-1]]]],
            ],
            "amortization": [None, *[_r(y["amortization"]) for y in years]],
            "closing": [_r(open_bs["intangibles"]), *[_r(y["intangibles"]) for y in years]],
        },
        "debt": {
            "opening": [None, *[_r(v) for v in [open_bs["debt"], *[y["debt"] for y in years[:-1]]]]],
            "issued": [None, *[_r(y["debt_issuance"]) for y in years]],
            "repaid": [None, *[_r(-y["debt_repayment"]) for y in years]],
            "closing": [_r(open_bs["debt"]), *[_r(y["debt"]) for y in years]],
            "interest_expense": [None, *[_r(y["interest_expense"]) for y in years]],
        },
        "revolver": {
            "draw": [None, *[_r(y["revolver_draw"]) for y in years]],
            "closing": [0.0, *[_r(y["revolver"]) for y in years]],
            "min_cash": settings.get("min_cash"),
        },
        "working_capital": {
            "net_working_capital": [
                _r(_nwc(open_bs)),
                *[_r(_nwc(y)) for y in years],
            ],
            "change": [None, *[_r(y["change_nwc"]) for y in years]],
        },
        "equity": {
            "retained_opening": [
                None,
                *[
                    _r(v)
                    for v in [open_bs["retained_earnings"], *[y["retained_earnings"] for y in years[:-1]]]
                ],
            ],
            "net_income": [None, *[_r(y["net_income"]) for y in years]],
            "dividends": [None, *[_r(-y["dividends"]) for y in years]],
            "buybacks": [None, *[_r(-y["buybacks"]) for y in years]],
            "retained_closing": [
                _r(open_bs["retained_earnings"]),
                *[_r(y["retained_earnings"]) for y in years],
            ],
            "sbc_to_paid_in": [None, *[_r(y["sbc"]) for y in years]],
        },
        "shares": (
            {
                "opening": [None, *[_r(v) for v in [shares, *[y["shares"] for y in years[:-1]]]]],
                "issued": [None, *[_r(y["shares_issued"]) for y in years]],
                "repurchased": [None, *[_r(-y["shares_repurchased"]) for y in years]],
                "closing": [_r(shares), *[_r(y["shares"]) for y in years]],
            }
            if shares
            else {}
        ),
        "interest_basis": settings.get("interest_basis"),
        "iterations": iterations,
    }
    checks = year_checks(open_bs, years, drivers, periods)
    out = {
        "periods": cols,
        "units": "$ millions; shares in millions; per share in $",
        "income_statement": inc,
        "balance_sheet": bs,
        "cash_flow": cf,
        "unlevered_fcf": [None, *[_r(y["unlevered_fcf"]) for y in years]],
        "schedules": sched,
        "checks": checks,
        "valuation": {
            "cash": _r(open_bs["cash"] + open_bs["securities"]),
            "debt": _r(open_bs["debt"]),
            "net_debt": _r(open_bs["debt"] - open_bs["cash"] - open_bs["securities"]),
            "diluted_shares": _r(_f(base.get("diluted_shares")) or shares),
        },
        "model": "linked-v1",
    }
    if segments_out:
        out["segments"] = segments_out
    return out


def _nwc(y: dict[str, float]) -> float:
    return (
        y["receivables"]
        + y["inventory"]
        + y["other_current_assets"]
        - y["payables"]
        - y["other_current_liabilities"]
        - y.get("deferred_revenue", 0.0)
    )


def _r(v: Any) -> float | None:
    return round(float(v), 2) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ------------------------------------------------------------------ checks
CHECKS = {
    "balance_sheet_balances": "Balance sheet balances",
    "cash_ties": "Cash ties",
    "retained_earnings_roll_forward": "Retained earnings roll forward",
    "fcf_reconciles": "Free cash flow reconciles",
    "cash_never_negative": "Cash never negative",
}
TOLERANCE = 0.5  # $M


def year_checks(
    open_bs: dict[str, float],
    years: list[dict[str, float]],
    drivers: dict[str, dict[str, float]],
    periods: list[str],
) -> dict[str, list[bool]]:
    out: dict[str, list[bool]] = {k: [] for k in CHECKS}
    prev = open_bs
    for p, y in zip(periods, years, strict=True):
        assets = sum(y[k] for k in BS_ASSETS)
        claims = sum(y[k] for k in BS_LIABS) + sum(y[k] for k in BS_EQUITY) + y.get("deferred_revenue", 0.0)
        out["balance_sheet_balances"].append(abs(assets - claims) < TOLERANCE)
        flows = y["cash_from_operations"] + y["cash_from_investing"] + y["cash_from_financing"]
        out["cash_ties"].append(
            abs(prev["cash"] + flows - y["cash"]) < TOLERANCE
            and abs(flows - y["net_change_cash"]) < TOLERANCE
        )
        out["retained_earnings_roll_forward"].append(
            abs(
                prev["retained_earnings"]
                + y["net_income"]
                - y["dividends"]
                - y["buybacks"]
                - y["retained_earnings"]
            )
            < TOLERANCE
        )
        t = _d(drivers, "tax_rate", p)
        fcf = y["operating_income"] * (1 - t) + y["da"] - y["capex"] - (_nwc(y) - _nwc(prev))
        out["fcf_reconciles"].append(abs(fcf - y["unlevered_fcf"]) < TOLERANCE)
        out["cash_never_negative"].append(y["cash"] >= -TOLERANCE)
        prev = y
    return out
