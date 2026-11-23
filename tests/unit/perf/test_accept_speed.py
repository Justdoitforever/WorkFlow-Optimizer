"""Accepting, rejecting and removing suggestions: fast, and nothing lost (docs/perf/README.md, "Accept").

Two kinds of checks:

* correctness: a decision is in the database at once (a fresh ``StageWorkflow`` reads it, as a page reload
  would), each proposal keeps its own feedback row and review event, and what was accepted reaches the next
  stage while what was rejected or removed does not;
* speed: by shape where possible (how many database queries one read takes, how much of a list one
  decision resends), which does not depend on how busy the computer is, plus timed checks with limits
  many times above the measured time.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from dash import Patch, no_update
from sqlalchemy import event, func, select

from app.components import agent_panel as ap
from app.components import delta
from app.pages import research
from app.pages import stage2_business as s2
from erw.db.tables import FeedbackLogRow
from erw.domain.models import ClaimType, Decision, Evidence, Proposal, ReasonCode, StageId, Status
from erw.services import StageWorkflow, WorkflowError, events
from erw.services import agent_runs as ar
from tests.fixtures_payloads import VALID

# Measured on the development laptop: one decision 15 to 30 ms, sixty in bulk about 60 ms. The limits
# catch a write path that became many times slower (it was 100 ms and 6.7 s), not small drifts.
ONE_DECISION_S = 1.0
BULK_S = 3.0


def approve_stage(wf: StageWorkflow, run_id: str, stage: StageId, payload: dict[str, Any] | None = None):
    wf.create_draft(run_id, stage, payload if payload is not None else VALID[stage])
    wf.submit(run_id, stage)
    return wf.approve(run_id, stage)


def peer(ticker: str) -> dict[str, Any]:
    return {"item_id": f"s2_{ticker.lower()}", "ticker": ticker, "name": ticker, "reason": "close comparable"}


def proposal(path: str, value: Any, n_evidence: int = 1, tag: str = "") -> Proposal:
    return Proposal(
        agent_id="test_agent",
        target_path=path,
        proposed_value=value,
        rationale=f"suggested {tag}",
        claim_type=ClaimType.ANALYST_JUDGMENT,
        evidence=[
            Evidence(source_type="10-K", ref=f"{tag}-{i}", locator="Item 1", quote="q")
            for i in range(n_evidence)
        ],
    )


@pytest.fixture
def run_id(runs) -> str:
    return runs.start("Any company", "COST").run_id


@pytest.fixture
def stage2(wf, run_id) -> dict[str, str]:
    """Stage 1 approved; a Stage 2 draft with three suggested peers. Returns ticker -> proposal id."""
    approve_stage(wf, run_id, StageId.BRIEF)
    wf.create_draft(run_id, StageId.BUSINESS, VALID[StageId.BUSINESS])
    props = [proposal("peers[]", peer(t), tag=t) for t in ("DG", "KR", "SFM")]
    wf.add_proposals(run_id, StageId.BUSINESS, props)
    return {p.proposed_value["ticker"]: p.proposal_id for p in props}


def tickers(payload: dict[str, Any]) -> list[str]:
    return [p["ticker"] for p in payload.get("peers") or []]


# ------------------------------------------------------------------ nothing lost
def test_a_decision_is_saved_at_once(wf, session_factory, run_id, stage2):
    wf.decide_proposal(run_id, StageId.BUSINESS, stage2["DG"], Decision.ACCEPTED)
    wf.decide_proposal(
        run_id, StageId.BUSINESS, stage2["KR"], Decision.REJECTED, reason_code=ReasonCode.OTHER
    )
    reloaded = StageWorkflow(session_factory).current(run_id, StageId.BUSINESS)  # what a page reload reads
    by_id = {p.proposal_id: p for p in reloaded.proposals}
    assert by_id[stage2["DG"]].decision == Decision.ACCEPTED
    assert by_id[stage2["KR"]].decision == Decision.REJECTED
    assert by_id[stage2["SFM"]].decision is None
    assert "DG" in tickers(reloaded.payload) and "KR" not in tickers(reloaded.payload)
    assert reloaded.status == Status.DRAFT and reloaded.version == 1  # a decision adds no version


def test_accepted_reaches_the_next_stage_rejected_and_removed_do_not(wf, run_id, stage2):
    stage = StageId.BUSINESS
    wf.decide_proposal(run_id, stage, stage2["DG"], Decision.ACCEPTED)
    wf.decide_proposal(run_id, stage, stage2["KR"], Decision.REJECTED, reason_code=ReasonCode.OTHER)
    wf.decide_proposal(run_id, stage, stage2["SFM"], Decision.ACCEPTED)
    cur = wf.current(run_id, stage)
    wf.update_draft(run_id, stage, s2.remove_item(cur.payload, "s2_sfm"))  # the row's Remove button
    wf.submit(run_id, stage)
    wf.approve(run_id, stage)
    inherited = wf.create_draft(run_id, StageId.HISTORY).input.inherited["business"]
    assert "DG" in tickers(inherited)  # accepted: carried over
    assert "KR" not in tickers(inherited) and "SFM" not in tickers(inherited)  # rejected, removed: not
    assert tickers(inherited)[0] == tickers(VALID[stage])[0]  # what was there before is still there


def test_later_stages_still_go_stale_when_an_accepted_input_is_approved(wf, run_id, stage2):
    stage = StageId.BUSINESS
    wf.decide_proposals(run_id, stage, list(stage2.values()), Decision.REJECTED)
    wf.approve(run_id, stage)
    approve_stage(wf, run_id, StageId.HISTORY)
    wf.create_draft(run_id, stage)  # a new Stage 2 draft, one more suggestion, accepted and approved
    new = proposal("peers[]", peer("DLTR"), tag="DLTR")
    wf.add_proposals(run_id, stage, [new])
    wf.decide_proposal(run_id, stage, new.proposal_id, Decision.ACCEPTED)
    assert wf.status(run_id, StageId.HISTORY) == Status.APPROVED  # a draft upstream changes nothing yet
    wf.approve(run_id, stage)
    assert wf.status(run_id, StageId.HISTORY) == Status.STALE  # stale before anything downstream is used
    with pytest.raises(WorkflowError):
        wf.create_draft(run_id, StageId.FORECAST)
    rerun = wf.rerun_on_new_inputs(run_id, StageId.HISTORY)
    assert "DLTR" in tickers(rerun.input.inherited["business"])


def test_bulk_keeps_one_feedback_row_and_one_event_per_proposal(wf, session_factory, run_id, stage2):
    seen: list[Any] = []
    events.subscribe(seen.append)
    ids = list(stage2.values())
    wf.decide_proposals(
        run_id, StageId.BUSINESS, ids, Decision.ACCEPTED, note="bulk accepted", notes={ids[0]: "own note"}
    )
    assert [e.proposal_id for e in seen] == ids and {e.action for e in seen} == {"accepted"}
    assert [e.note for e in seen] == ["own note", "bulk accepted", "bulk accepted"]
    with session_factory() as s:
        rows = s.scalars(select(FeedbackLogRow).where(FeedbackLogRow.run_id == run_id)).all()
    assert sorted(r.proposal_id for r in rows) == sorted(ids)
    assert {r.decision for r in rows} == {"accepted"}
    cur = wf.current(run_id, StageId.BUSINESS)
    assert tickers(cur.payload)[-3:] == ["DG", "KR", "SFM"]  # in the order given, as one by one


def test_bulk_matches_deciding_one_at_a_time(wf, runs, stage2, run_id):
    other = runs.start("Same again", "COST").run_id
    approve_stage(wf, other, StageId.BRIEF)
    wf.create_draft(other, StageId.BUSINESS, VALID[StageId.BUSINESS])
    props = [proposal("peers[]", peer(t), tag=t) for t in ("DG", "KR", "SFM")]
    wf.add_proposals(other, StageId.BUSINESS, props)
    for p in props:
        wf.decide_proposal(other, StageId.BUSINESS, p.proposal_id, Decision.ACCEPTED)
    wf.decide_proposals(run_id, StageId.BUSINESS, list(stage2.values()), Decision.ACCEPTED)
    one, bulk = wf.current(other, StageId.BUSINESS), wf.current(run_id, StageId.BUSINESS)
    assert one.payload == bulk.payload
    assert len(one.evidence_ids) == len(bulk.evidence_ids) == 3
    assert [p.decision for p in one.proposals] == [p.decision for p in bulk.proposals]


def test_bulk_saves_nothing_when_one_cannot_be_decided(wf, run_id, stage2):
    wf.decide_proposal(run_id, StageId.BUSINESS, stage2["KR"], Decision.REJECTED)
    with pytest.raises(WorkflowError, match="already decided"):
        wf.decide_proposals(run_id, StageId.BUSINESS, list(stage2.values()), Decision.ACCEPTED)
    cur = wf.current(run_id, StageId.BUSINESS)
    assert [p.decision for p in cur.proposals] == [None, Decision.REJECTED, None]
    assert tickers(cur.payload) == tickers(VALID[StageId.BUSINESS])


def test_bulk_buttons_use_the_one_transaction_path(wf, run_id, stage2):
    cur = wf.current(run_id, StageId.BUSINESS)
    msg = ar.bulk_decide(wf, run_id, StageId.BUSINESS, cur.proposals, Decision.ACCEPTED, confirmed=True)
    assert msg == "Accepted 3 proposal(s)."
    assert all(p.decision == Decision.ACCEPTED for p in wf.current(run_id, StageId.BUSINESS).proposals)


# ------------------------------------------------------------------ the write path stays cheap
@pytest.fixture
def heavy(wf, run_id) -> list[str]:
    """A filing-heavy stage: 60 proposals, each a 150-row list with three citations."""
    approve_stage(wf, run_id, StageId.BRIEF)
    wf.create_draft(run_id, StageId.BUSINESS, VALID[StageId.BUSINESS])
    rows = [
        {"line_item": f"item {i}", "period": "FY2025", "value": i * 1.5, "unit": "USD"} for i in range(150)
    ]
    props = [
        proposal("kpis[]", {"name": f"kpi {n}", "rows": rows}, n_evidence=3, tag=str(n)) for n in range(60)
    ]
    wf.add_proposals(run_id, StageId.BUSINESS, props)
    return [p.proposal_id for p in props]


def count_queries(session_factory, action) -> int:
    engine = session_factory.kw["bind"]
    seen: list[str] = []

    def before(_conn, _cursor, statement, *_rest):  # type: ignore[no-untyped-def]
        if statement.lstrip().upper().startswith(("SELECT", "UPDATE", "INSERT")):
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", before)
    try:
        action()
    finally:
        event.remove(engine, "before_cursor_execute", before)
    return len(seen)


def test_reading_a_stage_does_not_cost_a_query_per_citation(wf, session_factory, run_id, heavy):
    # 60 proposals x 3 citations: the newest version, its proposals, their evidence. Not 180 lookups.
    assert count_queries(session_factory, lambda: wf.current(run_id, StageId.BUSINESS)) <= 4


def test_reading_a_stage_does_not_load_its_older_versions(wf, session_factory, run_id, heavy):
    with session_factory() as s:
        from erw.services.repository import Repository

        row = Repository(s).latest(run_id, StageId.BUSINESS)
        assert row is not None and row.version == 1
    before = count_queries(session_factory, lambda: wf.current(run_id, StageId.BUSINESS))
    wf.decide_proposals(run_id, StageId.BUSINESS, heavy, Decision.REJECTED)
    wf.approve(run_id, StageId.BUSINESS)
    for _ in range(3):  # three more versions of the stage
        wf.edit_approved(run_id, StageId.BUSINESS, VALID[StageId.BUSINESS], note="again")
    assert wf.current(run_id, StageId.BUSINESS).version == 4
    assert wf.approved(run_id, StageId.BUSINESS).version == 4
    assert count_queries(session_factory, lambda: wf.current(run_id, StageId.BUSINESS)) == before


@pytest.mark.slow
def test_one_decision_is_fast(wf, run_id, heavy):
    started = time.perf_counter()
    wf.decide_proposal(run_id, StageId.BUSINESS, heavy[0], Decision.ACCEPTED)
    assert time.perf_counter() - started < ONE_DECISION_S


@pytest.mark.slow
def test_accept_all_is_one_save_not_sixty(wf, session_factory, run_id, heavy):
    queries = count_queries(
        session_factory, lambda: wf.decide_proposals(run_id, StageId.BUSINESS, heavy[:1], Decision.ACCEPTED)
    )
    started = time.perf_counter()
    bulk = count_queries(
        session_factory, lambda: wf.decide_proposals(run_id, StageId.BUSINESS, heavy[1:], Decision.ACCEPTED)
    )
    assert time.perf_counter() - started < BULK_S
    # 59 more decisions: each reads its proposal and writes it and its feedback row (3 statements), but
    # the stage itself is read and saved once for all of them, as for a single decision
    assert bulk - queries <= 3 * 58
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(FeedbackLogRow)) == 60


# ------------------------------------------------------------------ the browser gets only what changed
def cards(wf, run_id) -> list[Any]:
    cur = wf.current(run_id, StageId.BUSINESS)
    return delta.plain(ap.proposal_cards(StageId.BUSINESS, cur, ar.Filters(), wf))


def size(value: Any) -> int:
    return len(json.dumps(delta.plain(value)))


def test_a_decision_resends_a_fraction_of_the_list(wf, run_id, heavy):
    delta.forget()
    before = cards(wf, run_id)
    sent, sig = delta.changes(None, before)
    assert sent == before  # nothing known about the browser's list: the whole list goes out
    wf.decide_proposal(run_id, StageId.BUSINESS, heavy[7], Decision.ACCEPTED)
    after = cards(wf, run_id)
    patch, new_sig = delta.changes(sig, after)
    assert isinstance(patch, Patch) and new_sig != sig
    assert size(patch) < size(after) / 20  # one card out, two counts changed: not 60 cards again
    assert delta.apply(before, patch) == after  # and the browser ends up with exactly the new list


@pytest.mark.slow
def test_any_change_patches_to_exactly_the_new_list(wf, run_id, heavy):
    delta.forget()
    shown = cards(wf, run_id)
    _, sig = delta.changes(None, shown)
    steps = [
        (heavy[:1], Decision.ACCEPTED),
        (heavy[-1:], Decision.REJECTED),
        (heavy[20:23], Decision.ACCEPTED),
        (heavy[30:31], Decision.REJECTED),
    ]
    for ids, decision in steps:
        wf.decide_proposals(run_id, StageId.BUSINESS, ids, decision)
        new = cards(wf, run_id)
        patch, sig = delta.changes(sig, new)
        shown = delta.apply(shown, patch) if isinstance(patch, Patch) else delta.plain(patch)
        assert shown == new


def test_an_unknown_or_missing_signature_sends_the_whole_list(wf, run_id, stage2):
    delta.forget()
    new = cards(wf, run_id)
    for sig in (None, "", "not-a-known-signature", {"a": 1}):
        sent, _ = delta.changes(sig, new)
        assert sent == new


def test_a_list_that_changed_everywhere_is_sent_whole():
    delta.forget()
    old = delta.plain([{"props": {"children": f"a{i}"}, "type": "Div", "namespace": "x"} for i in range(200)])
    new = delta.plain(
        [{"props": {"children": f"b{i}"}, "type": "Span", "namespace": "x"} for i in range(200)]
    )
    _, sig = delta.changes(None, old)
    sent, _ = delta.changes(sig, new)
    assert sent == new


def test_stage2_rows_patch_to_the_new_sections(wf, run_id, stage2):
    def sections() -> list[Any]:
        cur = wf.current(run_id, StageId.BUSINESS)
        return delta.plain(
            s2.render_sections(cur.payload, [p.model_dump(mode="json") for p in cur.proposals])
        )

    delta.forget()
    shown = sections()
    _, sig = delta.changes(None, shown)
    for ticker, decision in (
        ("DG", Decision.ACCEPTED),
        ("KR", Decision.REJECTED),
        ("SFM", Decision.ACCEPTED),
    ):
        wf.decide_proposal(run_id, StageId.BUSINESS, stage2[ticker], decision)
        new = sections()
        patch, sig = delta.changes(sig, new)
        assert isinstance(patch, Patch)
        shown = delta.apply(shown, patch)
        assert shown == new


def test_a_closed_agent_panel_holds_no_cards(wf, run_id, heavy):
    delta.forget()
    cur = wf.current(run_id, StageId.BUSINESS)
    closed, _ = ap.list_for(StageId.BUSINESS, cur, ar.Filters(), wf, False, None)
    opened, _ = ap.list_for(StageId.BUSINESS, cur, ar.Filters(), wf, True, None)
    assert size(closed) < 200 < size(opened) / 100
    assert "erw-ap-card" not in json.dumps(delta.plain(closed))


def test_a_decision_leaves_what_it_cannot_change(wf, run_id, stage2, monkeypatch):
    monkeypatch.setattr(research, "workflow", lambda: wf)
    stage = StageId.BUSINESS
    whole = research._render(stage, run_id)
    assert all(part is not no_update for part in whole)
    for decision in ("accept", "edit", "accept-verified", "bulk-accept"):
        leaned = research._render(stage, run_id, decision=decision)
        untouched = [i for i, part in enumerate(leaned) if part is no_update]
        assert untouched == list(research.UNTOUCHED_BY_DECISION), decision
        # what a decision does change is the same as in a whole redraw
        assert leaned[research.PAYLOAD] == whole[research.PAYLOAD]
        assert delta.plain(leaned[research.PROPOSALS]) == delta.plain(whole[research.PROPOSALS])
    # a rejection leaves the payload alone, so a stage whose form is built from it is not re-synced;
    # Stage 2 lists pending suggestions in its work area, so there the payload still goes out
    assert research._render(stage, run_id, decision="reject")[research.PAYLOAD] is not no_update
    result = tuple(research._render(stage, run_id))
    assert research.lean(StageId.FORECAST, result, "reject")[research.PAYLOAD] is no_update
    assert research.lean(StageId.FORECAST, result, "accept")[research.PAYLOAD] is not no_update


def test_only_a_recorded_decision_takes_the_short_path():
    ok = {"ok": True, "msg": "x", "act": "accept"}
    assert research.decided_only("agent-tick", ok) == "accept"
    assert research.decided_only("agent-tick", {**ok, "act": "accept-verified"}) == "accept-verified"
    assert research.decided_only("bulk-reject", None) == "bulk-reject"
    assert research.decided_only("agent-tick", {**ok, "ok": False}) is None  # failed: whole panel
    assert research.decided_only("bulk-accept", None, failed=True) is None
    for kind in ("save", "approve", "run-agent", "new-draft", "add-input", None):
        assert research.decided_only(kind, None) is None


# ------------------------------------------------------------------ with the agent panel open
def test_an_unchanged_list_sends_nothing(wf, run_id, stage2):
    delta.forget()
    shown = cards(wf, run_id)
    _, sig = delta.changes(None, shown)
    again, same = delta.changes(sig, cards(wf, run_id))
    assert again is no_update and same == sig  # not even an empty patch: the browser would re-walk the list


def test_the_stage_callback_does_not_rebuild_a_list_the_row_callback_sent(wf, run_id, stage2, monkeypatch):
    monkeypatch.setattr(research, "workflow", lambda: wf)
    built: list[int] = []
    real = ap.proposal_cards
    monkeypatch.setattr(ap, "proposal_cards", lambda *a, **k: built.append(1) or real(*a, **k))
    leaned = research._render(StageId.BUSINESS, run_id, decision="accept", listed=True)
    assert leaned[research.PROPOSALS] is no_update and not built
    assert leaned[research.PAYLOAD] is not no_update  # the payload, gate and message still follow
    research._render(StageId.BUSINESS, run_id, decision="accept")
    assert built  # a decision recorded elsewhere (accept verified, bulk) still redraws the list


def test_counts_follow_the_signature_not_the_whole_list():
    """A callback that listens to the proposal list makes the browser upload all of it (200 to 600 KB) on
    every change. The counts listen to the list's small signature instead."""
    import dash

    from app.main import create_app

    create_app()
    listeners = [
        key
        for key, cb in dash._callback.GLOBAL_CALLBACK_MAP.items()
        for item in cb["inputs"] + cb["state"]
        if "stage-proposals" in str(item["id"]) and item["property"] == "children"
    ]
    assert listeners == []
