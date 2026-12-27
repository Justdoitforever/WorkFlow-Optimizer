"""Trace a number: the chain from a figure back to its source (erw.services.trace).

On the Stage 3, 4 and 5 pages: pick a line and a year, see its chain. On Stage 6: every number in the
report's text and table exhibits, the ones with no traceable source listed first.
"""

from __future__ import annotations

from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html

from erw.domain.models import StageId
from erw.services import report_numbers as rn
from erw.services import trace

ICON = {
    trace.DOCUMENT: "bi-file-earmark-text",
    trace.HISTORY: "bi-table",
    trace.FORECAST: "bi-graph-up",
    trace.DRIVER: "bi-sliders",
    trace.VALUATION: "bi-calculator",
    trace.INPUT: "bi-box-arrow-in-right",
    trace.DECISION: "bi-person-check",
    trace.NOTE: "bi-info-circle",
}
MAX_SHOWN = 400  # numbers listed on the Stage 6 tab (a report has a few hundred)


def _id(stage: StageId, part: str) -> str:
    return f"trace-{int(stage)}-{part}"


# ------------------------------------------------------------------------------------ one chain
def chain_view(chain: trace.Chain) -> html.Div:
    steps = [
        html.Li(
            [
                html.I(className=f"bi {ICON.get(s.kind, 'bi-dot')} me-1"),
                html.Span(trace.KIND_LABEL.get(s.kind, s.kind) + ": ", className="erw-muted"),
                html.B(s.title),
                html.Div(s.detail, className="small") if s.detail else None,
                html.A(s.url, href=s.url, target="_blank", rel="noopener", className="small d-block")
                if s.url
                else None,
            ],
            className="erw-trace-step",
        )
        for s in chain.steps
    ]
    return html.Div(
        [
            html.Div(
                [
                    html.B(chain.label),
                    html.Span(f" {chain.shown}" if chain.shown else ""),
                    html.Span(
                        "Traced" if chain.traced else "No traceable source",
                        className="erw-badge ms-2 "
                        + ("erw-badge-approved" if chain.traced else "erw-badge-stale"),
                    ),
                ]
            ),
            html.Div(chain.gap, className="small text-danger") if chain.gap else None,
            html.Ol(steps, className="erw-trace-chain") if steps else None,
        ],
        className="erw-trace",
    )


# ------------------------------------------------------------------------------------ Stage 3-5 panel
def layout(stage: StageId) -> html.Details:
    return html.Details(
        [
            html.Summary([html.I(className="bi bi-signpost-split me-1"), "Trace a number"]),
            html.Small(
                "Pick a figure to see where it comes from: the filing and XBRL tag, the Stage 3 line, the "
                "formula and drivers, and the proposal you accepted. A figure with no source is marked.",
                className="erw-hint d-block mb-2",
            ),
            html.Div(
                [
                    dcc.Dropdown(id=_id(stage, "line"), placeholder="Line", style={"minWidth": "260px"}),
                    dcc.Dropdown(
                        id=_id(stage, "case"),
                        options=[
                            {"label": rn.CASE_LABEL[c].capitalize(), "value": c}
                            for c in ("base", "upside", "downside")
                        ],
                        value="base",
                        clearable=False,
                        style={
                            "minWidth": "130px",
                            "display": "block" if stage == StageId.FORECAST else "none",
                        },
                    ),
                    dcc.Dropdown(
                        id=_id(stage, "year"),
                        placeholder="Year",
                        style={
                            "minWidth": "110px",
                            "display": "none" if stage == StageId.VALUATION else "block",
                        },
                    ),
                ],
                className="d-flex gap-2 flex-wrap mb-2",
            ),
            html.Div(id=_id(stage, "out")),
        ],
        className="erw-history erw-trace-panel",
        open=False,
    )


def options(
    stage: StageId, payload: dict[str, Any], inherited: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[int]]:
    """(lines, years) the page's stage holds, for the two dropdowns."""
    refs = rn.references({**inherited, stage.key: payload}, {})
    if stage == StageId.VALUATION:
        keys = [k for k in refs.flat if k in trace.VALUATION_FORMULAS or k == "probability"]
        return [{"label": trace._label(refs, k), "value": k} for k in keys], []  # noqa: SLF001
    case = "" if stage == StageId.HISTORY else "base"
    keys = [k for k, by in refs.series.items() if by.get(case) and not k.startswith(("co.", "seg:"))]
    years = sorted({y for k in keys for y in refs.series[k][case]})
    lines = sorted(({"label": trace._label(refs, k), "value": k} for k in keys), key=lambda o: o["label"])  # noqa: SLF001
    return lines, years


def one(
    stage: StageId,
    payload: dict[str, Any],
    inherited: dict[str, Any],
    run_id: str | None,
    line: str,
    case: str,
    year: int | None,
) -> trace.Chain:
    inh = {**inherited, stage.key: payload}
    decisions = decisions_of(run_id)
    if stage == StageId.VALUATION:
        return trace.valuation(inh, line, decisions=decisions)
    if year is None:
        return trace.Chain(line, gap="Pick a year.")
    if stage == StageId.HISTORY:
        return trace.history(inh, line, int(year), decisions=decisions)
    return trace.forecast(inh, line, case or "base", int(year), decisions=decisions)


def decisions_of(run_id: str | None) -> trace.Decisions:
    if not run_id:
        return trace.NO_RECORDS
    try:
        from app.services import workflow

        return trace.decisions_for_run(workflow(), run_id)
    except Exception:  # noqa: BLE001 - the chain then says the decision record was not loaded
        return trace.NO_RECORDS


def register_callbacks(app, stage: StageId, payload_id: Any, inherited_id: Any) -> None:  # type: ignore[no-untyped-def]
    from app.components.plan_view import load

    @app.callback(
        Output(_id(stage, "line"), "options"),
        Output(_id(stage, "year"), "options"),
        Input(payload_id, "value"),
        State(inherited_id, "children"),
    )
    def _options(payload_text, inherited_text):  # type: ignore[no-untyped-def]
        payload = load(payload_text)
        if not payload:
            return [], []
        try:
            lines, years = options(stage, payload, load(inherited_text))
        except Exception:  # noqa: BLE001 - an unreadable draft offers nothing to trace
            return [], []
        return lines, [{"label": f"FY{y}", "value": y} for y in years]

    @app.callback(
        Output(_id(stage, "out"), "children"),
        Input(_id(stage, "line"), "value"),
        Input(_id(stage, "case"), "value"),
        Input(_id(stage, "year"), "value"),
        State(payload_id, "value"),
        State(inherited_id, "children"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _show(line, case, year, payload_text, inherited_text, run_id):  # type: ignore[no-untyped-def]
        if not line:
            return None
        if stage != StageId.VALUATION and year is None:
            return html.Small("Pick a year.", className="erw-hint")
        try:
            chain = one(stage, load(payload_text), load(inherited_text), run_id, line, case, year)
        except Exception as exc:  # noqa: BLE001 - said in the panel; the stage page keeps working
            return dbc.Alert(f"The trace could not be built ({type(exc).__name__}: {exc}).", color="warning")
        return chain_view(chain)


# ------------------------------------------------------------------------------------ Stage 6 tab
def tab() -> html.Div:
    return html.Div(
        [
            html.Small(
                "Every number in the report's text and table exhibits, traced back through Stage 5, 4 and 3 "
                "to the filing, and to the proposal you accepted. Numbers with no traceable source come "
                "first: check each against its sentence's own source, or change it.",
                className="erw-hint d-block mb-2",
            ),
            dcc.Loading(html.Div(id="rep-trace-body"), type="dot"),
        ]
    )


def _entry(e: trace.Entry) -> html.Details:
    return html.Details(
        [
            html.Summary(
                [
                    html.B(e.text),
                    html.Span(f" {e.chain.label}" if e.chain.label != e.text else ""),
                    html.Span(f" · {e.where}", className="erw-muted"),
                ]
            ),
            html.Div(e.sentence, className="small erw-muted mb-1"),
            chain_view(e.chain),
            html.Div(
                ["The sentence's own source: ", *[_cite(c) for c in e.cited]],
                className="small",
            )
            if e.cited
            else None,
        ],
        className="erw-trace-entry",
    )


def _cite(c: str) -> Any:
    if c.startswith("http"):
        return html.A(c, href=c, target="_blank", rel="noopener", className="me-2")
    return html.Span(c, className="me-2")


def report_view(result: trace.ReportTrace) -> list[Any]:
    untraced, traced = result.untraced, result.traced
    out: list[Any] = [
        html.P(
            [
                html.B(f"{len(result.entries)} numbers: "),
                f"{len(traced)} traced to a source, ",
                html.B(f"{len(untraced)} with no traceable source."),
            ]
        )
    ]
    out += [dbc.Alert(p, color="warning") for p in result.problems]
    if untraced:
        out.append(html.H6("No traceable source (audit list)"))
        out.append(
            html.Table(
                [
                    html.Thead(html.Tr([html.Th(h) for h in ("Where", "Number", "Why", "Sentence")])),
                    html.Tbody(
                        [
                            html.Tr(
                                [
                                    html.Td(e.where),
                                    html.Td(html.B(e.text)),
                                    html.Td(
                                        [
                                            e.chain.gap,
                                            *([" Cited: ", *[_cite(c) for c in e.cited]] if e.cited else []),
                                        ]
                                    ),
                                    html.Td(e.sentence[:220], className="erw-muted"),
                                ]
                            )
                            for e in untraced[:MAX_SHOWN]
                        ]
                    ),
                ],
                className="erw-ex-table erw-trace-audit",
            )
        )
    if traced:
        out.append(html.H6("Traced", className="mt-3"))
        out += [_entry(e) for e in traced[:MAX_SHOWN]]
    if len(traced) > MAX_SHOWN or len(untraced) > MAX_SHOWN:
        out.append(html.Small(f"The first {MAX_SHOWN} of each list are shown.", className="erw-hint"))
    return out


def report_result(view: dict[str, Any], inherited: dict[str, Any], run_id: str | None) -> trace.ReportTrace:
    """The report's trace, table exhibits included (built the way the report shows them)."""
    tables: list[tuple[str, list[list[str]]]] = []
    problems: list[str] = []
    try:
        from app.components.exhibit_view import report_data
        from erw.exhibits import catalog

        data = report_data(inherited, view, run_id)
        for n, ex in enumerate(view.get("exhibits") or [], start=1):
            if not isinstance(ex, dict):
                continue
            built = catalog.build(str(ex.get("chart") or ""), data, {"settings": ex.get("settings") or ""})
            if built.table:
                tables.append((f"Exhibit {n} (table)", [[str(c) for c in r] for r in built.table]))
    except Exception as exc:  # noqa: BLE001 - said on the tab; the text is still traced
        problems.append(f"The table exhibits could not be read ({type(exc).__name__}: {exc}): not traced.")
    result = trace.report(inherited, view, decisions=decisions_of(run_id), tables=tables)
    result.problems = problems + result.problems
    return result
