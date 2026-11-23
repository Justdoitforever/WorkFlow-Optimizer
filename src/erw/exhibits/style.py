"""House style for report exhibits: the app's "Research Note" look (app/assets/theme.css) in print form.

* Palette: ink blue first, then orange and teal (the blue/orange pair stays distinct for the common
  colour-vision deficiencies); further series step through ochre, plum, olive and grey. Forecast
  periods reuse the series colour at reduced opacity, never a new hue.
* Reference values (share price, target) are drawn in ink as lines, never as a series colour.
* Diverging scales (sensitivity grids) run red below the share price, neutral at it, blue above.
* One font family (Source Sans 3 / Segoe UI), small type, a recessive grid, no chart junk. The exhibit's
  number, takeaway title, units and source line are set by the report around the chart, not inside it,
  so the same figure works in the app, the PDF and the Excel export.
"""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go

INK = "#10161d"
INK_2 = "#2a323c"
MUTED = "#5d6874"
FAINT = "#8e98a3"
GRID = "#e6e9ed"
RULE = "#b9c0c9"
SURFACE = "#ffffff"
SERIES = ["#1e4f8a", "#c0692b", "#2f8f83", "#b08900", "#7d3c6b", "#5f7f2a", "#6b7785", "#9fb6d3"]
BLUE, ORANGE, TEAL = SERIES[0], SERIES[1], SERIES[2]
UP, DOWN, MID = "#1e4f8a", "#b3261e", "#eef0f2"
DIVERGING = [[0.0, DOWN], [0.5, MID], [1.0, UP]]
FONT = '"Source Sans 3", "Segoe UI", Arial, sans-serif'
FORECAST_OPACITY = 0.45

# exhibit sizes in CSS pixels; the PDF scales them to the column (3.45 in) or the page width (7 in)
WIDTH = {"column": 520, "wide": 1040}
HEIGHT = {"column": 330, "wide": 380, "tall": 420}


def apply(
    fig: go.Figure,
    *,
    size: str = "column",
    height: int | None = None,
    legend: bool = True,
    y_title: str = "",
    y2_title: str = "",
    x_title: str = "",
) -> go.Figure:
    """House layout for one exhibit figure (title-free: the report sets the exhibit title)."""
    fig.update_layout(
        width=None,
        height=height or HEIGHT.get(size, 330),
        margin={"l": 6, "r": 10, "t": 10, "b": 6},
        paper_bgcolor=SURFACE,
        plot_bgcolor=SURFACE,
        font={"family": FONT, "size": 12, "color": MUTED},
        colorway=SERIES,
        showlegend=legend,
        legend={
            "orientation": "h",
            "yanchor": "top",
            "y": -0.26 if x_title else -0.12,  # below the x-axis title when there is one
            "x": 0,
            "font": {"size": 11, "color": INK_2},
            "bgcolor": "rgba(0,0,0,0)",
        },
        hoverlabel={"bgcolor": SURFACE, "bordercolor": GRID, "font": {"family": FONT, "color": INK}},
        bargap=0.28,
    )
    fig.update_xaxes(
        showgrid=False,
        linecolor=RULE,
        ticks="outside",
        tickcolor=RULE,
        ticklen=3,
        automargin=True,
        title={"text": x_title, "font": {"size": 11}} if x_title else None,
    )
    fig.update_yaxes(
        gridcolor=GRID,
        zeroline=True,
        zerolinecolor=RULE,
        zerolinewidth=1,
        automargin=True,
        title={"text": y_title, "font": {"size": 11}} if y_title else None,
    )
    if y2_title:
        fig.update_layout(
            yaxis2={
                "title": {"text": y2_title, "font": {"size": 11}},
                "overlaying": "y",
                "side": "right",
                "showgrid": False,
                "zeroline": False,
                "automargin": True,
                "tickformat": ".0%",
            }
        )
    return fig


def series_color(i: int) -> str:
    return SERIES[i % len(SERIES)]


def fade(hex_color: str, alpha: float = FORECAST_OPACITY) -> str:
    """``rgba`` of a hex colour at ``alpha`` (forecast bars, bands)."""
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha})"


def money_axis(values: list[float]) -> tuple[float, str]:
    """(divisor, unit label) for $ millions data: billions once the values reach $10bn."""
    biggest = max((abs(v) for v in values if isinstance(v, (int, float))), default=0.0)
    return (1000.0, "$bn") if biggest >= 10_000 else (1.0, "$m")


def ref_line(
    fig: go.Figure, y: float, label: str, *, dash: str = "dot", color: str = INK, where: str = "top left"
) -> None:
    """Horizontal reference (share price, target), labelled at ``where`` (a Plotly annotation position)."""
    fig.add_hline(
        y=y,
        line={"color": color, "width": 1.2, "dash": dash},
        annotation={"text": label, "font": {"size": 11, "color": color}, "bgcolor": "rgba(255,255,255,0.8)"},
        annotation_position=where,
    )


def date_axis(fig: go.Figure, dates: list[str]) -> None:
    """Month ticks spaced for the span shown (at most ~7 labels, each month once), as "Sep 26"."""
    ds = sorted(str(t)[:10] for t in dates if t)
    if len(ds) < 2:
        fig.update_xaxes(tickformat="%b %y")
        return
    y0, m0 = int(ds[0][:4]), int(ds[0][5:7])
    months = (int(ds[-1][:4]) - y0) * 12 + int(ds[-1][5:7]) - m0 + 1
    step = next((k for k in (1, 2, 3, 6, 12, 24) if months / k <= 7), 36)
    fig.update_xaxes(tickformat="%b %y", dtick=f"M{step}", tick0=f"{y0}-{m0:02d}-01")


GRAPH_CONFIG: Any = {"displayModeBar": False, "responsive": True}
