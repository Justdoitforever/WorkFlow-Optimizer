"""Coverage tab (blueprint 2.2 G): Coverage -> Industry -> Company.

List view: covered companies grouped by industry; click one to open its page.
Company page: the research report rendered in the page, with a Reports dropdown listing every archived
report and the date it was completed; the master valuation model (download as Excel, plus earlier
versions).
Data comes from erw.services.coverage; the workbook from erw.export.excel.
"""

from __future__ import annotations

from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

from app.components import call_sentiment_chart, update_notice
from app.components.report_view import report_view
from app.services import session_factory
from erw.domain.models import StageId
from erw.export.excel import (
    estimate_table_for,
    master_model_xlsx,
    model_filename,
    report_filename,
    report_markdown,
)
from erw.export.report_pdf import report_pdf
from erw.services import coverage as cov

P = "cov"


def layout() -> html.Div:
    return html.Div(
        [
            dcc.Store(id=f"{P}-selected", data=None),
            dcc.Download(id=f"{P}-download"),
            html.Div(id=f"{P}-dl-msg", className="mb-2"),  # report-check errors in the file just exported
            update_notice.coverage_bar(),  # new results on SEC EDGAR since each company's approved run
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

    report_card = html.Div(_report_card(co, m), id=f"{P}-report-card", className="erw-card")
    return html.Div([header, report_card, model_card, call_sentiment_chart.section(co.ticker)])


def _report_card(co: cov.Company, run: cov.CompletedRun) -> list[Any]:
    """Research report viewer: a Reports dropdown listing every archived report with its completion
    date, and the chosen report rendered in the page (latest by default)."""
    picker = dbc.DropdownMenu(
        label=f"Reports ({len(co.runs)})",
        color="outline-secondary",
        size="sm",
        align_end=True,
        className="erw-report-picker",
        children=[
            dbc.DropdownMenuItem("Completed research reports, newest first", header=True),
            *[
                dbc.DropdownMenuItem(
                    [
                        html.Span(
                            [html.I(className="bi bi-check2 me-1") if r is run else None, r.report_title]
                        ),
                        html.Span(f"{_date(r)} · v{r.model_version}", className="erw-muted"),
                    ],
                    id={"type": f"{P}-pick", "run": r.run.run_id},
                    n_clicks=0,
                    active=r is run,
                )
                for r in co.reports
            ],
        ],
    )
    head = html.Div(
        [
            html.Div(
                [
                    html.Div(
                        [html.I(className="bi bi-journal-richtext"), "Research report"],
                        className="erw-card-title mb-1",
                    ),
                    html.Div(
                        f"Completed {_date(run)} · model v{run.model_version} · approved by "
                        f"{run.approved_by or '-'} · run “{run.run.title}”",
                        className="erw-muted",
                    ),
                    html.Div(
                        _quality_line(run), className="erw-muted", title="Advisory; see Stage 6, Quality"
                    ),
                ]
            ),
            html.Div(
                [
                    picker,
                    _dl_button("report", run.run.run_id, "Markdown", "bi-download", at="viewer"),
                    _dl_button("report_pdf", run.run.run_id, "PDF", "bi-file-earmark-pdf", at="viewer"),
                ],
                className="d-flex gap-2 align-items-center",
            ),
        ],
        className="erw-report-head",
    )
    note = html.Small(
        "Reports are archived, never overwritten: each completed run adds one, pinned to the model version "
        "it came from.",
        className="erw-hint d-block mt-3",
    )
    report = report_view(
        run.view,
        brief=run.brief,
        valuation=run.payloads.get(StageId.VALUATION, {}),
        forecast=run.payloads.get(StageId.FORECAST, {}),
        data=_report_data(run),
    )
    return [head, report, note]


def _quality_line(run: cov.CompletedRun) -> str:
    """The report's quality score as one line (advisory; erw.services.report_quality). "" if none."""
    from app.components.exhibit_view import report_data
    from erw.services import report_quality as rq

    inherited = {StageId(s).key: p for s, p in run.payloads.items() if p and s != StageId.VIEW}
    try:  # the same data the Stage 6 Quality tab scores with (Street, prices), memoised per run
        data = report_data(inherited, run.view, run.run.run_id)
    except Exception:  # noqa: BLE001 - context only
        data = None
    return rq.summary_line(run.view, inherited, run.run.run_id, data=data) or ""


def _check_banner(run: cov.CompletedRun) -> Any:
    """Warning for an export whose report still has consistency errors (erw.services.report_checks):
    a completed report can fall out of step when an upstream stage is edited afterwards."""
    from app.components.report_editor import export_banner
    from erw.services import report_checks as rc

    inherited = {StageId(s).key: p for s, p in run.payloads.items() if p and StageId(s) != StageId.VIEW}
    try:
        return export_banner(rc.run(run.view, inherited).errors)
    except Exception:  # noqa: BLE001 - a checker fault must never stop a download
        return ""


def _report_data(run: cov.CompletedRun) -> Any:
    """Exhibit data for a completed run (None when the report has no exhibits)."""
    if not (run.view.get("exhibits") or []):
        return None
    from app.components.exhibit_view import report_data

    inherited = {StageId(s).key: p for s, p in run.payloads.items() if p}
    return report_data(inherited, run.view, run.run.run_id)


def _find(ticker: str | None, run_id: str) -> tuple[cov.Company, cov.CompletedRun] | None:
    for co in cov.companies(session_factory()):
        if ticker and co.ticker != ticker:
            continue
        for r in co.runs:
            if r.run.run_id == run_id:
                return co, r
    return None


# ------------------------------------------------------------------ callbacks
def _decisions(run):  # type: ignore[no-untyped-def]
    """The run's accepted proposals for the model's Sources sheet; None (said on the sheet) if unreadable."""
    try:
        from app.services import workflow
        from erw.services import trace

        return trace.decisions_for_run(workflow(), run.run.run_id)
    except Exception:  # noqa: BLE001 - the workbook still downloads; the column says "not loaded"
        return None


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
        Output(f"{P}-dl-msg", "children"),
        Input({"type": f"{P}-dl", "kind": ALL, "run": ALL, "at": ALL}, "n_clicks"),
        State(f"{P}-selected", "data"),
        prevent_initial_call=True,
    )
    def _download(_clicks, ticker):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered[0].get("value"):
            return no_update, no_update
        found = _find(ticker, trig["run"])
        if found is None:
            return no_update, no_update
        co, run = found
        banner = _check_banner(run)  # the same checks as Stage 6: the file downloads, with a warning
        if trig["kind"] == "model":
            est = estimate_table_for(co, run, session_factory())
            data = master_model_xlsx(co, run, est, _decisions(run))
            return dcc.send_bytes(data, model_filename(co, run)), banner
        if trig["kind"] == "report_pdf":
            meta = (
                f"{co.name} ({co.ticker}) · completed {run.approved_at:%d %b %Y} · "
                f"model v{run.model_version} · approved by {run.approved_by or '-'}"
                if run.approved_at
                else ""
            )
            return dcc.send_bytes(
                report_pdf(run.view, co.name, co.ticker, meta, data=_report_data(run)),
                report_filename(co, run).removesuffix(".md") + ".pdf",
            ), banner
        md = dict(content=report_markdown(co, run), filename=report_filename(co, run), type="text/markdown")
        return md, banner

    @app.callback(
        Output(f"{P}-report-card", "children"),
        Input({"type": f"{P}-pick", "run": ALL}, "n_clicks"),
        State(f"{P}-selected", "data"),
        prevent_initial_call=True,
    )
    def _pick(_clicks, ticker):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered[0].get("value"):
            return no_update
        found = _find(ticker, trig["run"])
        if found is None:
            return no_update
        return _report_card(*found)
