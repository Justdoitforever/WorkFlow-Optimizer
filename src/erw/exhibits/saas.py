"""Software and SaaS exhibits: the charts sell-side software analysts put in a note.

* ``saas_arr_bridge``: ARR bridge, opening -> new / expansion / churn (or net new) -> closing, by year;
* ``saas_retention``: net revenue retention and current RPO growth, where the company reports them;
* ``saas_rule_of_40``: NTM growth against FCF margin across peers, with the 40% line;
* ``saas_ev_ntm_growth``: EV/NTM revenue against growth (or the Rule of 40) with the regression line;
* ``saas_margin_bridge``: operating margin, last reported year to last forecast year, by cost line;
* ``saas_fcf_sbc``: free cash flow before and after stock-based compensation.

Each reads only the run's approved stages: Stage 4's ``schedules.saas`` (SaaS template) or the Stage 3 KPIs
it lists, and Stage 5's ``saas`` block. An exhibit whose data the company does not report does not apply, and
:func:`left_out` says which and why, so the report can note it.
"""

from __future__ import annotations

import math
import re
from typing import Any

import plotly.graph_objects as go

from erw.engine import target as tg
from erw.exhibits import style as S
from erw.exhibits.data import ReportData, short_year

OURS = "our estimates"


def _f(v: Any) -> float | None:
    if isinstance(v, dict):
        v = v.get("value")
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return float(v) if math.isfinite(v) else None


def _lc(t: str) -> str:
    """Lower-case the first letter unless the word is an acronym ("NTM revenue growth" stays)."""
    return t[:1].lower() + t[1:] if t[1:2].islower() else t


def _pct(v: float | None, digits: int = 0) -> str:
    return "n/a" if v is None else f"{v:.{digits}%}"


def _money(v: float | None) -> str:
    if v is None:
        return "n/a"
    sign = "-" if v < 0 else ""
    return f"{sign}${abs(v) / 1000:,.1f}bn" if abs(v) >= 1000 else f"{sign}${abs(v):,.0f}m"


def _src(*parts: str) -> str:
    return "Source: " + "; ".join(p for p in parts if p) + "."


def saas_block(d: ReportData) -> dict[str, Any]:
    """Stage 5's software valuation block, {} for any other company."""
    s = d.valuation.get("saas")
    return s if isinstance(s, dict) else {}


def _sched(d: ReportData) -> dict[str, Any]:
    """The Stage 4 SaaS template's ARR, retention and cRPO: ``schedules.saas`` when the model writes one,
    else read from the template's ``statements.base.saas`` block (lists aligned with the statement's periods,
    index 0 the reported base year)."""
    s = (d.forecast.get("schedules") or {}).get("saas")
    if isinstance(s, dict):
        return s
    st = (d.forecast.get("statements") or {}).get("base") or {}
    sa = st.get("saas") if isinstance(st, dict) else None
    out = _from_statement(st, sa) if isinstance(sa, dict) else {}
    facts = ((d.forecast.get("schedules") or {}).get("base") or {}).get("saas")
    return _with_reported_years(out, facts) if isinstance(facts, dict) else out


def _by_year(fact: Any) -> dict[str, float]:
    """A template KPI's reported year-end values ({label, line, by_year {"FY2026": v}, ...})."""
    by = fact.get("by_year") if isinstance(fact, dict) else None
    return (
        {str(p): v for p, x in (by or {}).items() if (v := _f(x)) is not None} if isinstance(by, dict) else {}
    )


def _with_reported_years(out: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    """Add the template's reported KPI years (``schedules.base.saas``): NRR and cRPO trends when the statement
    gives fewer than two reported points, and ARR year ends before the base year ahead of the roll-forward
    (net new ARR between them is the change in reported ARR)."""
    from erw.exhibits import outlook as ol

    out = dict(out)
    for key in ("nrr", "crpo"):
        by = _by_year(facts.get(key))
        if len(by) >= 2 and len(out.get(key) or {}) < 2:
            out[key] = by
    arr, by = out.get("arr"), _by_year(facts.get("arr"))
    if isinstance(arr, dict) and arr.get("periods") and by:
        first = ol.period_key(str(arr["periods"][0]))
        before = sorted((p for p in by if ol.period_key(p) < first), key=ol.period_key)
        if before:
            n = len(before)
            levels = [by[p] for p in before]
            closing0 = (arr.get("closing") or [None])[0]
            net = [None, *[b - a for a, b in zip(levels, levels[1:], strict=False)]]
            nn = list(arr.get("net_new") or [None] * len(arr["periods"]))
            if nn and nn[0] is None and closing0 is not None:
                nn[0] = closing0 - levels[-1]
            pad = [None] * n
            out["arr"] = {
                **arr,
                "periods": before + list(arr["periods"]),
                "opening": pad + list(arr.get("opening") or []),
                "new": pad + list(arr.get("new") or []),
                "expansion": pad + list(arr.get("expansion") or []),
                "churn": pad + list(arr.get("churn") or []),
                "net_new": net + nn,
                "closing": levels + list(arr.get("closing") or []),
                "reported": [True] * n + list(arr.get("reported") or []),
                "source": "company reports approved in Stage 3 and the Stage 4 SaaS template",
            }
    return out


def _from_statement(st: dict[str, Any], sa: dict[str, Any]) -> dict[str, Any]:
    """The template's statement block in the shape the exhibits read. NRR and cRPO keep reported years only
    (a modelled retention is not a reported trend), and only when they give two or more points: fewer leave
    the Stage 3 KPI history in charge."""
    periods = [str(p) for p in st.get("periods") or []]
    n = len(periods)
    if not n:
        return {}

    def col(block: dict[str, Any], k: str) -> list[Any]:
        return (list(block.get(k) or []) + [None] * n)[:n]

    out: dict[str, Any] = {}
    arr = sa.get("arr") or {}
    if any(_f(v) is not None for v in col(arr, "ending")):
        out["arr"] = {
            "periods": periods,
            "opening": col(arr, "beginning"),
            "new": col(arr, "new"),
            "expansion": col(arr, "expansion"),
            "churn": col(arr, "churn"),
            "net_new": col(arr, "net_new"),
            "closing": col(arr, "ending"),
            "reported": [not p.endswith("E") for p in periods],
            "source": "Stage 4 SaaS template (ARR roll-forward)",
        }
    reported = [i for i, p in enumerate(periods) if not p.endswith("E")]
    for key, block, k in (("nrr", arr, "nrr"), ("crpo", sa.get("rpo") or {}, "crpo")):
        vals = col(block, k)
        pts = {periods[i]: v for i in reported if (v := _f(vals[i])) is not None}
        if len(pts) >= 2:
            out[key] = pts
    return out


# ------------------------------------------------------------------ KPI series (Stage 4 template / Stage 3)
def _kpi(d: ReportData, family: str, current: bool | None = None) -> list[tuple[str, float]]:
    """A Stage 3 KPI's reported points (period, value), oldest first, from the KPIs Stage 4 lists.
    ``current``: for RPO, True = current RPO only ("cRPO", "current RPO"), False = total RPO only."""
    from erw.exhibits import outlook as ol
    from erw.ingest import kpi_vocab

    for k in ol.kpis(d.forecast, d.kpis) or []:
        fam = kpi_vocab.family_of(k.label) or kpi_vocab.family_of(k.line)
        if fam is None or fam.key != family:
            continue
        is_current = bool(re.search(r"crpo|current", f"{k.label} {k.line}", re.I))
        if current is None or current == is_current:
            return list(k.history)
    return []


def _keyed(block: Any) -> list[tuple[str, float]]:
    """{"FY2025": {"value": ..}} or {"FY2025": ..} -> [(period, value)] in period order."""
    from erw.exhibits import outlook as ol

    if not isinstance(block, dict):
        return []
    pts = [(str(p), v) for p, x in block.items() if (v := _f(x)) is not None]
    return sorted(pts, key=lambda pv: ol.period_key(pv[0]))


def arr_rows(d: ReportData) -> dict[str, Any]:
    """{periods, closing, net_new, new, expansion, churn, n_hist, source}: the Stage 4 SaaS template's ARR
    roll-forward, else the reported year-end ARR (Stage 3) with net new ARR as the change."""
    arr = _sched(d).get("arr") or {}
    periods = [str(p) for p in arr.get("periods") or []]
    if periods and arr.get("closing"):
        n = len(periods)

        def col(k: str) -> list[float | None]:
            return [_f(v) for v in ((arr.get(k) or []) + [None] * n)[:n]]

        closing, net_new = col("closing"), col("net_new")
        if not any(v is not None for v in net_new):
            diffs: list[float | None] = [
                (b - a) if a is not None and b is not None else None
                for a, b in zip(closing, closing[1:], strict=False)
            ]
            net_new = [None, *diffs]
        rep = list(arr.get("reported") or [])
        n_hist = sum(1 for x in rep if x) if rep else sum(1 for p in periods if not p.endswith("E"))
        return {
            "periods": [short_year(p) for p in periods],
            "closing": closing,
            "net_new": net_new,
            "new": col("new") if arr.get("new") else col("gross_new"),
            "expansion": col("expansion"),
            "churn": col("churn"),
            "n_hist": n_hist,
            "source": str(arr.get("source") or "Stage 4 ARR roll-forward"),
        }
    pts = [(p, v) for p, v in _kpi(d, "kpi.arr") if not p.upper().startswith("Q")]
    if len(pts) < 2:
        return {}
    levels = [float(v) for _, v in pts]
    net: list[float | None] = [None]
    net += [b - a for a, b in zip(levels, levels[1:], strict=False)]
    return {
        "periods": [short_year(p) for p, _ in pts],
        "closing": levels,
        "net_new": net,
        "new": [],
        "expansion": [],
        "churn": [],
        "n_hist": len(pts),
        "source": "company reports approved in Stage 3 (ARR at each fiscal year end)",
    }


def _arr_applies(d: ReportData) -> str | None:
    r = arr_rows(d)
    if not r or sum(v is not None for v in r["net_new"]) < 2:
        return None
    return f"ARR reported for {r['n_hist']} year ends" + (
        " and modelled in Stage 4" if len(r["periods"]) > r["n_hist"] else ""
    )


def _arr_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    r = arr_rows(d)
    x = r["periods"]
    fig = go.Figure()
    parts = [("new", "New ARR", S.BLUE), ("expansion", "Expansion", S.TEAL), ("churn", "Churn", S.DOWN)]
    split = all(any(v is not None for v in r.get(k) or []) for k in ("new", "churn"))
    if split:
        for k, name, color in parts:
            vals = r.get(k) or []
            if any(v is not None for v in vals):
                ys = [(-abs(v) if k == "churn" else v) if v is not None else None for v in vals]
                fig.add_bar(
                    x=x, y=ys, name=name, marker_color=color, hovertemplate="%{x}: %{y:,.0f}<extra></extra>"
                )
        fig.update_layout(barmode="relative")
    else:
        fig.add_bar(
            x=x,
            y=r["net_new"],
            name="Net new ARR",
            marker_color=[S.BLUE if i < r["n_hist"] else S.fade(S.BLUE) for i in range(len(x))],
            hovertemplate="%{x}: %{y:,.0f}<extra></extra>",
        )
    fig.add_scatter(
        x=x,
        y=r["closing"],
        name="Ending ARR (rhs)",
        yaxis="y2",
        mode="lines+markers",
        line={"color": S.ORANGE, "width": 2},
        hovertemplate="%{x}: %{y:,.0f}<extra></extra>",
    )
    S.apply(fig, y_title="$m", y2_title="Ending ARR, $m")
    # the year analysts lead with: our next forecast year against the last reported one, else the last
    # reported year (a year five out is in the chart, not the headline)
    have = [i for i, v in enumerate(r["net_new"]) if v is not None]
    nxt = [i for i in have if i >= r["n_hist"]]
    last = nxt[0] if nxt else max(have)
    prev = next((i for i in range(last - 1, -1, -1) if r["net_new"][i] is not None), None)
    text = f"Net new ARR of {_money(r['net_new'][last])} in {x[last]}"
    if prev is not None and r["net_new"][prev]:
        text += f", {r['net_new'][last] / r['net_new'][prev] - 1:+.0%} on {x[prev]}"
    if r["closing"][last] is not None:
        text += f", taking ending ARR to {_money(r['closing'][last])}"
    fc = len(x) > r["n_hist"]
    return Built(
        fig=fig,
        takeaway=text,
        units="$m; "
        + ("new, expansion and churn" if split else "net new ARR = change in ending ARR")
        + ("; reported, then our base case" if fc else ""),
        source=_src(r["source"], f"{OURS} (Stage 4)" if fc else ""),
    )


# ------------------------------------------------------------------ retention and cRPO
def retention(d: ReportData) -> dict[str, Any]:
    """{nrr: [(period, value)], crpo_growth: [(period, growth)], sources}: from the SaaS template, else the
    Stage 3 KPIs. cRPO growth is year on year, a quarter against the same quarter a year earlier."""
    from erw.exhibits import outlook as ol

    sch = _sched(d)
    nrr = _keyed(sch.get("nrr")) or _kpi(d, "kpi.net_revenue_retention")
    nrr = [(p, v / 100 if v > 3 else v) for p, v in nrr]  # 119 (%) -> 1.19
    crpo = _keyed(sch.get("crpo"))
    if not crpo:
        crpo = _kpi(d, "kpi.crpo") or _kpi(d, "kpi.rpo", current=True)
    by = dict(crpo)
    growth = []
    for p, v in crpo:
        q, fy = ol.period_key(p)[1], ol.period_key(p)[0]
        prior = next((pv for pp, pv in by.items() if ol.period_key(pp) == (fy - 1, q)), None)
        if prior:
            growth.append((p, v / prior - 1))
    return {"nrr": nrr, "crpo_growth": growth}


def _ret_applies(d: ReportData) -> str | None:
    r = retention(d)
    got = [
        n
        for n, k in (("net revenue retention", "nrr"), ("current RPO growth", "crpo_growth"))
        if len(r[k]) >= 2
    ]
    if not got:
        return None
    return " and ".join(got) + " reported"


def _ret_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits import outlook as ol
    from erw.exhibits.catalog import Built

    r = retention(d)
    fig = go.Figure()
    bits, notes = [], []
    if len(r["nrr"]) >= 2:
        fig.add_scatter(
            x=[ol.short_period(p) for p, _ in r["nrr"]],
            y=[v for _, v in r["nrr"]],
            name="Net revenue retention",
            mode="lines+markers",
            line={"color": S.BLUE, "width": 2},
            hovertemplate="%{x}: %{y:.0%}<extra></extra>",
        )
        (p0, v0), (p1, v1) = r["nrr"][0], r["nrr"][-1]
        bits.append(
            f"net revenue retention {_pct(v1)} in {ol.short_period(p1)}, "
            f"from {_pct(v0)} in {ol.short_period(p0)}"
        )
    else:
        notes.append("Net revenue retention: not reported.")
    if r["crpo_growth"]:  # one year-on-year point is still a reported fact: drawn as a marker
        fig.add_scatter(
            x=[ol.short_period(p) for p, _ in r["crpo_growth"]],
            y=[v for _, v in r["crpo_growth"]],
            name="Current RPO growth y/y (rhs)",
            yaxis="y2",
            mode="lines+markers" if len(r["crpo_growth"]) >= 2 else "markers",
            line={"color": S.ORANGE, "width": 2},
            hovertemplate="%{x}: %{y:.0%}<extra></extra>",
        )
        p, v = r["crpo_growth"][-1]
        bits.append(f"current RPO {v:+.0%} y/y in {ol.short_period(p)}")
    else:
        notes.append("Current RPO: not reported for a year-on-year comparison.")
    S.apply(fig, y_title="Net revenue retention", y2_title="cRPO growth y/y")
    fig.update_yaxes(tickformat=".0%")
    text = "; ".join(bits)
    return Built(
        fig=fig,
        takeaway=text[:1].upper() + text[1:],
        units="%; as reported by the company",
        source=_src(
            "company reports approved in Stage 3" + (" and the Stage 4 SaaS template" if _sched(d) else "")
        ),
        note=" ".join(notes),
    )


# ------------------------------------------------------------------ Rule of 40 and the growth regression
def _r40_points(d: ReportData) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    sa = saas_block(d)
    pts = [
        p
        for p in sa.get("peers_ntm") or []
        if _f(p.get("growth")) is not None and _f(p.get("fcf_margin")) is not None
    ]
    return pts, sa.get("company_ntm") or {}


def _r40_applies(d: ReportData) -> str | None:
    pts, c = _r40_points(d)
    if len(pts) < 3 or c.get("growth") is None or c.get("fcf_pre_sbc_margin") is None:
        return None
    return f"{len(pts)} peers with NTM growth and FCF margin (Stage 5)"


def _r40_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    pts, c = _r40_points(d)
    xs, ys = [float(p["growth"]) for p in pts], [float(p["fcf_margin"]) for p in pts]
    gx, gy = float(c["growth"]), float(c["fcf_pre_sbc_margin"])
    fig = go.Figure(
        go.Scatter(
            x=xs,
            y=ys,
            mode="markers+text",
            text=[str(p.get("ticker") or "") for p in pts],
            textposition="top center",
            textfont={"size": 9, "color": S.MUTED},
            marker={"color": S.BLUE, "size": 8},
            name="Peers",
            cliponaxis=False,
            hovertemplate="%{text}: growth %{x:.0%}, FCF margin %{y:.0%}<extra></extra>",
        )
    )
    lo, hi = min([*xs, gx, 0.0]), max([*xs, gx]) * 1.1
    fig.add_scatter(
        x=[lo, hi],
        y=[0.40 - lo, 0.40 - hi],
        mode="lines",
        line={"color": S.FAINT, "dash": "dash", "width": 1.2},
        name="Rule of 40 (growth + FCF margin = 40%)",
        hoverinfo="skip",
    )
    fig.add_scatter(
        x=[gx],
        y=[gy],
        mode="markers+text",
        text=[d.ticker or "Company"],
        textposition="bottom center",
        textfont={"size": 10, "color": S.ORANGE},
        marker={"color": S.ORANGE, "size": 11, "symbol": "diamond"},
        name=d.ticker or "Company",
        hovertemplate="%{x:.0%} growth, %{y:.0%} FCF margin<extra></extra>",
    )
    S.apply(fig, x_title="NTM revenue growth", y_title="NTM FCF margin (before SBC)")
    fig.update_xaxes(tickformat=".0%")
    fig.update_yaxes(tickformat=".0%")
    score = gx + gy
    peers = sorted(x + y for x, y in zip(xs, ys, strict=True))
    med = (
        peers[len(peers) // 2]
        if len(peers) % 2
        else (peers[len(peers) // 2 - 1] + peers[len(peers) // 2]) / 2
    )
    text = f"Rule of 40 score of {score:.0%} ({gx:.0%} growth + {gy:.0%} FCF margin), " + (
        f"in line with the peer median of {med:.0%}"
        if abs(score - med) < 0.01
        else f"{'above' if score > med else 'below'} the peer median of {med:.0%}"
    )
    sa = saas_block(d)
    return Built(
        fig=fig,
        takeaway=text,
        units="%; NTM revenue growth and FCF margin before SBC, the basis peers' FCF is quoted on",
        source=_src(
            str(sa.get("peer_source") or "peer data in Stage 5"), f"{OURS} (Stage 4 model for the company)"
        ),
    )


def _reg(d: ReportData) -> tuple[dict[str, Any], dict[str, Any]] | None:
    reg = saas_block(d).get("regression") or {}
    f = (reg.get("fits") or {}).get(reg.get("x") or "")
    if not f or len(f.get("points") or []) < 3 or _f(f.get("slope")) is None:
        return None
    return reg, f


def _reg_applies(d: ReportData) -> str | None:
    got = _reg(d)
    if got is None:
        return None
    reg, f = got
    xl = _lc(str(f.get("x_label") or "growth"))
    return f"{len(f['points'])} peers' EV/NTM revenue against {xl} (Stage 5)"


def _reg_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    got = _reg(d)
    assert got is not None
    reg, f = got
    pts = f["points"]
    xs = [float(p["x"]) for p in pts]
    fig = go.Figure(
        go.Scatter(
            x=xs,
            y=[float(p["y"]) for p in pts],
            mode="markers+text",
            text=[str(p.get("ticker") or "") for p in pts],
            textposition="top center",
            textfont={"size": 9, "color": S.MUTED},
            marker={"color": S.BLUE, "size": 8},
            name="Peers",
            cliponaxis=False,
            hovertemplate="%{text}: %{x:.0%}, %{y:.1f}x<extra></extra>",
        )
    )
    x0, implied = _f(f.get("x0")), _f(f.get("implied"))
    lo, hi = min([*xs, *([x0] if x0 is not None else [])]), max([*xs, *([x0] if x0 is not None else [])])
    a, k = float(f.get("intercept") or 0.0), float(f["slope"])
    r2 = _f(f.get("r2"))
    fig.add_scatter(
        x=[lo, hi],
        y=[a + k * lo, a + k * hi],
        mode="lines",
        line={"color": S.FAINT, "dash": "dash", "width": 1.2},
        name=f"Fit: R² {r2:.2f}, {len(pts)} peers" if r2 is not None else "Fit",
        hoverinfo="skip",
    )
    if x0 is not None and implied is not None:
        fig.add_scatter(
            x=[x0],
            y=[implied],
            mode="markers+text",
            text=[d.ticker or "Company"],
            textposition="bottom center",
            textfont={"size": 10, "color": S.ORANGE},
            marker={"color": S.ORANGE, "size": 11, "symbol": "diamond"},
            name=f"{d.ticker or 'Company'} on the line",
            hovertemplate="%{x:.0%}: %{y:.1f}x<extra></extra>",
        )
    xl = str(f.get("x_label") or "Growth")
    S.apply(fig, x_title=xl, y_title="EV / NTM revenue, x")
    fig.update_xaxes(tickformat=".0%")
    text = f"EV/NTM revenue rises {k / 100:.2f}x per point of {_lc(xl)} across {len(pts)} peers"
    if k <= 0:
        text = f"Across {len(pts)} peers, EV/NTM revenue does not rise with {_lc(xl)}"
    if x0 is not None and implied is not None:
        text += f"; at our {x0:.0%} the line implies {implied:.1f}x"
    sa = saas_block(d)
    return Built(
        fig=fig,
        takeaway=text,
        units=f"x; least-squares line, R² {r2:.2f}" if r2 is not None else "x; least-squares line",
        source=_src(
            str(sa.get("peer_source") or "peer data in Stage 5"), f"{OURS} (Stage 4 model for the company)"
        ),
        note="" if reg.get("usable") else str(reg.get("reason") or ""),
    )


# ------------------------------------------------------------------ operating margin bridge
COST_LINES = (("rd", "R&D"), ("sga", "Sales, marketing and G&A"), ("other_opex", "Other operating costs"))


def margin_bridge(d: ReportData) -> dict[str, Any]:
    """{start, end, steps: [(label, change)], from, to}: operating margin from the last reported year to the
    last forecast year, by gross margin and each operating cost line (as % of revenue), else total opex."""
    st = d.statement("base")
    inc = st.get("income_statement") or {}
    periods = list(st.get("periods") or [])
    rev, oi, gp = inc.get("revenue") or [], inc.get("operating_income") or [], inc.get("gross_profit") or []
    if len(periods) < 2 or len(rev) < len(periods) or len(oi) < len(periods):
        return {}
    i, j = 0, len(periods) - 1
    r0, r1, o0, o1 = _f(rev[i]), _f(rev[j]), _f(oi[i]), _f(oi[j])
    if not r0 or not r1 or o0 is None or o1 is None:
        return {}
    m0, m1 = o0 / r0, o1 / r1
    steps: list[tuple[str, float]] = []
    g0 = _f(gp[i]) if len(gp) > i else None
    g1 = _f(gp[j]) if len(gp) > j else None
    if g0 is not None and g1 is not None:
        steps.append(("Gross margin", g1 / r1 - g0 / r0))
        lines = [(k, lab) for k, lab in COST_LINES if _f((inc.get(k) or [None])[i]) is not None]
        if lines and all(_f((inc.get(k) or [None] * (j + 1))[j]) is not None for k, _ in lines):
            for k, lab in lines:
                c0, c1 = _f(inc[k][i]) or 0.0, _f(inc[k][j]) or 0.0
                steps.append((lab, -(c1 / r1 - c0 / r0)))
        rest = (m1 - m0) - sum(v for _, v in steps)
        if abs(rest) > 1e-4 or len(steps) == 1:
            steps.append(("Operating costs" if len(steps) == 1 else "Other", rest))
    else:
        steps.append(("Operating costs", m1 - m0))
    return {
        "start": m0,
        "end": m1,
        "steps": steps,
        "from": short_year(periods[i]),
        "to": short_year(periods[j]),
    }


def _mb_applies(d: ReportData) -> str | None:
    if not saas_block(d):
        return None
    b = margin_bridge(d)
    if not b:
        return None
    return f"operating margin {b['from']} to {b['to']} from the Stage 4 model"


def _mb_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    b = margin_bridge(d)
    labels = [f"{b['from']} margin", *[s for s, _ in b["steps"]], f"{b['to']}E margin"]
    vals = [b["start"], *[v for _, v in b["steps"]], b["end"]]
    fig = go.Figure(
        go.Waterfall(
            x=labels,
            y=vals,
            measure=["absolute", *["relative"] * len(b["steps"]), "total"],
            text=[f"{v:+.1%}" if 0 < i < len(vals) - 1 else f"{v:.1%}" for i, v in enumerate(vals)],
            textposition="outside",
            connector={"line": {"color": S.RULE}},
            increasing={"marker": {"color": S.TEAL}},
            decreasing={"marker": {"color": S.DOWN}},
            totals={"marker": {"color": S.BLUE}},
            hovertemplate="%{x}: %{y:.1%}<extra></extra>",
        )
    )
    S.apply(fig, legend=False, y_title="Operating margin")
    fig.update_yaxes(tickformat=".0%")
    big = max(b["steps"], key=lambda s: abs(s[1]))
    text = (
        f"Operating margin moves from {b['start']:.1%} in {b['from']} to {b['end']:.1%} by {b['to']} "
        "in our base "
        f"case, mostly from {big[0].lower()} ({big[1] * 100:+.1f} points)"
    )
    return Built(
        fig=fig,
        takeaway=text,
        units="% of revenue; GAAP operating margin (after SBC); change in each line's share of revenue",
        source=_src(d.filings, f"{OURS} (Stage 4, base case)"),
    )


# ------------------------------------------------------------------ FCF and FCF - SBC
def fcf_sbc(d: ReportData) -> dict[str, Any]:
    """{periods, pre, after, n_hist}: FCF before SBC and FCF less SBC, reported (operating cash flow - capex
    - capitalised software, less SBC) then our base case (unlevered FCF, with SBC added back for the 'before'
    bar). Capitalised software is deducted in the reported years as the SaaS template does, so the reported
    year's figures are the model's (one definition of free cash flow, as the company's own)."""
    sbc = d.annual("sbc")
    pre_h = d.reported_fcf()
    aft_h = [p - s if p is not None and s is not None else None for p, s in zip(pre_h, sbc, strict=False)]
    keep = [i for i, (a, b) in enumerate(zip(pre_h, aft_h, strict=False)) if a is not None and b is not None]
    labels = [d.hist_labels[i] for i in keep]
    pre, after = [pre_h[i] for i in keep], [aft_h[i] for i in keep]
    n_hist = len(labels)
    s = tg.series(d.forecast)
    if s:
        for i, p in enumerate(s["periods"]):
            if i == 0 or str(p).endswith("A"):
                continue
            a, b = s["fcf_pre_sbc"][i], s["fcf_after_sbc"][i]
            if a is not None and b is not None:
                labels.append(short_year(str(p)))
                pre.append(a)
                after.append(b)
    if n_hist + (len(labels) - n_hist) < 3 or not any(v for v in after):
        return {}
    return {"periods": labels, "pre": pre, "after": after, "n_hist": n_hist}


def _fs_applies(d: ReportData) -> str | None:
    if not saas_block(d):
        return None
    r = fcf_sbc(d)
    if not r:
        return None
    return "SBC reported" + (" and modelled in Stage 4" if len(r["periods"]) > r["n_hist"] else "")


def _fs_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    r = fcf_sbc(d)
    x, n = r["periods"], r["n_hist"]
    div, unit = S.money_axis([abs(v) for v in r["pre"] + r["after"] if v is not None])
    fig = go.Figure()
    fig.add_bar(
        x=x,
        y=[v / div for v in r["pre"]],
        name=f"FCF before SBC ({unit})",
        marker_color=[S.BLUE if i < n else S.fade(S.BLUE) for i in range(len(x))],
        hovertemplate="%{x}: %{y:,.1f}<extra></extra>",
    )
    fig.add_bar(
        x=x,
        y=[v / div for v in r["after"]],
        name=f"FCF less SBC ({unit})",
        marker_color=[S.ORANGE if i < n else S.fade(S.ORANGE) for i in range(len(x))],
        hovertemplate="%{x}: %{y:,.1f}<extra></extra>",
    )
    fig.update_layout(barmode="group")
    S.apply(fig, y_title=unit)
    i = n - 1 if n else len(x) - 1
    gap = r["pre"][i] - r["after"][i]
    text = (
        f"SBC of {_money(gap)} takes {x[i]} free cash flow from {_money(r['pre'][i])} "
        f"to {_money(r['after'][i])}"
    )
    if len(x) > n:
        text += f"; {_money(r['after'][-1])} after SBC by {x[-1]} in our base case"
    return Built(
        fig=fig,
        takeaway=text,
        units=f"{unit}; reported: operating cash flow - capex; forecast: unlevered FCF; SBC as reported",
        source=_src(d.filings, f"{OURS} (Stage 4, base case)" if len(x) > n else ""),
    )


# ------------------------------------------------------------------ what is left out
NAMES = {
    "saas_arr_bridge": ("ARR bridge", "the approved history has no ARR figure"),
    "saas_retention": (
        "Net revenue retention and current RPO growth",
        "the approved history has fewer than 2 periods of either",
    ),
    "saas_rule_of_40": ("Rule of 40 against peers", "fewer than 3 peers with NTM growth and FCF margin"),
    "saas_ev_ntm_growth": (
        "EV/NTM revenue against growth",
        "fewer than 3 peers with EV/NTM revenue and growth",
    ),
    "saas_margin_bridge": ("Operating-margin bridge", "the forecast has no operating margin"),
    "saas_fcf_sbc": ("FCF and FCF less SBC", "SBC or cash flow is not reported for enough years"),
}


def left_out(d: ReportData) -> list[tuple[str, str]]:
    """(exhibit name, why) for each software exhibit that does not apply, for a software company only."""
    from erw.exhibits import catalog

    if not saas_block(d):
        return []
    out = []
    for key, (name, why) in NAMES.items():
        c = catalog.get(key)
        try:
            ok = bool(c and c.applies(d))
        except Exception:  # noqa: BLE001 - a malformed payload: not drawn
            ok = False
        if not ok:
            out.append((name, why))
    return out
