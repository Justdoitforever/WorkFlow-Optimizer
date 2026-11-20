from __future__ import annotations

import pytest
from sqlalchemy import text

from erw.domain.models import Decision, Evidence, Proposal, ReasonCode, StageId, Status, UserInput
from erw.services import WorkflowError, events
from tests.fixtures_payloads import VALID


def approve_stage(wf, run_id, stage, payload=None):
    wf.create_draft(run_id, stage, payload if payload is not None else VALID[stage])
    wf.submit(run_id, stage)
    return wf.approve(run_id, stage)


def approve_through(wf, run_id, last):
    return {s: approve_stage(wf, run_id, s) for s in StageId if s <= last}


@pytest.fixture
def run_id(runs):
    return runs.start("COST new idea", "COST").run_id


def test_stage_needs_upstream_approved(wf, run_id):
    with pytest.raises(WorkflowError):
        wf.create_draft(run_id, StageId.BUSINESS)


def test_approved_output_becomes_next_inherited_input(wf, run_id):
    approve_stage(wf, run_id, StageId.BRIEF)
    approve_stage(wf, run_id, StageId.BUSINESS)
    draft = wf.create_draft(run_id, StageId.HISTORY)
    assert draft.input.inherited["brief"]["company"]["ticker"] == "COST"
    assert draft.input.inherited["business"]["peers"][0]["ticker"] == "WMT"
    assert len(draft.parent_output_ids) == 2


def test_approval_rule_blocks(wf, run_id):
    wf.create_draft(run_id, StageId.BRIEF)  # empty brief: everything defaults except the company
    with pytest.raises(WorkflowError, match="company needs a ticker or CIK"):
        wf.approve(run_id, StageId.BRIEF)


def test_editing_approved_upstream_marks_all_downstream_stale(wf, run_id):
    approve_through(wf, run_id, StageId.FORECAST)
    wf.create_draft(run_id, StageId.VALUATION)  # started, not approved
    edited = {**VALID[StageId.BRIEF], "horizon": "24 months"}
    wf.edit_approved(run_id, StageId.BRIEF, edited, note="longer horizon")
    for s in (StageId.BUSINESS, StageId.HISTORY, StageId.FORECAST, StageId.VALUATION):
        assert wf.status(run_id, s) == Status.STALE
        assert "Stage 1 changed" in wf.current(run_id, s).note
    assert wf.status(run_id, StageId.VIEW) == "not_started"
    # nothing was recomputed: the stale forecast still shows its old inherited brief
    assert wf.current(run_id, StageId.FORECAST).input.inherited["brief"]["horizon"] == "12 months"


def test_stale_stage_cannot_be_approved_or_feed_downstream(wf, run_id):
    approve_through(wf, run_id, StageId.HISTORY)
    wf.edit_approved(run_id, StageId.BUSINESS, {**VALID[StageId.BUSINESS], "moat": "scale"}, note="moat")
    with pytest.raises(WorkflowError):
        wf.approve(run_id, StageId.HISTORY)
    with pytest.raises(WorkflowError):
        wf.create_draft(run_id, StageId.FORECAST)


def test_reapprove_unchanged_clears_stale(wf, run_id):
    approve_through(wf, run_id, StageId.HISTORY)
    new_business = wf.edit_approved(
        run_id, StageId.BUSINESS, {**VALID[StageId.BUSINESS], "moat": "scale"}, note="moat"
    )
    out = wf.reapprove_unchanged(run_id, StageId.HISTORY, note="moat does not change history")
    assert out.status == Status.APPROVED
    assert new_business.output_id in out.parent_output_ids
    assert wf.status(run_id, StageId.HISTORY) == Status.APPROVED


def test_rerun_on_new_inputs_pulls_new_upstream(wf, run_id):
    approve_through(wf, run_id, StageId.BUSINESS)
    wf.edit_approved(run_id, StageId.BRIEF, {**VALID[StageId.BRIEF], "horizon": "24 months"}, note="horizon")
    draft = wf.rerun_on_new_inputs(run_id, StageId.BUSINESS)
    assert draft.status == Status.DRAFT
    assert draft.input.inherited["brief"]["horizon"] == "24 months"
    wf.approve(run_id, StageId.BUSINESS)
    assert wf.status(run_id, StageId.BUSINESS) == Status.APPROVED


def test_proposals_gate_and_feedback_log(wf, run_id, session_factory):
    seen = []
    events.subscribe(seen.append)
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    ev = Evidence(source_type="10-K", ref="0000909832-25-000001", locator="Item 1")
    p1 = Proposal(agent_id="brief_agent", target_path="horizon", proposed_value="6 months", evidence=[ev])
    p2 = Proposal(agent_id="brief_agent", target_path="company.name", proposed_value="Costco Corp")
    wf.add_proposals(run_id, StageId.BRIEF, [p1, p2])
    with pytest.raises(WorkflowError, match="still need a decision"):
        wf.approve(run_id, StageId.BRIEF)
    wf.decide_proposal(run_id, StageId.BRIEF, p1.proposal_id, Decision.ACCEPTED)
    out = wf.decide_proposal(
        run_id,
        StageId.BRIEF,
        p2.proposal_id,
        Decision.EDITED,
        edited_value="Costco Wholesale",
        reason_code=ReasonCode.WRONG_NUMBER,
    )
    assert out.payload["horizon"] == "6 months"
    assert out.payload["company"]["name"] == "Costco Wholesale"
    assert ev.evidence_id in out.evidence_ids
    wf.approve(run_id, StageId.BRIEF)
    with session_factory() as s:
        rows = s.execute(text("SELECT decision, reason_code FROM feedback_log ORDER BY decided_at")).all()
    assert [r[0] for r in rows] == ["accepted", "edited"]
    assert [e.action for e in seen] == ["accepted", "edited", "approved"]


def test_send_back_then_new_draft(wf, run_id, session_factory):
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    wf.submit(run_id, StageId.BRIEF)
    wf.send_back(run_id, StageId.BRIEF, "criteria not measurable", reason_code=ReasonCode.BAD_JUDGMENT)
    assert wf.status(run_id, StageId.BRIEF) == Status.SENT_BACK
    draft = wf.create_draft(run_id, StageId.BRIEF)
    assert draft.version == 2 and draft.payload == VALID[StageId.BRIEF]
    assert [v.status for v in wf.history(run_id, StageId.BRIEF)] == [Status.SUPERSEDED, Status.DRAFT]
    with session_factory() as s:
        assert s.execute(text("SELECT decision FROM feedback_log")).scalar() == "sent_back"


def test_user_inputs_carry_across_versions(wf, run_id):
    wf.add_user_input(run_id, StageId.BRIEF, UserInput(kind="url", content="https://investor.costco.com"))
    wf.update_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    wf.approve(run_id, StageId.BRIEF)
    wf.create_draft(run_id, StageId.BUSINESS)
    wf.add_user_input(run_id, StageId.BUSINESS, UserInput(kind="chat", content="focus on membership fees"))
    wf.edit_approved(run_id, StageId.BRIEF, {**VALID[StageId.BRIEF], "horizon": "3 years"}, note="h")
    draft = wf.rerun_on_new_inputs(run_id, StageId.BUSINESS)
    assert [u.content for u in draft.input.user_inputs] == ["focus on membership fees"]


def test_versions_are_frozen_and_never_deleted(wf, run_id, session_factory):
    out = approve_stage(wf, run_id, StageId.BRIEF)
    with session_factory() as s:
        with pytest.raises(Exception, match="frozen"):
            s.execute(
                text("UPDATE stage_output SET payload_json='{}' WHERE output_id=:i"), {"i": out.output_id}
            )
        s.rollback()
        with pytest.raises(Exception, match="never deleted"):
            s.execute(text("DELETE FROM stage_output WHERE output_id=:i"), {"i": out.output_id})


def test_full_run_to_stage_6(wf, run_id, session_factory):
    from erw.services.coverage import completed_runs

    approve_through(wf, run_id, StageId.VIEW)
    view = wf.approved(run_id, StageId.VIEW)
    assert set(view.input.inherited) == {"brief", "business", "history", "forecast", "valuation"}
    assert [r.run_id for r in completed_runs(session_factory)] == [run_id]


def test_view_blocks_claims_without_evidence(wf, run_id):
    approve_through(wf, run_id, StageId.VALUATION)
    wf.create_draft(
        run_id, StageId.VIEW, {"claims": [{"text": "Margins will expand", "claim_type": "reported_fact"}]}
    )
    with pytest.raises(WorkflowError, match="no evidence"):
        wf.approve(run_id, StageId.VIEW)
