"""Companies without an operating income line, and a forecast that says why it cannot be built."""

from __future__ import annotations

from typing import Any

from erw.engine.forecast import default_cases, recalc
from erw.engine.history import EBIT_SOURCE, base_gap, base_rates, base_year, history_table


def _fact(item: str, year: int, value: float, stock: bool = False) -> dict[str, Any]:
    period = f"at {year}-12-31" if stock else f"FY {year}-01-01..{year}-12-31"
    return {"line_item": item, "period": period, "value": value, "unit": "USD", "status": "approved"}


def _company(interest: float | None = 10.0, operating: bool = False, years=range(2021, 2026)) -> list[dict]:
    rows = []
    for i, y in enumerate(years):
        rev = 1000.0 + 50 * i
        rows += [
            _fact("revenue", y, rev),
            _fact("pretax_income", y, 0.12 * rev),
            _fact("income_tax", y, 0.03 * rev),
            _fact("net_income", y, 0.09 * rev),
            _fact("equity", y, 600, stock=True),
            _fact("cash", y, 50, stock=True),
            _fact("total_assets", y, 1000, stock=True),
        ]
        if interest is not None:
            rows.append(_fact("interest_expense", y, interest))
        if operating:
            rows.append(_fact("operating_income", y, 0.2 * rev))
    return rows


def test_operating_income_is_pretax_income_plus_interest_when_the_company_prints_none():
    t = history_table(_company())
    assert t.flow("operating_income", "2025-12-31") == 0.12 * 1200 + 10
    assert t.sources["operating_income@2025-12-31"] == EBIT_SOURCE
    base, rates = base_year(t), base_rates(t)
    assert base and base["operating_income"] == 154 and not base["interest_in_operations"]
    assert len(rates["ebit_margin"]["by_year"]) == 5  # enough years for a mid-cycle margin in Stage 5
    margin = next(
        a for a in default_cases(base, rates) if a["case"] == "base" and a["driver"] == "ebit_margin"
    )
    assert 0.12 < next(iter(margin["values"].values())) < 0.14  # its own history, not the 10% fallback


def test_a_reported_line_wins_and_a_missing_interest_figure_is_not_guessed():
    assert history_table(_company(operating=True)).flow("operating_income", "2025-12-31") == 240
    assert history_table(_company(interest=None)).flow("operating_income", "2025-12-31") is None


def test_a_lender_keeps_interest_in_its_operations():
    base = base_year(history_table(_company(interest=300.0)))
    assert base and base["operating_income"] is None and base["interest_in_operations"]


def test_the_reason_there_is_no_base_year():
    assert base_gap(history_table(_company())) == ""
    # only quarters and balances: what a brand-new registrant has
    quarters = [
        {**_fact("revenue", 2025, 500), "period": "3M 2025-07-01..2025-09-30"},
        _fact("equity", 2025, 600, stock=True),
    ]
    assert "no revenue for a full fiscal year" in base_gap(history_table(quarters))
    no_equity = [f for f in _company() if f["line_item"] != "equity"]
    assert "no equity at 2025-12-31" in base_gap(history_table(no_equity))


def test_the_page_shows_the_reason():
    from app.pages.stage4_forecast import render

    _panes, _checks, note = render({}, "base", "The approved Stage 3 facts have no revenue.")
    assert "No forecast can be built yet" in str(note) and "have no revenue" in str(note)
    assert "No model yet" in str(render({}, "base")[2])


def test_the_forecast_builds_without_gross_profit_or_operating_income():
    t = history_table(_company())
    base, rates = base_year(t), base_rates(t)
    payload = {
        "schedules": {"base": base, "base_rates": rates},
        "assumptions": default_cases(base, rates),
    }
    out = recalc(payload)
    cases = ("upside", "base", "downside")
    rev = {c: out["statements"][c]["income_statement"]["revenue"][-1] for c in cases}
    assert rev["upside"] > rev["base"] > rev["downside"]
    assert all(out["model_checks"].values())


def test_an_empty_forecast_cannot_be_approved():
    from erw.domain.stages.stage4_forecast import ForecastStage, ForecastView

    history = {"history": {"facts": _company()}}
    assert any("no forecast" in i for i in ForecastStage().context_issues(ForecastView(), history))
    assert ForecastStage().context_issues(ForecastView(), {}) == []  # no history: nothing was missed
