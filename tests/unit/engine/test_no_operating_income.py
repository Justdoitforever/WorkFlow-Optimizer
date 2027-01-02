"""A company that reports gross profit but no operating income (an integrated oil company files cost of
purchases and no total of its other operating costs). Found by the back-test: gross margin less the few
cost lines filed left the rest out and forecast profit at two to five times what was reported."""

from __future__ import annotations

from typing import Any

import pytest

from erw.engine import forecast as fc
from erw.engine.history import NO_OPERATING_INCOME, base_rates, base_year, history_table
from tests.unit.stage4.test_driver_tree import accept, flow, propose, stock

REV = {2021: 1000.0, 2022: 1100.0, 2023: 1200.0, 2024: 1300.0, 2025: 1400.0}


def facts(operating_income: bool = False, interest: bool = False) -> list[dict[str, Any]]:
    """45% gross margin, 12% pre-tax margin: most costs sit below gross profit and are not filed."""
    out = flow("revenue", REV)
    out += flow("gross_profit", {y: v * 0.45 for y, v in REV.items()})
    out += flow("rd", {y: v * 0.01 for y, v in REV.items()})
    out += flow("sga", {y: v * 0.03 for y, v in REV.items()})
    out += flow("pretax_income", {y: v * 0.12 for y, v in REV.items()})
    out += flow("income_tax", {y: v * 0.03 for y, v in REV.items()})
    out += flow("net_income", {y: v * 0.09 for y, v in REV.items()})
    if operating_income:
        out += flow("operating_income", {y: v * 0.13 for y, v in REV.items()})
    if interest:
        out += flow("interest_expense", {y: v * 0.01 for y, v in REV.items()})
    out += stock("cash", {y: 100.0 for y in REV})
    out += stock("equity", {y: 1000.0 for y in REV})
    out += stock("debt", {y: 400.0 for y in REV})
    return out


def _base_row(out: dict[str, Any], driver: str) -> dict[str, Any]:
    return next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == driver)


def test_costs_are_one_margin_when_operating_income_is_not_reported():
    t = history_table(facts())
    base = base_year(t)
    assert base is not None
    assert base["gross_profit"] is None and base["gross_profit_reported"] == pytest.approx(630.0)
    assert base["cost_build_note"] == NO_OPERATING_INCOME
    drivers = fc.required_drivers(base)
    assert "ebit_margin" in drivers and not {"gross_margin", "rd_pct", "sga_pct", "opex_pct"} & set(drivers)
    rates = base_rates(t)
    assert fc.pretax_stands_in(base, rates)
    assert fc.default_value("ebit_margin", base, rates)[0] == pytest.approx(0.12)
    # the pre-tax margin is after interest: a default rate on debt would take interest twice
    rate, why = fc.default_value("debt_rate", base, rates)
    assert rate == 0.0 and "already after interest" in why


def test_the_forecast_profit_stays_at_the_reported_margin_and_the_agent_says_why():
    from erw.agents.base import AgentContext
    from erw.agents.stage4_forecast import ForecastAgent
    from erw.domain.models import StageId, StageInput

    payload, trees = propose(facts())
    out = accept(payload, trees)
    inc = out["statements"]["base"]["income_statement"]
    rev, pretax, net = inc["revenue"][1], inc["pretax_income"][1], inc["net_income"][1]
    assert pretax / rev == pytest.approx(0.12, abs=0.005)  # not the 41% that gross less R&D and SG&A gives
    assert net / rev == pytest.approx(0.09, abs=0.01)
    assert _base_row(out, "ebit_margin")["method"].startswith("Pre-tax margin")
    ctx = AgentContext(
        run_id="", stage=StageId.FORECAST, input=StageInput(inherited={"history": {"facts": facts()}})
    )
    ForecastAgent().propose(ctx)
    assert NO_OPERATING_INCOME in ctx.notes


def test_a_company_that_reports_operating_income_keeps_the_gross_margin_build():
    base = base_year(history_table(facts(operating_income=True)))
    assert base is not None and base["gross_profit"] == pytest.approx(630.0)
    assert "cost_build_note" not in base and "gross_margin" in fc.required_drivers(base)


def test_operating_income_derived_from_pretax_and_interest_keeps_the_gross_margin_build():
    t = history_table(facts(interest=True))
    base = base_year(t)
    assert base is not None and base["operating_income"] == pytest.approx(1400.0 * 0.13)
    assert base["gross_profit"] == pytest.approx(630.0) and "cost_build_note" not in base
    assert not fc.pretax_stands_in(base, base_rates(t))
