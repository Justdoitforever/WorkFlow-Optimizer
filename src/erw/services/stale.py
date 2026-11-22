"""Hand-off and STALE propagation rules (blueprint 2.4 "Stale propagation rule").

* Stage N's input is a copy of the approved payloads of stages 1..N-1; their output ids are
  recorded as ``parent_output_ids``.
* When an approved output is superseded (edited, or re-approved), every live output whose
  ``parent_output_ids`` contains it becomes STALE with a note saying what changed.
  Nothing is recalculated: the analyst chooses "re-run on new inputs" or "re-approve unchanged".
"""

from __future__ import annotations

from erw.domain.models import StageId, StageInput, Status
from erw.services.repository import Repository


class WorkflowError(RuntimeError):
    """An action the workflow rules do not allow. The message is shown to the analyst."""


def inherited_input(repo: Repository, run_id: str, stage: StageId) -> tuple[StageInput, list[str]]:
    inherited: dict[str, object] = {}
    parents: list[str] = []
    for up in stage.upstream:
        row = repo.approved(run_id, up)
        if row is None:
            raise WorkflowError(
                f"Stage {int(up)} isn't approved yet. Open Stage {int(up)} and press Approve stage: "
                f"Stage {int(stage)} builds on its approved output."
            )
        inherited[up.key] = row.payload_json
        parents.append(row.output_id)
    return StageInput(inherited=inherited), parents


def current_parent_ids(repo: Repository, run_id: str, stage: StageId) -> list[str] | None:
    ids = []
    for up in stage.upstream:
        row = repo.approved(run_id, up)
        if row is None:
            return None
        ids.append(row.output_id)
    return ids


def check_fresh(repo: Repository, run_id: str, stage: StageId, parent_ids: list[str]) -> None:
    current = current_parent_ids(repo, run_id, stage)
    if current is None:
        raise WorkflowError("An upstream stage is not approved.")
    if list(parent_ids) != current:
        raise WorkflowError(
            "Upstream approved outputs changed since this version was made. Re-run or re-approve."
        )


def propagate(repo: Repository, run_id: str, superseded_ids: set[str], reason: str) -> list[StageId]:
    """Mark every live output that used any of ``superseded_ids`` as STALE. Returns stages marked."""
    marked: list[StageId] = []
    for row in repo.live_rows(run_id):
        if row.status == Status.STALE.value:
            continue
        if superseded_ids.intersection(row.parent_output_ids):
            row.status = Status.STALE.value
            row.note = f"STALE: {reason}"
            marked.append(StageId(row.stage))
    repo.s.flush()
    return sorted(set(marked))
