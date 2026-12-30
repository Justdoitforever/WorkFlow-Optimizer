"""EV -> equity bridge items and treasury-stock dilution from SEC company facts."""

from __future__ import annotations

import pytest

from erw.engine import valuation as v
from erw.ingest import sec_bridge as sb


def fact(val, end="2025-12-31", form="10-K", filed="2026-02-20", accn="0000000001-26-000001"):
    return {"val": val, "end": end, "form": form, "filed": filed, "accn": accn}


SBA = sb.SBA
CF = {
    "cik": 1234,
    "facts": {
        "dei": {
            "EntityCommonStockSharesOutstanding": {"units": {"shares": [fact(1_000_000_000, "2026-02-10")]}}
        },
        "us-gaap": {
            "FinanceLeaseLiability": {"units": {"USD": [fact(50e6)]}},
            "OperatingLeaseLiability": {"units": {"USD": [fact(400e6, "2024-12-31"), fact(500e6)]}},
            "MinorityInterest": {"units": {"USD": [fact(120e6)]}},
            "EquityMethodInvestments": {"units": {"USD": [fact(300e6)]}},
            "DefinedBenefitPlanAmountsRecognizedInBalanceSheet": {"units": {"USD": [fact(-80e6)]}},
            SBA + "EquityInstrumentsOtherThanOptionsNonvestedNumber": {"units": {"shares": [fact(20e6)]}},
            SBA + "OptionsOutstandingNumber": {"units": {"shares": [fact(10e6)]}},
            SBA + "OptionsOutstandingWeightedAverageExercisePrice": {"units": {"USD/shares": [fact(50.0)]}},
        },
    },
}


def test_items_are_latest_with_source_and_sign():
    items = {i["key"]: i for i in sb.bridge_items(CF)}
    assert items["operating_leases"]["value"] == 500.0 and items["operating_leases"]["include"] is False
    assert items["finance_leases"]["sign"] == "-" and items["equity_investments"]["sign"] == "+"
    assert items["pension"]["value"] == 80.0 and items["pension"]["sign"] == "-"
    assert items["minorities"]["period"] == "2025-12-31"
    assert "us-gaap:MinorityInterest" in items["minorities"]["source"]
    assert items["minorities"]["accn"] and "edgar/data/1234/" in items["minorities"]["url"]
    assert "preferred" not in items  # not reported -> not shown


def test_treasury_stock_dilution():
    d = sb.dilution(CF, price=100.0)
    # 1000 basic + 20 RSUs + 10 options x (1 - 50/100) = 1025
    assert d["diluted"] == pytest.approx(1025.0)
    assert sb.dilution(CF, price=40.0)["diluted"] == pytest.approx(1020.0)  # options out of the money
    assert sb.sbc_dilution(1000.0, 100.0, 1025.0) == pytest.approx(1000 / 102500)


def test_items_feed_the_bridge_totals():
    bridge = {"cash": 1000.0, "debt": 200.0, "securities": 150.0, "items": sb.bridge_items(CF)}
    v.apply_bridge_items(bridge)
    assert bridge["leases"] == pytest.approx(50.0)  # operating leases excluded by default
    assert bridge["minorities"] == pytest.approx(120.0)
    assert bridge["investments"] == pytest.approx(450.0)  # securities + equity investments
    assert bridge["other"] == pytest.approx(-80.0)
    bridge["items"] = [{**i, "include": True} for i in bridge["items"]]
    v.apply_bridge_items(bridge)
    assert bridge["leases"] == pytest.approx(550.0)


def test_agent_proposes_bridge_with_evidence():
    from datetime import datetime

    from erw.agents.base import AgentContext
    from erw.agents.stage5_valuation import ValuationAgent
    from erw.domain.models import StageId, StageInput

    agent = ValuationAgent(
        research_methods=lambda s, p: {"error": "offline in tests"},
        fetch_rate=lambda d: None,
        fetch_sic=lambda b: None,
        fetch_facts=lambda b: ("1234", CF),
    )
    ctx = AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited={}, user_inputs=[]),
        current_payload={"inputs": {"share_price": {"value": 100.0, "date": "2026-01-02", "source": "x"}}},
    )
    props = {p.target_path: p for p in agent.propose(ctx)}
    b = props["inputs.bridge"].proposed_value
    assert b["diluted_shares"] == pytest.approx(1025.0) and len(b["items"]) == 5
    assert props["inputs.bridge"].evidence and props["inputs.bridge"].claim_type == "reported_fact"
    del datetime


def test_page_round_trips_items_and_include_toggle():
    from app.pages import stage5_valuation as page
    from tests.unit.stage5.test_valuation_engine import INPUTS, forecast

    fcst = forecast()
    payload = v.compute(fcst, {**INPUTS, "bridge": {"items": sb.bridge_items(CF)}})
    f = page.form_values(payload, fcst)
    ol = next(r for r in f["bridge_items"] if r["key"] == "operating_leases")
    assert ol["include"] == "no" and ol["effect"] == "subtracts"
    ol["include"] = "yes"
    back = page.inputs_from_form(f, fcst)
    assert next(i for i in back["bridge"]["items"] if i["key"] == "operating_leases")["include"] is True
    merged = v.merge_inputs(back, fcst["schedules"]["base"])
    assert merged["bridge"]["leases"] == pytest.approx(550.0)


def _agent_bridge(sources: dict[str, str]) -> dict[str, dict]:
    from erw.agents.base import AgentContext
    from erw.agents.stage5_valuation import ValuationAgent
    from erw.domain.models import StageId, StageInput

    inherited = {"forecast": {"schedules": {"base": {"sources": sources}}}}
    agent = ValuationAgent(
        research_methods=lambda s, p: {"error": "offline in tests"},
        fetch_rate=lambda d: None,
        fetch_sic=lambda b: None,
        fetch_facts=lambda b: ("1234", CF),
    )
    ctx = AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited=inherited, user_inputs=[]),
        current_payload={"inputs": {}},
    )
    b = next(p for p in agent.propose(ctx) if p.target_path == "inputs.bridge").proposed_value
    return {i["key"]: i for i in b["items"]}


def test_finance_leases_inside_model_debt_are_not_subtracted_twice():
    fl = _agent_bridge({"debt": "us-gaap:LongTermDebtAndCapitalLeaseObligations; 10-K"})["finance_leases"]
    assert fl["include"] is False and "model's debt" in fl["note"]


def test_affiliates_are_not_added_when_operating_income_already_holds_their_income():
    """No operating income line: the model's is pre-tax income plus interest, equity income included."""
    from erw.engine.history import EBIT_SOURCE

    own = _agent_bridge({"operating_income": EBIT_SOURCE})["equity_investments"]
    assert own["include"] is False and "includes the income of these investments" in own["note"]
    filed = _agent_bridge({"operating_income": "us-gaap:OperatingIncomeLoss; 10-K"})["equity_investments"]
    assert filed["include"] is True
