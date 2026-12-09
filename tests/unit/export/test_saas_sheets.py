"""The exported SaaS model: the SaaS sheet's revenue build (ARR bridge, NRR, cRPO, subscription growth),
billings and FCF less SBC, and the linked statements it feeds, recalculate to the app's numbers."""

from __future__ import annotations

import io
from typing import Any

import openpyxl
import pytest
from openpyxl import Workbook

from erw.export import saas_sheets
from erw.export.model_sheets import CHECK_MAP, SHEETS, add_linked_model
from tests.unit.engine.test_saas_model import NAMES, _model
from tests.unit.export.formula_eval import Evaluator, evaluate_all


def _rows(wb: Workbook) -> dict[str, tuple[str, int]]:
    out = {}
    for name in [*SHEETS, saas_sheets.SHEET]:
        ws = wb[name]
        for r in range(1, ws.max_row + 1):
            k = ws.cell(row=r, column=26).value
            if isinstance(k, str):
                out[k] = (name, r)
    return out


def _book(payload: dict[str, Any]) -> Workbook:
    wb = Workbook()
    assert add_linked_model(wb, payload, "base")
    buf = io.BytesIO()
    wb.save(buf)
    return openpyxl.load_workbook(io.BytesIO(buf.getvalue()))


def _check(ev: Evaluator, sheet: str, r: int, want: list[Any], n: int, key: str) -> int:
    done = 0
    for i in range(n):
        if want[i + 1] is None:
            continue
        got = ev.value(sheet, f"{openpyxl.utils.get_column_letter(3 + i)}{r}")
        assert got == pytest.approx(want[i + 1], abs=0.05, rel=1e-5), (key, i, got, want)
        done += 1
    return done


@pytest.mark.parametrize("ticker", list(NAMES))
def test_saas_workbook_matches_the_app(ticker: str) -> None:
    payload = _model(ticker)
    wb = _book(payload)
    assert saas_sheets.SHEET in wb.sheetnames
    ev = Evaluator(wb)
    st = payload["statements"]["base"]
    n = len(st["periods"]) - 1
    rows = _rows(wb)
    checked = 0
    for key, (statement, line) in CHECK_MAP.items():
        if key in rows and st[statement].get(line):
            checked += _check(ev, *rows[key], st[statement][line], n, key)
    for key, (block, line) in saas_sheets.CHECK_MAP.items():
        want = (st["saas"].get(block) or {}).get(line)
        if key in rows and want:
            checked += _check(ev, *rows[key], want, n, key)
    bal_sheet, bal_row = rows["check_balance"]
    for i in range(n):
        assert abs(ev.value(bal_sheet, f"{openpyxl.utils.get_column_letter(3 + i)}{bal_row}")) < 0.01
    assert checked > 150
    evaluate_all(wb)


def test_an_nrr_input_moves_the_arr_bridge_and_the_statements() -> None:
    wb = _book(_model("crwd"))
    rows = _rows(wb)
    ev = Evaluator(wb)
    rev_sheet, rev_row = rows["revenue"]
    arr_sheet, arr_row = rows["saas_arr_end"]
    before = ev.value(rev_sheet, f"C{rev_row}"), ev.value(arr_sheet, f"C{arr_row}")
    sheet, r = rows["in:arr_nrr"]
    wb[sheet][f"C{r}"] = wb[sheet][f"C{r}"].value + 0.05
    ev = Evaluator(wb)
    assert ev.value(arr_sheet, f"C{arr_row}") > before[1] and ev.value(rev_sheet, f"C{rev_row}") > before[0]
    assert ev.value(*rows["check_balance"][:1], f"C{rows['check_balance'][1]}") == pytest.approx(0, abs=0.01)


def test_crm_has_no_arr_rows_and_lists_what_is_not_reported() -> None:
    wb = _book(_model("crm"))
    rows = _rows(wb)
    assert "saas_crpo" in rows and not {"saas_arr_end", "saas_arr_beg"} & set(rows)
    text = [c.value for c in wb[saas_sheets.SHEET]["A"] if isinstance(c.value, str)]
    assert any(t.startswith("ARR:") for t in text)
