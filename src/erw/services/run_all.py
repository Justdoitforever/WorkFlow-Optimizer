"""Run all: every stage's agents in order, as far as the review gates allow, in the background.

:func:`run` walks Stages 1 to 6. An approved stage is left alone. The first stage that is not approved
gets its agents run (the stage agent and every extra agent, exactly as the stage's own "Run agent"
button: :func:`erw.services.agent_runs.run_agent`), then the suggestions that are safe by the rule in
:mod:`erw.services.auto_accept` are accepted, unless the run's switch is off. Then it stops: the next
stage builds on this one's *approved* output, and approving is always the analyst's click. So one press
does one stage's worth of machine work, and after each approval the next press carries on from there.
It never approves, submits or sends back anything, and it never touches a stage that is in review or
out of date (those wait for the analyst's decision).

Stage 5 has one more step: its valuation is computed in the browser by the page's Calculate button, so a
draft nobody opened had no result and could not be approved. After the Stage 5 agents, the valuation is
computed and stored on the server from the approved forecast and the inputs the draft holds
(:func:`erw.services.valuation_calc.refresh`).

What is left for the analyst is listed by :mod:`erw.services.attention`.

**Background job.** :func:`start` runs it on a thread and returns at once; the page polls :func:`state`.
The job's state is written to ``run_auto.job`` after every step, so it survives a page reload; if the
app itself restarts mid-run the state says so and the next press carries on (work already saved stays).
:func:`cancel` stops it after the step in progress (an agent call is not interrupted half-way, so no
stage is ever left half-written). One job runs at a time on this machine: a second run waits its turn,
which keeps memory flat (docs/perf/memory.md).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from erw.db.tables_auto import RunAutoRow
from erw.domain.models import StageId, utcnow
from erw.domain.stages import STAGES
from erw.services import auto_accept
from erw.services import readiness as rd
from erw.services.approvals import StageWorkflow
from erw.services.stale import WorkflowError

IDLE, WAITING, WORKING, DONE, CANCELLED, FAILED, INTERRUPTED = (
    "idle",
    "waiting",
    "working",
    "done",
    "cancelled",
    "failed",
    "interrupted",
)
ACTIVE = (WAITING, WORKING)
SKIPPED, RAN, STOPPED = "skipped", "ran", "stopped"

Progress = Callable[[dict[str, Any]], None]


def _name(stage: StageId | int) -> str:
    return STAGES[StageId(int(stage))].title


def stop_reason(r: rd.Readiness, solo: bool = True) -> str:
    """Why Run all cannot go past this stage, in the analyst's words."""
    n = int(r.stage)
    if r.state == rd.READY:
        verb = "Approve" if solo else "Submit"
        return f"Stage {n} has everything it needs. {verb} it to continue; Run all never approves a stage."
    if r.state == rd.DRAFT:
        left = [i for i in r.items if not i.done]
        pending = r.pending_suggestions
        parts = []
        if pending:
            parts.append(f"{pending} suggestion{'' if pending == 1 else 's'} to review")
        rules = sum(i.count for i in left if i.key.startswith("rule-"))
        if rules:
            parts.append(f"{rules} checklist item{'' if rules == 1 else 's'} to fix")
        return f"Stage {n} needs you: {' and '.join(parts) or 'the checklist is not complete'}."
    if r.state == rd.IN_REVIEW:
        return f"Stage {n} is in review: it waits for approval or a send-back."
    if r.state == rd.STALE:
        return (
            f"Stage {n} is out of date ({r.note or 'an earlier stage changed'}): choose a new draft on the "
            "new inputs or re-approve it unchanged."
        )
    if r.state == rd.BLOCKED and r.blocked_by is not None:
        return f"Stage {n} waits for Stage {int(r.blocked_by)} to be approved."
    if r.state == rd.NOT_STARTED:
        return f"Stage {n} has nothing yet: fill in its work area."
    return f"Stage {n}: {rd.STATE_LABEL.get(r.state, r.state)}."


def run(
    wf: StageWorkflow,
    run_id: str,
    *,
    auto: bool = True,
    progress: Progress | None = None,
    cancelled: Callable[[], bool] | None = None,
    companyfacts: dict[str, Any] | None = None,
    run_agent: Callable[..., Any] | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    """Run the stages' agents as far as the gates allow. Synchronous; :func:`start` runs it on a thread.

    Returns the job: ``status``, ``steps`` (one per stage looked at: what was done, how many suggestions
    were added, accepted for the analyst and left), ``stop`` (the stage and the reason it stopped) and
    the totals. ``companyfacts`` and ``run_agent`` are for tests."""
    from erw.agents.base import AGENTS
    from erw.services import agent_runs

    run_agent = run_agent or agent_runs.run_agent
    began = clock()
    job: dict[str, Any] = {
        "status": WORKING,
        "stage": None,
        "msg": "Starting…",
        "steps": [],
        "stop": None,
        "auto_accept": bool(auto),
        "accepted": 0,
        "accepted_figures": 0,
        "left": 0,
        "started_at": utcnow().isoformat(timespec="seconds"),
        "finished_at": "",
        "seconds": 0.0,
    }

    def tell(msg: str, stage: StageId | None = None) -> None:
        job["msg"] = msg
        job["stage"] = int(stage) if stage is not None else job["stage"]
        job["seconds"] = round(clock() - began, 1)
        if progress is not None:
            progress(job)

    def finish(status: str, msg: str) -> dict[str, Any]:
        job["status"] = status
        job["finished_at"] = utcnow().isoformat(timespec="seconds")
        tell(msg)
        return job

    def stopped_by_user() -> bool:
        return bool(cancelled and cancelled())

    try:
        for stage in StageId:
            if stopped_by_user():
                return finish(CANCELLED, "Cancelled. Everything saved up to here is kept.")
            n = int(stage)
            r = rd.readiness(wf, run_id, stage)
            if r.state == rd.APPROVED:
                job["steps"].append({"stage": n, "action": SKIPPED, "message": "Approved: left as it is."})
                continue
            if r.state in (rd.BLOCKED, rd.IN_REVIEW, rd.STALE):
                reason = stop_reason(r, wf.solo)
                job["steps"].append({"stage": n, "action": STOPPED, "message": reason})
                at = int(r.blocked_by) if r.state == rd.BLOCKED and r.blocked_by is not None else n
                if job["stop"] is None:
                    job["stop"] = {"stage": at, "reason": reason, "state": r.state}
                break
            t0 = clock()
            step: dict[str, Any] = {
                "stage": n,
                "action": RAN,
                "message": "",
                "proposals": 0,
                "accepted": 0,
                "accepted_figures": 0,
                "left": 0,
                "notes": [],
            }
            if any(i.key == "upstream" and not i.done for i in r.items):
                # the draft was made before an earlier stage was re-approved: start it again on that
                wf.create_draft(run_id, stage, note="new draft on the newly approved earlier stage (Run all)")
            if stage in AGENTS:
                tell(f"Stage {n}: running the agents…", stage)
                try:
                    msg, info = run_agent(wf, run_id, stage)
                    step["message"] = msg
                    step["proposals"] = int(getattr(info, "proposals", 0) or 0)
                    step["notes"] = list(getattr(info, "notes", []) or [])
                except WorkflowError as exc:
                    step["message"] = f"The agents could not run: {exc}"
            else:
                step["message"] = "This stage has no agent."
            if stopped_by_user():
                job["steps"].append(step)
                return finish(CANCELLED, f"Cancelled after Stage {n}'s agents. Their suggestions are kept.")
            if auto:
                tell(f"Stage {n}: checking which suggestions are safe to accept…", stage)
                done = auto_accept.apply(wf, run_id, stage, companyfacts)
                step["accepted"] = len(done.accepted)
                step["accepted_figures"] = done.figures
                # why each figure or fact was left (judgment items need no reason: they are never accepted)
                step["left_reasons"] = {
                    v.proposal_id: v.reason
                    for v in done.left
                    if not v.reason.startswith("needs your judgment")
                }
                if not done.sec_read:
                    step["notes"].append(
                        "SEC EDGAR could not be read for the check, so nothing was accepted for you."
                    )
            if stage == StageId.VALUATION:
                # Stage 5 has no stored result until someone presses Calculate on its page: compute it
                # here from the approved forecast and the inputs the draft holds (no input is changed)
                tell(f"Stage {n}: calculating the valuation…", stage)
                from erw.services import valuation_calc

                _, said = valuation_calc.refresh(wf, run_id)
                if said:
                    step["notes"].append(said)
            after = rd.readiness(wf, run_id, stage)
            step["left"] = after.pending_suggestions
            step["state"] = after.state
            step["seconds"] = round(clock() - t0, 1)
            job["steps"].append(step)
            job["accepted"] += step["accepted"]
            job["accepted_figures"] += step["accepted_figures"]
            job["left"] += step["left"]
            if after.state != rd.APPROVED:
                job["stop"] = {"stage": n, "reason": stop_reason(after, wf.solo), "state": after.state}
                break
        if job["stop"] is None:
            return finish(DONE, "Every stage is approved: the run is complete.")
        return finish(DONE, job["stop"]["reason"])
    except Exception as exc:  # noqa: BLE001 - shown to the analyst; what was saved stays
        return finish(FAILED, f"Run all stopped on an error: {type(exc).__name__}: {exc}")


# ------------------------------------------------------------------ the background job
_GUARD = threading.Lock()
_ONE_AT_A_TIME = threading.Lock()
_THREADS: dict[str, threading.Thread] = {}
_CANCEL: dict[str, threading.Event] = {}


def _save(session_factory: Any, run_id: str, job: dict[str, Any]) -> None:
    with session_factory.begin() as s:
        row = s.get(RunAutoRow, run_id)
        if row is None:
            s.add(RunAutoRow(run_id=run_id, auto_accept=True, job=dict(job), updated_at=utcnow()))
        else:
            row.job = dict(job)
            row.updated_at = utcnow()


def running(run_id: str | None) -> bool:
    with _GUARD:
        t = _THREADS.get(run_id or "")
        return t is not None and t.is_alive()


def state(session_factory: Any, run_id: str | None) -> dict[str, Any]:
    """The run's last (or current) Run all job; ``{"status": "idle"}`` when it never ran. A job the
    database says is working with no thread behind it was cut off by a restart of the app."""
    if not run_id:
        return {"status": IDLE}
    with session_factory() as s:
        row = s.get(RunAutoRow, run_id)
        job = dict(row.job or {}) if row is not None else {}
    if not job:
        return {"status": IDLE}
    if job.get("status") in ACTIVE and not running(run_id):
        job["status"] = INTERRUPTED
        job["msg"] = (
            "The app restarted while Run all was working. Press Run all to carry on: what was saved "
            "before the restart is kept."
        )
    return job


def start(wf: StageWorkflow, run_id: str) -> dict[str, Any]:
    """Start Run all for a run in the background and return its state at once. A run whose job is
    already working is left alone (pressing twice does not start it twice)."""
    factory = wf.Session
    with _GUARD:
        t = _THREADS.get(run_id)
        if t is not None and t.is_alive():
            return state_unlocked(factory, run_id)
        cancel_event = threading.Event()
        _CANCEL[run_id] = cancel_event
        auto = auto_accept.enabled(factory, run_id)
        first: dict[str, Any] = {
            "status": WAITING if _ONE_AT_A_TIME.locked() else WORKING,
            "stage": None,
            "msg": "Waiting for another Run all to finish…" if _ONE_AT_A_TIME.locked() else "Starting…",
            "steps": [],
            "stop": None,
            "auto_accept": auto,
        }
        _save(factory, run_id, first)

        def work() -> None:
            with _ONE_AT_A_TIME:
                if cancel_event.is_set():
                    _save(factory, run_id, {**first, "status": CANCELLED, "msg": "Cancelled before it ran."})
                    return
                job = run(
                    wf,
                    run_id,
                    auto=auto,
                    progress=lambda j: _save(factory, run_id, j),
                    cancelled=cancel_event.is_set,
                )
                _save(factory, run_id, job)

        thread = threading.Thread(target=work, name=f"run-all-{run_id}", daemon=True)
        _THREADS[run_id] = thread
        thread.start()
        return first


def state_unlocked(session_factory: Any, run_id: str) -> dict[str, Any]:
    with session_factory() as s:
        row = s.get(RunAutoRow, run_id)
        return dict(row.job or {}) if row is not None else {"status": IDLE}


def cancel(run_id: str | None) -> bool:
    """Ask the run's job to stop after the step in progress. Returns whether a job was running."""
    with _GUARD:
        t = _THREADS.get(run_id or "")
        ev = _CANCEL.get(run_id or "")
        if t is None or not t.is_alive() or ev is None:
            return False
        ev.set()
        return True


def wait(run_id: str, timeout: float | None = None) -> None:
    """Block until the run's job thread has ended (tests, and scripts that time a run)."""
    with _GUARD:
        t = _THREADS.get(run_id)
    if t is not None:
        t.join(timeout)
