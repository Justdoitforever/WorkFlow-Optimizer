"""What a price target, and today's share price, need the company to deliver.

The target is turned into the value drivers of :mod:`erw.engine.expectations` and a forecast period, beside
the same for the current share price. The drivers come from the report's own estimates first (sales and
operating margin by year, tied to the filed figures), then from the filed history; the cost of capital is
the Stage 5 one. Two questions are answered, each with everything else held:

* how many years the drivers have to last for value to reach the price (the implied forecast period);
* what constant sales growth a fixed period needs.

Neither has a unique answer, so ``held`` says what was fixed and every driver carries its origin.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from erw.engine import expectations as ex
from erw.services.target_decoder import estimates as es
from erw.services.target_decoder.company import CompanyData, YearRow
from erw.services.target_decoder.labels import (
    ASSUMED,
    FILINGS,
    IMPLIED,
    MARKET,
    MODEL,
    STATED,
    YOURS,
    fig,
    show,
)

FIXED_YEARS = 10  # the fixed period for "growth needed" (the middle of the book's 5 to 15 years)
HISTORY_YEARS = 5  # the window for investment rates and tax
INFLATION = 0.02  # long-run inflation assumed in the continuing value; the user can change it
INFLATION_SHARE = 0.5  # the part of inflation passed on (partial inflation)
BOOK_RANGE = (5, 15)  # where the book says market-implied forecast periods of US stocks cluster


def _num(ov: dict[str, Any], key: str) -> float | None:
    v = ov.get(key)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _cagr(first: float | None, last: float | None, years: int) -> float | None:
    if not first or not last or first <= 0 or last <= 0 or years <= 0:
        return None
    return float((last / first) ** (1 / years) - 1)


def history_stats(years: list[YearRow]) -> dict[str, Any]:
    """Base rates from the company's own filed history."""
    growth = [(y.label, y.growth) for y in years if y.growth is not None]
    margins = [(y.label, y.margin) for y in years if y.margin is not None]
    out: dict[str, Any] = {
        "years": len(years),
        "first": years[0].label if years else "",
        "last": years[-1].label if years else "",
    }
    if growth:
        out["growth_max"] = max(growth, key=lambda t: t[1] or 0.0)
        out["growth_min"] = min(growth, key=lambda t: t[1] or 0.0)
    if margins:
        out["margin_max"] = max(margins, key=lambda t: t[1] or 0.0)
        out["margin_min"] = min(margins, key=lambda t: t[1] or 0.0)
    for n in (3, 5):
        if len(years) > n:
            out[f"cagr_{n}"] = _cagr(years[-1 - n].revenue, years[-1].revenue, n)
    return out


def investment_rates(years: list[YearRow]) -> dict[str, Any]:
    """Fixed-capital and working-capital investment per dollar of added sales over the last few filed
    years, and the cash tax rate. A rate that cannot be measured is None with the reason."""
    out: dict[str, Any] = {"fixed": None, "wc": None, "tax": None, "notes": [], "window": "", "yearly": []}
    win = years[-(HISTORY_YEARS + 1) :]
    if len(win) < 2:
        out["notes"].append(
            "Fewer than two filed years: investment per dollar of added sales cannot be measured."
        )
        return out
    first, last = win[0], win[-1]
    out["window"] = f"{win[1].label} to {last.label}"
    added = (last.revenue or 0.0) - (first.revenue or 0.0)
    if added <= 0:
        out["notes"].append(
            f"Sales did not grow from {first.label} to {last.label}, so investment per dollar of added sales "
            "cannot be measured from the history."
        )
    else:
        flows = win[1:]
        if all(y.capex is not None and y.da is not None for y in flows):
            split = all(y.amortization is not None for y in flows)
            dep = sum((y.da or 0.0) - ((y.amortization or 0.0) if split else 0.0) for y in flows)
            out["fixed"] = (sum(y.capex or 0.0 for y in flows) - dep) / added
            out["fixed_how"] = (
                "capital spending less depreciation"
                + (" (amortisation of acquired intangibles taken out of D&A)" if split else "")
                + f", divided by the sales added, {out['window']}"
            )
            if not split:
                out["notes"].append(
                    "Depreciation could not be separated from amortisation of acquired intangibles in the "
                    "filings, so the fixed-capital rate may be understated."
                )
        else:
            out["notes"].append(
                "Capital spending or depreciation is missing in a filed year: no fixed-capital rate."
            )
        if first.nwc is not None and last.nwc is not None:
            out["wc"] = (last.nwc - first.nwc) / added
            out["wc_how"] = (
                "change in receivables plus inventory less payables, divided by the sales added, "
                f"{out['window']}"
            )
        else:
            out["notes"].append("Working capital is missing in a filed year: no working-capital rate.")
        for prev, cur in zip(win, win[1:], strict=False):
            d = (cur.revenue or 0.0) - (prev.revenue or 0.0)
            if (
                d > 0
                and cur.capex is not None
                and cur.da is not None
                and cur.nwc is not None
                and prev.nwc is not None
            ):
                dep = cur.da - (cur.amortization or 0.0)
                out["yearly"].append((cur.label, (cur.capex - dep + cur.nwc - prev.nwc) / d))
    tax_years = win[1:][-3:]
    paid = [(y.taxes_paid, y.adjusted_operating_income) for y in tax_years]
    if paid and all(p is not None and e and e > 0 for p, e in paid):
        out["tax"] = sum(float(p or 0.0) for p, _ in paid) / sum(float(e or 0.0) for _, e in paid)
        out["tax_how"] = (
            f"income taxes paid divided by operating profit, {tax_years[0].label} to {tax_years[-1].label}"
        )
        out["tax_origin"] = FILINGS
    else:
        book = [(y.income_tax, y.pretax_income) for y in tax_years]
        if book and all(t is not None and p and p > 0 for t, p in book):
            out["tax"] = sum(float(t or 0.0) for t, _ in book) / sum(float(p or 0.0) for _, p in book)
            out["tax_how"] = (
                f"income tax expense divided by pre-tax income, {tax_years[0].label} to "
                f"{tax_years[-1].label} "
                "(the book rate: taxes paid are not in the filings read)"
            )
            out["tax_origin"] = FILINGS
        else:
            out["notes"].append(
                "Neither taxes paid nor a usable tax expense is in the filed years: no cash tax rate."
            )
    if out["tax"] is not None and not 0.0 <= out["tax"] <= 0.6:
        out["notes"].append(
            f"The measured cash tax rate ({out['tax']:.0%}) is outside 0 to 60% and is not used."
        )
        out["tax"] = None
    return out


def report_paths(values: list[dict[str, Any]], co: CompanyData) -> dict[str, Any]:
    """Sales growth and operating margin by year from the report's own estimates, tied to the filed base
    year. The report's margin is moved by the gap between the margin it prints for a filed year and the
    filed one, so stock compensation and other costs a broker leaves out stay in."""
    out: dict[str, Any] = {"growth": [], "margin": [], "notes": [], "years": [], "gap": None}
    last = co.last
    if last is None or not last.revenue:
        return out
    base_fy = int(last.label[2:])
    rev = es.series(values, "revenue")
    prev, fy = last.revenue, base_fy + 1
    printed = rev.get(base_fy)
    if printed is not None and abs(float(printed["value"]) / last.revenue - 1) > 0.02:
        out["notes"].append(
            f"The report's {last.label} sales ({float(printed['value']):,.0f}) differ from the filed "
            f"{last.revenue:,.0f}; growth is measured from the filed figure."
        )
    while fy in rev and rev[fy].get("role") == "own":
        v = float(rev[fy]["value"])
        if v <= 0 or not 0.3 <= v / prev <= 3:
            break
        out["growth"].append(
            {
                "year": f"FY{fy}",
                "value": v / prev - 1,
                "sales": v,
                "page": rev[fy].get("page"),
                "quote": str(rev[fy].get("quote") or ""),
            }
        )
        prev, fy = v, fy + 1
    ebit = es.series(values, "operating_income")
    filed = {int(y.label[2:]): y for y in co.years}
    gap_year = next(
        (
            y
            for y in sorted(ebit, reverse=True)
            if y in filed and y in rev and filed[y].margin is not None and ebit[y].get("role") == "actual"
        ),
        None,
    )
    if gap_year is not None:
        theirs = float(ebit[gap_year]["value"]) / float(rev[gap_year]["value"])
        ours = float(filed[gap_year].margin or 0.0)
        out["gap"] = {
            "year": f"FY{gap_year}",
            "report": theirs,
            "filed": ours,
            "gap": theirs - ours,
            "basis": str(ebit[gap_year].get("basis") or ""),
            "page": ebit[gap_year].get("page"),
        }
        for g in out["growth"]:
            y = int(g["year"][2:])
            if y in ebit and ebit[y].get("role") == "own":
                m = float(ebit[y]["value"]) / g["sales"]
                out["margin"].append(
                    {
                        "year": g["year"],
                        "value": m - (theirs - ours),
                        "printed": m,
                        "page": ebit[y].get("page"),
                        "quote": str(ebit[y].get("quote") or ""),
                    }
                )
            else:
                break
    elif any(y > base_fy for y in ebit):
        out["notes"].append(
            "The report prints operating profit estimates but no figure for a filed year, so they cannot be "
            "tied to the filed margin; the filed margin is used instead."
        )
    return out


def build_drivers(doc: dict[str, Any], co: CompanyData, ov: dict[str, Any]) -> dict[str, Any]:
    """The value drivers and where each came from; ``drivers`` is None with ``missing`` when one is not
    available."""
    values = [v for v in doc.get("values") or [] if isinstance(v, dict)]
    figs: list[dict[str, Any]] = []
    missing: list[dict[str, str]] = []
    notes: list[str] = []
    last = co.last
    out: dict[str, Any] = {"drivers": None, "figures": figs, "missing": missing, "notes": notes, "paths": {}}
    if last is None or not last.revenue or last.margin is None:
        missing.append(
            {"key": "", "label": "Filed history", "why": "No filed sales and operating profit were read."}
        )
        return out
    stats = history_stats(co.years)
    rates = investment_rates(co.years)
    notes += rates["notes"]
    paths = report_paths(values, co)
    notes += paths["notes"]
    out["paths"], out["history"], out["rates"] = paths, stats, rates

    figs.append(fig(f"Sales, {last.label}", last.revenue, "usd_m", FILINGS, co.history_source, key="sales0"))
    figs.append(
        fig(
            f"Operating margin, {last.label} (before amortisation of acquired intangibles)",
            last.margin,
            "pct",
            FILINGS,
            co.history_source,
            key="base_margin",
        )
    )

    g_typed = _num(ov, "growth")
    if g_typed is not None:
        growth: tuple[float, ...] = (g_typed,)
        figs.append(fig("Sales growth, every year", g_typed, "pct", YOURS, key="growth"))
    elif paths["growth"]:
        growth = tuple(g["value"] for g in paths["growth"])
        for g in paths["growth"]:
            figs.append(
                fig(
                    f"Sales growth, {g['year']}",
                    g["value"],
                    "pct",
                    STATED,
                    "the report's sales estimate against the year before",
                    g["page"],
                    g["quote"],
                )
            )
        figs.append(
            fig(
                f"Sales growth after {paths['growth'][-1]['year']}",
                growth[-1],
                "pct",
                ASSUMED,
                "held at the last year the report estimates",
                key="growth",
            )
        )
    else:
        g = stats.get("cagr_3") or (stats.get("growth_max") or (None, None))[1]
        if stats.get("cagr_3") is None:
            g = last.growth
        if g is None:
            missing.append(
                {
                    "key": "growth",
                    "label": "Sales growth",
                    "why": "The report prints no sales estimates and the filed history is too short.",
                }
            )
            growth = ()
        else:
            growth = (float(g),)
            figs.append(
                fig(
                    "Sales growth, every year",
                    float(g),
                    "pct",
                    FILINGS,
                    "the last three filed years' growth (the report prints no sales estimates)",
                    key="growth",
                )
            )
    m_typed = _num(ov, "margin")
    if m_typed is not None:
        margin: tuple[float, ...] = (m_typed,)
        figs.append(fig("Operating margin, every year", m_typed, "pct", YOURS, key="margin"))
    elif paths["margin"]:
        margin = tuple(m["value"] for m in paths["margin"])
        gap = paths["gap"]
        for m in paths["margin"]:
            figs.append(
                fig(
                    f"Operating margin, {m['year']}",
                    m["value"],
                    "pct",
                    IMPLIED,
                    f"the report's {m['printed']:.1%} less {gap['gap']:+.1%}: the gap between the margin it "
                    f"prints for {gap['year']} ({gap['report']:.1%}) and the filed one ({gap['filed']:.1%})",
                    m["page"],
                    m["quote"],
                )
            )
        figs.append(
            fig(
                f"Operating margin after {paths['margin'][-1]['year']}",
                margin[-1],
                "pct",
                ASSUMED,
                "held at the last year the report estimates",
                key="margin",
            )
        )
    else:
        margin = (float(last.margin),)
        figs.append(
            fig(
                "Operating margin, every year",
                float(last.margin),
                "pct",
                FILINGS,
                f"the filed {last.label} margin, held (no report margin could be tied to the filings)",
                key="margin",
            )
        )

    def rate(key: str, label: str, measured: float | None, how: str, why: str) -> float | None:
        typed = _num(ov, key)
        if typed is not None:
            figs.append(fig(label, typed, "pct", YOURS, key=key))
            return typed
        if measured is None:
            missing.append({"key": key, "label": label, "why": why})
            return None
        figs.append(fig(label, measured, "pct", FILINGS, how, key=key))
        return measured

    tax = rate(
        "cash_tax",
        "Cash tax rate",
        rates["tax"],
        rates.get("tax_how", ""),
        "The cash tax rate could not be measured from the filings.",
    )
    fixed = rate(
        "fixed_rate",
        "Fixed-capital investment per $ of added sales",
        rates["fixed"],
        rates.get("fixed_how", ""),
        "Fixed-capital investment per dollar of added sales could not be measured.",
    )
    wc = rate(
        "wc_rate",
        "Working-capital investment per $ of added sales",
        rates["wc"],
        rates.get("wc_how", ""),
        "Working-capital investment per dollar of added sales could not be measured.",
    )

    k_typed = _num(ov, "cost_of_capital")
    if k_typed is not None:
        k: float | None = k_typed
        figs.append(fig("Cost of capital", k_typed, "pct", YOURS, key="cost_of_capital"))
    elif co.rates_ok:
        k = co.rates["wacc"]
        r = co.rates
        src = (
            f"Stage 5 build: cost of equity {r['cost_of_equity']:.2%} × {r['equity_weight']:.0%} + after-tax "
            f"cost of debt {r['after_tax_cost_of_debt']:.2%} × {r['debt_weight']:.0%}"
        )
        figs.append(
            fig(
                "Cost of capital (WACC)",
                k,
                "pct",
                MODEL if co.run_id and co.valuation else MARKET,
                src,
                key="cost_of_capital",
            )
        )
    else:
        k = None
        missing.append(
            {
                "key": "cost_of_capital",
                "label": "Cost of capital",
                "why": "The cost of capital could not be built (see the sources that failed).",
            }
        )

    method = str(ov.get("cv_method") or "partial_inflation")
    if method not in ex.CONTINUING_METHODS:
        method = "partial_inflation"
    infl = _num(ov, "inflation")
    share = _num(ov, "inflation_share")
    cont = ex.Continuing(
        method,
        INFLATION if infl is None else infl,
        INFLATION_SHARE if share is None else share,
        _num(ov, "decline") or 0.0,
    )
    figs.append(
        fig(
            "Continuing value",
            ex.CONTINUING_LABEL[method],
            "text",
            YOURS if ov.get("cv_method") else ASSUMED,
            "the method the book recommends for most companies" if not ov.get("cv_method") else "",
            key="cv_method",
        )
    )
    if method in ("inflation", "partial_inflation"):
        figs.append(
            fig(
                "Long-run inflation",
                cont.inflation,
                "pct",
                YOURS if infl is not None else ASSUMED,
                "" if infl is not None else "an assumption: change it if you hold another view",
                key="inflation",
            )
        )
    if method == "partial_inflation":
        figs.append(
            fig(
                "Share of inflation passed on in prices",
                cont.share,
                "pct",
                YOURS if share is not None else ASSUMED,
                key="inflation_share",
            )
        )
    figs.append(
        fig(
            "Growth of profit after the forecast period",
            cont.rate,
            "pct",
            IMPLIED,
            "follows from the continuing-value method",
        )
    )

    shares = _num(ov, "shares") or co.shares
    net = co.bridge
    if not shares:
        missing.append(
            {
                "key": "shares",
                "label": "Diluted shares",
                "why": "The share count was not read from the filings.",
            }
        )
    else:
        figs.append(
            fig(
                "Diluted shares",
                shares,
                "m",
                YOURS if _num(ov, "shares") else FILINGS,
                co.bridge_source,
                key="shares",
            )
        )
    if not net:
        missing.append(
            {
                "key": "net_cash",
                "label": "Cash and debt",
                "why": "Cash and debt were not read from the filings.",
            }
        )
        nonop, debt = 0.0, 0.0
    else:
        nonop = net["cash"] + net["investments"] + max(net["other"], 0.0)
        debt = net["debt"] + net["leases"] + net["minorities"] + max(-net["other"], 0.0)
        typed_nc = _num(ov, "net_cash")
        if typed_nc is not None:
            nonop, debt = max(typed_nc, 0.0), max(-typed_nc, 0.0)
            figs.append(fig("Net cash (debt if negative)", typed_nc, "usd_m", YOURS, key="net_cash"))
        else:
            figs.append(
                fig("Cash and investments (non-operating assets)", nonop, "usd_m", FILINGS, co.bridge_source)
            )
            figs.append(fig("Debt and other claims", debt, "usd_m", FILINGS, co.bridge_source))
    if missing or k is None or tax is None or fixed is None or wc is None or not growth:
        return out
    out["drivers"] = ex.Drivers(
        sales0=float(last.revenue),
        growth=growth,
        margin=margin,
        cash_tax=tax,
        fixed_rate=fixed,
        wc_rate=wc,
        cost_of_capital=k,
        base_margin=float(last.margin),
        continuing=cont,
        nonoperating=nonop,
        debt=debt,
        shares=shares,
    )
    return out


def read_price(d: ex.Drivers, per_share: float, fixed_years: int) -> dict[str, Any]:
    """The expectations in one price: the forecast period with the drivers held, and the growth and the
    margin a fixed period needs."""
    assert d.shares
    total = per_share * d.shares
    period = ex.implied_period(d, total)
    growth = ex.solve_driver(d, "growth", total, fixed_years)
    margin = ex.solve_driver(d, "margin", total, fixed_years)
    return {
        "per_share": per_share,
        "equity_value": total,
        "period": ex.as_dict(period),
        "growth": ex.as_dict(growth),
        "margin": ex.as_dict(margin),
        "no_growth_per_share": period.no_growth / d.shares,
        "max_per_share": period.at_max / d.shares,
    }


def _sens(d: ex.Drivers, per_share: float, fixed_years: int) -> list[dict[str, Any]]:
    out = []
    for step in (-0.01, 0.0, 0.01):
        k = d.cost_of_capital + step
        dd = replace(d, cost_of_capital=k)
        assert d.shares
        p = ex.implied_period(dd, per_share * d.shares)
        g = ex.solve_driver(dd, "growth", per_share * d.shares, fixed_years)
        out.append(
            {
                "cost_of_capital": k,
                "step": step,
                "period": p.years,
                "period_status": p.status,
                "growth": g.value,
                "growth_status": g.status,
            }
        )
    return out


def model_view(co: CompanyData) -> dict[str, Any] | None:
    """The user's own base case, where a run has a forecast: growth and margin by year, and its target."""
    if not co.forecast:
        return None
    from erw.engine import valuation as val
    from erw.services import scorecard as sc

    try:
        path = val.case_paths(co.forecast).get("base")
    except Exception:  # noqa: BLE001 - a forecast in an unreadable shape gives no comparison, not an error
        path = None
    if path is None or not path.revenue:
        return None
    margins = [e / r if r else None for e, r in zip(path.ebit, path.revenue, strict=True)]
    n = len(path.revenue)
    out: dict[str, Any] = {
        "periods": list(path.periods),
        "growth": [round(g, 4) for g in path.growth],
        "margin": [round(m, 4) if m is not None else None for m in margins],
        "cagr": _cagr(path.base_revenue, path.revenue[-1], n),
        "target": sc.price_target(co.valuation) if co.valuation else None,
        "target_label": sc.price_target_label(co.valuation) if co.valuation else "",
    }
    return out


def expectations(
    doc: dict[str, Any], co: CompanyData, ov: dict[str, Any], target: float | None, horizon_months: float
) -> dict[str, Any]:
    """The whole second layer. ``applies`` is False for a financial company (the enterprise method does not
    describe it) and when a driver or the cost of capital is missing."""
    out: dict[str, Any] = {"applies": False, "reason": "", "figures": [], "missing": [], "notes": []}
    if not co.enterprise_ok:
        out["reason"] = co.enterprise_reason
        return out
    built = build_drivers(doc, co, ov)
    out.update(
        figures=built["figures"],
        missing=built["missing"],
        notes=built["notes"],
        history=built.get("history"),
        rates=built.get("rates"),
        paths=built.get("paths"),
    )
    d: ex.Drivers | None = built["drivers"]
    if d is None:
        out["reason"] = "A value driver is missing: " + "; ".join(m["why"] for m in built["missing"])
        return out
    fixed_years = int(_num(ov, "fixed_years") or FIXED_YEARS)
    fixed_years = max(1, min(ex.MAX_YEARS, fixed_years))
    out["fixed_years"] = fixed_years
    price = _num(ov, "share_price") or co.price
    out["price_fig"] = fig(
        "Share price",
        price,
        "usd",
        YOURS if _num(ov, "share_price") else MARKET,
        f"{co.price_source}" + (f" ({co.price_date})" if co.price_date else ""),
        key="share_price",
    )
    try:
        threshold = ex.threshold_margin(d)
        out["threshold_margin"] = threshold
        out["schedule"] = [ex.as_dict(y) for y in ex.schedule(d, ex.MAX_YEARS)]
    except ValueError as exc:
        out["reason"] = f"The value cannot be worked out: {exc}."
        return out
    out["applies"] = True
    out["drivers"] = ex.as_dict(d)
    out["held"] = (
        "Held for the forecast period: sales growth and operating margin (the report's own estimates, then "
        "their last year), cash tax rate, investment per dollar of added sales and the cost of capital. "
        "Held for the growth needed: the same margin, tax, investment and cost of capital over "
        f"{fixed_years} "
        "years, with one constant growth rate solved."
    )
    if price:
        out["at_price"] = read_price(d, price, fixed_years)
        out["sensitivity_price"] = _sens(d, price, fixed_years)
    else:
        out["missing"].append(
            {
                "key": "share_price",
                "label": "Share price",
                "why": "No share price could be read"
                + (f" ({co.price_source})" if co.price_source else "")
                + ", so what today's price implies is not shown.",
            }
        )
    if target is not None:
        ke = co.rates.get("cost_of_equity") if co.rates_ok else None
        ke = _num(ov, "cost_of_equity") or ke or d.cost_of_capital
        today = target / (1 + ke) ** (horizon_months / 12)
        out["target_today"] = fig(
            "The target in today's money",
            today,
            "usd",
            IMPLIED,
            f"the printed target discounted {horizon_months:g} months at the cost of equity ({ke:.2%}): the "
            "price today that grows into the target at the return shareholders require",
        )
        out["cost_of_equity"], out["horizon_months"] = ke, horizon_months
        out["at_target"] = read_price(d, today, fixed_years)
        out["sensitivity_target"] = _sens(d, today, fixed_years)
    # the turbo trigger: the driver whose plausible range moves value most
    stats, rates = built["history"], built["rates"]
    ranges: dict[str, tuple[float, float]] = {}
    if stats.get("growth_min") and stats.get("growth_max"):
        ranges["growth"] = (stats["growth_min"][1], stats["growth_max"][1])
    if stats.get("margin_min") and stats.get("margin_max"):
        ranges["margin"] = (stats["margin_min"][1], stats["margin_max"][1])
    yearly = [v for _, v in rates.get("yearly") or []]
    if len(yearly) >= 2:
        ranges["investment"] = (min(yearly), max(yearly))
    at_price = out.get("at_price") or {}
    years = (at_price.get("period") or {}).get("whole_years") or fixed_years
    years = max(1, min(ex.MAX_YEARS, int(years)))
    trig = ex.triggers(d, years, ranges)
    assert d.shares
    out["triggers"] = [
        {
            "driver": t.driver,
            "label": ex.TRIGGER_LABEL[t.driver],
            "low": t.low,
            "high": t.high,
            "low_per_share": t.low_value / d.shares,
            "high_per_share": t.high_value / d.shares,
            "spread_per_share": t.spread / d.shares,
        }
        for t in trig
    ]
    out["trigger_years"] = years
    out["trigger_basis"] = "the lowest and highest year in the filed history"
    if trig and target is not None and "target_today" in out:
        turbo = trig[0].driver
        s = ex.solve_driver(d, turbo, float(out["target_today"]["value"]) * d.shares, years)
        out["turbo"] = {"driver": turbo, "label": ex.TRIGGER_LABEL[turbo], "years": years, **ex.as_dict(s)}
    out["model"] = model_view(co)
    return out


def flags(
    a: dict[str, Any], e: dict[str, Any], co: CompanyData, rec_wacc: float | None
) -> list[dict[str, str]]:
    """Observations with their evidence. No verdict on the stock: each line says what the target needs and
    what the record shows."""
    out: list[dict[str, str]] = []

    def add(kind: str, text: str, evidence: str = "") -> None:
        out.append({"kind": kind, "text": text, "evidence": evidence})

    target = a["target"]["value"]
    if a["reproduced"] is False:
        add(
            "arithmetic",
            f"The stated method gives ${a['value']:,.2f}, not the printed ${target:,.2f} "
            f"({a['diff_pct']:+.1%}).",
            "Rebuilt from the report's own multiple and estimates.",
        )
    for i in a["implied"]:
        if a["kind"] == "unknown":
            continue
        if i.get("key") == "implied_estimate":
            add(
                "arithmetic",
                f"The report does not print the estimate its multiple is applied to. The target "
                f"needs: {i['label']} = {show(i['value'], i['unit'])}.",
                "Solved from the printed target and the stated multiple; an implied figure, not the "
                "analyst's.",
            )
        elif any(c["multiple"]["value"] is None for c in a["components"]):
            add(
                "arithmetic",
                f"The target is reproduced only with a multiple the report does not state in a "
                f"readable sentence: {i['value']:.1f}x ({i['label'].replace(' the target needs', '')}).",
                "Solved from the printed target; an implied figure, not the analyst's.",
            )
    if a["weights_origin"] == ASSUMED:
        add(
            "arithmetic",
            "The report blends methods without stating the weights; equal weights were used.",
            "",
        )
    dcf = a.get("dcf") or {}
    if dcf.get("implied_growth"):
        ig = dcf["implied_growth"]
        add(
            "arithmetic",
            f"The DCF reaches the target only if free cash flow grows {ig['value']:.1%} a year "
            f"after the years the report prints ({dcf.get('printed_years', '')}).",
            "Solved with the report's stated discount rate and terminal growth.",
        )
    if rec_wacc is not None and co.rates_ok and abs(rec_wacc - co.rates["wacc"]) >= 0.01:
        add(
            "discount",
            f"The report discounts at {rec_wacc:.1%}; the Stage 5 sources give {co.rates['wacc']:.1%}.",
            "A higher rate lowers a DCF value, so the same target needs more cash flow.",
        )
    if not e.get("applies"):
        return out
    price = (e.get("price_fig") or {}).get("value")
    if target is not None and price:
        up = target / price - 1
        size = f"{abs(up):.0%}" if abs(up) >= 0.1 else f"{abs(up):.1%}"
        add(
            "price",
            f"The target is {size} {'above' if up >= 0 else 'below'} the share price of ${price:,.2f}.",
            str((e.get("price_fig") or {}).get("source") or ""),
        )
    ap, at = e.get("at_price"), e.get("at_target")
    fy = e.get("fixed_years")

    def years_text(r: dict[str, Any]) -> str:
        p = r["period"]
        if p["status"] == "ok":
            return _years(p["years"])
        if p["status"] == "below_no_growth":
            return "no years at all (it is below the value of last year's profit simply continuing)"
        if p["status"] == "beyond_max":
            return f"more than {p['max_years']} years"
        return "no forecast period"

    if at and ap:
        add(
            "period",
            f"The target implies {years_text(at)} of returns above the cost of capital, against "
            f"{years_text(ap)} at today's price.",
            "Forecast period solved with the report's growth and margin estimates held.",
        )
    elif at:
        add("period", f"The target implies {years_text(at)} of returns above the cost of capital.", "")
    for name, r in (("target", at), ("share price", ap)):
        if not r:
            continue
        p = r["period"]
        if p["status"] == "ok" and not BOOK_RANGE[0] <= p["years"] <= BOOK_RANGE[1]:
            side = "longer" if p["years"] > BOOK_RANGE[1] else "shorter"
            add(
                "period",
                f"The forecast period in the {name} ({_years(p['years'])}) is {side} than the "
                f"{BOOK_RANGE[0]} to {BOOK_RANGE[1]} years where most US stocks sit.",
                "Expectations Investing, chapters 2 and 5.",
            )
    stats = e.get("history") or {}
    if at and at["growth"]["status"] == "ok":
        g = at["growth"]["value"]
        bits = []
        if stats.get("growth_max"):
            bits.append(f"best filed year {stats['growth_max'][1]:.1%} ({stats['growth_max'][0]})")
        if stats.get("cagr_5") is not None:
            bits.append(f"five-year average {stats['cagr_5']:.1%}")
        elif stats.get("cagr_3") is not None:
            bits.append(f"three-year average {stats['cagr_3']:.1%}")
        text = f"The target needs sales growth of {g:.1%} a year for {fy} years with margins held."
        if stats.get("growth_max") and g > stats["growth_max"][1]:
            text = (
                f"The target needs sales growth of {g:.1%} a year for {fy} years, above any year in the "
                "filed history."
            )
        add("growth", text, "Filed history: " + ", ".join(bits) + "." if bits else "")
        paths = (e.get("paths") or {}).get("growth") or []
        if paths:
            own = sum(x["value"] for x in paths) / len(paths)
            if g > own + 0.01:
                add(
                    "growth",
                    f"That is above the report's own estimates, which average {own:.1%} a year for "
                    f"{paths[0]['year']} to {paths[-1]['year']}.",
                    "The report's sales estimates.",
                )
    elif at and at["growth"]["status"] == "no_solution":
        add(
            "growth",
            f"No sales growth between -50% and +100% a year supports the target over {fy} years "
            "with margins held.",
            "",
        )
    margins = (e.get("paths") or {}).get("margin") or []
    if margins and stats.get("margin_max"):
        top = max(margins, key=lambda m: m["value"])
        if top["value"] > stats["margin_max"][1] + 0.002:
            add(
                "margin",
                f"The report's {top['year']} operating margin ({top['value']:.1%} on the filed basis) "
                f"is above any year in the filed history (highest {stats['margin_max'][1]:.1%} in "
                f"{stats['margin_max'][0]}).",
                "Report estimate tied to the filed margin.",
            )
    if at and at["margin"]["status"] == "ok" and stats.get("margin_max"):
        m = at["margin"]["value"]
        if m > stats["margin_max"][1] + 0.002:
            add(
                "margin",
                f"With the report's growth held, the target needs an operating margin of {m:.1%} for "
                f"{fy} years, above any year in the filed history (highest {stats['margin_max'][1]:.1%}).",
                "",
            )
    th, d = e.get("threshold_margin"), e.get("drivers") or {}
    if th is not None and d.get("margin"):
        m1 = d["margin"][0]
        if m1 < th:
            add(
                "threshold",
                f"The expected margin ({m1:.1%}) is under the threshold margin ({th:.1%}): at these "
                "figures more sales lower value.",
                "The margin at which growth adds nothing.",
            )
    trig = e.get("triggers") or []
    if trig:
        t = trig[0]
        add(
            "trigger",
            f"{t['label']} is the driver whose past range moves value most: ${t['low_per_share']:,.0f} "
            f"to ${t['high_per_share']:,.0f} a share.",
            f"{e.get('trigger_basis', '')}, over {e.get('trigger_years')} years.",
        )
    sens = e.get("sensitivity_target") or []
    if len(sens) == 3 and all(s["period"] is not None for s in sens):
        add(
            "discount",
            f"One point on the cost of capital moves the period the target implies from "
            f"{_years(sens[0]['period'])} (at {sens[0]['cost_of_capital']:.1%}) to "
            f"{_years(sens[2]['period'])} "
            f"(at {sens[2]['cost_of_capital']:.1%}).",
            "",
        )
    model = e.get("model")
    if model and model.get("cagr") is not None and at and at["growth"]["status"] == "ok":
        add(
            "model",
            f"Your base case grows sales {model['cagr']:.1%} a year over {model['periods'][0]} to "
            f"{model['periods'][-1]}; the target needs {at['growth']['value']:.1%} a year for {fy} years.",
            "Your approved Stage 4 forecast.",
        )
    if model and model.get("target") and target:
        add(
            "model",
            f"Your own Stage 5 target is ${model['target']:,.2f} "
            f"({model.get('target_label') or 'your method'}); "
            f"this report's is ${target:,.2f}.",
            "",
        )
    return out


def _years(n: float) -> str:
    """ "6.5 years", "1.0 year", "under a year": one decimal, as the tables show it."""
    if n < 0.95:
        return "under a year"
    r = round(n, 1)
    return "1.0 year" if r == 1 else f"{r:.1f} years"
