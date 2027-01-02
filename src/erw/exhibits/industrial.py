"""Exhibits for a company built from orders and backlog (Stage 4's ``schedules.base.industrial`` block,
erw.engine.industrial): the charts a capital-goods note carries.

* ``orders_backlog``: orders and year-end backlog by year with book-to-bill, and what our revenue forecast
  implies for them at the base year's delivery share;
* ``incremental_margin``: operating margin by year and the incremental margin (change in operating profit /
  change in revenue) of each year where revenue moved.

Each applies only when the block holds the data. Segment margins use the general segment exhibits. Price
against input cost is not an exhibit: it is not a tagged figure, so there is nothing to draw until the
company's own price realization is added as a Stage 3 line.
"""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go

from erw.engine import industrial as ind
from erw.exhibits import style as S
from erw.exhibits.data import ReportData

OURS = "our estimates (Stage 4, base case)"


def block(d: ReportData) -> dict[str, Any]:
    base = ((d.forecast or {}).get("schedules") or {}).get("base") or {}
    ob = base.get("industrial")
    return ob if isinstance(ob, dict) else {}


def _statement(d: ReportData) -> tuple[list[str], list[float | None], list[float | None]]:
    st = ((d.forecast or {}).get("statements") or {}).get("base") or {}
    inc = st.get("income_statement") or {}
    return (
        list(st.get("periods") or []),
        list(inc.get("revenue") or []),
        list(inc.get("operating_income") or []),
    )


def _src(*parts: str) -> str:
    return "Source: " + "; ".join(p for p in parts if p) + "."


# ------------------------------------------------------------------ orders, backlog, book-to-bill
def order_rows(d: ReportData) -> dict[str, Any]:
    """{periods, n_hist, orders, backlog, book_to_bill} with history first, then the forecast years the
    revenue forecast implies; {} with fewer than two years of orders."""
    ob = block(d)
    orders = ob.get("orders") or {}
    if len(orders) < 2:
        return {}
    years = sorted(orders)
    periods, revenue, _op = _statement(d)
    fwd = ind.forward(ob, periods, revenue) if periods and periods[0][:6] == years[-1] else {}
    ahead = list(fwd.get("orders") or {})
    return {
        "periods": years + ahead,
        "n_hist": len(years),
        "orders": [orders[y] for y in years] + [fwd["orders"][p] for p in ahead],
        "backlog": [(ob.get("backlog") or {}).get(y) for y in years] + [fwd["backlog"][p] for p in ahead],
        "book_to_bill": [(ob.get("book_to_bill") or {}).get(y) for y in years]
        + [fwd["book_to_bill"][p] for p in ahead],
    }


def _ob_applies(d: ReportData) -> str | None:
    r = order_rows(d)
    if not r:
        return None
    return f"backlog at {r['n_hist'] + 1} year ends ({block(d).get('label')})"


def _ob_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    r, ob = order_rows(d), block(d)
    x, n = r["periods"], r["n_hist"]
    money = [abs(v) for v in r["orders"] + r["backlog"] if v is not None]
    div, unit = S.money_axis(money)
    fig = go.Figure()
    for name, key, color in (("Orders", "orders", S.SERIES[0]), ("Year-end backlog", "backlog", S.SERIES[2])):
        fig.add_bar(
            x=x,
            y=[None if v is None else v / div for v in r[key]],
            name=f"{name} ({unit})",
            marker_color=[color if i < n else S.fade(color) for i in range(len(x))],
            hovertemplate="%{x}: %{y:,.1f}<extra></extra>",
        )
    fig.add_scatter(
        x=x,
        y=r["book_to_bill"],
        name="Book-to-bill (right)",
        yaxis="y2",
        mode="lines+markers",
        line={"color": S.SERIES[1], "width": 2},
        hovertemplate="%{x}: %{y:.2f}x<extra></extra>",
    )
    fig.update_layout(
        barmode="group",
        yaxis2={"overlaying": "y", "side": "right", "showgrid": False, "tickformat": ".2f"},
    )
    S.apply(fig, y_title=unit)
    last = x[n - 1]
    btb = r["book_to_bill"][n - 1]
    text = f"Book-to-bill was {btb:.2f} in {last}" if btb is not None else f"Orders and backlog to {last}"
    if ob.get("cover") is not None:
        text += f", with backlog at {ob['cover']:.0%} of the year's revenue"
    periods, revenue, _op = _statement(d)
    due = ind.cover_of_next_year(ob, periods, revenue)
    if due:
        text += (
            f"; the part due within twelve months covers {due['share_of_revenue']:.0%} of our "
            f"{due['period']} revenue"
        )
    implied = ob.get("orders_source") == "implied"
    return Built(
        fig=fig,
        takeaway=text,
        units=f"{unit}; book-to-bill = orders / revenue"
        + ("; orders = revenue plus the change in backlog" if implied else ""),
        source=_src(d.filings, OURS if len(x) > n else ""),
        note=(
            "Forecast years: what our revenue forecast implies with the share of (opening backlog + "
            f"orders) delivered each year held at {last}'s."
            if len(x) > n
            else ""
        ),
    )


# ------------------------------------------------------------------ operating and incremental margin
def margin_rows(d: ReportData) -> dict[str, Any]:
    """{periods, n_hist, margin, incremental}: reported years from Stage 3, then our forecast years; {}
    with fewer than two incremental margins reported."""
    ob = block(d)
    inc_hist = ob.get("incremental_margin") or {}
    if len(inc_hist) < 2:
        return {}
    rev = {y: d.hist.flow("revenue", e) for e in d.hist.fy_ends if (y := f"FY{e[:4]}")}
    op = {y: d.hist.flow("operating_income", e) for e in d.hist.fy_ends if (y := f"FY{e[:4]}")}
    years = sorted(y for y in rev if rev[y] and op.get(y) is not None)
    periods, revenue, profit = _statement(d)
    ahead = [
        (p, r, q)
        for p, r, q in zip(periods[1:], revenue[1:], profit[1:], strict=False)
        if r and q is not None and periods and periods[0][:6] == (years[-1] if years else "")
    ]
    fc_rev = {p: float(r) for p, r, _q in ahead}
    fc_op = {p: float(q) for p, _r, q in ahead}
    inc_fc: dict[str, float] = {}
    prev_r, prev_q = (rev[years[-1]], op[years[-1]]) if years else (None, None)
    for p, r, q in ahead:
        if prev_r and abs(float(r) - prev_r) / abs(prev_r) >= ind.MIN_MOVE:
            inc_fc[p] = (float(q) - float(prev_q)) / (float(r) - prev_r)  # type: ignore[arg-type]
        prev_r, prev_q = float(r), float(q)
    xs = years + [p for p, _r, _q in ahead]
    return {
        "periods": xs,
        "n_hist": len(years),
        "margin": [op[y] / rev[y] for y in years] + [fc_op[p] / fc_rev[p] for p in fc_rev],  # type: ignore[operator]
        "incremental": [inc_hist.get(y) for y in years] + [inc_fc.get(p) for p in fc_rev],
    }


def _im_applies(d: ReportData) -> str | None:
    r = margin_rows(d)
    return f"operating income and revenue for {r['n_hist']} years" if r else None


def _im_build(d: ReportData, o: dict[str, Any]) -> Any:
    from erw.exhibits.catalog import Built

    r = margin_rows(d)
    x, n = r["periods"], r["n_hist"]
    fig = go.Figure()
    fig.add_bar(
        x=x,
        y=r["incremental"],
        name="Incremental margin",
        marker_color=[S.SERIES[7] if i < n else S.fade(S.SERIES[7]) for i in range(len(x))],
        hovertemplate="%{x}: %{y:.0%}<extra></extra>",
    )
    fig.add_scatter(
        x=x,
        y=r["margin"],
        name="Operating margin",
        mode="lines+markers",
        line={"color": S.SERIES[0], "width": 2},
        hovertemplate="%{x}: %{y:.1%}<extra></extra>",
    )
    fig.update_layout(yaxis={"tickformat": ".0%"})
    S.apply(fig, y_title="% of revenue; incremental: % of the change in revenue")
    seen = [(x[i], v) for i, v in enumerate(r["incremental"][:n]) if v is not None]
    last_y, last_v = seen[-1]
    text = (
        f"Operating margin was {r['margin'][n - 1]:.1%} in {x[n - 1]}; {last_v:.0%} of the change in "
        f"revenue in {last_y} reached operating profit"
    )
    if len(x) > n:
        text += f", and our base case has the margin at {r['margin'][-1]:.1%} by {x[-1]}"
    ob = block(d)
    return Built(
        fig=fig,
        takeaway=text,
        units="Incremental margin = change in operating profit / change in revenue, for years where "
        f"revenue moved by {ind.MIN_MOVE:.0%} or more"
        + ("; restructuring charges added back" if ob.get("restructuring") else ""),
        source=_src(d.filings, OURS if len(x) > n else ""),
        note="A year with a bar far outside the others usually holds a charge, a gain or a deal.",
    )


NAMES = {
    "orders_backlog": (
        "Orders, backlog and book-to-bill",
        "Stage 3 has no backlog line with two year ends",
    ),
    "incremental_margin": (
        "Operating margin and incremental margin",
        "fewer than two years where revenue moved enough to read an incremental margin",
    ),
}


def left_out(d: ReportData) -> list[tuple[str, str]]:
    """(exhibit name, why it is not drawn) for a company whose industry is built from orders and backlog;
    [] for any other company (the block is absent)."""
    if not block(d):
        return []
    out = []
    if not order_rows(d):
        out.append(NAMES["orders_backlog"])
    if not margin_rows(d):
        out.append(NAMES["incremental_margin"])
    return out
