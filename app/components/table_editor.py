""" "Edit as tables": edit any table-shaped field of a stage output in a spreadsheet grid.

Works for every stage without stage-specific code: it finds the fields of the stage payload that are
tables (lists of records, e.g. facts, peers, KPIs, assumptions, methods, catalysts), plain lists
(e.g. risks, deliverables) or key/value maps of plain values (e.g. case weights, model checks), and
shows the chosen one in an editable AG Grid. Every edit, added row or deleted row is written straight
into the stage's draft output (the payload textarea, ``pid("payload", stage)``); Save draft keeps it,
and the review gate still decides. Types are kept: a column that held numbers stays numeric, nested
values are edited as JSON text.
"""

from __future__ import annotations

import json
from typing import Any

import dash_ag_grid as dag
import dash_bootstrap_components as dbc
from dash import MATCH, Input, Output, State, ctx, html, no_update

from app.components.stage_panel import pid

ROW = "_row"  # hidden row id so edits land on the right record after sorting / filtering


# ------------------------------------------------------------------ pure helpers (tested)
def load(text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(text) if text and text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _scalar(v: Any) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def table_fields(payload: dict[str, Any]) -> list[dict[str, str]]:
    """Fields that read naturally as a table: {"value": field, "label": ..., "kind": rows|list|map}."""
    out = []
    for key, v in payload.items():
        label = key.replace("_", " ")
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            out.append({"value": key, "label": f"{label} ({len(v)} rows)", "kind": "rows"})
        elif isinstance(v, list) and all(_scalar(x) for x in v):
            out.append({"value": key, "label": f"{label} (list, {len(v)})", "kind": "list"})
        elif isinstance(v, dict) and v and all(_scalar(x) for x in v.values()):
            out.append({"value": key, "label": f"{label} ({len(v)} values)", "kind": "map"})
    return out


def kind_of(payload: dict[str, Any], field: str) -> str:
    return next((f["kind"] for f in table_fields(payload) if f["value"] == field), "")


def row_number(r: dict[str, Any]) -> float:
    """Position of a grid row (the hidden ``_row`` id is text so AG Grid can use it as the row id)."""
    try:
        return float(r.get(ROW))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 1e9


def _cell(v: Any) -> Any:
    return v if _scalar(v) else json.dumps(v, default=str)


def to_rows(value: Any, kind: str) -> tuple[list[str], list[dict[str, Any]]]:
    """(columns, rows) for the grid; every row carries a hidden ``_row`` index."""
    if kind == "rows":
        cols = list(dict.fromkeys(k for r in value for k in r))
        return cols, [{ROW: str(i), **{c: _cell(r.get(c)) for c in cols}} for i, r in enumerate(value)]
    if kind == "list":
        return ["value"], [{ROW: str(i), "value": _cell(v)} for i, v in enumerate(value)]
    if kind == "map":
        return ["key", "value"], [
            {ROW: str(i), "key": k, "value": _cell(v)} for i, (k, v) in enumerate(value.items())
        ]
    return [], []


def _column_types(value: Any, kind: str) -> dict[str, str]:
    """Original type per column: number, bool, json (nested) or text."""
    samples: dict[str, list[Any]] = {}
    if kind == "rows":
        for r in value:
            for k, v in r.items():
                samples.setdefault(k, []).append(v)
    elif kind == "list":
        samples["value"] = list(value)
    elif kind == "map":
        samples["value"] = list(value.values())
    types = {}
    for col, vals in samples.items():
        vals = [v for v in vals if v is not None]
        if vals and all(isinstance(v, bool) for v in vals):
            types[col] = "bool"
        elif vals and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
            types[col] = "number"
        elif any(not _scalar(v) for v in vals):
            types[col] = "json"
        else:
            types[col] = "text"
    return types


def _coerce(v: Any, t: str) -> Any:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if t == "number":
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v
        try:
            f = float(str(v).replace(",", "").replace("$", "").strip())
        except ValueError:
            return v
        return int(f) if f.is_integer() and "." not in str(v) else f
    if t == "bool":
        return v if isinstance(v, bool) else str(v).strip().lower() in ("true", "yes", "1", "y")
    if t == "json" and isinstance(v, str):
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return v
    return v


def from_rows(rows: list[dict[str, Any]], kind: str, original: Any) -> Any:
    """Rebuild the field from grid rows, keeping each column's original type."""
    types = _column_types(original, kind)

    def _order(r: dict[str, Any]) -> float:
        return row_number(r)

    ordered = sorted(rows, key=_order)
    if kind == "rows":
        cols = list(dict.fromkeys(k for r in ordered for k in r if k != ROW))
        return [{c: _coerce(r.get(c), types.get(c, "text")) for c in cols} for r in ordered]
    if kind == "list":
        return [v for r in ordered if (v := _coerce(r.get("value"), types.get("value", "text"))) is not None]
    if kind == "map":
        return {
            str(r["key"]).strip(): _coerce(r.get("value"), types.get("value", "text"))
            for r in ordered
            if str(r.get("key") or "").strip()
        }
    return original


def column_defs(cols: list[str], value: Any, kind: str) -> list[dict[str, Any]]:
    types = _column_types(value, kind)
    defs: list[dict[str, Any]] = [{"field": ROW, "hide": True}]
    for c in cols:
        d: dict[str, Any] = {"field": c, "headerName": c.replace("_", " ")}
        if types.get(c) == "number":
            d.update(type="rightAligned", cellDataType="number", filter="agNumberColumnFilter")
        elif types.get(c) == "json":
            d.update(cellEditor="agLargeTextCellEditor", cellEditorPopup=True, cellDataType="text")
        else:
            d.update(cellDataType="text", tooltipField=c)  # rows don't wrap: the full text on hover
        defs.append(d)
    return defs


def pick_field(current: str | None, values: list[str]) -> str | None:
    """The table shown in the grid: the analyst's pick while it still exists, else none. Nothing is
    picked for them: the grid sits in a closed section, and filling it there with a stage's whole fact
    list (ADBE: 410 rows, every cell wrapped and measured at zero width) hung the browser tab."""
    return current if current in values else None


# ------------------------------------------------------------------ layout
def section(stage: Any) -> html.Details:
    return html.Details(
        [
            html.Summary("Edit as tables"),
            html.Div(
                [
                    html.Small(
                        "Pick a table in this stage's output and edit it like a spreadsheet: double-click "
                        "a cell, sort or filter by column, tick rows to delete. Changes go into the draft "
                        "right away; press Save draft to keep them.",
                        className="erw-hint d-block mb-2",
                    ),
                    html.Div(
                        [
                            dbc.Select(
                                id=pid("tbl-field", stage),
                                placeholder="Table to edit…",
                                size="sm",
                                className="erw-tbl-select",
                            ),
                            dbc.Button(
                                [html.I(className="bi bi-plus-lg"), "Add row"],
                                id=pid("tbl-add", stage),
                                n_clicks=0,
                                size="sm",
                                color="outline-secondary",
                            ),
                            dbc.Button(
                                [html.I(className="bi bi-trash"), "Delete selected"],
                                id=pid("tbl-del", stage),
                                n_clicks=0,
                                size="sm",
                                color="outline-danger",
                            ),
                        ],
                        className="d-flex gap-2 flex-wrap mb-2",
                    ),
                    dag.AgGrid(
                        id=pid("tbl-grid", stage),
                        rowData=[],
                        columnDefs=[],
                        defaultColDef={
                            "editable": True,
                            "resizable": True,
                            "sortable": True,
                            "filter": True,
                            "minWidth": 110,
                        },
                        # a fixed height that scrolls: only the rows in view are drawn, so a table of
                        # hundreds of facts stays light (auto-height drew and measured every cell)
                        dashGridOptions={
                            "rowSelection": {"mode": "multiRow", "enableClickSelection": False},
                            "undoRedoCellEditing": True,
                            "stopEditingWhenCellsLoseFocus": True,
                            "tooltipShowDelay": 300,
                        },
                        getRowId="params.data._row",
                        className="erw-tbl-grid",
                        style={"width": "100%", "height": "420px"},
                    ),
                    html.Div(id=pid("tbl-msg", stage), className="erw-muted mt-2 small"),
                ],
                className="mt-2",
            ),
        ],
        className="erw-history",
    )


# ------------------------------------------------------------------ callbacks
def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(pid("tbl-field", MATCH), "options"),
        Output(pid("tbl-field", MATCH), "value"),
        Input(pid("payload", MATCH), "value"),
        State(pid("tbl-field", MATCH), "value"),
        State(pid("tbl-field", MATCH), "options"),
    )
    def _fields(payload_text, current, current_options):  # type: ignore[no-untyped-def]
        fields = table_fields(load(payload_text))
        options = [{"label": f["label"], "value": f["value"]} for f in fields]
        values = [f["value"] for f in fields]
        value = pick_field(current, values)
        # unchanged after an in-grid edit: don't re-render the grid under the analyst's cursor
        return (no_update if options == current_options else options), (
            no_update if value == current else value
        )

    @app.callback(
        Output(pid("tbl-grid", MATCH), "columnDefs"),
        Output(pid("tbl-grid", MATCH), "rowData"),
        Input(pid("tbl-field", MATCH), "value"),
        State(pid("payload", MATCH), "value"),
    )
    def _show(field, payload_text):  # type: ignore[no-untyped-def]
        payload = load(payload_text)
        kind = kind_of(payload, field) if field else ""
        if not kind:
            return [], []
        cols, rows = to_rows(payload[field], kind)
        return column_defs(cols, payload[field], kind), rows

    @app.callback(
        Output(pid("payload", MATCH), "value", allow_duplicate=True),
        Output(pid("tbl-grid", MATCH), "rowData", allow_duplicate=True),
        Output(pid("tbl-msg", MATCH), "children"),
        Input(pid("tbl-grid", MATCH), "cellValueChanged"),
        Input(pid("tbl-add", MATCH), "n_clicks"),
        Input(pid("tbl-del", MATCH), "n_clicks"),
        State(pid("tbl-grid", MATCH), "rowData"),
        State(pid("tbl-grid", MATCH), "selectedRows"),
        State(pid("tbl-field", MATCH), "value"),
        State(pid("payload", MATCH), "value"),
        prevent_initial_call=True,
    )
    def _edit(changed, _add, _del, rows, selected, field, payload_text):  # type: ignore[no-untyped-def]
        payload = load(payload_text)
        kind = kind_of(payload, field) if field else ""
        if not kind:
            return no_update, no_update, "Pick a table first."
        trig = ctx.triggered_id
        action = trig.get("type", "").removeprefix("stage-") if isinstance(trig, dict) else ""
        rows = [dict(r) for r in rows or []]
        if action == "tbl-grid":
            by_id = {r.get(ROW): r for r in rows}
            for ch in changed or []:  # apply the reported edits even if rowData lags behind
                data = ch.get("data") or {}
                if data.get(ROW) in by_id:
                    by_id[data[ROW]].update(data)
            msg = "Edited. The draft is updated; press Save draft to keep it."
            grid_out: Any = no_update
        elif action == "tbl-add":
            nxt = str(int(max([row_number(r) for r in rows if row_number(r) < 1e9] + [-1])) + 1)
            cols = list(dict.fromkeys(k for r in rows for k in r if k != ROW)) or (
                ["value"] if kind == "list" else ["key", "value"]
            )
            rows.append({ROW: nxt, **{c: None for c in cols}})
            msg = "Row added at the bottom. Fill it in, then Save draft."
            grid_out = rows
        elif action == "tbl-del":
            gone = {r.get(ROW) for r in selected or []}
            if not gone:
                return no_update, no_update, "Tick the rows to delete first."
            rows = [r for r in rows if r.get(ROW) not in gone]
            msg = f"Deleted {len(gone)} row(s). Press Save draft to keep it."
            grid_out = rows
        else:
            return no_update, no_update, no_update
        payload[field] = from_rows(rows, kind, payload.get(field))
        return json.dumps(payload, indent=2, default=str), grid_out, msg
