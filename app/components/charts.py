"""Shared Plotly styling for work-area charts (dataviz reference palette, light surface).

Series colours follow the fixed categorical order (blue, orange, aqua, ...); one axis per chart;
thin marks, recessive grid, hover on by default.
"""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go

SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
TEXT = "#0b0b0b"
TEXT_2 = "#52514e"
GRID = "#e8e8e4"
NEUTRAL = "#f0efec"  # diverging midpoint
DIVERGING = [[0.0, "#e34948"], [0.5, NEUTRAL], [1.0, "#2a78d6"]]  # below <- mid -> above
FONT = "Inter, Segoe UI, system-ui, sans-serif"


def style(fig: go.Figure, title: str = "", height: int = 260, **layout: Any) -> go.Figure:
    fig.update_layout(
        title={"text": title, "x": 0, "xanchor": "left", "font": {"size": 13, "color": TEXT}}
        if title
        else None,
        height=height,
        margin={"l": 8, "r": 8, "t": 36 if title else 8, "b": 8},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": FONT, "size": 12, "color": TEXT_2},
        hoverlabel={"font": {"family": FONT}},
        legend={"orientation": "h", "y": -0.18, "x": 0},
        **layout,
    )
    fig.update_xaxes(showgrid=False, linecolor=GRID, automargin=True)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, automargin=True)
    return fig


GRAPH_CONFIG: Any = {"displayModeBar": False, "responsive": True}
