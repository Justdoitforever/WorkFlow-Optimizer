"""Site Lab tab (placeholder; owned by the Site Lab work). Reads feedback_log; subscribes to
erw.services.events for live ReviewEvents."""

from __future__ import annotations

from dash import html


def layout() -> html.Div:
    return html.Div(
        [
            html.H4("Site Lab"),
            html.P("Improvement backlog, feedback log, methodology notes and agent metrics."),
        ],
        className="p-3",
    )


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    return None
