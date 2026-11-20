"""Street consensus from synthetic broker estimates (no real reports)."""

from __future__ import annotations

from datetime import date

import pytest

from erw.domain.models import ClaimType
from erw.engine import consensus as cons

AS_OF = date(2026, 11, 20)
PERIODS = ["FY2026E", "FY2027E", "FY2028E", "FY2029E", "FY2030E"]


def row(broker, metric, period, value, unit="pct", kind="broker", date_="2026-10-01", page=3, **kw):
    return {
        "broker": broker,
        "source_kind": kind,
        "doc_id": f"{broker}-{date_}",
        "doc_title": f"{broker} note",
        "report_date": date_,
        "metric": metric,
        "period": period,
        "value": value,
        "unit": unit,
        "page": page,
        "quote": f"{broker} models {metric} {value}",
        **kw,
    }


BROKERS = [
    row("Deutsche Bank", "revenue_growth", "FY2026", 0.10, rationale="Digital Media ARR steady"),
    row("J.P. Morgan", "revenue_growth", "FY2026", 0.11, rationale="AI monetization upside"),
    row("UBS", "revenue_growth", "FY2026", 0.09),
    row("Wells Fargo", "revenue_growth", "FY2026", 0.105),
]


def test_median_range_count_and_claim_type():
    c = cons.consensus("growth_y1", BROKERS, PERIODS, 4, AS_OF)
    assert c.kind == "consensus" and c.claim_type == ClaimType.CONSENSUS
    assert c.period == "FY2026"
    assert c.n == 4
    assert c.median == pytest.approx(0.1025)
    assert (c.low, c.high) == (0.09, 0.11)
    assert len(c.evidence()) == 4 and all(e.page == "3" for e in c.evidence())


def test_latest_report_per_broker_wins_and_age_is_tracked():
    old = row("UBS", "revenue_growth", "FY2026", 0.05, date_="2026-03-01")
    c = cons.consensus("growth_y1", [*BROKERS, old], PERIODS, 4, AS_OF)
    assert c.n == 4 and 0.05 not in c.values
    stale = cons.consensus("growth_y1", [old], PERIODS, 4, AS_OF)
    assert stale.estimates[0].stale and stale.oldest_days == 264


def test_growth_derived_from_revenue_levels():
    rows = [
        row("UBS", "revenue", "FY2026", 26_400, unit="usd_m"),
        row("UBS", "revenue", "FY2025", 24_000, unit="usd_m"),
        row("DB", "revenue", "FY2026", 26_000, unit="usd_m"),  # no prior year: uses reported base revenue
    ]
    c = cons.consensus("growth_y1", rows, PERIODS, 4, AS_OF, base_revenue=23_769)
    vals = {e.broker: e.value for e in c.estimates}
    assert vals["UBS"] == pytest.approx(0.10)
    assert vals["DB"] == pytest.approx(26_000 / 23_769 - 1)
    assert all(e.derived for e in c.estimates)


def test_capex_and_opex_derived():
    rows = [
        row("JPM", "revenue", "FY2026", 25_000, unit="usd_m"),
        row("JPM", "capex", "FY2026", -250, unit="usd_m"),
        row("JPM", "gross_margin", "FY2026", 0.89),
        row("JPM", "operating_margin", "FY2026", 0.46),
    ]
    assert cons.consensus("capex_pct", rows, PERIODS, 4, AS_OF).median == pytest.approx(0.01)
    assert cons.consensus("opex_pct", rows, PERIODS, 4, AS_OF).median == pytest.approx(0.43)
    assert cons.consensus("ebit_margin", rows, PERIODS, 4, AS_OF).median == pytest.approx(0.46)


def test_percent_points_tolerated():
    c = cons.consensus("gross_margin", [row("UBS", "gross_margin", "FY26", 89.0)], PERIODS, 4, AS_OF)
    assert c.median == pytest.approx(0.89)


def test_final_year_uses_furthest_street_year():
    rows = [row("UBS", "revenue_growth", "FY2028", 0.08), row("UBS", "revenue_growth", "FY2026", 0.1)]
    c = cons.consensus("growth_final", rows, PERIODS, 4, AS_OF)
    assert c.period == "FY2028" and c.median == pytest.approx(0.08)


def test_guidance_only_is_labelled_guidance_not_consensus():
    g = [row("Company guidance", "revenue_growth", "FY2026", 0.095, kind="guidance")]
    c = cons.consensus("growth_y1", g, PERIODS, 4, AS_OF)
    assert c.kind == "guidance" and c.claim_type == ClaimType.GUIDANCE
    assert cons.headline(c).startswith("Guide")
    assert "not consensus" in cons.why(c)
    # with brokers present, guidance is context next to the consensus
    both = cons.consensus("growth_y1", [*BROKERS, *g], PERIODS, 4, AS_OF)
    assert both.kind == "consensus" and both.n == 4 and len(both.guidance) == 1
    assert "Company guidance 9.5%" in cons.why(both)


def test_aggregator_is_last_resort_with_range():
    agg = [
        row(
            "Yahoo Finance (unofficial)",
            "revenue_growth",
            "FY2026",
            0.119,
            kind="aggregator",
            low=0.116,
            high=0.124,
            n_analysts=35,
            page=None,
        )
    ]
    c = cons.consensus("growth_y1", agg, PERIODS, 4, AS_OF)
    assert c.kind == "aggregator" and c.n == 35 and c.low == 0.116 and c.high == 0.124
    assert cons.consensus("growth_y1", [*agg, *BROKERS], PERIODS, 4, AS_OF).kind == "consensus"


def test_none_when_no_data_and_unknown_keys():
    c = cons.consensus("gross_margin", [], PERIODS, 4, AS_OF)
    assert c.kind == "none" and cons.headline(c) == "Street -"
    assert "upload broker reports" in cons.why(c).lower()
    assert cons.consensus("weight_base", BROKERS, PERIODS, 4, AS_OF).kind == "none"
    assert cons.consensus("growth_y1", BROKERS, [], 4, AS_OF).kind == "none"


def test_why_names_brokers_and_their_reasons():
    text = cons.why(cons.consensus("growth_y1", BROKERS, PERIODS, 4, AS_OF))
    assert "Street at 10.2% for FY2026" in text
    assert "DB 10.0%" in text and "JPM 11.0%" in text
    assert "AI monetization upside" in text


def test_stage5_keys_period_free_and_formatting():
    rows = [
        row("UBS", "wacc", "", 0.095),
        row("JPM", "wacc", "", 0.10),
        row("UBS", "exit_multiple", "", 22.0, unit="x"),
        row("JPM", "terminal_growth", "", 0.03),
    ]
    w = cons.consensus("wacc", rows, None, 5, AS_OF)
    assert w.median == pytest.approx(0.0975)
    x = cons.consensus("exit_multiple", rows, None, 5, AS_OF)
    assert cons.headline(x, 1.0, "x") == "Street 22.0x"
    assert cons.fmt(0.03) == "3.0%" and cons.fmt(1.15, 1.0, "") == "1.15"


def test_differs_uses_threshold_in_display_units():
    c = cons.consensus("growth_y1", BROKERS, PERIODS, 4, AS_OF)  # median 10.25%
    assert not cons.differs(c, 11.5)
    assert cons.differs(c, 14.0)
    assert cons.gap(c, 14.0) == pytest.approx(3.75)
    assert not cons.differs(c, None)


def test_price_targets_summary_and_position():
    views = [
        {"broker": "UBS", "report_date": "2026-09-15", "price_target": 300, "rating": "Neutral"},
        {"broker": "UBS", "report_date": "2026-06-01", "price_target": 400, "rating": "Buy"},
        {"broker": "JPM", "report_date": "2026-09-12", "price_target": 340, "rating": "Overweight"},
        {"broker": "WF", "report_date": "2026-09-12", "price_target": 260, "rating": "Equal Weight"},
    ]
    s = cons.targets(views, AS_OF).summary()
    assert s["n"] == 3 and s["median"] == 300 and (s["low"], s["high"]) == (260, 340)
    assert s["ratings"] == {"Neutral": 1, "Overweight": 1, "Equal Weight": 1}
    assert cons.position(250, 260, 340) == "below every broker target"
    assert cons.position(300, 260, 340) == "inside the brokers' range"


def test_fy_year_parsing():
    assert cons.fy_year("FY2027E") == 2027
    assert cons.fy_year("FY27") == 2027
    assert cons.fy_year("Q1FY27") is None
    assert cons.fy_year("") is None


def test_margins_derived_from_dollar_lines():
    rows = [
        row("WF", "revenue", "FY2026", 25_000, unit="usd_m"),
        row("WF", "gross_profit", "FY2026", 22_250, unit="usd_m"),
        row("WF", "operating_income", "FY2026", 11_500, unit="usd_m"),
        row("WF", "revenue", "Q4 FY2026", 6_800, unit="usd_m"),  # quarters never mix into fiscal years
    ]
    assert cons.consensus("gross_margin", rows, PERIODS, 4, AS_OF).median == pytest.approx(0.89)
    assert cons.consensus("ebit_margin", rows, PERIODS, 4, AS_OF).median == pytest.approx(0.46)
    assert cons.consensus("opex_pct", rows, PERIODS, 4, AS_OF).median == pytest.approx(0.43)


def test_stage5_rates_from_broker_views():
    views = [
        {
            "broker": "UBS",
            "report_date": "2026-09-15",
            "wacc": 0.095,
            "terminal_growth": 0.03,
            "page": 4,
            "valuation_method": "DCF, 9.5% WACC, 3% TG",
        },
        {
            "broker": "JPM",
            "report_date": "2026-09-16",
            "exit_multiple": 24.0,
            "valuation_method": "24x EV/FCF",
        },
        {"broker": "Yahoo", "source_kind": "aggregator", "wacc": 0.2},
    ]
    rows = cons.rows_from_views(views)
    assert cons.consensus("wacc", rows, None, 5, AS_OF).median == pytest.approx(0.095)
    x = cons.consensus("exit_multiple", rows, None, 5, AS_OF)
    assert x.median == 24.0 and x.estimates[0].quote == "24x EV/FCF"


def test_single_broker_wording():
    c = cons.consensus("growth_y1", BROKERS[:1], PERIODS, 4, AS_OF)
    assert "(one broker only: DB 10.0%)" in cons.why(c)


def test_stage5_rows_cite_each_inputs_own_page():
    view = {
        "broker": "Deutsche Bank",
        "report_date": "2026-09-11",
        "page": 1,
        "wacc": 0.12,
        "wacc_page": 3,
        "terminal_growth": 0.02,
        "valuation_method_page": 3,
        "valuation_method": "DCF",
        "field_quotes": {"wacc": "Our DCF is based on a WACC of 12%"},
    }
    rows = {r["metric"]: r for r in cons.rows_from_views([view])}
    assert rows["wacc"]["page"] == 3 and rows["wacc"]["quote"].startswith("Our DCF")
    assert rows["terminal_growth"]["page"] == 3 and rows["terminal_growth"]["quote"] == "DCF"
    assert cons.rows_from_views([{**view, "wacc_page": None, "valuation_method_page": None}])[0]["page"] == 1
