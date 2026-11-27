"""The bank template's workbook (Inputs / IS / BS / Capital / Bank valuation) recalculates to the app's
numbers, and Stage 5 prices a bank on P/TBV against ROTCE with the cost of equity."""

from __future__ import annotations

from typing import Any

import pytest
from openpyxl import Workbook

from erw.engine import methods as mt
from erw.engine import valuation as val
from erw.export.bank_sheets import add_bank_model, add_bank_valuation
from erw.export.model_sheets import add_linked_model
from tests.unit.engine.test_bank_model import CAPITAL, _model
from tests.unit.export.formula_eval import Evaluator, evaluate_all

BUSINESS = {"industry_pack_id": "banks", "business_map": {"industry_sic": "6021 National commercial banks"}}


@pytest.fixture(scope="module")
def jpm() -> dict[str, Any]:
    return _model("jpm_bank", CAPITAL)


def _app_line(st: dict[str, Any], key: str) -> list[Any] | None:
    for block in ("income_statement", "balance_sheet", "capital"):
        if key in (st.get(block) or {}):
            return st[block][key]
    if key.startswith("ratio:"):
        return (st.get("ratios") or {}).get(key.removeprefix("ratio:"))
    return (st.get("ratios") or {}).get(key) if key in ("bvps", "tbvps") else None


@pytest.mark.parametrize("case", ["base", "upside", "downside"])
def test_bank_workbook_recalculates_to_the_app(jpm: dict[str, Any], case: str) -> None:
    wb = Workbook()
    assert add_bank_model(wb, jpm, case)
    assert not add_linked_model(Workbook(), jpm, case)  # the general sheets do not claim a bank
    ev = Evaluator(wb)
    bk = wb._bank_book  # type: ignore[attr-defined]
    st = jpm["statements"][case]
    compared = 0
    for key, (sheet, row) in bk.rows.items():
        app = _app_line(st, key)
        if not app:
            continue
        for j, col in enumerate(bk.cols):
            if app[j + 1] is None:
                continue
            assert ev.value(sheet, f"{col}{row}") == pytest.approx(app[j + 1], rel=2e-3, abs=0.02), (key, col)
            compared += 1
    assert compared > 150
    evaluate_all(wb)  # every formula parses and nothing is circular


def test_bank_valuation_sheet_matches_the_app_target(jpm: dict[str, Any]) -> None:
    inp = {
        "method": mt.choose(mt.facts_from(BUSINESS, jpm)).as_dict(),
        "target": {"method": "p_tbv", "multiple": 2.5},
        "share_price": {"value": 300.0, "source": "test", "date": "2026-11-24"},
        "valuation_date": "2026-11-24",
    }
    v5 = val.compute(jpm, inp)
    wb = Workbook()
    add_bank_model(wb, jpm)
    assert add_bank_valuation(wb, jpm, v5)
    ev = Evaluator(wb)
    ws = "Bank valuation"
    assert ev.value(ws, "B12") == pytest.approx(v5["price_target"]["target"], rel=1e-4)
    assert ev.value(ws, "B7") == pytest.approx(v5["price_target"]["justified_pb"], rel=1e-4)


def test_stage5_prices_a_bank_on_tangible_book_and_its_own_capital(jpm: dict[str, Any]) -> None:
    choice = mt.choose(mt.facts_from(BUSINESS, jpm))
    assert choice.primary["method"] == "p_tbv"
    assert {"p_b", "residual_income", "pe"} <= {c["method"] for c in choice.cross_checks}
    assert "dcf" in {e["method"] for e in choice.excluded}
    inp = {"method": choice.as_dict(), "target": {"method": "p_tbv", "multiple": None}}
    out = val.compute(jpm, inp)
    pt = out["price_target"]
    ke = val.wacc_rates(val.merge_inputs(inp, jpm["schedules"]["base"]))["cost_of_equity"]
    g = 0.03  # the default terminal growth
    st = jpm["statements"]["base"]
    rotce = st["income_statement"]["net_income_common"][1] / st["balance_sheet"]["tangible_common_equity"][0]
    assert pt["return_label"] == "ROTCE" and pt["roe_fwd"] == pytest.approx(rotce, rel=1e-4)
    assert pt["justified_pb"] == pytest.approx((rotce - g) / (ke - g), rel=1e-4)
    merged = val.merge_inputs(inp, jpm["schedules"]["base"])
    assert merged["industry"]["tangible_book"] == pytest.approx(
        st["balance_sheet"]["tangible_common_equity"][0]
    )
    assert merged["industry"]["cet1_ratio"] == pytest.approx(0.15)
    assert merged["industry"]["rwa"] == pytest.approx(1_850_000)


def test_case_targets_are_ordered_with_case_multiples_from_their_returns(jpm: dict[str, Any]) -> None:
    inp = {
        "method": mt.choose(mt.facts_from(BUSINESS, jpm)).as_dict(),
        "target": {"method": "p_tbv", "multiple": 2.5},
        "valuation_date": "2026-11-24",
    }
    cases = val.compute(jpm, inp)["price_target"]["cases"]
    assert cases["upside"]["target"] > cases["base"]["target"] > cases["downside"]["target"]
    assert cases["upside"]["multiple"] > 2.5 > cases["downside"]["multiple"]
    # a typed case multiple wins
    inp["target"]["case_multiples"] = {"upside": 2.6}
    assert val.compute(jpm, inp)["price_target"]["cases"]["upside"]["multiple"] == 2.6


def test_no_capital_leaves_cet1_inputs_empty() -> None:
    plain = _model("jpm_bank")
    merged = val.merge_inputs({}, plain["schedules"]["base"])
    assert "cet1_ratio" not in merged["industry"] and "rwa" not in merged["industry"]
    assert merged["industry"]["tangible_book"] > 0
