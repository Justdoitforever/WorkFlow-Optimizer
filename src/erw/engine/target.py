"""Broker-style price target: target multiple x forward metric 12 months out, plus dividends, with the
DCF and other methods as cross-checks. Pure functions; $ in millions, shares in millions, per share in $.

* Forward metrics come from the Stage 4 model (``statements[case]``): EPS, EBITDA, EBIT, revenue,
  unlevered FCF, book value per share and FFO per share, per fiscal year.
* ``ntm(series, ends, start)`` time-weights fiscal years into the twelve months from ``start``, so a
  target set today on "NTM at the target date" uses the year that starts 12 months out, as brokers do
  ("25x CY27 EPS").
* Enterprise-value multiples go to equity through the bridge at the target date: model net debt
  interpolated between year ends, plus the other bridge items (leases, minorities, investments, pensions).
* ``peer_fit`` regresses peer multiples on growth (least squares) and reads off the multiple implied at
  the company's growth; ``band`` gives the mean and +-1 standard deviation of a multiple's history.
* ``justified_pb`` (banks, insurers) and ``residual_income`` value book value against ROE; ``nav`` (REITs)
  capitalises NOI at a cap rate; ``sotp`` adds segment values.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from statistics import mean, pstdev
from typing import Any

from erw.engine import methods as mt

YEAR = 365.25


def _n(v: Any) -> float | None:
    if isinstance(v, dict):
        v = v.get("value")
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int | float):
        return float(v) if math.isfinite(v) else None
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def _d(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _add_years(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year + n)
    except ValueError:
        return d.replace(year=d.year + n, day=28)


# ------------------------------------------------------------------ forward metrics from the model
def _from_legacy(st: dict[str, Any]) -> dict[str, Any]:
    """The older hand-built forecast (``statements[case][year] = {revenue, ebit, da, fcf, ...}``) in the
    engine's column shape, with an empty base-year column."""
    years = [y for y, r in st.items() if isinstance(r, dict) and _n(r.get("revenue")) is not None]
    if not years:
        return {}

    def col(*keys: str) -> list[float | None]:
        return [
            None,
            *[next((_n(st[y].get(k)) for k in keys if _n(st[y].get(k)) is not None), None) for y in years],
        ]

    return {
        "periods": ["Base", *years],
        "income_statement": {
            "revenue": col("revenue"),
            "operating_income": col("ebit", "operating_income"),
            "net_income": col("net_income"),
            "da": col("da"),
            "eps_diluted": col("eps", "eps_diluted"),
            "dps": col("dps"),
        },
        "unlevered_fcf": col("fcf", "unlevered_fcf"),
        "legacy": True,
    }


def series(
    forecast: dict[str, Any],
    case: str = "base",
    anchor: date | None = None,
    industry: dict[str, Any] | None = None,
    earnings_basis: str = "gaap",
) -> dict[str, Any]:
    """Per fiscal year (base actual first): fiscal year ends and each forward metric the targets use.

    ``industry`` (the Stage 5 industry inputs): ``gains_on_sale`` is taken out of FFO each year (NAREIT
    FFO excludes gains on property sales).

    Without a base fiscal year end (older hand-built forecasts), year ends are counted from ``anchor``
    (the valuation date): the first forecast year is then the next twelve months."""
    st = (forecast.get("statements") or {}).get(case) or {}
    if st and "income_statement" not in st and "unlevered_fcf" not in st:
        st = _from_legacy(st)
    base = (forecast.get("schedules") or {}).get("base") or {}
    inc, bs, cf = st.get("income_statement") or {}, st.get("balance_sheet") or {}, st.get("cash_flow") or {}
    periods = list(st.get("periods") or [])
    n = len(periods)
    if not n or not inc.get("revenue"):
        return {}

    def col(d: dict[str, Any], k: str) -> list[float | None]:
        vals = list(d.get(k) or [])
        return [_n(v) for v in (vals + [None] * n)[:n]]

    rev, ni, oi = col(inc, "revenue"), col(inc, "net_income"), col(inc, "operating_income")
    nic = col(inc, "net_income_common")
    if any(v is not None for v in nic):
        # a bank (erw.engine.bank_model): earnings and book value belong to common shareholders
        ni = [c if c is not None else n for c, n in zip(nic, ni, strict=True)]
    da = col(inc, "da") if any(v is not None for v in col(inc, "da")) else col(cf, "da")
    ebitda = col(inc, "ebitda")
    ebitda = [
        e if e is not None else (o + (d or 0.0) if o is not None else None)
        for e, o, d in zip(ebitda, oi, da, strict=True)
    ]
    sh = col(inc, "diluted_shares")
    base_sh = _n(base.get("diluted_shares"))
    sh = [s if s else base_sh for s in sh]
    eps = col(inc, "eps_diluted")
    eps = [
        e if e is not None else (x / s if x is not None and s else None)
        for e, x, s in zip(eps, ni, sh, strict=True)
    ]
    if earnings_basis == "non_gaap" and st.get("non_gaap"):
        # the non-GAAP layer (erw.engine.non_gaap): adjusted EPS, net income, EBIT; adjusted EBITDA adds
        # the operating adjustments other than amortisation (already in D&A) to GAAP EBITDA
        layer = st["non_gaap"]
        ng_oi = col(layer, "operating_income")
        amort = [0.0] * n
        for ln in layer.get("lines") or []:
            if ln.get("line") == "amortization_intangibles":
                amort = [v or 0.0 for v in col(ln, "values")]
        adj = [
            (a - g - m) if a is not None and g is not None else None
            for a, g, m in zip(ng_oi, col(layer, "gaap_operating_income"), amort, strict=True)
        ]
        ebitda = [
            e + x if e is not None and x is not None else None for e, x in zip(ebitda, adj, strict=True)
        ]
        oi = ng_oi
        ni = col(layer, "net_income")
        eps = [
            e if e is not None else (x / s if x is not None and s else None)
            for e, x, s in zip(col(layer, "eps"), ni, sh, strict=True)
        ]
    dps = col(inc, "dps")
    if dps[0] is None and _n(base.get("dividends")) and sh[0]:
        dps[0] = (_n(base.get("dividends")) or 0.0) / sh[0]
    eq = [
        (a or 0.0) + (b or 0.0) + (c or 0.0) if any(x is not None for x in (a, b, c)) else None
        for a, b, c in zip(
            col(bs, "paid_in_capital"), col(bs, "retained_earnings"), col(bs, "aoci"), strict=True
        )
    ]
    if eq[0] is None:
        eq[0] = _n(base.get("equity"))
    ce, tce = col(bs, "common_equity"), col(bs, "tangible_common_equity")
    if any(v is not None for v in ce):
        eq = ce
    cash = [
        (a or 0.0) + (b or 0.0) if a is not None else None
        for a, b in zip(col(bs, "cash"), col(bs, "securities"), strict=True)
    ]
    debt = [
        (a or 0.0) + (b or 0.0) if a is not None else None
        for a, b in zip(col(bs, "debt"), col(bs, "revolver"), strict=True)
    ]
    if cash[0] is None:
        cash[0] = (_n(base.get("cash")) or 0.0) + (_n(base.get("securities")) or 0.0)
    if debt[0] is None:
        debt[0] = _n(base.get("debt"))
    fcf = [None, *[_n(v) for v in (st.get("unlevered_fcf") or [None])[1:n]]]
    fcf = (fcf + [None] * n)[:n]
    sbc = col(cf, "sbc") if any(v is not None for v in col(cf, "sbc")) else col(inc, "sbc")
    # the model's unlevered FCF starts from GAAP EBIT, which is after SBC; a template that adds SBC back
    # says so (``unlevered_fcf_basis: before_sbc``)
    before = st.get("unlevered_fcf_basis") == "before_sbc"
    fcf_pre = [
        (f if before else f + s) if f is not None and s is not None else None
        for f, s in zip(fcf, sbc, strict=True)
    ]
    fcf_after = [
        (f - s if before else f) if f is not None and s is not None else None
        for f, s in zip(fcf, sbc, strict=True)
    ]
    end0 = _d(base.get("fy_end"))
    dated = end0 is not None
    if end0 is None and anchor is not None:
        end0 = anchor
    ends = [_add_years(end0, i) if end0 else None for i in range(n)]
    bvps = [e / s if e is not None and s else None for e, s in zip(eq, sh, strict=True)]
    tbvps = [e / s if e is not None and s else None for e, s in zip(tce, sh, strict=True)]
    ratios = st.get("ratios") or {}
    if any(v is not None for v in col(ratios, "tbvps")):
        # the bank model's per-share book is on closing shares (its statements and workbook agree)
        tbvps, bvps = col(ratios, "tbvps"), col(ratios, "bvps")
    gains = _n((industry or {}).get("gains_on_sale")) or 0.0
    ffo = [x + (d or 0.0) - gains if x is not None else None for x, d in zip(ni, da, strict=True)]
    ffops = [x / s if x is not None and s else None for x, s in zip(ffo, sh, strict=True)]
    # a captive finance arm (erw.engine.captive): its debt is left out of net debt and, when it is valued
    # apart, its profit out of EBITDA. EBIT, earnings and cash flow stay consolidated.
    from erw.engine import captive

    tax = captive.tax_of(forecast, case)
    cap = captive.adjust(base, rev, debt, str((industry or {}).get("captive_treatment") or ""), tax)
    if cap:
        debt = [
            d - f if d is not None and f is not None else d
            for d, f in zip(debt, cap["finance_debt"], strict=True)
        ]
        ebitda = [
            e - x if e is not None and x is not None else e
            for e, x in zip(ebitda, cap["profit"], strict=True)
        ]
    return {
        "captive": cap,
        "periods": periods,
        "dated": dated,
        "ends": [e.isoformat() if e else None for e in ends],
        "revenue": rev,
        "ebitda": ebitda,
        "ebit": oi,
        "net_income": ni,
        "eps": eps,
        "dps": dps,
        "fcf": fcf,
        "sbc": sbc,
        "fcf_pre_sbc": fcf_pre,
        "fcf_after_sbc": fcf_after,
        "equity": eq,
        "bvps": bvps,
        "tce": tce,
        "tbvps": tbvps,
        "ffops": ffops,
        "shares": sh,
        "net_debt": [
            (d - c) if d is not None and c is not None else None for d, c in zip(debt, cash, strict=True)
        ],
    }


def ntm(values: list[float | None], ends: list[str | None], start: date) -> float | None:
    """The twelve months from ``start``, time-weighted across fiscal years (``ends[i]`` closes year i).

    Year 0 is the last reported year. Returns None when the window runs past the last forecast year or
    a needed year is missing."""
    e = [_d(x) for x in ends]
    if not e or e[0] is None:
        return None
    stop = start + timedelta(days=365)
    total, covered = 0.0, 0.0
    for i in range(1, len(e)):
        lo, hi = e[i - 1], e[i]
        if lo is None or hi is None:
            return None
        a, b = max(lo, start), min(hi, stop)
        days = (b - a).days
        if days <= 0:
            continue
        v = values[i] if i < len(values) else None
        if v is None:
            return None
        frac = days / max((hi - lo).days, 1)
        total += v * frac
        covered += days
    return total if covered >= 360 else None


def at_date(values: list[float | None], ends: list[str | None], when: date) -> float | None:
    """A balance (net debt, shares, book value) interpolated linearly between fiscal year ends."""
    e = [_d(x) for x in ends]
    pts = [(d, v) for d, v in zip(e, values, strict=False) if d is not None and v is not None]
    if not pts:
        return None
    if when <= pts[0][0]:
        return pts[0][1]
    for (d0, v0), (d1, v1) in zip(pts, pts[1:], strict=False):
        if d0 <= when <= d1:
            w = (when - d0).days / max((d1 - d0).days, 1)
            return v0 + (v1 - v0) * w
    return pts[-1][1]


def dividends_between(dps: list[float | None], ends: list[str | None], start: date) -> float:
    v = ntm([d or 0.0 for d in dps], ends, start)
    return v or 0.0


# ------------------------------------------------------------------ bridge at the target date
def bridge_net_debt(inputs: dict[str, Any]) -> float:
    """Net debt from the bridge (debt - cash - marketable securities) when the model has no balance sheet."""
    b = inputs.get("bridge") or {}
    return (_n(b.get("debt")) or 0.0) - (_n(b.get("cash")) or 0.0) - (_n(b.get("securities")) or 0.0)


def other_bridge(inputs: dict[str, Any]) -> float:
    """Bridge items other than cash, marketable securities and debt (net debt comes from the model, and
    the model's cash includes securities): + investments, - leases, - minorities, + other (pensions,
    preferred). Itemised lines from the filings are summed into these totals by
    ``erw.engine.valuation.apply_bridge_items``."""
    b = inputs.get("bridge") or {}
    return (
        (_n(b.get("investments")) or 0.0)
        - (_n(b.get("securities")) or 0.0)
        - (_n(b.get("leases")) or 0.0)
        - (_n(b.get("minorities")) or 0.0)
        + (_n(b.get("other")) or 0.0)
    )


# ------------------------------------------------------------------ the price target
def price_target(
    forecast: dict[str, Any],
    inputs: dict[str, Any],
    method: str,
    multiple: float | None,
    case: str = "base",
    valuation_date: date | None = None,
    horizon_months: int = 12,
    add_dividends: bool | None = None,
) -> dict[str, Any]:
    """Target multiple x forward metric at the target date (+ dividends to the target date)."""
    vd = valuation_date or date.today()
    industry = inputs.get("industry") or {}
    eb = earnings_basis(forecast, inputs, method, case)
    s = series(forecast, case, vd, industry, eb["basis"])
    if not s or method not in mt.MULTIPLE_METHODS:
        return {"method": method, "note": "No forward model for this case." if not s else "Not a multiple."}
    label, basis, metric = mt.METHODS[method]
    if eb["applies"]:
        label = basis_label(label, eb["basis"])
    fb = fcf_basis(inputs, method)
    if fb == "pre_sbc" and any(v is not None for v in s["fcf_pre_sbc"][1:]):
        metric, label = "fcf_pre_sbc", "EV/FCF (FCF before SBC, the peers' basis)"
    tdate = vd + timedelta(days=round(horizon_months * YEAR / 12))
    ends = s["ends"]
    if all(v is None for v in s[metric][1:]):
        return {
            "method": method,
            "label": label,
            "metric": metric,
            "multiple": multiple,
            "note": f"The Stage 4 forecast has no {metric.upper()} line: pick another method or rebuild "
            "the forecast with the linked model.",
        }
    fwd_now = ntm(s[metric], ends, vd)
    fwd_t = ntm(s[metric], ends, tdate)
    out: dict[str, Any] = {
        "method": method,
        "label": label,
        "case": case,
        "metric": metric,
        "earnings_basis": eb["basis"] if eb["applies"] else "",
        "earnings_basis_note": eb["note"] if eb["applies"] else "",
        "multiple": multiple,
        "valuation_date": vd.isoformat(),
        "target_date": tdate.isoformat(),
        "metric_ntm_now": fwd_now,
        "metric_ntm_at_target": fwd_t,
        "basis": f"{label} on the 12 months from {tdate.isoformat()} (fiscal years time-weighted)"
        if s["dated"]
        else f"{label} on forecast year {s['periods'][2] if len(s['periods']) > 2 else '?'} (forecast has "
        "no fiscal year-end dates: year 1 is taken as the next 12 months)",
    }
    if fwd_t is None:
        out["note"] = "The forecast does not reach 24 months out: extend Stage 4 or shorten the horizon."
        fwd_t = fwd_now
        out["basis"] = f"{label} on the next 12 months from {vd.isoformat()} (forecast too short to roll)"
        tdate = vd
    if multiple is None or fwd_t is None:
        return out
    shares = at_date(s["shares"], ends, tdate) or _n((inputs.get("bridge") or {}).get("diluted_shares"))
    if basis == "equity":
        equity_ps = multiple * fwd_t
        out["per_share_metric"] = fwd_t
        xc = excess_capital(industry) if method in ("p_b", "p_tbv") else None
        if xc and xc > 0 and shares and fwd_t > xc / shares:
            # capital above the target ratio is worth its face value: the multiple applies to the rest
            x_ps = xc / shares
            equity_ps = multiple * (fwd_t - x_ps) + x_ps
            out["excess_capital"] = xc
            out["excess_capital_per_share"] = x_ps
        gains = _n(industry.get("gains_on_sale"))
        if metric == "ffops" and gains:
            out["ffo_adjustment"] = f"FFO excludes ${gains:,.0f}M of gains on property sales a year."
    else:
        ev = multiple * fwd_t
        nd = at_date(s["net_debt"], ends, tdate)
        if nd is None:
            nd = bridge_net_debt(inputs)
        other = other_bridge(inputs)
        cap = s.get("captive") or {}
        eq = ev - nd + other + (cap.get("value") or 0.0)
        out.update(ev=ev, net_debt_at_target=nd, other_bridge=other, equity_value=eq, shares=shares)
        if cap:
            # the finance arm apart: its debt is not in ``nd``; valued apart, its value is added here
            out["captive"] = {k: cap.get(k) for k in ("treatment", "label", "value", "debt_share", "text")}
        if not shares:
            out["note"] = "Diluted shares missing."
            return out
        equity_ps = eq / shares
    dps = s["dps"]
    divs = dividends_between(dps, ends, vd)
    if add_dividends is None:
        add_dividends = divs > 0
    out["dividends"] = divs if add_dividends else 0.0
    out["equity_per_share"] = equity_ps
    out["target"] = equity_ps + (divs if add_dividends else 0.0)
    return out


def fcf_basis(inputs: dict[str, Any], method: str) -> str:
    """The FCF an EV/FCF multiple applies to: "pre_sbc" (FCF before stock-based compensation, the basis
    companies and terminals quote FCF on, so peers' EV/FCF compares like with like) or "" (the model's
    unlevered FCF, after SBC). Set by the analyst or the software valuation stage
    (``inputs.target.fcf_basis``); only EV/FCF reads it."""
    if method != "ev_fcf":
        return ""
    return str((inputs.get("target") or {}).get("fcf_basis") or "")


EARNINGS_METRICS = ("eps", "ebitda", "ebit")
BASIS_WORDS = {"gaap": "GAAP", "non_gaap": "non-GAAP"}


def earnings_basis(
    forecast: dict[str, Any], inputs: dict[str, Any], method: str, case: str = "base"
) -> dict[str, Any]:
    """Which earnings a multiple method applies to: ``{basis, applies, note, source}``.

    The analyst's choice (``inputs.target.earnings_basis``) wins; else the basis the brokers use for this
    company (Stage 4's ``schedules.non_gaap.street``), else the company's own headline. Non-GAAP needs the
    Stage 4 non-GAAP layer for the case; without it the method stays on GAAP and says why."""
    from erw.engine import non_gaap as ng

    metric = mt.METHODS.get(method, ("", "", ""))[2]
    applies = metric in EARNINGS_METRICS
    cfg = (forecast.get("schedules") or {}).get("non_gaap") or {}
    chosen = ((inputs.get("target") or {}).get("earnings_basis") or "").strip()
    street = cfg.get("street") or {}
    if chosen in BASIS_WORDS:
        basis, source = chosen, "chosen by the analyst"
    else:
        basis = ng.eps_basis(cfg)
        if cfg.get("status") == "none":
            source = "the company reports GAAP earnings only"
        elif street.get("basis") == basis and street.get("why"):
            source = f"the brokers' basis ({str(street['why']).rstrip('.')})"
        elif cfg.get("status") == "company":
            source = "the company's own headline earnings"
        else:
            source = "no non-GAAP layer in Stage 4"
    st = (forecast.get("statements") or {}).get(case) or {}
    note = f"{BASIS_WORDS[basis]} earnings: {source}."
    if basis == "non_gaap" and not st.get("non_gaap"):
        basis = "gaap"
        note = "GAAP earnings: Stage 4 has no non-GAAP layer for this case (turn it on in the Non-GAAP tab)."
    return {"basis": basis, "applies": applies, "note": note, "source": source}


def basis_label(label: str, basis: str) -> str:
    """ "P/E on forward EPS" -> "P/E on forward non-GAAP EPS"; "EV/EBITDA" -> "EV/adjusted EBITDA"."""
    word = BASIS_WORDS.get(basis, "")
    if not word:
        return label
    if "EPS" in label:
        return label.replace("EPS", f"{word} EPS", 1)
    if basis == "non_gaap":
        return (
            label.replace("EBITDA", "adjusted EBITDA")
            .replace("EBIT)", "adjusted EBIT)")
            .replace("/EBIT", "/adjusted EBIT")
            if "EBIT" in label
            else label
        )
    return f"{label} (GAAP)"


def implied_multiple(
    value_ps: float | None,
    forecast: dict[str, Any],
    inputs: dict[str, Any],
    method: str,
    valuation_date: date | None = None,
    horizon_months: int = 12,
) -> float | None:
    """The multiple of ``method`` at the target date that a per-share value (e.g. the DCF) implies."""
    if value_ps is None or method not in mt.MULTIPLE_METHODS:
        return None
    one = price_target(forecast, inputs, method, 1.0, "base", valuation_date, horizon_months, False)
    eps = one.get("equity_per_share")
    if eps is None:
        return None
    # equity_ps(x) = (x * metric - nd + other) / shares, linear in x
    zero = price_target(forecast, inputs, method, 0.0, "base", valuation_date, horizon_months, False)
    e0 = zero.get("equity_per_share")
    slope = eps - (e0 or 0.0)
    return (value_ps - (e0 or 0.0)) / slope if slope else None


def current_multiple(
    price: float | None,
    forecast: dict[str, Any],
    inputs: dict[str, Any],
    method: str,
    valuation_date: date | None = None,
) -> float | None:
    """Today's NTM multiple at the current share price."""
    return implied_multiple(price, forecast, inputs, method, valuation_date, horizon_months=0)


# ------------------------------------------------------------------ book-value, REIT and SOTP methods
def justified_pb(roe: float | None, ke: float | None, g: float | None) -> float | None:
    """Gordon justified P/B = (ROE - g) / (ke - g)."""
    if roe is None or ke is None or g is None or ke <= g:
        return None
    return (roe - g) / (ke - g)


def excess_capital(industry: dict[str, Any] | None) -> float | None:
    """Bank capital above (+) or below (-) the target ratio, $M: (CET1 ratio - target) x risk-weighted
    assets. None until all three are entered."""
    ind = industry or {}
    c, t, rwa = _n(ind.get("cet1_ratio")), _n(ind.get("cet1_target")), _n(ind.get("rwa"))
    if c is None or t is None or not rwa:
        return None
    return (c - t) * rwa


def adjusted_book(
    forecast: dict[str, Any],
    inputs: dict[str, Any],
    book0: float | None,
    ke: float,
    g: float,
    ni_adjust: float = 0.0,
    valuation_date: date | None = None,
    horizon_months: int = 12,
    add_dividends: bool | None = None,
) -> dict[str, Any]:
    """A price-to-book check on an adjusted book value (tangible book, book excluding AOCI).

    ``book0`` is the adjusted book at the last balance sheet; its gap to reported book (goodwill and
    intangibles, or AOCI) is held flat over the forecast. The multiple is the justified one on the return
    on that book, (return - g) / (ke - g); ``ni_adjust`` is taken off forward earnings first."""
    vd = valuation_date or date.today()
    s = series(forecast, "base", vd)
    if not s or s["equity"][0] is None or not book0 or book0 <= 0:
        return {"note": "Needs opening book value and a positive adjusted book."}
    gap = s["equity"][0] - book0
    per_share = [
        (e - gap) / sh if e is not None and sh else None
        for e, sh in zip(s["equity"], s["shares"], strict=True)
    ]
    tdate = vd + timedelta(days=round(horizon_months * YEAR / 12))
    b_now, b_t = at_date(per_share, s["ends"], vd), at_date(per_share, s["ends"], tdate)
    ni1 = s["net_income"][1] if len(s["net_income"]) > 1 else None
    ret = (ni1 - ni_adjust) / book0 if ni1 is not None else None
    x = justified_pb(ret, ke, g)
    out: dict[str, Any] = {
        "book0": book0,
        "gap": gap,
        "per_share_now": b_now,
        "per_share_at_target": b_t,
        "return": ret,
        "multiple": x,
    }
    if x is None or x <= 0 or b_t is None:
        out["note"] = "No justified multiple: the return on this book is not above growth."
        return out
    divs = dividends_between(s["dps"], s["ends"], vd)
    if add_dividends is None:
        add_dividends = divs > 0
    out["value"] = x * b_t + (divs if add_dividends else 0.0)
    return out


def residual_income(forecast: dict[str, Any], ke: float, g: float, case: str = "base") -> dict[str, Any]:
    """Book value + PV of (NI - ke x opening book) over the forecast + terminal residual income, per share."""
    s = series(forecast, case, date.today())
    if not s:
        return {"note": "No forward model."}
    eq, ni, sh = s["equity"], s["net_income"], s["shares"]
    if eq[0] is None or not sh[0] or ke <= g:
        return {"note": "Needs opening book value, shares and a cost of equity above growth."}
    pv, rows, last_ri = 0.0, [], 0.0
    for t in range(1, len(eq)):
        opening = eq[t - 1] if eq[t - 1] is not None else eq[0]
        if ni[t] is None or opening is None:
            break
        ri = ni[t] - ke * opening
        df = (1 + ke) ** -t
        pv += ri * df
        rows.append(
            {
                "period": s["periods"][t],
                "net_income": ni[t],
                "opening_book": opening,
                "roe": ni[t] / opening if opening else None,
                "residual_income": ri,
                "pv": ri * df,
            }
        )
        last_ri = ri
    n = len(rows)
    tv = last_ri * (1 + g) / (ke - g) * (1 + ke) ** -n if n else 0.0
    value = (eq[0] + pv + tv) / sh[0]
    return {"rows": rows, "book0": eq[0], "pv_ri": pv, "pv_terminal": tv, "per_share": value}


def nav(
    forecast: dict[str, Any],
    inputs: dict[str, Any],
    cap_rate: float | None,
    case: str = "base",
    valuation_date: date | None = None,
) -> dict[str, Any]:
    """REIT NAV per share: forward NOI (EBITDA as the proxy unless NOI is given) / cap rate - net debt."""
    vd = valuation_date or date.today()
    s = series(forecast, case, vd)
    if not s or not cap_rate:
        return {"note": "Needs a cap rate (REIT input)."}
    noi = _n(inputs.get("noi")) or ntm(s["ebitda"], s["ends"], vd)
    if noi is None:
        return {"note": "No forward NOI."}
    gav = noi / cap_rate
    nd = at_date(s["net_debt"], s["ends"], vd)
    if nd is None:
        nd = bridge_net_debt(inputs)
    sh = at_date(s["shares"], s["ends"], vd) or _n((inputs.get("bridge") or {}).get("diluted_shares"))
    eq = gav - nd + other_bridge(inputs)
    return {
        "noi": noi,
        "noi_basis": "NOI entered" if _n(inputs.get("noi")) else "EBITDA as the NOI proxy",
        "cap_rate": cap_rate,
        "gross_asset_value": gav,
        "net_debt": nd,
        "equity": eq,
        "per_share": eq / sh if sh else None,
    }


def sotp(
    parts: list[dict[str, Any]],
    forecast: dict[str, Any],
    inputs: dict[str, Any],
    valuation_date: date | None = None,
) -> dict[str, Any]:
    """Sum of the parts: each segment's metric x its multiple -> EV, less net debt, per share.

    ``parts``: [{segment, metric_value ($M), multiple, basis}] entered by the analyst."""
    rows, ev = [], 0.0
    for p in parts:
        v, x = _n(p.get("metric_value")), _n(p.get("multiple"))
        if v is None or x is None:
            continue
        rows.append({**p, "ev": v * x})
        ev += v * x
    if not rows:
        return {"note": "Enter a metric and a multiple per segment."}
    vd = valuation_date or date.today()
    s = series(forecast, "base", vd)
    nd = at_date(s.get("net_debt") or [], s.get("ends") or [], vd) if s else None
    b = inputs.get("bridge") or {}
    if nd is None:
        nd = bridge_net_debt(inputs)
    sh = (at_date(s["shares"], s["ends"], vd) if s else None) or _n(b.get("diluted_shares"))
    eq = ev - nd + other_bridge(inputs)
    return {"rows": rows, "ev": ev, "net_debt": nd, "equity": eq, "per_share": eq / sh if sh else None}


# ------------------------------------------------------------------ peers, history, sensitivities
def peer_fit(points: list[tuple[float, float]], x0: float | None) -> dict[str, Any]:
    """Least-squares line of multiple (y) on growth (x) across peers; the multiple implied at ``x0``."""
    pts = [(x, y) for x, y in points if math.isfinite(x) and math.isfinite(y)]
    if len(pts) < 3:
        return {"n": len(pts), "note": "Needs 3 or more peers with both growth and a multiple."}
    mx, my = mean(p[0] for p in pts), mean(p[1] for p in pts)
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    if sxx == 0:
        return {"n": len(pts), "note": "Peers all have the same growth."}
    slope = sum((x - mx) * (y - my) for x, y in pts) / sxx
    icpt = my - slope * mx
    sst = sum((y - my) ** 2 for _, y in pts)
    sse = sum((y - icpt - slope * x) ** 2 for x, y in pts)
    out = {"n": len(pts), "slope": slope, "intercept": icpt, "r2": 1 - sse / sst if sst else None}
    if x0 is not None:
        out["x0"] = x0
        out["implied"] = icpt + slope * x0
    return out


def band(values: list[float | None]) -> dict[str, Any]:
    v = [x for x in values if x is not None and math.isfinite(x)]
    if len(v) < 2:
        return {}
    m, sd = mean(v), pstdev(v)
    return {
        "mean": m,
        "sd": sd,
        "plus1": m + sd,
        "minus1": m - sd,
        "last": v[-1],
        "n": len(v),
        "z": (v[-1] - m) / sd if sd else None,
    }


def multiple_x_metric_grid(
    forecast: dict[str, Any],
    inputs: dict[str, Any],
    method: str,
    multiple: float,
    valuation_date: date | None = None,
    horizon_months: int = 12,
    add_dividends: bool | None = None,
) -> dict[str, Any]:
    """Price target for target multiple (rows) x forward metric change (columns)."""
    pt = price_target(
        forecast, inputs, method, multiple, "base", valuation_date, horizon_months, add_dividends
    )
    m = pt.get("metric_ntm_at_target") or pt.get("metric_ntm_now")
    if m is None or pt.get("target") is None:
        return {}
    label, basis, metric = mt.METHODS[method]
    step = max(round(multiple * 0.1, 1), 0.5)
    rows = [max(multiple + k * step, 0.1) for k in (-2, -1, 0, 1, 2)]
    cols = [-0.10, -0.05, 0.0, 0.05, 0.10]
    divs = pt.get("dividends") or 0.0
    grid: dict[str, Any] = {}
    for x in rows:
        r: dict[str, Any] = {}
        for c in cols:
            if basis == "equity":
                xps = pt.get("excess_capital_per_share") or 0.0
                v = x * (m * (1 + c) - xps) + xps + divs
            else:
                sh = pt.get("shares")
                v = (
                    ((x * m * (1 + c) - pt["net_debt_at_target"] + pt["other_bridge"]) / sh + divs)
                    if sh
                    else None
                )
            r[f"{metric.upper()} {c:+.0%}"] = round(v, 2) if v is not None else None
        grid[f"{x:.1f}x"] = r
    return {
        "title": f"Price target: {label} multiple (rows) x forward {metric.upper()} vs model (columns)",
        "grid": grid,
    }
