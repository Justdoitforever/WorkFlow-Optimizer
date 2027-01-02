"""A cyclical industry's default growth (the through-cycle rate, not last year's) and the order-book
revenue build (orders and backlog): when each applies, when it does not, and what is said. Synthetic data."""

from __future__ import annotations

from typing import Any

import pytest

from erw.engine import calibration
from erw.engine import driver_tree as dt
from erw.ingest import industry_library
from tests.unit.stage4.test_driver_tree import accept, company, propose

RULE = {"kind": "through_cycle", "floor": 0.0, "cap": 0.06, "min_years": 3, "carry": 0.5}
# a boom year after flat ones: +2%, +1%, +3%, then +30%
REV = {2021: 1000.0, 2022: 1020.0, 2023: 1030.2, 2024: 1061.1, 2025: 1379.4}
INDUSTRIAL = {"industry_pack_id": "industrials"}


def backlog(values: dict[int, float], label: str = "Order backlog") -> list[dict[str, Any]]:
    return [
        {
            "line_item": "co.segments.filed.OrderBacklog",
            "period": f"at {y}-12-31",
            "value": v,
            "unit": "USD",
            "scale": 1_000_000,
            "status": "approved",
            "source": "test",
            "statement": "segments",
            "line_label": label,
        }
        for y, v in values.items()
    ]


def growth(payload: dict[str, Any], case: str = "base") -> list[float]:
    rev = payload["statements"][case]["income_statement"]["revenue"]
    return [b / a - 1 for a, b in zip(rev, rev[1:], strict=False)]


# ------------------------------------------------------------------ the through-cycle rate
def test_through_cycle_rate_is_the_median_inside_the_rules_range() -> None:
    assert dt.through_cycle([0.02, 0.01, 0.03, 0.30], None) is None  # no rule: last year's growth fades
    assert dt.through_cycle([0.02, 0.01, 0.03, 0.30], {"kind": "other"}) is None
    g, how = dt.through_cycle([0.02, 0.01, 0.03, 0.30], RULE)  # type: ignore[misc]
    assert g == pytest.approx(0.025) and "median of 4 reported years" in how
    assert dt.through_cycle([0.20, 0.25, 0.30], RULE)[0] == 0.06  # type: ignore[index]
    assert dt.through_cycle([-0.20, -0.25, -0.30], RULE)[0] == 0.0  # type: ignore[index]
    few, said = dt.through_cycle([0.30, 0.25], RULE)  # type: ignore[misc]
    assert few == dt.TERMINAL_GROWTH and "fewer than 3 reported years" in said


def test_cycle_path_keeps_a_decaying_share_of_last_years_distance() -> None:
    path = dt.cycle_path(0.30, 0.02, 5, RULE)
    # the through-cycle rate fades 2% -> 3%; half of the 28 points is kept in year 1, a quarter in year 2
    assert path[0] == pytest.approx(0.022 + 0.14, abs=1e-4)
    assert path[1] == pytest.approx(0.024 + 0.07, abs=1e-4)
    assert path[-1] == pytest.approx(0.03 + 0.28 * 0.5**5, abs=1e-4)
    assert dt.cycle_path(0.30, 0.02, 5, {**RULE, "carry": 0})[0] == pytest.approx(0.022)


def test_glide_with_a_carry_decays_and_without_one_is_unchanged() -> None:
    periods = ["FY1", "FY2", "FY3", "FY4", "FY5"]
    vals = dict.fromkeys(periods, 0.03)
    assert calibration.glide(vals, periods, 0.20) == {
        "FY1": 0.03,
        "FY2": 0.18,
        "FY3": 0.13,
        "FY4": 0.08,
        "FY5": 0.03,
    }
    carried = calibration.glide(vals, periods, 0.20, 0.5)
    assert [carried[p] for p in periods] == pytest.approx([0.03, 0.13, 0.08, 0.055, 0.0425])


def test_a_cyclical_industry_does_not_extrapolate_a_boom_year() -> None:
    usual = accept(*propose(company(REV)))
    cyc = accept(*propose(company(REV), INDUSTRIAL))
    gu, gc = growth(usual), growth(cyc)
    assert gu[0] > 0.20 and gu[1] > 0.15  # the general model: +30% fading in a straight line
    assert gc[0] == pytest.approx(0.0256 + (0.30 - 0.025) * 0.5, abs=3e-3)
    assert gc[1] < 0.10 and gc[2] < 0.07 and gc[0] > gc[1] > gc[2]
    rev_u = usual["statements"]["base"]["income_statement"]["revenue"][-1]
    rev_c = cyc["statements"]["base"]["income_statement"]["revenue"][-1]
    assert rev_c < 0.80 * rev_u
    tree = cyc["schedules"]["driver_trees"]["total_revenue"]
    said = next(n["method"] for n in tree["nodes"] if n["key"] == "growth")
    assert "Through-cycle growth 2.5%" in said and "where the cycle stands" in said
    assert cyc["schedules"]["base"]["growth_rule"]["kind"] == "through_cycle"
    assert "growth_rule" not in usual["schedules"]["base"]


def test_a_bust_year_is_not_extrapolated_either_and_cases_stay_ordered() -> None:
    bust = {2021: 1000.0, 2022: 1020.0, 2023: 1050.0, 2024: 1080.0, 2025: 800.0}
    out = accept(*propose(company(bust), INDUSTRIAL))
    g = growth(out)
    assert -0.13 < g[0] < -0.05 and g[2] > -0.02  # -26% last year: half kept, then a quarter
    rev = {c: out["statements"][c]["income_statement"]["revenue"][-1] for c in dt.CASES}
    assert rev["upside"] > rev["base"] > rev["downside"]


def test_a_module_without_the_rule_and_an_unknown_one_give_none() -> None:
    assert industry_library.growth_default("industrials")["kind"] == "through_cycle"
    for module in ("software_saas", "banks", "generic", "", None, "no_such_module"):
        assert industry_library.growth_default(module) == {}
        assert industry_library.order_book_rule(module) == {}


# ------------------------------------------------------------------ the order book
def test_orders_and_conversion_are_implied_from_revenue_and_backlog() -> None:
    rev = {"FY2023": 1000.0, "FY2024": 1100.0, "FY2025": 1200.0}
    h = dt.order_book_history(rev, {"FY2023": 500.0, "FY2024": 600.0, "FY2025": 800.0})
    assert h["orders"] == {"FY2024": 1200.0, "FY2025": 1400.0}  # revenue + change in backlog
    assert h["book_to_bill"]["FY2025"] == pytest.approx(1400 / 1200)
    assert h["conversion"]["FY2025"] == pytest.approx(1200 / (600 + 1400))
    # a missing year in the backlog: no orders for the year after the gap (never the two-year change)
    assert dt.order_book_history(rev, {"FY2023": 500.0, "FY2025": 800.0})["orders"] == {}


def test_the_build_rolls_the_backlog_forward() -> None:
    facts = company(REV) + backlog({2023: 600.0, 2024: 700.0, 2025: 900.0})
    payload, trees = propose(facts, INDUSTRIAL)
    tree = next(p.proposed_value for p in trees if p.target_path.endswith("total_revenue"))
    assert tree["pattern"] == "growth"  # offered, never the default
    assert any(a["pattern"] == "order_book" for a in tree["alternatives"])
    periods = payload["schedules"]["base"]["periods"]
    built = dt.build(tree, "order_book", periods)
    nodes = {n["key"]: n for n in built["nodes"]}
    orders0 = 1379.4 + 900.0 - 700.0
    assert nodes["orders"]["base"] == pytest.approx(orders0)
    k = 1379.4 / (700.0 + orders0)
    assert nodes["conversion"]["values"]["base"][periods[0]] == pytest.approx(k, abs=1e-5)
    r = dt.run(built, "base", periods)
    assert r.complete
    o1 = nodes["orders"]["values"]["base"][periods[0]]
    assert r.revenue[periods[0]] == pytest.approx((900.0 + o1) * k, rel=1e-4)
    assert r.nodes[periods[0]]["backlog"] == pytest.approx((900.0 + o1) * (1 - k), rel=1e-4)
    # the identity: ending backlog = opening backlog + orders - revenue
    assert r.nodes[periods[1]]["backlog"] == pytest.approx(
        r.nodes[periods[0]]["backlog"]  # type: ignore[operator]
        + nodes["orders"]["values"]["base"][periods[1]]
        - r.revenue[periods[1]],
        rel=1e-4,
    )


def test_backlog_is_stated_in_the_notes_where_the_industry_builds_from_it() -> None:
    from erw.agents.base import AgentContext
    from erw.agents.stage4_drivers import DriverTreeAgent
    from erw.domain.models import StageId, StageInput

    facts = company(REV) + backlog({2023: 600.0, 2024: 700.0, 2025: 900.0})

    def notes(business: dict[str, Any]) -> str:
        payload, _ = propose(facts, business)
        inp = StageInput(inherited={"history": {"facts": facts}, "business": business})
        ctx = AgentContext(run_id="", stage=StageId.FORECAST, input=inp, current_payload=payload)
        DriverTreeAgent().propose(ctx)
        return " ".join(ctx.notes)

    said = notes(INDUSTRIAL)
    assert "Order backlog 900 at FY2025 (65% of the year's revenue), book-to-bill 1.14" in said
    assert "offered as an alternative" in said
    other = notes({"industry_pack_id": "consumer_staples"})
    assert "backlog" not in other.lower() and "order book" not in other.lower()


@pytest.mark.parametrize(
    ("levels", "why"),
    [
        ({2025: 900.0}, "not a year earlier"),  # no prior year: the year's orders cannot be read
        ({2024: 200.0, 2025: 250.0}, "under the 25%"),  # short-cycle: says little about next year
    ],
)
def test_a_backlog_that_cannot_carry_the_build_is_not_offered_and_says_why(
    levels: dict[int, float], why: str
) -> None:
    from erw.agents.base import AgentContext
    from erw.agents.stage4_drivers import DriverTreeAgent
    from erw.domain.models import StageId, StageInput

    facts = company(REV) + backlog(levels)
    payload, trees = propose(facts, INDUSTRIAL)
    tree = next(p.proposed_value for p in trees if p.target_path.endswith("total_revenue"))
    assert tree["pattern"] == "growth"
    assert not any(a["pattern"] == "order_book" for a in tree["alternatives"])
    inp = StageInput(inherited={"history": {"facts": facts}, "business": INDUSTRIAL})
    ctx = AgentContext(run_id="", stage=StageId.FORECAST, input=inp, current_payload=payload)
    DriverTreeAgent().propose(ctx)
    said = " ".join(ctx.notes)
    assert "Order book not offered for Total revenue" in said and why in said


def test_another_industry_with_a_backlog_line_keeps_its_build_and_its_kpi_text() -> None:
    """Every company with contracts reports a remaining performance obligation: outside the industries
    whose guide names the order book it is a measure for reference, as before."""
    facts = company(REV) + backlog({2023: 600.0, 2024: 700.0, 2025: 900.0}, "RPO")
    plain = accept(*propose(company(REV)))
    for business in ({}, {"industry_pack_id": "consumer_staples"}):
        payload, trees = propose(facts, business)
        tree = next(p.proposed_value for p in trees if p.target_path.endswith("total_revenue"))
        assert tree["pattern"] == "growth" and "backlog" not in tree["series"]
        assert not any(a["pattern"] == "order_book" for a in tree["alternatives"])
        out = accept(payload, trees)
        assert growth(out) == pytest.approx(growth(plain))
        kpi = next(k for k in out["schedules"]["kpis"] if k["label"] == "RPO")
        assert kpi["kind"] == "other" and "shown for reference" in kpi["used"]
