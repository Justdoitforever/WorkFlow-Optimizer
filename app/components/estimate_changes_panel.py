"""Stage 4 "Estimate changes" tab: the forecast on screen against our last approved estimates and consensus.

The same table as the report exhibit and the Excel sheet (erw.engine.estimate_changes), with the
version history read from the run's approved stage versions (erw.services.estimate_history). The analyst
can pick an earlier version as an extra baseline; the choice only changes this view (the report exhibit
takes its baseline in its settings box: "baseline: E2").
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html

from erw.domain.models import StageId
from erw.engine import estimate_changes as ec

P = "fc-chg"
BASE = f"{P}-baseline"
OUT = f"{P}-out"


def layout() -> html.Div:
    return html.Div(
        [
            html.Div(
                [
                    html.Small(
                        "Compare also with an earlier approved version (optional)", className="erw-hint"
                    ),
                    dcc.Dropdown(id=BASE, options=[], value=None, clearable=True, placeholder="No baseline"),
                ],
                className="mb-2",
                style={"maxWidth": "560px"},
            ),
            html.Div(id=OUT),
        ]
    )


def view(table: Any, error: str = "", target_note: str = "") -> Any:
    """The table, its notes and what was left out (or why there is none)."""
    if error:
        return dbc.Alert(
            f"Our earlier approved estimates could not be read ({error}), so no changes are shown.",
            color="warning",
        )
    if table is None or not table.rows:
        return html.P(
            "No model yet: the estimate changes appear once the forecast has statements.",
            className="erw-muted",
        )
    rows = ec.grid(table)
    head = html.Thead(
        html.Tr([html.Th(h, className="erw-num" if i > 1 else "") for i, h in enumerate(rows[0])])
    )
    body = html.Tbody(
        [
            html.Tr([html.Td(c, className="erw-num" if i > 1 else "") for i, c in enumerate(r)])
            for r in rows[1:]
        ]
    )
    notes = list(table.notes)
    if table.prev_label:
        notes.append(f"Previous: {table.prev_label}.")
    if table.base_label:
        notes.append(f"Baseline: {table.base_label}.")
    if target_note:
        notes.append(target_note)
    notes += [f"Left out: {name}, {why}." for name, why in table.left_out]
    said = ec.sentences(table)
    return html.Div(
        [
            dbc.Table([head, body], size="sm", className="erw-fin"),
            html.Ul([html.Li(s) for s in said], className="small mb-1") if said else None,
            *[html.Small(n, className="erw-hint d-block") for n in notes],
        ]
    )


def compute(
    run_id: str | None, payload: dict[str, Any], baseline: str = ""
) -> tuple[Any, str, list[Any], str]:
    """(table, error, baseline options, target note) for the forecast ``payload`` of ``run_id``."""
    from app.components import street_chip
    from app.services import runs, session_factory, workflow
    from erw.services import estimate_history

    if not run_id:
        return None, "", [], ""
    try:
        sf = session_factory()
        ticker = runs().get(run_id).ticker
        found = estimate_history.versions(sf, ticker)
        wf = workflow()
        cur = wf.current(run_id, StageId.FORECAST)
        val = wf.approved(run_id, StageId.VALUATION)
        f_id = cur.output_id if cur is not None else ""
        on_it = val is not None and bool(f_id) and f_id in (val.parent_output_ids or [])
        business = wf.approved(run_id, StageId.BUSINESS)
    except Exception as exc:  # noqa: BLE001 - reported in the tab, never guessed around
        return None, f"{type(exc).__name__}: {exc}", [], ""
    history = {
        "versions": [v.as_dict() for v in found],
        "current": [f_id, val.output_id if on_it and val else ""],
    }
    sd = street_chip.for_run(run_id)
    table = ec.table_from_history(
        history,
        payload,
        val.payload if on_it and val is not None else None,
        street_rows=list(sd.rows),
        views=list(sd.views),
        financial=ec.is_financial(business.payload if business is not None else {}),
        baseline=baseline or "",
    )
    note = "" if on_it else "Price target: approve Stage 5 on this forecast to compare it."
    options = [{"label": v.label, "value": v.code} for v in reversed(found)]
    return table, "", options, note


def register_callbacks(app, payload_id: Any) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(OUT, "children"),
        Output(BASE, "options"),
        Input(payload_id, "value"),
        Input(BASE, "value"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _show(payload_text, baseline, run_id):  # type: ignore[no-untyped-def]
        try:
            payload = json.loads(payload_text or "{}")
        except ValueError:
            payload = {}
        table, error, options, note = compute(run_id, payload, baseline or "")
        return view(table, error, note), options
