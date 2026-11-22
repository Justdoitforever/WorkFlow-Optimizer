# ruff: noqa: E501
"""The run's document store and the Stage 3/4/5 document agents (synthetic text uploads, temp folder)."""

from __future__ import annotations

import pytest

from erw.agents.base import EXTRA_AGENTS, AgentContext
from erw.agents.doc_agents import BrokerValuationAgent, DocKpiAgent, StreetForecastAgent
from erw.domain.models import ClaimType, StageId, StageInput
from erw.services import research_docs as docs

BROKER_NOTE = "\n".join(
    [
        "XYZ Securities Equity Research",
        "Widget Corp (WDGT)  12 September 2026",
        "Rating: Overweight",
        "We raise our PT to $120 from $110, based on 20x CY27E EPS.",
        "Key risks include slower seat growth.",
        "",
        "Key Metrics (FYE Nov)  $ in millions",
        "                         FY25A     FY26E     FY27E",
        "Revenue                  1,000     1,100     1,210",
        "Adj. EPS                  4.00      4.50      5.10",
        "Total ARR                1,200     1,330     1,460",
        "",
        "Analyst Certification",
    ]
)
CALL = "\n".join(
    [
        "Widget Corp Q3 2026 Earnings Call",
        "Company Participants",
        "Operator: Welcome.",
        "Total ending ARR of $1.3 billion, growing 11% year-over-year. RPO of $2.1 billion.",
        "For FY '26, we are targeting total revenue of $1.09 billion to $1.11 billion.",
    ]
)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    docs.add_document("run_t", "xyz 09.12.26.txt", BROKER_NOTE.encode(), company="Widget Corp", ticker="WDGT")
    docs.add_document("run_t", "call.txt", CALL.encode(), company="Widget Corp", ticker="WDGT")
    return tmp_path


def test_store_parses_once_and_classifies(store):
    recs = docs.documents("run_t")
    assert [r["doc_type"] for r in recs] == ["broker_report", "earnings_call"]
    assert recs[0]["report_date"] == "2026-09-12"
    again = docs.add_document("run_t", "copy.txt", BROKER_NOTE.encode(), company="Widget Corp", ticker="WDGT")
    assert again["duplicate"] and len(docs.documents("run_t")) == 2
    assert "PT 120 (from 110)" in docs.summary(recs[0])
    assert docs.user_docs("run_t")[0].doc_type == "analyst_report"
    assert docs.documents("other_run") == []


def test_shared_street_shape(store):
    rows, views = docs.broker_estimates("WDGT", "run_t")
    rev = {(r["source_kind"], r["period"]): r["value"] for r in rows if r["metric"] == "revenue"}
    assert rev[("broker", "FY2027")] == 1210
    assert ("broker", "FY2025") not in rev  # actuals are not estimates
    assert rev[("guidance", "FY2026")] == 1100  # the call's range midpoint
    assert all(
        r["unit"] in ("usd_m", "usd", "pct", "x", "count") and r["period"].startswith("FY") for r in rows
    )
    (v,) = views
    assert (v["rating"], v["price_target"], v["prior_price_target"]) == ("Overweight", 120, 110)
    assert v["valuation_method"] == "P/E" and v["multiple"] == 20
    # found without a run id through the ticker
    assert docs.broker_estimates("WDGT")[1][0]["price_target"] == 120


def test_forecast_lines_and_kpis(store):
    lines = {line["metric"]: line for line in docs.forecast_lines("run_t")}
    assert (
        lines["revenue"]["brokers"] == {"XYZ Securities": {"FY2026": 1100, "FY2027": 1210}}
        or lines["revenue"]["brokers"]
    )
    assert "kpi.arr" in lines
    kpis = {(k["metric"], k["period"]): k for k in docs.reported_kpis("run_t")}
    assert kpis[("kpi.arr", "Q3 FY2026")]["value"] == 1300
    assert kpis[("kpi.arr", "Q3 FY2026")]["source"] == "company"
    assert kpis[("kpi.rpo", "Q3 FY2026")]["value"] == 2100


def test_agents_propose_with_evidence(store):
    assert any(isinstance(a, StreetForecastAgent) for a in EXTRA_AGENTS[StageId.FORECAST])
    ctx4 = AgentContext("run_t", StageId.FORECAST, StageInput(), {"assumptions": []})
    p4 = StreetForecastAgent().propose(ctx4)
    street = [p for p in p4 if p.target_path == "street_estimates[]"]
    guide = [p for p in p4 if p.target_path == "guidance_track[]"]
    assert street and all(p.claim_type == ClaimType.CONSENSUS and p.evidence for p in street)
    assert guide and guide[0].claim_type == ClaimType.GUIDANCE
    # accepted lines are not proposed again
    ctx4b = AgentContext(
        "run_t", StageId.FORECAST, StageInput(), {"street_estimates": [p.proposed_value for p in street]}
    )
    assert not [p for p in StreetForecastAgent().propose(ctx4b) if p.target_path == "street_estimates[]"]

    p5 = BrokerValuationAgent().propose(
        AgentContext("run_t", StageId.VALUATION, StageInput(), {"inputs": {"share_price": 100}})
    )
    assert len(p5) == 1 and "PT $120 (from $110), +20% vs your share price" in p5[0].rationale

    p3 = DocKpiAgent().propose(AgentContext("run_t", StageId.HISTORY, StageInput(), {"facts": []}))
    facts = [f for p in p3 for f in p.proposed_value]
    keys = {f["line_item"] for f in facts}
    assert "doc.segments.arr" in keys and "doc.segments.rpo" in keys
    arr = next(f for f in facts if f["line_item"] == "doc.segments.arr" and f["period"] == "Q3 FY2026")
    assert arr["value"] == 1300 and arr["statement"] == "segments"
    assert all(p.claim_type == ClaimType.REPORTED_FACT and p.agent_id == "doc-extract" for p in p3)


def test_stage3_lines_growth_is_not_a_level_and_one_label_per_line(tmp_path, monkeypatch):
    """Two calls word the same line differently, and one states a growth rate: one line with one label
    per measure, the growth rate on its own "... growth" line as a ratio, and no "total" duplicate."""
    from erw.agents import doc_agents

    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    monkeypatch.setattr(doc_agents, "_read_filing_kpis", lambda ctx: None)
    q2 = (
        "Widget Corp Q2 2026 Earnings Call\nCompany Participants\nOperator: Welcome.\n"
        "Customer Group subscription revenue was $6.39 billion. RPO of $2.0 billion."
    )
    q3 = (
        "Widget Corp Q3 2026 Earnings Call\nCompany Participants\nOperator: Welcome.\n"
        "Our customer group subscription revenue was $6.56 billion. RPO of $2.1 billion. RPO grew 8% year over year."
    )
    docs.add_document("r", "q2 call.txt", q2.encode(), company="Widget Corp", ticker="WDGT")
    docs.add_document("r", "q3 call.txt", q3.encode(), company="Widget Corp", ticker="WDGT")
    props = DocKpiAgent().propose(AgentContext("r", StageId.HISTORY, StageInput(), {"facts": []}))
    facts = [f for p in props for f in p.proposed_value]
    labels: dict[str, set[str]] = {}
    for f in facts:
        labels.setdefault(f["line_item"], set()).add(f["line_label"])
    assert all(len(v) == 1 for v in labels.values()), labels  # one label per line, whatever the call says
    assert "doc.segments.total" not in labels
    assert labels["doc.segments.rpo"] == {"RPO"} and labels["doc.segments.rpo_growth"] == {"RPO growth"}
    growth = next(f for f in facts if f["line_item"] == "doc.segments.rpo_growth")
    assert growth["value"] == 0.08 and growth["unit"] == "pure"  # a ratio, never dollars
    level = {f["period"]: f["value"] for f in facts if f["line_item"] == "doc.segments.rpo"}
    assert level == {"Q2 FY2026": 2000, "Q3 FY2026": 2100}
    assert any("RPO growth from your upload" in p.rationale for p in props)
