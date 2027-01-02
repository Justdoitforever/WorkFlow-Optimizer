"""The shareholder-value arithmetic behind the target decoder (erw.engine.expectations)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from erw.engine import expectations as ex

INFLATION = ex.Continuing("inflation", inflation=0.02)


def book() -> ex.Drivers:
    """The book's summary illustration: sales 100, five years, perpetuity with 2% inflation."""
    return ex.Drivers(
        sales0=100.0,
        growth=(0.10,),
        margin=(0.15,),
        cash_tax=0.25,
        fixed_rate=0.15,
        wc_rate=0.10,
        cost_of_capital=0.08,
        continuing=INFLATION,
    )


def test_first_year_free_cash_flow_matches_the_worked_example() -> None:
    y = ex.schedule(book(), 1)[0]
    assert y.sales == pytest.approx(110.0)
    assert y.operating_profit == pytest.approx(16.5)
    assert y.cash_taxes == pytest.approx(4.125)
    assert y.nopat == pytest.approx(12.375)
    assert y.fixed_investment == pytest.approx(1.5)
    assert y.wc_investment == pytest.approx(1.0)
    assert y.fcf == pytest.approx(9.875)


def test_summary_illustration_gives_257_07() -> None:
    v = ex.value(book(), 5)
    assert round(v.cumulative_pv, 2) == 47.44
    assert round(v.pv_continuing, 2) == 209.63
    assert round(v.shareholder_value, 2) == 257.07


@pytest.mark.parametrize(
    ("cont", "expected"),
    [
        (ex.Continuing("perpetuity"), 12.50),
        (ex.Continuing("inflation", inflation=0.02), 17.00),
        (ex.Continuing("partial_inflation", inflation=0.02, share=0.5), 14.43),
        (ex.Continuing("decline", decline=0.02), 9.80),
    ],
)
def test_the_four_continuing_values_of_one_dollar_of_nopat(cont: ex.Continuing, expected: float) -> None:
    assert round(cont.factor(0.08) or 0.0, 2) == expected


def test_continuing_value_does_not_converge_when_growth_reaches_the_cost_of_capital() -> None:
    assert ex.Continuing("inflation", inflation=0.08).factor(0.08) is None
    with pytest.raises(ValueError, match="must exceed"):
        ex.schedule(replace(book(), continuing=ex.Continuing("inflation", inflation=0.09)), 3)


def test_threshold_margin_and_value_added_match_the_one_year_example() -> None:
    d = replace(book(), fixed_rate=0.25, wc_rate=0.0, base_margin=0.15)
    assert round(ex.threshold_margin(d) or 0.0, 4) == 0.1408
    assert round(ex.value_added(d), 2) == 12.69
    at_threshold = replace(d, margin=(ex.threshold_margin(d) or 0.0,))
    assert ex.value_added(at_threshold) == pytest.approx(0.0, abs=1e-9)


def test_bridge_items_and_shares_reach_value_per_share() -> None:
    d = replace(book(), nonoperating=20.0, debt=50.0, shares=10.0)
    v = ex.value(d, 5)
    assert v.shareholder_value == pytest.approx(ex.value(book(), 5).shareholder_value - 30.0)
    assert v.per_share == pytest.approx(v.shareholder_value / 10.0)
    assert ex.value(book(), 5).per_share is None  # no share count: no per-share figure is made up


def test_growth_and_margin_by_year_then_the_last_value_repeats() -> None:
    d = replace(book(), growth=(0.20, 0.10), margin=(0.10, 0.12, 0.15))
    rows = ex.schedule(d, 4)
    assert [round(r.growth, 2) for r in rows] == [0.20, 0.10, 0.10, 0.10]
    assert [round(r.margin, 2) for r in rows] == [0.10, 0.12, 0.15, 0.15]


# ---------------------------------------------------------------- reading a price
def test_implied_period_recovers_the_period_the_value_was_built_with() -> None:
    d = book()
    p = ex.implied_period(d, ex.value(d, 5).shareholder_value)
    assert p.status == ex.OK
    assert p.whole_years == 5
    assert p.years == pytest.approx(5.0)
    assert p.rising


def test_implied_period_interpolates_between_whole_years() -> None:
    d = book()
    target = (ex.value(d, 7).shareholder_value + ex.value(d, 8).shareholder_value) / 2
    p = ex.implied_period(d, target)
    assert p.whole_years == 8
    assert p.years == pytest.approx(7.5)


def test_no_solution_within_thirty_years_is_reported_not_capped() -> None:
    d = book()
    p = ex.implied_period(d, ex.value(d, 30).shareholder_value * 1.5)
    assert p.status == ex.BEYOND_MAX
    assert p.years is None and p.whole_years is None
    assert "30 years" in p.note


def test_price_below_the_no_growth_value_gives_no_period() -> None:
    d = replace(book(), base_margin=0.15)
    p = ex.implied_period(d, ex.no_growth_value(d) * 0.8)
    assert p.status == ex.BELOW_NO_GROWTH
    assert p.years is None
    assert "profit falls" in p.note


def test_price_equal_to_the_no_growth_value_is_zero_years() -> None:
    d = replace(book(), base_margin=0.15)
    p = ex.implied_period(d, ex.no_growth_value(d))
    assert p.status == ex.OK and p.years == pytest.approx(0.0)


def test_growth_below_the_threshold_margin_destroys_value() -> None:
    d = replace(book(), margin=(0.02,), base_margin=0.02)
    assert d.margin_in(1) < (ex.threshold_margin(d) or 0.0)
    p = ex.implied_period(d, ex.no_growth_value(d) * 1.2)
    assert not p.rising
    assert p.status == ex.NO_SOLUTION
    # a price under the no-growth value is reached by growing: the period is how long value is destroyed
    lower = ex.implied_period(d, ex.value(d, 6).shareholder_value)
    assert lower.status == ex.OK and lower.whole_years == 6


def test_uncomputable_drivers_are_reported() -> None:
    d = replace(book(), cost_of_capital=0.01)
    assert ex.implied_period(d, 100.0).status == ex.NOT_COMPUTABLE
    assert ex.solve_driver(d, "growth", 100.0, 5).status == ex.NOT_COMPUTABLE
    assert ex.threshold_margin(d) is None


@pytest.mark.parametrize("driver", ["growth", "margin", "investment"])
def test_solve_driver_recovers_each_driver(driver: str) -> None:
    d = book()
    target = ex.value(d, 5).shareholder_value
    start = {"growth": 0.10, "margin": 0.15, "investment": 0.25}[driver]
    moved = ex.with_driver(d, driver, start * 0.5)
    s = ex.solve_driver(moved, driver, target, 5)
    assert s.status == ex.OK
    assert s.value == pytest.approx(start, abs=1e-6)


def test_solve_growth_for_a_higher_value_needs_more_growth() -> None:
    d = book()
    s = ex.solve_driver(d, "growth", ex.value(d, 5).shareholder_value * 1.2, 5)
    assert s.status == ex.OK and s.value is not None and s.value > 0.10


def test_solve_driver_says_when_no_level_of_the_driver_works() -> None:
    d = book()
    s = ex.solve_driver(d, "margin", 1e9, 5)
    assert s.status == ex.NO_SOLUTION
    assert s.value is None
    assert s.high_value is not None and s.high_value < 1e9


def test_investment_solve_keeps_the_fixed_and_working_capital_split() -> None:
    d = ex.with_driver(book(), "investment", 0.5)
    assert d.fixed_rate == pytest.approx(0.30) and d.wc_rate == pytest.approx(0.20)
    zero = ex.with_driver(replace(book(), fixed_rate=0.0, wc_rate=0.0), "investment", 0.1)
    assert zero.fixed_rate == pytest.approx(0.1) and zero.wc_rate == 0.0


def test_turbo_trigger_is_the_driver_whose_range_moves_value_most() -> None:
    d = book()
    ranges = {"growth": (0.02, 0.18), "margin": (0.145, 0.155), "investment": (0.24, 0.26)}
    got = ex.triggers(d, 5, ranges)
    assert [t.driver for t in got][0] == "growth"
    assert got[0].high_value > got[0].low_value
    assert got[0].spread > got[1].spread >= got[2].spread
    wide_margin = ex.triggers(d, 5, {"growth": (0.099, 0.101), "margin": (0.05, 0.25)})
    assert wide_margin[0].driver == "margin"
