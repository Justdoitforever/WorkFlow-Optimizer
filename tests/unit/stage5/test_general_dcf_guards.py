"""The general DCF on companies whose terminal year is not a normal level of profit, in any industry:
a loss-maker, a net-cash company, a cyclical at a trough. Synthetic companies only.

What must hold (docs/reviews/saas-rehearsal.md, gap 7):

* the exit value is never negative, and a method without a usable terminal value has no value;
* a normalised margin is used only with a source (the company's own mid-cycle average, or at least three
  mature peers), never guessed;
* a company with no debt has an all-equity WACC; a rating is not read off negative interest cover or for a
  company with net cash;
* a DCF that fails these checks is not shown as a cross-check, and an industry template's own DCF is
  never replaced by the general one.
"""

from __future__ import annotations

import json
import math

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage5_valuation import ValuationAgent
from erw.domain.models import StageId, StageInput
from erw.engine import methods as mt
from erw.engine import valuation as v
from erw.services import scorecard as sc

YEARS = [f"FY{y}E" for y in range(2027, 2032)]
RATES = {
    k: {"value": val, "source": "test source"}
    for k, val in (
        ("risk_free", 0.04),
        ("erp", 0.05),
        ("beta", 1.2),
        ("terminal_beta", 1.0),
        ("cost_of_debt", 0.06),
        ("tax_rate", 0.21),
        ("terminal_growth", 0.03),
        ("exit_multiple", 12.0),
    )
}


def forecast(margins: list[float], fcf_margins: list[float] | None = None, history=None) -> dict:
    """A per-year forecast: revenue grows 10% a year from 1,000; EBIT and FCF as shares of revenue."""
    fcf_margins = fcf_margins or [m * 0.8 for m in margins]
    st, rev = {}, 1000.0
    for y, m, f in zip(YEARS, margins, fcf_margins, strict=True):
        rev *= 1.10
        st[y] = {"revenue": rev, "ebit": rev * m, "da": rev * 0.03, "fcf": rev * f, "net_income": rev * m}
    out: dict = {"statements": {"base": st}, "case_weights": {"base": 1.0}, "schedules": {}}
    if history:
        out["schedules"]["base_rates"] = {"ebit_margin": {"by_year": history}}
    return out


def inputs(**over) -> dict:
    base = {
        **RATES,
        "share_price": {"value": 50.0, "date": "2026-12-01", "source": "test"},
        "valuation_date": "2026-12-31",
        "mid_year": False,
        "bridge": {"cash": 500.0, "debt": 200.0, "diluted_shares": 100.0},
    }
    base.update(over)
    return base


def peer(ticker: str, growth: float, margin: float, **more) -> dict:
    return {"ticker": ticker, "revenue_growth": growth, "operating_margin": margin, **more}


LOSS = [-0.30, -0.25, -0.20, -0.15, -0.08]  # still losing money in the terminal year


# ------------------------------------------------------------------ loss-maker
def test_loss_maker_has_no_dcf_value_and_never_a_negative_exit_value():
    p = v.compute(forecast(LOSS), inputs())
    base = p["results"]["cases"]["base"]
    assert base["values"]["dcf_exit_multiple"] is None and base["values"]["dcf_perpetuity"] is None
    assert base["exit"]["tv"] is None  # not 12 x a negative EBIT
    st = p["results"]["dcf_status"]
    assert st["usable"] is False
    assert any("below 5.0%" in r for r in st["reasons"]) and any("perpetuity" in r for r in st["reasons"])
    # the fallback paths were tried and say why they gave nothing: no fact came out
    assert any("Mid-cycle margin" in r for r in st["reasons"])
    assert any("Mature-peer margin: 0 of the 0" in r for r in st["reasons"])
    assert p["results"]["weighted_value"] is None
    assert sc.weighted_value(p, forecast(LOSS)) is None
    x = sc.dcf_cross_check(p, forecast(LOSS))
    assert x["value"] is None and "not shown as a cross-check" in x["why"] and x["short"]
    check = next(c for c in p["checks"] if c["name"].startswith("General DCF rests on"))
    assert check["status"] == "fail"
    json.dumps(p)  # no NaN reaches the stored payload


def test_loss_maker_with_a_sourced_ev_revenue_exit_multiple():
    t = {"exit_revenue_multiple": {"value": 4.0, "source": "mature peers' EV / revenue, my comps sheet"}}
    f = forecast(LOSS)
    p = v.compute(f, inputs(terminal=t))
    base = p["results"]["cases"]["base"]
    rev_n = f["statements"]["base"][YEARS[-1]]["revenue"]
    assert base["exit"]["metric"] == "ev_sales"
    assert base["exit"]["tv"] == pytest.approx(4.0 * rev_n)
    assert base["values"]["dcf_exit_multiple"] is not None
    assert base["values"]["dcf_perpetuity"] is None  # the cash flow is still negative: no perpetuity
    # the exit-multiple method carries the whole weight, and the result says what it rests on
    assert base["blended"] == pytest.approx(base["values"]["dcf_exit_multiple"])
    st = p["results"]["dcf_status"]
    assert st["usable"] is True
    assert any("EV / revenue of 4.0x" in n and "my comps sheet" in n for n in st["notes"])
    assert any("perpetuity growth left out" in n for n in st["notes"])
    assert p["wacc_build"]["terminal_basis"]["exit_metric"] == "ev_sales"


def test_loss_maker_valued_on_the_margin_of_three_mature_peers_with_the_source():
    peers = [
        peer("AAA", 0.08, 0.20),
        peer("BBB", 0.10, 0.30),
        peer("CCC", 0.05, 0.25),
        peer("FAST", 0.40, 0.35),  # still growing fast: not mature
        peer("LOSS", 0.05, -0.10),  # no operating profit: not mature
    ]
    f = forecast(LOSS)
    p = v.compute(f, inputs(peer_set=peers))
    tb = p["wacc_build"]["terminal_basis"]
    assert tb["normalised_margin"] == pytest.approx(0.25) and tb["normalised_basis"] == "mature_peers"
    assert "AAA, BBB, CCC" in tb["normalised_source"] and "FAST" not in tb["normalised_source"]
    base = p["results"]["cases"]["base"]
    rev_n = f["statements"]["base"][YEARS[-1]]["revenue"]
    assert base["exit"]["tv"] == pytest.approx(12.0 * 0.25 * rev_n)
    # EBIT moves from -8% to 25% of revenue; free cash flow moves by that, after tax at the marginal rate
    fcf_n = f["statements"]["base"][YEARS[-1]]["fcf"]
    assert base["perpetuity"]["tv"] == pytest.approx(
        (fcf_n + (0.25 + 0.08) * rev_n * (1 - 0.21)) * 1.03 / (p["wacc_build"]["terminal_wacc"] - 0.03),
        rel=1e-3,
    )
    assert p["results"]["dcf_status"]["usable"] is True
    assert p["results"]["weighted_value"] > 0


def test_two_mature_peers_are_not_enough_and_nothing_is_guessed():
    peers = [peer("AAA", 0.08, 0.20), peer("BBB", 0.10, 0.30), peer("FAST", 0.40, 0.35)]
    p = v.compute(forecast(LOSS), inputs(peer_set=peers))
    assert p["wacc_build"]["terminal_basis"]["normalised_margin"] is None
    st = p["results"]["dcf_status"]
    assert st["usable"] is False
    assert any("2 of the 3 Stage 2 peer(s)" in r and "3 needed" in r for r in st["reasons"])


def test_peers_marked_context_only_do_not_set_the_margin():
    peers = [peer("AAA", 0.08, 0.20), peer("BBB", 0.10, 0.30), peer("HUGE", 0.05, 0.40, context_only=True)]
    assert len(v.mature_peers({"peer_set": peers})) == 2


def test_the_analysts_own_margin_wins_and_is_labelled():
    t = {"normalised_margin": {"value": 0.18, "source": "management's long-term target, investor day"}}
    p = v.compute(forecast(LOSS), inputs(terminal=t))
    tb = p["wacc_build"]["terminal_basis"]
    assert tb["normalised_margin"] == pytest.approx(0.18) and tb["normalised_basis"] == "analyst"
    assert "investor day" in tb["normalised_source"]


# ------------------------------------------------------------------ cyclical
HISTORY = {"FY2021": 0.16, "FY2022": 0.20, "FY2023": 0.14, "FY2024": 0.08, "FY2025": 0.04, "FY2026": 0.02}
TROUGH = [0.02, 0.02, 0.03, 0.03, 0.03]  # the forecast holds the trough margin


def test_cyclical_at_a_trough_is_valued_on_its_own_mid_cycle_margin():
    f = forecast(TROUGH, history=HISTORY)
    p = v.compute(f, inputs())
    tb = p["wacc_build"]["terminal_basis"]
    mid = sum(HISTORY.values()) / len(HISTORY)
    assert tb["thin"] is True
    assert tb["normalised_basis"] == "mid_cycle" and tb["normalised_margin"] == pytest.approx(mid, abs=1e-5)
    assert "FY2021 to FY2026" in tb["normalised_source"] and "6 years" in tb["normalised_source"]
    rev_n = f["statements"]["base"][YEARS[-1]]["revenue"]
    assert p["results"]["cases"]["base"]["exit"]["tv"] == pytest.approx(12.0 * mid * rev_n)
    assert p["results"]["dcf_status"]["usable"] is True


def test_too_few_reported_years_is_not_a_cycle():
    f = forecast(TROUGH, history={"FY2025": 0.20, "FY2026": 0.02})
    p = v.compute(f, inputs())
    tb = p["wacc_build"]["terminal_basis"]
    assert tb["normalised_margin"] is None
    assert any("2 reported year(s)" in n for n in tb["notes"])  # said, and no margin made up
    base = p["results"]["cases"]["base"]
    # the exit multiple has nothing to stand on; the perpetuity keeps the forecast's own (positive) cash flow
    assert base["values"]["dcf_exit_multiple"] is None and base["values"]["dcf_perpetuity"] is not None


PEAK = [0.26, 0.26, 0.25, 0.25, 0.25]  # a healthy terminal year, well above the cycle average
RULE = {"terminal_value": {"normalise": "mid_cycle", "min_years": 5, "why": "margins follow the cycle"}}


def test_an_industry_rule_normalises_a_peak_year_and_can_be_switched_off():
    f = forecast(PEAK, history=HISTORY)
    plain = v.compute(f, inputs())  # no rule: a 25% margin is not thin, the forecast's own year stands
    assert plain["wacc_build"]["terminal_basis"]["normalised_margin"] is None
    ruled = v.compute(f, inputs(method=RULE))
    tb = ruled["wacc_build"]["terminal_basis"]
    assert tb["normalised_basis"] == "mid_cycle"
    assert any("margins follow the cycle" in n for n in tb["notes"])
    assert ruled["results"]["weighted_value"] < plain["results"]["weighted_value"]
    off = v.compute(f, inputs(method=RULE, terminal={"normalise": "off"}))
    assert off["results"]["weighted_value"] == pytest.approx(plain["results"]["weighted_value"])


def test_the_industry_library_carries_the_rule_by_industry_not_by_company():
    def choice(sic: str) -> mt.Choice:
        return mt.choose(mt.Facts(sic=sic, revenue=1000, operating_income=100, net_income=80))

    assert choice("4512").terminal_value["normalise"] == "mid_cycle"  # airlines
    assert choice("3531").terminal_value["normalise"] == "mid_cycle"  # construction machinery
    assert choice("7372").terminal_value is None  # software: no cycle rule
    assert choice("6021").terminal_value is None  # a bank has no unlevered DCF at all
    assert "terminal_value" in choice("4512").as_dict() and "terminal_value" not in choice("7372").as_dict()


# ------------------------------------------------------------------ capital structure and cost of debt
HEALTHY = [0.20] * 5


def test_no_debt_means_an_all_equity_wacc_whatever_the_target_structure():
    inp = inputs(
        bridge={"cash": 500.0, "debt": 0.0, "diluted_shares": 100.0},
        target_debt_weight={"value": 0.30, "source": "industry average"},
        cost_of_debt={"value": 0.235, "source": "stale"},
    )
    p = v.compute(forecast(HEALTHY), inp)
    wb = p["wacc_build"]
    assert wb["debt_weight"] == 0 and wb["wacc"] == pytest.approx(wb["cost_of_equity"])
    assert "all-equity" in wb["debt_weight_note"]
    assert p["results"]["dcf_status"]["usable"] is True  # the cost of debt feeds nothing


def test_unknown_debt_is_not_treated_as_no_debt():
    inp = v.merge_inputs(inputs(bridge={"cash": 500.0, "debt": None, "diluted_shares": 100.0}))
    assert v.no_debt(inp) is False


def test_a_cost_of_debt_above_the_cost_of_equity_fails_the_dcf():
    p = v.compute(forecast(HEALTHY), inputs(cost_of_debt={"value": 0.235, "source": "D rating"}))
    st = p["results"]["dcf_status"]
    assert st["usable"] is False and "cost of debt" in st["short"]
    assert p["results"]["weighted_value"] is None
    ok = v.compute(forecast(HEALTHY), inputs())
    assert ok["results"]["dcf_status"] == {"usable": True, "reasons": [], "short": "", "notes": []}


class Market:
    """Free-source stand-ins: only the spread table matters here."""

    def damodaran_erp(self):
        return None

    def damodaran_betas(self):
        return None

    def damodaran_spreads(self):
        return {
            "large": [(-1e5, 0.2, "D2/D", 0.19), (0.2, 8.5, "A", 0.008), (8.5, 1e5, "AAA", 0.004)],
            "financial": [],
            "as_of": "January 2026",
            "source": "Damodaran ratings",
            "url": "https://x/r",
        }

    def beta_from_prices(self, ticker):
        return None

    def price_history(self, ticker, rng, interval):
        return None


def agent_run(base: dict, inp: dict | None = None) -> tuple[dict, list[str]]:
    inherited = {
        "brief": {"company": {"ticker": "TEST"}, "as_of_date": "2026-11-20"},
        "business": {"business_map": {"industry_sic": "3559 Special industry machinery"}},
        "forecast": {"schedules": {"base": {"label": "FY2026A", "diluted_shares": 100.0, **base}}},
    }
    ctx = AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited=inherited, user_inputs=[]),
        current_payload={"inputs": inp or {}},
    )
    agent = ValuationAgent(
        research_methods=lambda s, p: {"error": "offline in tests"},
        fetch_rate=lambda d: None,
        fetch_sic=lambda b: None,
        fetch_facts=lambda b: None,
        market=Market(),
    )
    return {p.target_path: p for p in agent.propose(ctx)}, ctx.notes


def test_negative_interest_cover_gives_the_debts_own_yield_not_a_d_rating():
    props, _ = agent_run({"debt": 1000.0, "interest_expense": 55.0, "operating_income": -400.0})
    kd = props["inputs.cost_of_debt"].proposed_value
    assert kd["value"] == pytest.approx(0.055) and kd["claim_type"] == "reported_fact"
    assert "No rating is read off interest cover" in kd["source"] and "D2/D" not in kd["source"]


def test_net_cash_company_gets_its_debts_own_yield_and_no_industry_capital_structure():
    props, notes = agent_run(
        {"debt": 700.0, "cash": 4000.0, "interest_expense": 21.0, "operating_income": 900.0}
    )
    kd = props["inputs.cost_of_debt"].proposed_value
    assert kd["value"] == pytest.approx(0.03) and "holds net cash" in kd["source"]
    assert "inputs.target_debt_weight" not in props


def test_no_debt_gets_no_cost_of_debt_and_says_all_equity():
    props, notes = agent_run({"debt": 0.0, "cash": 4000.0, "operating_income": -400.0})
    assert "inputs.cost_of_debt" not in props and "inputs.target_debt_weight" not in props
    assert any("all-equity" in n for n in notes)


def test_no_interest_figure_proposes_nothing_and_says_so():
    props, notes = agent_run({"debt": 1000.0, "operating_income": -400.0})
    assert "inputs.cost_of_debt" not in props
    assert any(n.startswith("Cost of debt: not proposed") for n in notes)


def test_a_stale_rating_read_off_negative_cover_is_proposed_again():
    stale = {
        "cost_of_debt": {
            "value": 0.235,
            "source": "Risk-free 4.50% + D2/D default spread 19.00% (synthetic rating from interest "
            "coverage -10.5x, Damodaran)",
        }
    }
    base = {"debt": 1000.0, "interest_expense": 55.0, "operating_income": -400.0}
    props, _ = agent_run(base, stale)
    assert props["inputs.cost_of_debt"].proposed_value["value"] == pytest.approx(0.055)


def test_a_levered_profitable_company_still_gets_a_rating_from_interest_cover():
    props, _ = agent_run({"debt": 1000.0, "interest_expense": 50.0, "operating_income": 250.0})
    assert "A default spread" in props["inputs.cost_of_debt"].proposed_value["source"]


# ------------------------------------------------------------------ what may be shown as the cross-check
def test_a_templates_own_dcf_is_the_cross_check_and_the_general_one_never_stands_in():
    general = {"football_field": [{"case": "probability-weighted", "blended": 9.95}]}
    saas = {
        **general,
        "results": {"case_weights": {"base": 0.5, "upside": 0.25, "downside": 0.25}},
        "saas": {
            "dcf": {
                "base": {"per_share": 30.0},
                "upside": {"per_share": 40.0},
                "downside": {"per_share": 20.0},
            }
        },
    }
    x = sc.dcf_cross_check(saas, {})
    assert x["value"] == pytest.approx(30.0) and "SBC as a cost" in x["label"]
    assert sc.weighted_value(saas, {}) == pytest.approx(30.0)  # not the general 9.95
    waiting = {**general, "saas": {"dcf": {"base": {"per_share": None, "note": "No terminal margin yet."}}}}
    x = sc.dcf_cross_check(waiting, {})
    assert x["value"] is None and "No terminal margin yet." in x["why"] and "does not stand in" in x["why"]
    assert sc.weighted_value(waiting, {}) is None
    assert sc.weighted_value(general, {}) == pytest.approx(9.95)  # older valuations: unchanged


def test_dcf_function_alone_never_returns_a_negative_terminal_value():
    n = 5
    path = v.CasePath(
        [f"Y{i}" for i in range(n)], [1000.0] * n, [-50.0] * n, [10.0] * n, [-20.0] * n, [-50.0] * n, 1000.0
    )
    times = v.timing([None] * n, v.date(2026, 1, 1), mid_year=False)
    d = v.dcf(path, 0.10, 0.10, 0.03, 12.0, "ev_ebit", times, mid_year=False)
    assert math.isnan(d["exit"]["tv"]) and math.isnan(d["perpetuity"]["tv"])
    assert v.per_share(d["exit"]["ev"], v.merge_inputs(inputs())) is None


# ------------------------------------------------------------------ found on real runs (COST, JPM)
LOW = {f"FY{y}": m for y, m in zip(range(2022, 2027), (0.034, 0.034, 0.037, 0.038, 0.039), strict=True)}


def test_a_low_margin_business_at_its_normal_margin_is_not_too_thin_to_value():
    """A warehouse club earns under 4% of revenue every year: that is its normal margin, and its exit
    multiple and perpetuity stand. The 5% floor is for companies with no record of living on less."""
    assert v.thin_floor(forecast([0.039] * 5, history=LOW))[0] == pytest.approx(0.0182)
    p = v.compute(forecast([0.039] * 5, history=LOW), inputs())
    tb = p["wacc_build"]["terminal_basis"]
    assert tb["thin"] is False and not tb.get("exit_problem")
    assert p["results"]["dcf_status"]["usable"] is True
    assert p["results"]["cases"]["base"]["values"]["dcf_exit_multiple"] is not None
    # the same forecast with no reported record keeps the 5% floor
    assert v.compute(forecast([0.039] * 5), inputs())["wacc_build"]["terminal_basis"]["thin"] is True
    # and a collapse to under half its own normal margin is thin
    fallen = v.compute(forecast([0.039, 0.03, 0.02, 0.015, 0.01], history=LOW), inputs())
    assert fallen["wacc_build"]["terminal_basis"]["thin"] is True


def test_a_record_with_a_loss_year_keeps_the_five_percent_floor():
    mixed = {**LOW, "FY2024": -0.02}
    assert v.thin_floor(forecast([0.039] * 5, history=mixed)) == (v.THIN_MARGIN, "")


def test_a_business_not_valued_on_enterprise_cash_flow_gets_no_capital_structure_claim():
    """A bank's forecast carries no debt figure (borrowing is its raw material): nothing may say it has
    'no debt' or an all-equity WACC."""
    bank = {"primary": {"method": "p_tbv"}, "excluded": [{"method": "dcf", "label": "DCF", "reason": "bank"}]}
    inp = inputs(method=bank, bridge={"cash": 0.0, "debt": 0.0, "diluted_shares": 100.0})
    note = v.capital_structure_note(v.merge_inputs(inp), {"debt_weight": 0.0, "cost_of_equity": 0.1})
    assert note.startswith("Not used") and "No debt" not in note and "all-equity" not in note
    inherited_sic = "6021 National commercial banks"
    props, notes = agent_run({"debt": 0.0, "interest_expense": 50.0, "operating_income": None}, None)
    assert any("no debt" in n for n in notes)  # a machinery maker with nil debt: said plainly
    import erw.agents.stage5_valuation as agent

    ctx_notes: list[str] = []
    inherited = {
        "brief": {"company": {"ticker": "TEST"}, "as_of_date": "2026-11-20"},
        "business": {"business_map": {"industry_sic": inherited_sic}},
        "forecast": {"schedules": {"base": {"label": "FY2026A", "diluted_shares": 100.0, "debt": 0.0}}},
    }
    ctx = AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited=inherited, user_inputs=[]),
        current_payload={"inputs": {}},
    )
    ctx.notes = ctx_notes
    out = agent.wacc_proposals(ctx, {}, Market(), lambda b: None)
    assert not any(p.target_path == "inputs.cost_of_debt" for p in out)
    assert not any("no debt" in n or "all-equity" in n for n in ctx_notes)
