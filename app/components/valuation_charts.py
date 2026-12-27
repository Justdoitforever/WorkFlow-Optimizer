"""Stage 5 charts (Plotly): football field, sensitivity heatmap, value bridge.

Follows the dataviz method: one series in categorical slot 1 (blue); the share price is a reference line
in text ink, never a series colour; heatmaps are diverging around the share price (blue above, red below,
neutral grey at the price); the bridge is a waterfall (blue up, red down, totals in ink). Thin marks,
recessive grid, hover on every mark, units in axis titles.
"""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go

SERIES_1 = "#1e4f8a"  # categorical slot 1 (blue)
UP = "#1e4f8a"  # diverging pole: above price / increase
DOWN = "#b3261e"  # diverging pole: below price / decrease
MID = "#eef0f2"  # diverging neutral midpoint
INK = "#10161d"
INK_2 = "#5d6874"
MUTED = "#8e98a3"
GRID = "#e6e9ed"
SURFACE = "#ffffff"
FONT = "Source Sans 3, Segoe UI, system-ui, sans-serif"

METHOD_LABELS = {
    "dcf_perpetuity": "DCF, perpetuity growth",
    "dcf_exit_multiple": "DCF, exit multiple",
    "comps": "Comparable companies",
    "blended": "Blended (method weights)",
}


def _layout(fig: go.Figure, height: int, x_title: str = "", y_title: str = "") -> go.Figure:
    fig.update_layout(
        height=height,
        margin={"l": 8, "r": 16, "t": 28, "b": 40},
        paper_bgcolor=SURFACE,
        plot_bgcolor=SURFACE,
        font={"family": FONT, "size": 12, "color": INK_2},
        showlegend=False,
        hoverlabel={"bgcolor": SURFACE, "bordercolor": GRID, "font": {"family": FONT, "color": INK}},
    )
    fig.update_xaxes(
        title=x_title, gridcolor=GRID, zeroline=False, linecolor=GRID, ticks="outside", tickcolor=GRID
    )
    fig.update_yaxes(title=y_title, gridcolor=GRID, zeroline=False, linecolor=GRID, automargin=True)
    return fig


def football_field(
    rows: list[dict[str, Any]],
    price: float | None,
    weighted: float | None,
    point_labels: tuple[str, str, str] = ("Base", "Downside", "Upside"),
    line_labels: tuple[str, str] = ("Price", "Weighted"),
) -> go.Figure:
    """One row per method: dot = base case, whisker = downside to upside. Price as a reference line.

    ``rows``: [{"label", "base", "low", "high"}] (values per share, low/high may be None).
    """
    rows = [r for r in rows if r.get("base") is not None]
    labels = [r["label"] for r in rows][::-1]
    base = [r["base"] for r in rows][::-1]
    plus = [max((r.get("high") or r["base"]) - r["base"], 0) for r in rows][::-1]
    minus = [max(r["base"] - (r.get("low") or r["base"]), 0) for r in rows][::-1]
    custom = [[r.get("low") or r["base"], r.get("high") or r["base"]] for r in rows][::-1]
    fig = go.Figure(
        go.Scatter(
            x=base,
            y=labels,
            mode="markers",
            marker={"size": 11, "color": SERIES_1, "line": {"color": SURFACE, "width": 2}},
            error_x={
                "type": "data",
                "array": plus,
                "arrayminus": minus,
                "color": SERIES_1,
                "thickness": 2,
                "width": 6,
            },
            customdata=custom,
            hovertemplate=f"<b>%{{y}}</b><br>{point_labels[0]} $%{{x:,.2f}}<br>{point_labels[1]} "
            f"$%{{customdata[0]:,.2f}} · {point_labels[2]} $%{{customdata[1]:,.2f}}<extra></extra>",
        )
    )
    if price:
        fig.add_vline(x=price, line={"color": INK, "width": 1.5, "dash": "dash"})
        fig.add_annotation(
            x=price,
            y=1.02,
            yref="paper",
            text=f"{line_labels[0]} ${price:,.2f}",
            showarrow=False,
            font={"color": INK, "size": 11},
            yanchor="bottom",
        )
    if weighted:
        fig.add_vline(x=weighted, line={"color": MUTED, "width": 1, "dash": "dot"})
        fig.add_annotation(
            x=weighted,
            y=1.02,
            yref="paper",
            text=f"{line_labels[1]} ${weighted:,.2f}",
            showarrow=False,
            font={"color": MUTED, "size": 11},
            yanchor="bottom",
            xanchor="right" if price and weighted < price else "left",
            xshift=-4 if price and weighted < price else 4,
        )
        if price:  # keep the two labels apart: price label leans the other way
            fig.layout.annotations[0].update(
                xanchor="left" if weighted < price else "right", xshift=4 if weighted < price else -4
            )
    return _layout(fig, 70 + 46 * max(len(rows), 1), "Value per share ($)")


def heatmap(
    grid: dict[str, dict[str, float | None]], price: float | None, row_title: str, col_title: str
) -> go.Figure:
    """Diverging heatmap of value per share around the share price; the centre cell is the base input."""
    rows = list(grid)
    cols = list(next(iter(grid.values()))) if grid else []
    z = [[grid[r].get(c) for c in cols] for r in rows]
    flat = [v for row in z for v in row if v is not None]
    vs_price = [[(v / price - 1) if (v is not None and price) else None for v in row] for row in z]
    if price and flat:
        span = max(abs(max(flat) - price), abs(price - min(flat))) or 1.0
        zmin, zmax, zmid = price - span, price + span, price
    else:
        zmin = zmax = zmid = None
    fig = go.Figure(
        go.Heatmap(
            z=z,
            x=cols,
            y=rows,
            zmin=zmin,
            zmax=zmax,
            zmid=zmid,
            colorscale=[[0, DOWN], [0.5, MID], [1, UP]],
            showscale=False,
            xgap=2,
            ygap=2,
            text=[[f"${v:,.2f}" if v is not None else "n/a" for v in row] for row in z],
            texttemplate="%{text}",
            textfont={"family": FONT, "size": 12, "color": INK},
            customdata=vs_price,
            hovertemplate="%{y} · %{x}<br><b>%{text}</b> per share"
            + ("<br>%{customdata:+.1%} vs price" if price else "")
            + "<extra></extra>",
        )
    )
    if rows and cols:
        r, c = len(rows) // 2, len(cols) // 2
        fig.add_shape(
            type="rect", x0=c - 0.5, x1=c + 0.5, y0=r - 0.5, y1=r + 0.5, line={"color": INK, "width": 2}
        )
    fig = _layout(fig, 300, col_title, row_title)
    fig.update_yaxes(autorange="reversed", showgrid=False)
    fig.update_xaxes(showgrid=False, side="top")
    fig.update_layout(margin={"l": 8, "r": 16, "t": 48, "b": 12})
    return fig


def _signed(v: float) -> str:
    return f"+${v:,.2f}" if v >= 0 else f"−${abs(v):,.2f}"


def bridge(steps: list[dict[str, Any]]) -> go.Figure | None:
    """Horizontal waterfall from the previous valuation to this one (needs a previous value)."""
    usable = [s for s in steps if s.get("value") is not None or s.get("delta") is not None]
    if len(usable) < 3:
        return None
    measure = ["total" if s.get("kind") == "total" else "relative" for s in usable]
    measure[0] = "absolute"
    y = [s["value"] if s.get("kind") == "total" else (s.get("delta") or 0.0) for s in usable]
    text = [f"${v:,.2f}" if m != "relative" else _signed(v) for v, m in zip(y, measure, strict=True)]
    labels = [str(s["step"]).split(" (not attributable")[0] for s in usable]
    fig = go.Figure(
        go.Waterfall(
            orientation="h",
            y=labels,
            x=y,
            measure=measure,
            increasing={"marker": {"color": UP}},
            decreasing={"marker": {"color": DOWN}},
            totals={"marker": {"color": INK_2}},
            connector={"line": {"color": GRID, "width": 1}},
            text=text,
            textposition="outside",
            textfont={"color": INK},
            cliponaxis=False,
            hovertemplate="%{y}<br>%{text}<extra></extra>",
        )
    )
    fig = _layout(fig, 70 + 44 * len(usable), "Probability-weighted value per share ($)")
    fig.update_yaxes(autorange="reversed", showgrid=False)
    fig.update_layout(margin={"l": 8, "r": 60, "t": 16, "b": 40})
    return fig
