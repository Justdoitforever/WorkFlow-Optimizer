"""Stage 4 work area: assumptions grid per case, integrated statements and model checks (blueprint 2.2 D).

The stage payload textarea (``pid("payload", 4)``) stays the single record the review gate saves. One
circular callback keeps everything in step:

* payload changes (draft created, proposal accepted, JSON edited) -> the engine recalculates statements
  and checks; the payload is rewritten only if they changed; tables are redrawn
* the analyst edits the grid (driver values in %, outlier justification) -> assumptions for that case are
  updated in the payload and the model recalculates

* the analyst moves a slider or types in its box (revenue growth path, margins, capex, D&A, working
  capital, operating tax rate, payout, interest, case weights) -> slider and box are synced, the input is
  written into the payload (erw.engine.discount) and the model recalculates; guard-rail warnings refresh

Discount rate, capital structure and terminal value are Stage 5 inputs (the forecast is the cash flows;
Stage 5 prices them), so changing them never reopens the forecast.

Press Save draft on the review-gate bar to keep the recalculated model.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, ctx, dash_table, dcc, html, no_update

from app.components import street_chip
from app.components.stage_panel import pid
from erw.domain.models import StageId
from erw.engine import consensus as cons
from erw.engine import discount as disc
from erw.engine.forecast import CASES, DRIVERS, recalc, required_drivers

STAGE = StageId.FORECAST
P = "fc"

LINES = {
    "income_statement": [
        ("revenue", "Revenue"),
        ("gross_profit", "Gross profit"),
        ("operating_expenses", "Operating expenses"),
        ("operating_income", "Operating income (EBIT)"),
        ("net_interest", "Net interest"),
        ("pretax_income", "Pre-tax income"),
        ("income_tax", "Income tax"),
        ("net_income", "Net income"),
    ],
    "cash_flow": [
        ("net_income", "Net income"),
        ("da", "D&A"),
        ("change_nwc", "Increase in working capital"),
        ("cash_from_operations", "Cash from operations"),
        ("capex", "Capex"),
        ("payout", "Buybacks + dividends"),
        ("net_change_cash", "Net change in cash"),
    ],
    "balance_sheet": [
        ("cash", "Cash"),
        ("net_working_capital", "Net working capital"),
        ("other_net_assets", "Other net operating assets"),
        ("total_net_assets", "Total net assets"),
        ("debt", "Debt"),
        ("equity", "Equity"),
    ],
}
CHECK_LABELS = {
    "all_drivers_complete": "Every driver set for every year",
    "balance_sheet_balances": "Balance sheet balances",
    "cash_roll_forward_ties": "Cash roll-forward ties",
    "fcf_reconciles": "Free cash flow reconciles",
    "cash_never_negative": "Cash never negative",
}


def _load(text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(text) if text and text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _same(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


# ------------------------------------------------------------------ grid <-> assumptions (pure, tested)
def grid_rows(payload: dict[str, Any], case: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """DataTable rows (percent values) and columns for one case."""
    base = (payload.get("schedules") or {}).get("base") or {}
    periods: list[str] = base.get("periods", [])
    by_driver = {a["driver"]: a for a in payload.get("assumptions", []) if a.get("case") == case}
    order = [d for d in (required_drivers(base) if base else []) if d in by_driver] + [
        d for d in by_driver if base and d not in required_drivers(base)
    ]
    rows = []
    for d in order:
        a = by_driver[d]
        row: dict[str, Any] = {
            "driver": d,
            "label": ("⚠ " if a.get("is_outlier") else "") + DRIVERS.get(d, (d,))[0],
            "justification": a.get("outlier_justification", ""),
        }
        for p in periods:
            v = a.get("values", {}).get(p)
            row[p] = round(v * 100, 2) if isinstance(v, (int, float)) else None
        rows.append(row)
    cols = [{"name": "Driver (%)", "id": "label", "editable": False}]
    cols += [{"name": p, "id": p, "type": "numeric", "editable": True} for p in periods]
    cols += [{"name": "Why outside history?", "id": "justification", "editable": True}]
    return rows, cols


def apply_grid(payload: dict[str, Any], case: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Write grid edits back into the case's assumptions (percent -> fraction)."""
    out = dict(payload)
    periods = ((out.get("schedules") or {}).get("base") or {}).get("periods", [])
    edits = {r["driver"]: r for r in rows}
    assumptions = []
    for a in out.get("assumptions", []):
        if a.get("case") == case and a.get("driver") in edits:
            r = edits[a["driver"]]
            a = dict(a)
            values = dict(a.get("values", {}))
            for p in periods:
                v = r.get(p)
                if isinstance(v, (int, float)):
                    values[p] = round(float(v) / 100, 6)
            a["values"] = values
            a["outlier_justification"] = r.get("justification") or ""
        assumptions.append(a)
    out["assumptions"] = assumptions
    return out


# ------------------------------------------------------------------ rendering
def _fmt(v: Any) -> str:
    if not isinstance(v, (int, float)):
        return ""
    return f"({abs(v):,.0f})" if v < 0 else f"{v:,.0f}"


def _statement(title: str, st: dict[str, Any], key: str) -> html.Div:
    periods = st["periods"]
    body = []
    for line, label in LINES[key]:
        vals = st[key].get(line)
        if not vals or all(v is None for v in vals):
            continue
        strong = line in ("operating_income", "net_income", "cash_from_operations", "total_net_assets")
        body.append(
            html.Tr(
                [html.Td(label), *[html.Td(_fmt(v), className="erw-num") for v in vals]],
                className="erw-strong" if strong else None,
            )
        )
    if key == "cash_flow":
        body.append(
            html.Tr(
                [
                    html.Td("Unlevered free cash flow"),
                    *[html.Td(_fmt(v), className="erw-num") for v in st["unlevered_fcf"]],
                ],
                className="erw-strong",
            )
        )
    head = html.Thead(
        html.Tr([html.Th(f"{title} ($M)"), *[html.Th(p, className="erw-num") for p in periods]])
    )
    return html.Div(
        dbc.Table([head, html.Tbody(body)], size="sm", hover=True, className="erw-fin"),
        className="table-responsive",
    )


def _rates(payload: dict[str, Any]) -> Any:
    rates = (payload.get("schedules") or {}).get("base_rates") or {}
    if not rates:
        return None
    years = sorted({y for r in rates.values() for y in r.get("by_year", {})})
    rows = [
        html.Tr(
            [
                html.Td(DRIVERS.get(k, (k,))[0]),
                *[
                    html.Td(f"{r['by_year'][y]:.1%}" if y in r["by_year"] else "", className="erw-num")
                    for y in years
                ],
                html.Td(f"{r['avg3']:.1%}", className="erw-num erw-strong"),
            ]
        )
        for k, r in rates.items()
    ]
    head = html.Thead(
        html.Tr([html.Th("History"), *[html.Th(y, className="erw-num") for y in years], html.Th("3-yr avg")])
    )
    return html.Details(
        [
            html.Summary("Historical base rates (reported)"),
            html.Div(
                dbc.Table([head, html.Tbody(rows)], size="sm", className="erw-fin"),
                className="table-responsive",
            ),
        ],
        className="erw-history",
        open=True,
    )


def render(payload: dict[str, Any], case: str) -> tuple[Any, Any]:
    statements = payload.get("statements") or {}
    st = statements.get(case)
    if not (payload.get("schedules") or {}).get("base"):
        empty = html.Div(
            [
                html.I(className="bi bi-calculator"),
                html.H5("No model yet"),
                html.Div(
                    "Press Run agent: it proposes the base year, history and default cases from Stage 3."
                ),
            ],
            className="erw-empty",
        )
        return empty, []
    tables: list[Any] = []
    if st:
        tables += [
            _statement("Income statement", st, "income_statement"),
            _statement("Cash flow", st, "cash_flow"),
            _statement("Balance sheet", st, "balance_sheet"),
        ]
    else:
        tables.append(
            html.P(f"No complete '{case}' case yet: accept or add its assumptions.", className="erw-muted")
        )
    tables.append(_rates(payload))
    checks = payload.get("model_checks") or {}
    pills = [
        html.Span(
            [html.I(className="bi bi-check-circle-fill" if ok else "bi bi-x-circle"), CHECK_LABELS.get(k, k)],
            className="erw-pill " + ("erw-pill-ok" if ok else "erw-pill-block"),
        )
        for k, ok in checks.items()
    ]
    return tables, pills


# ------------------------------------------------------------------ adjustable inputs (slider + box)
SL, BX, HINT, ROW = f"{P}-sl", f"{P}-bx", f"{P}-hint", f"{P}-row"
KEYS = [s.key for s in disc.SPECS]


def _input_row(spec: disc.InputSpec) -> html.Div:
    return html.Div(
        [
            html.Div(
                [
                    html.Span(spec.label, className="erw-in-label"),
                    html.Span(spec.help, className="erw-in-help") if spec.help else None,
                    street_chip.chip(P, spec.key) if spec.key in cons.STAGE4 else None,
                ],
                className="erw-in-head",
            ),
            html.Div(
                [
                    html.Div(
                        dcc.Slider(
                            id={"type": SL, "key": spec.key},
                            min=spec.lo,
                            max=spec.hi,
                            step=spec.step,
                            marks=disc.marks(spec.key),
                            updatemode="mouseup",
                            tooltip={"placement": "bottom", "always_visible": False},
                        ),
                        className="erw-in-slider",
                    ),
                    dbc.InputGroup(
                        [
                            dbc.Input(
                                id={"type": BX, "key": spec.key},
                                type="number",
                                step=spec.step,
                                min=spec.lo,
                                max=spec.hi,
                                debounce=True,
                                placeholder="market" if spec.key == "target_debt_weight" else "",
                            ),
                            dbc.InputGroupText(spec.unit) if spec.unit else None,
                        ],
                        size="sm",
                        className="erw-in-box",
                    ),
                ],
                className="erw-in-controls",
            ),
            html.Div(id={"type": HINT, "key": spec.key}, className="erw-in-hint"),
        ],
        id={"type": ROW, "key": spec.key},
        className="erw-in-row",
    )


def inputs_panel() -> html.Div:
    groups = []
    for gid, title in disc.GROUPS.items():
        specs = [s for s in disc.SPECS if s.group == gid]
        scope = "this case" if specs[0].per_case else "all cases"
        groups.append(
            html.Div(
                [
                    html.Div(
                        [title, html.Span(f"applies to {scope}", className="erw-in-scope")],
                        className="erw-in-group-title",
                    ),
                    *[_input_row(s) for s in specs],
                ],
                className="erw-in-group",
            )
        )
    return html.Div(
        [
            html.Div([html.I(className="bi bi-sliders"), "Model inputs"], className="erw-form-title"),
            html.Small(
                "Drag a slider or type in its box. Driver sliders set every forecast year of the selected "
                "case (revenue growth fades from the first-year to the final-year rate); fine-tune single "
                "years in the grid below.",
                className="erw-hint d-block mb-2",
            ),
            street_chip.ciq_import(P),
            html.Div(id=f"{P}-wacc", className="erw-in-readout"),
            html.Div(id=f"{P}-warn"),
            html.Div(groups, className="erw-in-groups"),
        ],
        className="erw-in-panel",
    )


def readout(payload: dict[str, Any]) -> list[Any]:
    """Pointer to where the discount rate and terminal value are set (Stage 5)."""
    return [
        html.Div(
            [
                html.Div(
                    [
                        html.I(className="bi bi-signpost-split me-1"),
                        "Discount rate & terminal value: Stage 5",
                    ],
                    className="erw-label",
                ),
                html.Div(
                    "This stage forecasts the cash flows. Risk-free rate, beta, equity risk premium, cost of "
                    "debt, capital structure, terminal growth and exit multiple are set in Stage 5 "
                    "(Valuation), next to the WACC x growth sensitivity. Stage 5 checks its cost of debt "
                    "against the interest rate on debt here, and its terminal growth against your "
                    "final-year growth.",
                    className="erw-stat-sub",
                ),
            ],
            className="erw-stat",
        )
    ]


def warn_view(payload: dict[str, Any]) -> Any:
    items = disc.warnings(payload)
    if not items:
        return None
    return html.Div(
        [html.Div([html.I(className="bi bi-exclamation-triangle me-1"), w]) for w in items],
        className="erw-plan-note mb-2",
    )


def input_values(payload: dict[str, Any], case: str) -> tuple[list[Any], list[Any], list[Any]]:
    """Slider values, box values (display units) and hints for every input, in KEYS order."""
    stored = disc.read(payload, case)
    shown = [disc.to_display(k, stored[k]) for k in KEYS]
    hints = [disc.history_hint(payload, k) for k in KEYS]
    return shown, list(shown), hints


def row_styles(payload: dict[str, Any]) -> list[dict[str, str]]:
    avail = disc.available(payload)
    return [{} if k in avail else {"display": "none"} for k in KEYS]


def apply_input(payload: dict[str, Any], case: str, key: str, raw: Any) -> dict[str, Any] | None:
    """Payload with one slider/box value written in, or None when the value is unusable."""
    stored = disc.from_display(key, raw)
    if stored is None and key != "target_debt_weight":
        return None
    return disc.write(payload, case, key, stored)


# ------------------------------------------------------------------ Street consensus chips
STREET_KEYS = [k for k in KEYS if k in cons.STAGE4]


def street_views(
    payload: dict[str, Any], case: str, rows: list[dict[str, Any]], as_of: Any = None
) -> tuple[list[Any], list[str], list[Any]]:
    """Chip children, chip classes and popover bodies for every Street key (STREET_KEYS order)."""
    base = (payload.get("schedules") or {}).get("base") or {}
    periods = base.get("periods") or []
    stored = disc.read(payload, case) if base else {}
    out: tuple[list[Any], list[str], list[Any]] = ([], [], [])
    for k in STREET_KEYS:
        spec = disc.SPEC[k]
        c = cons.consensus(k, rows, periods, 4, as_of, base.get("revenue"))
        children, cls, body = street_chip.render(c, disc.to_display(k, stored.get(k)), spec.scale, spec.unit)
        out[0].append(children)
        out[1].append(cls)
        out[2].append(body)
    return out


# ------------------------------------------------------------------ layout + callback
def work_area() -> html.Div:
    return html.Div(
        [
            html.Div(
                [
                    html.Span("Case", className="erw-label"),
                    dbc.RadioItems(
                        id=f"{P}-case",
                        options=[{"label": c.capitalize(), "value": c} for c in CASES],
                        value="base",
                        className="erw-segmented",
                        inputClassName="btn-check",
                        labelClassName="btn btn-outline-secondary btn-sm",
                        labelCheckedClassName="active",
                    ),
                ],
                className="mb-2",
            ),
            html.Div(id=f"{P}-checks", className="erw-gate-summary mb-3"),
            inputs_panel(),
            html.Div("Assumptions, year by year", className="erw-form-title mt-3"),
            dash_table.DataTable(
                id=f"{P}-grid",
                data=[],
                columns=[],
                editable=True,
                style_table={"overflowX": "auto"},
                style_cell={
                    "fontFamily": "inherit",
                    "fontSize": "13px",
                    "padding": "6px",
                    "minWidth": "70px",
                },
                style_cell_conditional=[
                    {"if": {"column_id": "label"}, "textAlign": "left", "minWidth": "190px"},
                    {"if": {"column_id": "justification"}, "textAlign": "left", "minWidth": "200px"},
                ],
                style_header={"fontWeight": "600"},
            ),
            html.Small(
                "Values in %. Edit a cell to recalculate; ⚠ marks a value far outside history, which needs a "
                "reason before approval. Press Save draft to keep changes.",
                className="erw-hint",
            ),
            html.Div(id=f"{P}-tables", className="mt-3"),
        ],
        className="erw-form",
    )


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    payload_id = pid("payload", STAGE)

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Output(f"{P}-grid", "data"),
        Output(f"{P}-grid", "columns"),
        Output(f"{P}-tables", "children"),
        Output(f"{P}-checks", "children"),
        Output({"type": SL, "key": ALL}, "value"),
        Output({"type": BX, "key": ALL}, "value"),
        Output({"type": HINT, "key": ALL}, "children"),
        Output({"type": ROW, "key": ALL}, "style"),
        Output(f"{P}-wacc", "children"),
        Output(f"{P}-warn", "children"),
        Input(payload_id, "value"),
        Input(f"{P}-case", "value"),
        Input(f"{P}-grid", "data_timestamp"),
        Input({"type": SL, "key": ALL}, "value"),
        Input({"type": BX, "key": ALL}, "value"),
        State(f"{P}-grid", "data"),
        prevent_initial_call=True,
    )
    def _sync(payload_text, case, _ts, sliders, boxes, grid):  # type: ignore[no-untyped-def]
        payload = _load(payload_text)
        case = case or "base"
        trig = ctx.triggered_id
        edited = False
        if isinstance(trig, dict) and trig.get("type") in (SL, BX):
            i = KEYS.index(trig["key"])
            raw = boxes[i] if trig["type"] == BX else sliders[i]
            changed = apply_input(payload, case, trig["key"], raw)
            if changed is not None:
                payload, edited = changed, True
        elif trig == f"{P}-grid":
            payload, edited = apply_grid(payload, case, grid or []), True
        fresh = recalc(payload) if (payload.get("schedules") or {}).get("base") else payload
        write = (
            json.dumps(fresh, indent=2, default=str)
            if (edited and not _same(fresh, _load(payload_text))) or not _same(fresh, payload)
            else no_update
        )
        rows, cols = grid_rows(fresh, case)
        tables, checks = render(fresh, case)
        sl, bx, hints = input_values(fresh, case)
        return (
            write,
            rows,
            cols,
            tables,
            checks,
            sl,
            bx,
            hints,
            row_styles(fresh),
            readout(fresh),
            warn_view(fresh),
        )

    @app.callback(
        Output({"type": f"{P}-street", "key": ALL}, "children"),
        Output({"type": f"{P}-street", "key": ALL}, "className"),
        Output({"type": f"{P}-street-body", "key": ALL}, "children"),
        Input(payload_id, "value"),
        Input(f"{P}-case", "value"),
        Input(f"{P}-street-ver", "data"),
        State("research-run", "value"),
    )
    def _street(payload_text, case, _ver, run_id):  # type: ignore[no-untyped-def]
        views = street_views(_load(payload_text), case or "base", street_chip.for_run(run_id).rows)
        return street_chip.in_layout_order(STREET_KEYS, views, ctx.outputs_list[0])

    street_chip.register_import(app, P)
