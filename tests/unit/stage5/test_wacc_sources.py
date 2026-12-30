"""WACC build-up from free sources: Damodaran tables, regression beta, synthetic rating, proposals."""

from __future__ import annotations

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage5_valuation import ValuationAgent
from erw.domain.models import StageId, StageInput
from erw.ingest import market_data as md

BETAS_HTML = """<table><tr><td>Industry Name</td><td>Number of firms</td><td>Beta</td><td>D/E Ratio</td>
<td>Effective Tax rate</td><td>Unlevered beta</td><td>Cash/Firm value</td>
<td>Unlevered beta corrected for cash</td></tr>
<tr><td>Semiconductor</td><td>66</td><td>1.52</td><td>2.59%</td><td>5.11%</td><td>1.49</td><td>1.02%</td><td>1.50</td></tr>
</table> Data used is as of January 2026"""


class FakeMarket:
    def __init__(self, r2=0.45):
        self.r2 = r2

    def damodaran_erp(self):
        return {
            "erp": 0.0441,
            "month": "2026-11-01",
            "measure": "ERP (T12 m with sustainable payout)",
            "source": "Damodaran",
            "url": "https://x/erp",
        }

    def damodaran_betas(self):
        return md.parse_betas(BETAS_HTML)

    def damodaran_spreads(self):
        return {
            "large": [(-1e5, 2.0, "B", 0.03), (2.0, 8.5, "A", 0.008), (8.5, 1e5, "AAA", 0.004)],
            "financial": [],
            "as_of": "January 2026",
            "source": "Damodaran ratings",
            "url": "https://x/r",
        }

    def beta_from_prices(self, ticker):
        return {
            "beta": 1.9,
            "adjusted": 1.6,
            "r2": self.r2,
            "n": 104,
            "start": "2024-11-25",
            "end": "2026-11-20",
            "source": md.PRICE_SOURCE,
        }

    def price_history(self, ticker, rng, interval):
        return {"last": 125.5, "last_date": "2026-11-20", "source": md.PRICE_SOURCE}


def ctx(inputs=None):
    inherited = {
        "brief": {"company": {"ticker": "NVDA"}, "as_of_date": "2026-11-20"},
        "business": {"business_map": {"industry_sic": "3674 Semiconductors"}},
        "forecast": {
            "schedules": {
                "base": {
                    "label": "FY2026A",
                    "debt": 8000.0,
                    "interest_expense": 250.0,
                    "operating_income": 80000.0,
                    "diluted_shares": 24400.0,
                }
            }
        },
    }
    return AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited=inherited, user_inputs=[]),
        current_payload={"inputs": inputs or {}},
    )


def agent(market):
    return ValuationAgent(
        research_methods=lambda s, p: {"error": "offline in tests"},
        fetch_rate=lambda d: None,
        fetch_sic=lambda b: None,
        fetch_facts=lambda b: None,
        market=market,
    )


def test_proposals_from_free_sources_with_labels():
    props = {p.target_path: p for p in agent(FakeMarket()).propose(ctx())}
    assert props["inputs.erp"].proposed_value["value"] == pytest.approx(0.0441)
    assert "Damodaran" in props["inputs.erp"].proposed_value["source"]
    beta = props["inputs.beta"].proposed_value
    assert beta["value"] == 1.6 and "Regression" in beta["source"] and "unofficial" in beta["source"]
    assert "Bottom-up check" in props["inputs.beta"].rationale
    kd = props["inputs.cost_of_debt"]
    assert "AAA" in kd.proposed_value["source"] and "interest expense / debt" in kd.rationale
    assert props["inputs.target_debt_weight"].proposed_value["value"] == pytest.approx(
        0.0259 / 1.0259, abs=1e-4
    )
    sp = props["inputs.share_price"].proposed_value
    assert sp["value"] == 125.5 and "unofficial" in sp["source"]
    assert "inputs.terminal_beta" in props and "inputs.tax_rate" in props


def test_noisy_regression_falls_back_to_bottom_up_beta():
    props = {p.target_path: p for p in agent(FakeMarket(r2=0.05)).propose(ctx())}
    assert props["inputs.beta"].proposed_value["source"].startswith("Bottom-up: Semiconductor")
    assert "too noisy" in props["inputs.beta"].rationale


def test_sourced_inputs_are_left_alone():
    sourced = {
        k: {"value": 1.0, "source": "my terminal"}
        for k in ("erp", "beta", "cost_of_debt", "target_debt_weight", "terminal_beta", "tax_rate")
    }
    sourced["share_price"] = {"value": 120.0, "date": "2026-11-20", "source": "x"}
    props = {p.target_path for p in agent(FakeMarket()).propose(ctx(sourced))}
    assert not props & {"inputs.erp", "inputs.beta", "inputs.cost_of_debt", "inputs.share_price"}


def test_regression_beta_and_rating_maths():
    rm = [0.02 * ((i * 7) % 5 - 2) / 2 for i in range(60)]
    mkt, stk, pm, ps = [], [], 100.0, 50.0
    for i, r in enumerate(rm):
        pm, ps = pm * (1 + r), ps * (1 + 2 * r + 0.001)
        mkt.append((f"d{i:03d}", pm))
        stk.append((f"d{i:03d}", ps))
    pts = stk
    got = md.regression_beta(pts, mkt)
    assert got["beta"] == pytest.approx(2.0, rel=0.05) and got["adjusted"] < got["beta"]
    table = FakeMarket().damodaran_spreads()
    assert md.synthetic_rating(10.0, table)["rating"] == "AAA"
    assert md.synthetic_rating(3.0, table)["rating"] == "A"
    assert md.relever(1.0, 0.5, 0.2) == pytest.approx(1.4)
    assert md.industry_for("3674") == "Semiconductor" and md.industry_for("6798") == "R.E.I.T."


def test_one_pass_uses_the_risk_free_rate_and_price_it_proposes():
    """Nothing is accepted yet on a first run: the cost of debt is this pass's Treasury yield plus the spread,
    and options are counted at this pass's price (treasury stock), not in full for want of one."""
    from tests.unit.stage5.test_sec_bridge import CF

    a = agent(FakeMarket())
    a.fetch_rate = lambda d: (0.0507, "2026-11-20", "US Treasury", "https://x/t")
    a.fetch_facts = lambda b: ("1234", CF)
    props = {p.target_path: p for p in a.propose(ctx())}
    kd = props["inputs.cost_of_debt"].proposed_value
    assert kd["value"] == pytest.approx(0.0507 + 0.004, abs=1e-4) and "5.07%" in kd["source"]
    rows = {i["key"]: i for i in props["inputs.bridge"].proposed_value["dilution"]["items"]}
    assert rows["options"]["value"] == pytest.approx(10 * (1 - 50 / 125.5), abs=0.01)
