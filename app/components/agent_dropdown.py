"""Agent panel dropdown in the stage header (layout in app/components/stage_panel.py).

* The "Agent" button toggles the collapsible agent panel under the stage header. Open/closed is kept
  per stage in ``pid("agent-open", stage)`` (session storage: survives switching stages and a reload
  in the same browser tab).
* The button shows how many proposals are still pending for the current run and stage. It refreshes
  whenever the proposals list is written (run picked, agent run, decision recorded), so the count is
  right even while the panel is closed. Next to it: how many are done ("41/53 done"), with the split
  between figures verified against SEC XBRL and decisions you made yourself in its tooltip.
* Each stage tab in the stepper carries the same "done/total" when the stage has proposals, and an
  icon and colour for where the stage stands: not started, draft, ready to approve, approved, out of
  date (``step_class``, from erw.services.readiness; icons in app/assets/approval.css). The count says
  how many suggestions are decided; only the approved mark says the stage is signed off.
"""

from __future__ import annotations

from typing import Any

from dash import ALL, MATCH, Input, Output, State, ctx, no_update

from app.components.stage_panel import pid
from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.services.verify import ReviewStatus, review_status


def pending_count(run_id: str | None, stage: StageId) -> int:
    if not run_id:
        return 0
    from app.services import workflow  # late: app.services opens the database

    current = workflow().current(run_id, stage)
    return sum(1 for p in current.proposals if p.decision is None) if current else 0


def count_label(n: int, status: ReviewStatus | None = None) -> tuple[str, str]:
    """(text, className) for the pending badge on the Agent button."""
    text = f"{n} pending" + (f" · {status.done}/{status.total} done" if status and status.total else "")
    return text, "erw-agent-count" + (" erw-agent-count-wait" if n else "")


def stage_status(run_id: str | None, stage: StageId) -> ReviewStatus:
    if not run_id:
        return ReviewStatus()
    from app.services import workflow  # late: app.services opens the database

    wf = workflow()
    return review_status(wf, wf.current(run_id, stage))


def step_label(stage: StageId, status: ReviewStatus) -> str:
    """Stage tab text: the title, plus "· 41/53" (done of proposals) when the stage has proposals.
    No tick when all are done: a tick on a tab means the stage is approved (``step_class``)."""
    title = STAGES[stage].title
    if not status.total:
        return title
    return f"{title} · {status.done}/{status.total}"


def step_state(run_id: str | None, stage: StageId) -> str:
    """Where the stage stands (a state of erw.services.readiness); "" with no run open."""
    if not run_id:
        return ""
    from app.services import workflow  # late: app.services opens the database
    from erw.services.readiness import readiness

    return readiness(workflow(), run_id, stage).state


def step_class(state: str, selected: bool = False) -> str:
    """Tab class: the stepper's own, plus the state's (icon and colour in app/assets/approval.css)."""
    base = "erw-step--selected" if selected else "erw-step"
    return f"{base} erw-step-is-{state}" if state else base


def register_callbacks(app: Any) -> None:
    @app.callback(
        Output(pid("agent-open", MATCH), "data"),
        Input(pid("agent-toggle", MATCH), "n_clicks"),
        State(pid("agent-open", MATCH), "data"),
        prevent_initial_call=True,
    )
    def _toggle(n, is_open):  # type: ignore[no-untyped-def]
        return not bool(is_open) if n else no_update

    @app.callback(
        Output(pid("agent-collapse", MATCH), "is_open"),
        Output(pid("agent-toggle", MATCH), "className"),
        Input(pid("agent-open", MATCH), "data"),
    )
    def _show(is_open):  # type: ignore[no-untyped-def]
        return bool(is_open), "erw-agent-toggle" + (" open" if is_open else "")

    @app.callback(
        Output(pid("agent-count", MATCH), "children"),
        Output(pid("agent-count", MATCH), "className"),
        Output(pid("agent-count", MATCH), "title"),
        # The list's signature (app/components/delta.py), written whenever the list is: listening to
        # the list itself made the browser send all of it (200 to 600 KB) back with every change.
        Input(pid("sent", MATCH), "data"),
        State("research-run", "value"),
        State(pid("proposals", MATCH), "id"),
    )
    def _count(_sent, run_id, proposals_id):  # type: ignore[no-untyped-def]
        stage = StageId(int((proposals_id or ctx.outputs_list[0]["id"])["stage"]))
        status = stage_status(run_id, stage)
        return (
            *count_label(status.pending if status.total else pending_count(run_id, stage), status),
            status.sentence(),
        )

    @app.callback(
        Output(pid("step", ALL), "label"),
        Output(pid("step", ALL), "className"),
        Output(pid("step", ALL), "selected_className"),
        Input("research-run", "value"),
        # every decision, save and approval redraws its stage's next-step bar, so the tabs follow all of
        # them (the Agent button's count, listened to before, does not change when a stage is approved)
        Input(pid("gate", ALL), "children"),
    )
    def _steps(run_id, _gates):  # type: ignore[no-untyped-def]
        stages = [StageId(int(o["id"]["stage"])) for o in ctx.outputs_list[0]]
        states = [step_state(run_id, s) for s in stages]
        return (
            [step_label(s, stage_status(run_id, s)) for s in stages],
            [step_class(state) for state in states],
            [step_class(state, selected=True) for state in states],
        )
