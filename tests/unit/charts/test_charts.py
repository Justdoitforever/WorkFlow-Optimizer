"""Shared Plotly styling for work-area charts."""

from __future__ import annotations

import plotly.graph_objects as go

from app.components import charts


def test_style_applies_palette_font_and_transparent_surface():
    fig = charts.style(go.Figure(go.Bar(x=["a"], y=[1])), "Revenue", height=200)
    assert fig.layout.height == 200 and fig.layout.title.text == "Revenue"
    assert fig.layout.paper_bgcolor == "rgba(0,0,0,0)" and "Source Sans 3" in fig.layout.font.family
    assert charts.SERIES[0] == "#1e4f8a" and charts.DIVERGING[1][1] == charts.NEUTRAL
    assert charts.GRAPH_CONFIG["displayModeBar"] is False


def test_style_without_title():
    fig = charts.style(go.Figure())
    assert fig.layout.title.text is None and fig.layout.margin.t == 8
