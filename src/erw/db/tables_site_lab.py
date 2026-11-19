"""Site Lab tables (blueprint 1.3, 3.6, 6.6).

feedback_log itself belongs to the stage pipeline and is append-only, so the reason code and
minutes the analyst adds afterwards live in ``site_lab_feedback_annotation``, keyed by feedback_id.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from erw.db.base import Base


class SiteLabBacklogItemRow(Base):
    """Improvement backlog: ideas, bugs and requests, each optionally linked to a GitHub Issue."""

    __tablename__ = "site_lab_backlog_item"

    item_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(20))  # idea | bug | request
    status: Mapped[str] = mapped_column(String(20), default="open")
    priority: Mapped[str] = mapped_column(String(4), default="P2")
    stage: Mapped[int | None] = mapped_column(Integer, nullable=True)
    github_issue: Mapped[str | None] = mapped_column(String(300), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SiteLabMethodologyNoteRow(Base):
    """One version of a methodology note. Append-only: an edit inserts the next version."""

    __tablename__ = "site_lab_methodology_note"
    __table_args__ = (UniqueConstraint("slug", "version"),)

    note_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), index=True)
    version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    change_note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SiteLabFeedbackAnnotationRow(Base):
    """Analyst's after-the-fact tags on a feedback_log row (latest wins)."""

    __tablename__ = "site_lab_feedback_annotation"

    feedback_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("feedback_log.feedback_id"), primary_key=True
    )
    reason_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    minutes_spent: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AgentEvalRow(Base):
    """One evaluation result for one agent and metric (blueprint 3.6 and 6.6 ``agent_eval``)."""

    __tablename__ = "agent_eval"

    eval_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(80), index=True)
    prompt_version: Mapped[str] = mapped_column(String(80), default="")
    model: Mapped[str] = mapped_column(String(80), default="")
    metric: Mapped[str] = mapped_column(String(40))
    value: Mapped[float] = mapped_column(Float)
    sample_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
