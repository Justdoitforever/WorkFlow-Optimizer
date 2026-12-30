"""Bank forecast template: a bank's income statement, balance sheet and capital, projected from its own
filings (Stage 3) with the drivers of the Stage 2 bank driver tree (earning assets x net interest margin,
fee income, credit losses, efficiency).

Chosen when the run's industry module asks for it (``industry_library.json`` ``forecast_template: "bank"``)
and the company reports the lines it needs (see ``REQUIRED``); otherwise the general three-statement model
(``erw.engine.model3``) is used. ``erw.engine.forecast`` dispatches on ``base["template"] == "bank"``.

Money in $ millions, shares in millions, per-share values in $. Order in each forecast year (the Excel
export, ``erw.export.bank_sheets``, writes the same formulas in the same order):

1. Balance sheet volumes: gross loans grow at ``loan_growth``; the allowance is ``reserve_ratio`` x gross
   loans (net loans = gross - allowance); deposits grow at ``deposit_growth``; cash and investment
   securities are a share of deposits; other earning assets, other assets and other liabilities grow at
   ``other_growth``; long-term borrowings at ``lt_debt_growth``; goodwill, intangibles and preferred stock are
   held flat.
2. Net interest income, built as banks and their analysts build it (the spread build): interest income =
   ``asset_yield`` x average earning assets (cash + securities + net loans + other earning assets), split
   into ``loan_yield`` x average net loans + ``other_yield`` x the other earning assets when the filing
   reports interest on loans (loans earn more than cash and securities, so loan growth adds its own
   spread); interest expense = ``deposit_cost`` x average interest-bearing deposits (deposits less the
   ``nib_share`` that pays nothing) + ``funding_cost`` x wholesale funding (average long-term and
   short-term borrowings; the year's short-term borrowings in that average are its funding need before
   this year's retained earnings, which keeps the model free of circular references). Which build runs
   depends on what the filing reports (``spread_of``): without interest on deposits, one
   ``cost_of_funds`` on deposits and borrowings; without interest income and expense, ``nim`` x average
   earning assets. NIM is otherwise an output. Fee income: each of the company's own noninterest income
   lines grows at its ``fee:<line>`` rate (or the total at ``fee_growth``). Revenue = NII + fees.
3. Noninterest expense = ``efficiency_ratio`` x revenue; pre-provision profit (PPNR) = revenue - expense.
4. Provision = net charge-offs (``nco_rate`` x average gross loans) + the change in the allowance; without
   a reported allowance, ``credit_cost`` x average loans.
5. Tax (``tax_rate`` on positive pre-tax income), net income, preferred dividends ($M), net income to
   common, EPS on average diluted shares.
6. Capital: common dividends and buybacks as % of net income to common. With the CET1 ratio and
   risk-weighted assets supplied (``schedules.bank_capital``; never guessed: XBRL does not carry them),
   RWA moves with total assets and buybacks are cut to what keeps CET1 at ``cet1_target``.
7. Common equity rolls forward (+ net income to common - dividends - buybacks). Short-term borrowings fund
   whatever assets the deposits, long-term debt, other liabilities and equity do not; funding beyond the
   assets is shown as excess liquidity (earning nothing in the margin). Nothing is circular.

Checks per year: the balance sheet balances; common equity rolls forward.
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any

from erw.engine import calibration, driver_tree, latest, model3

TEMPLATE = "bank"
MODEL = "bank-v1"
FEE_PREFIX = model3.FEE_PREFIX
TERMINAL_GROWTH = 0.03
TOLERANCE = 0.5  # $M

# the lines the template cannot run without (history keys), with the analyst-facing name
REQUIRED = {
    "net_interest_income": "net interest income",
    "noninterest_income": "noninterest income (fees)",
    "noninterest_expense": "noninterest expense",
    "loans": "loans",
    "deposits": "deposits",
    "equity": "total equity",
    "net_income": "net income",
}
CHECKS = {
    "balance_sheet_balances": "Balance sheet balances",
    "equity_roll_forward": "Common equity rolls forward",
}
IS_LINES = [
    "interest_income",
    "interest_expense",
    "net_interest_income",
    "fee_income",
    "revenue",
    "noninterest_expense",
    "ppnr",
    "provision",
    "pretax_income",
    "income_tax",
    "net_income",
    "preferred_dividends",
    "net_income_common",
    "diluted_shares",
    "eps_diluted",
    "dps",
]
BS_LINES = [
    "cash",
    "securities",
    "loans_gross",
    "allowance",
    "loans",
    "other_earning_assets",
    "earning_assets",
    "goodwill",
    "intangibles",
    "other_assets",
    "excess_liquidity",
    "total_assets",
    "deposits",
    "short_term_borrowings",
    "long_term_borrowings",
    "other_liabilities",
    "total_liabilities",
    "preferred_stock",
    "common_equity",
    "equity",
    "liabilities_and_equity",
    "tangible_common_equity",
]
CAPITAL_LINES = ["common_dividends", "buybacks", "buyback_capacity", "rwa", "cet1_capital", "cet1_ratio"]
RATIO_LINES = [
    "nim",
    "asset_yield",
    "loan_yield",
    "other_yield",
    "deposit_cost",
    "funding_cost",
    "cost_of_funds",
    "nib_share",
    "efficiency_ratio",
    "credit_cost",
    "nco_rate",
    "reserve_ratio",
    "loan_to_deposit",
    "roe",
    "rotce",
    "roa",
    "bvps",
    "tbvps",
    "payout_ratio",
    "cet1_ratio",
]
LABELS = {
    "interest_income": "Interest income",
    "interest_expense": "Interest expense",
    "asset_yield": "Yield on earning assets",
    "loan_yield": "Yield on loans",
    "other_yield": "Yield on cash, securities and other earning assets",
    "deposit_cost": "Cost of interest-bearing deposits",
    "funding_cost": "Cost of borrowings and other funding",
    "cost_of_funds": "Cost of funds (deposits and borrowings)",
    "nib_share": "Noninterest-bearing % deposits",
    "net_interest_income": "Net interest income",
    "fee_income": "Noninterest (fee) income",
    "revenue": "Total net revenue",
    "noninterest_expense": "Noninterest expense",
    "ppnr": "Pre-provision net revenue",
    "provision": "Provision for credit losses",
    "pretax_income": "Pre-tax income",
    "income_tax": "Income tax",
    "net_income": "Net income",
    "preferred_dividends": "Preferred dividends",
    "net_income_common": "Net income to common",
    "diluted_shares": "Diluted shares (average)",
    "eps_diluted": "Diluted EPS",
    "dps": "Dividends per share",
    "cash": "Cash and deposits at banks",
    "securities": "Investment securities",
    "loans_gross": "Loans (gross)",
    "allowance": "Allowance for loan losses",
    "loans": "Loans, net",
    "other_earning_assets": "Other earning assets (resale agreements, trading)",
    "earning_assets": "Earning assets",
    "goodwill": "Goodwill",
    "intangibles": "Other intangibles",
    "other_assets": "Other assets",
    "excess_liquidity": "Excess liquidity",
    "total_assets": "Total assets",
    "deposits": "Deposits",
    "short_term_borrowings": "Short-term borrowings (funding plug)",
    "long_term_borrowings": "Long-term borrowings",
    "other_liabilities": "Other liabilities",
    "total_liabilities": "Total liabilities",
    "preferred_stock": "Preferred stock",
    "common_equity": "Common equity",
    "equity": "Total equity",
    "liabilities_and_equity": "Liabilities and equity",
    "tangible_common_equity": "Tangible common equity",
    "common_dividends": "Common dividends",
    "buybacks": "Buybacks",
    "buyback_capacity": "Buybacks CET1 allows",
    "rwa": "Risk-weighted assets",
    "cet1_capital": "CET1 capital",
    "cet1_ratio": "CET1 ratio",
    "nim": "Net interest margin",
    "efficiency_ratio": "Efficiency ratio",
    "credit_cost": "Provision % average loans",
    "nco_rate": "Net charge-offs % average loans",
    "reserve_ratio": "Allowance % loans",
    "loan_to_deposit": "Loans / deposits",
    "roe": "ROE (common)",
    "rotce": "ROTCE",
    "roa": "ROA",
    "bvps": "Book value per share",
    "tbvps": "Tangible book value per share",
    "payout_ratio": "Payout (dividends + buybacks) % net income to common",
}
PCT_RATIOS = frozenset(
    {"nim", "efficiency_ratio", "credit_cost", "nco_rate", "reserve_ratio", "loan_to_deposit", "roe", "rotce"}
    | {"roa", "payout_ratio", "cet1_ratio"}
    | {"asset_yield", "loan_yield", "other_yield", "deposit_cost", "funding_cost", "cost_of_funds"}
    | {"nib_share"}
)


def _f(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if math.isfinite(v) else None


def _r(v: Any, n: int = 2) -> float | None:
    x = _f(v)
    return round(x, n) if x is not None else None


def is_bank(base: dict[str, Any] | None) -> bool:
    return bool(base) and base.get("template") == TEMPLATE and bool(base.get("bank"))  # type: ignore[union-attr]


# ------------------------------------------------------------------ base year from history
def fee_lines(lines: list[dict[str, Any]], t: Any, end: str) -> list[dict[str, Any]]:
    """The company's own noninterest income lines: the items just above its noninterest income subtotal on
    the Stage 3 income statement layout, used only when their base-year values add up to the subtotal
    (within 5%; the rest is kept as "other fees"). [] when they don't (the total is then the driver)."""
    inc = sorted(
        [
            ln
            for ln in lines
            if ln.get("statement") == "income" and ln.get("status", "approved") != "rejected"
        ],
        key=lambda ln: ln.get("order") or 0,
    )
    idx = next(
        (
            i
            for i, ln in enumerate(inc)
            if str(ln.get("model_key") or "") == "noninterest_income"
            or str(ln.get("line_id", "")).endswith(".noninterestincome")
        ),
        None,
    )
    total = t.flow("noninterest_income", end)
    if idx is None or not total:
        return []
    items: list[dict[str, Any]] = []
    for ln in reversed(inc[:idx]):
        if ln.get("style") not in (None, "", "item"):
            break
        v = t.flow(str(ln["line_id"]), end)
        if v is not None:
            items.append(
                {"line_id": str(ln["line_id"]), "label": str(ln.get("label") or ln["line_id"]), "value": v}
            )
    items.reverse()
    if len(items) < 2 or abs(sum(i["value"] for i in items) - total) > 0.05 * abs(total):
        return []
    return items


def _parts(t: Any, end: str) -> dict[str, float | None]:
    """One balance-sheet date (and its fiscal year's flows) on the template's lines; None = not reported."""
    s = t.stock
    loans = s("loans", end)
    allowance = s("loan_allowance", end)
    cash = s("cash", end)
    sec = s("investment_securities", end)
    other_ea = s("other_earning_assets", end)
    ea = None
    if loans is not None:
        ea = loans + (cash or 0.0) + (sec or 0.0) + (other_ea or 0.0)
    eq, pref = s("equity", end), s("preferred_stock", end)
    gw, intang = s("goodwill", end), s("intangibles", end)
    dep = s("deposits", end)
    ib, nib = s("interest_bearing_deposits", end), s("noninterest_bearing_deposits", end)
    if ib is None and nib is not None and dep is not None:
        ib = dep - nib
    if nib is None and ib is not None and dep is not None:
        nib = dep - ib
    ce = eq - (pref or 0.0) if eq is not None else None
    return {
        "loans": loans,
        "allowance": allowance,
        "loans_gross": loans + allowance if loans is not None and allowance is not None else loans,
        "cash": cash,
        "securities": sec,
        "other_earning_assets": other_ea,
        "earning_assets": ea,
        "deposits": dep,
        "ib_deposits": ib,
        "nib_deposits": nib,
        "total_assets": s("total_assets", end),
        "equity": eq,
        "preferred_stock": pref,
        "common_equity": ce,
        "tangible_common_equity": ce - (gw or 0.0) - (intang or 0.0) if ce is not None else None,
        "goodwill": gw,
        "intangibles": intang,
        "short_term_borrowings": s("short_term_borrowings", end),
        "long_term_borrowings": s("long_term_borrowings", end)
        if s("long_term_borrowings", end) is not None
        else s("debt", end),
    }


def spread_of(t: Any) -> dict[str, Any]:
    """Which net-interest-income build the base year's filing supports, and the lines that decide it.

    ``mode``: "deposits" (interest income, interest expense and interest on deposits: yield, deposit cost and
    the cost of other funding), "funding" (interest income and expense only: yield and one cost of funds) or
    "" (neither: NIM x earning assets). ``mix``: the interest-bearing / noninterest-bearing deposit split is
    reported for the base year and the year before. ``missing``: the lines a fuller build would need."""
    if len(t.fy_ends) < 2:
        return {"mode": "", "mix": False, "missing": ["a prior year to average balances over"]}
    end, prior = t.fy_ends[-1], t.fy_ends[-2]
    f = t.flow
    ii, ie, nii = f("interest_income", end), f("interest_expense", end), f("net_interest_income", end)
    missing = [n for n, v in (("interest income", ii), ("interest expense", ie)) if v is None]
    if missing:
        return {"mode": "", "mix": False, "missing": missing}
    if nii is not None and ii is not None and ie is not None and abs(ii - ie - nii) > 0.01 * abs(nii):
        return {
            "mode": "",
            "mix": False,
            "missing": [
                f"interest income ({ii:,.0f}) less interest expense ({ie:,.0f}) that equals net interest "
                f"income ({nii:,.0f})"
            ],
        }
    if f("interest_income", prior) is None or f("interest_expense", prior) is None:
        return {"mode": "", "mix": False, "missing": ["interest income and expense for the prior year"]}
    mix = all(_parts(t, e)["ib_deposits"] is not None for e in (end, prior))
    loans = all(f("loan_interest_income", e) is not None for e in (end, prior))
    if f("deposit_interest_expense", end) is None:
        return {
            "mode": "funding",
            "mix": False,
            "loans": loans,
            "missing": ["interest expense on deposits", *([] if loans else ["interest income on loans"])],
        }
    return {
        "mode": "deposits",
        "mix": mix,
        "loans": loans,
        "missing": [
            *([] if mix else ["interest-bearing and noninterest-bearing deposits"]),
            *([] if loans else ["interest income on loans"]),
        ],
    }


def spread_mode(base: dict[str, Any]) -> str:
    return str(((base.get("bank") or {}).get("spread") or {}).get("mode") or "")


def has_mix(base: dict[str, Any]) -> bool:
    return bool(((base.get("bank") or {}).get("spread") or {}).get("mix"))


def loan_split(base: dict[str, Any]) -> bool:
    """Interest on loans is reported: loans and the other earning assets carry their own yields."""
    return bool(((base.get("bank") or {}).get("spread") or {}).get("loans")) and bool(spread_mode(base))


def yield_keys(base: dict[str, Any]) -> list[str]:
    return ["loan_yield", "other_yield"] if loan_split(base) else ["asset_yield"]


def missing_lines(t: Any) -> list[str]:
    """The required lines the base year does not report (empty: the bank template can run)."""
    if not t.fy_ends:
        return list(REQUIRED.values())
    end = t.fy_ends[-1]
    out = []
    for key, name in REQUIRED.items():
        v = t.stock(key, end) if key in ("loans", "deposits", "equity") else t.flow(key, end)
        if v is None:
            out.append(name)
    return out


def bank_base(t: Any, lines: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:  # noqa: C901
    """``base["bank"]``: the base year on the template's lines, the prior year-end balances the base-year
    ratios average over, and the company's fee lines. None when a required line is missing."""
    if missing_lines(t):
        return None
    end = t.fy_ends[-1]
    prior = t.fy_ends[-2] if len(t.fy_ends) > 1 else None
    p = _parts(t, end)
    f = t.flow
    ni = f("net_income", end)
    nic = f("net_income_common", end)
    pref_div = f("preferred_dividends", end)
    if pref_div is None and ni is not None and nic is not None:
        pref_div = ni - nic
    if nic is None and ni is not None:
        nic = ni - (pref_div or 0.0)
    divs = f("dividends", end)
    common_div = divs - (pref_div or 0.0) if divs is not None and pref_div and divs >= pref_div else divs
    total_assets = p["total_assets"]
    known_assets = sum(
        v or 0.0
        for v in (
            p["cash"],
            p["securities"],
            p["loans"],
            p["other_earning_assets"],
            p["goodwill"],
            p["intangibles"],
        )
    )
    eq = p["equity"] or 0.0
    funding = (
        (p["deposits"] or 0.0) + (p["short_term_borrowings"] or 0.0) + (p["long_term_borrowings"] or 0.0)
    )
    out: dict[str, Any] = {
        **{k: _r(v) for k, v in p.items()},
        "other_assets": _r(total_assets - known_assets) if total_assets is not None else 0.0,
        "other_liabilities": _r(total_assets - eq - funding) if total_assets is not None else 0.0,
        "net_interest_income": f("net_interest_income", end),
        "interest_income": f("interest_income", end),
        "interest_expense": f("interest_expense", end),
        "deposit_interest_expense": f("deposit_interest_expense", end),
        "loan_interest_income": f("loan_interest_income", end),
        "spread": spread_of(t),
        "fee_income": f("noninterest_income", end),
        "noninterest_expense": f("noninterest_expense", end),
        "provision": f("provision_credit_losses", end),
        "pretax_income": f("pretax_income", end),
        "income_tax": f("income_tax", end),
        "net_income": ni,
        "preferred_dividends": _r(pref_div),
        "net_income_common": _r(nic),
        "common_dividends": _r(common_div),
        "buybacks": f("buybacks", end),
        "fee_lines": fee_lines(lines or [], t, end),
        "fee_growth": {
            x["line_id"]: round(x["value"] / v0 - 1, 4)
            for x in fee_lines(lines or [], t, end)
            if prior and (v0 := t.flow(x["line_id"], prior)) and v0 > 0 and x["value"] > 0
        },
        "prior": {k: _r(v) for k, v in _parts(t, prior).items()} if prior else {},
        "notes": [],
    }
    if total_assets is None:
        out["notes"].append("Total assets not reported: other assets and liabilities could not be split out.")
    if p["allowance"] is None:
        out["notes"].append(
            "No allowance for loan losses is reported: provisions use provision % average loans, and the "
            "allowance is not modelled."
        )
    if p["securities"] is None:
        out["notes"].append("Investment securities are not tagged separately: they sit in other assets.")
    sp = out["spread"]
    if sp["mode"] == "":
        out["notes"].append(
            "Net interest income is modelled as NIM x average earning assets: the filing does not give "
            + ", ".join(sp["missing"])
            + ", so the yield on earning assets and the cost of funding cannot be split out."
        )
    elif sp["mode"] == "funding":
        out["notes"].append(
            "Interest expense on deposits is not on the income statement: interest expense is modelled as "
            "one cost of funds on all deposits and borrowings."
        )
    if sp["mode"] and not sp.get("loans"):
        out["notes"].append(
            "Interest on loans is not on the income statement: one yield covers all earning assets, "
            "so loan growth earns the average yield, not a loan yield."
        )
    if sp["mode"] == "deposits" and not sp["mix"]:
        out["notes"].append(
            "The balance sheet does not split deposits into interest-bearing and noninterest-bearing: the "
            "deposit cost is on all deposits."
        )
    out["notes"].append(
        "Loans are modelled as one book: the balance sheet reports them as one total (categories are only in "
        "the notes, tagged with XBRL dimensions that SEC company facts leave out)."
    )
    if nic is not None and f("net_income_common", end) is None:
        out["notes"].append("Net income to common is not reported: net income less preferred dividends.")
    return out


def bank_rates(t: Any) -> dict[str, dict[str, Any]]:
    """Historical bank ratios per fiscal year (the same shape as ``history.base_rates``)."""
    rows: dict[str, dict[str, float]] = {}

    def put(name: str, end: str, v: float | None) -> None:
        if v is not None and math.isfinite(v):
            rows.setdefault(name, {})[f"FY{end[:4]}"] = round(v, 6)

    def ratio(a: float | None, b: float | None) -> float | None:
        return a / b if a is not None and b not in (None, 0) else None

    for i, end in enumerate(t.fy_ends):
        prior = t.fy_ends[i - 1] if i else None
        p = _parts(t, end)
        f = lambda k, end=end: t.flow(k, end)  # noqa: E731
        nii, fees, exp = f("net_interest_income"), f("noninterest_income"), f("noninterest_expense")
        rev = (nii or 0.0) + (fees or 0.0) if nii is not None and fees is not None else None
        put("efficiency_ratio", end, ratio(exp, rev))
        put("tax_rate", end, ratio(f("income_tax"), f("pretax_income")))
        dep = p["deposits"]
        put("cash_pct_deposits", end, ratio(p["cash"], dep))
        put("securities_pct_deposits", end, ratio(p["securities"], dep))
        put("reserve_ratio", end, ratio(p["allowance"], p["loans_gross"]))
        put("loan_to_deposit", end, ratio(p["loans"], dep))
        put("nib_share", end, ratio(p["nib_deposits"], dep))
        ni = f("net_income")
        nic = f("net_income_common")
        pref = f("preferred_dividends")
        if nic is None and ni is not None:
            nic = ni - (pref or 0.0) if pref is not None else None
        if pref is None and ni is not None and f("net_income_common") is not None:
            pref = ni - f("net_income_common")  # type: ignore[operator]
        if pref is not None:
            put("preferred_dividends", end, pref)
        if nic and nic > 0:
            divs, bb = f("dividends"), f("buybacks")
            if divs is not None:
                common = divs - pref if pref and divs >= pref else divs
                put("dividend_pct", end, common / nic)
            if bb is not None:
                put("buyback_pct", end, bb / nic)
        if not prior:
            continue
        q = _parts(t, prior)

        def growth(k: str, p: dict[str, Any] = p, q: dict[str, Any] = q) -> float | None:
            a, b = p[k], q[k]
            return a / b - 1 if a is not None and b else None

        for name, k in (
            ("loan_growth", "loans_gross"),
            ("deposit_growth", "deposits"),
            ("lt_debt_growth", "long_term_borrowings"),
            ("other_growth", "other_earning_assets"),
        ):
            put(name, end, growth(k))
            if name in ("loan_growth", "deposit_growth"):
                from erw.engine import history as _h

                measure = "loans" if name == "loan_growth" else "deposits"
                _h.put_organic(put, t, measure, name, end, p[k], q[k])
        fees0 = t.flow("noninterest_income", prior)
        put("fee_growth", end, fees / fees0 - 1 if fees is not None and fees0 else None)

        def avg(k: str, p: dict[str, Any] = p, q: dict[str, Any] = q) -> float | None:
            return (p[k] + q[k]) / 2 if p[k] is not None and q[k] is not None else None

        put("nim", end, ratio(nii, avg("earning_assets")))
        ii, ie, dep_ie = f("interest_income"), f("interest_expense"), f("deposit_interest_expense")
        put("asset_yield", end, ratio(ii, avg("earning_assets")))
        lii, ln, ea = f("loan_interest_income"), avg("loans"), avg("earning_assets")
        if lii is not None and ii is not None and ln and ea:
            put("loan_yield", end, ratio(lii, ln))
            put("other_yield", end, ratio(ii - lii, ea - ln))
        lt = avg("long_term_borrowings") or 0.0
        wholesale = lt + (avg("short_term_borrowings") or 0.0)
        ib_avg = avg("ib_deposits") or avg("deposits")
        if dep_ie is not None and ie is not None:
            put("deposit_cost", end, ratio(dep_ie, ib_avg))
            put("funding_cost", end, ratio(ie - dep_ie, wholesale))
        dep_avg = avg("deposits")
        if ie is not None and dep_avg is not None:
            put("cost_of_funds", end, ratio(ie, dep_avg + wholesale))
        prov = f("provision_credit_losses")
        put("credit_cost", end, ratio(prov, avg("loans_gross")))
        if prov is not None and p["allowance"] is not None and q["allowance"] is not None:
            nco = prov - (p["allowance"] - q["allowance"])
            put("nco_rate", end, ratio(nco, avg("loans_gross")))
        put("roe", end, ratio(nic, avg("common_equity")))
        put("rotce", end, ratio(nic, avg("tangible_common_equity")))
        sh0, sh1 = t.flow("diluted_shares", prior), t.flow("diluted_shares", end)
        if sh0 and sh1 and 0.5 < sh1 / sh0 < 2:
            put("share_change", end, sh1 / sh0 - 1)
    out: dict[str, dict[str, Any]] = {}
    for name, by_year in rows.items():
        vals = list(by_year.values())
        recent = vals[-3:]
        out[name] = {
            "by_year": by_year,
            "last": vals[-1],
            "avg3": round(sum(recent) / len(recent), 6),
            "min": min(vals),
            "max": max(vals),
            "years": list(by_year)[-3:],
        }
    return out


# ------------------------------------------------------------------ drivers
def credit_mode(base: dict[str, Any]) -> str:
    """ "reserve" (net charge-offs + reserve build) when the allowance is reported, else "cost"."""
    return "reserve" if _f((base.get("bank") or {}).get("allowance")) is not None else "cost"


def has_capital(capital: dict[str, Any] | None) -> bool:
    c = capital or {}
    return bool(_f(c.get("cet1_ratio")) and _f(c.get("rwa")))


def required_drivers(base: dict[str, Any], capital: dict[str, Any] | None = None) -> list[str]:
    bank = base.get("bank") or {}
    out = ["loan_growth", "deposit_growth", "cash_pct_deposits"]
    if _f(bank.get("securities")) is not None:
        out.append("securities_pct_deposits")
    out += ["other_growth", "lt_debt_growth"]
    mode = spread_mode(base)
    if mode == "deposits":
        out += [*yield_keys(base), *(["nib_share"] if has_mix(base) else []), "deposit_cost", "funding_cost"]
    elif mode == "funding":
        out += [*yield_keys(base), "cost_of_funds"]
    else:
        out.append("nim")
    fees = bank.get("fee_lines") or []
    out += [f"{FEE_PREFIX}{x['line_id']}" for x in fees] if fees else ["fee_growth"]
    out += ["efficiency_ratio"]
    out += ["nco_rate", "reserve_ratio"] if credit_mode(base) == "reserve" else ["credit_cost"]
    out += ["tax_rate", "preferred_dividends", "dividend_pct", "buyback_pct"]
    if _f(base.get("diluted_shares")):
        out += ["buyback_price", "dilution_pct"]
    if has_capital(capital):
        out.append("cet1_target")
    return out


def complete(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> bool:
    periods = base["periods"]
    need = [
        d for d in required_drivers(base) if d not in ("buyback_price", "dilution_pct", "preferred_dividends")
    ]
    return all(all(p in drivers.get(d, {}) for p in periods) for d in need)


def can_project(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> bool:
    spread = yield_keys(base)[0] if spread_mode(base) else "nim"
    return all(k in drivers for k in ("loan_growth", "deposit_growth", spread, "efficiency_ratio"))


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _path(g0: float, n: int) -> list[float]:
    return [round(g0 + (TERMINAL_GROWTH - g0) * (i + 1) / n, 4) for i in range(n)]


def _sd(rates: dict[str, Any], key: str, floor: float, cap: float) -> tuple[float, str]:
    by_year = {str(k): float(v) for k, v in ((rates.get(key) or {}).get("by_year") or {}).items()}
    sd = driver_tree.sd_growth(by_year, rates=True)
    if sd is None:
        return floor, f"+/-{floor:.2%} (too few years of history to size it)"
    v = _clip(sd[0], floor, cap)
    why = f"+/-{v:.2%}: the standard deviation of {key.replace('_', ' ')} {sd[1][0]}-{sd[1][-1]}"
    if v != sd[0]:
        why += f" ({sd[0]:.2%}, held within {floor:.2%}..{cap:.2%})"
    return v, why


# driver -> (fallback, lo, hi, history key)
DEFAULTS: dict[str, tuple[float, float, float, str]] = {
    "cash_pct_deposits": (0.10, 0.0, 1.0, "last"),
    "securities_pct_deposits": (0.25, 0.0, 1.5, "last"),
    "nim": (0.03, 0.0, 0.10, "last"),
    "asset_yield": (0.05, 0.0, 0.20, "last"),
    "loan_yield": (0.06, 0.0, 0.25, "last"),
    "other_yield": (0.04, 0.0, 0.20, "last"),
    "deposit_cost": (0.02, 0.0, 0.15, "last"),
    "funding_cost": (0.04, 0.0, 0.20, "last"),
    "cost_of_funds": (0.025, 0.0, 0.15, "last"),
    "nib_share": (0.20, 0.0, 1.0, "last"),
    "efficiency_ratio": (0.60, 0.2, 1.2, "last"),
    "nco_rate": (0.005, 0.0, 0.08, "avg3"),
    "reserve_ratio": (0.015, 0.0, 0.10, "last"),
    "credit_cost": (0.005, 0.0, 0.08, "avg3"),
    "tax_rate": (0.21, 0.0, 0.35, "avg3"),
    "dividend_pct": (0.30, 0.0, 1.0, "avg3"),
    "buyback_pct": (0.0, 0.0, 1.5, "avg3"),
}
# ratios of two flows start from the latest twelve months (erw.engine.latest). The margin, yields, funding
# costs and credit costs divide by average balances of two year ends, and the balance-sheet mix is a
# year-end picture, so those keep the last fiscal year.
LATEST_DRIVERS = frozenset({"efficiency_ratio", "tax_rate", "dividend_pct", "buyback_pct"})
WHY = {
    "cash_pct_deposits": "Cash held as a share of deposits, last year's level.",
    "securities_pct_deposits": "Securities portfolio as a share of deposits, last year's level.",
    "nim": "Net interest income / average earning assets (year-end balances), last year's run-rate.",
    "asset_yield": "Interest income / average earning assets (year-end balances), last year's level.",
    "loan_yield": "Interest and fees on loans / average net loans, last year's level.",
    "other_yield": "Other interest income / average cash, securities and other earning assets, last "
    "year's level.",
    "deposit_cost": "Interest on deposits / average interest-bearing deposits, last year's level.",
    "funding_cost": "Other interest expense / average long-term and short-term borrowings, last "
    "year's level.",
    "cost_of_funds": "Interest expense / (average deposits + average long-term and short-term "
    "borrowings), last year's level.",
    "nib_share": "Noninterest-bearing deposits / deposits, last year's mix.",
    "efficiency_ratio": "Noninterest expense / revenue, last year's run-rate.",
    "nco_rate": "Implied net charge-offs (provision - change in allowance) / average gross loans.",
    "reserve_ratio": "Allowance for loan losses / gross loans, held at last year's level.",
    "credit_cost": "Provision / average loans.",
    "dividend_pct": "Common dividends / net income to common.",
    "buyback_pct": "Buybacks / net income to common.",
}


def first_growth(rates: dict[str, Any], key: str, fallback: float = 0.04) -> tuple[float, str]:
    """(last year's growth a volume starts from, how it was set)."""
    h = rates.get(key)
    if not h:
        return fallback, f"no history: {fallback:.0%}"
    v = _clip(float(h["last"]), -0.15, 0.30)
    return v, f"last year {v:+.1%}"


def _flat(driver: str, rates: dict[str, Any]) -> tuple[float, str]:
    fallback, lo, hi, key = DEFAULTS[driver]
    hist = rates.get(driver)
    if not hist:
        return fallback, f"Default {fallback:.1%} (no history)"
    raw, method = latest.level(hist, key)
    v = _clip(raw, lo, hi)
    if v != raw:
        method += f", capped to {lo:g}..{hi:g}"
    return round(v, 5), method


def _held(
    driver: str, case_v: float, base_v: float, n: int, rates: dict[str, Any], ranges: dict[str, Any]
) -> tuple[list[float], tuple[list[int], calibration.Range | None]]:
    """A flat case value held inside the driver's range (the bank's own reported range widened by its
    largest yearly move, and the industry module's range): (values, (years held, the range))."""
    rng = calibration.case_range(
        rates.get(driver), "rate", ranges.get(driver), label=model3.spec(driver).label
    )
    vals, held = calibration.hold([case_v] * n, [base_v] * n, rng)
    return [round(x, 5) for x in vals], (held, rng)


def default_cases(
    base: dict[str, Any],
    rates: dict[str, Any],
    price: dict[str, Any] | None = None,
    capital: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Base, upside and downside drivers anchored on the bank's own history. As in the general model, the
    volumes (loans, deposits, fees) move by the spread of the bank's revenue growth; the margin, charge-offs
    and the efficiency ratio each by half their own standard deviation (four levers move together, so a
    full deviation on each would stack into an extreme case). Upside: more loans, a wider margin, lower
    losses and costs."""
    from erw.engine import forecast as fc

    periods: list[str] = base["periods"]
    n = len(periods)
    bank = base.get("bank") or {}

    loan_spread = fc.revenue_spread(rates)
    ls = float(loan_spread["value"])
    fs = ls
    # half of it on each side of the spread, 10-15bp: analysts' usual bull / bear NIM gap is 10-25bp
    nim_sd, nim_why = _sd(rates, "nim", 0.002, 0.003)
    credit_key = "nco_rate" if credit_mode(base) == "reserve" else "credit_cost"
    cr_sd, cr_why = _sd(rates, credit_key if rates.get(credit_key) else "credit_cost", 0.002, 0.02)
    eff_sd, eff_why = _sd(rates, "efficiency_ratio", 0.01, 0.06)
    nim_sd, cr_sd, eff_sd = nim_sd / 2, cr_sd / 2, eff_sd / 2
    sign = {"base": 0.0, "upside": 1.0, "downside": -1.0}
    out: list[dict[str, Any]] = []
    from erw.ingest import industry_library

    ranges = industry_library.driver_ranges(base.get("template_from"))
    loan_g0, loan_m = first_growth(rates, "loan_growth")
    dep_g0, dep_m = first_growth(rates, "deposit_growth")
    for case in ("base", "upside", "downside"):
        sg = sign[case]
        note = (
            "Base case: the bank's own history."
            if case == "base"
            else f"{case.capitalize()}: loans, deposits and fees "
            f"{driver_tree.spread_note(loan_spread, periods)}; half of each: NIM {nim_why}"
            f"{' (asset yields up and funding costs down by that much each)' if spread_mode(base) else ''}; "
            f"losses {cr_why}; efficiency {eff_why}."
        )
        loan_path = [g + driver_tree.case_shift(case, i, n, ls) for i, g in enumerate(_path(loan_g0, n))]
        for driver in required_drivers(base, capital):
            hist = rates.get(driver)
            if driver in ("loan_growth", "deposit_growth", "other_growth", "lt_debt_growth"):
                if driver == "loan_growth":
                    gg, m = loan_g0, f"Loan growth {loan_m} fading to {TERMINAL_GROWTH:.0%}"
                else:
                    gg, m = dep_g0, f"Deposit growth {dep_m} fading to {TERMINAL_GROWTH:.0%}"
                    if driver != "deposit_growth":
                        m = f"Moves with deposits ({dep_m} fading to {TERMINAL_GROWTH:.0%})"
                vals = [
                    round(g + driver_tree.case_shift(case, i, n, ls), 4) for i, g in enumerate(_path(gg, n))
                ]
                method, why = m, m + "."
            elif driver == "fee_growth" or driver.startswith(FEE_PREFIX):
                own = None
                if driver.startswith(FEE_PREFIX):
                    lid = driver.removeprefix(FEE_PREFIX)
                    gr = (bank.get("fee_growth") or {}).get(lid)
                    own = _clip(float(gr), -0.2, 0.3) if isinstance(gr, (int, float)) else None
                if own is None:
                    h = rates.get("fee_growth")
                    own = _clip(float(h["avg3"]), -0.1, 0.2) if h else 0.04
                    m = "Fee income growth, 3-yr average" if h else "No fee history: 4%"
                else:
                    m = f"This line's last growth {own:+.1%}"
                m += f", fading to {TERMINAL_GROWTH:.0%}"
                vals = [
                    round(g + driver_tree.case_shift(case, i, n, fs), 4) for i, g in enumerate(_path(own, n))
                ]
                method, why = m, f"{model3.spec(driver, base).label}: {m}."
            elif driver in ("nim", "asset_yield", "loan_yield", "other_yield"):
                v, method = _flat(driver, rates)
                # a case's rate view holds for the whole forecast
                vals, held = _held(driver, v + sg * nim_sd, v, n, rates, ranges)
                method += calibration.held_note(periods, *held)
                why = WHY[driver]
            elif driver in ("deposit_cost", "funding_cost", "cost_of_funds"):
                # the other side of the spread: a wider margin is cheaper funding as well as higher yields
                v, method = _flat(driver, rates)
                vals, held = _held(driver, max(v - sg * nim_sd, 0.0), v, n, rates, ranges)
                method += calibration.held_note(periods, *held)
                why = WHY[driver]
            elif driver in ("nco_rate", "credit_cost"):
                v, method = _flat(driver, rates)
                vals, held = _held(driver, max(v - sg * cr_sd, 0.0), v, n, rates, ranges)
                method += calibration.held_note(periods, *held)
                why = WHY[driver]
            elif driver == "efficiency_ratio":
                v, method = _flat(driver, rates)
                vals, held = _held(driver, v - sg * eff_sd, v, n, rates, ranges)
                method += calibration.held_note(periods, *held)
                why = WHY[driver]
            elif driver == "preferred_dividends":
                v = _f(bank.get("preferred_dividends")) or 0.0
                vals, method = [round(v, 2)] * n, "Last year's preferred dividends, held flat ($M)"
                why = "Preferred dividends on the preferred stock outstanding, held flat."
            elif driver == "buyback_price" and price and (_f(price.get("value")) or 0) > 0:
                p0 = float(price["value"])
                vals = fc.buyback_prices(p0, loan_path)
                when = f"{price.get('date') or 'latest'}, {price.get('source') or 'source'}"
                method = f"Share price ${p0:,.2f} ({when}) grown with the case's loan growth"
                why = "Buybacks at today's share price, rising each year with the loan book."
            elif driver in ("buyback_price", "dilution_pct"):
                v, method = fc.default_value(driver, base, rates)
                vals, why = [v] * n, fc.DEFAULT_NOTES.get(driver, "")
            elif driver == "cet1_target":
                r0 = _f((capital or {}).get("cet1_ratio")) or 0.0
                vals = [round(r0, 4)] * n
                method = f"Held at the reported CET1 ratio {r0:.1%}"
                why = (
                    "Buybacks are limited to what keeps CET1 at this ratio. Replace with management's target "
                    "or the requirement plus a buffer."
                )
            else:
                v, method = _flat(driver, rates)
                vals, why = [v] * n, WHY.get(driver, "")
            if hist and driver not in ("preferred_dividends",):
                basis = (
                    f"History {hist['min']:.2%} to {hist['max']:.2%}, 3-yr avg {hist['avg3']:.2%}, "
                    f"last {hist['last']:.2%}."
                )
            else:
                basis = ""
            out.append(
                {
                    "driver": driver,
                    "case": case,
                    "values": dict(zip(periods, vals, strict=True)),
                    "rationale": " ".join(x for x in (note, why, basis) if x),
                    "method": method,
                    "evidence_ids": [],
                    "is_outlier": False,
                    "outlier_justification": "",
                }
            )
    return out


# ------------------------------------------------------------------ projection
def _d(drivers: dict[str, dict[str, float]], key: str, period: str, default: float = 0.0) -> float:
    v = drivers.get(key, {}).get(period)
    return float(v) if isinstance(v, (int, float)) else default


def opening(base: dict[str, Any]) -> dict[str, float]:
    """The base-year balance sheet on the template's lines, balanced by construction."""
    b = base.get("bank") or {}
    g = lambda k: _f(b.get(k)) or 0.0  # noqa: E731
    y = {
        k: g(k)
        for k in (
            "cash",
            "securities",
            "loans",
            "allowance",
            "other_earning_assets",
            "goodwill",
            "intangibles",
            "other_assets",
            "deposits",
            "short_term_borrowings",
            "long_term_borrowings",
            "other_liabilities",
            "preferred_stock",
            "common_equity",
        )
    }
    y["loans_gross"] = y["loans"] + y["allowance"]
    y["excess_liquidity"] = 0.0
    ib = _f(b.get("ib_deposits"))
    y["ib_deposits"] = ib if has_mix(base) and ib is not None else y["deposits"]
    y["nib_deposits"] = y["deposits"] - y["ib_deposits"]
    _totals(y)
    return y


def _totals(y: dict[str, float]) -> None:
    y["earning_assets"] = y["cash"] + y["securities"] + y["loans"] + y["other_earning_assets"]
    y["total_assets"] = (
        y["earning_assets"] + y["goodwill"] + y["intangibles"] + y["other_assets"] + y["excess_liquidity"]
    )
    y["total_liabilities"] = (
        y["deposits"] + y["short_term_borrowings"] + y["long_term_borrowings"] + y["other_liabilities"]
    )
    y["equity"] = y["preferred_stock"] + y["common_equity"]
    y["liabilities_and_equity"] = y["total_liabilities"] + y["equity"]
    y["tangible_common_equity"] = y["common_equity"] - y["goodwill"] - y["intangibles"]


def _year(
    base: dict[str, Any],
    drivers: dict[str, dict[str, float]],
    p: str,
    prev: dict[str, float],
    capital: dict[str, Any] | None,
) -> dict[str, float]:
    d = lambda k, default=0.0: _d(drivers, k, p, default)  # noqa: E731
    bank = base.get("bank") or {}
    y: dict[str, float] = {}
    # 1. volumes
    y["loans_gross"] = prev["loans_gross"] * (1 + d("loan_growth"))
    if credit_mode(base) == "reserve":
        y["allowance"] = d("reserve_ratio") * y["loans_gross"]
    else:
        y["allowance"] = prev["allowance"] * (
            y["loans_gross"] / prev["loans_gross"] if prev["loans_gross"] else 1.0
        )
    y["loans"] = y["loans_gross"] - y["allowance"]
    y["deposits"] = prev["deposits"] * (1 + d("deposit_growth"))
    y["cash"] = d("cash_pct_deposits") * y["deposits"]
    y["securities"] = (
        d("securities_pct_deposits") * y["deposits"]
        if "securities_pct_deposits" in drivers
        else prev["securities"]
    )
    og = 1 + d("other_growth")
    y["other_earning_assets"] = prev["other_earning_assets"] * og
    y["other_assets"] = prev["other_assets"] * og
    y["other_liabilities"] = prev["other_liabilities"] * og
    y["long_term_borrowings"] = prev["long_term_borrowings"] * (1 + d("lt_debt_growth"))
    y["goodwill"], y["intangibles"] = prev["goodwill"], prev["intangibles"]
    y["preferred_stock"] = prev["preferred_stock"]
    y["earning_assets"] = y["cash"] + y["securities"] + y["loans"] + y["other_earning_assets"]
    # 2. revenue
    y["avg_earning_assets"] = (prev["earning_assets"] + y["earning_assets"]) / 2
    mode = spread_mode(base)
    if mode:
        if loan_split(base):
            y["avg_loans_net"] = (prev["loans"] + y["loans"]) / 2
            y["loan_interest_income"] = d("loan_yield") * y["avg_loans_net"]
            y["interest_income"] = y["loan_interest_income"] + d("other_yield") * (
                y["avg_earning_assets"] - y["avg_loans_net"]
            )
        else:
            y["interest_income"] = d("asset_yield") * y["avg_earning_assets"]
        # the year's short-term borrowings before its retained earnings (step 7 adds them): no circularity
        pre_assets = y["earning_assets"] + y["goodwill"] + y["intangibles"] + prev["other_assets"] * og
        pre_funding = (
            y["deposits"]
            + y["long_term_borrowings"]
            + prev["other_liabilities"] * og
            + y["preferred_stock"]
            + prev["common_equity"]
        )
        y["st_borrowings_pre"] = max(pre_assets - pre_funding, 0.0)
        y["wholesale_funding"] = (prev["long_term_borrowings"] + y["long_term_borrowings"]) / 2 + (
            prev["short_term_borrowings"] + y["st_borrowings_pre"]
        ) / 2
        y["nib_deposits"] = d("nib_share") * y["deposits"] if has_mix(base) else 0.0
        y["ib_deposits"] = y["deposits"] - y["nib_deposits"]
        if mode == "deposits":
            y["deposit_interest_expense"] = d("deposit_cost") * (prev["ib_deposits"] + y["ib_deposits"]) / 2
            y["interest_expense"] = y["deposit_interest_expense"] + d("funding_cost") * y["wholesale_funding"]
        else:
            y["interest_expense"] = d("cost_of_funds") * (
                (prev["deposits"] + y["deposits"]) / 2 + y["wholesale_funding"]
            )
        y["net_interest_income"] = y["interest_income"] - y["interest_expense"]
    else:
        y["net_interest_income"] = d("nim") * y["avg_earning_assets"]
    fees = bank.get("fee_lines") or []
    if fees and all(f"{FEE_PREFIX}{x['line_id']}" in drivers for x in fees):
        total = 0.0
        for x in fees:
            k = f"_fee:{x['line_id']}"
            y[k] = prev[k] * (1 + d(f"{FEE_PREFIX}{x['line_id']}"))
            total += y[k]
        y["fee_income"] = total
    else:
        y["fee_income"] = prev["fee_income"] * (1 + d("fee_growth"))
        for x in fees:
            k = f"_fee:{x['line_id']}"
            y[k] = prev[k] * (1 + d("fee_growth"))
    y["revenue"] = y["net_interest_income"] + y["fee_income"]
    # 3. costs
    y["noninterest_expense"] = d("efficiency_ratio") * y["revenue"]
    y["ppnr"] = y["revenue"] - y["noninterest_expense"]
    # 4. credit
    y["avg_loans"] = (prev["loans_gross"] + y["loans_gross"]) / 2
    if credit_mode(base) == "reserve":
        y["net_charge_offs"] = d("nco_rate") * y["avg_loans"]
        y["provision"] = y["net_charge_offs"] + y["allowance"] - prev["allowance"]
    else:
        y["provision"] = d("credit_cost") * y["avg_loans"]
        y["net_charge_offs"] = y["provision"] - (y["allowance"] - prev["allowance"])
    # 5. earnings
    y["pretax_income"] = y["ppnr"] - y["provision"]
    y["income_tax"] = d("tax_rate") * max(y["pretax_income"], 0.0)
    y["net_income"] = y["pretax_income"] - y["income_tax"]
    y["preferred_dividends"] = d("preferred_dividends", _f(bank.get("preferred_dividends")) or 0.0)
    y["net_income_common"] = y["net_income"] - y["preferred_dividends"]
    nic_pos = max(y["net_income_common"], 0.0)
    # 6. capital
    y["common_dividends"] = d("dividend_pct") * nic_pos
    want = d("buyback_pct") * nic_pos
    y["total_assets_pre"] = (
        y["earning_assets"] + y["goodwill"] + y["intangibles"] + y["other_assets"]
    )  # before excess liquidity
    if has_capital(capital) and "cet1_capital" in prev:
        y["rwa"] = prev["rwa"] * (
            y["total_assets_pre"] / prev["total_assets_pre"] if prev["total_assets_pre"] else 1.0
        )
        target = d("cet1_target", _f((capital or {}).get("cet1_ratio")) or 0.0)
        room = prev["cet1_capital"] + y["net_income_common"] - y["common_dividends"] - target * y["rwa"]
        y["buyback_capacity"] = max(room, 0.0)
        y["buybacks"] = min(want, y["buyback_capacity"])
        y["cet1_capital"] = (
            prev["cet1_capital"] + y["net_income_common"] - y["common_dividends"] - y["buybacks"]
        )
        y["cet1_ratio"] = y["cet1_capital"] / y["rwa"] if y["rwa"] else 0.0
        y["capital_bound"] = 1.0 if y["buybacks"] < want - TOLERANCE else 0.0
    else:
        y["buybacks"] = want
    y["common_equity"] = (
        prev["common_equity"] + y["net_income_common"] - y["common_dividends"] - y["buybacks"]
    )
    # 7. funding
    funding = (
        y["deposits"]
        + y["long_term_borrowings"]
        + y["other_liabilities"]
        + y["preferred_stock"]
        + y["common_equity"]
    )
    gap = y["total_assets_pre"] - funding
    y["short_term_borrowings"] = max(gap, 0.0)
    y["excess_liquidity"] = max(-gap, 0.0)
    _totals(y)
    # shares
    if "shares" in prev:
        price = d("buyback_price")
        y["shares_issued"] = prev["shares"] * d("dilution_pct")
        y["shares_repurchased"] = y["buybacks"] / price if price > 0 else 0.0
        y["shares"] = prev["shares"] + y["shares_issued"] - y["shares_repurchased"]
        y["diluted_shares"] = (prev["shares"] + y["shares"]) / 2
        y["eps_diluted"] = y["net_income_common"] / y["diluted_shares"] if y["diluted_shares"] else 0.0
        y["dps"] = y["common_dividends"] / y["diluted_shares"] if y["diluted_shares"] else 0.0
    return y


def _ratios(y: dict[str, float], prev: dict[str, float]) -> dict[str, float | None]:
    def div(a: float | None, b: float | None) -> float | None:
        return a / b if a is not None and b else None

    def avg(k: str) -> float | None:
        a, b = prev.get(k), y.get(k)
        return (a + b) / 2 if a is not None and b is not None else None

    lt, st = avg("long_term_borrowings"), avg("short_term_borrowings")
    wholesale = y.get("wholesale_funding")  # the forecast's own base (see ``_year``)
    if wholesale is None and (lt is not None or st is not None):
        wholesale = (lt or 0.0) + (st or 0.0)
    shares = y.get("shares")
    nic = y.get("net_income_common")
    return {
        "nim": div(y.get("net_interest_income"), avg("earning_assets")),
        "asset_yield": div(y.get("interest_income"), avg("earning_assets")),
        "loan_yield": div(y.get("loan_interest_income"), avg("loans")),
        "other_yield": div(
            y["interest_income"] - y["loan_interest_income"]
            if y.get("interest_income") is not None and y.get("loan_interest_income") is not None
            else None,
            (avg("earning_assets") or 0.0) - (avg("loans") or 0.0) or None,
        ),
        "deposit_cost": div(y.get("deposit_interest_expense"), avg("ib_deposits") or avg("deposits")),
        "funding_cost": div(
            (y["interest_expense"] - y["deposit_interest_expense"])
            if y.get("interest_expense") is not None and y.get("deposit_interest_expense") is not None
            else None,
            wholesale,
        ),
        "cost_of_funds": div(
            y.get("interest_expense"), (avg("deposits") or 0.0) + wholesale if wholesale is not None else None
        ),
        "nib_share": div(y.get("nib_deposits"), y.get("deposits")),
        "efficiency_ratio": div(y.get("noninterest_expense"), y.get("revenue")),
        "credit_cost": div(y.get("provision"), avg("loans_gross")),
        "nco_rate": div(y.get("net_charge_offs"), avg("loans_gross")),
        "reserve_ratio": div(y.get("allowance"), y.get("loans_gross")),
        "loan_to_deposit": div(y.get("loans"), y.get("deposits")),
        "roe": div(nic, avg("common_equity")),
        "rotce": div(nic, avg("tangible_common_equity")),
        "roa": div(y.get("net_income"), avg("total_assets")),
        "bvps": div(y.get("common_equity"), shares),
        "tbvps": div(y.get("tangible_common_equity"), shares),
        "payout_ratio": div(
            (y.get("common_dividends") or 0.0) + (y.get("buybacks") or 0.0), nic if nic and nic > 0 else None
        ),
        "cet1_ratio": y.get("cet1_ratio"),
    }


def base_column(base: dict[str, Any], capital: dict[str, Any] | None = None) -> dict[str, Any]:
    """The reported base year on the template's lines (None where the history has no figure)."""
    b = base.get("bank") or {}
    col: dict[str, Any] = dict(opening(base))
    nii, fees = _f(b.get("net_interest_income")), _f(b.get("fee_income"))
    exp, prov = _f(b.get("noninterest_expense")), _f(b.get("provision"))
    rev = nii + fees if nii is not None and fees is not None else None
    col.update(
        interest_income=_f(b.get("interest_income")),
        interest_expense=_f(b.get("interest_expense")),
        deposit_interest_expense=_f(b.get("deposit_interest_expense")),
        loan_interest_income=_f(b.get("loan_interest_income")),
        net_interest_income=nii,
        fee_income=fees,
        revenue=rev,
        noninterest_expense=exp,
        ppnr=rev - exp if rev is not None and exp is not None else None,
        provision=prov,
        pretax_income=_f(b.get("pretax_income")),
        income_tax=_f(b.get("income_tax")),
        net_income=_f(b.get("net_income")),
        preferred_dividends=_f(b.get("preferred_dividends")),
        net_income_common=_f(b.get("net_income_common")),
        common_dividends=_f(b.get("common_dividends")),
        buybacks=_f(b.get("buybacks")),
        diluted_shares=_f(base.get("diluted_shares")),
        eps_diluted=_f(base.get("eps_diluted")),
        shares=_f(base.get("diluted_shares")),
    )
    if b.get("allowance") is None:
        col["allowance"] = None
        col["loans_gross"] = col["loans"]
    if col["common_dividends"] is not None and col["diluted_shares"]:
        col["dps"] = col["common_dividends"] / col["diluted_shares"]
    if has_capital(capital):
        col["rwa"] = _f((capital or {}).get("rwa"))
        col["cet1_ratio"] = _f((capital or {}).get("cet1_ratio"))
        col["cet1_capital"] = col["cet1_ratio"] * col["rwa"]  # type: ignore[operator]
    return col


def opening_year(base: dict[str, Any], capital: dict[str, Any] | None = None) -> dict[str, float]:
    """The base year as the first forecast year's "previous year": opening balances, fees and shares."""
    bank = base.get("bank") or {}
    prev: dict[str, float] = dict(opening(base))
    prev["fee_income"] = _f(bank.get("fee_income")) or 0.0
    for x in bank.get("fee_lines") or []:
        prev[f"_fee:{x['line_id']}"] = float(x["value"])
    prev["total_assets_pre"] = prev["total_assets"]
    shares0 = _f(base.get("diluted_shares"))
    if shares0:
        prev["shares"] = shares0
    if capital and has_capital(capital):
        prev["rwa"] = float(capital["rwa"])
        prev["cet1_capital"] = float(capital["cet1_ratio"]) * float(capital["rwa"])
    return prev


project_year = _year  # one forecast year from the year before it (erw.engine.bank_year sets drivers with it)


def project(
    base: dict[str, Any], drivers: dict[str, dict[str, float]], settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    """One case. ``settings["capital"]``: {cet1_ratio, rwa, source} (``schedules.bank_capital``)."""
    capital = (settings or {}).get("capital") or {}
    periods: list[str] = list(base["periods"])
    bank = base.get("bank") or {}
    prev = opening_year(base, capital)
    shares0 = _f(base.get("diluted_shares"))
    open_bs = dict(prev)
    b0 = base_column(base, capital)
    prior = bank.get("prior") or {}
    base_prev = {k: float(v) for k, v in prior.items() if _f(v) is not None}
    years: list[dict[str, float]] = []
    first: dict[str, Any] = {**b0, "net_charge_offs": None}
    ratios: list[dict[str, float | None]] = [_ratios(first, base_prev)]
    for p in periods:
        y = _year(base, drivers, p, prev, capital)
        years.append(y)
        ratios.append(_ratios(y, prev))
        prev = y
    cols = [base.get("label", "Base"), *periods]

    def row(key: str) -> list[float | None]:
        return [_r(b0.get(key)), *[_r(y.get(key)) for y in years]]

    inc = {k: row(k) for k in IS_LINES}
    if not shares0:
        for k in ("diluted_shares", "eps_diluted", "dps"):
            inc[k] = [inc[k][0], *[None] * len(periods)]
    bs = {k: row(k) for k in BS_LINES}
    if credit_mode(base) == "cost":
        bs["allowance"] = [None] * len(cols)
        bs["loans_gross"] = bs["loans"]
    ratio_rows = {k: [_r(r.get(k), 6) for r in ratios] for k in RATIO_LINES}
    capital_rows = {k: row(k) for k in CAPITAL_LINES}
    capital_rows["cet1_ratio"] = (
        [_r(b0.get("cet1_ratio"), 6), *[_r(y.get("cet1_ratio"), 6) for y in years]]
        if has_capital(capital)
        else [None] * len(cols)
    )
    if not has_capital(capital):
        for k in ("buyback_capacity", "rwa", "cet1_capital"):
            capital_rows[k] = [None] * len(cols)
        ratio_rows["cet1_ratio"] = [None] * len(cols)
    fee_out = [
        {
            "line_id": x["line_id"],
            "label": x.get("label") or x["line_id"],
            "values": [_r(float(x["value"])), *[_r(y[f"_fee:{x['line_id']}"]) for y in years]],
        }
        for x in bank.get("fee_lines") or []
    ]
    bound = [p for p, y in zip(periods, years, strict=True) if y.get("capital_bound")]
    capital_note = (
        f"CET1 {float(capital['cet1_ratio']):.1%} on risk-weighted assets of ${float(capital['rwa']):,.0f}M "
        f"({capital.get('source') or 'your input'}); RWA moves with total assets."
        + (f" Buybacks cut to hold the CET1 target in {', '.join(bound)}." if bound else "")
        if has_capital(capital)
        else "CET1 and risk-weighted assets are not available (SEC XBRL does not carry them): add them from "
        "the 10-K's regulatory capital note or the earnings release to model CET1 and limit buybacks to a "
        "target. Until then payouts follow the dividend and buyback drivers unconstrained."
    )
    checks = year_checks(open_bs, years)
    return {
        "periods": cols,
        "units": "$ millions; shares in millions; per share in $; ratios as decimals",
        "income_statement": inc,
        "balance_sheet": bs,
        "cash_flow": {},
        "capital": capital_rows,
        "ratios": ratio_rows,
        "fees": fee_out,
        "unlevered_fcf": [None] * len(cols),
        "schedules": {
            "credit": {
                "avg_loans": [None, *[_r(y["avg_loans"]) for y in years]],
                "net_charge_offs": [None, *[_r(y["net_charge_offs"]) for y in years]],
                "reserve_build": [None, *[_r(y["provision"] - y["net_charge_offs"]) for y in years]],
                "mode": credit_mode(base),
            },
            "capital_note": capital_note,
            "capital_bound": bound,
            "earning_assets_note": "Earning assets = cash and deposits at banks + investment securities "
            "+ net loans + other earning assets (resale agreements, securities borrowed, trading assets) "
            "where the company tags them; year-end balances averaged, so the margin differs from "
            "the bank's own "
            "average-balance NIM.",
            "notes": list(bank.get("notes") or []),
        },
        "checks": checks,
        "valuation": {
            "cash": None,
            "debt": None,
            "net_debt": None,
            "diluted_shares": _r(shares0),
            "tangible_book": _r(open_bs["tangible_common_equity"]),
            "common_equity": _r(open_bs["common_equity"]),
        },
        "model": MODEL,
        "template": TEMPLATE,
    }


def year_checks(open_bs: dict[str, float], years: list[dict[str, float]]) -> dict[str, list[bool]]:
    out: dict[str, list[bool]] = {k: [] for k in CHECKS}
    prev = open_bs
    for y in years:
        out["balance_sheet_balances"].append(abs(y["total_assets"] - y["liabilities_and_equity"]) < TOLERANCE)
        out["equity_roll_forward"].append(
            abs(
                prev["common_equity"]
                + y["net_income_common"]
                - y["common_dividends"]
                - y["buybacks"]
                - y["common_equity"]
            )
            < TOLERANCE
        )
        prev = y
    return out


# ------------------------------------------------------------------ cases and sliders
def scale_growth(drivers: dict[str, dict[str, float]], k: float) -> dict[str, dict[str, float]]:
    d = copy.deepcopy(drivers)
    for key in d:
        if key in ("loan_growth", "deposit_growth", "fee_growth") or key.startswith(FEE_PREFIX):
            d[key] = {p: v * k for p, v in d[key].items()}
    return d


def shift_margin(drivers: dict[str, dict[str, float]], dm: float) -> dict[str, dict[str, float]]:
    """A bank's operating margin moves through the efficiency ratio (lower ratio = higher margin)."""
    d = copy.deepcopy(drivers)
    if "efficiency_ratio" in d:
        d["efficiency_ratio"] = {p: v - dm for p, v in d["efficiency_ratio"].items()}
    return d


def history_lines(base: dict[str, Any], rates: dict[str, Any]) -> dict[str, Any]:
    """Historical NIM, efficiency, credit and return ratios by fiscal year, for the page and the report."""
    return {
        k: (rates.get(k) or {}).get("by_year") or {}
        for k in (
            "nim",
            "asset_yield",
            "loan_yield",
            "other_yield",
            "deposit_cost",
            "funding_cost",
            "cost_of_funds",
            "nib_share",
            "efficiency_ratio",
            "credit_cost",
            "nco_rate",
            "roe",
            "rotce",
            "loan_growth",
            "deposit_growth",
        )
    }


# ------------------------------------------------------------------ capital inputs from the analyst
_CET1_RE = re.compile(r"\bcet\s?1\b[^0-9%\n]{0,40}?(\d{1,2}(?:\.\d+)?)\s*%", re.I)
_RWA_RE = re.compile(
    r"\b(?:rwa|risk[- ]weighted assets)\b[^0-9$\n]{0,30}\$?\s*(\d[\d,]*(?:\.\d+)?)\s*"
    r"(trillion|tn|billion|bn|million|mm|m)?\b",
    re.I,
)
_SCALE = {"trillion": 1e6, "tn": 1e6, "billion": 1e3, "bn": 1e3, "million": 1.0, "mm": 1.0, "m": 1.0}


def parse_capital(text: str) -> dict[str, Any] | None:
    """CET1 ratio and risk-weighted assets ($M) from one Add-inputs entry ("CET1 15.0%, RWA $1.85 trillion,
    10-K 2025 p.104"). Both must be there: a ratio without RWA cannot be turned into dollars of capital."""
    c, r = _CET1_RE.search(text or ""), _RWA_RE.search(text or "")
    if not c or not r:
        return None
    ratio = float(c.group(1)) / 100
    unit = (r.group(2) or "m").lower()
    rwa = float(r.group(1).replace(",", "")) * _SCALE.get(unit, 1.0)
    if not (0.02 < ratio < 0.5) or rwa <= 0:
        return None
    return {
        "cet1_ratio": round(ratio, 5),
        "rwa": round(rwa, 2),
        "source": f"your input: {text.strip()[:160]}",
    }
