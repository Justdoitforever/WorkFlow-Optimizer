"""Coverage company page: earnings-call sentiment, call by call.

Shows the latest scored call in full (the shared call-detail view: tone tiles including the change vs
the previous call, sentence mix, tone by section and speaker, and the most negative / positive sentences
with the words that drove each score and why). Earlier calls are listed newest first, each expandable
to the same detail, with a compact table of tone by call. Data: every FinBERT summary accepted into a
run for the company (``erw.services.call_sentiment``). AI-generated.
"""

from __future__ import annotations

from typing import Any

from dash import html

from app.components import sentiment_view as sv
from app.services import session_factory
from erw.services.call_sentiment import CallPoint, company_calls


def _meta(p: CallPoint) -> str:
    return f"From the run “{p.run_title}” ({p.run_date:%d %b %Y}) · Stage {int(p.stage)}"


def _table(points: list[CallPoint]) -> html.Table:
    rows = []
    for i, p in enumerate(points):
        change = None if i == 0 else p.tone - points[i - 1].tone
        css = ""
        if change is not None and abs(change) >= 0.005:
            css = "erw-text-positive" if change > 0 else "erw-text-negative"
        rows.append(
            html.Tr(
                [
                    html.Td(p.label),
                    html.Td(f"{p.run_date:%d %b %Y}", className="text-nowrap"),
                    html.Td(sv.fmt_tone(p.tone)),
                    html.Td(sv.fmt_tone(change) if change is not None else "-", className=css),
                    html.Td(sv.fmt_tone(p.prepared)),
                    html.Td(sv.fmt_tone(p.qa)),
                    html.Td(sv.fmt_tone(p.outlook)),
                    html.Td("-" if p.negative_share is None else f"{p.negative_share:.0%}"),
                ]
            )
        )
    head = ("Call", "Run date", "Net tone", "vs previous", "Prepared", "Q&A", "Outlook", "Negative share")
    return html.Table(
        [html.Thead(html.Tr([html.Th(h) for h in head])), html.Tbody(list(reversed(rows)))],
        className="table table-sm erw-compare mt-2",
    )


def section(ticker: str) -> html.Div:
    """The company-page card. Shows an empty state until a call has been accepted."""
    points = company_calls(session_factory(), ticker)
    title = html.Div(
        [
            html.I(className="bi bi-soundwave"),
            "Earnings call sentiment",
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
                    html.I(className="bi bi-chat-square-quote"),
                    html.H5("No scored calls yet"),
                    html.Div(
                        "Score a call with the sentiment reader in Stage 2 (or Stage 3 of an earnings "
                        "update) and accept the proposal; it appears here with its details."
                    ),
                ],
                className="erw-empty",
                style={"padding": "28px 12px"},
            )
        ]
        return html.Div([title, *body], className="erw-card")

    latest = points[-1]
    previous = points[-2] if len(points) > 1 else None
    body = [
        html.Div(
            [
                html.Div(f"Latest call: {latest.label}", className="erw-call-title"),
                html.Small(_meta(latest), className="erw-muted"),
            ],
            className="mb-3",
        ),
        sv.detail(latest.summary, previous=previous.summary if previous else None),
    ]
    if len(points) > 1:
        earlier = []
        for i in range(len(points) - 2, -1, -1):
            p = points[i]
            prior = points[i - 1].summary if i > 0 else None
            earlier.append(
                html.Details(
                    [
                        html.Summary(
                            [
                                html.Span(p.label, className="erw-call-title"),
                                html.Span(
                                    f"  net tone {sv.fmt_tone(p.tone)} · {p.run_date:%d %b %Y}",
                                    className="erw-muted",
                                ),
                            ]
                        ),
                        html.Div(
                            [
                                html.Small(_meta(p), className="erw-muted d-block mb-2"),
                                sv.detail(p.summary, previous=prior),
                            ],
                            className="mt-2",
                        ),
                    ],
                    className="erw-call-earlier",
                )
            )
        body += [
            html.Div("Earlier calls", className="erw-label mt-4"),
            *earlier,
            html.Details(
                [html.Summary(f"Tone by call ({len(points)})"), _table(points)],
                className="erw-history",
            ),
        ]
    return html.Div([title, *body], className="erw-card")
