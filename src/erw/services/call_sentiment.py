"""Earnings-call sentiment history for one company (Coverage company page).

Collects every FinBERT summary accepted into a run for the ticker (Stage 2 ``earnings_call_sentiment``
for any run, Stage 3 for earnings updates), oldest run first. Uses each stage's approved output, or its
latest version when the stage is not approved yet, so an accepted proposal counts as soon as it is in
the stage output. Values are AI-generated (claim type ``ai_generated``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from erw.domain.models import StageId
from erw.services.approvals import StageWorkflow
from erw.services.runs import RunService

FIELD = "earnings_call_sentiment"


@dataclass(frozen=True, eq=False)
class CallPoint:
    source: str
    run_id: str
    run_title: str
    run_date: datetime
    stage: StageId
    model: str
    sentences: int
    tone: float
    prepared: float | None
    qa: float | None
    outlook: float | None
    negative_share: float | None
    summary: dict[str, Any]  # the saved FinBERT summary, for the call-detail view

    @property
    def label(self) -> str:
        return self.source or f"Call in “{self.run_title}”"


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) else None


def _point(summary: dict[str, Any], run: Any, stage: StageId) -> CallPoint | None:
    tone = _num(summary.get("tone"))
    if tone is None:
        return None
    sections = summary.get("by_section") or {}
    return CallPoint(
        source=str(summary.get("source") or ""),
        run_id=run.run_id,
        run_title=run.title,
        run_date=run.created_at,
        stage=stage,
        model=str(summary.get("model") or ""),
        sentences=int(summary.get("sentences") or 0),
        tone=tone,
        prepared=_num(sections.get("Prepared remarks")),
        qa=_num(sections.get("Q&A")),
        outlook=_num(summary.get("outlook_tone")),
        negative_share=_num((summary.get("shares") or {}).get("negative")),
        summary=dict(summary),
    )


def company_calls(session_factory: sessionmaker[Session], ticker: str) -> list[CallPoint]:
    """All accepted call-sentiment summaries for ``ticker``, oldest first, duplicates removed."""
    if not ticker:
        return []
    wf = StageWorkflow(session_factory)
    want = ticker.upper()

    def matches(run: Any) -> bool:
        # the run's own ticker, or the company ticker in its Stage 1 brief (which Coverage uses)
        if (run.ticker or "").upper() == want:
            return True
        brief = wf.current(run.run_id, StageId.BRIEF)
        if brief is None:
            return False
        return str((brief.payload.get("company") or {}).get("ticker", "")).upper() == want

    runs = [r for r in RunService(session_factory).list() if matches(r)]
    points: list[CallPoint] = []
    seen: set[tuple[str, float]] = set()
    for run in sorted(runs, key=lambda r: r.created_at):
        for stage in (StageId.BUSINESS, StageId.HISTORY):
            out = wf.approved(run.run_id, stage) or wf.current(run.run_id, stage)
            for summary in (out.payload.get(FIELD) or []) if out else []:
                point = _point(summary, run, stage)
                if point is None:
                    continue
                key = (point.source, round(point.tone, 6))
                if key in seen:
                    continue
                seen.add(key)
                points.append(point)
    return points
