"""Software and SaaS valuation for Stage 5, the way sell-side software analysts build it. Pure functions;
$ in millions, shares in millions, per share in $.

* **NTM multiples** (:func:`company_ntm`): the company's next-twelve-month revenue from the model's
  quarterly forecast (``schedules.quarters.base``: the four quarters after the last reported one), else
  its fiscal years time-weighted; NTM FCF from the fiscal years, before SBC (the basis companies and
  terminals quote FCF on) and after SBC; EV today from the share price, the diluted shares and the
  model's net debt. Every figure carries its source and date. Peers' NTM multiples come from the terminal
  export (``inputs.target.peer_points``, stored by the Stage 5 page from the comps table).
* **Growth-adjusted valuation** (:func:`growth_adjusted`): peers' EV/NTM revenue regressed on NTM revenue
  growth and on the Rule of 40 (growth + FCF margin); the better fit is read at the company's own figure.
  R-squared and the peer count are shown. Fewer than ``MIN_REG_PEERS`` usable peers, a fit below
  ``MIN_R2``, or trailing multiples: the line is shown and not used as the main method, and it says why.
* **SaaS DCF** (:func:`saas_dcf`): SBC is a real cost, counted once. ``deduct`` (default): FCF after SBC
  (the model's unlevered FCF starts from GAAP EBIT), today's diluted shares. ``dilute``: FCF before SBC in
  the forecast years and the shares SBC issues (SBC / today's price) added to the count; the terminal
  value deducts SBC (a perpetuity of new shares cannot be counted). A high-growth company's growth fades
  to the terminal rate over ``FADE_HORIZON`` years and its FCF margin moves to the terminal margin, tied
  to mature peers' FCF margin less SBC. :func:`dcf_grid` gives value against terminal margin and growth.
* :func:`block` puts it together for the payload (``payload["saas"]``).
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from statistics import median
from typing import Any

from erw.engine import target as tg

MIN_REG_PEERS = 5  # fewer usable peers: the regression is shown, not used as the main method
MIN_R2 = 0.30  # a weaker fit is shown, not used
FADE_HORIZON = 10  # explicit + fade years for a high-growth company
HIGH_GROWTH = 0.15  # first forecast-year growth at or above this: value over FADE_HORIZON years
MATURE_GROWTH = 0.15  # peers growing slower than this, with a positive FCF margin, are mature
MIN_MATURE = 3
TREATMENTS = ("deduct", "dilute")


def _n(v: Any) -> float | None:
    if isinstance(v, dict):
        v = v.get("value")
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return float(v) if math.isfinite(v) else None


def _d(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def settings(inp: dict[str, Any]) -> dict[str, Any]:
    """The analyst's SaaS settings (``inputs.saas``): sbc_treatment, terminal_margin (FCF after SBC, as a
    fraction of revenue), terminal_sbc_pct, regression_x (ntm_growth | rule_of_40 | "" = the better fit)."""
    s = inp.get("saas") or {}
    t = str(s.get("sbc_treatment") or "deduct")
    return {
        "sbc_treatment": t if t in TREATMENTS else "deduct",
        "terminal_margin": _n(s.get("terminal_margin")),
        "terminal_sbc_pct": _n(s.get("terminal_sbc_pct")),
        "regression_x": str(s.get("regression_x") or ""),
    }


# ------------------------------------------------------------------ the company's NTM figures
def _ltm_revenue(forecast: dict[str, Any], s: dict[str, Any], vd: date) -> tuple[float | None, str]:
    """The last twelve months' revenue to the valuation date: the reported quarters of the current year and
    the rest of last year (``schedules.current_year``) when they end within a quarter of it, else the fiscal
    years time-weighted to the twelve months before it (reported, then our forecast when the valuation date
    is past the last reported year; NTM growth against a stale year would count more than a year of
    growth)."""
    cy = (forecast.get("schedules") or {}).get("current_year") or {}
    q, prior = cy.get("quarters") or {}, cy.get("prior") or {}
    if q and cy.get("fy"):
        fy = int(str(cy["fy"])[2:6])
        done = max(int(k[1]) for k in q)
        labels = [f"Q{i} FY{fy}" for i in range(1, done + 1)] + [
            f"Q{i} FY{fy - 1}" for i in range(done + 1, 5)
        ]
        vals = [_n(q.get(k)) if k.endswith(str(fy)) else _n(prior.get(k)) for k in labels]
        if all(v is not None for v in vals):
            first = f"Q{done + 1} FY{fy - 1}" if done < 4 else f"Q1 FY{fy}"
            return sum(v for v in vals if v is not None), f"reported, {first} to Q{done} FY{fy}"
    rev, ends, periods = s.get("revenue") or [], s.get("ends") or [], s.get("periods") or []
    e0 = _d(ends[0]) if ends else None
    if not rev or rev[0] is None or e0 is None:
        return None, ""
    start = vd - timedelta(days=365)
    if vd <= e0 + timedelta(days=92):  # within a quarter of the last reported year: that year
        return rev[0], f"reported, {periods[0]}"
    # the window runs past the reported year: time-weight reported and forecast years (year 0 included)
    v = tg.ntm([None, *rev], [(e0 - timedelta(days=365)).isoformat(), *ends], start)
    if v is None:
        return None, ""
    bounds = [e0 - timedelta(days=365), *[_d(x) for x in ends]]
    used = [
        str(periods[i])
        for i in range(min(len(periods), len(ends)))
        if (lo := bounds[i]) is not None and (hi := bounds[i + 1]) is not None and lo < vd and hi > start
    ]
    return v, f"{' and '.join(used)} time-weighted to the 12 months to {vd.isoformat()}"


def company_ntm(forecast: dict[str, Any], inp: dict[str, Any], vd: date | None = None) -> dict[str, Any]:
    """The company's NTM revenue, growth, FCF (before and after SBC), EV today and NTM multiples, each
    labelled with where it comes from. Empty when the model has no revenue."""
    vd = vd or _d(inp.get("valuation_date")) or date.today()
    s = tg.series(forecast, "base", vd)
    if not s:
        return {}
    ends = s["ends"]
    out: dict[str, Any] = {"as_of": vd.isoformat()}
    rows = [
        r
        for r in (((forecast.get("schedules") or {}).get("quarters") or {}).get("base") or {}).get("rows")
        or []
        if _n(r.get("revenue")) is not None
    ]
    if len(rows) >= 4:
        out["revenue"] = sum(_n(r["revenue"]) or 0.0 for r in rows[:4])
        out["revenue_source"] = (
            f"our quarterly forecast, {rows[0]['quarter']}E to {rows[3]['quarter']}E (Stage 4)"
        )
    else:
        out["revenue"] = tg.ntm(s["revenue"], ends, vd)
        out["revenue_source"] = (
            f"our fiscal-year forecast time-weighted to the 12 months from {vd.isoformat()}"
        )
    ltm, ltm_src = _ltm_revenue(forecast, s, vd)
    out["revenue_ltm"], out["revenue_ltm_source"] = ltm, ltm_src
    if out["revenue"] is not None and ltm:
        out["growth"] = out["revenue"] / ltm - 1
    fy = s["revenue"]
    if len(fy) > 2 and fy[1] and fy[2] is not None:
        out["growth_fy"] = fy[2] / fy[1] - 1  # FY1 -> FY2: the basis of terminal 'revenue growth'
    for key, col in (("fcf_pre_sbc", "fcf_pre_sbc"), ("fcf_after_sbc", "fcf_after_sbc"), ("sbc", "sbc")):
        out[key] = tg.ntm(s[col], ends, vd)
    if out.get("fcf_pre_sbc") is None:
        out["fcf_after_sbc"] = tg.ntm(s["fcf"], ends, vd)  # no SBC line: the model's FCF only
    out["fcf_source"] = f"our fiscal-year forecast time-weighted to the 12 months from {vd.isoformat()}"
    if out["revenue"]:
        for key in ("fcf_pre_sbc", "fcf_after_sbc", "sbc"):
            if out.get(key) is not None:
                out[f"{key}_margin"] = out[key] / out["revenue"]
    if out.get("growth") is not None and out.get("fcf_pre_sbc_margin") is not None:
        out["rule_of_40"] = out["growth"] + out["fcf_pre_sbc_margin"]
    price = _n(inp.get("share_price"))
    shares = tg.at_date(s["shares"], ends, vd) or _n((inp.get("bridge") or {}).get("diluted_shares"))
    nd = tg.at_date(s["net_debt"], ends, vd)
    if nd is None:
        nd = tg.bridge_net_debt(inp)
    if price and shares:
        ev = price * shares + nd - tg.other_bridge(inp)
        raw = inp.get("share_price")
        sp: dict[str, Any] = raw if isinstance(raw, dict) else {}
        out.update(
            ev=ev,
            price=price,
            shares=shares,
            net_debt=nd,
            ev_source=f"share price {price:,.2f}"
            + (f" on {sp.get('date')}" if sp.get("date") else "")
            + f" x {shares:,.0f}M diluted shares + net debt {nd:,.0f}M (model)",
        )
        for key, metric in (
            ("ev_ntm_revenue", "revenue"),
            ("ev_ntm_fcf", "fcf_pre_sbc"),
            ("ev_ntm_fcf_after_sbc", "fcf_after_sbc"),
        ):
            m = out.get(metric)
            out[key] = ev / m if m and m > 0 else None
    return out


# ------------------------------------------------------------------ peers
def peer_points(comps: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The peers' figures the SaaS valuation reads, from the Stage 5 comps table (rows in the median):
    EV/NTM revenue and FCF, NTM and FY1->FY2 revenue growth, FCF and SBC margins, each with its basis and
    source. Stored in ``inputs.target.peer_points`` so a saved valuation recomputes the same."""
    c = comps or {}
    src, as_of = str(c.get("source") or ""), str(c.get("as_of") or "")
    out = []
    for r in c.get("rows") or []:
        if not r.get("in_stats", True):
            continue
        trailing = set(r.get("trailing_cols") or [])
        p: dict[str, Any] = {"ticker": r.get("ticker", ""), "source": src, "as_of": as_of}
        for key, col in (("ev_sales", "ev_sales_ntm"), ("ev_fcf", "ev_fcf_ntm")):
            v = _n(r.get(col))
            if v is not None and v > 0:
                p[key] = v
                p[f"{key}_basis"] = "trailing" if col in trailing else "NTM"
        if _n(r.get("revenue_growth_ntm")) is not None:
            p["growth_ntm"] = _n(r["revenue_growth_ntm"])
        if _n(r.get("revenue_fy1")) and _n(r.get("revenue_fy2")) is not None:
            p["growth_fy"] = (_n(r["revenue_fy2"]) or 0.0) / (_n(r["revenue_fy1"]) or 1.0) - 1
        elif _n(r.get("revenue_growth")) is not None:
            p["growth_trailing"] = _n(r["revenue_growth"])  # SEC: the last fiscal year over the one before
        if _n(r.get("fcf_margin_ntm")) is not None:
            p["fcf_margin"], p["fcf_margin_basis"] = _n(r["fcf_margin_ntm"]), "NTM"
        elif _n(r.get("fcf_margin")) is not None:
            p["fcf_margin"], p["fcf_margin_basis"] = _n(r["fcf_margin"]), "trailing"
        if _n(r.get("sbc_margin")) is not None:
            p["sbc_margin"] = _n(r["sbc_margin"])
        out.append(p)
    return out


def _growth_basis(points: list[dict[str, Any]]) -> tuple[str, str]:
    """The peer growth all points share: NTM where enough peers have it, else FY1->FY2, else trailing."""
    for key, label in (
        ("growth_ntm", "NTM revenue growth"),
        ("growth_fy", "revenue growth FY1 to FY2"),
        ("growth_trailing", "revenue growth, last fiscal year (trailing)"),
    ):
        if sum(1 for p in points if p.get(key) is not None) >= min(MIN_REG_PEERS, max(len(points), 1)):
            return key, label
    return "", ""


def _cap(t: str) -> str:
    return t[:1].upper() + t[1:]


def _fit(pts: list[tuple[str, float, float]], x0: float | None) -> dict[str, Any]:
    f = tg.peer_fit([(x, y) for _, x, y in pts], x0)
    f["points"] = [{"ticker": t, "x": x, "y": y} for t, x, y in pts]
    return f


def growth_adjusted(
    points: list[dict[str, Any]], company: dict[str, Any], choice_x: str = ""
) -> dict[str, Any]:
    """EV/NTM revenue against growth and against the Rule of 40 across peers; the fit used, R-squared, the
    peer count and the multiple implied at the company's own figure, with ``usable`` and the reason."""
    gkey, glabel = _growth_basis(points)
    out: dict[str, Any] = {"growth_basis": glabel, "min_peers": MIN_REG_PEERS, "min_r2": MIN_R2}
    if not gkey:
        out.update(
            usable=False, reason="No peer has revenue growth: import a terminal export with NTM revenue."
        )
        return out
    x_company = {
        "growth_ntm": company.get("growth"),
        "growth_fy": company.get("growth_fy"),
        "growth_trailing": None,
    }[gkey]
    if gkey == "growth_trailing":
        out["note"] = "Peers' growth is trailing (SEC filings): the company is not read off a trailing line."
    fits: dict[str, Any] = {}
    g_pts = [
        (p["ticker"], float(p[gkey]), float(p["ev_sales"]))
        for p in points
        if p.get(gkey) is not None and p.get("ev_sales") is not None
    ]
    fits["ntm_growth"] = {**_fit(g_pts, x_company), "x_label": _cap(glabel)}
    r_pts = [
        (p["ticker"], float(p[gkey]) + float(p["fcf_margin"]), float(p["ev_sales"]))
        for p in points
        if p.get(gkey) is not None and p.get("fcf_margin") is not None and p.get("ev_sales") is not None
    ]
    x_r40 = (
        x_company + company["fcf_pre_sbc_margin"]
        if x_company is not None and company.get("fcf_pre_sbc_margin") is not None
        else None
    )
    fits["rule_of_40"] = {**_fit(r_pts, x_r40), "x_label": f"Rule of 40 ({glabel} + FCF margin)"}
    out["fits"] = fits
    pick = choice_x if choice_x in fits else ""
    if not pick:
        scored = [(f.get("r2") or -1.0, k) for k, f in fits.items() if f.get("r2") is not None]
        pick = max(scored)[1] if scored else "ntm_growth"
    f = fits[pick]
    out["x"] = pick
    out["n"] = f.get("n", 0)
    out["r2"] = f.get("r2")
    out["implied"] = f.get("implied")
    trailing = [p["ticker"] for p in points if p.get("ev_sales_basis") == "trailing"]
    reasons = []
    if out["n"] < MIN_REG_PEERS:
        n = out["n"]
        reasons.append(f"only {n} peer{'s have' if n != 1 else ' has'} both figures (needs {MIN_REG_PEERS})")
    if out["r2"] is None or out["r2"] < MIN_R2:
        r2 = "n/a" if out["r2"] is None else f"{out['r2']:.2f}"
        reasons.append(f"the fit is poor (R² {r2}, needs {MIN_R2:.2f})")
    if trailing:
        reasons.append(f"multiples are trailing for {', '.join(trailing[:5])} (import NTM multiples)")
    x_pick = x_company if pick == "ntm_growth" else x_r40
    if gkey == "growth_trailing":
        reasons.append("peers' growth is trailing (SEC filings), so the company is not read off the line")
    elif x_pick is None:
        reasons.append("the company's own growth or FCF margin is missing")
    elif out["implied"] is not None and out["implied"] <= 0:
        reasons.append("the line implies a multiple at or below zero")
    if out["implied"] is None and not reasons:
        reasons.append("the line gives no multiple for the company")
    out["usable"] = not reasons
    out["reason"] = (
        f"{'Rule of 40' if pick == 'rule_of_40' else _cap(glabel)}: {out['n']} peers, R² "
        f"{out['r2']:.2f}, implied {out['implied']:.1f}x EV/NTM revenue."
        if not reasons
        else "Shown, not used as the main method: " + "; ".join(reasons) + "."
    )
    return out


# ------------------------------------------------------------------ SaaS DCF
def _case_lines(forecast: dict[str, Any], case: str) -> dict[str, Any]:
    s = tg.series(forecast, case)
    if not s:
        return {}
    idx = [i for i in range(1, len(s["periods"])) if s["revenue"][i] is not None and s["fcf"][i] is not None]
    if not idx:
        return {}
    return {
        "periods": [s["periods"][i] for i in idx],
        "revenue": [float(s["revenue"][i]) for i in idx],  # type: ignore[arg-type]
        "fcf_after": [
            float(s["fcf_after_sbc"][i] if s["fcf_after_sbc"][i] is not None else s["fcf"][i])  # type: ignore[arg-type]
            for i in idx
        ],
        "sbc": [float(s["sbc"][i] or 0.0) for i in idx],
        "base_revenue": s["revenue"][0],
        "has_sbc": any(s["sbc"][i] is not None for i in idx),
    }


def terminal_margin(
    points: list[dict[str, Any]],
    inp: dict[str, Any],
    last_margin: float,
    last_sbc_pct: float,
    last_period: str,
) -> dict[str, Any]:
    """The terminal FCF margin after SBC: the analyst's, else mature peers' median FCF margin less their own
    SBC (peers growing under ``MATURE_GROWTH`` with a positive FCF margin and an SBC figure: a peer whose
    filings give no SBC is left out and named, never counted as zero SBC). With fewer than ``MIN_MATURE``
    such peers there is no terminal margin (``value`` None) and the source says why: the high-growth DCF then
    waits for one rather than holding the last forecast year's margin, which for a company still scaling
    is no terminal margin at all. ``last_margin`` is kept for the note."""
    st = settings(inp)
    if st["terminal_margin"] is not None:
        return {"value": st["terminal_margin"], "source": "analyst (Stage 5 SaaS settings)"}
    gkey, _ = _growth_basis(points)
    mature = [
        p
        for p in points
        if p.get("fcf_margin") is not None
        and p["fcf_margin"] > 0
        and gkey
        and p.get(gkey) is not None
        and p[gkey] < MATURE_GROWTH
    ]
    no_sbc = [p["ticker"] for p in mature if p.get("sbc_margin") is None]
    usable = [p for p in mature if p.get("sbc_margin") is not None]
    left = f"; left out, no SBC in their filings: {', '.join(no_sbc)}" if no_sbc else ""
    trailing = any(p.get("fcf_margin_basis") == "trailing" for p in usable)
    basis = "trailing, from the peers' latest 10-Ks" if trailing else "NTM"
    if len(usable) >= MIN_MATURE:
        pre = median(p["fcf_margin"] for p in usable)
        own = median(p["sbc_margin"] for p in usable)
        sbc, how = (
            (st["terminal_sbc_pct"], "analyst's terminal SBC")
            if st["terminal_sbc_pct"] is not None
            else (own, "their median SBC")
        )
        names = ", ".join(p["ticker"] for p in usable[:6])
        return {
            "value": pre - sbc,
            "source": f"mature peers' median FCF margin {pre:.1%} ({names}; growth under "
            f"{MATURE_GROWTH:.0%}; {basis}) less {sbc:.1%} SBC ({how}){left}",
            "peers": [p["ticker"] for p in usable],
        }
    have = ", ".join(p["ticker"] for p in usable) or "none"
    return {
        "value": None,
        "source": f"no terminal margin: {len(usable)} mature peer{'' if len(usable) == 1 else 's'} with an "
        f"FCF margin and SBC ({have}; growth under {MATURE_GROWTH:.0%}), at least {MIN_MATURE} needed{left}. "
        f"Our {last_period} FCF margin after SBC ({last_margin:.1%}) is not a terminal margin for a company "
        "still scaling: enter one in the SaaS settings, or add mature peers or a terminal export",
    }


def saas_dcf(
    forecast: dict[str, Any],
    inp: dict[str, Any],
    rates: dict[str, float],
    case: str = "base",
    points: list[dict[str, Any]] | None = None,
    margin_override: float | None = None,
    growth_override: float | None = None,
) -> dict[str, Any]:
    """The SaaS DCF of one case: explicit years from the model, a fade for high growth, SBC counted once.
    Returns {per_share, ev, rows, terminal, treatment, sbc_note, fade_years, ...} or {note}."""
    from erw.engine import valuation as val

    lines = _case_lines(forecast, case)
    if not lines:
        return {"note": "No free cash flow in the Stage 4 forecast for this case."}
    st = settings(inp)
    treat = st["sbc_treatment"]
    g_t = growth_override if growth_override is not None else (_n(inp.get("terminal_growth")) or 0.0)
    periods, rev = list(lines["periods"]), list(lines["revenue"])
    fcf_after, sbc = list(lines["fcf_after"]), list(lines["sbc"])
    prev = [lines["base_revenue"], *rev[:-1]]
    growth = [r / p - 1 if p else 0.0 for r, p in zip(rev, prev, strict=True)]
    m_last = fcf_after[-1] / rev[-1] if rev[-1] else 0.0
    sbc_pct = sbc[-1] / rev[-1] if rev[-1] else 0.0
    tm = terminal_margin(points or [], inp, m_last, sbc_pct, periods[-1])
    if margin_override is not None:
        tm = {"value": margin_override, "source": "sensitivity"}
    high = growth[0] >= HIGH_GROWTH
    if high and tm["value"] is None:
        return {"note": f"SaaS DCF not valued: {tm['source']}.", "terminal_margin": tm, "case": case}
    if tm["value"] is None:  # no fade below HIGH_GROWTH: the terminal value is on the last forecast year
        tm = {
            "value": m_last,
            "source": f"our {periods[-1]} FCF margin after SBC (growth below {HIGH_GROWTH:.0%}: the terminal "
            "value is on the last Stage 4 year)",
        }
    n_fade = max(FADE_HORIZON - len(periods), 0) if high else 0
    g_last = growth[-1]
    last_year = int(periods[-1][2:6]) if periods[-1][2:6].isdigit() else None
    for k in range(1, n_fade + 1):
        w = k / n_fade
        g = g_last + (g_t - g_last) * w
        m = m_last + (tm["value"] - m_last) * w
        r = rev[-1] * (1 + g)
        rev.append(r)
        fcf_after.append(r * m)
        s_pct = sbc_pct + ((st["terminal_sbc_pct"] or sbc_pct) - sbc_pct) * w
        sbc.append(r * s_pct)
        growth.append(g)
        periods.append(f"FY{last_year + k}E" if last_year else f"Fade {k}")
    # SBC counted once: deduct = FCF after SBC on today's shares; dilute = FCF before SBC and the shares
    # SBC issues at today's price, the terminal value after SBC
    price = _n(inp.get("share_price"))
    shares0 = _n((inp.get("bridge") or {}).get("diluted_shares"))
    if treat == "dilute" and not price:
        treat = "deduct"
    flows = [f + s for f, s in zip(fcf_after, sbc, strict=True)] if treat == "dilute" else list(fcf_after)
    base = (forecast.get("schedules") or {}).get("base") or {}
    vd = _d(inp.get("valuation_date")) or date.today()
    mid = bool(inp.get("mid_year", True))
    times = val.timing(val.year_ends(_d(base.get("fy_end")), len(periods)), vd, mid)
    w_, tw = rates["wacc"], rates["terminal_wacc"]
    path = val.CasePath(periods, rev, flows, [0.0] * len(rev), flows, flows, lines["base_revenue"])
    d = val.dcf(path, w_, tw, g_t, 0.0, "ev_ebit", times, mid)
    if treat == "dilute":
        # terminal value on FCF after SBC (the last year's), replacing the before-SBC perpetuity
        tv = fcf_after[-1] * (1 + g_t) / (tw - g_t) if tw > g_t else math.nan
        t_n = times[-1][2]
        pv_tv = tv * (1 + w_) ** -((max(t_n - 0.5, 0.0)) if mid else t_n)
        ev = d["pv_fcf"] + pv_tv
        new_shares = sum(s * fr for s, (fr, _t, _e) in zip(sbc, times, strict=True)) / price if price else 0.0
        shares = (shares0 or 0.0) + new_shares
    else:
        tv, pv_tv, ev = d["perpetuity"]["tv"], d["perpetuity"]["pv_tv"], d["perpetuity"]["ev"]
        new_shares, shares = 0.0, shares0 or 0.0
    equity = val.equity_value(ev, val.bridge_items(inp)) if math.isfinite(ev) else math.nan
    per_share = equity / shares if shares and math.isfinite(equity) else None
    sbc_note = (
        "SBC deducted: free cash flow is after stock-based compensation (the model starts from GAAP "
        "operating income), and the share count is today's diluted shares, with no future dilution."
        if treat == "deduct"
        else f"SBC as dilution: free cash flow before SBC in the forecast years, and the {new_shares:,.0f}M "
        f"shares that SBC issues at today's price ({price or 0:,.2f}) added to {shares0 or 0:,.0f}M diluted "
        "shares; "
        "the terminal value deducts SBC (a perpetuity of new shares cannot be counted)."
    )
    rows = [
        {
            "period": p,
            "revenue": r,
            "growth": g,
            "fcf": f,
            "fcf_margin": f / r if r else None,
            "sbc": s,
            "fade": i >= len(lines["periods"]),
            "pv": row.get("pv"),
        }
        for i, (p, r, g, f, s, row) in enumerate(
            zip(periods, rev, growth, flows, sbc, d["schedule"], strict=True)
        )
    ]
    return {
        "case": case,
        "treatment": treat,
        "sbc_note": sbc_note,
        "explicit_years": len(lines["periods"]),
        "fade_years": n_fade,
        "fade_note": (
            f"{lines['periods'][0]} growth {growth[0]:.1%}: valued over {len(periods)} years. After "
            f"{lines['periods'][-1]} growth fades from {g_last:.1%} to {g_t:.1%} over {n_fade} years "
            f"(to {periods[-1]}) and the FCF margin after SBC moves from {m_last:.1%} to {tm['value']:.1%}."
            + (
                f" The Stage 4 forecast already brings growth to {g_last:.1%} by {lines['periods'][-1]}: "
                "a company growing this fast usually keeps growing faster for longer (lengthen the growth "
                "path in Stage 4 if the business supports it)."
                if g_last <= g_t + 0.01
                else ""
            )
            if n_fade
            else f"{lines['periods'][0]} growth {growth[0]:.1%} is below {HIGH_GROWTH:.0%}: valued over the "
            f"Stage 4 years, terminal value on the {lines['periods'][-1]} FCF margin after SBC "
            f"{m_last:.1%}."
        ),
        "terminal_margin": tm,
        "terminal_growth": g_t,
        "wacc": w_,
        "terminal_wacc": tw,
        "rows": rows,
        "pv_fcf": d["pv_fcf"],
        "tv": tv,
        "pv_tv": pv_tv,
        "ev": ev,
        "tv_share": pv_tv / ev if ev and math.isfinite(ev) else None,
        "equity": equity,
        "shares": shares,
        "new_shares": new_shares,
        "per_share": per_share,
    }


def dcf_grid(
    forecast: dict[str, Any], inp: dict[str, Any], rates: dict[str, float], points: list[dict[str, Any]]
) -> dict[str, Any]:
    """SaaS DCF value per share: terminal FCF margin (rows) x terminal growth (columns), base case."""
    base = saas_dcf(forecast, inp, rates, "base", points)
    if base.get("per_share") is None:
        return {}
    m0, g0 = base["terminal_margin"]["value"], base["terminal_growth"]
    grid: dict[str, Any] = {}
    for dm in (-0.05, -0.025, 0.0, 0.025, 0.05):
        row: dict[str, Any] = {}
        for dg in (-0.01, -0.005, 0.0, 0.005, 0.01):
            g = g0 + dg
            if g >= rates["terminal_wacc"]:
                row[f"g {g:.1%}"] = None
                continue
            v = saas_dcf(forecast, inp, rates, "base", points, m0 + dm, g).get("per_share")
            row[f"g {g:.1%}"] = round(v, 2) if v is not None else None
        grid[f"margin {m0 + dm:.1%}"] = row
    return {
        "title": "SaaS DCF value per share: terminal FCF margin after SBC (rows) x terminal growth "
        "(columns), base case",
        "grid": grid,
    }


# ------------------------------------------------------------------ the payload block
def block(
    forecast: dict[str, Any], inp: dict[str, Any], rates: dict[str, float], stage: dict[str, Any] | None
) -> dict[str, Any]:
    """``payload["saas"]``: stage, NTM multiples (company and peers), growth-adjusted fit, SaaS DCF per
    case and its sensitivity. Empty for a company without a software valuation stage."""
    if not stage:
        return {}
    vd = _d(inp.get("valuation_date")) or date.today()
    points = list(((inp.get("target") or {}).get("peer_points")) or [])
    company = company_ntm(forecast, inp, vd)
    gkey, glabel = _growth_basis(points)
    keep = ("ticker", "ev_sales", "ev_sales_basis", "ev_fcf", "ev_fcf_basis", "fcf_margin")
    peers_ntm = [{**{k: p.get(k) for k in keep}, "growth": p.get(gkey) if gkey else None} for p in points]
    med = {}
    for key in ("ev_sales", "ev_fcf"):
        vals = [p[key] for p in points if p.get(key) is not None and p.get(f"{key}_basis") == "NTM"]
        if vals:
            med[key] = {"median": median(vals), "n": len(vals)}
    src = next((p.get("source") for p in points if p.get("source")), "")
    as_of = next((p.get("as_of") for p in points if p.get("as_of")), "")
    reg = growth_adjusted(points, company, settings(inp)["regression_x"])
    dcfs = {c: saas_dcf(forecast, inp, rates, c, points) for c in (forecast.get("statements") or {})}
    out: dict[str, Any] = {
        "stage": stage,
        "settings": settings(inp),
        "company_ntm": company,
        "peers_ntm": peers_ntm,
        "peer_growth_basis": glabel,
        "peer_medians": med,
        "peer_source": f"{src} as of {as_of}" if src and as_of and as_of not in src else src,
        "regression": reg,
        "dcf": {c: v for c, v in dcfs.items() if v},
    }
    grid = dcf_grid(forecast, inp, rates, points)
    if grid:
        out["dcf_sensitivity"] = grid
    return out


def dcf_value(saas: dict[str, Any] | None, case: str = "base") -> float | None:
    v = (((saas or {}).get("dcf") or {}).get(case) or {}).get("per_share")
    return float(v) if isinstance(v, int | float) and math.isfinite(v) else None
