"""Coverage tab (placeholder). Coverage -> Industry -> Company tabs, master models and report archive
come with their own issue. Shows runs whose Stage 6 is approved."""

from __future__ import annotations

import dash_bootstrap_components as dbc
from dash import html

from app.services import session_factory
from erw.services.coverage import completed_runs


def layout() -> html.Div:
    done = completed_runs(session_factory())
    body = (
        dbc.ListGroup([dbc.ListGroupItem(f"{r.ticker or '-'}: {r.title}") for r in done])
        if done
        else html.P("No approved research yet. A run appears here once Stage 6 is approved.")
    )
    return html.Div([html.H4("Coverage"), body], className="p-3")


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    return None
