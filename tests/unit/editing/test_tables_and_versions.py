"""Edit as tables (any stage) and Compare versions (any stage)."""

from __future__ import annotations

import copy
from types import SimpleNamespace

from app.components import table_editor as te
from app.components import version_diff as vd
from erw.domain.models import StageId
from tests.fixtures_payloads import VALID

PAYLOAD = {
    "facts": [
        {"line_item": "Revenue", "period": "FY26", "value": 215938.0, "status": "approved", "meta": {"a": 1}},
        {"line_item": "Revenue", "period": "FY25", "value": 130497.0, "status": "approved", "meta": {"a": 2}},
    ],
    "risks": ["Export controls", "Custom ASICs"],
    "case_weights": {"base": 0.5, "upside": 0.25, "downside": 0.25},
    "statements_tie": True,
    "nested": {"a": {"b": 1}},
}


def test_finds_table_fields_by_shape():
    kinds = {f["value"]: f["kind"] for f in te.table_fields(PAYLOAD)}
    assert kinds == {"facts": "rows", "risks": "list", "case_weights": "map"}


def test_round_trip_keeps_types_and_order_after_sorting():
    cols, rows = te.to_rows(PAYLOAD["facts"], "rows")
    assert cols == ["line_item", "period", "value", "status", "meta"] and rows[0][te.ROW] == "0"
    assert rows[0]["meta"] == '{"a": 1}'  # nested shown as JSON text
    rows = list(reversed(rows))  # the grid sorted the other way
    rows[1]["value"] = "220,000"  # analyst typed a number with a comma
    back = te.from_rows(rows, "rows", PAYLOAD["facts"])
    assert back[0]["value"] == 220000 and back[0]["meta"] == {"a": 1} and back[1]["period"] == "FY25"


def test_lists_and_maps_round_trip_and_drop_blank_rows():
    _, rows = te.to_rows(PAYLOAD["risks"], "list")
    rows.append({te.ROW: "9", "value": ""})
    assert te.from_rows(rows, "list", PAYLOAD["risks"]) == PAYLOAD["risks"]
    _, rows = te.to_rows(PAYLOAD["case_weights"], "map")
    rows[0]["value"] = "0.6"
    rows.append({te.ROW: "5", "key": "", "value": 1})
    assert te.from_rows(rows, "map", PAYLOAD["case_weights"]) == {
        "base": 0.6,
        "upside": 0.25,
        "downside": 0.25,
    }


def test_column_defs_mark_numbers_and_hide_row_id():
    cols, _ = te.to_rows(PAYLOAD["facts"], "rows")
    defs = {d["field"]: d for d in te.column_defs(cols, PAYLOAD["facts"], "rows")}
    assert defs[te.ROW]["hide"] is True and defs["value"]["cellDataType"] == "number"
    assert defs["meta"]["cellEditor"] == "agLargeTextCellEditor"


def test_every_stage_fixture_is_handled():
    for s in StageId:
        te.table_fields(VALID[s])  # never raises
        vd.flatten(VALID[s])  # never raises, even for an empty output
        assert vd.diff(VALID[s], VALID[s]) == []


def test_diff_matches_records_by_identity_not_position():
    new = copy.deepcopy(PAYLOAD)
    new["facts"].reverse()  # re-ordered only
    assert vd.diff(PAYLOAD, new) == []
    new["facts"][0]["value"] = 140000.0  # FY25 changed
    new["facts"].append({"line_item": "Revenue", "period": "FY27", "value": 1.0})
    new["risks"] = ["Export controls"]
    del new["statements_tie"]
    rows = {(r["path"], r["kind"]) for r in vd.diff(PAYLOAD, new)}
    assert ("facts › [Revenue · FY25] › value", "changed") in rows
    assert ("facts › [Revenue · FY27]", "added") in rows  # a whole new row, shown as one entry
    added = next(r for r in vd.diff(PAYLOAD, new) if r["path"] == "facts › [Revenue · FY27]")
    assert "period: FY27" in added["new"] and "value: 1.00" in added["new"]
    assert ("risks", "changed") in rows and ("statements_tie", "removed") in rows
    kinds = [r["kind"] for r in vd.diff(PAYLOAD, new)]
    assert kinds == sorted(kinds, key=["changed", "added", "removed"].index)
    pct = next(r["pct"] for r in vd.diff(PAYLOAD, new) if r["path"].endswith("FY25] › value"))
    assert round(pct, 4) == round(140000 / 130497 - 1, 4)


def test_whole_sections_collapse_to_one_row():
    rows = vd.diff(
        {"statements": {"base": {"FY28": {"revenue": 1, "ebit": 2}}}, "x": 1}, {"x": 1, "engine": [1]}
    )
    assert [(r["path"], r["kind"]) for r in rows] == [("engine", "added"), ("statements", "removed")]
    assert rows[1]["old"] == "whole section (2 values)"


def test_version_options_and_default_pair():
    vs = [
        SimpleNamespace(version=n, status=SimpleNamespace(value=s), created_at=None)
        for n, s in ((1, "superseded"), (2, "approved"), (3, "draft"))
    ]
    assert vd.default_pair(vs) == (2, 3) and vd.default_pair([]) == (None, None)
    assert vd.version_options(vs)[0]["label"].startswith("v1 · superseded")


def test_panel_has_both_sections(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.components.stage_panel import panel, pid
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    ids = []

    def walk(c):
        if getattr(c, "id", None) is not None:
            ids.append(c.id)
        kids = getattr(c, "children", None)
        for k in kids if isinstance(kids, list | tuple) else [kids]:
            if hasattr(k, "to_plotly_json"):
                walk(k)

    walk(panel(StageId.FORECAST))
    for kind in (
        "tbl-field",
        "tbl-grid",
        "tbl-add",
        "tbl-del",
        "vd-a",
        "vd-b",
        "vd-out",
        "payload",
        "history",
    ):
        assert pid(kind, StageId.FORECAST) in ids, kind
    app = create_app()
    keys = " ".join(app.callback_map)
    assert "tbl-grid" in keys and "vd-out" in keys
    _factory.cache_clear()


def test_emptied_sub_sections_collapse_too():
    old = {"statements": {"base": {"FY28": {"revenue": 1, "ebit": 2}}, "upside": {"FY28": {"revenue": 3}}}}
    rows = vd.diff(old, {"statements": {}})
    paths = {(r["path"], r["kind"]) for r in rows}
    assert ("statements › base", "removed") in paths and len(rows) <= 3


def test_grid_is_filled_only_for_a_picked_table():
    """Opening a stage fills no grid: a hidden, auto-sized grid of a stage's facts hung the tab (ADBE)."""
    assert te.pick_field(None, ["facts", "lines"]) is None
    assert te.pick_field("lines", ["facts", "lines"]) == "lines"
    assert te.pick_field("gone", ["facts"]) is None


def test_grid_scrolls_instead_of_drawing_every_row():
    grid = te.section(StageId.HISTORY).children[1].children[2]
    assert grid.style.get("height") and "domLayout" not in grid.dashGridOptions
    assert not grid.defaultColDef.get("autoHeight") and not grid.defaultColDef.get("wrapText")
