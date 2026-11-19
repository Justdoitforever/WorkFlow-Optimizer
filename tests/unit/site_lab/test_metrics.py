from __future__ import annotations

from datetime import UTC, datetime

import pytest

from erw.domain.models import Decision, Proposal, ReasonCode, StageId
from erw.services.site_lab import UNKNOWN_AGENT, override_rates
from tests.fixtures_payloads import VALID


def test_override_rate_by_agent(lab, log_decision):
    for decision in ("accepted", "accepted", "edited", "rejected"):
        log_decision(decision, minutes=5)
    log_decision("accepted", agent_id="drafter", stage=6)
    rows = {r["agent"]: r for r in lab.override_table()}
    ext = rows["extractor"]
    assert (ext["proposals"], ext["overrides"]) == (4, 2)
    assert ext["override_rate"] == pytest.approx(0.5)
    assert ext["minutes_lost"] == pytest.approx(10)  # minutes on accepted proposals don't count
    assert ext["alert"] == "yes"
    assert rows["drafter"]["override_rate"] == 0 and rows["drafter"]["alert"] == ""


def test_override_rate_by_stage_and_month(lab, log_decision):
    log_decision("edited", at="2026-10-31T23:00:00")
    log_decision("accepted", at="2026-11-01T01:00:00")
    rows = lab.override_table(by=["month", "stage"])
    assert [(r["stage"], r["month"], r["override_rate"]) for r in rows] == [
        (3, "2026-10", 1.0),
        (3, "2026-11", 0.0),
    ]


def test_missing_agent_and_empty():
    assert override_rates([]) == []
    rows = override_rates([{"agent_id": None, "stage": 1, "decision": "sent_back", "decided_at": ""}])
    assert rows[0].group["agent"] == UNKNOWN_AGENT and rows[0].rate == 1.0


def test_reason_breakdown_counts_overrides_only(lab, log_decision):
    log_decision("edited", reason_code="wrong_number")
    log_decision("rejected", reason_code="wrong_number")
    log_decision("rejected")
    log_decision("accepted", reason_code="other")
    assert lab.reason_table() == [
        {"reason_code": "wrong_number", "count": 2},
        {"reason_code": "untagged", "count": 1},
    ]


def test_eval_scorecard_uses_latest_and_direction(lab):
    lab.record_eval("ext", "citation_precision", 0.90, run_at=datetime(2026, 11, 1, tzinfo=UTC))
    lab.record_eval(
        "ext", "citation_precision", 0.97, prompt_version="v2", run_at=datetime(2026, 11, 10, tzinfo=UTC)
    )
    lab.record_eval("drafter", "unsupported_claim_rate", 0.08)
    rows = {r["agent_id"]: r for r in lab.eval_table()}
    assert rows["ext"]["value"] == pytest.approx(0.97) and rows["ext"]["meets_target"] == "yes"
    assert rows["ext"]["prompt_version"] == "v2"
    assert rows["drafter"]["meets_target"] == "no"  # 8% is above the 5% ceiling


def test_real_review_gate_decisions_feed_metrics(lab, wf, runs):
    """End to end with the stage pipeline: decisions at a review gate show up in Site Lab."""
    run_id = runs.start("COST new idea", "COST").run_id
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    p1 = Proposal(agent_id="brief_agent", target_path="horizon", proposed_value="6 months")
    p2 = Proposal(agent_id="brief_agent", target_path="company.name", proposed_value="Costco Corp")
    wf.add_proposals(run_id, StageId.BRIEF, [p1, p2])
    wf.decide_proposal(run_id, StageId.BRIEF, p1.proposal_id, Decision.ACCEPTED)
    wf.decide_proposal(
        run_id,
        StageId.BRIEF,
        p2.proposal_id,
        Decision.EDITED,
        edited_value="Costco Wholesale",
        reason_code=ReasonCode.WRONG_NUMBER,
    )
    row = lab.override_table(by=["agent", "stage"])[0]
    assert (row["agent"], row["stage"], row["proposals"], row["overrides"]) == ("brief_agent", 1, 2, 1)
    assert lab.reason_table() == [{"reason_code": "wrong_number", "count": 1}]
