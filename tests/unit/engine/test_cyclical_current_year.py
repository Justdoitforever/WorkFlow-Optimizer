"""The first forecast year from reported quarters when revenue is set by a price, stable recalculation, and
debt and share counts of companies that file no total debt or no diluted count. Synthetic data."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from erw.engine import driver_tree as dt
from erw.engine.forecast import flag_outliers, recalc
from erw.engine.history import history_table
from erw.ingest import industry_library, sec_bridge, xbrl
from tests.unit.engine.test_latest import annual
from tests.unit.engine.test_latest import q3m as quarters
from tests.unit.stage4.test_driver_tree import propose
from tests.unit.stage4.test_segment_build import accept_all, three_segments

# three quarters up a quarter on last year's
SPIKE = {(2025, 1): 240.0, (2025, 2): 245.0, (2025, 3): 250.0, (2025, 4): 265.0}
SPIKE |= {(2026, 1): 300.0, (2026, 2): 306.0, (2026, 3): 313.0}


def growth(payload: dict[str, Any], case: str = "base") -> list[float]:
    rev = payload["statements"][case]["income_statement"]["revenue"]
    return [b / a - 1 for a, b in zip(rev, rev[1:], strict=False)]


@pytest.mark.parametrize("facts", [annual, three_segments])
def test_a_price_driven_year_is_a_step_not_a_trend(facts) -> None:
    rows = facts() + quarters("revenue", SPIKE)
    usual = accept_all(*propose(rows, {"industry_pack_id": "industrials"}))
    cyclical = accept_all(*propose(rows, {"industry_pack_id": "oil_gas_ep"}))
    off = copy.deepcopy(cyclical)
    off["schedules"]["current_year"]["apply"] = False
    plain = growth(recalc(off))
    g, u = growth(cyclical), growth(usual)
    assert g[0] == pytest.approx(u[0], abs=1e-4) and g[0] > 0.2  # the reported year itself is a fact
    assert g[1:] == pytest.approx(plain[1:], abs=2e-3)  # later years: the default path, on the new level
    assert u[1] > g[1] + 0.05  # every other company still fades from this year's growth
    assert growth(recalc(cyclical)) == pytest.approx(g, abs=1e-9)


def test_the_rule_is_only_for_price_set_revenue() -> None:
    assert industry_library.current_year_rule("airlines")["why"]
    for other in ("software_saas", "semis_accelerated_compute", "", None):
        assert industry_library.current_year_rule(other) == {}


def test_recalculating_keeps_the_split_between_a_stored_row_and_a_build() -> None:
    """One segment without its own build, two with: each recalculation used to move growth between them, so
    the saved statements never matched the assumptions and the stage could not be approved."""
    payload, trees = propose(three_segments() + quarters("revenue", SPIKE), {"industry_pack_id": "x"})
    segment_trees = [t for t in trees if str(t.proposed_value.get("target", "")).startswith(dt.SEG_PREFIX)]
    assert len(segment_trees) == 3
    out = accept_all(payload, segment_trees[1:])
    again = recalc(copy.deepcopy(out))
    assert again["assumptions"] == out["assumptions"]
    assert again["statements"] == out["statements"]


def test_total_growth_is_not_flagged_where_segments_drive_revenue() -> None:
    rows = [
        {"driver": "revenue_growth", "case": "base", "values": {"FY2026E": -0.4}},
        {"driver": "seg:a", "case": "base", "values": {"FY2026E": 0.02}},
    ]
    rates = {"revenue_growth": {"min": 0.02, "max": 0.05}}
    base = {"segments": [{"line_id": "a", "label": "A", "value": 10.0}], "revenue": 10.0}
    assert not flag_outliers(rows, rates, base)[0]["is_outlier"]
    assert flag_outliers(rows[:1], rates, base)[0]["is_outlier"]
    two = {**base, "segments": [*base["segments"], {"line_id": "b", "label": "B", "value": 5.0}]}
    assert flag_outliers(rows, rates, two)[0]["is_outlier"]  # a segment has no row: the total still drives


# ------------------------------------------------------------------ debt and shares as filed
def _row(val: float, start: str | None = None, end: str = "2025-12-31") -> dict[str, Any]:
    r = {"val": val, "end": end, "form": "10-K", "filed": "2026-02-18", "accn": "0000000001-26-000001"}
    return {**r, "start": start} if start else r


def _filings(unit_rows: dict[str, tuple[str, float]], **balances: float) -> dict[str, Any]:
    gaap = {k: {"units": {u: [_row(v, "2025-01-01")]}} for k, (u, v) in unit_rows.items()}
    gaap |= {k: {"units": {"USD": [_row(v)]}} for k, v in balances.items()}
    return {"cik": 1, "facts": {"us-gaap": gaap}}


def _table(cf: dict[str, Any]):
    return history_table(
        [
            {
                "line_item": f.key,
                "period": f.period,
                "value": f.value,
                "unit": f.unit,
                "status": "approved",
                "source": f"{f.form}; {f.concept}",
            }
            for f in xbrl.extract(cf)
        ]
    )


REVENUE = {"Revenues": ("USD", 1000.0)}


def test_total_debt_is_the_filed_total_or_the_sum_of_its_parts() -> None:
    parts = {"DebtCurrent": 93.0, "LongTermDebtCurrent": 62.0, xbrl.LEASED_DEBT: 342.0}
    t = _table(_filings(REVENUE, Assets=2000.0, **parts))
    assert t.stock("debt", "2025-12-31") == 93.0 + 342.0  # all short-term debt, not only the maturing part
    assert xbrl.LEASED_DEBT in t.sources["debt@2025-12-31"]  # Stage 5 then leaves finance leases out
    only_long = _table(_filings(REVENUE, LongTermDebtNoncurrent=300.0, LongTermDebtCurrent=40.0))
    assert only_long.stock("debt", "2025-12-31") == 340.0
    filed = _table(_filings(REVENUE, LongTermDebt=350.0, LongTermDebtNoncurrent=300.0))
    assert filed.stock("debt", "2025-12-31") == 350.0
    assert _table(_filings(REVENUE)).stock("debt", "2025-12-31") is None  # nothing filed: nothing made up


def test_the_bridge_reads_the_same_debt_and_does_not_subtract_leases_twice() -> None:
    cf = _filings({}, Assets=2e9, DebtCurrent=93e6, FinanceLeaseLiability=20e6, **{xbrl.LEASED_DEBT: 342e6})
    assert sec_bridge.latest_balances(cf)["debt"]["value"] == pytest.approx(435.0)
    lease = next(i for i in sec_bridge.bridge_items(cf) if i["key"] == "finance_leases")
    assert lease["include"] is False and "already includes" in lease["note"]
    plain = _filings({}, Assets=2e9, LongTermDebt=350e6, FinanceLeaseLiability=20e6)
    assert next(i for i in sec_bridge.bridge_items(plain) if i["key"] == "finance_leases")["include"] is True


def test_basic_shares_stand_in_only_when_the_filed_eps_proves_nothing_is_dilutive() -> None:
    def shares(eps: float | None, **extra: tuple[str, float]) -> list[xbrl.ReportedFact]:
        rows = REVENUE | {
            "NetIncomeLoss": ("USD", 670.0),
            "WeightedAverageNumberOfSharesOutstandingBasic": ("shares", 100.0),
            **extra,
        }
        if eps is not None:
            rows["EarningsPerShareDiluted"] = ("USD/shares", eps)
        return [f for f in xbrl.extract(_filings(rows)) if f.key == "diluted_shares"]

    (got,) = shares(6.70)
    assert got.value == 100.0 and got.concept.endswith("SharesOutstandingBasic")
    assert shares(6.40) == [] and shares(None) == []  # diluted below basic, or not filed: no count
    (own,) = shares(6.70, WeightedAverageNumberOfDilutedSharesOutstanding=("shares", 101.0))
    assert own.value == 101.0


def _count(*rows: tuple[str, str, float, str]) -> list[float]:
    """The share counts read for 2025 from (concept, unit, value, filing) rows."""
    gaap: dict[str, Any] = _filings(REVENUE)["facts"]["us-gaap"]
    for concept, unit, val, accn in rows:
        row = {"start": "2025-01-01", "end": "2025-12-31", "val": val, "form": "10-K"}
        row |= {"accn": accn, "filed": f"20{accn[-2:]}-02-20"}
        gaap.setdefault(concept, {"units": {unit: []}})["units"][unit].append(row)
    facts = xbrl.extract({"cik": 1, "facts": {"us-gaap": gaap}})
    return [f.value for f in facts if f.key == "diluted_shares"]


NET, EPS_FILED = ("NetIncomeLoss", "USD"), ("EarningsPerShareDiluted", "USD/shares")
BASIC_COUNT = ("WeightedAverageNumberOfSharesOutstandingBasic", "shares")


def test_basic_shares_stand_in_only_when_one_filing_gives_all_three_figures() -> None:
    old, new = "0000000001-26", "0000000001-27"
    whole = [(*NET, 670.0, old), (*EPS_FILED, 6.70, old), (*BASIC_COUNT, 100.0, old)]
    assert _count(*whole) == [100.0]
    # the count is in one filing, the EPS or the income that would prove it only in another
    assert _count((*NET, 670.0, new), (*EPS_FILED, 6.70, old), (*BASIC_COUNT, 100.0, old)) == []
    assert _count((*NET, 670.0, old), (*EPS_FILED, 6.70, new), (*BASIC_COUNT, 100.0, old)) == []
    # a 2-for-1 split: the later filing restates all three together, and its count is used
    split = [(*NET, 670.0, new), (*EPS_FILED, 3.35, new), (*BASIC_COUNT, 200.0, new)]
    assert _count(*whole, *split) == [200.0]
    # the later filing restates the count alone: nothing in it proves the new count
    assert _count(*whole, (*BASIC_COUNT, 200.0, new)) == []


def test_an_eps_of_a_few_cents_proves_no_share_count() -> None:
    accn = "0000000001-26"

    def count(income: float, eps: float) -> list[float]:
        return _count((*NET, income, accn), (*EPS_FILED, eps, accn), (*BASIC_COUNT, 100.0, accn))

    assert count(1.0, 0.02) == []  # half the EPS, yet within a cent of it
    assert count(2.0, 0.02) == [] and count(-2.0, -0.02) == [] and count(0.0, 0.0) == []
    assert count(10.9, 0.10) == []  # within a cent, but 9% out
    assert count(10.2, 0.10) == [100.0] and count(-50.4, -0.50) == [100.0]


# ------------------------------------------------------------------ cases and payouts
def test_cases_of_price_set_revenue_differ_in_level_not_in_trend() -> None:
    rows = three_segments() + quarters("revenue", SPIKE)
    out = accept_all(*propose(rows, {"industry_pack_id": "oil_gas_ep"}))
    up, base, down = (growth(out, c) for c in ("upside", "base", "downside"))
    assert up[1] > base[1] > down[1]
    assert up[2:] == pytest.approx(base[2:], abs=2e-3) and down[2:] == pytest.approx(base[2:], abs=2e-3)
    usual = accept_all(*propose(rows, {"industry_pack_id": "industrials"}))
    assert growth(usual, "upside")[3] > growth(usual)[3] + 0.005


def test_builds_proposed_before_the_base_year_is_accepted_follow_the_rule() -> None:
    """Run all proposes the base year and the builds in one pass, so the builds cannot read it there."""
    from erw.agents.base import AgentContext
    from erw.agents.stage4_drivers import DriverTreeAgent
    from erw.domain.models import StageId, StageInput

    facts = three_segments() + quarters("revenue", SPIKE)
    inp = StageInput(inherited={"history": {"facts": facts}, "business": {"industry_pack_id": "airlines"}})
    trees = DriverTreeAgent().propose(AgentContext(run_id="", stage=StageId.FORECAST, input=inp))
    builds = [t.proposed_value for t in trees if t.target_path.startswith("schedules.driver_trees.")]
    assert builds and all(b.get("case_step") for b in builds)


def _payer(buybacks: float, cfo: float) -> list[dict[str, Any]]:
    from tests.unit.stage4.test_driver_tree import flow

    years = (2023, 2024, 2025)
    rows = flow("dividends", dict.fromkeys(years, 75.0)) + flow("buybacks", dict.fromkeys(years, buybacks))
    return annual() + rows + flow("cfo", dict.fromkeys(years, cfo))


def _buyback(facts: list[dict[str, Any]]) -> tuple[float, str, float]:
    payload, _ = propose(facts)
    rows = {a["driver"]: a for a in payload["assumptions"] if a["case"] == "base"}
    first = lambda d: next(iter(rows[d]["values"].values()))  # noqa: E731
    return first("buyback_pct"), rows["buyback_pct"]["method"], first("dividend_pct")


def test_default_buybacks_stop_at_what_free_cash_flow_pays() -> None:
    v, method, div = _buyback(_payer(120.0, 150.0))  # net income is about 140
    # earnings would cover more, but after capex the cash is not there
    assert 0.5 < v + div < 1.0 and "free cash flow (" in method and "would have to be borrowed" in method
    v, method, div = _buyback(_payer(120.0, 300.0))  # cash flow well above earnings: the history stands
    assert v + div > 1.2 and "held at" not in method
    assert "held at" not in _buyback(_payer(20.0, 150.0))[1]
    no_capex = [f for f in _payer(120.0, 150.0) if f["line_item"] != "capex"]
    v, method, div = _buyback(no_capex)  # free cash flow not known: net income is the limit
    assert v + div == pytest.approx(1.0, abs=1e-3) and "above net income" in method
