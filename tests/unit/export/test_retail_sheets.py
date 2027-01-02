"""The exported retail model: the Retail sheet's sales build, 53rd week and cost factor, and the linked
statements it feeds, recalculate to the app's numbers, and a changed input moves both the same way."""

from __future__ import annotations

from typing import Any

import pytest
from openpyxl import Workbook

from erw.engine import forecast as fc
from erw.export import retail_sheets
from erw.export.model_sheets import CHECK_MAP, SHEETS
from tests.unit.engine.retail_fixture import model
from tests.unit.export.formula_eval import Evaluator, evaluate_all
from tests.unit.export.test_saas_sheets import _book, _check


def _rows(wb: Workbook) -> dict[str, tuple[str, int]]:
    out = {}
    for name in [*SHEETS, retail_sheets.SHEET]:
        ws = wb[name]
        for r in range(1, ws.max_row + 1):
            k = ws.cell(row=r, column=26).value
            if isinstance(k, str):
                out[k] = (name, r)
    return out


def _same(payload: dict[str, Any]) -> int:
    wb = _book(payload)
    ev, rows = Evaluator(wb), _rows(wb)
    st = payload["statements"]["base"]
    n = len(st["periods"]) - 1
    done = 0
    for key, (statement, line) in CHECK_MAP.items():
        if key in rows and st[statement].get(line):
            done += _check(ev, *rows[key], st[statement][line], n, key)
    for key, line in retail_sheets.CHECK_MAP.items():
        if key in rows and st["retail"].get(line):
            done += _check(ev, *rows[key], st["retail"][line], n, key)
    evaluate_all(wb)
    return done


@pytest.mark.parametrize("mode", ["stores", "segments", "comp"])
@pytest.mark.parametrize("reported", [False, True])
def test_the_workbook_matches_the_app(mode: str, reported: bool) -> None:
    """``reported``: quarters of the first forecast year are out, so its margins carry no leverage."""
    p = model(mode)
    if reported:
        p["schedules"]["base"]["retail"]["first_year_reported"] = True
        p = fc.recalc(p)
    assert _same(p) > 120


def test_changed_inputs_move_the_workbook_as_the_app() -> None:
    p = model("stores")
    for a in p["assumptions"]:
        if a["driver"] in ("comp_sales", "new_store_productivity"):
            a["values"] = {k: v - 0.04 for k, v in a["values"].items()}
        if a["driver"] == "net_new_stores":
            a["values"] = {k: -6.0 for k in a["values"]}
    assert _same(fc.recalc(p)) > 120


def test_what_is_not_disclosed_has_no_row_and_the_reason_is_on_the_sheet() -> None:
    wb = _book(model("comp", other=False))
    assert not {"rt_other", "rt_stores", "rt_sqft"} & set(_rows(wb))
    text = " ".join(c.value for c in wb[retail_sheets.SHEET]["A"] if isinstance(c.value, str))
    assert "Left out: New-store build" in text and "Lease basis" in text
