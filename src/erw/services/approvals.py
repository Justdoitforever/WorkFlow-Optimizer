"""Stage lifecycle and the analyst review gate. Every transition goes through ``StageWorkflow``.

Gate actions per blueprint: approve, edit, send back. Per proposal: accept, edit, reject.
Every decision on AI output is written to ``feedback_log`` and published as a ReviewEvent.

Typical flow for one stage::

    wf.create_draft(run, stage)                   # pulls inherited input from approved upstream
    wf.add_proposals(run, stage, [Proposal(...)]) # agent output, with evidence
    wf.decide_proposal(run, stage, pid, Decision.ACCEPTED)
    wf.submit(run, stage)
    wf.approve(run, stage)                        # runs the stage's approval rule
"""

from __future__ import annotations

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


class StageWorkflow:
    def __init__(self, session_factory: sessionmaker[Session], analyst: str = "analyst") -> None:
        self.Session = session_factory
        self.analyst = analyst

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

    def _new_draft(self, repo, run_id, stage, payload, overrides, author, note) -> StageOutput:  # type: ignore[no-untyped-def]
        stage_input, parents = inherited_input(repo, run_id, stage)
        prev = repo.latest(run_id, stage)
        prev_out = repo.to_output(prev) if prev else None
        if prev_out:
            stage_input.overrides = dict(prev_out.input.overrides)
            stage_input.user_inputs = list(prev_out.input.user_inputs)
        if overrides is not None:
            stage_input.overrides = overrides
        if payload is None:
            payload = prev_out.payload if prev_out else STAGES[stage].empty_payload()
        payload = STAGES[stage].prepare(payload)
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
            row.payload_json = STAGES[stage].prepare(payload)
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
                row.payload_json = payload
                row.evidence_ids = sorted(evidence_ids)
            s.flush()
            out = repo.to_output(row)
        for event in published:
            events.publish(event)
        return out

    # ------------------------------------------------------------------ gate
    def submit(self, run_id: str, stage: StageId) -> StageOutput:
        with self.Session.begin() as s:
            repo = Repository(s)
            row = repo.latest(run_id, stage)
            if row is None or row.status != Status.DRAFT.value:
                raise WorkflowError("Only a draft can be submitted for review.")
            check_fresh(repo, run_id, stage, row.parent_output_ids)
            row.status = Status.IN_REVIEW.value
            s.flush()
            return repo.to_output(row)

    def approve(self, run_id: str, stage: StageId, *, note: str = "") -> StageOutput:
        """Approve the draft or in-review version. Runs the stage approval rule, supersedes the
        previous approved version and marks downstream outputs that used it STALE."""
        with self.Session.begin() as s:
            repo = Repository(s)
            row = repo.latest(run_id, stage)
            if row is None or row.status not in (Status.DRAFT.value, Status.IN_REVIEW.value):
                raise WorkflowError("Nothing in draft or review to approve.")
            check_fresh(repo, run_id, stage, row.parent_output_ids)
            out = repo.to_output(row)
            undecided = [p.proposal_id for p in out.proposals if p.decision is None]
            if undecided:
                raise WorkflowError(f"{len(undecided)} AI proposal(s) still need a decision.")
            issues = STAGES[stage].approval_issues(row.payload_json, _inherited(row))
            if issues:
                raise WorkflowError("Approval blocked: " + "; ".join(issues))
            marked = self._approve_row(repo, row, note or "approved")
            out = repo.to_output(row)
            event = ReviewEvent(
                run_id=run_id,
                stage=stage,
                output_id=row.output_id,
                action="approved",
                note=f"{note} stale: {[int(m) for m in marked]}".strip(),
            )
        events.publish(event)
        return out

    def _approve_row(self, repo: Repository, row, note: str) -> list[StageId]:  # type: ignore[no-untyped-def]
        stage = StageId(row.stage)
        prev = repo.approved(row.run_id, stage)
        row.status = Status.APPROVED.value
        row.approved_by = self.analyst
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
            out = self._new_draft(repo, run_id, stage, dict(row.payload_json), None, self.analyst, note)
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
