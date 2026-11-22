"""Where a stage stands on the way to approval, in the analyst's terms.

``readiness()`` turns a stage's latest version into one state and a checklist:

    blocked      an earlier stage is not approved, so this one cannot start
    not_started  nothing saved yet
    draft        a draft with something left on the checklist
    ready        a draft with every item done: it can be approved
    in_review    submitted, waiting for approval
    sent_back    returned for rework
    approved     signed off; later stages use it
    stale        approved or drafted on an earlier stage that has since changed

The checklist is read from ``approvals.blockers`` (what ``StageWorkflow.approve`` enforces) and worded by
the stage's ``checks`` (erw.domain.stages.base), so it is the same on every stage and for any company,
and it cannot show "ready" for a version that approval would refuse.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from erw.domain.models import StageId, StageOutput, Status
from erw.domain.stages import STAGES
from erw.services.approvals import StageWorkflow, blockers

BLOCKED, NOT_STARTED, DRAFT, READY = "blocked", "not_started", "draft", "ready"
IN_REVIEW, SENT_BACK, APPROVED, STALE = "in_review", "sent_back", "approved", "stale"
STATE_LABEL = {
    BLOCKED: "Waiting for an earlier stage",
    NOT_STARTED: "Not started",
    DRAFT: "Draft",
    READY: "Ready to approve",
    IN_REVIEW: "In review",
    SENT_BACK: "Sent back",
    APPROVED: "Approved",
    STALE: "Out of date",
}
# Where an unmet item is fixed: the agent panel's suggestions, the stage's work area, or a new draft.
FIX_SUGGESTIONS, FIX_WORK, FIX_REDRAFT = "agent", "work", "redraft"


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    done: bool
    detail: list[str] = field(default_factory=list)  # what exactly is missing
    count: int = 0  # how many things are left on this item
    fix: str = ""  # FIX_* : where to go to fix it


@dataclass(frozen=True)
class Readiness:
    stage: StageId
    state: str
    items: list[Item] = field(default_factory=list)
    blocked_by: StageId | None = None  # the earlier stage that is not approved
    blocked_by_ready: bool = False  # ...and that stage could be approved right now
    note: str = ""  # why it is out of date, or why it was sent back
    version: int | None = None

    @property
    def done(self) -> int:
        return sum(1 for i in self.items if i.done)

    @property
    def total(self) -> int:
        return len(self.items)

    @property
    def pending_suggestions(self) -> int:
        return next((i.count for i in self.items if i.key == "suggestions"), 0)

    def summary(self) -> str:
        """The compact line for the stage header: "Ready to approve", "3 of 5 done", "Approved"."""
        if self.state in (DRAFT, IN_REVIEW) and self.total:
            return f"{self.done} of {self.total} done"
        return STATE_LABEL[self.state]


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def checklist(
    stage: StageId,
    payload: dict[str, Any],
    inherited: dict[str, Any] | None,
    proposals_total: int,
    undecided: int,
    upstream: str = "",
) -> list[Item]:
    """The approval checks of one version as checklist items, in the order the analyst meets them."""
    found = blockers(stage, payload, inherited, undecided, upstream)
    items: list[Item] = []
    if stage.upstream:
        items.append(
            Item(
                "upstream",
                "Built on the approved earlier stages"
                if not found.upstream
                else "An earlier stage changed after this draft was made",
                not found.upstream,
                [found.upstream] if found.upstream else [],
                int(bool(found.upstream)),
                FIX_REDRAFT,
            )
        )
    if found.undecided:
        label = f"{_plural(found.undecided, 'suggestion', 'suggestions')} still to review"
    elif proposals_total:
        label = f"All {_plural(proposals_total, 'suggestion', 'suggestions')} reviewed"
    else:
        label = "No suggestions waiting for a decision"
    items.append(Item("suggestions", label, not found.undecided, [], found.undecided, FIX_SUGGESTIONS))
    for i, rule in enumerate(STAGES[stage].checklist(found.issues)):
        label = rule.label if rule.done else f"{rule.label}: {len(rule.issues)} to fix"
        items.append(Item(f"rule-{i}", label, rule.done, list(rule.issues), len(rule.issues), FIX_WORK))
    return items


def readiness(
    wf: StageWorkflow | None,
    run_id: str,
    stage: StageId,
    current: StageOutput | None = None,
    payload: dict[str, Any] | None = None,
    *,
    look_up: bool = True,
) -> Readiness:
    """State and checklist of ``stage``. ``current``: its latest version if the caller already read it
    (``look_up=False`` then means "there is none"); ``payload``: the draft as just saved, when the
    caller has it at hand.

    ``wf=None`` (the caller has the version but no database at hand) skips the look at the earlier
    stages. Nothing is lost for an existing version: one whose earlier stage changed is already marked
    STALE (erw.services.stale.propagate), which is a state of its own here."""
    missing: StageId | None = None
    parent_ids = list(current.parent_output_ids) if current is not None else []
    if wf is not None:
        if current is None and look_up:
            current = wf.current(run_id, stage)
        missing, parent_ids = wf.upstream_gap(run_id, stage)
    if current is None or current.status == Status.SUPERSEDED:
        if missing is not None:
            up = readiness(wf, run_id, missing)
            return Readiness(stage, BLOCKED, blocked_by=missing, blocked_by_ready=up.state == READY)
        return Readiness(stage, NOT_STARTED)
    version = current.version
    if current.status == Status.APPROVED:
        return Readiness(stage, APPROVED, version=version)
    if current.status == Status.STALE:
        return Readiness(stage, STALE, note=current.note.removeprefix("STALE: "), version=version)
    if current.status == Status.SENT_BACK:
        return Readiness(stage, SENT_BACK, note=current.note, version=version)
    upstream = ""
    if missing is not None:
        upstream = f"Stage {int(missing)} is no longer approved."
    elif list(current.parent_output_ids) != parent_ids:
        upstream = "Start a new draft to pick up the newly approved earlier stage."
    undecided = sum(1 for p in current.proposals if p.decision is None)
    items = checklist(
        stage,
        current.payload if payload is None else payload,
        current.input.inherited,
        len(current.proposals),
        undecided,
        upstream,
    )
    if current.status == Status.IN_REVIEW:
        return Readiness(stage, IN_REVIEW, items, version=version)
    return Readiness(stage, READY if all(i.done for i in items) else DRAFT, items, version=version)
