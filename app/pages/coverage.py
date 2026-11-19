"""Coverage tab (blueprint 2.2 G): Coverage -> Industry -> Company.

List view: covered companies grouped by industry; click one to open its page.
Company page: the master valuation model (download as Excel, plus earlier versions) and the archive of
completed research reports with the date each was completed (view or download each one).
Data comes from erw.services.coverage; the workbook from erw.export.excel.
"""

from __future__ import annotations

from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

from app.components import call_sentiment_chart
from app.services import session_factory
from erw.domain.models import StageId
from erw.export.excel import master_model_xlsx, model_filename, report_filename, report_markdown
from erw.services import coverage as cov

P = "cov"


def layout() -> html.Div:
    return html.Div(
        [
            dcc.Store(id=f"{P}-selected", data=None),
            dcc.Download(id=f"{P}-download"),
            dbc.Modal(
                [
                    dbc.ModalHeader(dbc.ModalTitle(id=f"{P}-modal-title")),
                    dbc.ModalBody(dcc.Markdown(id=f"{P}-modal-body", className="erw-report")),
                ],
                id=f"{P}-modal",
                size="xl",
                scrollable=True,
                is_open=False,
            ),
            html.Div(id=f"{P}-body", children=_list_view()),
        ]
    )


# ------------------------------------------------------------------ helpers
def _date(run: cov.CompletedRun) -> str:
    return f"{run.approved_at:%d %b %Y}" if run.approved_at else "-"


def _price(run: cov.CompletedRun) -> float | None:
    p = (run.payloads.get(StageId.VALUATION, {}).get("wacc_build") or {}).get("share_price")
    v = p.get("value") if isinstance(p, dict) else p
    return float(v) if isinstance(v, (int, float)) else None


def _money(v: Any) -> str:
    return f"${v:,.2f}" if isinstance(v, (int, float)) else "-"


def _page_head(title: str, sub: str, extra: Any = None) -> html.Div:
    return html.Div(
        [
            html.Div([html.H1(title, className="erw-page-title"), html.P(sub, className="erw-page-sub")]),
            extra,
        ],
        className="erw-page-head",
    )


# ------------------------------------------------------------------ list view
def _list_view() -> html.Div:
    groups = cov.by_industry(session_factory())
    head = _page_head(
        "Coverage",
        "Covered companies by industry. Open a company for its master valuation model and report archive.",
    )
    if not groups:
        return html.Div(
            [
                head,
                html.Div(
                    html.Div(
                        [
                            html.I(className="bi bi-collection"),
                            html.H5("No covered companies yet"),
                            html.Div("A company appears here once a research run's Stage 6 is approved."),
                        ],
                        className="erw-empty",
                    ),
                    className="erw-card",
                ),
            ]
        )
    sections = []
    for industry, cos in groups.items():
        rows = []
        for co in cos:
            m = co.master
            view = m.view
            rows.append(
                html.Button(
                    [
                        html.Span(co.ticker, className="erw-ticker"),
                        html.Div(
                            [
                                html.Div(co.name, className="erw-cov-name"),
                                html.Div(
                                    f"{view.get('rating_or_conviction') or 'No rating'} · value "
                                    f"{_money(view.get('price_target'))} · updated {_date(m)}",
                                    className="erw-cov-meta",
                                ),
                            ],
                            className="erw-cov-text",
                        ),
                        html.Span(f"Model v{m.model_version}", className="erw-pill"),
                        html.Span(
                            f"{len(co.runs)} report{'s' if len(co.runs) != 1 else ''}", className="erw-pill"
                        ),
                        html.I(className="bi bi-chevron-right erw-cov-chevron"),
                    ],
                    id={"type": f"{P}-open", "ticker": co.ticker},
                    n_clicks=0,
                    className="erw-cov-item erw-cov-link",
                    title=f"Open {co.ticker}",
                )
            )
        sections.append(
            html.Div(
                [
                    html.Div(
                        [
                            html.I(className="bi bi-diagram-3"),
                            industry,
                            html.Span(
                                f"{len(cos)} compan{'ies' if len(cos) != 1 else 'y'}", className="erw-count"
                            ),
                        ],
                        className="erw-card-title",
                    ),
                    *rows,
                ],
                className="erw-card",
            )
        )
    return html.Div([head, *sections])


# ------------------------------------------------------------------ company page
def _stat(label: str, value: Any, sub: str = "") -> html.Div:
    return html.Div(
        [
            html.Div(label, className="erw-label"),
            html.Div(value, className="erw-stat-value"),
            html.Div(sub, className="erw-stat-sub") if sub else None,
        ],
        className="erw-stat",
    )


def _dl_button(
    kind: str, run_id: str, label: str, icon: str, color: str = "outline-secondary", at: str = "main"
) -> dbc.Button:
    # "at" keeps ids unique when the same run's download appears twice (header and version history)
    return dbc.Button(
        [html.I(className=f"bi {icon}"), label],
        id={"type": f"{P}-dl", "kind": kind, "run": run_id, "at": at},
        n_clicks=0,
        color=color,
        size="sm",
    )


def _company_view(ticker: str) -> html.Div:
    co = cov.company(session_factory(), ticker)
    back = dbc.Button(
        [html.I(className="bi bi-arrow-left"), "All coverage"],
        id={"type": f"{P}-back", "i": 0},
        n_clicks=0,
        color="outline-secondary",
        size="sm",
    )
    if co is None:
        return html.Div([back, html.P(f"{ticker} is not in coverage.", className="mt-3")])
    m = co.master
    view = m.view
    price = _price(m)
    target = view.get("price_target")
    upside = (target / price - 1) if isinstance(target, (int, float)) and price else None
    edgar = f"https://www.sec.gov/edgar/browse/?CIK={co.cik.lstrip('0')}" if co.cik else None

    header = html.Div(
        [
            html.Div(
                [
                    back,
                    html.Div(
                        [
                            html.Span(co.ticker, className="erw-ticker erw-ticker-lg"),
                            html.Div(
                                [
                                    html.H1(co.name, className="erw-page-title"),
                                    html.Div(
                                        [
                                            html.Span(co.industry),
                                            html.Span(" · "),
                                            html.A(f"CIK {co.cik}", href=edgar, target="_blank")
                                            if edgar
                                            else html.Span("CIK -"),
                                        ],
                                        className="erw-page-sub",
                                    ),
                                ]
                            ),
                        ],
                        className="erw-co-title",
                    ),
                ]
            ),
            html.Div(
                [
                    _stat("View", view.get("rating_or_conviction") or "-"),
                    _stat(
                        "Value per share",
                        _money(target),
                        f"{upside:+.0%} vs {_money(price)}" if upside is not None else "",
                    ),
                    _stat(
                        "Fair value range",
                        " – ".join(_money(x) for x in view.get("fair_value_range") or []) or "-",
                    ),
                    _stat("Last updated", _date(m), f"model v{m.model_version}"),
                ],
                className="erw-stats",
            ),
        ],
        className="erw-card erw-co-head",
    )

    model_card = html.Div(
        [
            html.Div(
                [html.I(className="bi bi-file-earmark-spreadsheet"), "Master valuation model"],
                className="erw-card-title",
            ),
            html.Div(
                [
                    html.Div(
                        [
                            html.Div(
                                f"{co.ticker} master model · v{m.model_version}", className="erw-model-name"
                            ),
                            html.Div(
                                f"From the run “{m.run.title}”, approved {_date(m)} "
                                f"by {m.approved_by or '-'}. "
                                "Sheets: Cover, Valuation (live formulas), Forecast, Assumptions, History, "
                                "Checks, Report.",
                                className="erw-muted",
                            ),
                        ]
                    ),
                    _dl_button("model", m.run.run_id, "Download Excel model", "bi-download", "primary"),
                ],
                className="erw-model-row",
            ),
            html.Small(
                "To update the master model, run the process again for this company (for example after a "
                "new 10-Q): the next approved run becomes the next version.",
                className="erw-hint d-block mt-2",
            ),
            html.Details(
                [
                    html.Summary(f"Version history ({len(co.runs)})"),
                    html.Table(
                        [
                            html.Thead(html.Tr([html.Th(h) for h in ("Version", "Completed", "Run", "")])),
                            html.Tbody(
                                [
                                    html.Tr(
                                        [
                                            html.Td(f"v{r.model_version}" + (" (current)" if r is m else "")),
                                            html.Td(_date(r)),
                                            html.Td(r.run.title),
                                            html.Td(
                                                _dl_button(
                                                    "model",
                                                    r.run.run_id,
                                                    "Excel",
                                                    "bi-download",
                                                    at="history",
                                                )
                                            ),
                                        ]
                                    )
                                    for r in co.reports
                                ]
                            ),
                        ],
                        className="table table-sm mt-2",
                    ),
                ],
                className="erw-history",
            ),
        ],
        className="erw-card",
    )

    reports_card = html.Div(
        [
            html.Div(
                [
                    html.I(className="bi bi-journal-richtext"),
                    "Equity research reports",
                    html.Span(f"{len(co.runs)} archived", className="erw-count"),
                ],
                className="erw-card-title",
            ),
            html.Div(
                html.Table(
                    [
                        html.Thead(
                            html.Tr(
                                [html.Th(h) for h in ("Completed", "Report", "View", "Value", "Model", "")]
                            )
                        ),
                        html.Tbody(
                            [
                                html.Tr(
                                    [
                                        html.Td(_date(r), className="text-nowrap"),
                                        html.Td(r.report_title),
                                        html.Td(r.view.get("rating_or_conviction") or "-"),
                                        html.Td(_money(r.view.get("price_target")), className="text-nowrap"),
                                        html.Td(f"v{r.model_version}"),
                                        html.Td(
                                            html.Div(
                                                [
                                                    dbc.Button(
                                                        [html.I(className="bi bi-eye"), "View"],
                                                        id={"type": f"{P}-view", "run": r.run.run_id},
                                                        n_clicks=0,
                                                        color="outline-secondary",
                                                        size="sm",
                                                    ),
                                                    _dl_button(
                                                        "report", r.run.run_id, "Download", "bi-download"
                                                    ),
                                                ],
                                                className="d-flex gap-2 justify-content-end",
                                            )
                                        ),
                                    ]
                                )
                                for r in co.reports
                            ]
                        ),
                    ],
                    className="table table-sm table-hover align-middle",
                ),
                className="table-responsive",
            ),
            html.Small(
                "Reports are archived, never overwritten: each completed run adds one, pinned to the model "
                "version it came from.",
                className="erw-hint",
            ),
        ],
        className="erw-card",
    )
    return html.Div([header, model_card, call_sentiment_chart.section(co.ticker), reports_card])


def _find(ticker: str | None, run_id: str) -> tuple[cov.Company, cov.CompletedRun] | None:
    for co in cov.companies(session_factory()):
        if ticker and co.ticker != ticker:
            continue
        for r in co.runs:
            if r.run.run_id == run_id:
                return co, r
    return None


# ------------------------------------------------------------------ callbacks
def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(f"{P}-selected", "data"),
        Input({"type": f"{P}-open", "ticker": ALL}, "n_clicks"),
        Input({"type": f"{P}-back", "i": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def _select(_opens, _back):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not ctx.triggered or not ctx.triggered[0].get("value"):
            return no_update  # a button was just created, not clicked
        if isinstance(trig, dict) and "ticker" in trig:
            return trig["ticker"]
        return None  # back to the list

    @app.callback(
        Output(f"{P}-body", "children"),
        Input(f"{P}-selected", "data"),
        Input("app-tabs", "value"),
    )
    def _render(ticker, tab):  # type: ignore[no-untyped-def]
        if ctx.triggered_id == "app-tabs" and tab != "coverage":
            return no_update
        return _company_view(ticker) if ticker else _list_view()

    @app.callback(
        Output(f"{P}-download", "data"),
        Input({"type": f"{P}-dl", "kind": ALL, "run": ALL, "at": ALL}, "n_clicks"),
        State(f"{P}-selected", "data"),
        prevent_initial_call=True,
    )
    def _download(_clicks, ticker):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered[0].get("value"):
            return no_update
        found = _find(ticker, trig["run"])
        if found is None:
            return no_update
        co, run = found
        if trig["kind"] == "model":
            return dcc.send_bytes(master_model_xlsx(co, run), model_filename(co, run))
        return dict(content=report_markdown(co, run), filename=report_filename(co, run), type="text/markdown")

    @app.callback(
        Output(f"{P}-modal", "is_open"),
        Output(f"{P}-modal-title", "children"),
        Output(f"{P}-modal-body", "children"),
        Input({"type": f"{P}-view", "run": ALL}, "n_clicks"),
        State(f"{P}-selected", "data"),
        prevent_initial_call=True,
    )
    def _view(_clicks, ticker):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered[0].get("value"):
            return no_update, no_update, no_update
        found = _find(ticker, trig["run"])
        if found is None:
            return no_update, no_update, no_update
        co, run = found
        title = f"{co.ticker} research report · {_date(run)} · model v{run.model_version}"
        return True, title, report_markdown(co, run, header=False)
