"""The bank forecast template (``erw.engine.bank_model``) as live Excel formulas: Inputs, IS, BS and
Capital sheets, plus a Bank valuation sheet (justified P/TBV against ROTCE and the price target).

Every forecast cell is a formula reading the Inputs sheet (blue cells: the case's drivers) and earlier
lines, in the order of ``bank_model._year``, so the workbook recalculates when an input changes and agrees
with the app. Base-year columns hold the reported Stage 3 figures (blue). Net interest income is the spread
build (yields on loans and other earning assets less the cost of deposits and other funding) where the
filing supports it, else NIM x earning assets. Nothing is circular: interest is earned on driver-set
earning assets, borrowings are averaged with the year's funding need before its retained earnings, and
short-term borrowings fund whatever the other funding does not (excess funding is excess liquidity).

Layout on every sheet: column A the line label, B the base year, C onwards the forecast years.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font

from erw.engine import bank_model as bm
from erw.engine import model3
from erw.engine.forecast import _drivers_by_case
from erw.export.model_sheets import BOLD, INPUT, PCT, PER_SHARE, Book, _fmt

SHEETS = ("Inputs", "IS", "BS", "Capital")
VALUATION_SHEET = "Bank valuation"
TITLES = {
    "Inputs": "Inputs: {case} case drivers (edit the blue cells)",
    "IS": "Income statement (bank)",
    "BS": "Balance sheet (bank)",
    "Capital": "Capital, payout, shares and returns",
}


def _d(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def ntm_weights(fy_end: str | None, n: int, start: date) -> list[float]:
    """Per forecast year, the share of it inside the twelve months from ``start`` (as ``target.ntm``)."""
    e0 = _d(fy_end)
    if e0 is None:
        return [1.0] + [0.0] * (n - 1)
    ends = [
        e0.replace(year=e0.year + i) if not (e0.month == 2 and e0.day == 29) else e0 for i in range(n + 1)
    ]
    stop = start + timedelta(days=365)
    out = []
    for i in range(1, n + 1):
        lo, hi = ends[i - 1], ends[i]
        days = (min(hi, stop) - max(lo, start)).days
        out.append(max(days, 0) / max((hi - lo).days, 1))
    return out


def add_bank_model(wb: Workbook, forecast: dict[str, Any], case: str = "base") -> bool:  # noqa: C901
    """Add the bank Inputs / IS / BS / Capital sheets for one case. False if the forecast is not the bank
    template."""
    sched = forecast.get("schedules") or {}
    base = sched.get("base") or {}
    st = (forecast.get("statements") or {}).get(case) or {}
    drivers = _drivers_by_case(forecast.get("assumptions") or []).get(case) or {}
    if not bm.is_bank(base) or st.get("model") != bm.MODEL:
        return False
    capital = sched.get("bank_capital") or base.get("capital") or {}
    has_cap = bm.has_capital(capital)
    reserve = bm.credit_mode(base) == "reserve"
    bank = base["bank"]
    periods = list(base["periods"])
    for name in SHEETS:
        wb.create_sheet(name)
    bk = Book(wb, periods, str(base.get("label") or "Base"))
    for name in SHEETS:
        bk.header(name, TITLES[name].format(case=case))
    b0 = bm.base_column(base, capital)
    open_bs = bm.opening(base)

    # ---------------------------------------------------------------- Inputs
    bk.section("Inputs", "Drivers (one value per forecast year)")
    order = bm.required_drivers(base, capital if has_cap else None)
    for d in order:
        if d not in drivers and d != "cet1_target":
            continue
        sp = model3.spec(d, base)
        default = float(capital.get("cet1_ratio") or 0.0) if d == "cet1_target" else 0.0
        vals = [drivers.get(d, {}).get(p, default) for p in periods]
        bk.line("Inputs", f"in:{d}", sp.label, None, None, _fmt(sp.kind), values=vals)
    if has_cap:
        bk.section("Inputs", "Regulatory capital (base year, your input)")
        bk.constant(
            "cet1_ratio0", f"CET1 ratio ({capital.get('source') or 'your input'})", capital["cet1_ratio"], PCT
        )
        bk.constant("rwa0", "Risk-weighted assets ($M)", capital["rwa"])

    def I(key: str, col: str, sheet: str) -> str:  # noqa: E743 - an input cell
        return bk.ref(f"in:{key}", col, sheet) if f"in:{key}" in bk.rows else "0"

    def ref(sheet: str) -> Any:
        return lambda k, c: bk.ref(k, c, sheet)

    # ---------------------------------------------------------------- Balance sheet volumes
    R = ref("BS")
    bk.section("BS", "Assets")
    bk.line(
        "BS",
        "cash",
        "Cash and deposits at banks",
        b0["cash"],
        lambda c, p: f"={I('cash_pct_deposits', c, 'BS')}*{R('deposits', c)}",
    )
    if "securities_pct_deposits" in drivers:
        sec_f = lambda c, p: f"={I('securities_pct_deposits', c, 'BS')}*{R('deposits', c)}"  # noqa: E731
    else:
        sec_f = lambda c, p: f"={R('securities', p)}"  # noqa: E731
    bk.line("BS", "securities", "Investment securities", b0["securities"], sec_f)
    bk.line(
        "BS",
        "loans_gross",
        "Loans (gross)",
        b0["loans_gross"],
        lambda c, p: f"={R('loans_gross', p)}*(1+{I('loan_growth', c, 'BS')})",
    )
    if reserve:
        allow_f = lambda c, p: f"={I('reserve_ratio', c, 'BS')}*{R('loans_gross', c)}"  # noqa: E731
    else:
        allow_f = lambda c, p: (  # noqa: E731
            f"=IF({R('loans_gross', p)}=0,{R('allowance', p)},"
            f"{R('allowance', p)}*{R('loans_gross', c)}/{R('loans_gross', p)})"
        )
    bk.line("BS", "allowance", "Allowance for loan losses", open_bs["allowance"], allow_f)
    bk.line(
        "BS",
        "loans",
        "Loans, net",
        b0["loans"],
        lambda c, p: f"={R('loans_gross', c)}-{R('allowance', c)}",
        total=True,
    )
    grow = lambda key: lambda c, p: f"={R(key, p)}*(1+{I('other_growth', c, 'BS')})"  # noqa: E731
    bk.line(
        "BS",
        "other_earning_assets",
        "Other earning assets (resale agreements, trading)",
        b0["other_earning_assets"],
        grow("other_earning_assets"),
    )
    bk.line(
        "BS",
        "earning_assets",
        "Earning assets",
        b0["earning_assets"],
        lambda c, p: f"={R('cash', c)}+{R('securities', c)}+{R('loans', c)}+{R('other_earning_assets', c)}",
        total=True,
    )
    bk.line("BS", "goodwill", "Goodwill", b0["goodwill"], lambda c, p: f"={R('goodwill', p)}")
    bk.line(
        "BS", "intangibles", "Other intangibles", b0["intangibles"], lambda c, p: f"={R('intangibles', p)}"
    )
    bk.line("BS", "other_assets", "Other assets", b0["other_assets"], grow("other_assets"))
    bk.line(
        "BS",
        "assets_pre",
        "Assets before excess liquidity",
        open_bs["total_assets"],
        lambda c, p: (
            f"={R('earning_assets', c)}+{R('goodwill', c)}+{R('intangibles', c)}+{R('other_assets', c)}"
        ),
    )
    bk.line(
        "BS",
        "excess_liquidity",
        "Excess liquidity (funding above assets)",
        0.0,
        lambda c, p: f"=MAX(-{R('funding_gap', c)},0)",
    )
    bk.line(
        "BS",
        "total_assets",
        "Total assets",
        b0["total_assets"],
        lambda c, p: f"={R('assets_pre', c)}+{R('excess_liquidity', c)}",
        total=True,
    )
    bk.section("BS", "Liabilities and equity")
    bk.line(
        "BS",
        "deposits",
        "Deposits",
        b0["deposits"],
        lambda c, p: f"={R('deposits', p)}*(1+{I('deposit_growth', c, 'BS')})",
    )
    mode = bm.spread_mode(base)
    if mode:
        if bm.has_mix(base):
            nib_f = lambda c, p: f"={I('nib_share', c, 'BS')}*{R('deposits', c)}"  # noqa: E731
        else:
            nib_f = lambda c, p: "=0"  # noqa: E731 - the cost is on all deposits
        bk.line("BS", "nib_deposits", "  Noninterest-bearing deposits", open_bs["nib_deposits"], nib_f)
        bk.line(
            "BS",
            "ib_deposits",
            "  Interest-bearing deposits",
            open_bs["ib_deposits"],
            lambda c, p: f"={R('deposits', c)}-{R('nib_deposits', c)}",
        )
    bk.line(
        "BS",
        "long_term_borrowings",
        "Long-term borrowings",
        b0["long_term_borrowings"],
        lambda c, p: f"={R('long_term_borrowings', p)}*(1+{I('lt_debt_growth', c, 'BS')})",
    )
    bk.line(
        "BS", "other_liabilities", "Other liabilities", b0["other_liabilities"], grow("other_liabilities")
    )
    bk.line(
        "BS",
        "preferred_stock",
        "Preferred stock",
        b0["preferred_stock"],
        lambda c, p: f"={R('preferred_stock', p)}",
    )
    bk.line(
        "BS",
        "common_equity",
        "Common equity",
        b0["common_equity"],
        lambda c, p: (
            f"={R('common_equity', p)}+{bk.ref('net_income_common', c, 'BS')}-"
            f"{bk.ref('common_dividends', c, 'BS')}-{bk.ref('buybacks', c, 'BS')}"
        ),
    )
    bk.line(
        "BS",
        "funding_gap",
        "Funding gap (assets - deposits, long-term debt, other liabilities, equity)",
        None,
        lambda c, p: (
            f"={R('assets_pre', c)}-({R('deposits', c)}+{R('long_term_borrowings', c)}+"
            f"{R('other_liabilities', c)}+{R('preferred_stock', c)}+{R('common_equity', c)})"
        ),
    )
    if mode:
        bk.line(
            "BS",
            "st_borrowings_pre",
            "Short-term borrowings before this year's retained earnings (for interest)",
            None,
            lambda c, p: (
                f"=MAX({R('assets_pre', c)}-({R('deposits', c)}+{R('long_term_borrowings', c)}+"
                f"{R('other_liabilities', c)}+{R('preferred_stock', c)}+{R('common_equity', p)}),0)"
            ),
        )
    bk.line(
        "BS",
        "short_term_borrowings",
        "Short-term borrowings (funding plug)",
        b0["short_term_borrowings"],
        lambda c, p: f"=MAX({R('funding_gap', c)},0)",
    )
    bk.line(
        "BS",
        "total_liabilities",
        "Total liabilities",
        b0["total_liabilities"],
        lambda c, p: (
            f"={R('deposits', c)}+{R('short_term_borrowings', c)}+{R('long_term_borrowings', c)}+"
            f"{R('other_liabilities', c)}"
        ),
        total=True,
    )
    bk.line(
        "BS",
        "equity",
        "Total equity",
        b0["equity"],
        lambda c, p: f"={R('preferred_stock', c)}+{R('common_equity', c)}",
        total=True,
    )
    bk.line(
        "BS",
        "liabilities_and_equity",
        "Total liabilities and equity",
        b0["liabilities_and_equity"],
        lambda c, p: f"={R('total_liabilities', c)}+{R('equity', c)}",
        total=True,
    )
    bk.line(
        "BS",
        "check_balance",
        "Check: assets - liabilities and equity (0 = balances)",
        0.0,
        lambda c, p: f"=ROUND({R('total_assets', c)}-{R('liabilities_and_equity', c)},2)",
    )
    bk.line(
        "BS",
        "tangible_common_equity",
        "Tangible common equity",
        b0["tangible_common_equity"],
        lambda c, p: f"={R('common_equity', c)}-{R('goodwill', c)}-{R('intangibles', c)}",
    )

    # ---------------------------------------------------------------- Income statement
    R = ref("IS")
    fees = bank.get("fee_lines") or []
    by_line = fees and all(f"{model3.FEE_PREFIX}{x['line_id']}" in drivers for x in fees)
    bk.section("IS", "Revenue")
    bk.line(
        "IS",
        "avg_earning_assets",
        "Average earning assets",
        None,
        lambda c, p: f"=({bk.ref('earning_assets', p, 'IS')}+{bk.ref('earning_assets', c, 'IS')})/2",
    )
    if mode:
        B = lambda k, c: bk.ref(k, c, "IS")  # noqa: E731 - a balance-sheet line
        if bm.loan_split(base):
            bk.line(
                "IS",
                "avg_loans_net",
                "Average net loans",
                None,
                lambda c, p: f"=({B('loans', p)}+{B('loans', c)})/2",
            )
            bk.line(
                "IS",
                "loan_interest_income",
                "  Interest on loans (loan yield x average net loans)",
                b0.get("loan_interest_income"),
                lambda c, p: f"={I('loan_yield', c, 'IS')}*{R('avg_loans_net', c)}",
            )
            ii_f = lambda c, p: (  # noqa: E731
                f"={R('loan_interest_income', c)}+{I('other_yield', c, 'IS')}*"
                f"({R('avg_earning_assets', c)}-{R('avg_loans_net', c)})"
            )
        else:
            ii_f = lambda c, p: f"={I('asset_yield', c, 'IS')}*{R('avg_earning_assets', c)}"  # noqa: E731
        bk.line("IS", "interest_income", "Interest income", b0.get("interest_income"), ii_f, total=True)
        bk.line(
            "IS",
            "wholesale_funding",
            "Average borrowings (long-term + short-term)",
            None,
            lambda c, p: (
                f"=({B('long_term_borrowings', p)}+{B('long_term_borrowings', c)})/2+"
                f"({B('short_term_borrowings', p)}+{B('st_borrowings_pre', c)})/2"
            ),
        )
        if mode == "deposits":
            bk.line(
                "IS",
                "deposit_interest_expense",
                "  Interest on deposits (cost x average interest-bearing deposits)",
                b0.get("deposit_interest_expense"),
                lambda c, p: f"={I('deposit_cost', c, 'IS')}*({B('ib_deposits', p)}+{B('ib_deposits', c)})/2",
            )
            ie_f = lambda c, p: (  # noqa: E731
                f"={R('deposit_interest_expense', c)}+"
                f"{I('funding_cost', c, 'IS')}*{R('wholesale_funding', c)}"
            )
        else:
            ie_f = lambda c, p: (  # noqa: E731
                f"={I('cost_of_funds', c, 'IS')}*(({B('deposits', p)}+{B('deposits', c)})/2+"
                f"{R('wholesale_funding', c)})"
            )
        bk.line("IS", "interest_expense", "Interest expense", b0.get("interest_expense"), ie_f, total=True)
        bk.line(
            "IS",
            "net_interest_income",
            "Net interest income",
            b0["net_interest_income"],
            lambda c, p: f"={R('interest_income', c)}-{R('interest_expense', c)}",
            total=True,
        )
    else:
        bk.line(
            "IS",
            "net_interest_income",
            "Net interest income (NIM x average earning assets)",
            b0["net_interest_income"],
            lambda c, p: f"={I('nim', c, 'IS')}*{R('avg_earning_assets', c)}",
        )
    fee_rows = []
    for x in fees:
        key = f"fee_line:{x['line_id']}"
        drv = f"{model3.FEE_PREFIX}{x['line_id']}" if by_line else "fee_growth"
        bk.line(
            "IS",
            key,
            f"  {x.get('label') or x['line_id']}",
            float(x["value"]),
            (lambda k, dv: lambda c, p: f"={R(k, p)}*(1+{I(dv, c, 'IS')})")(key, drv),
        )
        fee_rows.append(key)
    if fee_rows:
        fee_f = lambda c, p: "=" + "+".join(R(k, c) for k in fee_rows)  # noqa: E731
    else:
        fee_f = lambda c, p: f"={R('fee_income', p)}*(1+{I('fee_growth', c, 'IS')})"  # noqa: E731
    bk.line("IS", "fee_income", "Noninterest (fee) income", b0["fee_income"], fee_f, total=True)
    bk.line(
        "IS",
        "revenue",
        "Total net revenue",
        b0["revenue"],
        lambda c, p: f"={R('net_interest_income', c)}+{R('fee_income', c)}",
        total=True,
    )
    bk.line(
        "IS",
        "noninterest_expense",
        "Noninterest expense (efficiency ratio x revenue)",
        b0["noninterest_expense"],
        lambda c, p: f"={I('efficiency_ratio', c, 'IS')}*{R('revenue', c)}",
    )
    bk.line(
        "IS",
        "ppnr",
        "Pre-provision net revenue",
        b0["ppnr"],
        lambda c, p: f"={R('revenue', c)}-{R('noninterest_expense', c)}",
        total=True,
    )
    bk.section("IS", "Credit")
    bk.line(
        "IS",
        "avg_loans",
        "Average gross loans",
        None,
        lambda c, p: f"=({bk.ref('loans_gross', p, 'IS')}+{bk.ref('loans_gross', c, 'IS')})/2",
    )
    if reserve:
        bk.line(
            "IS",
            "net_charge_offs",
            "Net charge-offs (rate x average loans)",
            None,
            lambda c, p: f"={I('nco_rate', c, 'IS')}*{R('avg_loans', c)}",
        )
        bk.line(
            "IS",
            "provision",
            "Provision for credit losses (charge-offs + reserve build)",
            b0["provision"],
            lambda c, p: (
                f"={R('net_charge_offs', c)}+{bk.ref('allowance', c, 'IS')}-{bk.ref('allowance', p, 'IS')}"
            ),
        )
    else:
        bk.line(
            "IS",
            "provision",
            "Provision for credit losses (% average loans)",
            b0["provision"],
            lambda c, p: f"={I('credit_cost', c, 'IS')}*{R('avg_loans', c)}",
        )
    bk.section("IS", "Earnings")
    bk.line(
        "IS",
        "pretax_income",
        "Pre-tax income",
        b0["pretax_income"],
        lambda c, p: f"={R('ppnr', c)}-{R('provision', c)}",
        total=True,
    )
    bk.line(
        "IS",
        "income_tax",
        "Income tax",
        b0["income_tax"],
        lambda c, p: f"={I('tax_rate', c, 'IS')}*MAX({R('pretax_income', c)},0)",
    )
    bk.line(
        "IS",
        "net_income",
        "Net income",
        b0["net_income"],
        lambda c, p: f"={R('pretax_income', c)}-{R('income_tax', c)}",
        total=True,
    )
    pref_default = float(bank.get("preferred_dividends") or 0.0)
    bk.line(
        "IS",
        "preferred_dividends",
        "Preferred dividends",
        b0["preferred_dividends"],
        lambda c, p: (
            f"={I('preferred_dividends', c, 'IS')}"
            if "preferred_dividends" in drivers
            else f"={pref_default}"
        ),
    )
    bk.line(
        "IS",
        "net_income_common",
        "Net income to common",
        b0["net_income_common"],
        lambda c, p: f"={R('net_income', c)}-{R('preferred_dividends', c)}",
        total=True,
    )
    shares = bool(base.get("diluted_shares"))
    if shares:
        bk.line(
            "IS",
            "eps_diluted",
            "Diluted EPS ($)",
            b0["eps_diluted"],
            lambda c, p: (
                f"=IF({bk.ref('diluted_shares', c, 'IS')}=0,0,"
                f"{R('net_income_common', c)}/{bk.ref('diluted_shares', c, 'IS')})"
            ),
            PER_SHARE,
            total=True,
        )
        bk.line(
            "IS",
            "dps",
            "Dividends per share ($)",
            b0.get("dps"),
            lambda c, p: (
                f"=IF({bk.ref('diluted_shares', c, 'IS')}=0,0,"
                f"{bk.ref('common_dividends', c, 'IS')}/{bk.ref('diluted_shares', c, 'IS')})"
            ),
            PER_SHARE,
        )

    # ---------------------------------------------------------------- Capital, shares and returns
    R = ref("Capital")
    bk.section("Capital", "Payout")
    nic = lambda c: f"MAX({bk.ref('net_income_common', c, 'Capital')},0)"  # noqa: E731
    bk.line(
        "Capital",
        "common_dividends",
        "Common dividends",
        b0["common_dividends"],
        lambda c, p: f"={I('dividend_pct', c, 'Capital')}*{nic(c)}",
    )
    bk.line(
        "Capital",
        "buybacks_wanted",
        "Buybacks at the payout driver",
        None,
        lambda c, p: f"={I('buyback_pct', c, 'Capital')}*{nic(c)}",
    )
    if has_cap:
        bk.section("Capital", "Regulatory capital")
        bk.line(
            "Capital",
            "rwa",
            "Risk-weighted assets (move with assets)",
            b0.get("rwa"),
            lambda c, p: (
                f"=IF({bk.ref('assets_pre', p, 'Capital')}=0,{R('rwa', p)},"
                f"{R('rwa', p)}*{bk.ref('assets_pre', c, 'Capital')}/{bk.ref('assets_pre', p, 'Capital')})"
            ),
        )
        bk.line(
            "Capital",
            "buyback_capacity",
            "Buybacks the CET1 target allows",
            None,
            lambda c, p: (
                f"=MAX({R('cet1_capital', p)}+{bk.ref('net_income_common', c, 'Capital')}-"
                f"{R('common_dividends', c)}-{I('cet1_target', c, 'Capital')}*{R('rwa', c)},0)"
            ),
        )
        bk.line(
            "Capital",
            "buybacks",
            "Buybacks",
            b0["buybacks"],
            lambda c, p: f"=MIN({R('buybacks_wanted', c)},{R('buyback_capacity', c)})",
            total=True,
        )
        bk.line(
            "Capital",
            "cet1_capital",
            "CET1 capital",
            b0.get("cet1_capital"),
            lambda c, p: (
                f"={R('cet1_capital', p)}+{bk.ref('net_income_common', c, 'Capital')}-"
                f"{R('common_dividends', c)}-{R('buybacks', c)}"
            ),
        )
        bk.line(
            "Capital",
            "cet1_ratio",
            "CET1 ratio",
            b0.get("cet1_ratio"),
            lambda c, p: f"=IF({R('rwa', c)}=0,0,{R('cet1_capital', c)}/{R('rwa', c)})",
            PCT,
            total=True,
        )
    else:
        bk.line(
            "Capital",
            "buybacks",
            "Buybacks",
            b0["buybacks"],
            lambda c, p: f"={R('buybacks_wanted', c)}",
            total=True,
        )
    if shares:
        bk.section("Capital", "Shares (millions)")
        bk.line(
            "Capital",
            "shares_issued",
            "+ Issued (dilution)",
            None,
            lambda c, p: f"={R('shares', p)}*{I('dilution_pct', c, 'Capital')}",
        )
        bk.line(
            "Capital",
            "shares_repurchased",
            "- Repurchased (buybacks / price)",
            None,
            lambda c, p: (
                f"=IF({I('buyback_price', c, 'Capital')}>0,"
                f"{R('buybacks', c)}/{I('buyback_price', c, 'Capital')},0)"
            ),
        )
        bk.line(
            "Capital",
            "shares",
            "Closing shares",
            b0["diluted_shares"],
            lambda c, p: f"={R('shares', p)}+{R('shares_issued', c)}-{R('shares_repurchased', c)}",
            total=True,
        )
        bk.line(
            "Capital",
            "diluted_shares",
            "Diluted shares (average)",
            b0["diluted_shares"],
            lambda c, p: f"=({R('shares', p)}+{R('shares', c)})/2",
        )
    bk.section("Capital", "Returns and ratios")

    def avg(key: str, c: str, p: str) -> str:
        return f"(({bk.ref(key, p, 'Capital')}+{bk.ref(key, c, 'Capital')})/2)"

    def at(key: str, c: str) -> str:
        return bk.ref(key, c, "Capital")

    ratio = [
        (
            "nim",
            "Net interest margin",
            lambda c, p: f"={at('net_interest_income', c)}/{avg('earning_assets', c, p)}",
        ),
    ]
    if mode:
        ratio.append(
            (
                "asset_yield",
                "Yield on earning assets",
                lambda c, p: f"={at('interest_income', c)}/{avg('earning_assets', c, p)}",
            )
        )
        if bm.loan_split(base):
            ratio.append(
                (
                    "loan_yield",
                    "Yield on loans",
                    lambda c, p: f"={at('loan_interest_income', c)}/{avg('loans', c, p)}",
                )
            )
        if mode == "deposits":
            ratio += [
                (
                    "deposit_cost",
                    "Cost of interest-bearing deposits",
                    lambda c, p: f"={at('deposit_interest_expense', c)}/{avg('ib_deposits', c, p)}",
                ),
                (
                    "funding_cost",
                    "Cost of borrowings and other funding",
                    lambda c, p: (
                        f"=({at('interest_expense', c)}-{at('deposit_interest_expense', c)})/"
                        f"{at('wholesale_funding', c)}"
                    ),
                ),
            ]
        else:
            ratio.append(
                (
                    "cost_of_funds",
                    "Cost of funds (deposits and borrowings)",
                    lambda c, p: (
                        f"={at('interest_expense', c)}/({avg('deposits', c, p)}+{at('wholesale_funding', c)})"
                    ),
                )
            )
    ratio += [
        (
            "efficiency_ratio",
            "Efficiency ratio",
            lambda c, p: f"={bk.ref('noninterest_expense', c, 'Capital')}/{bk.ref('revenue', c, 'Capital')}",
        ),
        (
            "credit_cost",
            "Provision % average loans",
            lambda c, p: f"={bk.ref('provision', c, 'Capital')}/{avg('loans_gross', c, p)}",
        ),
        (
            "roe",
            "ROE (common)",
            lambda c, p: f"={bk.ref('net_income_common', c, 'Capital')}/{avg('common_equity', c, p)}",
        ),
        (
            "rotce",
            "ROTCE",
            lambda c, p: (
                f"={bk.ref('net_income_common', c, 'Capital')}/{avg('tangible_common_equity', c, p)}"
            ),
        ),
    ]
    rr = st.get("ratios") or {}
    for key, label, f in ratio:
        bk.line("Capital", f"ratio:{key}", label, (rr.get(key) or [None])[0], f, PCT)
    if shares:
        bk.line(
            "Capital",
            "bvps",
            "Book value per share ($)",
            (rr.get("bvps") or [None])[0],
            lambda c, p: f"={bk.ref('common_equity', c, 'Capital')}/{R('shares', c)}",
            PER_SHARE,
        )
        bk.line(
            "Capital",
            "tbvps",
            "Tangible book value per share ($)",
            (rr.get("tbvps") or [None])[0],
            lambda c, p: f"={bk.ref('tangible_common_equity', c, 'Capital')}/{R('shares', c)}",
            PER_SHARE,
            total=True,
        )
    bk.finish()
    for name in SHEETS:
        ws = wb[name]
        ws.sheet_view.showGridLines = False
    note_row = bk.next_row["BS"] + 1
    wb["BS"].cell(
        row=note_row, column=1, value=(st.get("schedules") or {}).get("earning_assets_note") or ""
    ).font = Font(italic=True, color="64748B")
    cap_row = bk.next_row["Capital"] + 1
    wb["Capital"].cell(
        row=cap_row, column=1, value=(st.get("schedules") or {}).get("capital_note") or ""
    ).font = Font(italic=True, color="64748B")
    wb._bank_book = bk  # type: ignore[attr-defined]  # the valuation sheet references these rows
    return True


def add_bank_valuation(wb: Workbook, forecast: dict[str, Any], valuation: dict[str, Any]) -> bool:
    """A Bank valuation sheet with live formulas: justified P/TBV = (ROTCE - g) / (cost of equity - g) on
    first-year ROTCE (net income to common / opening tangible common equity, as the app), the target
    multiple, tangible book per share in the twelve months after the target date, dividends to it, and the
    price target. Needs ``add_bank_model`` first."""
    bk: Book | None = getattr(wb, "_bank_book", None)
    if bk is None or "tbvps" not in bk.rows:
        return False
    base = (forecast.get("schedules") or {}).get("base") or {}
    pt = valuation.get("price_target") or {}
    wacc = valuation.get("wacc_build") or {}

    def num(v: Any) -> float | None:
        v = v.get("value") if isinstance(v, dict) else v
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    ke = num(wacc.get("cost_of_equity"))
    g = num(wacc.get("terminal_growth"))
    vd = _d(pt.get("valuation_date")) or date.today()
    td = _d(pt.get("target_date")) or vd + timedelta(days=365)
    n = len(base.get("periods") or [])
    w_target = ntm_weights(base.get("fy_end"), n, td)
    w_now = ntm_weights(base.get("fy_end"), n, vd)
    ws = wb.create_sheet(VALUATION_SHEET)
    ws["A1"] = "Bank valuation: P/TBV against ROTCE (live formulas)"
    ws["A1"].font = Font(bold=True, size=14, color="0E1A2B")
    ws["A2"] = (
        "Blue = input. A bank is valued on tangible book and its return, at the cost of equity (not a WACC): "
        "no enterprise value and no DCF."
    )
    ws["A2"].font = Font(italic=True, color="64748B")
    ws.column_dimensions["A"].width = 62
    ws.column_dimensions["B"].width = 16
    first_col = bk.cols[0]

    def at(key: str, col: str) -> str:
        sheet, row = bk.rows[key]
        return f"{sheet}!{col}{row}"

    def sumproduct(key: str, weights_row: int) -> str:
        sheet, row = bk.rows[key]
        return (
            f"SUMPRODUCT({sheet}!{bk.cols[0]}{row}:{bk.cols[-1]}{row},"
            f"{bk.cols[0]}{weights_row}:{bk.cols[-1]}{weights_row})"
        )

    price = num(wacc.get("share_price"))
    rows: list[tuple[str, Any, str, bool]] = [
        ("Cost of equity (Stage 5)", ke, PCT, True),
        ("Terminal growth g (Stage 5)", g, PCT, True),
        (
            f"ROTCE: {base.get('periods', ['FY1'])[0]} net income to common / opening tangible equity",
            f"={at('net_income_common', first_col)}/{at('tangible_common_equity', 'B')}",
            PCT,
            False,
        ),
        (
            "Justified P/TBV = (ROTCE - g) / (cost of equity - g)",
            '=IF(B4<=B5,"n/a",(B6-B5)/(B4-B5))',
            "0.00x",
            False,
        ),
        (
            "Target multiple (Stage 5; blank = justified)",
            num(pt.get("multiple")) if pt.get("method") == "p_tbv" else None,
            "0.00x",
            True,
        ),
        ("Multiple used", "=IF(ISNUMBER(B8),B8,B7)", "0.00x", False),
        (
            "Tangible book per share, 12 months from the target date ($)",
            "=" + sumproduct("tbvps", 16),
            PER_SHARE,
            False,
        ),
        (
            "Dividends per share to the target date ($)",
            "=" + sumproduct("dps", 17) if "dps" in bk.rows else 0.0,
            PER_SHARE,
            False,
        ),
        ("Price target ($)", "=B9*B10+B11", PER_SHARE, False),
        ("Share price (Stage 5)", price, PER_SHARE, True),
        ("Upside / (downside)", "=B12/B13-1" if price else None, PCT, False),
    ]
    for i, (label, value, fmt, is_input) in enumerate(rows):
        r = 4 + i
        ws.cell(row=r, column=1, value=label).font = BOLD if not is_input else Font()
        c = ws.cell(row=r, column=2, value=value)
        c.number_format = fmt
        if is_input:
            c.font = INPUT
    ws.cell(row=16, column=1, value="Weights: forecast years in the 12 months from the target date")
    ws.cell(row=17, column=1, value="Weights: forecast years from the valuation date (dividends)")
    for j, col in enumerate(bk.cols):
        ws[f"{col}15"] = bk.periods[j]
        ws[f"{col}15"].font = BOLD
        a = ws[f"{col}16"]
        a.value, a.font, a.number_format = round(w_target[j], 6), INPUT, "0.000"
        b = ws[f"{col}17"]
        b.value, b.font, b.number_format = round(w_now[j], 6), INPUT, "0.000"
    ws.cell(
        row=19,
        column=1,
        value=(
            f"The app's target ({pt.get('label') or 'primary method'}): "
            + (f"${pt['target']:,.2f}" if isinstance(pt.get("target"), (int, float)) else "not set")
            + ". The two agree when the multiple and the drivers match."
        ),
    ).font = Font(italic=True, color="64748B")
    ws.sheet_view.showGridLines = False
    return True
