"""Run all: the gates it stops at, what it never does (approve), cancel, the switch, the background job."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from erw.domain.models import Decision, StageId, Status
from erw.services import agent_runs, attention, run_all
from erw.services import auto_accept as aa
from erw.services import readiness as rd
from tests.fixtures_payloads import VALID
from tests.unit.agent_panel.test_fast_review import CF, REV1, REV2, fact, prop
from tests.unit.test_pipeline import approve_stage, approve_through


@pytest.fixture
def run_id(runs):
    return runs.start("NVDA idea", "NVDA").run_id


class Agents:
    """Stands in for the stages' agents: adds the given suggestions and records which stages ran."""

    def __init__(self, by_stage=None, fail=None):
        self.by_stage = by_stage or {}
        self.calls: list[StageId] = []
        self.fail = fail

    def __call__(self, wf, run_id, stage):
        self.calls.append(stage)
        if self.fail is not None:
            raise self.fail
        new = self.by_stage.get(stage, [])
        if wf.current(run_id, stage) is None:
            wf.create_draft(run_id, stage)
        if new:
            wf.add_proposals(run_id, stage, new)
        return f"{len(new)} suggestions", SimpleNamespace(proposals=len(new), notes=["a note"])


def statuses(wf, run_id):
    return {int(s): str(wf.status(run_id, s)) for s in StageId}


# ------------------------------------------------------------------ gating
def test_a_fresh_run_does_stage_1_and_stops_there(wf, run_id):
    agents = Agents()
    job = run_all.run(wf, run_id, run_agent=agents, companyfacts=CF)
    assert agents.calls == [StageId.BRIEF]  # Stage 2 builds on an approved Stage 1: not touched
    assert job["status"] == run_all.DONE
    assert job["stop"]["stage"] == 1
    assert [s["stage"] for s in job["steps"]] == [1]
    assert wf.current(run_id, StageId.BUSINESS) is None
    assert wf.status(run_id, StageId.BRIEF) == Status.DRAFT


def test_approved_stages_are_skipped_and_the_first_open_one_gets_the_safe_figures(wf, run_id):
    approve_through(wf, run_id, StageId.BUSINESS)
    good = prop([REV1, REV2])
    bad = prop([fact("gross_profit", "3M 2024-01-29..2024-04-28", 1.0)])
    judgment = prop({"title": "Margin looks stretched", "severity": "low", "status": "open"}, path="flags[]")
    agents = Agents({StageId.HISTORY: [good, bad, judgment]})

    job = run_all.run(wf, run_id, run_agent=agents, companyfacts=CF)

    assert agents.calls == [StageId.HISTORY]
    assert [(s["stage"], s["action"]) for s in job["steps"]] == [(1, "skipped"), (2, "skipped"), (3, "ran")]
    step = job["steps"][-1]
    assert (step["proposals"], step["accepted"], step["accepted_figures"], step["left"]) == (3, 1, 2, 2)
    assert (job["accepted"], job["left"]) == (1, 2)
    assert bad.proposal_id in step["left_reasons"]
    assert judgment.proposal_id in step["left_reasons"]  # a fact, but not a figure: its reason is kept
    assert job["stop"]["stage"] == 3 and "needs you" in job["stop"]["reason"]
    cur = wf.current(run_id, StageId.HISTORY)
    assert cur.status == Status.DRAFT
    assert {p.proposal_id: p.decision for p in cur.proposals} == {
        good.proposal_id: Decision.ACCEPTED,
        bad.proposal_id: None,
        judgment.proposal_id: None,
    }
    assert wf.current(run_id, StageId.FORECAST) is None


def test_it_never_approves_even_a_stage_with_nothing_left(wf, run_id):
    approve_through(wf, run_id, StageId.BRIEF)
    wf.create_draft(run_id, StageId.BUSINESS, VALID[StageId.BUSINESS])  # complete: ready to approve
    agents = Agents()
    before = statuses(wf, run_id)
    job = run_all.run(wf, run_id, run_agent=agents, companyfacts=CF)
    assert statuses(wf, run_id) == before
    assert wf.status(run_id, StageId.BUSINESS) == Status.DRAFT
    assert job["stop"] == {
        "stage": 2,
        "state": rd.READY,
        "reason": "Stage 2 has everything it needs. Approve it to continue; Run all never approves a stage.",
    }
    assert agents.calls == [StageId.BUSINESS]


def test_a_stage_in_review_is_left_alone(wf, run_id):
    approve_through(wf, run_id, StageId.BRIEF)
    wf.create_draft(run_id, StageId.BUSINESS, VALID[StageId.BUSINESS])
    wf.submit(run_id, StageId.BUSINESS)
    agents = Agents()
    job = run_all.run(wf, run_id, run_agent=agents, companyfacts=CF)
    assert agents.calls == []
    assert job["stop"]["stage"] == 2 and job["stop"]["state"] == rd.IN_REVIEW
    assert wf.status(run_id, StageId.BUSINESS) == Status.IN_REVIEW


def test_a_stage_that_is_out_of_date_waits_for_the_analysts_choice(wf, run_id):
    approve_through(wf, run_id, StageId.HISTORY)
    wf.edit_approved(run_id, StageId.BRIEF, {**VALID[StageId.BRIEF], "horizon": "24 months"}, note="longer")
    agents = Agents()
    job = run_all.run(wf, run_id, run_agent=agents, companyfacts=CF)
    assert agents.calls == []  # neither redrafted nor re-approved for the analyst
    assert job["stop"]["stage"] == 2 and job["stop"]["state"] == rd.STALE
    assert wf.status(run_id, StageId.BUSINESS) == Status.STALE


def test_every_stage_approved_means_nothing_to_do(wf, run_id):
    approve_through(wf, run_id, StageId.VIEW)
    agents = Agents()
    job = run_all.run(wf, run_id, run_agent=agents, companyfacts=CF)
    assert agents.calls == [] and job["stop"] is None
    assert job["status"] == run_all.DONE and "complete" in job["msg"]


# ------------------------------------------------------------------ the switch, cancel, failures
def test_with_the_switch_off_nothing_is_accepted(wf, run_id):
    approve_through(wf, run_id, StageId.BUSINESS)
    good = prop([REV1])
    job = run_all.run(wf, run_id, auto=False, run_agent=Agents({StageId.HISTORY: [good]}), companyfacts=CF)
    assert job["accepted"] == 0 and job["left"] == 1 and job["auto_accept"] is False
    assert wf.current(run_id, StageId.HISTORY).proposals[0].decision is None
    assert aa.log(wf.Session, run_id) == []


def test_cancel_stops_after_the_step_in_progress_and_keeps_what_was_saved(wf, run_id):
    approve_through(wf, run_id, StageId.BUSINESS)
    good = prop([REV1])
    agents = Agents({StageId.HISTORY: [good]})
    job = run_all.run(wf, run_id, run_agent=agents, companyfacts=CF, cancelled=lambda: bool(agents.calls))
    assert job["status"] == run_all.CANCELLED
    cur = wf.current(run_id, StageId.HISTORY)
    assert len(cur.proposals) == 1 and cur.proposals[0].decision is None  # kept, not accepted


def test_cancelled_before_it_starts_runs_no_agent(wf, run_id):
    agents = Agents()
    job = run_all.run(wf, run_id, run_agent=agents, cancelled=lambda: True)
    assert job["status"] == run_all.CANCELLED and agents.calls == []


def test_an_error_in_an_agent_is_reported_not_hidden(wf, run_id):
    job = run_all.run(wf, run_id, run_agent=Agents(fail=RuntimeError("boom")))
    assert job["status"] == run_all.FAILED and "boom" in job["msg"]
    assert wf.status(run_id, StageId.BRIEF) != Status.APPROVED


def test_sec_unreadable_is_said_and_nothing_is_accepted(wf, run_id, monkeypatch):
    from erw.services import verify as vf

    approve_through(wf, run_id, StageId.BUSINESS)
    monkeypatch.setattr(vf, "companyfacts_for", lambda cik: None)
    job = run_all.run(wf, run_id, run_agent=Agents({StageId.HISTORY: [prop([REV1])]}))
    step = job["steps"][-1]
    assert step["accepted"] == 0 and step["left"] == 1
    assert any("SEC EDGAR could not be read" in n for n in step["notes"])


def test_progress_is_reported_stage_by_stage(wf, run_id):
    approve_stage(wf, run_id, StageId.BRIEF)
    seen: list[tuple[int | None, str]] = []
    run_all.run(wf, run_id, run_agent=Agents(), progress=lambda j: seen.append((j["stage"], j["msg"])))
    assert (2, "Stage 2: running the agents…") in seen
    assert seen[-1][1].startswith("Stage 2")


# ------------------------------------------------------------------ the background job
def test_the_background_job_survives_a_reload_and_is_read_from_the_database(wf, run_id, monkeypatch):
    agents = Agents()
    monkeypatch.setattr(agent_runs, "run_agent", agents)
    assert run_all.state(wf.Session, run_id) == {"status": run_all.IDLE}
    first = run_all.start(wf, run_id)
    assert first["status"] in run_all.ACTIVE
    run_all.wait(run_id, timeout=30)
    assert not run_all.running(run_id)
    job = run_all.state(wf.Session, run_id)  # what a reloaded page reads
    assert job["status"] == run_all.DONE and job["stop"]["stage"] == 1
    assert agents.calls == [StageId.BRIEF]
    assert run_all.cancel(run_id) is False  # nothing running any more


def test_a_job_cut_off_by_a_restart_says_so(wf, run_id):
    run_all._save(wf.Session, run_id, {"status": run_all.WORKING, "msg": "Stage 3: running the agents…"})
    job = run_all.state(wf.Session, run_id)
    assert job["status"] == run_all.INTERRUPTED and "restarted" in job["msg"]


def test_the_background_job_uses_the_runs_switch(wf, run_id, monkeypatch):
    approve_through(wf, run_id, StageId.BUSINESS)
    monkeypatch.setattr(agent_runs, "run_agent", Agents({StageId.HISTORY: [prop([REV1])]}))
    aa.set_enabled(wf.Session, run_id, False)
    run_all.start(wf, run_id)
    run_all.wait(run_id, timeout=30)
    job = run_all.state(wf.Session, run_id)
    assert job["auto_accept"] is False and job["accepted"] == 0
    assert aa.enabled(wf.Session, run_id) is False  # saving the job did not turn the switch back on


# ------------------------------------------------------------------ what needs the analyst
def test_attention_lists_what_is_left_in_stage_order_with_reasons(wf, run_id):
    approve_through(wf, run_id, StageId.BUSINESS)
    good = prop([REV1, REV2])
    bad = prop([fact("gross_profit", "3M 2024-01-29..2024-04-28", 1.0)])
    job = run_all.run(wf, run_id, run_agent=Agents({StageId.HISTORY: [good, bad]}), companyfacts=CF)
    items = attention.build(wf, run_id, job)
    assert items and [i.stage for i in items] == sorted(i.stage for i in items)
    assert all(i.stage >= 3 for i in items)  # approved stages need nothing
    mine = [i for i in items if i.proposal_id == bad.proposal_id]
    assert mine and "not confirmed by SEC" in mine[0].why
    assert not [i for i in items if i.proposal_id == good.proposal_id]
    assert items[-1].kind == attention.WAIT and items[-1].stage == 4


def test_attention_says_approve_when_a_stage_is_ready(wf, run_id):
    approve_stage(wf, run_id, StageId.BRIEF)
    wf.create_draft(run_id, StageId.BUSINESS, VALID[StageId.BUSINESS])
    items = attention.build(wf, run_id)
    assert items[0].stage == 2
    assert [i.kind for i in items if i.stage == 2].count(attention.APPROVE) == 1


# ------------------------------------------------------------------ reasonableness flags in the list
def test_reasonableness_flags_join_the_list_with_their_benchmark(wf, runs, monkeypatch):
    from erw.services import sanity

    run = runs.start("flags", "ACME")
    wf.create_draft(run.run_id, StageId.BRIEF)
    seen = []

    def open_flags(wf_, run_id):
        seen.append(run_id)
        return [
            {
                "id": "valuation.terminal_growth",
                "stage": 1,  # the stage in work here: the list ends at the first stage that cannot start
                "group": "Valuation",
                "label": "Terminal growth",
                "text": "Terminal growth of 5.0% is above the 2.0% to 3.0% range.",
                "where": "Stage 5, Valuation inputs",
                "value": "5.0%",
                "benchmark": "2.0% to 3.0%",
                "source": "long-run nominal growth",
            },
            {"id": "odd", "stage": 9, "label": "not a stage"},
        ]

    monkeypatch.setattr(sanity, "attention", open_flags)
    items = [i for i in attention.build(wf, run.run_id, None) if i.kind == attention.FLAG]
    assert seen == [run.run_id] and len(items) == 1
    flag = items[0]
    assert (flag.stage, flag.what, flag.fix) == (1, "Terminal growth", "Stage 5, Valuation inputs")
    assert "above the 2.0% to 3.0% range" in flag.why and "long-run nominal growth" in flag.why


def test_a_failing_flag_source_adds_nothing_and_keeps_the_list(wf, runs, monkeypatch):
    from erw.services import sanity

    run = runs.start("flags", "ACME")
    wf.create_draft(run.run_id, StageId.BRIEF)

    def boom(wf_, run_id):
        raise RuntimeError("benchmarks could not be read")

    monkeypatch.setattr(sanity, "attention", boom)
    items = attention.build(wf, run.run_id, None)
    assert items and not [i for i in items if i.kind == attention.FLAG]


# ------------------------------------------------------------------ Stage 5 is calculated on the server
def _through_forecast(wf, run_id):
    from tests.unit.stage5.test_valuation_engine import forecast

    approve_through(wf, run_id, StageId.HISTORY)
    approve_stage(wf, run_id, StageId.FORECAST, forecast())


def test_stage_5_gets_a_stored_valuation_without_the_page(wf, run_id):
    from tests.unit.stage5.test_valuation_engine import INPUTS

    _through_forecast(wf, run_id)
    accepted = {"inputs": INPUTS}  # what accepting the agent's suggestions leaves on the draft
    wf.create_draft(run_id, StageId.VALUATION, accepted)
    job = run_all.run(wf, run_id, run_agent=Agents(), companyfacts=CF)
    step = next(s for s in job["steps"] if s["stage"] == 5)
    assert any(n.startswith("Valuation calculated") for n in step["notes"])
    payload = wf.current(run_id, StageId.VALUATION).payload
    assert payload["methods"] and payload["results"]["weighted_value"]
    assert payload["inputs"]["share_price"]["value"] == 40.0  # no input was changed
    # nothing is out of date: what is left is the analyst's (failing checks need a reason), never "Calculate"
    left = [
        i for item in rd.readiness(wf, run_id, StageId.VALUATION).items for i in getattr(item, "issues", [])
    ]
    assert not any("Calculate" in str(i) for i in left)
    assert str(wf.status(run_id, StageId.VALUATION)).endswith("draft")  # and it never approves


def test_stage_5_is_not_recalculated_when_it_is_already_right_or_typed_by_hand(wf, run_id):
    from erw.services import valuation_calc
    from tests.unit.stage5.test_valuation_engine import INPUTS

    _through_forecast(wf, run_id)
    wf.create_draft(run_id, StageId.VALUATION, {"inputs": INPUTS})
    assert valuation_calc.refresh(wf, run_id)[0] is True
    assert valuation_calc.refresh(wf, run_id) == (False, "")  # already matches its inputs
    wf.update_draft(run_id, StageId.VALUATION, VALID[StageId.VALUATION])  # typed by hand: no engine inputs
    done, said = valuation_calc.refresh(wf, run_id)
    assert done is False and "typed by hand" in said
    assert wf.current(run_id, StageId.VALUATION).payload["methods"] == VALID[StageId.VALUATION]["methods"]


def test_a_valuation_that_cannot_be_calculated_is_said_and_the_draft_is_kept(wf, run_id, monkeypatch):
    from erw.engine import valuation as val
    from erw.services import valuation_calc
    from tests.unit.stage5.test_valuation_engine import INPUTS

    _through_forecast(wf, run_id)
    wf.create_draft(run_id, StageId.VALUATION, {"inputs": INPUTS})

    def boom(*a, **k):
        raise ZeroDivisionError("no shares")

    monkeypatch.setattr(val, "compute", boom)
    done, said = valuation_calc.refresh(wf, run_id)
    assert done is False and "could not be calculated" in said and "no shares" in said
    assert not wf.current(run_id, StageId.VALUATION).payload.get("methods")
