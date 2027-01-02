"""The exported linked model (Inputs / IS / BS / CF / Schedules) recalculates to the app's numbers."""

from __future__ import annotations

import io
import json
from pathlib import Path

import openpyxl
import pytest
from openpyxl import Workbook

from erw.engine.forecast import default_cases, recalc
from erw.engine.history import base_rates, base_year, history_table
from erw.export.model_sheets import CHECK_MAP, SHEETS, add_linked_model
from tests.unit.export.formula_eval import Evaluator, evaluate_all

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "companyfacts_nvda.json"


@pytest.fixture(scope="module")
def nvda() -> dict:
    from erw.agents.stage3_history import _fact_row
    from erw.ingest.xbrl import extract

    facts = [_fact_row(f) for f in extract(json.loads(FIX.read_text(encoding="utf-8")))]
    t = history_table(facts)
    base, rates = base_year(t), base_rates(t)
    return recalc(
        {"schedules": {"base": base, "base_rates": rates}, "assumptions": default_cases(base, rates)}
    )


def _synthetic(settings: dict) -> dict:
    periods = ["FY2027E", "FY2028E", "FY2029E", "FY2030E"]
    base = {
        "label": "FY2026A",
        "fy_end": "2026-12-31",
        "periods": periods,
        "model": "linked-v1",
        "revenue": 1000.0,
        "gross_profit": 600.0,
        "operating_income": 200.0,
        "net_income": 150.0,
        "rd": 200.0,
        "sga": 180.0,
        "cash": 60.0,
        "securities": 100.0,
        "receivables": 120.0,
        "inventory": 80.0,
        "other_current_assets": 20.0,
        "other_current_liabilities": 60.0,
        "ppe": 400.0,
        "goodwill": 150.0,
        "intangibles": 50.0,
        "payables": 70.0,
        "debt": 250.0,
        "total_assets": 1300.0,
        "equity": 800.0,
        "diluted_shares": 100.0,
        "segments": [
            {"line_id": "co.segments.product.revenue.a", "label": "A", "value": 700.0},
            {"line_id": "co.segments.product.revenue.b", "label": "B", "value": 280.0},
        ],
    }
    vals = {
        "seg:co.segments.product.revenue.a": 0.15,
        "seg:co.segments.product.revenue.b": -0.02,
        "revenue_growth": 0.1,
        "gross_margin": 0.6,
        "rd_pct": 0.2,
        "sga_pct": 0.18,
        "other_opex_pct": 0.02,
        "sbc_pct": 0.03,
        "tax_rate": 0.2,
        "capex_pct": 0.06,
        "dep_rate": 0.1,
        "amort_rate": 0.2,
        "dso": 45.0,
        "dio": 75.0,
        "dpo": 60.0,
        "other_ca_pct": 0.02,
        "other_cl_pct": 0.06,
        "debt_rate": 0.05,
        "cash_yield": 0.03,
        "debt_issuance": 20.0,
        "debt_repayment": 80.0,
        "dividend_pct": 0.3,
        "buyback_pct": 1.2,  # cash runs short: the revolver draws
        "buyback_price": 30.0,
        "dilution_pct": 0.01,
    }
    assumptions = [{"driver": k, "case": "base", "values": {p: v for p in periods}} for k, v in vals.items()]
    return recalc({"schedules": {"base": base, "settings": settings}, "assumptions": assumptions})


def _compare(payload: dict, case: str = "base") -> int:
    wb = Workbook()
    assert add_linked_model(wb, payload, case)
    wb = openpyxl.load_workbook(io.BytesIO(_save(wb)))  # what a user opens
    ev = Evaluator(wb)
    st = payload["statements"][case]
    n = len(st["periods"]) - 1
    from erw.export.model_sheets import Book  # noqa: F401  (layout: forecast years from column C)

    rows = _rows(wb)
    checked = 0
    for key, (statement, line) in CHECK_MAP.items():
        if key not in rows:
            continue
        sheet, r = rows[key]
        want = st[statement].get(line)
        if not want:
            continue
        for i in range(n):
            col = openpyxl.utils.get_column_letter(3 + i)
            if want[i + 1] is None:
                continue
            got = ev.value(sheet, f"{col}{r}")
            assert got == pytest.approx(want[i + 1], abs=0.02, rel=1e-6), (
                key,
                st["periods"][i + 1],
                got,
                want,
            )
            checked += 1
    ufcf_sheet, ufcf_row = rows["unlevered_fcf"]
    for i in range(n):
        col = openpyxl.utils.get_column_letter(3 + i)
        assert ev.value(ufcf_sheet, f"{col}{ufcf_row}") == pytest.approx(st["unlevered_fcf"][i + 1], abs=0.02)
    bal_sheet, bal_row = rows["check_balance"]
    for i in range(n):
        assert abs(ev.value(bal_sheet, f"{openpyxl.utils.get_column_letter(3 + i)}{bal_row}")) < 0.01
    evaluate_all(wb)  # every formula parses and evaluates (no circular references)
    return checked


def _save(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _rows(wb: Workbook) -> dict[str, tuple[str, int]]:
    """Line key -> (sheet, row), from the hidden key column the export writes (column Z)."""
    out = {}
    for name in SHEETS:
        ws = wb[name]
        for r in range(1, ws.max_row + 1):
            k = ws.cell(row=r, column=26).value
            if isinstance(k, str):
                out[k] = (name, r)
    return out


def test_nvda_workbook_matches_the_app(nvda):
    assert _compare(nvda) > 100


def test_segments_revolver_and_debt_schedule_match(nvda):
    payload = _synthetic({"min_cash": 50.0})
    assert payload["statements"]["base"]["balance_sheet"]["revolver"][-1] > 0
    assert _compare(payload) > 100


def test_average_interest_uses_converged_values():
    payload = _synthetic({"min_cash": 50.0, "interest_basis": "average"})
    assert _compare(payload) > 100


def test_inputs_drive_the_formulas(nvda):
    wb = Workbook()
    add_linked_model(wb, nvda)
    rows = _rows(wb)
    sheet, r = rows["in:revenue_growth"]
    assert sheet == "Inputs" and wb["IS"]["C" + str(rows["revenue"][1])].value.startswith("=")
    before = Evaluator(wb).value("IS", f"C{rows['revenue'][1]}")
    wb["Inputs"][f"C{r}"] = 0.5  # the analyst changes an input in Excel
    after = Evaluator(wb).value("IS", f"C{rows['revenue'][1]}")
    assert after == pytest.approx(215_938 * 1.5) and after != before
    assert Evaluator(wb).value("BS", f"C{rows['check_balance'][1]}") == pytest.approx(0, abs=0.01)


def test_master_model_has_the_linked_sheets(nvda, wf, runs, session_factory):
    import copy

    from erw.domain.models import StageId
    from erw.export.excel import master_model_xlsx
    from erw.services import coverage as cov
    from tests.unit.coverage.test_coverage import complete_run

    run = complete_run(wf, runs)
    # replace the fixture forecast with the linked model, as a later version of the run
    co = cov.company(session_factory, "cost")
    master = co.master
    master.payloads[StageId.FORECAST] = copy.deepcopy(nvda)
    wb = openpyxl.load_workbook(io.BytesIO(master_model_xlsx(co, master)))
    assert wb.sheetnames[:7] == ["Cover", "Valuation", "Inputs", "IS", "BS", "CF", "Schedules"]
    assert run.run_id and "Forecast" in wb.sheetnames
    rows = _rows(wb)
    assert Evaluator(wb).value("CF", f"C{rows['ending_cash'][1]}") == pytest.approx(
        nvda["statements"]["base"]["cash_flow"]["ending_cash"][1], abs=0.02
    )


def test_non_gaap_sheet_recalculates_to_the_app():
    from erw.export.model_sheets import NG_CHECK_MAP, NG_SHEET

    payload = _synthetic({})
    periods = payload["schedules"]["base"]["periods"]
    payload["schedules"]["non_gaap"] = {
        "status": "company",
        "use": True,
        # the company's own base-year add-back: a blank amortisation share is scaled to it
        "history": [
            {
                "period": "FY2026",
                "adjustments": [{"line": "amortization_intangibles", "value": 30.0, "section": "operating"}],
            }
        ],
        "tax_rate": {"value": 0.18},
        "lines": [
            {"line": "sbc", "label": "SBC", "section": "operating", "method": "model_sbc", "include": True},
            {
                "line": "amortization_intangibles",
                "label": "Amortization",
                "section": "operating",
                "method": "model_amortization",
                "include": True,
                "values": {},
            },
            {
                "line": "restructuring",
                "label": "Restructuring",
                "section": "operating",
                "method": "amount",
                "include": True,
                "values": {p: 5.0 for p in periods},
            },
            {
                "line": "investment_gains",
                "label": "Investment gains",
                "section": "below",
                "method": "amount",
                "include": True,
                "values": {p: -3.0 for p in periods},
            },
        ],
    }
    payload = recalc(payload)
    layer = payload["statements"]["base"]["non_gaap"]
    wb = Workbook()
    assert add_linked_model(wb, payload)
    wb = openpyxl.load_workbook(io.BytesIO(_save(wb)))
    ev = Evaluator(wb)
    rows = {}
    for name in (*SHEETS, NG_SHEET):
        ws = wb[name]
        for r in range(1, ws.max_row + 1):
            k = ws.cell(row=r, column=26).value
            if isinstance(k, str):
                rows[k] = (name, r)
    checked = 0
    for key, line in NG_CHECK_MAP.items():
        sheet, r = rows[key]
        assert sheet == NG_SHEET
        for i in range(len(periods)):
            col = openpyxl.utils.get_column_letter(3 + i)
            assert ev.value(sheet, f"{col}{r}") == pytest.approx(layer[line][i + 1], abs=0.02), (key, i)
            checked += 1
    assert checked == len(NG_CHECK_MAP) * len(periods)
    assert wb[NG_SHEET][f"C{rows['ng_oi'][1]}"].value.startswith("=")
    evaluate_all(wb)


def test_the_year_in_progress_recalculates_to_the_app_with_its_other_income_line():
    from tests.unit.engine import test_year_in_progress as yip

    out = recalc(yip.payload(yip.facts()))
    assert out["statements"]["base"]["income_statement"]["other_income"][1] != 0
    _compare(out)
