"""Stage lifecycle and the analyst review gate. Every transition goes through ``StageWorkflow``.

Gate actions per blueprint: approve, edit, send back. Per proposal: accept, edit, reject.
Every decision on AI output is written to ``feedback_log`` and published as a ReviewEvent.

Typical flow for one stage::

    wf.create_draft(run, stage)                   # pulls inherited input from approved upstream
    wf.add_proposals(run, stage, [Proposal(...)]) # agent output, with evidence
    wf.decide_proposal(run, stage, pid, Decision.ACCEPTED)
    wf.submit(run, stage)
    wf.approve(run, stage)                        # runs the stage's approval rule

One analyst working alone signs a stage off with ``wf.approve_stage(run, stage)``: submit and approve in
one step, both recorded. What stands between a version and approval is ``blockers()``; ``approve`` and
the checklist the analyst sees (erw.services.readiness) both read it, so they cannot disagree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from erw.domain.models import (
    Decision,
    Proposal,
    ReasonCode,
    ReviewEvent,
    StageId,
    StageInput,
    StageOutput,
    Status,
    UserInput,
    utcnow,
)
from erw.domain.stages import STAGES
from erw.services import events
from erw.services.repository import Repository
from erw.services.stale import WorkflowError, check_fresh, inherited_input, propagate

OPEN = {Status.DRAFT.value, Status.IN_REVIEW.value, Status.SENT_BACK.value, Status.STALE.value}


@dataclass(frozen=True)
class Blockers:
    """Everything that stops a version from being approved. Empty means it can be approved now."""

    upstream: str = ""  # why it is not built on the current approved earlier stages ("" = it is)
    undecided: int = 0  # AI proposals still waiting for accept, edit or reject
    issues: list[str] = field(default_factory=list)  # the stage's approval rule (StageSpec.approval_issues)

    @property
    def clear(self) -> bool:
        return not (self.upstream or self.undecided or self.issues)


def blockers(
    stage: StageId,
    payload: dict[str, Any],
    inherited: dict[str, Any] | None,
    undecided: int,
    upstream: str = "",
) -> Blockers:
    """The approval checks for one version: the only place they are put together."""
    return Blockers(upstream, undecided, STAGES[stage].approval_issues(payload, inherited))


def _inherited(row: Any) -> dict[str, Any]:
    """Approved upstream payloads the version was built on (StageInput.inherited)."""
    data = row.input_json or {}
    return dict(data.get("inherited") or {}) if isinstance(data, dict) else {}


def set_path(payload: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    """Copy of ``payload`` with ``value`` written at dotted ``path`` (creates dicts as needed).

    A path ending in ``[]`` appends instead of replacing: ``"facts[]"`` extends the ``facts`` list with
    ``value`` (a list, or one item), so several proposals can each add rows to the same list."""
    out = dict(payload)
    node = out
    keys = path.split(".")
    for key in keys[:-1]:
        child = dict(node.get(key) or {})
        node[key] = child
        node = child
    last = keys[-1]
    if last.endswith("[]"):
        name = last[:-2]
        items = value if isinstance(value, list) else [value]
        node[name] = [*(node.get(name) or []), *items]
    else:
        node[last] = value
    return out


def _without_items(payload: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    """Copy of ``payload`` with the items ``value`` appended at ``path`` (``facts[]``) taken out again:
    one occurrence of each, the last one in the list, so an equal item that was there before stays."""
    out = dict(payload)
    node = out
    keys = path.split(".")
    for key in keys[:-1]:
        child = dict(node.get(key) or {})
        node[key] = child
        node = child
    name = keys[-1].removesuffix("[]")
    items = list(node.get(name) or [])
    for gone in value if isinstance(value, list) else [value]:
        for i in range(len(items) - 1, -1, -1):
            if items[i] == gone:
                del items[i]
                break
    node[name] = items
    return out


class StageWorkflow:
    def __init__(
        self, session_factory: sessionmaker[Session], analyst: str = "analyst", reviewer: str | None = None
    ) -> None:
        self.Session = session_factory
        self.analyst = analyst
        self.reviewer = (reviewer or "").strip() or analyst  # who approves; the analyst unless configured

    @property
    def solo(self) -> bool:
        """One person writes and approves (no separate reviewer configured)."""
        return self.reviewer == self.analyst

    # ---------------------------------------------------------------- reads
    def status(self, run_id: str, stage: StageId) -> str:
        with self.Session() as s:
            row = Repository(s).latest(run_id, stage)
            return row.status if row else "not_started"

    def current(self, run_id: str, stage: StageId) -> StageOutput | None:
        with self.Session() as s:
            repo = Repository(s)
            row = repo.latest(run_id, stage)
            return repo.to_output(row) if row else None

    def approved(self, run_id: str, stage: StageId) -> StageOutput | None:
        with self.Session() as s:
            repo = Repository(s)
            row = repo.approved(run_id, stage)
            return repo.to_output(row) if row else None

    def history(self, run_id: str, stage: StageId, *, proposals: bool = True) -> list[StageOutput]:
        """Every version, oldest first. ``proposals=False`` leaves each version's proposals out, for a
        list that shows only version, status, author, date and note."""
        with self.Session() as s:
            repo = Repository(s)
            return [repo.to_output(r, proposals=proposals) for r in repo.versions(run_id, stage)]

    def upstream_gap(self, run_id: str, stage: StageId) -> tuple[StageId | None, list[str]]:
        """(first earlier stage with no approved output, or None; ids of the approved earlier outputs)."""
        with self.Session() as s:
            repo = Repository(s)
            ids: list[str] = []
            for up in stage.upstream:
                output_id = repo.approved_id(run_id, up)
                if output_id is None:
                    return up, ids
                ids.append(output_id)
            return None, ids

    def preview_input(self, run_id: str, stage: StageId) -> StageInput:
        """Inherited input a new draft would get now (raises if upstream is not approved)."""
        with self.Session() as s:
            return inherited_input(Repository(s), run_id, stage)[0]

    # --------------------------------------------------------------- drafts
    def create_draft(
        self,
        run_id: str,
        stage: StageId,
        payload: dict[str, Any] | None = None,
        *,
        overrides: dict[str, Any] | None = None,
        author: str | None = None,
        note: str = "",
    ) -> StageOutput:
        """New draft version on fresh inherited input. Carries the previous version's payload,
        overrides, user inputs and proposals unless given. Supersedes an open previous version."""
        with self.Session.begin() as s:
            repo = Repository(s)
            out = self._new_draft(repo, run_id, stage, payload, overrides, author, note)
        return out

    def _new_draft(  # type: ignore[no-untyped-def]
        self, repo, run_id, stage, payload, overrides, author, note, *, follow: bool = True
    ) -> StageOutput:
        """``follow=False`` keeps the text as it is on newer inputs (re-approve unchanged)."""
        stage_input, parents = inherited_input(repo, run_id, stage)
        prev = repo.latest(run_id, stage)
        prev_out = repo.to_output(prev) if prev else None
        if prev_out:
            stage_input.overrides = dict(prev_out.input.overrides)
            stage_input.user_inputs = list(prev_out.input.user_inputs)
        given = payload is not None
        before, had = (prev_out.payload, prev_out.input.inherited) if prev_out else (None, None)
        if prev_out is None:
            # the first draft of a stage in an earnings-update run starts from the approved run it
            # updates: its payload and the inputs the analyst added there (erw.services.update_run)
            from erw.services import update_run

            seeded = update_run.seed(repo, run_id, stage)
            if seeded is not None:
                stage_input.overrides = dict(seeded.overrides)
                stage_input.user_inputs = list(seeded.user_inputs)
                if payload is None:
                    payload, note = seeded.payload, note or seeded.note
                    given, had = False, seeded.inherited
        if overrides is not None:
            stage_input.overrides = overrides
        if payload is None:
            payload = prev_out.payload if prev_out else STAGES[stage].empty_payload()
        spec, moved = STAGES[stage], had is not None and had != stage_input.inherited
        payload = spec.settle(
            spec.prepare(payload),
            had if had is not None else stage_input.inherited,
            before,
            typed=given,
            now=stage_input.inherited if moved and follow else None,
        )
        if prev is not None and prev.status in OPEN:
            prev.status = Status.SUPERSEDED.value
        out = StageOutput(
            run_id=run_id,
            stage=stage,
            version=repo.next_version(run_id, stage),
            status=Status.DRAFT,
            payload=payload,
            input=stage_input,
            parent_output_ids=parents,
            proposals=[p for p in prev_out.proposals] if prev_out else [],
            author=author or self.analyst,
            note=note,
        )
        return repo.add_output(out)

    def _open_draft(self, repo: Repository, run_id: str, stage: StageId):  # type: ignore[no-untyped-def]
        row = repo.latest(run_id, stage)
        if row is None or row.status != Status.DRAFT.value:
            self._new_draft(repo, run_id, stage, None, None, None, "new draft")
            row = repo.latest(run_id, stage)
        return row

    def update_draft(
        self, run_id: str, stage: StageId, payload: dict[str, Any], *, overrides: dict[str, Any] | None = None
    ) -> StageOutput:
        """Edit the working draft in place (creates a draft first if the stage has none open)."""
        with self.Session.begin() as s:
            repo = Repository(s)
            row = self._open_draft(repo, run_id, stage)
            spec = STAGES[stage]
            row.payload_json = spec.settle(
                spec.prepare(payload), _inherited(row), row.payload_json, typed=True
            )
            if overrides is not None:
                row.input_json = {**row.input_json, "overrides": overrides}
            s.flush()
            return repo.to_output(row)

    def add_user_input(self, run_id: str, stage: StageId, item: UserInput) -> StageOutput:
        with self.Session.begin() as s:
            repo = Repository(s)
            row = self._open_draft(repo, run_id, stage)
            inp = StageInput.model_validate(row.input_json)
            inp.user_inputs.append(item)
            row.input_json = inp.model_dump(mode="json")
            s.flush()
            return repo.to_output(row)

    def add_proposals(self, run_id: str, stage: StageId, proposals: list[Proposal]) -> StageOutput:
        """Attach agent proposals to the working draft. They do not touch the payload until decided."""
        with self.Session.begin() as s:
            repo = Repository(s)
            row = self._open_draft(repo, run_id, stage)
            repo.add_proposals(row.output_id, proposals)
            return repo.to_output(row)

    def refresh_proposals(self, run_id: str, stage: StageId, pairs: list[tuple[str, Proposal]]) -> int:
        """Replace the content of undecided proposals on the working draft: (proposal id, newer proposal).
        Returns how many were changed."""
        if not pairs:
            return 0
        with self.Session.begin() as s:
            repo = Repository(s)
            row = self._open_draft(repo, run_id, stage)
            return sum(repo.refresh_proposal(row.output_id, pid, p) for pid, p in pairs)

    def decide_proposal(
        self,
        run_id: str,
        stage: StageId,
        proposal_id: str,
        decision: Decision,
        *,
        edited_value: Any = None,
        reason_code: ReasonCode | None = None,
        note: str = "",
        minutes_spent: float | None = None,
    ) -> StageOutput:
        return self.decide_proposals(
            run_id,
            stage,
            [proposal_id],
            decision,
            edited_value=edited_value,
            reason_code=reason_code,
            note=note,
            minutes_spent=minutes_spent,
        )

    def decide_proposals(
        self,
        run_id: str,
        stage: StageId,
        proposal_ids: list[str],
        decision: Decision,
        *,
        edited_value: Any = None,
        reason_code: ReasonCode | None = None,
        note: str = "",
        notes: dict[str, str] | None = None,
        minutes_spent: float | None = None,
    ) -> StageOutput:
        """The same decision on one or more proposals of the working draft, in the order given.

        One transaction and one read of the draft for the whole list, so "accept all" costs about the same
        as one decision instead of a full save and re-read of the stage per proposal. Each proposal still
        gets its own feedback-log row and review event, exactly as if decided one at a time. If any of
        them cannot be decided (unknown, already decided), nothing is saved. ``notes`` gives a note per
        proposal id; ``note`` is used for the others."""
        published: list[ReviewEvent] = []
        with self.Session.begin() as s:
            repo = Repository(s)
            row = repo.latest(run_id, stage)
            if row is None or row.status != Status.DRAFT.value:
                raise WorkflowError("Proposals are decided on a draft.")
            if decision != Decision.ACCEPTED and reason_code is None:
                reason_code = ReasonCode.OTHER
            payload = row.payload_json
            evidence_ids = set(row.evidence_ids)
            for proposal_id in proposal_ids:
                prow = repo.proposal_row(row.output_id, proposal_id)
                if prow is None:
                    raise WorkflowError(f"Unknown proposal {proposal_id}.")
                if prow.decision is not None:
                    raise WorkflowError("This proposal was already decided.")
                own_note = (notes or {}).get(proposal_id, note)
                final = prow.proposed_value if decision == Decision.ACCEPTED else edited_value
                prow.decision = decision.value
                prow.final_value = final if decision != Decision.REJECTED else None
                prow.reason_code = reason_code.value if reason_code else None
                prow.decided_at = utcnow()
                if decision != Decision.REJECTED:
                    payload = set_path(payload, prow.target_path, final)
                    evidence_ids |= set(prow.evidence_ids)
                repo.log_feedback(
                    run_id=run_id,
                    output_id=row.output_id,
                    stage=stage,
                    decision=decision.value,
                    proposal_id=proposal_id,
                    agent_id=prow.agent_id,
                    reason_code=reason_code,
                    minutes_spent=minutes_spent,
                    note=own_note,
                )
                published.append(
                    ReviewEvent(
                        run_id=run_id,
                        stage=stage,
                        output_id=row.output_id,
                        action=decision.value,
                        proposal_id=proposal_id,
                        agent_id=prow.agent_id,
                        ai_value=prow.proposed_value,
                        analyst_value=final,
                        reason_code=reason_code,
                        note=own_note,
                    )
                )
            if decision != Decision.REJECTED and proposal_ids:
                # the same normalisation as a save, so an accepted value is stored in its final form
                # (Stage 4: statements recomputed from the accepted base year and drivers)
                spec = STAGES[stage]
                row.payload_json = spec.settle(spec.prepare(payload), _inherited(row), row.payload_json)
                row.evidence_ids = sorted(evidence_ids)
            s.flush()
            out = repo.to_output(row)
        for event in published:
            events.publish(event)
        return out

    def reopen_proposals(
        self,
        run_id: str,
        stage: StageId,
        proposal_ids: list[str],
        *,
        previous: dict[str, Any] | None = None,
        note: str = "",
    ) -> StageOutput:
        """Take accepted proposals back out of the working draft: each is pending again, and what it put
        in the payload is removed. The undo of an acceptance the analyst did not make themself
        (erw.services.auto_accept), so every one of them can be reviewed like any other suggestion.

        A list item the proposal appended (``facts[]``) is taken out of the list. A field it replaced is
        set back to ``previous[proposal_id]`` (the value it held before); without one the field cannot be
        restored and nothing is saved. Only on a draft: an approved stage is changed by editing it.
        Each proposal gets a feedback-log row ("reopened") and a review event."""
        published: list[ReviewEvent] = []
        with self.Session.begin() as s:
            repo = Repository(s)
            row = repo.latest(run_id, stage)
            if row is None or row.status != Status.DRAFT.value:
                raise WorkflowError(
                    f"Stage {int(stage)} is no longer a draft, so an acceptance cannot be undone here. "
                    "Edit the stage instead."
                )
            payload = row.payload_json
            for proposal_id in proposal_ids:
                prow = repo.proposal_row(row.output_id, proposal_id)
                if prow is None:
                    raise WorkflowError(f"Unknown proposal {proposal_id}.")
                if prow.decision != Decision.ACCEPTED.value:
                    raise WorkflowError("Only an accepted proposal can be undone.")
                if prow.target_path.endswith("[]"):
                    payload = _without_items(payload, prow.target_path, prow.final_value)
                elif previous is not None and proposal_id in previous:
                    payload = set_path(payload, prow.target_path, previous[proposal_id])
                else:
                    raise WorkflowError(
                        f"The value {prow.target_path} held before is not known, so it cannot be restored."
                    )
                accepted = prow.final_value
                prow.decision = None
                prow.final_value = None
                prow.reason_code = None
                prow.decided_at = None
                repo.log_feedback(
                    run_id=run_id,
                    output_id=row.output_id,
                    stage=stage,
                    decision="reopened",
                    proposal_id=proposal_id,
                    agent_id=prow.agent_id,
                    note=note,
                )
                published.append(
                    ReviewEvent(
                        run_id=run_id,
                        stage=stage,
                        output_id=row.output_id,
                        action="reopened",
                        proposal_id=proposal_id,
                        agent_id=prow.agent_id,
                        ai_value=prow.proposed_value,
                        analyst_value=accepted,
                        note=note,
                    )
                )
            if proposal_ids:
                spec = STAGES[stage]
                row.payload_json = spec.settle(spec.prepare(payload), _inherited(row), row.payload_json)
            s.flush()
            out = repo.to_output(row)
        for event in published:
            events.publish(event)
        return out

    # ------------------------------------------------------------------ gate
    def submit(self, run_id: str, stage: StageId) -> StageOutput:
        with self.Session.begin() as s:
            repo = Repository(s)
            row: Any = repo.latest(run_id, stage)
            self._submit(repo, row, run_id, stage)
            return repo.to_output(row)

    def _submit(
        self, repo: Repository, row: Any, run_id: str, stage: StageId, *, log: bool = False
    ) -> ReviewEvent:
        """Draft -> in review. ``log``: also write the step to the feedback log (the one-click approval,
        where the version never rests in review, so the status alone would leave no trace of it)."""
        if row is None or row.status != Status.DRAFT.value:
            raise WorkflowError("Only a draft can be submitted for review.")
        check_fresh(repo, run_id, stage, row.parent_output_ids)
        row.status = Status.IN_REVIEW.value
        if log:
            repo.log_feedback(
                run_id=run_id, output_id=row.output_id, stage=stage, decision="submitted", agent_id=row.author
            )
        repo.s.flush()
        return ReviewEvent(
            run_id=run_id, stage=stage, output_id=row.output_id, action="submitted", agent_id=row.author
        )

    def approve(self, run_id: str, stage: StageId, *, note: str = "") -> StageOutput:
        """Approve the draft or in-review version. Runs the stage approval rule, supersedes the
        previous approved version and marks downstream outputs that used it STALE."""
        with self.Session.begin() as s:
            repo = Repository(s)
            row: Any = repo.latest(run_id, stage)
            event = self._approve(repo, row, run_id, stage, note)
            out = repo.to_output(row)
        events.publish(event)
        return out

    def approve_stage(self, run_id: str, stage: StageId, *, note: str = "") -> StageOutput:
        """Sign the stage off in one step: submit the draft for review, then approve it.

        For one analyst who is both author and reviewer. Nothing is skipped: the same checks run
        (``blockers``), and both steps are recorded, each with its own feedback-log row ("submitted",
        "approved") and review event. One transaction: if approval is blocked, the draft stays a draft."""
        published: list[ReviewEvent] = []
        with self.Session.begin() as s:
            repo = Repository(s)
            row: Any = repo.latest(run_id, stage)
            if row is not None and row.status == Status.DRAFT.value:
                self._check(repo, row, run_id, stage)  # say what blocks before anything is recorded
                published.append(self._submit(repo, row, run_id, stage, log=True))
            published.append(self._approve(repo, row, run_id, stage, note, log=True))
            out = repo.to_output(row)
        for event in published:
            events.publish(event)
        return out

    def _check(self, repo: Repository, row: Any, run_id: str, stage: StageId) -> None:
        """Raise unless the version can be approved now."""
        check_fresh(repo, run_id, stage, row.parent_output_ids)
        undecided = sum(1 for p in repo.to_output(row).proposals if p.decision is None)
        found = blockers(stage, row.payload_json, _inherited(row), undecided)
        if found.undecided:
            raise WorkflowError(f"{found.undecided} AI proposal(s) still need a decision.")
        if found.issues:
            raise WorkflowError("Approval blocked: " + "; ".join(found.issues))

    def _approve(
        self, repo: Repository, row: Any, run_id: str, stage: StageId, note: str, *, log: bool = False
    ) -> ReviewEvent:
        if row is None or row.status not in (Status.DRAFT.value, Status.IN_REVIEW.value):
            raise WorkflowError("Nothing in draft or review to approve.")
        self._check(repo, row, run_id, stage)
        marked = self._approve_row(repo, row, note or "approved")
        if log:
            repo.log_feedback(
                run_id=run_id,
                output_id=row.output_id,
                stage=stage,
                decision="approved",
                agent_id=self.reviewer,
                note=note,
            )
        return ReviewEvent(
            run_id=run_id,
            stage=stage,
            output_id=row.output_id,
            action="approved",
            note=f"{note} stale: {[int(m) for m in marked]}".strip(),
        )

    def _approve_row(self, repo: Repository, row, note: str) -> list[StageId]:  # type: ignore[no-untyped-def]
        stage = StageId(row.stage)
        prev = repo.approved(row.run_id, stage)
        row.status = Status.APPROVED.value
        row.approved_by = self.reviewer
        row.approved_at = utcnow()
        row.note = note
        if prev is not None and prev.output_id != row.output_id:
            prev.status = Status.SUPERSEDED.value
        # Any earlier version of this stage may be a parent of a downstream output.
        older = {r.output_id for r in repo.versions(row.run_id, stage) if r.output_id != row.output_id}
        was = f"v{prev.version}" if prev is not None else "an earlier version"
        marked = propagate(
            repo,
            row.run_id,
            older,
            f"Stage {int(stage)} changed from {was} to v{row.version}. {note}".strip(),
        )
        repo.s.flush()
        return marked

    def edit_approved(
        self, run_id: str, stage: StageId, payload: dict[str, Any], *, note: str
    ) -> StageOutput:
        """Analyst edits an approved output: a new approved version; downstream goes STALE."""
        if not note.strip():
            raise WorkflowError("Say what changed and why.")
        payload = STAGES[stage].prepare(payload)
        issues = STAGES[stage].approval_issues(payload)
        if issues:
            raise WorkflowError("Edit blocked: " + "; ".join(issues))
        with self.Session.begin() as s:
            repo = Repository(s)
            prev = repo.approved(run_id, stage)
            if prev is None:
                raise WorkflowError("This stage has no approved output to edit.")
            check_fresh(repo, run_id, stage, prev.parent_output_ids)
            latest = repo.latest(run_id, stage)
            if latest is not None and latest.output_id != prev.output_id and latest.status in OPEN:
                latest.status = Status.SUPERSEDED.value
            prev_out = repo.to_output(prev)
            payload = STAGES[stage].settle(payload, prev_out.input.inherited, prev_out.payload, typed=True)
            out = repo.add_output(
                StageOutput(
                    run_id=run_id,
                    stage=stage,
                    version=repo.next_version(run_id, stage),
                    status=Status.DRAFT,
                    payload=payload,
                    input=prev_out.input,
                    parent_output_ids=prev_out.parent_output_ids,
                    evidence_ids=prev_out.evidence_ids,
                    proposals=prev_out.proposals,
                    author=self.analyst,
                    note=note,
                )
            )
            row = repo.row(out.output_id)
            self._approve_row(repo, row, note)
            result = repo.to_output(row)
            event = ReviewEvent(
                run_id=run_id,
                stage=stage,
                output_id=row.output_id,
                action="edited_after_approval",
                ai_value=prev.payload_json,
                analyst_value=payload,
                note=note,
            )
        events.publish(event)
        return result

    def send_back(
        self,
        run_id: str,
        stage: StageId,
        note: str,
        *,
        reason_code: ReasonCode = ReasonCode.OTHER,
        minutes_spent: float | None = None,
    ) -> StageOutput:
        """Return the draft / in-review version for rework. The note goes to the next draft."""
        if not note.strip():
            raise WorkflowError("Say what needs rework.")
        with self.Session.begin() as s:
            repo = Repository(s)
            row = repo.latest(run_id, stage)
            if row is None or row.status not in (Status.DRAFT.value, Status.IN_REVIEW.value):
                raise WorkflowError("Only a draft or in-review version can be sent back.")
            row.status = Status.SENT_BACK.value
            row.note = note
            repo.log_feedback(
                run_id=run_id,
                output_id=row.output_id,
                stage=stage,
                decision="sent_back",
                agent_id=row.author,
                reason_code=reason_code,
                minutes_spent=minutes_spent,
                note=note,
            )
            s.flush()
            out = repo.to_output(row)
            event = ReviewEvent(
                run_id=run_id,
                stage=stage,
                output_id=row.output_id,
                action="sent_back",
                agent_id=row.author,
                reason_code=reason_code,
                note=note,
            )
        events.publish(event)
        return out

    # ------------------------------------------------------------ STALE exits
    def rerun_on_new_inputs(self, run_id: str, stage: StageId) -> StageOutput:
        """STALE option 1: a new draft on the new upstream outputs. The agent layer then re-proposes."""
        return self.create_draft(run_id, stage, note="re-run on new inputs")

    def reapprove_unchanged(self, run_id: str, stage: StageId, *, note: str) -> StageOutput:
        """STALE option 2: keep the payload, re-approve it against the new upstream, with a note."""
        if not note.strip():
            raise WorkflowError("A note is required to re-approve unchanged.")
        with self.Session.begin() as s:
            repo = Repository(s)
            row = repo.latest(run_id, stage)
            if row is None or row.status != Status.STALE.value:
                raise WorkflowError("Only a STALE stage can be re-approved unchanged.")
            out = self._new_draft(
                repo, run_id, stage, dict(row.payload_json), None, self.analyst, note, follow=False
            )
            new_row = repo.row(out.output_id)
            # proposals carried over were already decided on the earlier version
            issues = STAGES[stage].approval_issues(new_row.payload_json, _inherited(new_row))
            if issues:
                raise WorkflowError("Re-approval blocked: " + "; ".join(issues))
            self._approve_row(repo, new_row, f"re-approved unchanged: {note}")
            result = repo.to_output(new_row)
            event = ReviewEvent(
                run_id=run_id, stage=stage, output_id=new_row.output_id, action="reapproved", note=note
            )
        events.publish(event)
        return result
