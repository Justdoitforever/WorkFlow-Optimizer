"""Running an agent again: items matched by key, not re-proposed (dress rehearsal 2, gap 8).

The Stage 6 agent gives each exhibit a new id and each broker claim a new evidence id on every run, so
a second run used to add the same 14 exhibits, the claims and the market view as new pending items."""

from __future__ import annotations

import pytest

from erw.agents.base import AGENTS, EXTRA_AGENTS, AgentContext
from erw.agents.doc_agents_flow import DocReportAgent
from erw.agents.stage6_view import ViewAgent
from erw.domain.models import ClaimType, Decision, Proposal, ReasonCode, StageId, new_id
from erw.services import agent_runs as ar
from tests.fixtures_payloads import VALID


class FakeReportAgent:
    """Proposes like the Stage 6 agents: generated ids in the value, keyed items, a single-value field.
    Run on Stage 2 here, which needs only Stage 1 approved."""

    agent_id = "fake-report"
    stage = StageId.BUSINESS
    item_keys = {"exhibits": ("chart",), "claims": ("text",)}
    generated_fields = {"exhibits": ("id",), "claims": ("evidence_ids",)}

    def __init__(self) -> None:
        self.market_view = "Street targets average $400."
        self.revenue_section = "sec_business"
        self.claim = "UBS rates the stock Buy."

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        def p(path, value):
            return Proposal(
                agent_id=self.agent_id,
                target_path=path,
                proposed_value=value,
                claim_type=ClaimType.AI_GENERATED,
            )

        return [
            p("exhibits[]", {"id": new_id("ex"), "chart": "price", "section_id": "sec_front"}),
            p("exhibits[]", {"id": new_id("ex"), "chart": "revenue", "section_id": self.revenue_section}),
            p("claims[]", {"text": self.claim, "evidence_ids": [new_id("ev")]}),
            p("market_view", self.market_view),
        ]


@pytest.fixture
def setup(wf, runs, monkeypatch):
    run_id = runs.start("ADBE idea", "ADBE").run_id
    agent = FakeReportAgent()
    monkeypatch.setitem(AGENTS, StageId.BUSINESS, agent)
    monkeypatch.setitem(EXTRA_AGENTS, StageId.BUSINESS, [])
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    wf.submit(run_id, StageId.BRIEF)
    wf.approve(run_id, StageId.BRIEF)
    return run_id, agent


def _pending(wf, run_id):
    return [p for p in wf.current(run_id, StageId.BUSINESS).proposals if p.decision is None]


def test_a_second_run_adds_nothing_when_nothing_changed(wf, setup):
    run_id, _ = setup
    ar.run_agent(wf, run_id, StageId.BUSINESS)
    first = {p.proposal_id for p in _pending(wf, run_id)}
    msg, info = ar.run_agent(wf, run_id, StageId.BUSINESS)
    assert info.proposals == 0 and "4 already waiting" in msg
    assert {p.proposal_id for p in _pending(wf, run_id)} == first


def test_changed_content_updates_the_waiting_proposal(wf, setup):
    run_id, agent = setup
    ar.run_agent(wf, run_id, StageId.BUSINESS)
    mv = next(p for p in _pending(wf, run_id) if p.target_path == "market_view")
    agent.market_view = "Street targets average $420."
    msg, info = ar.run_agent(wf, run_id, StageId.BUSINESS)
    assert info.proposals == 0 and "1 waiting proposal(s) updated" in msg
    pending = _pending(wf, run_id)
    assert len(pending) == 4
    now = next(p for p in pending if p.target_path == "market_view")
    assert now.proposal_id == mv.proposal_id and now.proposed_value == "Street targets average $420."


def test_decided_items_stay_decided_unless_their_content_changed(wf, setup):
    run_id, agent = setup
    ar.run_agent(wf, run_id, StageId.BUSINESS)
    props = wf.current(run_id, StageId.BUSINESS).proposals
    revenue = next(
        p for p in props if p.target_path == "exhibits[]" and p.proposed_value["chart"] == "revenue"
    )
    claim = next(p for p in props if p.target_path == "claims[]")
    wf.decide_proposal(
        run_id, StageId.BUSINESS, revenue.proposal_id, Decision.REJECTED, reason_code=ReasonCode.OFF_SCOPE
    )
    wf.decide_proposal(run_id, StageId.BUSINESS, claim.proposal_id, Decision.ACCEPTED)

    msg, info = ar.run_agent(wf, run_id, StageId.BUSINESS)
    assert info.proposals == 0  # the rejected exhibit stays rejected, the accepted claim is not repeated
    assert "rejected the same value before" in msg

    agent.revenue_section = "sec_estimates"  # the underlying content changed: proposed again
    msg, info = ar.run_agent(wf, run_id, StageId.BUSINESS)
    assert info.proposals == 1
    back = [
        p
        for p in _pending(wf, run_id)
        if p.target_path == "exhibits[]" and p.proposed_value["chart"] == "revenue"
    ]
    assert len(back) == 1 and back[0].proposed_value["section_id"] == "sec_estimates"


def test_items_without_keys_still_match_by_whole_value():
    a = Proposal(agent_id="x", target_path="facts[]", proposed_value={"metric": "rev", "period": "FY24"})
    b = Proposal(agent_id="x", target_path="facts[]", proposed_value={"metric": "rev", "period": "FY25"})
    assert ar.item_key(a) != ar.item_key(b)  # two facts for one metric are two items, not one changed
    m = ar.match_existing([b], [a])
    assert m.fresh == [b] and not m.refresh


def test_the_stage6_agents_name_their_item_keys():
    assert ViewAgent.item_keys["exhibits"] == ("chart",) and "id" in ViewAgent.generated_fields["exhibits"]
    assert DocReportAgent.item_keys["claims"] == ("text",)
    assert "evidence_ids" in DocReportAgent.generated_fields["claims"]


def test_unsaved_stage1_edits_are_kept_when_a_proposal_is_decided(wf, runs):
    """Dress rehearsal 2, gap 9: accepting a Stage 1 proposal redrew the form from the saved draft."""
    import json

    from app.components import agent_panel as ap

    run_id = runs.start("ADBE idea", "ADBE").run_id
    saved = wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    typed = dict(saved.payload, question="What does the market miss about Firefly?")
    text = json.dumps(typed)
    assert ap.unsaved_payload(StageId.BRIEF, text, saved) == typed
    assert ap.unsaved_payload(StageId.BRIEF, json.dumps(saved.payload), saved) is None  # nothing typed
    assert ap.unsaved_payload(StageId.BRIEF, "{not json", saved) is None
    assert ap.unsaved_payload(StageId.HISTORY, text, saved) is None  # raw JSON boxes: Save draft
    approved = wf.approve(run_id, StageId.BRIEF)
    assert ap.unsaved_payload(StageId.BRIEF, text, approved) is None  # never written into an approved one
