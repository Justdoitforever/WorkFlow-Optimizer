"""Sale-of-company (M&A) valuation, the way financial advisers lay it out in a fairness opinion.

Three parts, each a pure function of its inputs (no company, ticker or industry in the logic; industry
knowledge comes in as the multiple and premium ranges the analyst takes from that industry's merger filings,
``erw.ingest.fairness_opinions``):

* ``takeover_valuation``: the target's value per share as a range from each standard analysis (52-week
  trading range, selected public companies, precedent transactions, premiums paid, discounted cash flow
  standalone and with synergies, leveraged buyout), the "football field" a board is shown, and what an
  offer price implies (premium, equity and enterprise value, multiples).
* ``merger_model``: the acquirer's side: sources and uses, purchase accounting (intangibles, goodwill),
  pro forma EPS and accretion / dilution by year, the exchange ratio and ownership split, the synergies
  needed to break even.
* ``accretion_grid``: accretion against the premium and the share of stock in the consideration.

Money in $M, shares in M, per-share values in $. An analysis whose inputs are missing is left out with the
reason (``skipped``); nothing is filled in with a default figure.
"""

from __future__ import annotations

from typing import Any

Range = tuple[float, float]


def _n(v: Any) -> float | None:
    if isinstance(v, bool) or v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _range(v: Any) -> Range | None:
    """(low, high) from [low, high]; one figure gives a point range."""
    if isinstance(v, list | tuple) and len(v) == 2:
        lo, hi = _n(v[0]), _n(v[1])
        if lo is None and hi is None:
            return None
        lo = hi if lo is None else lo
        hi = lo if hi is None else hi
        assert lo is not None and hi is not None
        return (min(lo, hi), max(lo, hi))
    x = _n(v)
    return (x, x) if x is not None else None


def per_share(ev: float, net_debt: float, shares: float) -> float:
    """Equity value per share from enterprise value."""
    return (ev - net_debt) / shares


# ------------------------------------------------------------------ the analyses
MULTIPLES = {
    # key: (label, metric key, enterprise-value multiple?)
    "ev_revenue_ltm": ("EV / LTM revenue", "revenue_ltm", True),
    "ev_revenue_ntm": ("EV / NTM revenue", "revenue_ntm", True),
    "ev_ebitda_ltm": ("EV / LTM EBITDA", "ebitda_ltm", True),
    "ev_ebitda_ntm": ("EV / NTM EBITDA", "ebitda_ntm", True),
    "ev_fcf_ntm": ("EV / NTM unlevered FCF", "fcf_ntm", True),
    "pe_ntm": ("P/E on NTM EPS", "eps_ntm", False),
}


def dcf_value(
    fcf: list[float],
    wacc: float,
    growth: float | None = None,
    exit_multiple: float | None = None,
    exit_metric: float | None = None,
) -> float | None:
    """Enterprise value: the forecast unlevered free cash flows and a terminal value (perpetuity growth,
    or an exit multiple of the final year's metric), discounted at the WACC (year-end convention)."""
    if not fcf or wacc <= 0:
        return None
    pv = sum(f / (1 + wacc) ** (i + 1) for i, f in enumerate(fcf))
    if exit_multiple is not None and exit_metric is not None:
        tv = exit_multiple * exit_metric
    elif growth is not None and wacc > growth:
        tv = fcf[-1] * (1 + growth) / (wacc - growth)
    else:
        return None
    return pv + tv / (1 + wacc) ** len(fcf)


def synergy_value(
    run_rate: float,
    tax_rate: float,
    wacc: float,
    phase: list[float] | None = None,
    one_time_cost: float = 0.0,
) -> float:
    """Present value of pre-tax run-rate synergies: phased in (share of the run rate per year), taxed, held
    flat after the phase-in (no growth), less the one-time cost to achieve them in year 1."""
    phase = phase or [1.0]
    after_tax = run_rate * (1 - tax_rate)
    pv = sum(after_tax * p / (1 + wacc) ** (i + 1) for i, p in enumerate(phase))
    pv += after_tax / wacc / (1 + wacc) ** len(phase)
    return pv - one_time_cost * (1 - tax_rate) / (1 + wacc)


def lbo_price(
    ebitda: float,
    *,
    leverage: float,
    interest_rate: float,
    tax_rate: float,
    growth: float,
    cash_conversion: float,
    exit_multiple: float,
    years: int,
    irr: float,
) -> dict[str, float]:
    """The most a financial buyer can pay and still earn ``irr``.

    Debt of ``leverage`` x EBITDA at entry; each year the business's cash flow before interest
    (``cash_conversion`` x EBITDA, after tax, capital spending and working capital) less after-tax interest
    pays debt down; the buyer sells at ``exit_multiple`` x the final year's EBITDA. The entry equity that
    compounds to the exit equity at ``irr`` plus the entry debt is the enterprise value it can pay."""
    debt = entry_debt = leverage * ebitda
    e = ebitda
    for _ in range(years):
        e *= 1 + growth
        debt = max(debt - (cash_conversion * e - debt * interest_rate * (1 - tax_rate)), 0.0)
    exit_equity = exit_multiple * e - debt
    entry_equity = max(exit_equity, 0.0) / (1 + irr) ** years
    return {
        "ev": entry_debt + entry_equity,
        "entry_debt": entry_debt,
        "entry_equity": entry_equity,
        "exit_ebitda": e,
        "exit_debt": debt,
        "exit_equity": exit_equity,
    }


def takeover_valuation(t: dict[str, Any]) -> dict[str, Any]:
    """Value per share ranges by analysis, and what the offer implies.

    ``t``: price, shares, net_debt, high_52w, low_52w, the metrics named in ``MULTIPLES``, ``comps`` and
    ``precedents`` ({multiple key: [low, high]}), ``premiums`` [low, high] (fractions), ``dcf`` ({fcf: [...],
    wacc: [low, high], growth: [low, high]} or exit_multiple: [low, high] with exit_metric), ``synergies``
    ({run_rate, phase, one_time_cost}), ``lbo`` (see ``lbo_price``; exit_multiple and irr as ranges),
    tax_rate, offer_price."""
    price, shares, nd = _n(t.get("price")), _n(t.get("shares")), _n(t.get("net_debt")) or 0.0
    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    if not shares or shares <= 0:
        return {
            "rows": [],
            "skipped": [{"label": "All analyses", "why": "diluted shares are missing"}],
            "offer": {},
        }

    def add(key: str, label: str, lo: float, hi: float, basis: str, group: str) -> None:
        lo, hi = min(lo, hi), max(lo, hi)
        rows.append(
            {
                "key": key,
                "label": label,
                "low": lo,
                "high": hi,
                "base": (lo + hi) / 2,
                "basis": basis,
                "group": group,
            }
        )

    h, lw = _n(t.get("high_52w")), _n(t.get("low_52w"))
    if h is not None and lw is not None:
        add("range_52w", "52-week trading range", lw, h, "low to high closing price, last 52 weeks", "market")
    else:
        skipped.append({"label": "52-week trading range", "why": "52-week high and low not entered"})

    for group, title, takeover in (
        ("comps", "Selected companies", False),
        ("precedents", "Precedent transactions", True),
    ):
        given = t.get(group) or {}
        any_row = False
        for key, (label, metric_key, is_ev) in MULTIPLES.items():
            rng = _range(given.get(key))
            if rng is None:
                continue
            metric = _n(t.get(metric_key))
            if metric is None or metric <= 0:
                skipped.append(
                    {
                        "label": f"{title}: {label}",
                        "why": f"the target's {metric_key.replace('_', ' ')} is missing or not positive",
                    }
                )
                continue
            vals = [per_share(m * metric, nd, shares) if is_ev else m * metric for m in rng]
            add(
                f"{group}_{key}",
                f"{title}: {label}",
                vals[0],
                vals[1],
                f"{rng[0]:g}x to {rng[1]:g}x"
                + (" (prices paid for control)" if takeover else " (trading, no control premium)"),
                group,
            )
            any_row = True
        if not any_row and not given:
            skipped.append({"label": title, "why": "no multiple range entered"})

    prem = _range(t.get("premiums"))
    if prem and price:
        add(
            "premiums",
            "Premiums paid",
            price * (1 + prem[0]),
            price * (1 + prem[1]),
            f"{prem[0]:.0%} to {prem[1]:.0%} over the unaffected price ${price:,.2f}",
            "precedents",
        )
    else:
        skipped.append(
            {"label": "Premiums paid", "why": "premium range or the unaffected share price not entered"}
        )

    dcf = t.get("dcf") or {}
    fcf = [x for x in (_n(v) for v in dcf.get("fcf") or []) if x is not None]
    wacc = _range(dcf.get("wacc"))
    g, ex = _range(dcf.get("growth")), _range(dcf.get("exit_multiple"))
    dcf_ev: Range | None = None
    if fcf and wacc and (g or (ex and _n(dcf.get("exit_metric")))):
        if ex and _n(dcf.get("exit_metric")):
            m = _n(dcf.get("exit_metric"))
            lo_ev = dcf_value(fcf, wacc[1], exit_multiple=ex[0], exit_metric=m)
            hi_ev = dcf_value(fcf, wacc[0], exit_multiple=ex[1], exit_metric=m)
            basis = f"WACC {wacc[0]:.1%} to {wacc[1]:.1%}, exit multiple {ex[0]:g}x to {ex[1]:g}x"
        else:
            assert g is not None
            lo_ev = dcf_value(fcf, wacc[1], growth=g[0])
            hi_ev = dcf_value(fcf, wacc[0], growth=g[1])
            basis = f"WACC {wacc[0]:.1%} to {wacc[1]:.1%}, perpetuity growth {g[0]:.1%} to {g[1]:.1%}"
        if lo_ev is None or hi_ev is None:
            skipped.append(
                {"label": "Discounted cash flow", "why": "the WACC must be above the perpetuity growth rate"}
            )
        else:
            dcf_ev = (lo_ev, hi_ev)
            add(
                "dcf",
                "Discounted cash flow (standalone)",
                per_share(lo_ev, nd, shares),
                per_share(hi_ev, nd, shares),
                basis,
                "intrinsic",
            )
    else:
        skipped.append(
            {
                "label": "Discounted cash flow",
                "why": "needs the free cash flow forecast, a WACC range and a terminal growth or exit "
                "multiple range",
            }
        )

    syn = t.get("synergies") or {}
    run_rate, tax = _n(syn.get("run_rate")), _n(t.get("tax_rate"))
    if dcf_ev and wacc and run_rate and tax is not None:
        phase = [x for x in (_n(v) for v in syn.get("phase") or []) if x is not None] or [1.0]
        cost = _n(syn.get("one_time_cost")) or 0.0
        s_lo = synergy_value(run_rate, tax, wacc[1], phase, cost)
        s_hi = synergy_value(run_rate, tax, wacc[0], phase, cost)
        add(
            "dcf_synergies",
            "Discounted cash flow with synergies",
            per_share(dcf_ev[0] + s_lo, nd, shares),
            per_share(dcf_ev[1] + s_hi, nd, shares),
            f"standalone DCF plus ${run_rate:,.0f}M run-rate synergies, taxed and capitalised (worth "
            f"${s_lo / shares:,.2f} to ${s_hi / shares:,.2f} a share): the most a strategic buyer could pay",
            "intrinsic",
        )
    elif run_rate:
        skipped.append(
            {"label": "Discounted cash flow with synergies", "why": "needs the standalone DCF and a tax rate"}
        )

    lbo = t.get("lbo") or {}
    need = {k: _n(lbo.get(k)) for k in ("leverage", "interest_rate", "growth", "cash_conversion", "years")}
    exit_r, irr_r, ebitda = _range(lbo.get("exit_multiple")), _range(lbo.get("irr")), _n(t.get("ebitda_ltm"))
    if (
        all(v is not None for v in need.values())
        and exit_r
        and irr_r
        and ebitda
        and ebitda > 0
        and tax is not None
    ):
        common: dict[str, Any] = {
            "leverage": need["leverage"],
            "interest_rate": need["interest_rate"],
            "tax_rate": tax,
            "growth": need["growth"],
            "cash_conversion": need["cash_conversion"],
            "years": int(need["years"] or 0),
        }
        lo_l = lbo_price(ebitda, exit_multiple=exit_r[0], irr=irr_r[1], **common)
        hi_l = lbo_price(ebitda, exit_multiple=exit_r[1], irr=irr_r[0], **common)
        add(
            "lbo",
            "Leveraged buyout",
            per_share(lo_l["ev"], nd, shares),
            per_share(hi_l["ev"], nd, shares),
            f"{need['leverage']:g}x EBITDA of debt, exit at {exit_r[0]:g}x to {exit_r[1]:g}x after "
            f"{common['years']} years, buyer return {irr_r[0]:.0%} to {irr_r[1]:.0%}: what a financial "
            "buyer can pay",
            "intrinsic",
        )
    elif lbo:
        skipped.append(
            {
                "label": "Leveraged buyout",
                "why": "needs LTM EBITDA, leverage, interest rate, growth, cash conversion, years, exit "
                "multiple and return ranges, and a tax rate",
            }
        )

    return {"rows": rows, "skipped": skipped, "offer": offer_analysis(t)}


def offer_analysis(t: dict[str, Any]) -> dict[str, Any]:
    """What an offer price implies: premiums, equity and enterprise value, and the multiples paid."""
    offer, shares = _n(t.get("offer_price")), _n(t.get("shares"))
    if not offer or not shares:
        return {}
    nd, price = _n(t.get("net_debt")) or 0.0, _n(t.get("price"))
    equity = offer * shares
    ev = equity + nd
    out: dict[str, Any] = {
        "offer_price": offer,
        "equity_value": equity,
        "enterprise_value": ev,
        "multiples": [],
    }
    if price:
        out["premium"] = offer / price - 1
    h = _n(t.get("high_52w"))
    if h:
        out["premium_to_52w_high"] = offer / h - 1
    for key, (label, metric_key, is_ev) in MULTIPLES.items():
        metric = _n(t.get(metric_key))
        if metric and metric > 0:
            out["multiples"].append({"key": key, "label": label, "value": (ev if is_ev else offer) / metric})
    return out


# ------------------------------------------------------------------ the acquirer's side
def merger_model(a: dict[str, Any], t: dict[str, Any], d: dict[str, Any]) -> dict[str, Any]:
    """Pro forma EPS and accretion / dilution of buying ``t`` at the offer price.

    ``a`` (acquirer): price, shares, net_income (list by year, or one figure), tax_rate, ebitda, net_debt.
    ``t`` (target): shares, net_income (list or one figure), net_debt, book_equity, ebitda.
    ``d`` (deal): offer_price, pct_stock (0..1), pct_cash_from_debt (0..1 of the cash part; the rest is the
    acquirer's own cash), debt_rate, cash_rate (yield given up on cash used), fees_pct (of equity value),
    synergies (pre-tax run rate), synergy_phase (share per year), intangibles_pct (of the excess purchase
    price written up as amortising intangibles), intangibles_life (years).

    Returns {error} naming what is missing rather than a model built on defaults."""
    need = {
        "acquirer share price": _n(a.get("price")),
        "acquirer shares": _n(a.get("shares")),
        "target shares": _n(t.get("shares")),
        "offer price": _n(d.get("offer_price")),
        "acquirer tax rate": _n(a.get("tax_rate")),
    }
    a_ni, t_ni = _series(a.get("net_income")), _series(t.get("net_income"))
    missing = [k for k, v in need.items() if v is None or (k != "acquirer tax rate" and v <= 0)]
    if not a_ni:
        missing.append("acquirer net income")
    if not t_ni:
        missing.append("target net income")
    if missing:
        return {"error": "Missing: " + ", ".join(missing) + "."}
    a_price, a_sh, t_sh, offer, tax = (float(v) for v in need.values())  # type: ignore[arg-type]
    stock = min(max(_n(d.get("pct_stock")) or 0.0, 0.0), 1.0)
    share = _n(d.get("pct_cash_from_debt"))
    from_debt = min(max(1.0 if share is None else share, 0.0), 1.0)
    debt_rate, cash_rate = _n(d.get("debt_rate")) or 0.0, _n(d.get("cash_rate")) or 0.0
    equity = offer * t_sh
    fees = equity * (_n(d.get("fees_pct")) or 0.0)
    stock_value = equity * stock
    new_shares = stock_value / a_price
    cash_needed = equity - stock_value + fees
    new_debt = cash_needed * from_debt
    cash_used = cash_needed - new_debt
    book = _n(t.get("book_equity"))
    excess = equity - book if book is not None else None
    intang_pct, life = _n(d.get("intangibles_pct")) or 0.0, _n(d.get("intangibles_life")) or 0.0
    intangibles = max(excess, 0.0) * intang_pct if excess is not None else 0.0
    dtl = intangibles * tax
    goodwill = excess - intangibles + dtl if excess is not None else None
    amort = intangibles / life if life > 0 else 0.0
    synergies = _n(d.get("synergies")) or 0.0
    phase = [x for x in (_n(v) for v in d.get("synergy_phase") or []) if x is not None] or [1.0]
    pf_shares = a_sh + new_shares
    years = []
    for y in range(min(len(a_ni), len(t_ni))):
        ph = phase[y] if y < len(phase) else phase[-1]
        syn = synergies * ph
        interest = new_debt * debt_rate
        lost = cash_used * cash_rate
        adj = (syn - interest - lost - amort) * (1 - tax)
        pf_ni = a_ni[y] + t_ni[y] + adj
        alone = a_ni[y] / a_sh
        pf_eps = pf_ni / pf_shares
        cash_eps = (pf_ni + amort * (1 - tax)) / pf_shares
        gap = (alone - pf_eps) * pf_shares  # after-tax income needed to break even
        years.append(
            {
                "year": y + 1,
                "acquirer_net_income": a_ni[y],
                "target_net_income": t_ni[y],
                "synergies_after_tax": syn * (1 - tax),
                "interest_after_tax": -interest * (1 - tax),
                "lost_cash_income_after_tax": -lost * (1 - tax),
                "amortisation_after_tax": -amort * (1 - tax),
                "pro_forma_net_income": pf_ni,
                "standalone_eps": alone,
                "pro_forma_eps": pf_eps,
                "accretion": pf_eps / alone - 1 if alone > 0 else None,
                "cash_eps": cash_eps,
                "cash_accretion": cash_eps / alone - 1 if alone > 0 else None,
                "breakeven_synergies": max(syn + gap / (1 - tax), 0.0) if tax < 1 else None,
            }
        )
    out: dict[str, Any] = {
        "equity_value": equity,
        "enterprise_value": equity + (_n(t.get("net_debt")) or 0.0),
        "sources": {"new_shares_value": stock_value, "new_debt": new_debt, "cash_on_hand": cash_used},
        "uses": {"equity_purchase": equity, "fees": fees},
        "new_shares": new_shares,
        "exchange_ratio": offer * stock / a_price,
        "cash_per_share": offer * (1 - stock),
        "pro_forma_shares": pf_shares,
        "target_ownership": new_shares / pf_shares,
        "intangibles": intangibles,
        "deferred_tax_liability": dtl,
        "goodwill": goodwill,
        "annual_amortisation": amort,
        "years": years,
        "acquirer_pe": a_price / (a_ni[0] / a_sh) if a_ni[0] > 0 else None,
        "offer_pe": offer / (t_ni[0] / t_sh) if t_ni[0] > 0 else None,
    }
    a_e, t_e = _n(a.get("ebitda")), _n(t.get("ebitda"))
    if a_e and t_e and _n(a.get("net_debt")) is not None:
        pf_debt = (_n(a.get("net_debt")) or 0.0) + (_n(t.get("net_debt")) or 0.0) + new_debt + cash_used
        out["pro_forma_leverage"] = pf_debt / (a_e + t_e + synergies)
        out["pro_forma_net_debt"] = pf_debt
    if goodwill is None:
        out["notes"] = ["Goodwill and intangibles are not shown: the target's book equity was not entered."]
    return out


def _series(v: Any) -> list[float]:
    if isinstance(v, list | tuple):
        return [x for x in (_n(i) for i in v) if x is not None]
    x = _n(v)
    return [x] if x is not None else []


def accretion_grid(
    a: dict[str, Any],
    t: dict[str, Any],
    d: dict[str, Any],
    premiums: list[float],
    stock_mix: list[float],
    year: int = 1,
) -> dict[str, Any]:
    """Accretion in ``year`` for each premium over the target's price (rows) and share of stock (columns)."""
    price = _n(t.get("price"))
    if not price:
        return {"error": "The target's share price is missing."}
    rows = []
    for p in premiums:
        cells: list[float | None] = []
        for s in stock_mix:
            m = merger_model(a, t, {**d, "offer_price": price * (1 + p), "pct_stock": s})
            ys = m.get("years") or []
            cells.append(ys[year - 1]["accretion"] if len(ys) >= year else None)
        rows.append({"premium": p, "offer_price": price * (1 + p), "accretion": cells})
    return {"stock_mix": stock_mix, "rows": rows, "year": year}
