"""Coverage company page: earnings-call sentiment over time (FinBERT tone per call).

One line per measure across the company's calls, oldest to newest, on a fixed -1..+1 scale with a zero
line, so calls are comparable and a drift toward caution is visible at a glance. A table under the
chart gives the values and the change vs the previous call (the table view of the chart).

Colours: categorical slots 1-3 of the dataviz reference palette, in fixed order
(blue = net tone, orange = prepared remarks, aqua = Q&A). Text stays in ink colours.
"""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go
from dash import dcc, html

from app.services import session_factory
from erw.services.call_sentiment import CallPoint, company_calls

SERIES: list[tuple[str, str, str]] = [
    ("Net tone", "tone", "#2a78d6"),
    ("Prepared remarks", "prepared", "#eb6834"),
    ("Q&A", "qa", "#1baf7a"),
]
INK, MUTED, GRID, ZERO = "#1f2937", "#64748b", "#eef1f5", "#94a3b8"


def _fmt(v: float | None, pct: bool = False) -> str:
    if v is None:
        return "-"
    v = 0.0 if abs(v) < 0.005 else v
    return f"{v:.0%}" if pct else f"{v:+.2f}"


def _short(label: str, limit: int = 26) -> str:
    return label if len(label) <= limit else label[: limit - 1] + "…"


def figure(points: list[CallPoint]) -> go.Figure:
    x = [f"{i + 1}. {_short(p.label)}" for i, p in enumerate(points)]
    fig = go.Figure()
    for name, attr, color in SERIES:
        y = [getattr(p, attr) for p in points]
        fig.add_trace(
            go.Scatter(
                x=x,
                y=y,
                name=name,
                mode="lines+markers",
                line={"color": color, "width": 2},
                marker={"size": 8, "color": color, "line": {"color": "#ffffff", "width": 2}},
                connectgaps=False,
                customdata=[[p.label, p.run_title, f"{p.run_date:%d %b %Y}", p.sentences] for p in points],
                hovertemplate=(
                    f"<b>{name}</b> %{{y:+.2f}}<br>%{{customdata[0]}}<br>"
                    "Run: %{customdata[1]} (%{customdata[2]}) · %{customdata[3]} sentences<extra></extra>"
                ),
            )
        )
    fig.add_hline(y=0, line={"color": ZERO, "width": 1})
    fig.update_layout(
        height=300,
        margin={"l": 48, "r": 16, "t": 36, "b": 48},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": "Inter, Segoe UI, system-ui, sans-serif", "size": 12, "color": INK},
        legend={"orientation": "h", "x": 0, "y": 1.14, "font": {"color": INK}},
        hovermode="closest",
        hoverlabel={"bgcolor": "#ffffff", "bordercolor": GRID, "font": {"color": INK}},
        yaxis={
            "range": [-1.05, 1.05],
            "tickvals": [-1, -0.5, 0, 0.5, 1],
            "ticktext": ["−1", "−0.5", "0", "+0.5", "+1"],
            "gridcolor": GRID,
            "zeroline": False,
            "tickfont": {"color": MUTED},
            "title": {"text": "Tone", "font": {"color": MUTED, "size": 11}},
        },
        xaxis={"showgrid": False, "tickfont": {"color": MUTED}, "linecolor": GRID},
    )
    return fig


def _table(points: list[CallPoint]) -> html.Table:
    rows = []
    prev: CallPoint | None = None
    for i, p in enumerate(points):
        change = None if prev is None else p.tone - prev.tone
        css = (
            ""
            if change is None or abs(change) < 0.005
            else ("erw-text-positive" if change > 0 else "erw-text-negative")
        )
        rows.append(
            html.Tr(
                [
                    html.Td(f"{i + 1}. {p.label}"),
                    html.Td(f"{p.run_date:%d %b %Y}", className="text-nowrap"),
                    html.Td(_fmt(p.tone)),
                    html.Td(_fmt(change) if change is not None else "-", className=css),
                    html.Td(_fmt(p.prepared)),
                    html.Td(_fmt(p.qa)),
                    html.Td(_fmt(p.outlook)),
                    html.Td(_fmt(p.negative_share, pct=True)),
                ]
            )
        )
        prev = p
    head = ("Call", "Run date", "Net tone", "vs previous", "Prepared", "Q&A", "Outlook", "Negative share")
    return html.Table(
        [html.Thead(html.Tr([html.Th(h) for h in head])), html.Tbody(rows)],
        className="table table-sm erw-compare mt-2",
    )


def section(ticker: str) -> html.Div:
    """The company-page card. Shows an empty state until a call has been accepted."""
    points = company_calls(session_factory(), ticker)
    title = html.Div(
        [
            html.I(className="bi bi-soundwave"),
            "Earnings call sentiment over time",
            html.Span(
                f"{len(points)} call{'s' if len(points) != 1 else ''} · FinBERT · AI-generated",
                className="erw-count",
            ),
        ],
        className="erw-card-title",
    )
    if not points:
        body: list[Any] = [
            html.Div(
                [
                    html.I(className="bi bi-graph-up"),
                    html.H5("No scored calls yet"),
                    html.Div(
                        "Score a call with the sentiment reader in Stage 2 (or Stage 3 of an earnings "
                        "update) and accept the proposal; each accepted call adds a point here."
                    ),
                ],
                className="erw-empty",
                style={"padding": "28px 12px"},
            )
        ]
    else:
        latest, first = points[-1], points[0]
        lead = (
            f"Latest call ({latest.label}) net tone {_fmt(latest.tone)}"
            + (f", {_fmt(latest.tone - points[-2].tone)} vs the previous call" if len(points) > 1 else "")
            + (f"; {_fmt(latest.tone - first.tone)} since the first scored call." if len(points) > 2 else ".")
        )
        body = [
            html.Div(lead),
            dcc.Graph(
                figure=figure(points),
                config={"displayModeBar": False, "responsive": True},
                className="erw-call-chart",
            ),
            html.Small(
                "Tone = P(positive) − P(negative) per sentence, averaged; −1 to +1. Compare calls scored by "
                "the same model; treat moves as prompts to check the numbers, not as facts.",
                className="erw-hint d-block",
            ),
            html.Details(
                [html.Summary(f"Values by call ({len(points)})"), _table(points)],
                className="erw-history",
                open=len(points) <= 6,
            ),
        ]
    return html.Div([title, *body], className="erw-card")
