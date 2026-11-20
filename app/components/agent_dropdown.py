"""Agent panel dropdown in the stage header (layout in app/components/stage_panel.py).

* The "Agent" button toggles the collapsible agent panel under the stage header. Open/closed is kept
  per stage in ``pid("agent-open", stage)`` (session storage: survives switching stages and a reload
  in the same browser tab).
* The button shows how many proposals are still pending for the current run and stage. It refreshes
  whenever the proposals list re-renders (run picked, agent run, decision recorded), so the count is
  right even while the panel is closed.
"""

from __future__ import annotations

from typing import Any

from dash import MATCH, Input, Output, State, ctx, no_update

from app.components.stage_panel import pid
from erw.domain.models import StageId


def pending_count(run_id: str | None, stage: StageId) -> int:
    if not run_id:
        return 0
    from app.services import workflow  # late: app.services opens the database

    current = workflow().current(run_id, stage)
    return sum(1 for p in current.proposals if p.decision is None) if current else 0


def count_label(n: int) -> tuple[str, str]:
    """(text, className) for the pending badge on the Agent button."""
    return f"{n} pending", "erw-agent-count" + (" erw-agent-count-wait" if n else "")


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
        Input(pid("proposals", MATCH), "children"),
        State("research-run", "value"),
        State(pid("proposals", MATCH), "id"),
    )
    def _count(_proposals, run_id, proposals_id):  # type: ignore[no-untyped-def]
        stage = StageId(int((proposals_id or ctx.outputs_list[0]["id"])["stage"]))
        return count_label(pending_count(run_id, stage))
