"""End to end on a temp database: company -> pre-filled brief -> agent proposals -> review gates."""

from __future__ import annotations

import pytest

from erw.agents.base import AGENTS, AgentContext
from erw.agents.stage1_brief import BriefAgent, brief_from_profile, tidy_name
from erw.agents.stage2_business import BusinessAgent
from erw.agents.stage3_history import HistoryAgent
from erw.domain.models import ClaimType, Decision, StageId, Status
from erw.ingest.company import lookup
from erw.ingest.sec import SecClient
from erw.services import WorkflowError
from tests.unit.ingest.test_sec import FakeSec


@pytest.fixture
def client(tmp_path) -> SecClient:
    return SecClient("Test test@example.com", tmp_path / "cache", fetch=FakeSec(), sleep=lambda s: None)


def test_agents_registered():
    assert {StageId.BRIEF, StageId.BUSINESS, StageId.HISTORY} <= set(AGENTS)


def test_tidy_name():
    assert tidy_name("NVIDIA CORP") == "Nvidia Corp"
    assert tidy_name("COSTCO WHOLESALE CORP /NEW") == "Costco Wholesale Corp"
    assert tidy_name("Apple Inc.") == "Apple Inc."


def _accept_all(wf, run_id, stage):
    for p in wf.current(run_id, stage).proposals:
        if p.decision is None:
            wf.decide_proposal(run_id, stage, p.proposal_id, Decision.ACCEPTED)


def test_full_autofill_flow_keeps_review_gates(wf, runs, client):
    profile = lookup(client, "NVDA")
    run = runs.start("Nvidia", profile.ticker)
    brief = brief_from_profile(profile)
    assert brief["company"] == {"name": "Nvidia Corp", "ticker": "NVDA", "cik": "0001045810"}
    # company + pre-ticked deliverables: everything else is a labelled default, so it can be approved as is
    assert brief["deliverables"] and "deliverables" not in brief["defaults_used"]
    assert brief["question"] == "Is Nvidia Corp (NVDA) attractive to own over the next 12 months?"
    assert {"question", "key_questions", "decision_rules"} <= set(brief["defaults_used"])
    draft = wf.create_draft(run.run_id, StageId.BRIEF, brief, author=BriefAgent.agent_id)
    assert draft.status == Status.DRAFT  # pre-filled, never approved automatically
    wf.approve(run.run_id, StageId.BRIEF)

    # Stage 2: EDGAR profile proposed into business_map
    cur = wf.create_draft(run.run_id, StageId.BUSINESS)
    props = BusinessAgent(client).propose(AgentContext(run.run_id, StageId.BUSINESS, cur.input, cur.payload))
    assert props[0].target_path == "business_map" and props[0].claim_type == ClaimType.REPORTED_FACT
    wf.add_proposals(run.run_id, StageId.BUSINESS, props)
    _accept_all(wf, run.run_id, StageId.BUSINESS)
    payload = wf.current(run.run_id, StageId.BUSINESS).payload
    assert payload["business_map"]["industry_sic"].startswith("3674")
    payload["peer_set_reason"] = "test"
    wf.update_draft(run.run_id, StageId.BUSINESS, payload)
    wf.approve(run.run_id, StageId.BUSINESS)

    # Stage 3: one proposal per line item, each fact with filing evidence
    cur = wf.create_draft(run.run_id, StageId.HISTORY)
    agent = HistoryAgent(client)
    props = agent.propose(AgentContext(run.run_id, StageId.HISTORY, cur.input, cur.payload))
    facts = [p for p in props if p.target_path == "facts[]"]
    assert len(facts) >= 10
    # every figure is a reported fact; every proposal (the gap audit's checks too) cites its source
    assert all(p.claim_type == ClaimType.REPORTED_FACT for p in facts)
    assert all(p.evidence for p in props)
    rev = next(p for p in facts if p.proposed_value[0]["line_item"] == "revenue")
    assert any(e.ref == "0001045810-26-000021" for e in rev.evidence)
    assert any(p.target_path == "flags[]" for p in props)  # EPS restated by the stock split
    wf.add_proposals(run.run_id, StageId.HISTORY, props)
    with pytest.raises(WorkflowError, match="still need a decision"):
        wf.approve(run.run_id, StageId.HISTORY)
    _accept_all(wf, run.run_id, StageId.HISTORY)
    payload = wf.current(run.run_id, StageId.HISTORY).payload
    assert payload["statements_tie"] is True
    revenue = [f for f in payload["facts"] if f["line_item"] == "revenue" and f["period"].startswith("FY")]
    assert revenue[-1]["value"] == 215_938 and revenue[-1]["scale"] == 1_000_000
    assert "0001045810-26-000021" in revenue[-1]["source"]
    approved = wf.approve(run.run_id, StageId.HISTORY)
    assert approved.status == Status.APPROVED

    # running the agent again only proposes what is not already in the output
    cur = wf.create_draft(run.run_id, StageId.HISTORY)
    again = agent.propose(AgentContext(run.run_id, StageId.HISTORY, cur.input, cur.payload))
    assert not [p for p in again if p.target_path == "facts[]"]


def test_brief_agent_proposes_identity(client):
    from erw.domain.models import StageInput

    ctx = AgentContext("r", StageId.BRIEF, StageInput(), {"company": {"ticker": "NVDA"}})
    (p,) = BriefAgent(client).propose(ctx)
    assert p.target_path == "company" and p.proposed_value["cik"] == "0001045810"
    assert BriefAgent(client).propose(AgentContext("r", StageId.BRIEF, StageInput(), {})) == []


def test_start_run_prefills_brief(db_url, monkeypatch, client):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    monkeypatch.setenv("ERW_ANALYST", "test-analyst")
    from app.pages import research
    from app.services import _factory

    _factory.cache_clear()
    monkeypatch.setattr(research, "default_client", lambda: client)
    run, message, found = research.start_run("nvidia")
    assert found and "CIK 0001045810" in message and run.ticker == "NVDA"
    assert research.runs().get(run.run_id).created_by == "test-analyst"  # who started it, as configured
    cur = research.workflow().current(run.run_id, StageId.BRIEF)
    assert cur.status == Status.DRAFT and cur.payload["company"]["ticker"] == "NVDA"
    assert cur.payload["framing"] == "sell_side"  # no earlier brief: sell-side (dress rehearsal 2, gap 9)
    # the analyst picks buy-side in this brief: their next run starts buy-side
    research.workflow().update_draft(run.run_id, StageId.BRIEF, dict(cur.payload, framing="buy_side"))
    again, _, _ = research.start_run("nvidia")
    assert research.workflow().current(again.run_id, StageId.BRIEF).payload["framing"] == "buy_side"

    monkeypatch.setattr(research, "default_client", lambda: SecClient("UA", client.cache_dir, fetch=_down))
    run2, message2, found2 = research.start_run("ZZZZ", "my question")
    assert not found2 and "without public data" in message2 and run2.title == "my question"
    _factory.cache_clear()


def _down(url, headers):
    from erw.ingest.sec import SecError

    raise SecError("Could not reach SEC EDGAR: offline")


def test_history_agent_fills_missing_balance_sheet_years_only(client):
    """A run whose Stage 3 was typed in by hand with only the latest balance sheet (the NVDA demo run)
    gets proposals for the earlier year ends, and not for the cells it already has."""
    from erw.domain.models import StageInput

    src = "10-K FY26 accn 0001045810-26-000021"
    payload = {
        "facts": [
            {
                "line_item": "Total assets",
                "period": "FY26 end (2026-01-25)",
                "value": 206803.0,
                "unit": "USD",
                "scale": 1_000_000,
                "source": src,
                "status": "approved",
            },
            {
                "line_item": "Revenue",
                "period": "FY26",
                "value": 215938.0,
                "unit": "USD",
                "scale": 1_000_000,
                "source": src,
                "status": "approved",
            },
        ]
    }
    inp = StageInput(inherited={"brief": {"company": {"ticker": "NVDA", "cik": "0001045810"}}})
    props = HistoryAgent(client).propose(AgentContext("r", StageId.HISTORY, inp, payload))
    rows = {p.proposed_value[0]["line_item"]: p.proposed_value for p in props if p.target_path == "facts[]"}
    ta_ends = {r["period"] for r in rows["total_assets"]}
    assert "at 2026-01-25" not in ta_ends
    assert {"at 2022-01-30", "at 2023-01-29", "at 2024-01-28", "at 2025-01-26"} <= ta_ends
    assert not any(r["period"] == "FY 2025-01-27..2026-01-25" for r in rows["revenue"])


def test_history_agent_says_when_sec_cannot_be_read(tmp_path):
    """No proposals because EDGAR refused is not the same as "SEC holds nothing for this company": the
    agent proposes nothing (it never fills in from elsewhere) and leaves a note that says why."""
    from erw.domain.models import StageInput
    from erw.ingest.sec import SecError

    def fetch(url: str, headers: dict[str, str]) -> bytes:
        raise SecError(f"SEC returned HTTP 403 for {url}")

    client = SecClient(user_agent="t", cache_dir=tmp_path, min_interval=0, fetch=fetch)
    inp = StageInput(inherited={"brief": {"company": {"ticker": "NVDA", "cik": "0001045810"}}})
    ctx = AgentContext("r", StageId.HISTORY, inp, {})
    assert HistoryAgent(client).propose(ctx) == []
    assert len(ctx.notes) == 1
    assert "could not be read" in ctx.notes[0] and "403" in ctx.notes[0]
