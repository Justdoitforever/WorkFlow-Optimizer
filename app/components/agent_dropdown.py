"""Agent panel dropdown in the stage header (layout in app/components/stage_panel.py).

* The "Agent" button toggles the collapsible agent panel under the stage header. Open/closed is kept
  per stage in ``pid("agent-open", stage)`` (session storage: survives switching stages and a reload
  in the same browser tab).
* The button shows how many proposals are still pending for the current run and stage. It refreshes
  whenever the proposals list is written (run picked, agent run, decision recorded), so the count is
  right even while the panel is closed. Next to it: how many are done ("41/53 done"), with the split
  between figures verified against SEC XBRL and decisions you made yourself in its tooltip.
* Each stage tab in the stepper carries the same "done/total" when the stage has proposals.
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
    """Stage tab text: the title, plus "· 41/53" (done of proposals) when the stage has proposals."""
    title = STAGES[stage].title
    if not status.total:
        return title
    return f"{title} · {status.done}/{status.total}" + (" ✓" if status.done == status.total else "")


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
        Input("research-run", "value"),
        Input(pid("agent-count", ALL), "children"),
    )
    def _steps(run_id, _counts):  # type: ignore[no-untyped-def]
        return [
            step_label(StageId(int(o["id"]["stage"])), stage_status(run_id, StageId(int(o["id"]["stage"]))))
            for o in ctx.outputs_list
        ]
