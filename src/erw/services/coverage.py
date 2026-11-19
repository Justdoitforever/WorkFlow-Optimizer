"""Coverage service (placeholder). Coverage -> Industry -> Company; one master model per company;
archived reports linked to the exact model version. Filled by a later issue.

Contract: a run whose Stage 6 output is APPROVED is eligible for Coverage. Its approved
stage outputs (frozen) are the source for the master model version and the report.
"""

from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from erw.domain.models import ResearchRun, StageId, Status
from erw.services.repository import Repository


def completed_runs(session_factory: sessionmaker[Session]) -> list[ResearchRun]:
    with session_factory() as s:
        repo = Repository(s)
        out = []
        for run in repo.list_runs():
            row = repo.latest(run.run_id, StageId.VIEW)
            if row is not None and row.status == Status.APPROVED.value:
                out.append(run)
        return out
