"""Shared Plotly styling for work-area charts (dataviz reference palette, light surface).

Series colours follow the fixed categorical order (blue, orange, aqua, ...); one axis per chart;
thin marks, recessive grid, hover on by default.
"""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go
import plotly.io as pio

# "Research Note" palette (app/assets/theme.css): ink blue first, then muted print colours.
SERIES = ["#1e4f8a", "#c0692b", "#2f8f83", "#b08900", "#9c2f5e", "#5f7f2a", "#6a4a9c", "#b3261e"]
TEXT = "#10161d"
TEXT_2 = "#5d6874"
GRID = "#e6e9ed"
NEUTRAL = "#eef0f2"  # diverging midpoint
DIVERGING = [[0.0, "#b3261e"], [0.5, NEUTRAL], [1.0, "#1e4f8a"]]  # below <- mid -> above
FONT = "Source Sans 3, Segoe UI, system-ui, sans-serif"
SERIF = "Source Serif 4, Georgia, serif"
RULE = "#b9c0c9"
HOVER: dict[str, Any] = {"bgcolor": "#ffffff", "bordercolor": GRID, "font": {"family": FONT, "color": TEXT}}
AXIS: dict[str, Any] = {"gridcolor": GRID, "linecolor": RULE, "zerolinecolor": GRID, "tickcolor": RULE}


def style(fig: go.Figure, title: str = "", height: int = 260, **layout: Any) -> go.Figure:
    fig.update_layout(
        title={"text": title, "x": 0, "xanchor": "left", "font": {"family": SERIF, "size": 15, "color": TEXT}}
        if title
        else None,
        height=height,
        margin={"l": 8, "r": 8, "t": 36 if title else 8, "b": 8},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": FONT, "size": 12, "color": TEXT_2},
        hoverlabel=HOVER,
        legend={"orientation": "h", "y": -0.18, "x": 0},
        **layout,
    )
    fig.update_xaxes(showgrid=False, linecolor=GRID, automargin=True)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, automargin=True)
    return fig


def _template() -> go.layout.Template:
    """Default for every figure, so charts built without ``style`` still match the theme."""
    return go.layout.Template(
        layout={
            "colorway": SERIES,
            "font": {"family": FONT, "size": 12, "color": TEXT_2},
            "title": {"font": {"family": SERIF, "size": 15, "color": TEXT}, "x": 0, "xanchor": "left"},
            "paper_bgcolor": "rgba(0,0,0,0)",
            "plot_bgcolor": "rgba(0,0,0,0)",
            "hoverlabel": HOVER,
            "xaxis": AXIS,
            "yaxis": AXIS,
            "colorscale": {"diverging": DIVERGING},
        }
    )


pio.templates["erw"] = _template()
pio.templates.default = "plotly_white+erw"

GRAPH_CONFIG: Any = {"displayModeBar": False, "responsive": True}
