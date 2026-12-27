"""Fixes from the first full real-company run: driver units, case order, trailing comps, broker multiples,
a first year that is almost over in the reverse DCF, a 10-Q balance sheet in the bridge, the price target
reaching the scorecard and the report exhibits."""

from __future__ import annotations

import copy
from datetime import date, timedelta

import pytest

from erw.engine import comps as cp
from erw.engine import methods as mt
from erw.engine import scenarios as sc
from erw.engine import valuation as v
from erw.ingest import peer_fundamentals as pf
from erw.ingest import sec_bridge as sb
from erw.services import scorecard
from tests.unit.stage5.test_valuation_engine import INPUTS, forecast


# ------------------------------------------------------------------ scenario drivers carry their own unit
def test_a_dollar_driver_is_not_printed_as_a_percent():
    fcst = {
        "schedules": {"base": {}},
        "assumptions": [
            {"case": "base", "driver": "buyback_price", "values": {"FY1": 245.0}},
            {"case": "upside", "driver": "buyback_price", "values": {"FY1": 501.0}},
            {"case": "base", "driver": "debt_issuance", "values": {"FY1": 1000.0}},
            {"case": "upside", "driver": "debt_issuance", "values": {"FY1": 1500.0}},
            {"case": "base", "driver": "ebit_margin", "values": {"FY1": 0.30}},
            {"case": "upside", "driver": "ebit_margin", "values": {"FY1": 0.33}},
            {"case": "base", "driver": "dso", "values": {"FY1": 40.0}},
            {"case": "upside", "driver": "dso", "values": {"FY1": 36.0}},
        ],
    }
    d = {x["key"]: x for x in sc.named_drivers(fcst, "upside")}
    assert d["buyback_price"]["unit"] == "usd" and d["debt_issuance"]["unit"] == "usd_m"
    assert sc.fmt_driver(d["buyback_price"]) == "Buyback price $501.00 (+104% vs base)"
    assert "$1,500M (+50% vs base)" in sc.fmt_driver(d["debt_issuance"])
    assert "33.0% (+3.0pp vs base)" in sc.fmt_driver(d["ebit_margin"])
    assert "36 (-4 days vs base)" in sc.fmt_driver(d["dso"])
    assert "%" not in sc.fmt_driver(d["buyback_price"]).split("(")[1].replace("% vs base", "")


# ------------------------------------------------------------------ bull >= base >= bear
def test_case_order_check_fails_when_bull_is_below_base():
    result = {
        "cases": {"upside": {"blended": 334.41}, "base": {"blended": 368.07}, "downside": {"blended": 300.0}}
    }
    ok, detail = v.case_order(result, {})
    assert ok is False and "out of order" in detail and "bull 334.41" in detail
    pt = {"cases": {"upside": {"target": 400.0}, "base": {"target": 368.0}, "downside": {"target": 300.0}}}
    assert v.case_order(result, pt)[0] is True  # the price-target cases are what is compared when set
    assert v.case_order({"cases": {"base": {"blended": 10.0}}}, {}) is None
    out = v.compute(forecast(), copy.deepcopy(INPUTS))
    assert any(c["name"] == "Bull case above base, base above bear" for c in out["checks"])


# ------------------------------------------------------------------ trailing multiples fill the comps table
PEER = {"ticker": "AAA", "eps": 5.0, "shares": 100.0, "equity": 2000.0, "net_debt": 500.0, "ebitda": 700.0}


def test_trailing_multiples_from_price_and_filings():
    row = pf.with_trailing_multiples({**PEER, "revenue": 3500.0}, 100.0, "2026-11-20", "Yahoo")
    assert row["pe_ttm"] == pytest.approx(20.0) and row["market_cap"] == pytest.approx(10000.0)
    assert row["ev"] == pytest.approx(10500.0) and row["ev_ebitda_ttm"] == pytest.approx(15.0)
    assert row["ev_sales_ttm"] == pytest.approx(3.0) and row["p_b_ttm"] == pytest.approx(5.0)
    none = pf.with_trailing_multiples(PEER, None)
    assert none["priced"] is False and "pe_ttm" not in none
    loss = pf.with_trailing_multiples({**PEER, "eps": -1.0, "ebitda": -5.0}, 100.0)
    assert "pe_ttm" not in loss and "ev_ebitda_ttm" not in loss  # no multiple on a loss


def test_comps_use_trailing_only_when_nobody_has_a_forward_multiple():
    peers = [
        {"ticker": t, "pe_ttm": pe, "ev_ebitda_ttm": ev, "source": "SEC 10-K"}
        for t, pe, ev in (("AAA", 20.0, 12.0), ("BBB", 30.0, 15.0), ("CCC", 25.0, 9.0))
    ]
    c = cp.build(None, peers, forecast(), "XXX", ["AAA", "BBB", "CCC"])
    assert c["stats"]["pe"]["median"] == 25.0 and c["stats"]["pe"]["basis"] == "trailing"
    assert "pe_ntm" in c["rows"][0]["trailing_cols"] and "trailing" in c["trailing_note"]
    # one forward P/E from a terminal: the column is forward only, trailing values are not mixed in
    term = {"source": "Bloomberg", "as_of": "2026-11-20", "peers": [{"ticker": "AAA", "pe_ntm": 18.0}]}
    c2 = cp.build(term, peers, forecast(), "XXX", ["AAA", "BBB", "CCC"])
    assert c2["stats"]["pe"]["n"] == 1 and c2["stats"]["pe"]["basis"] == "forward"
    assert c2["stats"]["ev_ebitda"]["basis"] == "trailing"


def retail(target):
    fcst = forecast()
    choice = mt.choose(mt.facts_from({"business_map": {"industry_sic": "5331 Retail"}}, fcst)).as_dict()
    out = v.compute(fcst, {**INPUTS, "method": choice, "target": {"multiple": 20.0, **target}})
    return {c["method"]: c for c in out["price_target"]["cross_checks"]}


def test_a_trailing_peer_median_is_shown_but_not_applied_to_a_forward_metric():
    med = {"ev_ebitda": {"median": 12.0, "n": 5, "basis": "trailing"}}
    row = retail({"peer_medians": med})["ev_ebitda"]
    assert row.get("value") is None and "trailing" in row["note"]


# ------------------------------------------------------------------ brokers' own target multiples
VIEWS = [
    {"broker": "UBS", "valuation_method": "7x CY27E EV/FCF", "report_date": "2026-09-12"},
    {"broker": "Wells Fargo", "valuation_method": "Our PT is based on 8x EV/FCF on FY27 estimates"},
    {"broker": "MS", "valuation_method": "22x CY27 P/E"},
    {"broker": "No multiple", "valuation_method": "DCF with a 9% WACC"},
    {"broker": "Consensus", "source_kind": "aggregator", "valuation_method": "30x P/E"},
    {"broker": "Peer note", "peer": "ORCL", "valuation_method": "30x P/E"},
]


def test_broker_multiples_are_read_by_method():
    bm = cp.broker_multiples(VIEWS)
    assert bm["ev_fcf"]["median"] == 7.5 and bm["ev_fcf"]["n"] == 2
    assert bm["pe"]["n"] == 1 and bm["pe"]["brokers"][0]["broker"] == "MS"
    assert cp.broker_multiples([{"broker": "x", "valuation_method": "1.5x P/B"}])["p_b"]["median"] == 1.5
    assert cp.broker_multiples(None) == {}


def test_cross_check_falls_back_to_the_brokers_multiple():
    bm = {"ev_ebitda": {"median": 11.0, "n": 2, "brokers": [{"broker": "UBS", "multiple": 11.0}]}}
    row = retail({"broker_multiples": bm})["ev_ebitda"]
    assert (
        row["multiple"] == 11.0 and row["multiple_source"] == "broker median" and "UBS 11.0x" in row["note"]
    )
    # a forward peer median of three or more still comes first
    med = {"ev_ebitda": {"median": 13.0, "n": 3}}
    assert retail({"broker_multiples": bm, "peer_medians": med})["ev_ebitda"]["multiple"] == 13.0
    assert (
        retail({"broker_multiples": bm, "cross_multiples": {"ev_ebitda": 9.0}})["ev_ebitda"]["multiple"]
        == 9.0
    )


def test_page_carries_broker_multiples_into_the_inputs():
    from app.pages import stage5_valuation as page

    fcst = forecast()
    m = page.market_blocks({"forecast": fcst, "brief": {"company": {"ticker": "XXX"}}}, [], None, VIEWS)
    assert m["broker_multiples"]["ev_fcf"]["n"] == 2
    inp = page.with_peer_medians({"target": {"multiple": 20.0}}, None, m["broker_multiples"])
    assert inp["target"]["broker_multiples"]["pe"]["median"] == 22.0 and inp["target"]["multiple"] == 20.0


# ------------------------------------------------------------------ reverse DCF: a year that is almost over
def test_reverse_dcf_holds_a_first_year_that_is_mostly_elapsed():
    fcst = forecast()
    end0 = date(2025, 11, 28)
    fcst["schedules"]["base"]["fy_end"] = end0.isoformat()
    late = {**INPUTS, "valuation_date": (end0 + timedelta(days=359)).isoformat()}
    early = {**INPUTS, "valuation_date": (end0 + timedelta(days=30)).isoformat()}
    rl = v.compute(fcst, late)["reverse_dcf"]
    re_ = v.compute(fcst, early)["reverse_dcf"]
    assert re_.get("held_periods") in ([], None) or "implied_growth_path" not in re_
    if "implied_growth_path" in rl:
        first = next(iter(rl["implied_growth_path"]))
        assert rl["held_periods"] == [first]
        assert rl["implied_growth_path"][first] == pytest.approx(rl["base_growth_path"][first], abs=1e-4)
        assert "keeps its base-case growth" in rl["reading"]
        second = list(rl["implied_growth_path"].values())[1]
        assert scorecard.reverse_dcf_first_year_growth({"reverse_dcf": rl}) == pytest.approx(second)


# ------------------------------------------------------------------ bridge: the latest 10-Q balance sheet
def bs(val, end, form, tag_filed="2026-09-25"):
    return {"val": val, "end": end, "form": form, "filed": tag_filed, "accn": "0000000001-26-000009"}


def cf_with_quarter():
    return {
        "cik": 1234,
        "facts": {
            "us-gaap": {
                "Assets": {
                    "units": {"USD": [bs(9e9, "2025-11-28", "10-K"), bs(9.5e9, "2026-08-28", "10-Q")]}
                },
                "CashAndCashEquivalentsAtCarryingValue": {
                    "units": {"USD": [bs(5e9, "2025-11-28", "10-K"), bs(6e9, "2026-08-28", "10-Q")]}
                },
                "LongTermDebt": {
                    "units": {"USD": [bs(4e9, "2025-11-28", "10-K"), bs(6.2e9, "2026-08-28", "10-Q")]}
                },
                # securities were last tagged at the year end: not carried to the new date
                "ShortTermInvestments": {"units": {"USD": [bs(1e9, "2025-11-28", "10-K")]}},
            }
        },
    }


def test_latest_balances_only_when_newer_than_the_base_year():
    cf = cf_with_quarter()
    bal = sb.latest_balances(cf, "1234", "2025-11-28")
    assert bal["cash"]["value"] == pytest.approx(6000.0) and bal["debt"]["value"] == pytest.approx(6200.0)
    assert bal["cash"]["period"] == "2026-08-28" and bal["cash"]["form"] == "10-Q"
    assert "securities" not in bal
    assert sb.latest_balances(cf, "1234", "2026-08-28") == {}


def test_agent_proposes_the_quarter_end_cash_and_debt():
    from erw.agents.base import AgentContext
    from erw.agents.stage5_valuation import ValuationAgent
    from erw.domain.models import StageId, StageInput

    inherited = {
        "forecast": {"schedules": {"base": {"fy_end": "2025-11-28", "cash": 5000.0, "debt": 4000.0}}}
    }
    agent = ValuationAgent(
        research_methods=lambda s, p: {"error": "offline in tests"},
        fetch_rate=lambda d: None,
        fetch_sic=lambda b: None,
        fetch_facts=lambda b: ("1234", cf_with_quarter()),
    )
    ctx = AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited=inherited, user_inputs=[]),
        current_payload={"inputs": {}},
    )
    prop = next(p for p in agent.propose(ctx) if p.target_path == "inputs.bridge")
    b = prop.proposed_value
    assert b["cash"] == 6000.0 and b["debt"] == 6200.0 and b["balance_date"] == "2026-08-28"
    assert "2026-08-28" in b["source"] and "2026-08-28" in prop.rationale
    # accepted: nothing new to propose
    ctx2 = AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited=inherited, user_inputs=[]),
        current_payload={"inputs": {"bridge": b}},
    )
    assert not [p for p in agent.propose(ctx2) if p.target_path == "inputs.bridge"]


# ------------------------------------------------------------------ the price target reaches later stages
def test_scorecard_and_stage6_read_the_price_target():
    from erw.agents.stage6_view import valuation_facts

    fcst = forecast()
    choice = mt.choose(mt.Facts(sic="3674", net_income=110.0, revenue=1000.0)).as_dict()
    val = v.compute(fcst, {**INPUTS, "method": choice, "target": {"multiple": 25.0}})
    target = val["price_target"]["target"]
    assert scorecard.price_target(val) == pytest.approx(target)
    assert scorecard.price_target_label(val).startswith("25.0x P/E")
    price = scorecard.share_price(val)
    assert scorecard.METRICS["target_return"].compute(val, fcst) == pytest.approx(target / price - 1)
    facts = valuation_facts({"valuation": val, "forecast": fcst})
    assert facts["target"] == pytest.approx(target) and facts["weighted"] is not None
    old = v.compute(fcst, copy.deepcopy(INPUTS))
    assert scorecard.price_target(old) is None
    assert scorecard.METRICS["target_return"].compute(old, fcst) is None
    assert valuation_facts({"valuation": old, "forecast": fcst})["target"] is None


def test_discount_rate_payload_rows_say_their_unit():
    wb = v.compute(forecast(), copy.deepcopy(INPUTS))["wacc_build"]
    assert wb["diluted_shares_m"]["unit"] == "m" and wb["net_cash_musd"]["unit"] == "usd_m"
    assert wb["equity_investments_musd"]["unit"] == "usd_m"


def test_expected_return_is_measured_to_the_price_target_when_one_is_set():
    from app.components.plan_view import scorecard_block

    fcst = forecast()
    choice = mt.choose(mt.Facts(sic="3674", net_income=110.0, revenue=1000.0)).as_dict()
    val = v.compute(fcst, {**INPUTS, "method": choice, "target": {"multiple": 25.0}})
    price, target = scorecard.share_price(val), val["price_target"]["target"]
    assert target != pytest.approx(scorecard.weighted_value(val, fcst))  # the two differ in this setup
    er = scorecard.METRICS["expected_return"].compute(val, fcst)
    assert er == pytest.approx(target / price - 1)
    assert scorecard.expected_basis(val).startswith("price target (25.0x P/E")
    rules = [{"metric": "expected_return", "op": ">=", "threshold": 0.15, "action": "own"}]
    assert scorecard.evaluate(rules, val, fcst)[0].value == pytest.approx(er)
    assert "measured to the price target" in str(scorecard_block({"decision_rules": rules}, val, fcst))
    # a DCF-only valuation (older payloads) keeps the probability-weighted value
    old = v.compute(fcst, copy.deepcopy(INPUTS))
    assert scorecard.METRICS["expected_return"].compute(old, fcst) == pytest.approx(
        scorecard.weighted_value(old, fcst) / scorecard.share_price(old) - 1
    )
    assert scorecard.expected_basis(old) == "probability-weighted value"


def test_stage5_summary_for_a_bank_quotes_the_targets_cases_not_the_dcf():
    """Dress rehearsal 2 (JPM): the Stage 5 key-question answer said "DCF cross-check: probability-weighted
    value $530.78" for a bank whose method choice leaves the DCF out."""
    from erw.agents.stage6_view import stage_summary

    fcst = forecast()
    bank = mt.choose(mt.Facts(sic="6021", net_income=110.0, revenue=1000.0)).as_dict()
    val = v.compute(fcst, {**INPUTS, "method": bank, "target": {"multiple": 1.5, "up": 1.8, "down": 1.2}})
    text, _ = stage_summary(5, {"valuation": val, "forecast": fcst})
    assert "DCF" not in text and text.startswith("Price target") and "Cases on the same method" in text
    plain = mt.choose(mt.Facts(sic="3674", net_income=110.0, revenue=1000.0)).as_dict()
    val = v.compute(fcst, {**INPUTS, "method": plain, "target": {"multiple": 20.0}})
    assert "DCF cross-check" in stage_summary(5, {"valuation": val, "forecast": fcst})[0]
