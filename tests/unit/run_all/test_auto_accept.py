"""The auto-accept rule of Run all: what is accepted for the analyst, what never is, the log and undo."""

from __future__ import annotations

import copy

import pytest
from sqlalchemy import update

from erw.db.tables import FeedbackLogRow, StageOutputRow
from erw.domain.models import ClaimType, Decision, StageId
from erw.services import auto_accept as aa
from erw.services import verify as vf
from erw.services.stale import WorkflowError
from tests.unit.agent_panel.test_fast_review import CF, K26, REV1, REV2, fact, history_draft, prop

GOODWILL = fact("goodwill", "at 2025-01-26", 5200.0, concept="us-gaap:Goodwill", src=K26)
EPS = fact(
    "eps_diluted",
    "3M 2024-01-29..2024-04-28",
    0.6,
    concept="us-gaap:EarningsPerShareDiluted",
    unit="USD/shares",
    scale=1,
)


@pytest.fixture
def run_id(runs):
    return runs.start("NVDA idea", "NVDA").run_id


def verdicts(wf, run_id, cf=CF):
    cur = wf.current(run_id, StageId.HISTORY)
    pending = [p for p in cur.proposals if p.decision is None]
    checks = vf.check_all(pending, cf) if cf is not None else {}
    return aa.assess(cur, checks, cf)


# ------------------------------------------------------------------ the rule
def test_a_figure_that_equals_sec_and_has_no_rival_is_safe(wf, run_id):
    history_draft(wf, run_id)
    good = prop([REV1, REV2])
    wf.add_proposals(run_id, StageId.HISTORY, [good])
    v = verdicts(wf, run_id)[good.proposal_id]
    assert v.safe and v.figures == 2
    assert "equal SEC XBRL" in v.reason


@pytest.mark.parametrize(
    "claim",
    [
        ClaimType.ANALYST_ASSUMPTION,
        ClaimType.ANALYST_JUDGMENT,
        ClaimType.AI_GENERATED,
        ClaimType.GUIDANCE,
        ClaimType.CONSENSUS,
    ],
)
def test_anything_but_a_reported_fact_is_never_safe(wf, run_id, claim):
    """Judgment, assumptions, drafted text and guidance are left even when the figures match SEC."""
    history_draft(wf, run_id)
    p = prop([REV1], ct=claim)
    wf.add_proposals(run_id, StageId.HISTORY, [p])
    v = verdicts(wf, run_id)[p.proposal_id]
    assert not v.safe
    assert v.reason.startswith("needs your judgment")


def test_a_fact_that_is_not_a_figure_is_left(wf, run_id):
    history_draft(wf, run_id)
    flag = prop({"title": "EPS revised", "severity": "low", "status": "open"}, path="flags[]")
    wf.add_proposals(run_id, StageId.HISTORY, [flag])
    v = verdicts(wf, run_id)[flag.proposal_id]
    assert not v.safe and "not a figure" in v.reason


def test_a_figure_that_differs_from_sec_is_left(wf, run_id):
    history_draft(wf, run_id)
    bad = prop([fact("revenue", "3M 2024-01-29..2024-04-28", 26100.0)])
    wf.add_proposals(run_id, StageId.HISTORY, [bad])
    v = verdicts(wf, run_id)[bad.proposal_id]
    assert not v.safe and v.reason.startswith("not confirmed by SEC")


def test_one_bad_figure_holds_the_whole_suggestion_back(wf, run_id):
    history_draft(wf, run_id)
    mixed = prop([REV1, fact("revenue", "3M 2024-04-29..2024-07-28", 30000.0)])
    wf.add_proposals(run_id, StageId.HISTORY, [mixed])
    assert not verdicts(wf, run_id)[mixed.proposal_id].safe


def test_low_confidence_is_an_unclear_extraction(wf, run_id):
    history_draft(wf, run_id)
    p = prop([REV1])
    p.confidence = 0.5
    wf.add_proposals(run_id, StageId.HISTORY, [p])
    v = verdicts(wf, run_id)[p.proposal_id]
    assert not v.safe and v.reason.startswith("unclear extraction")


def test_a_figure_restated_by_another_filing_is_left(wf, run_id):
    """The cited and latest filing agree, but an earlier 10-Q reported another value: sources disagree."""
    cf = copy.deepcopy(CF)
    cf["facts"]["us-gaap"]["Revenues"]["units"]["USD"][0]["val"] = 26000000000
    history_draft(wf, run_id)
    p = prop([REV1])
    wf.add_proposals(run_id, StageId.HISTORY, [p])
    assert vf.check_all([p], cf)[p.proposal_id].verified  # the SEC check alone would pass it
    v = verdicts(wf, run_id, cf)[p.proposal_id]
    assert not v.safe and "SEC filings report more than one value" in v.reason
    assert aa.restated(REV1, cf) and not aa.restated(REV1, CF)


def test_a_different_value_already_in_the_draft_is_a_conflict(wf, run_id):
    history_draft(wf, run_id)
    cur = wf.current(run_id, StageId.HISTORY)
    held = {**REV1, "value": 26500.0, "source": "broker model"}
    wf.update_draft(run_id, StageId.HISTORY, {**cur.payload, "facts": [held]})
    p = prop([REV1])
    wf.add_proposals(run_id, StageId.HISTORY, [p])
    v = verdicts(wf, run_id)[p.proposal_id]
    assert not v.safe and "draft already holds another value" in v.reason


def test_the_same_value_already_in_the_draft_is_no_conflict(wf, run_id):
    history_draft(wf, run_id)
    cur = wf.current(run_id, StageId.HISTORY)
    wf.update_draft(run_id, StageId.HISTORY, {**cur.payload, "facts": [REV1]})
    p = prop([REV1])
    wf.add_proposals(run_id, StageId.HISTORY, [p])
    assert verdicts(wf, run_id)[p.proposal_id].safe


def test_another_suggestion_with_a_different_value_is_a_conflict(wf, run_id):
    """A broker model proposes another number for the same line and period: neither is accepted."""
    history_draft(wf, run_id)
    sec = prop([REV1])
    broker = prop([{**REV1, "value": 26100.0, "source": "broker model, p. 4"}])
    wf.add_proposals(run_id, StageId.HISTORY, [sec, broker])
    out = verdicts(wf, run_id)
    assert not out[sec.proposal_id].safe
    assert "another suggestion gives a different value" in out[sec.proposal_id].reason
    assert not out[broker.proposal_id].safe


def test_a_rejected_rival_no_longer_counts(wf, run_id):
    history_draft(wf, run_id)
    sec = prop([REV1])
    broker = prop([{**REV1, "value": 26100.0, "source": "broker model, p. 4"}])
    wf.add_proposals(run_id, StageId.HISTORY, [sec, broker])
    wf.decide_proposal(run_id, StageId.HISTORY, broker.proposal_id, Decision.REJECTED, note="wrong period")
    assert verdicts(wf, run_id)[sec.proposal_id].safe


def test_sec_unreadable_accepts_nothing_and_says_so(wf, run_id, monkeypatch):
    """No companyfacts: nothing can be confirmed, so nothing is accepted (never a weaker check)."""
    history_draft(wf, run_id)
    p = prop([REV1, REV2])
    wf.add_proposals(run_id, StageId.HISTORY, [p])
    v = verdicts(wf, run_id, None)[p.proposal_id]
    assert not v.safe and "SEC EDGAR could not be read" in v.reason

    monkeypatch.setattr(vf, "companyfacts_for", lambda cik: None)
    done = aa.apply(wf, run_id, StageId.HISTORY)
    assert done.accepted == [] and not done.sec_read
    cur = wf.current(run_id, StageId.HISTORY)
    assert all(q.decision is None for q in cur.proposals)
    assert cur.payload.get("facts", []) == []
    assert aa.log(wf.Session, run_id) == []


# ------------------------------------------------------------------ accepting, the log, undo
def test_apply_accepts_only_the_safe_ones_and_logs_each(wf, run_id, session_factory):
    history_draft(wf, run_id)
    good, bad, judgment, other = (
        prop([REV1, REV2]),
        prop([fact("revenue", "3M 2024-01-29..2024-04-28", 26100.0, line_label="Revenue (broker)")]),
        prop({"title": "Margin looks stretched", "severity": "low", "status": "open"}, path="flags[]"),
        prop([EPS]),
    )
    bad.proposed_value[0]["line_item"] = "revenue_broker"  # another line: no conflict with ``good``
    wf.add_proposals(run_id, StageId.HISTORY, [good, bad, judgment, other])

    done = aa.apply(wf, run_id, StageId.HISTORY, CF)
    assert {v.proposal_id for v in done.accepted} == {good.proposal_id, other.proposal_id}
    assert {v.proposal_id for v in done.left} == {bad.proposal_id, judgment.proposal_id}
    assert done.figures == 3 and done.sec_read

    cur = wf.current(run_id, StageId.HISTORY)
    by_id = {p.proposal_id: p for p in cur.proposals}
    assert by_id[good.proposal_id].decision == Decision.ACCEPTED
    assert by_id[bad.proposal_id].decision is None and by_id[judgment.proposal_id].decision is None
    assert cur.status.value == "draft"  # never approved, never submitted
    assert REV1 in cur.payload["facts"] and EPS in cur.payload["facts"]

    logged = aa.log(session_factory, run_id)
    assert [x.proposal_id for x in logged] == [good.proposal_id, other.proposal_id] or {
        x.proposal_id for x in logged
    } == {good.proposal_id, other.proposal_id}
    assert all(x.stage == 3 and "equal SEC XBRL" in x.reason for x in logged)
    with session_factory() as s:
        notes = [r.note for r in s.query(FeedbackLogRow).filter_by(proposal_id=good.proposal_id)]
    assert notes and notes[0].startswith(vf.VERIFIED_NOTE) and "auto-accepted by Run all" in notes[0]
    # the existing "verified against SEC XBRL" count includes them
    assert vf.review_status(wf, cur).verified == 2

    # a second pass has nothing left that passes
    again = aa.apply(wf, run_id, StageId.HISTORY, CF)
    assert again.accepted == [] and len(aa.log(session_factory, run_id)) == 2


def test_undo_makes_the_suggestion_pending_again_and_takes_its_figures_out(wf, run_id, session_factory):
    history_draft(wf, run_id)
    cur = wf.current(run_id, StageId.HISTORY)
    wf.update_draft(run_id, StageId.HISTORY, {**cur.payload, "facts": [GOODWILL]})  # the analyst's own row
    good, other = prop([REV1, REV2]), prop([EPS])
    wf.add_proposals(run_id, StageId.HISTORY, [good, other])
    aa.apply(wf, run_id, StageId.HISTORY, CF)
    logged = {x.proposal_id: x for x in aa.log(session_factory, run_id)}

    assert aa.undo(wf, run_id, [logged[good.proposal_id].log_id]) == 1
    cur = wf.current(run_id, StageId.HISTORY)
    by_id = {p.proposal_id: p for p in cur.proposals}
    assert by_id[good.proposal_id].decision is None
    assert by_id[other.proposal_id].decision == Decision.ACCEPTED
    assert cur.payload["facts"] == [GOODWILL, EPS]  # only the undone figures left the draft
    assert [x.proposal_id for x in aa.log(session_factory, run_id)] == [other.proposal_id]
    assert len(aa.log(session_factory, run_id, include_undone=True)) == 2
    with session_factory() as s:
        decisions = [r.decision for r in s.query(FeedbackLogRow).filter_by(proposal_id=good.proposal_id)]
    assert "reopened" in decisions
    # undoing the same entry twice does nothing
    assert aa.undo(wf, run_id, [logged[good.proposal_id].log_id]) == 0


def test_undo_still_works_on_a_newer_draft(wf, run_id, session_factory):
    history_draft(wf, run_id)
    good = prop([REV1])
    wf.add_proposals(run_id, StageId.HISTORY, [good])
    aa.apply(wf, run_id, StageId.HISTORY, CF)
    wf.create_draft(run_id, StageId.HISTORY, note="another draft")
    (entry,) = aa.log(session_factory, run_id)
    assert aa.undo(wf, run_id, [entry.log_id]) == 1
    cur = wf.current(run_id, StageId.HISTORY)
    assert cur.payload["facts"] == [] and cur.proposals[0].decision is None


def test_undo_is_refused_once_the_stage_is_no_longer_a_draft(wf, run_id, session_factory):
    history_draft(wf, run_id)
    good = prop([REV1])
    wf.add_proposals(run_id, StageId.HISTORY, [good])
    aa.apply(wf, run_id, StageId.HISTORY, CF)
    (entry,) = aa.log(session_factory, run_id)
    with session_factory.begin() as s:  # the stage went on to review
        s.execute(update(StageOutputRow).where(StageOutputRow.run_id == run_id).values(status="in_review"))
    with pytest.raises(WorkflowError):
        aa.undo(wf, run_id, [entry.log_id])
    assert len(aa.log(session_factory, run_id)) == 1  # still listed: nothing was undone


def test_the_switch_is_per_run_and_on_by_default(wf, runs, session_factory):
    a = runs.start("A", "NVDA").run_id
    b = runs.start("B", "ADBE").run_id
    assert aa.enabled(session_factory, a) and aa.enabled(session_factory, b)
    aa.set_enabled(session_factory, a, False)
    assert not aa.enabled(session_factory, a) and aa.enabled(session_factory, b)
    aa.set_enabled(session_factory, a, True)
    assert aa.enabled(session_factory, a)


def test_the_rule_shown_to_the_analyst_names_what_is_never_accepted():
    text = (aa.RULE + " ".join(aa.RULE_POINTS) + aa.NEVER).lower()
    for word in ("thesis", "rating", "peer", "multiple", "scenario", "approv", "sec"):
        assert word in text
