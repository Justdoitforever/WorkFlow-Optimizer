"""Research runs: one pass through Stages 1-6 for one company and question."""

from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from erw.domain.models import Framing, ResearchRun, RunType
from erw.services.repository import Repository


class RunService:
    def __init__(self, session_factory: sessionmaker[Session], analyst: str = "analyst") -> None:
        self.Session = session_factory
        self.analyst = analyst  # who starts runs (``ERW_ANALYST``), unless a call names someone else

    def start(
        self,
        title: str,
        ticker: str = "",
        run_type: RunType = RunType.NEW_IDEA,
        framing: Framing = Framing.BUY_SIDE,
        created_by: str = "",
    ) -> ResearchRun:
        run = ResearchRun(
            title=title,
            ticker=ticker,
            run_type=run_type,
            framing=framing,
            created_by=created_by or self.analyst,
        )
        with self.Session.begin() as s:
            Repository(s).add_run(run)
        return run

    def get(self, run_id: str) -> ResearchRun:
        with self.Session() as s:
            return Repository(s).get_run(run_id)

    def list(self) -> list[ResearchRun]:
        with self.Session() as s:
            return Repository(s).list_runs()
