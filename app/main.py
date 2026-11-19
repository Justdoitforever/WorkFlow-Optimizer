"""Dash app shell. Run with ``uv run python -m app``."""

from __future__ import annotations

import dash_bootstrap_components as dbc
from dash import Dash, dcc, html

from app.registry import TABS
from erw.config import settings

DISCLAIMER = "Personal research for educational purposes only. Not investment advice."


def create_app() -> Dash:
    app = Dash(
        __name__,
        title="Equity Research Workbench",
        external_stylesheets=[dbc.themes.FLATLY],
        suppress_callback_exceptions=True,
    )

    def layout() -> html.Div:
        return dbc.Container(
            [
                html.H3("Equity Research Workbench", className="mt-3 mb-0"),
                html.Small(DISCLAIMER, className="text-muted"),
                dcc.Tabs(
                    id="app-tabs",
                    value=TABS[0].id,
                    className="mt-2",
                    children=[dcc.Tab(label=t.label, value=t.id, children=t.layout()) for t in TABS],
                ),
            ],
            fluid=True,
        )

    app.layout = layout
    for tab in TABS:
        tab.register_callbacks(app)
    return app


def main() -> None:
    cfg = settings()
    create_app().run(host=cfg.host, port=cfg.port, debug=cfg.debug)


if __name__ == "__main__":
    main()
