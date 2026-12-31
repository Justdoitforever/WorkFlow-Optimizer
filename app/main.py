"""Dash app shell. Run with ``uv run python -m app``.

Styling lives in ``app/assets/theme.css`` (served automatically by Dash). The top-level ``dcc.Tabs``
still holds every page; its own tab strip is hidden and the header buttons set its value.
"""

from __future__ import annotations

import os

import dash_bootstrap_components as dbc
from dash import Dash, Input, Output, ctx, dcc, html

from app import version
from app.components import (
    agent_dropdown,
    doc_store,
    inherited_view,
    news_bubble,
    plan_view,
    table_editor,
    terminal_panel,
    version_diff,
)
from app.registry import TABS
from erw.config import settings

DISCLAIMER = "Personal research for educational purposes only. Not investment advice."
FONTS = (
    "https://fonts.googleapis.com/css2?family=Source+Sans+3:wght@400;500;600;700"
    "&family=Source+Serif+4:opsz,wght@8..60,500;8..60,600&display=swap"
)


def nav_id(tab_id: str) -> str:
    return f"nav-{tab_id}"


def _nav_class(active: bool) -> str:
    return "erw-nav-link active" if active else "erw-nav-link"


def _header() -> html.Header:
    return html.Header(
        html.Div(
            [
                html.Div(
                    [
                        html.Div(html.I(className="bi bi-graph-up-arrow"), className="erw-brand-mark"),
                        html.Div(
                            [
                                html.Div("Equity Research Workbench", className="erw-brand-name"),
                                html.Div("Research · Model · Value · Decide", className="erw-brand-sub"),
                            ]
                        ),
                    ],
                    className="erw-brand",
                ),
                html.Nav(
                    [
                        html.Button(
                            [html.I(className=f"bi {t.icon}"), t.label],
                            id=nav_id(t.id),
                            n_clicks=0,
                            className=_nav_class(i == 0),
                        )
                        for i, t in enumerate(TABS)
                    ],
                    className="erw-nav",
                ),
                news_bubble.header_button(),  # unread major news, on every page
                html.Div(
                    [html.I(className="bi bi-person-circle"), settings().analyst],
                    className="erw-header-meta",
                ),
            ],
            className="erw-header-inner",
        ),
        className="erw-header",
    )


def create_app() -> Dash:
    app = Dash(
        __name__,
        title="Equity Research Workbench",
        external_stylesheets=[dbc.themes.BOOTSTRAP, dbc.icons.BOOTSTRAP, FONTS],
        suppress_callback_exceptions=True,
    )

    def layout() -> html.Div:
        return html.Div(
            [
                _header(),
                html.Main(
                    dcc.Tabs(
                        id="app-tabs",
                        value=TABS[0].id,
                        className="erw-nav-strip",
                        children=[dcc.Tab(label=t.label, value=t.id, children=t.layout()) for t in TABS],
                    ),
                    className="erw-main",
                ),
                news_bubble.panel(),
                html.Footer(
                    [
                        html.I(className="bi bi-info-circle"),
                        DISCLAIMER,
                        html.Span(version.current().line(), id="app-version", className="erw-footer-version"),
                    ],
                    className="erw-footer",
                ),
            ]
        )

    app.layout = layout

    @app.server.route("/healthz")
    def _healthz():  # type: ignore[no-untyped-def]
        # The live-server supervisor checks a new server answers, and on which commit, before switching
        # ... and reads ``memory`` on every check: past its limit it starts a fresh copy of the app
        # and switches over (scripts/live_server.py, docs/perf/memory.md).
        from erw import memory

        v = version.current()
        return {"ok": True, "commit": v.commit, "started": v.started, "memory": memory.usage()}

    @app.callback(
        Output("app-tabs", "value"),
        *[Output(nav_id(t.id), "className") for t in TABS],
        *[Input(nav_id(t.id), "n_clicks") for t in TABS],
        prevent_initial_call=True,
    )
    def _navigate(*_clicks):  # type: ignore[no-untyped-def]
        chosen = str(ctx.triggered_id).removeprefix("nav-")
        return chosen, *[_nav_class(t.id == chosen) for t in TABS]

    for tab in TABS:
        tab.register_callbacks(app)
    inherited_view.register_callbacks(app)  # "What this stage builds on" in every stage panel
    doc_store.register_callbacks(app)  # the run's research documents, in every stage's inputs card
    agent_dropdown.register_callbacks(app)  # Agent button + collapsible agent panel in every stage header
    table_editor.register_callbacks(app)  # "Edit as tables" in every stage panel
    version_diff.register_callbacks(app)  # "Compare versions" in every stage panel
    plan_view.register_callbacks(app)  # the brief's key questions at the top of stages 2-6
    terminal_panel.register_callbacks(app)  # terminal-export upload slots (Stages 2 and 5)
    news_bubble.register_callbacks(app)  # the news badge in the header and its panel
    return app


def main() -> None:
    cfg = settings()
    # The news check's own schedule (daily or weekly, and a catch-up at start-up). In debug mode the
    # reloader runs this function twice: only the serving process starts the thread.
    if news_bubble.automatic() and (not cfg.debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true"):
        news_bubble.scheduler().start()
    # Hot reload stays on in debug mode; the floating dev-tools bar is off (errors still reach the log).
    create_app().run(host=cfg.host, port=cfg.port, debug=cfg.debug, dev_tools_ui=False)


if __name__ == "__main__":
    main()
