"""Coverage tab (placeholder). Coverage -> Industry -> Company tabs, master models and report archive
come with their own issue (blueprint 2.2 G). Shows runs whose Stage 6 is approved."""

from __future__ import annotations

from dash import html

from app.services import session_factory
from erw.services.coverage import completed_runs


def layout() -> html.Div:
    done = completed_runs(session_factory())
    if done:
        body: html.Div = html.Div(
            [
                html.Div(
                    [
                        html.Span(r.ticker or "-", className="erw-ticker"),
                        html.Div(r.title),
                        html.Span("Stage 6 approved", className="erw-badge erw-badge-approved ms-auto"),
                    ],
                    className="erw-cov-item",
                )
                for r in done
            ],
            className="erw-card",
        )
    else:
        body = html.Div(
            html.Div(
                [
                    html.I(className="bi bi-collection"),
                    html.H5("No covered companies yet"),
                    html.Div("A company appears here once a research run's Stage 6 is approved."),
                ],
                className="erw-empty",
            ),
            className="erw-card",
        )
    return html.Div(
        [
            html.Div(
                html.Div(
                    [
                        html.H1("Coverage", className="erw-page-title"),
                        html.P(
                            "Covered companies by industry, each with a master model and a report archive.",
                            className="erw-page-sub",
                        ),
                    ]
                ),
                className="erw-page-head",
            ),
            body,
        ]
    )


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    return None
