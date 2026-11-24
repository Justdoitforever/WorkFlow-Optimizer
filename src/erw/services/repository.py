"""Converts between SQLAlchemy rows and domain models. No workflow rules here."""

from __future__ import annotations

from sqlalchemy import Integer, func, literal_column, select
from sqlalchemy.orm import Session

from erw.db.tables import EvidenceRow, FeedbackLogRow, ProposalRow, ResearchRunRow, StageOutputRow
from erw.domain.models import (
    ClaimType,
    Decision,
    Evidence,
    Proposal,
    ReasonCode,
    ResearchRun,
    StageId,
    StageInput,
    StageOutput,
    Status,
    new_id,
    utcnow,
)


class Repository:
    def __init__(self, session: Session) -> None:
        self.s = session

    # runs
    def add_run(self, run: ResearchRun) -> None:
        self.s.add(ResearchRunRow(**run.model_dump(mode="python")))

    def get_run(self, run_id: str) -> ResearchRun:
        row = self.s.get(ResearchRunRow, run_id)
        if row is None:
            raise KeyError(run_id)
        return ResearchRun.model_validate(row, from_attributes=True)

    def list_runs(self) -> list[ResearchRun]:
        # Newest first. Runs started within one clock tick (about 15 ms on Windows) share created_at,
        # so SQLite's insertion order (rowid) breaks the tie; without it the order was arbitrary.
        tie_break = literal_column("research_run.rowid", Integer).desc()
        rows = self.s.scalars(select(ResearchRunRow).order_by(ResearchRunRow.created_at.desc(), tie_break))
        return [ResearchRun.model_validate(r, from_attributes=True) for r in rows]

    # outputs
    def next_version(self, run_id: str, stage: StageId) -> int:
        q = select(func.coalesce(func.max(StageOutputRow.version), 0)).where(
            StageOutputRow.run_id == run_id, StageOutputRow.stage == int(stage)
        )
        return int(self.s.scalar(q) or 0) + 1

    def add_output(self, out: StageOutput) -> StageOutput:
        self.s.add(
            StageOutputRow(
                output_id=out.output_id,
                run_id=out.run_id,
                stage=int(out.stage),
                version=out.version,
                status=out.status.value,
                payload_json=out.payload,
                input_json=out.input.model_dump(mode="json"),
                parent_output_ids=out.parent_output_ids,
                evidence_ids=out.evidence_ids,
                author=out.author,
                note=out.note,
                approved_by=out.approved_by,
                approved_at=out.approved_at,
                created_at=out.created_at,
            )
        )
        for i, p in enumerate(out.proposals):
            self._add_proposal(out.output_id, p, i)
        self.s.flush()
        return out

    def _add_proposal(self, output_id: str, p: Proposal, seq: int) -> None:
        for ev in p.evidence:
            if self.s.get(EvidenceRow, ev.evidence_id) is None:
                self.s.add(EvidenceRow(**ev.model_dump()))
        self.s.add(
            ProposalRow(
                output_id=output_id,
                proposal_id=p.proposal_id,
                seq=seq,
                agent_id=p.agent_id,
                target_path=p.target_path,
                proposed_value=p.proposed_value,
                rationale=p.rationale,
                evidence_ids=[e.evidence_id for e in p.evidence],
                confidence=p.confidence,
                claim_type=p.claim_type.value,
                decision=p.decision.value if p.decision else None,
                final_value=p.final_value,
                reason_code=p.reason_code.value if p.reason_code else None,
                decided_at=p.decided_at,
            )
        )

    def add_proposals(self, output_id: str, proposals: list[Proposal]) -> None:
        start = len(self._proposal_rows(output_id))
        for i, p in enumerate(proposals):
            self._add_proposal(output_id, p, start + i)
        self.s.flush()

    def refresh_proposal(self, output_id: str, proposal_id: str, p: Proposal) -> bool:
        """Give an undecided proposal a newer value, rationale and evidence (an agent re-run that found
        changed content for the same item). Keeps its id and place in the list; a decided one is left alone.
        Returns whether it was changed."""
        row = self.proposal_row(output_id, proposal_id)
        if row is None or row.decision is not None:
            return False
        for ev in p.evidence:
            if self.s.get(EvidenceRow, ev.evidence_id) is None:
                self.s.add(EvidenceRow(**ev.model_dump()))
        row.proposed_value = p.proposed_value
        row.rationale = p.rationale
        row.evidence_ids = [e.evidence_id for e in p.evidence]
        row.confidence = p.confidence
        row.claim_type = p.claim_type.value
        self.s.flush()
        return True

    def _proposal_rows(self, output_id: str) -> list[ProposalRow]:
        return list(
            self.s.scalars(
                select(ProposalRow).where(ProposalRow.output_id == output_id).order_by(ProposalRow.seq)
            )
        )

    def proposal_row(self, output_id: str, proposal_id: str) -> ProposalRow | None:
        return self.s.get(ProposalRow, (output_id, proposal_id))

    def _evidence(self, rows: list[ProposalRow]) -> dict[str, Evidence]:
        """Every evidence item the given proposals cite, read in one query per 500 ids. Reading them one
        by one made each read of a stage cost a query per citation (hundreds for a filing-heavy stage)."""
        ids = list(dict.fromkeys(eid for r in rows for eid in r.evidence_ids))
        found: dict[str, Evidence] = {}
        for i in range(0, len(ids), 500):
            q = select(EvidenceRow).where(EvidenceRow.evidence_id.in_(ids[i : i + 500]))
            for e in self.s.scalars(q):
                found[e.evidence_id] = Evidence.model_validate(e, from_attributes=True)
        return found

    def _to_proposal(self, r: ProposalRow, found: dict[str, Evidence] | None = None) -> Proposal:
        if found is None:
            found = self._evidence([r])
        evidence = [found[eid].model_copy() for eid in r.evidence_ids if eid in found]
        return Proposal(
            proposal_id=r.proposal_id,
            agent_id=r.agent_id,
            target_path=r.target_path,
            proposed_value=r.proposed_value,
            rationale=r.rationale,
            evidence=evidence,
            confidence=r.confidence,
            claim_type=ClaimType(r.claim_type),
            decision=Decision(r.decision) if r.decision else None,
            final_value=r.final_value,
            reason_code=ReasonCode(r.reason_code) if r.reason_code else None,
            decided_at=r.decided_at,
        )

    def row(self, output_id: str) -> StageOutputRow:
        row = self.s.get(StageOutputRow, output_id)
        if row is None:
            raise KeyError(output_id)
        return row

    def to_output(self, row: StageOutputRow, *, proposals: bool = True) -> StageOutput:
        """The domain model of a version. ``proposals=False`` leaves its proposals out (a list of versions
        that shows only number, status, author and note has no use for them)."""
        prows = self._proposal_rows(row.output_id) if proposals else []
        found = self._evidence(prows)
        return StageOutput(
            output_id=row.output_id,
            run_id=row.run_id,
            stage=StageId(row.stage),
            version=row.version,
            status=Status(row.status),
            payload=row.payload_json,
            input=StageInput.model_validate(row.input_json),
            parent_output_ids=list(row.parent_output_ids),
            evidence_ids=list(row.evidence_ids),
            proposals=[self._to_proposal(p, found) for p in prows],
            author=row.author,
            note=row.note,
            approved_by=row.approved_by,
            approved_at=row.approved_at,
            created_at=row.created_at,
        )

    def get_output(self, output_id: str) -> StageOutput:
        return self.to_output(self.row(output_id))

    def versions(self, run_id: str, stage: StageId) -> list[StageOutputRow]:
        q = (
            select(StageOutputRow)
            .where(StageOutputRow.run_id == run_id, StageOutputRow.stage == int(stage))
            .order_by(StageOutputRow.version)
        )
        return list(self.s.scalars(q))

    def latest(self, run_id: str, stage: StageId) -> StageOutputRow | None:
        # Only the newest version is read: loading every version (payload and inputs included) to take
        # the last one made each read and each decision slower with every version a stage had.
        q = (
            select(StageOutputRow)
            .where(StageOutputRow.run_id == run_id, StageOutputRow.stage == int(stage))
            .order_by(StageOutputRow.version.desc())
            .limit(1)
        )
        return self.s.scalars(q).first()

    def approved(self, run_id: str, stage: StageId) -> StageOutputRow | None:
        q = (
            select(StageOutputRow)
            .where(
                StageOutputRow.run_id == run_id,
                StageOutputRow.stage == int(stage),
                StageOutputRow.status == Status.APPROVED.value,
            )
            .order_by(StageOutputRow.version.desc())
            .limit(1)
        )
        return self.s.scalars(q).first()

    def approved_id(self, run_id: str, stage: StageId) -> str | None:
        """Id of the stage's approved version, without loading its payload."""
        q = (
            select(StageOutputRow.output_id)
            .where(
                StageOutputRow.run_id == run_id,
                StageOutputRow.stage == int(stage),
                StageOutputRow.status == Status.APPROVED.value,
            )
            .order_by(StageOutputRow.version.desc())
            .limit(1)
        )
        return self.s.scalars(q).first()

    def live_rows(self, run_id: str) -> list[StageOutputRow]:
        q = select(StageOutputRow).where(
            StageOutputRow.run_id == run_id, StageOutputRow.status != Status.SUPERSEDED.value
        )
        return list(self.s.scalars(q))

    # feedback
    def log_feedback(
        self,
        *,
        run_id: str,
        output_id: str,
        stage: StageId,
        decision: str,
        proposal_id: str | None = None,
        agent_id: str | None = None,
        reason_code: ReasonCode | None = None,
        minutes_spent: float | None = None,
        note: str = "",
    ) -> None:
        self.s.add(
            FeedbackLogRow(
                feedback_id=new_id("fb"),
                run_id=run_id,
                output_id=output_id,
                proposal_id=proposal_id,
                stage=int(stage),
                agent_id=agent_id,
                decision=decision,
                reason_code=reason_code.value if reason_code else None,
                minutes_spent=minutes_spent,
                note=note,
                decided_at=utcnow(),
            )
        )
