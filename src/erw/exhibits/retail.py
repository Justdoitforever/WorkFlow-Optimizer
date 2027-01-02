"""Retail exhibits: comparable sales, stores, sales per square foot and the margin bridge.

History comes from the store figures approved in Stage 3 (``history.store_data``), so a retailer on the
general forecast model has them too; forecast years are added when Stage 4 used the retail template. An
exhibit whose figures the company does not disclose does not apply."""

from __future__ import annotations

from datetime import date
from typing import Any

import plotly.graph_objects as go

from erw.exhibits import style as S
from erw.exhibits.data import ReportData, short_year

OURS = "our estimates (Stage 4, base case)"
FILED = "Company annual reports and year-end releases"


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _block(d: ReportData) -> dict[str, Any]:
    st = d.statement("base")
    r = st.get("retail") if st.get("template") == "retail" else None
    return r if isinstance(r, dict) else {}


def history(d: ReportData, key: str) -> dict[str, float]:
    """{short year label: value} of one company-wide figure, by the history table's own fiscal years."""
    out: dict[str, float] = {}
    for r in d.store_data.get("rows") or []:
        v = _f(r.get("value"))
        if r.get("key") != key or r.get("scope") or v is None:
            continue
        for end, name in zip(d.fy_ends, d.hist_labels, strict=False):
            if abs((date.fromisoformat(end) - date.fromisoformat(str(r["end"])[:10])).days) <= 7:
                out[name] = v
    return {k: out[k] for k in d.hist_labels if k in out}


def series(d: ReportData, key: str, line: str = "") -> tuple[list[str], list[float], int]:
    """(years, values, how many are reported): Stage 3's years, then the forecast row ``line``."""
    hist = history(d, key)
    block = _block(d)
    periods = [str(p) for p in d.statement("base").get("periods") or []]
    vals = list(block.get(line or key) or [])
    if vals and periods and (v := _f(vals[0])) is not None:
        hist.setdefault(short_year(periods[0]), v)  # weighted from the segments when not disclosed whole
    fc = {short_year(p): v for p, x in list(zip(periods, vals, strict=False))[1:] if (v := _f(x)) is not None}
    hist = dict(list(hist.items())[-6:])
    return [*hist, *fc], [*hist.values(), *fc.values()], len(hist)


def _bar(x: list[str], y: list[float], n: int, name: str, fmt: str) -> go.Bar:
    return go.Bar(
        x=x,
        y=y,
        name=name,
        marker_color=[S.BLUE if i < n else S.fade(S.BLUE) for i in range(len(x))],
        text=[format(v, fmt) for v in y],
        textposition="outside",
        hovertemplate=f"%{{x}}: %{{y:{fmt}}}<extra></extra>",
    )


def _source(x: list[str], n: int) -> str:
    return f"Source: {FILED}" + (f"; {OURS}" if len(x) > n else "") + "."


def _reason(key: str, line: str, need: int, what: str) -> Any:
    def applies(d: ReportData) -> str | None:
        x, _y, n = series(d, key, line)
        return f"{what} for {n} reported years" if n >= need and len(x) >= 3 else None

    return applies


comp_applies = _reason("comp", "comp", 2, "comparable sales")
stores_applies = _reason("stores", "stores", 2, "store count")


def comp_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    x, y, n = series(d, "comp")
    fig = go.Figure()
    traffic, ticket = history(d, "traffic"), history(d, "ticket")
    both = [k for k in x[:n] if k in traffic and k in ticket]
    fig.add_trace(_bar(x, y, n, "Comparable sales", ".1%"))
    if len(both) >= 2:
        for name, got, color in (("Traffic", traffic, S.TEAL), ("Ticket", ticket, S.ORANGE)):
            fig.add_scatter(
                x=both,
                y=[got[k] for k in both],
                name=name,
                mode="lines+markers",
                line={"color": color, "width": 2},
                hovertemplate="%{x}: %{y:.1%}<extra></extra>",
            )
    S.apply(fig, y_title="Growth on last year", legend=len(both) >= 2)
    fig.update_yaxes(tickformat=".0%")
    text = f"Comparable sales {'rose' if y[n - 1] >= 0 else 'fell'} {abs(y[n - 1]):.1%} in {x[n - 1]}"
    if len(both) >= 2 and both[-1] == x[n - 1]:
        text += f" (traffic {traffic[both[-1]]:+.1%}, ticket {ticket[both[-1]]:+.1%})"
    if len(x) > n:
        text += f"; we model {y[n]:+.1%} in {x[n]} and {y[-1]:+.1%} by {x[-1]}"
    return Built(
        fig=fig,
        takeaway=text,
        units="% change on a year earlier, stores open more than a year; online included where the company "
        "counts it",
        source=_source(x, n),
    )


def stores_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    x, y, n = series(d, "stores")
    fig = go.Figure(_bar(x, y, n, "Stores", ",.0f"))
    S.apply(fig, y_title="Stores at year end", legend=False)
    text = f"{y[n - 1]:,.0f} stores at the end of {x[n - 1]}, {y[n - 1] - y[0]:+,.0f} since {x[0]}"
    if len(x) > n:
        text += f"; {y[-1]:,.0f} by {x[-1]} in our base case"
    return Built(fig=fig, takeaway=text, units="stores at fiscal year end", source=_source(x, n))


def productivity(d: ReportData) -> tuple[list[str], list[float], int, str]:
    """Sales per square foot: as the company reports it, else sales over year-end square feet. The two
    are defined differently, so a reported series is never continued with a calculated one."""
    told = history(d, "sales_per_sqft")
    if len(told) >= 2:
        return list(told), list(told.values()), len(told), "as reported by the company"
    for key, kind in (("sqft", "selling"), ("sqft_gross", "gross")):
        space = history(d, key)
        # the template has sales without membership or credit income, and the report's table uses them: one
        # measure in one report. Without the template it is total revenue, and the chart says so.
        base = ((d.forecast.get("schedules") or {}).get("base") or {}).get("retail") if _block(d) else None
        net = {short_year(str(y)): x for y, x in ((base or {}).get("sales") or {}).items()}
        sales = net or dict(zip(d.hist_labels, d.annual("revenue"), strict=False))
        got = {k: r / v for k, v in space.items() if v and (r := sales.get(k))}
        if len(got) >= 2:
            got = dict(list(got.items())[-6:])
            what = "net sales" if net else "total revenue"
            return list(got), list(got.values()), len(got), f"{what} over year-end {kind} square feet"
    return [], [], 0, ""


def sqft_applies(d: ReportData) -> str | None:
    x, _y, n, how = productivity(d)
    return f"sales per square foot for {n} years, {how}" if len(x) >= 2 else None


def sqft_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    x, y, n, how = productivity(d)
    fig = go.Figure(_bar(x, y, n, "Sales per square foot", ",.0f"))
    S.apply(fig, y_title="$ per square foot", legend=False)
    text = f"Sales per square foot went from ${y[0]:,.0f} in {x[0]} to ${y[-1]:,.0f} in {x[-1]}"
    return Built(fig=fig, takeaway=text, units=f"$; {how}", source=_source(x, n))


def margin_bridge(d: ReportData) -> dict[str, Any]:
    """Operating margin from the base year to the last forecast year: merchandise margin, the share of
    other income, costs at the same comparable sales, and fixed-cost leverage. The steps add up to
    the change."""
    r, st = _block(d), d.statement("base")
    inc = st.get("income_statement") or {}
    periods = [str(p) for p in st.get("periods") or []]
    rev, gp, oi = (inc.get(k) or [] for k in ("revenue", "gross_profit", "operating_income"))
    if not r or len(periods) < 2 or any(len(v) < len(periods) for v in (rev, gp, oi)):
        return {}
    ends = (rev[0], rev[-1], gp[0], gp[-1], oi[0], oi[-1])
    if any(_f(v) is None for v in ends) or not rev[0] or not rev[-1]:
        return {}
    g0, g1, m0, m1 = gp[0] / rev[0], gp[-1] / rev[-1], oi[0] / rev[0], oi[-1] / rev[-1]
    mix = _f((r.get("mix") or [None])[-1]) or 0.0
    lev = _f((r.get("leverage") or [None])[-1]) or 1.0
    cost1 = g1 - m1
    fixed = -(cost1 - cost1 / lev)
    steps = [("Merchandise margin", g1 - g0 - mix)]
    if abs(mix) >= 0.00005:
        steps.append(("Other income mix", mix))
    steps += [("Cost ratio", -(cost1 - (g0 - m0)) - fixed), ("Fixed-cost leverage", fixed)]
    return {
        "start": m0,
        "end": m1,
        "gross": (g0, g1),
        "steps": steps,
        "from": short_year(periods[0]),
        "to": short_year(periods[-1]),
    }


def bridge_applies(d: ReportData) -> str | None:
    b = margin_bridge(d)
    return f"margins {b['from']} to {b['to']} from the retail template" if b else None


def bridge_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    b = margin_bridge(d)
    labels = [f"{b['from']} operating margin", *[s for s, _ in b["steps"]], f"{b['to']}E operating margin"]
    vals = [b["start"], *[v for _, v in b["steps"]], b["end"]]
    fig = go.Figure(
        go.Waterfall(
            x=labels,
            y=vals,
            measure=["absolute", *["relative"] * len(b["steps"]), "total"],
            text=[f"{v * 100:+.2f}" if 0 < i < len(vals) - 1 else f"{v:.1%}" for i, v in enumerate(vals)],
            textposition="outside",
            connector={"line": {"color": S.RULE}},
            increasing={"marker": {"color": S.TEAL}},
            decreasing={"marker": {"color": S.DOWN}},
            totals={"marker": {"color": S.BLUE}},
            hovertemplate="%{x}: %{y:.2%}<extra></extra>",
        )
    )
    S.apply(fig, legend=False, y_title="% of revenue")
    fig.update_yaxes(tickformat=".1%")
    g0, g1 = b["gross"]
    return Built(
        fig=fig,
        takeaway=f"Gross margin moves from {g0:.1%} in {b['from']} to {g1:.1%} by {b['to']}, and operating "
        f"margin from {b['start']:.1%} to {b['end']:.1%}",
        units="% of revenue; steps in points. Markdowns, shrink and freight are inside merchandise "
        "margin: the "
        "filings do not put figures on them",
        source=f"Source: {d.filings}; {OURS}.",
    )


def defs() -> list[Any]:
    from erw.exhibits.catalog import FINANCIALS, ChartDef

    rows = (
        ("retail_comp", "Comparable sales", "comparable sales for 2+ years", comp_applies, comp_build, 3),
        ("retail_stores", "Store count", "store count for 2+ year ends", stores_applies, stores_build, 4),
        (
            "retail_sqft",
            "Sales per square foot",
            "sales per square foot, or selling space, for 2+ years",
            sqft_applies,
            sqft_build,
            5,
        ),
        (
            "retail_margin_bridge",
            "Gross and operating margin bridge",
            "the Stage 4 retail template",
            bridge_applies,
            bridge_build,
            6,
        ),
    )
    return [
        ChartDef(key, title, "financials", FINANCIALS, needs, applies, build, order=order)
        for key, title, needs, applies, build, order in rows
    ]
