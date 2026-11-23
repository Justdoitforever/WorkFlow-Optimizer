"""Stage approval, as the analyst meets it: the checklist, the one next step, the one-click approval for
an analyst working alone, the "earlier stage isn't approved" message, and the stage tabs' state.

The review gate itself is not relaxed anywhere here: several tests assert that what the checklist calls
"ready" is exactly what ``StageWorkflow.approve`` accepts, on every stage.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.components import agent_dropdown, next_step
from app.components.stage_info import CHECK_PILL, info_pills
from app.components.stage_panel import ACTIONS, gate_view, panel
from app.pages import research
from erw.db.tables import FeedbackLogRow
from erw.domain.models import Decision, Proposal, StageId, Status
from erw.domain.stages import STAGES
from erw.domain.stages.base import OTHER_CHECK, RuleCheck, rule_checklist
from erw.services import StageWorkflow, WorkflowError, events
from erw.services import readiness as rd
from erw.services.approvals import blockers
from tests.fixtures_payloads import VALID


@pytest.fixture
def run_id(runs):
    return runs.start("COST new idea", "COST").run_id


def text_of(node) -> str:
    return json.dumps(node, default=lambda c: c.to_plotly_json())


def approve_through(wf, run_id, last):
    for s in StageId:
        if s <= last:
            wf.create_draft(run_id, s, VALID[s])
            wf.approve_stage(run_id, s)


def suggest(wf, run_id, stage, n=2):
    props = [
        Proposal(agent_id="test", target_path="peer_set_reason", proposed_value=f"reason {i}", rationale="r")
        for i in range(n)
    ]
    wf.add_proposals(run_id, stage, props)
    return [p.proposal_id for p in props]


# ------------------------------------------------------------------ the checklist
def test_every_stage_words_its_rule_as_requirements():
    for stage, spec in STAGES.items():
        assert len(spec.checks) >= 2, stage
        assert all(isinstance(c, RuleCheck) and c.label for c in spec.checks)
        # a passing payload: every requirement is shown, and shown as met
        items = spec.checklist(spec.approval_issues(VALID[stage]))
        assert [i.label for i in items] == [c.label for c in spec.checks]
        assert all(i.done for i in items), stage


def test_every_issue_lands_on_exactly_one_item():
    """Nothing that blocks approval can be missing from the checklist, whatever its wording."""
    checks = (RuleCheck("Peers", ("peer set",)), RuleCheck("Drivers", ("driver '",)))
    issues = ["driver 'Traffic' needs a definition and a source", "something new and unforeseen"]
    items = rule_checklist(checks, issues)
    assert [(i.label, i.done) for i in items] == [("Peers", True), ("Drivers", False), (OTHER_CHECK, False)]
    assert sorted(x for i in items for x in i.issues) == sorted(issues)
    for stage, spec in STAGES.items():  # the real stages, on an empty draft
        found = spec.approval_issues(spec.empty_payload())
        assert sorted(x for i in spec.checklist(found) for x in i.issues) == sorted(found), stage


def test_stage_issues_are_grouped_under_the_right_requirement():
    spec = STAGES[StageId.BUSINESS]
    payload = {
        "peers": [{"ticker": "WMT"}],
        "kpis": [{"name": "Renewal"}, {"name": "Traffic"}],
        "driver_tree": [{"name": "Members"}],
    }
    by_label = {i.label: i for i in spec.checklist(spec.approval_issues(payload))}
    assert len(by_label["Every KPI has a definition and a data source"].issues) == 2
    assert len(by_label["Every driver has a definition and a data source"].issues) == 1
    assert not any("peer" in label.lower() for label in by_label)  # a thin peer set never blocks
    brief = STAGES[StageId.BRIEF]
    labels = {i.label: i.done for i in brief.checklist(brief.approval_issues({}))}
    assert labels["The company has a ticker or CIK"] is False
    assert OTHER_CHECK not in labels


def test_checklist_states_follow_the_draft(wf, run_id):
    stage = StageId.BRIEF
    assert rd.readiness(wf, run_id, stage).state == rd.NOT_STARTED

    wf.create_draft(run_id, stage, {"deliverables": ["memo"]})  # no company yet
    r = rd.readiness(wf, run_id, stage)
    assert r.state == rd.DRAFT and r.summary() == f"{r.done} of {r.total} done"
    todo = [i for i in r.items if not i.done]
    assert [i.label for i in todo] == ["The company has a ticker or CIK: 1 to fix"]
    assert todo[0].detail == ["company needs a ticker or CIK"] and todo[0].fix == rd.FIX_WORK

    wf.update_draft(run_id, stage, VALID[stage])
    ids = suggest(wf, run_id, stage, 3)
    r = rd.readiness(wf, run_id, stage)
    assert r.state == rd.DRAFT and r.pending_suggestions == 3
    waiting = next(i for i in r.items if i.key == "suggestions")
    assert waiting.label == "3 suggestions still to review" and waiting.fix == rd.FIX_SUGGESTIONS

    wf.decide_proposals(run_id, stage, ids[:2], Decision.REJECTED)
    assert rd.readiness(wf, run_id, stage).pending_suggestions == 1
    wf.decide_proposal(run_id, stage, ids[2], Decision.REJECTED)  # the last one
    r = rd.readiness(wf, run_id, stage)
    assert r.state == rd.READY and r.summary() == "Ready to approve"
    assert next(i for i in r.items if i.key == "suggestions").label == "All 3 suggestions reviewed"

    wf.approve_stage(run_id, stage)
    r = rd.readiness(wf, run_id, stage)
    assert (r.state, r.summary()) == (rd.APPROVED, "Approved")


def test_ready_means_exactly_what_approve_accepts(wf, run_id):
    """The checklist and the gate read the same checks, on every stage: "ready" approves, "draft" is
    refused with the issues the checklist lists."""
    for stage in StageId:
        wf.create_draft(run_id, stage, STAGES[stage].empty_payload())
        r = rd.readiness(wf, run_id, stage)
        cur = wf.current(run_id, stage)
        found = blockers(stage, cur.payload, cur.input.inherited, 0)
        assert sorted(d for i in r.items for d in i.detail) == sorted(found.issues), stage
        if r.state == rd.DRAFT:
            with pytest.raises(WorkflowError, match="Approval blocked"):
                wf.approve_stage(run_id, stage)
            assert wf.status(run_id, stage) == Status.DRAFT  # a refused approval leaves the draft a draft
            wf.update_draft(run_id, stage, VALID[stage])
        assert rd.readiness(wf, run_id, stage).state == rd.READY, stage
        wf.approve_stage(run_id, stage)
        assert wf.status(run_id, stage) == Status.APPROVED


def test_out_of_date_and_sent_back_are_states_of_their_own(wf, run_id):
    approve_through(wf, run_id, StageId.BUSINESS)
    wf.create_draft(run_id, StageId.HISTORY, VALID[StageId.HISTORY])
    wf.edit_approved(run_id, StageId.BRIEF, {**VALID[StageId.BRIEF], "horizon": "24 months"}, note="longer")
    for stage in (StageId.BUSINESS, StageId.HISTORY):
        r = rd.readiness(wf, run_id, stage)
        assert r.state == rd.STALE and "Stage 1 changed" in r.note
        headline, hint, _ = next_step.step(r)
        assert "Stage 1 changed" in headline and "re-approve" in hint
    wf.create_draft(run_id, StageId.BUSINESS)
    wf.send_back(run_id, StageId.BUSINESS, "peers are wrong")
    r = rd.readiness(wf, run_id, StageId.BUSINESS)
    assert r.state == rd.SENT_BACK and next_step.step(r)[0] == "Sent back: peers are wrong"


# ------------------------------------------------------------------ one click for a solo analyst
def test_one_click_approval_records_both_steps(wf, run_id, session_factory):
    seen = []
    events.subscribe(seen.append)
    assert wf.solo
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    out = wf.approve_stage(run_id, StageId.BRIEF, note="looks right")
    assert out.status == Status.APPROVED and out.approved_by == "tester" and out.approved_at is not None
    assert [e.action for e in seen] == ["submitted", "approved"]
    assert {e.output_id for e in seen} == {out.output_id}
    with session_factory() as s:
        rows = s.scalars(select(FeedbackLogRow).where(FeedbackLogRow.output_id == out.output_id)).all()
    assert sorted(r.decision for r in rows) == ["approved", "submitted"]
    assert next(r for r in rows if r.decision == "approved").note == "looks right"


def test_one_click_approval_skips_no_check(wf, run_id):
    seen = []
    events.subscribe(seen.append)
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    ids = suggest(wf, run_id, StageId.BRIEF, 1)
    with pytest.raises(WorkflowError, match="still need a decision"):
        wf.approve_stage(run_id, StageId.BRIEF)
    assert wf.status(run_id, StageId.BRIEF) == Status.DRAFT and seen == []  # nothing half-recorded
    wf.decide_proposal(run_id, StageId.BRIEF, ids[0], Decision.REJECTED)
    wf.update_draft(run_id, StageId.BRIEF, {})
    with pytest.raises(WorkflowError, match="company needs a ticker or CIK"):
        wf.approve_stage(run_id, StageId.BRIEF)
    assert wf.status(run_id, StageId.BRIEF) == Status.DRAFT
    with pytest.raises(WorkflowError):  # nothing to approve on a stage with no draft
        wf.approve_stage(run_id, StageId.BUSINESS)
    # and a later stage still gets nothing from a stage that is not approved
    with pytest.raises(WorkflowError, match="Stage 1 isn't approved yet"):
        wf.create_draft(run_id, StageId.BUSINESS)


def test_one_click_approval_keeps_stale_marking(wf, run_id):
    approve_through(wf, run_id, StageId.HISTORY)
    wf.create_draft(run_id, StageId.BRIEF, {**VALID[StageId.BRIEF], "horizon": "24 months"})
    wf.approve_stage(run_id, StageId.BRIEF)
    assert wf.status(run_id, StageId.BUSINESS) == Status.STALE
    assert wf.status(run_id, StageId.HISTORY) == Status.STALE


def test_a_separate_reviewer_keeps_two_steps(session_factory, run_id):
    events.clear()
    wf = StageWorkflow(session_factory, analyst="ana", reviewer="rev")
    assert not wf.solo and StageWorkflow(session_factory, analyst="ana", reviewer="ana").solo
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    ready = rd.readiness(wf, run_id, StageId.BRIEF)
    assert (
        next_step.step(ready, solo=False, reviewer="rev")[0] == "All checks done. Submit Stage 1 for review."
    )
    wf.submit(run_id, StageId.BRIEF)
    waiting = rd.readiness(wf, run_id, StageId.BRIEF)
    assert waiting.state == rd.IN_REVIEW
    assert "Waiting for rev" in next_step.step(waiting, solo=False, reviewer="rev")[0]
    assert wf.approve(run_id, StageId.BRIEF).approved_by == "rev"


def test_the_approve_button_is_one_click_only_when_solo(wf, run_id, session_factory):
    args = (None, None, "", None, None, None, None, False)
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    msg = research._do(wf, "approve", run_id, StageId.BRIEF, *args)
    assert msg.startswith("Stage 1 approved: Stage 2 can use it now.")
    two = StageWorkflow(session_factory, analyst="ana", reviewer="rev")
    two.create_draft(run_id, StageId.BUSINESS, VALID[StageId.BUSINESS])
    assert "rev approves it" in research._do(two, "submit", run_id, StageId.BUSINESS, *args)
    assert two.status(run_id, StageId.BUSINESS) == Status.IN_REVIEW
    research._do(two, "approve", run_id, StageId.BUSINESS, *args)
    assert two.status(run_id, StageId.BUSINESS) == Status.APPROVED


# ------------------------------------------------------------------ the next step, in plain words
def test_next_step_sentences(wf, run_id):
    stage = StageId.BRIEF
    wf.create_draft(run_id, stage, VALID[stage])
    ids = suggest(wf, run_id, stage, 2)
    headline, hint, links = next_step.step(rd.readiness(wf, run_id, stage))
    assert headline == "Review the remaining 2 suggestions."
    assert hint.startswith(next_step.ACCEPT_VS_APPROVE)  # accept is not approve, said where it matters
    assert 'data-erw-fix": "agent"' in text_of(links)
    wf.decide_proposals(run_id, stage, ids, Decision.REJECTED)
    headline, hint, _ = next_step.step(rd.readiness(wf, run_id, stage))
    assert headline == "All checks done. Approve Stage 1 to continue."
    assert "Stage 2 can use it only after that" in hint
    wf.approve_stage(run_id, stage)
    headline, _, links = next_step.step(rd.readiness(wf, run_id, stage))
    assert headline == "Stage 2 can use it now."
    assert "Continue to Stage 2" in text_of(links) and 'data-erw-goto": "2"' in text_of(links)
    # one peer is enough to approve (competitors may be private); a KPI without a source is not
    wf.update_draft(run_id, StageId.BUSINESS, {"peers": [{"ticker": "WMT"}], "kpis": [{"name": "Renewal"}]})
    headline, _, links = next_step.step(rd.readiness(wf, run_id, StageId.BUSINESS))
    assert headline == "1 thing left before you can approve."
    assert 'data-erw-fix": "checklist"' in text_of(links)


def test_the_bar_is_drawn_from_the_same_state_on_every_stage(wf, run_id):
    approve_through(wf, run_id, StageId.VALUATION)
    for stage in StageId:
        cur = wf.current(run_id, stage)
        bar = text_of(gate_view(stage, cur, cur.payload if cur else {}, run_id, wf))
        want = rd.NOT_STARTED if stage == StageId.VIEW else rd.APPROVED
        assert f'"data-state": "{want}"' in bar and "Approval checklist" in bar, stage
        assert STAGES[stage].approval_rule in bar  # the rule's own sentence stays, under the checklist
    assert gate_view(StageId.BRIEF, None, {}) == []  # no run open
    # a caller with the version but no database at hand (the stage pages) gets the same bar
    cur = wf.current(run_id, StageId.BRIEF)
    assert text_of(gate_view(StageId.BRIEF, cur, cur.payload)) == text_of(
        gate_view(StageId.BRIEF, cur, cur.payload, run_id, wf)
    )


def test_checklist_view_marks_done_and_links_what_is_left(wf, run_id):
    wf.create_draft(run_id, StageId.BRIEF, {"deliverables": ["memo"]})
    suggest(wf, run_id, StageId.BRIEF, 1)
    r = rd.readiness(wf, run_id, StageId.BRIEF)
    shown = text_of(next_step.checklist_view(r))
    assert f"Approval checklist: {r.done} of {r.total} done" in shown
    assert shown.count("erw-apv-todo") == 2 and shown.count("erw-apv-done") == r.total - 2
    assert "company needs a ticker or CIK" in shown
    assert 'data-erw-fix": "work"' in shown and 'data-erw-fix": "agent"' in shown


def test_stage_layout_has_the_bar_its_buttons_and_the_header_summary(monkeypatch):
    assert "approve-up" in ACTIONS and "approve-up" in research.STAGE_ACTIONS
    for stage, spec in STAGES.items():
        layout = text_of(panel(stage))
        for name in ("Approve stage", "Save draft", "Submit for review", "More actions", "erw-gate-solo"):
            assert name in layout, (stage, name)
        assert "Approve stage in the bar below" in layout  # the agent panel says accept is not approve
        pills = text_of(info_pills(spec))
        assert CHECK_PILL in pills and 'data-erw-fix": "checklist"' in pills and "Inputs" in pills
    monkeypatch.setenv("ERW_REVIEWER", "someone else")
    assert "erw-gate-two-step" in text_of(panel(StageId.BRIEF))


# ------------------------------------------------------------------ an earlier stage is not approved
def test_blocked_stage_says_what_is_missing_and_offers_the_way(wf, run_id, monkeypatch):
    monkeypatch.setattr(research, "workflow", lambda: wf)
    wf.create_draft(run_id, StageId.BRIEF, {})  # Stage 1 has work left
    r = rd.readiness(wf, run_id, StageId.BUSINESS)
    assert (r.state, r.blocked_by, r.blocked_by_ready) == (rd.BLOCKED, StageId.BRIEF, False)
    result = research._render(StageId.BUSINESS, run_id)
    msg, bar = text_of(result[1]), text_of(result[7])
    for shown in (msg, bar):
        assert "Stage 2 can't start yet: Stage 1 isn't approved." in shown
        assert "Go to Stage 1" in shown and 'data-erw-goto": "1"' in shown
    assert "no approved output yet" not in msg
    assert '"data-up-ready": "0"' in bar

    wf.update_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])  # now Stage 1 only needs the sign-off
    r = rd.readiness(wf, run_id, StageId.BUSINESS)
    assert r.blocked_by_ready and "approve it here" in next_step.step(r)[1]
    assert '"data-up-ready": "1"' in text_of(research._render(StageId.BUSINESS, run_id)[7])
    # a stage further on names the first stage in the way
    assert rd.readiness(wf, run_id, StageId.FORECAST).blocked_by == StageId.BRIEF


def test_approving_the_earlier_stage_from_the_blocked_one(wf, run_id, session_factory):
    args = (None, None, "", None, None, None, None, False)
    wf.create_draft(run_id, StageId.BRIEF, {})
    with pytest.raises(WorkflowError, match="company needs a ticker or CIK"):  # same checks as on its page
        research._do(wf, "approve-up", run_id, StageId.BUSINESS, *args)
    assert wf.status(run_id, StageId.BRIEF) == Status.DRAFT
    wf.update_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    msg = research._do(wf, "approve-up", run_id, StageId.BUSINESS, *args)
    assert msg.startswith("Stage 1 approved") and msg.endswith("Stage 2 can start.")
    assert wf.status(run_id, StageId.BRIEF) == Status.APPROVED
    assert wf.create_draft(run_id, StageId.BUSINESS).input.inherited["brief"]["company"]["ticker"] == "COST"
    with pytest.raises(WorkflowError, match="already approved"):
        research._do(wf, "approve-up", run_id, StageId.BUSINESS, *args)
    two = StageWorkflow(session_factory, analyst="ana", reviewer="rev")
    two.create_draft(run_id, StageId.BUSINESS, VALID[StageId.BUSINESS])
    with pytest.raises(WorkflowError, match="approved by rev"):  # never around a separate reviewer
        research._do(two, "approve-up", run_id, StageId.HISTORY, *args)


# ------------------------------------------------------------------ the stage tabs
def test_tab_shows_state_and_a_tick_only_means_approved(wf, run_id, monkeypatch):
    import app.services

    monkeypatch.setattr(app.services, "workflow", lambda: wf)
    assert agent_dropdown.step_state(None, StageId.BRIEF) == ""
    assert agent_dropdown.step_class("") == "erw-step"
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    ids = suggest(wf, run_id, StageId.BRIEF, 1)
    states = {}
    states["draft"] = agent_dropdown.step_state(run_id, StageId.BRIEF)
    wf.decide_proposal(run_id, StageId.BRIEF, ids[0], Decision.ACCEPTED)
    status = agent_dropdown.stage_status(run_id, StageId.BRIEF)
    # every suggestion decided is not "approved": the count carries no tick
    assert agent_dropdown.step_label(StageId.BRIEF, status) == f"{STAGES[StageId.BRIEF].title} · 1/1"
    states["ready"] = agent_dropdown.step_state(run_id, StageId.BRIEF)
    states["blocked"] = agent_dropdown.step_state(run_id, StageId.BUSINESS)
    wf.approve_stage(run_id, StageId.BRIEF)
    states["approved"] = agent_dropdown.step_state(run_id, StageId.BRIEF)
    states["not_started"] = agent_dropdown.step_state(run_id, StageId.BUSINESS)
    assert states == {k: k for k in states}
    assert agent_dropdown.step_class("approved") == "erw-step erw-step-is-approved"
    assert agent_dropdown.step_class("ready", selected=True) == "erw-step--selected erw-step-is-ready"


def test_report_check_errors_get_their_own_checklist_line():
    """Stage 6: what erw.services.report_checks blocks on is listed under one requirement, even when
    the section title in the issue mentions a claim or a key question."""
    spec = STAGES[StageId.VIEW]
    issues = [
        "Key question claim review: revenue of $9.1bn, the approved value is $9.4bn",
        "Price target field: $120 matches no approved Stage 5 value",
        "claim 2 has no evidence: 'Renewal is 90%'",
    ]
    by_label = {i.label: i.issues for i in spec.checklist(issues)}
    assert (
        by_label["Numbers, price target and exhibit references agree with the approved model"] == issues[:2]
    )
    assert by_label["Every claim has a claim type and evidence"] == issues[2:]
