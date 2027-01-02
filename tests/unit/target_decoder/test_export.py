"""The decode's Excel workbook: its formulas give the engine's numbers."""

from __future__ import annotations

import io
from typing import Any

import pytest
from openpyxl import load_workbook

from erw.export import target_xlsx as tx
from erw.services import target_decoder as td
from tests.unit.export.formula_eval import Evaluator
from tests.unit.target_decoder import synth
from tests.unit.target_decoder.test_decode import (
    BLEND,
    CASH,
    DCF_BLEND,
    EV_EBITDA,
    LOST,
    NO_METHOD,
    SOTP,
    decode,
)


def cell(ev: Evaluator, sheet: str, addr: str) -> float:
    return ev.value(sheet, addr.replace("$", ""))


@pytest.mark.parametrize(
    "text,target", [(EV_EBITDA, 50.0), (BLEND, 52.0), (DCF_BLEND, 50.0), (SOTP, 50.0), (CASH, 58.0)]
)
def test_the_arithmetic_sheet_recomputes_the_rebuilt_value(text: str, target: float) -> None:
    d = decode(text, target)
    wb, ref = tx.build(d)
    ev = Evaluator(wb)
    a = d["arithmetic"]
    assert cell(ev, "Analyst arithmetic", ref["arithmetic.value"]) == pytest.approx(a["value"], rel=1e-9)
    assert cell(ev, "Analyst arithmetic", ref["arithmetic.diff"]) == pytest.approx(a["diff"], abs=1e-9)
    if a["dcf"]:
        assert cell(ev, "Analyst arithmetic", ref["arithmetic.dcf"]) == pytest.approx(a["dcf"]["value"])


def test_the_expectations_sheet_is_the_engines_schedule_and_implied_periods() -> None:
    d = decode(EV_EBITDA, 50.0)
    e = d["expectations"]
    wb, ref = tx.build(d)
    ev = Evaluator(wb)
    row = ref["expectations.per_share_row"]
    ws = wb["Expectations"]
    for n in (1, 5, 30):
        got = ev.value("Expectations", f"{ws.cell(row=int(row), column=n + 2).column_letter}{row}")
        assert got == pytest.approx(e["schedule"][n - 1]["per_share"], rel=1e-9)
    assert ev.value("Expectations", f"B{row}") == pytest.approx(e["at_price"]["no_growth_per_share"])
    assert cell(ev, "Expectations", ref["expectations.target_today"]) == pytest.approx(
        e["target_today"]["value"]
    )
    assert cell(ev, "Expectations", ref["expectations.period_price"]) == pytest.approx(
        e["at_price"]["period"]["years"], rel=1e-6
    )
    assert cell(ev, "Expectations", ref["expectations.period_target"]) == pytest.approx(
        e["at_target"]["period"]["years"], rel=1e-6
    )
    # the constant-growth block starts at the solved rate, so its last value is the target in today's money
    assert cell(ev, "Expectations", ref["expectations.fixed_value"]) == pytest.approx(
        e["target_today"]["value"], rel=1e-4
    )


def test_a_price_no_period_reaches_shows_zero_years_not_a_number() -> None:
    d = decode(EV_EBITDA, 400.0)
    wb, ref = tx.build(d)
    assert cell(Evaluator(wb), "Expectations", ref["expectations.period_target"]) == 0.0


@pytest.mark.parametrize("text,target", [(LOST, 50.0), (NO_METHOD, 50.0), (NO_METHOD, None)])
def test_what_was_not_rebuilt_has_no_formula_pretending_otherwise(text: str, target: float | None) -> None:
    d = decode(text, target)
    wb, ref = tx.build(d)
    assert "arithmetic.value" not in ref
    texts = [str(c.value) for r in wb["Analyst arithmetic"].iter_rows() for c in r if c.value is not None]
    assert "not rebuilt" in texts
    summary = " ".join(str(c.value) for r in wb["Summary"].iter_rows() for c in r if c.value is not None)
    assert "What could not be read" in summary


def test_the_summary_carries_origin_page_and_quote_and_the_file_opens() -> None:
    ds = [decode(EV_EBITDA, 50.0), decode(LOST, 50.0)]
    data = tx.workbook(ds[0], td.side_by_side(ds))
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["Summary", "Analyst arithmetic", "Expectations", "All reports"]
    rows: list[tuple[Any, ...]] = list(wb["Summary"].iter_rows(values_only=True))
    target = next(r for r in rows if r[0] == "Price target")
    assert target[2] == "Stated by the analyst"
    arith = list(wb["Analyst arithmetic"].iter_rows(values_only=True))
    mult = next(r for r in arith if r[0] == "EV/EBITDA multiple")
    assert mult[1] == 11.0 and "p. 1" in mult[3] and "11x" in mult[3]
    assert len(list(wb["All reports"].iter_rows())) == 4


def test_a_financial_company_gets_no_expectations_schedule() -> None:
    co = synth.company(enterprise_ok=False, enterprise_reason="This is a financial company (bank).")
    wb, ref = tx.build(decode(EV_EBITDA, 50.0, co=co))
    assert not [k for k in ref if k.startswith("expectations.")]
    assert "financial company" in str(wb["Expectations"]["A2"].value)
