"""Reasonableness check (erw.engine.sanity): each flag, and that nothing is flagged without a benchmark."""

from __future__ import annotations

from typing import Any

from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.engine import benchmarks as bm
from erw.engine import sanity
from erw.engine.benchmarks import BenchmarkRange

PERIODS = ["FY2025A", "FY2026E", "FY2027E", "FY2028E"]


def rate(by_year: dict[str, float]) -> dict[str, Any]:
    vals = list(by_year.values())
    return {
        "by_year": by_year,
        "last": vals[-1],
        "avg3": sum(vals[-3:]) / 3,
        "min": min(vals),
        "max": max(vals),
    }


def forecast(**over: Any) -> dict[str, Any]:
    """A small general-template forecast: revenue 1,000 growing 8%, 60% gross, 20% operating margin."""
    rev = [1000.0, 1080.0, 1166.4, 1259.7]
    inc = {
        "revenue": rev,
        "gross_profit": [r * 0.60 for r in rev],
        "operating_income": [r * 0.20 for r in rev],
        "net_income": [r * 0.15 for r in rev],
        "rd": [r * 0.12 for r in rev],
        "sbc": [r * 0.05 for r in rev],
        "eps_diluted": [1.50, 1.62, 1.75, 1.89],
    }
    cf = {"capex": [-r * 0.04 for r in rev], "cash_from_operations": [r * 0.22 for r in rev]}
    inc.update(over.pop("income", {}))
    cf.update(over.pop("cash", {}))
    rates = {
        "revenue_growth": rate({"FY2022": 0.07, "FY2023": 0.09, "FY2024": 0.08, "FY2025": 0.08}),
        "gross_margin": rate(
            {"FY2021": 0.59, "FY2022": 0.60, "FY2023": 0.61, "FY2024": 0.60, "FY2025": 0.60}
        ),
        "ebit_margin": rate({"FY2021": 0.19, "FY2022": 0.20, "FY2023": 0.21, "FY2024": 0.20, "FY2025": 0.20}),
        "capex_pct": rate({"FY2021": 0.035, "FY2022": 0.04, "FY2023": 0.045, "FY2024": 0.04, "FY2025": 0.04}),
        "rd_pct": rate({"FY2021": 0.11, "FY2022": 0.12, "FY2023": 0.13, "FY2024": 0.12, "FY2025": 0.12}),
        "sbc_pct": rate({"FY2021": 0.045, "FY2022": 0.05, "FY2023": 0.055, "FY2024": 0.05, "FY2025": 0.05}),
        "tax_rate": rate({"FY2021": 0.20, "FY2022": 0.21, "FY2023": 0.22, "FY2024": 0.21, "FY2025": 0.21}),
    }
    rates.update(over.pop("rates", {}))
    out = {
        "assumptions": [
            {"driver": "tax_rate", "case": "base", "values": dict.fromkeys(PERIODS[1:], 0.21)},
            {"driver": "debt_issuance", "case": "base", "values": dict.fromkeys(PERIODS[1:], 500.0)},
        ],
        "schedules": {"base": {"periods": PERIODS[1:]}, "base_rates": rates},
        "statements": {
            "base": {"periods": PERIODS, "income_statement": inc, "cash_flow": cf, "model": "linked-v1"}
        },
    }
    out.update(over)
    return out


def bench(measure: str, low: float, high: float, **kw: Any) -> BenchmarkRange:
    return BenchmarkRange(
        measure=measure,
        low=low,
        median=(low + high) / 2,
        high=high,
        n=12,
        basis="10th-90th percentile",
        source="SEC XBRL frames, SIC 7372",
        **kw,
    )


def ids(result: sanity.Result) -> set[str]:
    return {f.id for f in result.flags}


# ------------------------------------------------------------------------------------ measures
def test_measures_come_from_the_statements():
    m = sanity.measures(forecast())
    assert round(m["revenue_growth"]["FY2026E"], 4) == 0.08
    assert "FY2025A" not in m["revenue_growth"]  # no growth for the base year without a prior year
    assert round(m["operating_margin"]["FY2027E"], 4) == 0.20
    assert round(m["capex_pct_revenue"]["FY2026E"], 4) == 0.04  # capex is stored negative
    assert "sm_pct_revenue" not in m  # the general template has no S&M line: absent, not zero


# ------------------------------------------------------------------------------------ history
def test_forecast_inside_its_history_raises_nothing():
    r = sanity.review(forecast())
    assert not [f for f in r.flags if f.group == sanity.HISTORY]


def test_margin_above_the_companys_own_range_is_flagged_with_number_benchmark_and_source():
    f = forecast(income={"operating_income": [200.0, 250.0, 330.0, 400.0]})
    flag = sanity.review(f).flag("history.operating_margin")
    assert flag is not None and flag.stage == 4 and flag.direction == "above"
    assert flag.period == "FY2028E"  # the year furthest outside the range
    assert "31.8%" in flag.text and "19.0% to 21.0%" in flag.benchmark
    assert "Stage 3" in flag.source and flag.where


def test_growth_fading_towards_the_long_run_rate_is_not_below_history():
    rev = [1000.0, 1070.0, 1123.5, 1157.2]  # 7%, 5%, 3%
    f = forecast(
        income={
            "revenue": rev,
            "gross_profit": [r * 0.6 for r in rev],
            "operating_income": [r * 0.2 for r in rev],
            "net_income": [r * 0.15 for r in rev],
            "rd": [r * 0.12 for r in rev],
            "sbc": [r * 0.05 for r in rev],
        },
        cash={"capex": [-r * 0.04 for r in rev]},
    )
    assert "history.revenue_growth" not in ids(sanity.review(f))


def test_growth_below_zero_is_below_history():
    rev = [1000.0, 950.0, 900.0, 860.0]
    f = forecast(income={"revenue": rev})
    flag = sanity.review(f).flag("history.revenue_growth")
    assert flag is not None and flag.direction == "below"


def test_first_year_far_from_the_trend_is_flagged_even_inside_the_range():
    # margin has risen two points a year for five years; the forecast drops back to the start of the range
    rates = {
        "ebit_margin": rate({"FY2021": 0.10, "FY2022": 0.12, "FY2023": 0.14, "FY2024": 0.16, "FY2025": 0.18})
    }
    f = forecast(rates=rates, income={"operating_income": [180.0, 119.0, 128.0, 139.0]})
    flag = sanity.review(f).flag("history.operating_margin")
    assert flag is not None and "standard deviations below the trend" in flag.text
    assert "20.0%" in flag.benchmark  # where the trend points


def test_too_little_history_is_reported_and_nothing_is_flagged():
    rates = {"ebit_margin": rate({"FY2024": 0.20, "FY2025": 0.20})}
    f = forecast(rates=rates, income={"operating_income": [200.0, 540.0, 580.0, 630.0]})
    r = sanity.review(f)
    assert "history.operating_margin" not in ids(r)
    miss = next(u for u in r.unavailable if u["id"] == "history.operating_margin")
    assert "2 reported years" in miss["reason"]


def test_other_drivers_are_checked_against_their_own_range_and_keep_the_tables_reason():
    f = forecast()
    f["assumptions"][0]["values"] = dict.fromkeys(PERIODS[1:], 0.10)
    f["assumptions"][0]["outlier_justification"] = "New tax credits from FY2026."
    flag = sanity.review(f).flag("history.tax_rate")
    assert flag is not None and flag.direction == "below" and flag.justified
    assert "history.debt_issuance" not in ids(sanity.review(f))  # dollar amounts have no ratio history


# ------------------------------------------------------------------------------------ industry
def test_measure_outside_the_industry_range_is_flagged():
    r = sanity.review(forecast(), benchmarks={"operating_margin": bench("operating_margin", 0.02, 0.15)})
    flag = r.flag("industry.operating_margin")
    assert (
        flag is not None and "2.0% to 15.0%" in flag.benchmark and flag.source == "SEC XBRL frames, SIC 7372"
    )
    row = next(x for x in r.rows if x.key == "operating_margin")
    assert row.industry is not None and flag.id in row.flag_ids


def test_unavailable_industry_benchmark_flags_nothing_and_says_why():
    b = {m: bm.unavailable(m, "SEC frames API answered HTTP 403", "SEC XBRL frames") for m in bm.MEASURES}
    r = sanity.review(forecast(), benchmarks=b)
    assert not [f for f in r.flags if f.group == sanity.INDUSTRY]
    miss = next(u for u in r.unavailable if u["id"] == "industry.gross_margin")
    assert "HTTP 403" in miss["reason"] and miss["source"] == "SEC XBRL frames"


def test_no_benchmarks_loaded_is_reported_per_measure():
    r = sanity.review(forecast())
    assert any(
        u["id"] == "industry.revenue_growth" and "no industry or peer benchmark" in u["reason"]
        for u in r.unavailable
    )
    # a measure the forecast has no line for is excluded with the reason, not reported as missing data
    assert any(e["label"] == "Sales & marketing % of revenue" for e in r.excluded)


def test_peer_range_needs_three_companies():
    assert not bm.from_values("gross_margin", [0.5, 0.6], source="peers").ok
    got = bm.from_values("gross_margin", [0.5, None, 0.6, 0.7], source="peers")
    assert got.ok and (got.low, got.median, got.high, got.n) == (0.5, 0.6, 0.7, 3)


# ------------------------------------------------------------------------------------ Street
def srow(broker: str, metric: str, year: int, value: float, basis: str = "", **kw: Any) -> dict[str, Any]:
    unit = "pct" if "margin" in metric else ("usd" if metric == "eps" else "usd_m")
    return {
        "broker": broker,
        "source_kind": "broker",
        "metric": metric,
        "period": f"FY{year}",
        "value": value,
        "unit": unit,
        "basis": basis,
        "report_date": "2026-10-01",
        **kw,
    }


def test_eps_far_from_the_street_on_the_same_basis_is_flagged():
    rows = [
        srow("UBS", "eps", 2026, 2.10, "gaap"),
        srow("DB", "eps", 2026, 2.20, "gaap"),
        srow("UBS", "eps", 2026, 3.00, "non_gaap"),
    ]
    r = sanity.review(forecast(), street_rows=rows)
    flag = r.flag("street.eps_gaap.2026")
    assert flag is not None and flag.direction == "below"
    assert (
        "$1.62" in flag.text
        and "$2.15" in flag.benchmark
        and "UBS" in flag.benchmark
        and "GAAP" in flag.benchmark
    )


def test_non_gaap_street_eps_is_never_compared_with_gaap_eps():
    rows = [srow("UBS", "eps", 2026, 3.00, "non_gaap"), srow("DB", "eps", 2026, 3.10, "non_gaap")]
    r = sanity.review(forecast(), street_rows=rows)
    assert "street.eps_gaap.2026" not in ids(r)
    miss = next(u for u in r.unavailable if u["id"] == "street.eps_gaap.2026")
    assert "no Street estimate for FY2026 on a GAAP basis" in miss["reason"]


def test_estimate_inside_the_brokers_range_is_not_flagged_and_revenue_within_five_percent_neither():
    rows = [srow(b, "revenue", 2026, v) for b, v in (("A", 1000.0), ("B", 1150.0), ("C", 1300.0))]
    rows += [srow("A", "revenue", 2027, 1200.0)]
    r = sanity.review(forecast(), street_rows=rows)
    assert not [f for f in r.flags if f.group == sanity.STREET]  # 1,080 is 6% below the median but in range


def test_street_not_loaded_is_reported_not_guessed():
    r = sanity.review(forecast(), street_rows=None)
    assert not [f for f in r.flags if f.group == sanity.STREET]
    assert any(u["id"] == "street.revenue.2026" and "not loaded" in u["reason"] for u in r.unavailable)


# ------------------------------------------------------------------ against the company's own guidance
def guide(metric: str, year: int, low: float, high: float, basis: str = "", **kw: Any) -> dict[str, Any]:
    unit = "pct" if "margin" in metric else ("usd" if metric == "eps" else "usd_m")
    return {
        "metric": metric,
        "basis": basis,
        "period": f"FY{year}",
        "value": (low + high) / 2,
        "low": low,
        "high": high,
        "unit": unit,
        "report_date": "2026-01-28",
        "doc_title": "Earnings release filed 2026-01-28",
        **kw,
    }


def test_a_base_case_outside_the_companys_own_guidance_range_is_flagged():
    fc = forecast(
        guidance_track=[guide("revenue", 2026, 1100.0, 1120.0), guide("eps", 2026, 1.30, 1.40, "gaap")]
    )
    r = sanity.review(fc)
    rev = r.flag("guidance.revenue.2026")
    assert rev is not None and rev.direction == "below" and rev.group == sanity.GUIDANCE
    assert "$1,080M" in rev.text and "$1,100M to $1,120M" in rev.benchmark
    assert "Earnings release filed 2026-01-28" in rev.benchmark and (rev.low, rev.high) == (1100.0, 1120.0)
    eps = r.flag("guidance.eps_gaap.2026")
    assert eps is not None and eps.direction == "above" and "GAAP" in eps.benchmark
    assert sanity.GROUPS[rev.group] == "Against the company's own guidance"


def test_a_base_case_inside_the_range_or_an_unguided_line_raises_nothing():
    inside = forecast(guidance_track=[guide("revenue", 2026, 1070.0, 1090.0)])
    assert not [f for f in sanity.review(inside).flags if f.group == sanity.GUIDANCE]
    assert not [f for f in sanity.review(forecast()).flags if f.group == sanity.GUIDANCE]
    # non-GAAP EPS guidance is never set against the GAAP line, nor guidance without a basis against either
    other = forecast(guidance_track=[guide("eps", 2026, 3.0, 3.1, "non_gaap"), guide("eps", 2026, 3.0, 3.1)])
    assert not [f for f in sanity.review(other).flags if f.group == sanity.GUIDANCE]


def test_the_latest_guidance_is_the_one_checked_and_a_point_gets_some_room():
    old = guide("revenue", 2026, 1200.0, 1220.0, report_date="2025-10-28")
    new = guide("revenue", 2026, 1070.0, 1090.0)
    assert not [
        f for f in sanity.review(forecast(guidance_track=[old, new])).flags if f.group == sanity.GUIDANCE
    ]
    point = guide("revenue", 2026, 1090.0, 1090.0)  # 1,080 is within 2% of a single guided figure
    assert not [
        f for f in sanity.review(forecast(guidance_track=[point])).flags if f.group == sanity.GUIDANCE
    ]
    far = guide("revenue", 2026, 1200.0, 1200.0)
    assert sanity.review(forecast(guidance_track=[far])).flag("guidance.revenue.2026") is not None


# ------------------------------------------------------------------------------------ valuation
def valuation(**over: Any) -> dict[str, Any]:
    v: dict[str, Any] = {
        "inputs": {
            "terminal_growth": {"value": 0.025, "source": "analyst"},
            "risk_free": {"value": 0.045, "source": "10-year Treasury, FRED DGS10"},
            "erp": {"value": 0.05, "source": "Damodaran"},
            "beta": {"value": 1.1, "source": "regression"},
            "method": {},
        },
        "wacc_build": {"cost_of_equity": 0.10, "wacc": 0.09},
        "results": {"upside": 0.20},
        "tv_share": 0.62,
        "price_target": {
            "method": "pe",
            "label": "P/E",
            "multiple": 20.0,
            "current_multiple": 18.0,
            "upside": 0.20,
        },
        "comps": {
            "stats": {"pe": {"column": "pe_ntm", "basis": "forward", "n": 4}},
            "rows": [
                {"ticker": t, "pe_ntm": x} for t, x in (("A", 15.0), ("B", 19.0), ("C", 24.0), ("D", 28.0))
            ],
            "source": "terminal export 2026-10-01",
        },
    }
    for k, val in over.items():
        if isinstance(val, dict) and isinstance(v.get(k), dict):
            v[k] = {**v[k], **val}
        else:
            v[k] = val
    return v


PEERS = [
    {"ticker": "AAA", "operating_margin": 0.18, "revenue_growth": 0.05},
    {"ticker": "BBB", "operating_margin": 0.22, "revenue_growth": 0.08},
    {"ticker": "CCC", "operating_margin": 0.35, "revenue_growth": 0.40},  # not mature
]


def test_a_sensible_valuation_raises_no_valuation_flag():
    r = sanity.review(forecast(), valuation(), peers=PEERS, rating="Buy", expected_rating="Buy")
    assert not [f for f in r.flags if f.group == sanity.VALUATION]


def test_terminal_growth_above_the_risk_free_rate_and_gdp():
    v = valuation(inputs={"terminal_growth": {"value": 0.05}})
    flag = sanity.review(forecast(), v).flag("valuation.terminal_growth")
    assert flag is not None and flag.stage == 5
    assert "4.5%" in flag.benchmark and "FRED DGS10" in flag.source and "nominal GDP" in flag.benchmark
    v = valuation(inputs={"terminal_growth": {"value": 0.042}})  # above GDP only
    assert sanity.review(forecast(), v).flag("valuation.terminal_growth") is not None


def test_terminal_value_share_above_three_quarters():
    flag = sanity.review(forecast(), valuation(tv_share=0.83)).flag("valuation.tv_share")
    assert flag is not None and "83.0%" in flag.text
    # where the method choice has no DCF, the check does not apply (and says so)
    v = valuation(tv_share=0.83, inputs={"method": {"excluded": [{"method": "dcf", "reason": "bank"}]}})
    r = sanity.review(forecast(), v)
    if r.flag("valuation.tv_share") is None:
        assert any(e["label"] == "Terminal value share of EV" for e in r.excluded)


def test_terminal_margin_above_the_best_mature_peer():
    f = forecast(income={"operating_income": [200.0, 220.0, 260.0, 380.0]})
    flag = sanity.review(f, valuation(), peers=PEERS).flag("valuation.terminal_margin")
    assert flag is not None and "22.0%" in flag.benchmark and "BBB" in flag.benchmark  # CCC grows 40%
    r = sanity.review(f, valuation(), peers=PEERS[:2])
    assert r.flag("valuation.terminal_margin") is None
    assert any(
        u["id"] == "valuation.terminal_margin" and "only 2 peers" in u["reason"] for u in r.unavailable
    )


def test_cost_of_equity_outside_the_band_for_its_beta():
    v = valuation(wacc_build={"cost_of_equity": 0.16, "wacc": 0.12})
    flag = sanity.review(forecast(), v).flag("valuation.cost_of_equity")
    assert flag is not None and flag.direction == "above"
    assert "8.3% to 12.2%" in flag.benchmark  # 4.5% + 1.1 x (3.5% to 7%)
    assert sanity.review(forecast(), valuation()).flag("valuation.cost_of_equity") is None


def test_beta_and_wacc_bands():
    v = valuation(inputs={"beta": {"value": 2.6}}, wacc_build={"cost_of_equity": 0.175, "wacc": 0.05})
    r = sanity.review(forecast(), v)
    assert r.flag("valuation.beta") is not None
    assert r.flag("valuation.wacc") is not None and "risk-free" in r.flag("valuation.wacc").text
    v = valuation(wacc_build={"cost_of_equity": 0.10, "wacc": 0.11})
    assert "above the cost of equity" in sanity.review(forecast(), v).flag("valuation.wacc").text


def test_target_multiple_beyond_peers_and_today_is_multiple_expansion():
    v = valuation(price_target={"multiple": 32.0})
    flag = sanity.review(forecast(), v).flag("valuation.multiple_expansion")
    assert flag is not None and "32.0x" in flag.text and "15.0x to 28.0x" in flag.benchmark
    assert "terminal export" in flag.source
    assert sanity.review(forecast(), valuation()).flag("valuation.multiple_expansion") is None  # 20x: inside
    # a history band that the multiple is inside means it is not beyond both ranges
    v["multiple_bands"] = {"pe": {"values": [18 + i for i in range(20)], "source": "terminal"}}
    assert sanity.review(forecast(), v).flag("valuation.multiple_expansion") is None


def test_multiple_with_no_peers_or_history_is_reported_unavailable():
    v = valuation(price_target={"multiple": 60.0}, comps={"rows": []})
    r = sanity.review(forecast(), v)
    assert r.flag("valuation.multiple_expansion") is None
    assert any(u["id"] == "valuation.multiple_expansion" for u in r.unavailable)


def test_rating_that_does_not_match_the_implied_return():
    r = sanity.review(
        forecast(), valuation(), rating="Sell", expected_rating="Buy", rating_rule="Buy from +15%"
    )
    flag = r.flag("valuation.rating")
    assert flag is not None and "+20%" in flag.text and "'Sell'" in flag.text
    r = sanity.review(forecast(), valuation(), rating="Overweight", expected_rating="Buy")
    assert r.flag("valuation.rating") is None  # the same rating in another house's words
    r = sanity.review(forecast(), valuation())
    assert r.flag("valuation.rating") is None and any("no rating set" in e["why"] for e in r.excluded)


def test_uncalculated_valuation_is_said():
    v = {"inputs": valuation()["inputs"]}
    r = sanity.review(forecast(), v)
    assert any(u["id"] == "valuation.results" for u in r.unavailable)


# ------------------------------------------------------------------------------------ templates
def test_bank_rules_from_the_library():
    from erw.ingest import industry_library

    f = forecast(rates={"rotce": rate({"FY2022": 0.12, "FY2023": 0.14, "FY2024": 0.13, "FY2025": 0.15})})
    f["statements"]["base"]["ratios"] = {
        "cet1_ratio": [0.085, 0.074, 0.066, 0.061],
        "rotce": [0.15, 0.16, 0.19, 0.22],
    }
    r = sanity.review(f, rules=industry_library.reasonableness("banks"), module="Banks")
    cet1 = r.flag("template.cet1_requirement")
    assert (
        cet1 is not None and "6.1%" in cet1.text and "7.0%" in cet1.benchmark and "Basel III" in cet1.source
    )
    rotce = r.flag("template.rotce_history")
    assert rotce is not None and "12.0% to 15.0%" in rotce.benchmark and rotce.period == "FY2028E"


def test_bank_rule_without_the_capital_input_is_unavailable_not_flagged():
    from erw.ingest import industry_library

    f = forecast()
    f["statements"]["base"]["ratios"] = {
        "cet1_ratio": [None, None, None, None],
        "rotce": [0.15, 0.14, 0.14, 0.14],
    }
    r = sanity.review(f, rules=industry_library.reasonableness("banks"))
    assert r.flag("template.cet1_requirement") is None
    assert any(u["id"] == "template.cet1_requirement" for u in r.unavailable)
    assert any(u["id"] == "template.rotce_history" for u in r.unavailable)  # no ROTCE history either


def test_saas_rules_from_the_library():
    from erw.ingest import industry_library

    f = forecast(rates={"arr_nrr": rate({"FY2022": 1.18, "FY2023": 1.22, "FY2024": 1.20, "FY2025": 1.15})})
    f["statements"]["base"]["saas"] = {
        "cash": {"rule_of_40": [0.45, 0.38, 0.33, 0.30]},
        "arr": {"nrr": [1.15, 1.20, 1.26, 1.28]},
        "margins": {"sm_pct": [0.40, 0.40, 0.41, 0.42]},
    }
    rev = [1000.0, 1300.0, 1560.0, 1794.0]  # growth slows 30% -> 20% -> 15%
    f["statements"]["base"]["income_statement"]["revenue"] = rev
    r = sanity.review(f, rules=industry_library.reasonableness("software_saas"))
    assert "30" in r.flag("template.rule_of_40").text and r.flag("template.rule_of_40").unit == "pts"
    nrr = r.flag("template.nrr_peak")
    assert nrr is not None and "128.0%" in nrr.text and "peak of 122.0%" in nrr.benchmark
    sm = r.flag("template.sm_leverage")
    assert sm is not None and "no operating leverage" in sm.text
    # S&M that falls as a share of revenue gains leverage: no flag
    f["statements"]["base"]["saas"]["margins"]["sm_pct"] = [0.40, 0.38, 0.36, 0.34]
    assert (
        sanity.review(f, rules=industry_library.reasonableness("software_saas")).flag("template.sm_leverage")
        is None
    )


def test_a_company_with_no_module_rules_gets_only_the_general_checks():
    from erw.ingest import industry_library

    assert industry_library.reasonableness("retail") == [] and industry_library.reasonableness(None) == []
    r = sanity.review(forecast(), rules=[])
    assert not [f for f in r.flags if f.group == sanity.TEMPLATE]


# ------------------------------------------------------------------------------------ responses
def test_a_justification_is_stored_carried_and_turned_into_assumption_support():
    f = forecast(income={"operating_income": [200.0, 250.0, 330.0, 400.0]})
    flag = sanity.review(f).flag("history.operating_margin")
    assert flag is not None and not flag.justified
    f2 = sanity.with_note(
        f, flag.id, "Pricing on the new platform lifts margins.", flag=flag, at="2026-12-26T10:00:00"
    )
    r = sanity.review(f2)
    got = r.flag("history.operating_margin")
    assert (
        got.justified
        and got.note_at == "2026-12-26T10:00:00"
        and r.open == [x for x in r.flags if not x.justified]
    )
    sentence = sanity.support_sentence(got)
    assert sentence.startswith(
        "We assume operating margin of 31.8% in FY2028E, above the company's own range"
    )
    assert sentence.endswith("because pricing on the new platform lifts margins.")
    # an empty note removes the justification
    assert sanity.NOTES_KEY in f2 and not sanity.with_note(f2, flag.id, "  ")[sanity.NOTES_KEY]


def test_valuation_notes_live_in_the_valuation_payload():
    v = valuation(tv_share=0.83)
    flag = sanity.review(forecast(), v).flag("valuation.tv_share")
    v2 = sanity.with_note(
        v, flag.id, "Ten-year fade would lower it; the cash flows are contracted.", flag=flag
    )
    assert sanity.review(forecast(), v2).flag("valuation.tv_share").justified
    assert (
        not sanity.review(forecast(sanity_notes=v2[sanity.NOTES_KEY]), v).flag("valuation.tv_share").justified
    )


def test_flags_never_enter_the_approval_rule():
    f = forecast(income={"operating_income": [200.0, 250.0, 330.0, 400.0]})
    assert sanity.review(f).open
    spec = STAGES[StageId.FORECAST]
    plain = {"case_weights": {"base": 1.0}}
    with_flags = {**plain, sanity.NOTES_KEY: {}}
    assert spec.approval_issues(plain) == spec.approval_issues(with_flags) == []
    v = {"methods": [{"method": "dcf", "value_per_share": 10, "weight": 1.0}]}
    noted = {**v, sanity.NOTES_KEY: {"valuation.tv_share": {"note": "x"}}}
    assert (
        STAGES[StageId.VALUATION].approval_issues(v) == STAGES[StageId.VALUATION].approval_issues(noted) == []
    )


def test_no_forecast_yet_is_said():
    r = sanity.review({})
    assert not r.flags and r.unavailable[0]["id"] == "forecast"
