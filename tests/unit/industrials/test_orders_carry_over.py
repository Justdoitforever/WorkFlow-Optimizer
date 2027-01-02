"""Orders and backlog carried from Stage 3 to the Stage 4 base year, the exhibits, the Excel sheet and the
report text; and what each does when the figure is not in Stage 3. Synthetic data."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from openpyxl import Workbook

from erw.engine import industrial as ind
from erw.engine.history import history_table
from erw.exhibits import catalog
from erw.exhibits import industrial as ix
from erw.exhibits.data import ReportData
from erw.export.industrial_sheets import ROWS, SHEET, add_order_book
from erw.export.model_sheets import KEY_COL
from erw.services import report_numbers as rn
from erw.services.report_draft import industrial as text
from erw.services.report_draft.writer import Refs, Writer
from tests.unit.industrials.test_cycle_and_order_book import INDUSTRIAL, REV, backlog
from tests.unit.stage4.test_driver_tree import accept, company, flow, propose

BACKLOG = {2022: 500.0, 2023: 600.0, 2024: 700.0, 2025: 900.0}


def due_rows(share: float, months: float, year: int = 2025) -> list[dict[str, Any]]:
    return [
        {
            "line_item": f"co.segments.filed.{key}",
            "period": f"at {year}-12-31",
            "value": value,
            "unit": unit,
            "scale": 1,
            "status": "approved",
            "source": "10-K; tagged",
            "statement": "segments",
            "line_label": label,
            "model_key": key,
        }
        for key, label, value, unit in (
            ("rpo_due_share", "Backlog due within the stated months", share, "pure"),
            ("rpo_due_months", "Months the due share covers", months, "count"),
        )
    ]


def run(facts: list[dict[str, Any]], business: dict[str, Any] | None = None) -> dict[str, Any]:
    return accept(*propose(facts, INDUSTRIAL if business is None else business))


def data(payload: dict[str, Any], facts: list[dict[str, Any]], valuation: dict | None = None) -> ReportData:
    return ReportData(
        company="Acme", ticker="ACME", hist=history_table(facts), forecast=payload, valuation=valuation or {}
    )


# ------------------------------------------------------------------ the Stage 4 block
def test_the_base_year_carries_orders_backlog_and_the_due_share() -> None:
    facts = company(REV) + backlog(BACKLOG) + due_rows(0.6, 12)
    ob = run(facts)["schedules"]["base"]["industrial"]
    assert ob["label"] == "Order backlog" and ob["orders_source"] == "implied"
    assert ob["orders"]["FY2025"] == pytest.approx(1379.4 + 900 - 700)
    assert ob["book_to_bill"]["FY2025"] == pytest.approx(1579.4 / 1379.4, abs=1e-4)
    assert ob["cover"] == pytest.approx(900 / 1379.4, abs=1e-4)
    assert ob["due_share"] == 0.6 and ob["due_months"] == 12
    assert "FY2022" not in ob["orders"]  # no opening backlog for the first year
    assert not any("Backlog:" in x for x in ob["not_reported"])
    assert any(x.startswith("Orders:") for x in ob["not_reported"])  # implied, and said


def test_a_company_without_a_backlog_line_gets_no_orders_and_says_so() -> None:
    from erw.agents.base import AgentContext
    from erw.agents.stage4_forecast import ForecastAgent
    from erw.domain.models import StageId, StageInput

    facts = company(REV)
    ob = run(facts)["schedules"]["base"]["industrial"]
    assert "orders" not in ob and "backlog" not in ob and "cover" not in ob
    assert any(x.startswith("Backlog: no line") for x in ob["not_reported"])
    inp = StageInput(inherited={"history": {"facts": facts}, "business": INDUSTRIAL})
    ctx = AgentContext(run_id="", stage=StageId.FORECAST, input=inp)
    ForecastAgent().propose(ctx)
    assert any(
        n.startswith("Orders and backlog: Restructuring") or "Backlog: no line" in n for n in ctx.notes
    )
    d = data(run(facts), facts)
    assert ix.order_rows(d) == {} and ix._ob_applies(d) is None
    assert ("Orders, backlog and book-to-bill", ix.NAMES["orders_backlog"][1]) in ix.left_out(d)


def test_another_industry_carries_no_block_and_no_exhibit() -> None:
    facts = company(REV) + backlog(BACKLOG)
    for business in ({}, {"industry_pack_id": "consumer_staples"}, {"industry_pack_id": "software_saas"}):
        payload = run(facts, business)
        assert "industrial" not in payload["schedules"]["base"]
        d = data(payload, facts)
        assert ix.block(d) == {} and ix.left_out(d) == []
        assert ix._ob_applies(d) is None and ix._im_applies(d) is None
        w = Writer()
        text.estimates_lines(SimpleNamespace(d=d, r=Refs()), w)
        assert w.body() == ""


def test_incremental_margin_skips_flat_years_and_adds_restructuring_back() -> None:
    rev = {"FY2022": 1000.0, "FY2023": 1010.0, "FY2024": 1200.0, "FY2025": 1000.0}
    op = {"FY2022": 100.0, "FY2023": 101.0, "FY2024": 158.0, "FY2025": 90.0}
    out = ind.incremental_margins(rev, op)
    assert "FY2023" not in out  # revenue moved 1%: the ratio would be noise
    assert out["FY2024"] == pytest.approx(0.30) and out["FY2025"] == pytest.approx(0.34)
    with_charge = ind.incremental_margins(rev, op, {"FY2025": 20.0})
    assert with_charge["FY2025"] == pytest.approx((110.0 - 158.0) / -200.0)
    assert ind.incremental_margins({"FY2023": 100.0, "FY2025": 150.0}, {"FY2023": 10.0, "FY2025": 20.0}) == {}


def test_the_forecast_implies_orders_at_the_base_years_delivery_share() -> None:
    ob = {"conversion": {"FY2025": 0.6}, "backlog": {"FY2025": 900.0}, "due_share": 0.5, "due_months": 12}
    periods, revenue = ["FY2025A", "FY2026E", "FY2027E"], [1400.0, 1500.0, 1600.0]
    fwd = ind.forward(ob, periods, revenue)
    assert fwd["backlog"]["FY2026E"] == pytest.approx(1000.0)  # 1500 x 0.4 / 0.6
    assert fwd["orders"]["FY2026E"] == pytest.approx(1600.0)  # 1500 + 1000 - 900
    assert fwd["book_to_bill"]["FY2026E"] == pytest.approx(1600 / 1500, abs=1e-4)
    cover = ind.cover_of_next_year(ob, periods, revenue)
    assert cover["amount"] == 450.0 and cover["share_of_revenue"] == pytest.approx(0.3)
    # a share over another window says nothing about one year; no share on file says nothing at all
    assert ind.cover_of_next_year({**ob, "due_months": 24}, periods, revenue) == {}
    assert ind.cover_of_next_year({"backlog": {"FY2025": 900.0}}, periods, revenue) == {}
    assert ind.forward({"backlog": {"FY2025": 900.0}}, periods, revenue) == {}


def test_the_build_note_names_what_stage_3_lacks_and_does_not_say_it_has_everything() -> None:
    from erw.engine import model_guide as mg

    bare = mg.build_note(mg.for_module("industrials", "by industry", company(REV)))
    assert "has what it needs" not in bare
    assert "not in Stage 3: Backlog (remaining performance obligation); Orders" in bare
    held = mg.build_note(mg.for_module("industrials", "by industry", company(REV) + backlog(BACKLOG)))
    assert "Backlog (remaining performance obligation)" not in held and "Orders" in held


# ------------------------------------------------------------------ exhibits
def test_the_exhibits_draw_history_and_the_implied_forecast() -> None:
    facts = company(REV) + backlog(BACKLOG) + due_rows(0.6, 12)
    payload = run(facts)
    d = data(payload, facts)
    assert "orders_backlog" in catalog.CATALOG and "incremental_margin" in catalog.CATALOG
    r = ix.order_rows(d)
    assert r["periods"][:3] == ["FY2023", "FY2024", "FY2025"] and r["n_hist"] == 3
    assert len(r["periods"]) == 3 + len(payload["schedules"]["base"]["periods"])
    assert ix._ob_applies(d) == "backlog at 4 year ends (Order backlog)"
    built = ix._ob_build(d, {})
    assert built.fig is not None and len(built.fig.data) == 3
    assert "Book-to-bill was 1.14 in FY2025" in built.takeaway
    assert (
        "65% of the year's revenue" in built.takeaway and "due within twelve months covers" in built.takeaway
    )
    assert "orders = revenue plus the change in backlog" in built.units


def test_the_margin_exhibit_needs_two_years_where_revenue_moved() -> None:
    rev = {2021: 1000.0, 2022: 1100.0, 2023: 1250.0, 2024: 1200.0, 2025: 1400.0}
    profit = {2021: 100.0, 2022: 130.0, 2023: 180.0, 2024: 160.0, 2025: 230.0}
    facts = [f for f in company(rev) if f["line_item"] != "operating_income"]
    facts += flow("operating_income", profit)
    d = data(run(facts), facts)
    built = ix._im_build(d, {})
    assert built.fig is not None and "35% of the change in revenue in FY2025" in built.takeaway
    flat = company(dict.fromkeys(range(2021, 2026), 1000.0))
    assert ix._im_applies(data(run(flat), flat)) is None


# ------------------------------------------------------------------ the Excel sheet
def test_the_order_book_sheet_has_live_formulas_linked_to_the_income_statement() -> None:
    facts = company(REV) + backlog(BACKLOG)
    payload = run(facts)
    wb = Workbook()
    ws_is = wb.create_sheet("IS")
    ws_is.cell(row=7, column=1, value="Revenue")
    ws_is.cell(row=7, column=KEY_COL, value="revenue")
    assert add_order_book(wb, payload)
    ws = wb[SHEET]
    assert [ws.cell(row=3, column=c).value for c in (2, 3, 4, 5, 6)] == [
        "FY2022",
        "FY2023",
        "FY2024",
        "FY2025",
        payload["schedules"]["base"]["periods"][0],
    ]
    assert ws.cell(row=ROWS["backlog"], column=5).value == 900.0
    assert ws.cell(row=ROWS["orders"], column=5).value == "=E4+E5-D5"  # revenue + change in backlog
    assert ws.cell(row=ROWS["orders"], column=2).value is None  # no opening backlog for the first year
    assert ws.cell(row=ROWS["revenue"], column=6).value == "=IS!C7"  # the model's own revenue cell
    assert ws.cell(row=ROWS["conversion"], column=6).value == "=E8"  # held, and an input
    assert ws.cell(row=ROWS["backlog"], column=6).value == '=IF(F8=0,"",F4*(1-F8)/F8)'
    assert ws.cell(row=ROWS["book_to_bill"], column=6).value == '=IF(F4=0,"",F6/F4)'
    # no block, or too little history: no sheet
    for other in (run(company(REV)), run(facts, {}), run(company(REV) + backlog({2025: 900.0}))):
        wb2 = Workbook()
        assert not add_order_book(wb2, other) and SHEET not in wb2.sheetnames


# ------------------------------------------------------------------ the report text
def test_the_report_states_backlog_the_cycle_rule_and_what_is_missing() -> None:
    facts = company(REV) + backlog(BACKLOG) + due_rows(0.6, 12)
    payload = run(facts)
    d = data(payload, facts)
    w = Writer()
    text.estimates_lines(SimpleNamespace(d=d, r=Refs()), w)
    body = w.body()
    assert "Order backlog stood at $900m at the end of FY25" in body
    assert "book-to-bill of 1.14x (orders ahead of deliveries)" in body
    assert "inside twelve months" in body and "through-cycle rate" in body
    assert "orders" in body.lower() and "restructuring charges" in body.lower()  # what is not in the filings
    assert {c["claim_type"] for c in w.claims} >= {"reported_fact", "analyst_assumption"}
    # none of these figures is mistaken for a model line by the number check
    inherited = {"history": {"facts": facts}, "forecast": payload}
    found = rn.scan(body, rn.references(inherited))
    assert {f.status for f in found} <= {"match", "unverified"}
    assert any(f.status == "match" and f.text == "$900m" for f in found)  # the backlog traces to Stage 3


def test_the_report_states_the_finance_arm_only_when_stage_5_valued_one() -> None:
    facts = company(REV)
    payload = run(facts, {})
    w = Writer()
    text.valuation_lines(SimpleNamespace(d=data(payload, facts), r=Refs()), w)
    assert w.body() == ""
    said = "The finance arm is valued apart at 1.0x its book equity"
    val = {"price_target": {"captive": {"treatment": "separate", "text": said + "."}}}
    text.valuation_lines(SimpleNamespace(d=data(payload, facts, val), r=Refs()), w)
    assert "**Finance arm.**" in w.body() and said in w.body()
