"""Research runs: one pass through Stages 1-6 for one company and question."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from erw.db.tables import ResearchRunRow, StageOutputRow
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

    def last_framing(self) -> Framing:
        """The framing this analyst chose in their latest brief (any run), for a new run's default;
        sell-side when they have no brief yet."""
        q = (
            select(StageOutputRow.payload_json)
            .join(ResearchRunRow, ResearchRunRow.run_id == StageOutputRow.run_id)
            .where(StageOutputRow.stage == 1, ResearchRunRow.created_by == self.analyst)
            .order_by(StageOutputRow.created_at.desc())
            .limit(50)
        )
        with self.Session() as s:
            for payload in s.execute(q).scalars():
                value = (payload or {}).get("framing") if isinstance(payload, dict) else None
                if value in {f.value for f in Framing}:
                    return Framing(value)
        return Framing.SELL_SIDE

    def get(self, run_id: str) -> ResearchRun:
        with self.Session() as s:
            return Repository(s).get_run(run_id)

    def list(self) -> list[ResearchRun]:
        with self.Session() as s:
            return Repository(s).list_runs()
