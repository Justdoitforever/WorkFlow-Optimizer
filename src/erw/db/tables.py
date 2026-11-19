"""Stage-pipeline tables (blueprint 6.6, the subset this foundation needs).

Later issues add company, source_document, fact, model_version, etc. in their own modules.
JSON columns hold pydantic dumps.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from erw.db.base import Base


class ResearchRunRow(Base):
    __tablename__ = "research_run"

    run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    ticker: Mapped[str] = mapped_column(String(20), default="")
    company_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    run_type: Mapped[str] = mapped_column(String(30))
    framing: Mapped[str] = mapped_column(String(20))
    as_of_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    deadline: Mapped[str | None] = mapped_column(String(10), nullable=True)
    created_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StageOutputRow(Base):
    """One version of one stage's output. Payload and input are frozen once status leaves 'draft'
    (enforced by a SQLite trigger in migration 0001); rows are never deleted."""

    __tablename__ = "stage_output"
    __table_args__ = (UniqueConstraint("run_id", "stage", "version"),)

    output_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("research_run.run_id"), index=True)
    stage: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), index=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    input_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    parent_output_ids: Mapped[list[str]] = mapped_column(JSON)
    evidence_ids: Mapped[list[str]] = mapped_column(JSON)
    author: Mapped[str] = mapped_column(String(80))
    note: Mapped[str] = mapped_column(Text, default="")
    approved_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProposalRow(Base):
    __tablename__ = "proposal"

    output_id: Mapped[str] = mapped_column(ForeignKey("stage_output.output_id"), primary_key=True)
    proposal_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)  # display order
    agent_id: Mapped[str] = mapped_column(String(80))
    target_path: Mapped[str] = mapped_column(String(200))
    proposed_value: Mapped[Any] = mapped_column(JSON, nullable=True)
    rationale: Mapped[str] = mapped_column(Text, default="")
    evidence_ids: Mapped[list[str]] = mapped_column(JSON)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    claim_type: Mapped[str] = mapped_column(String(30))
    decision: Mapped[str | None] = mapped_column(String(20), nullable=True)
    final_value: Mapped[Any] = mapped_column(JSON, nullable=True)
    reason_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EvidenceRow(Base):
    __tablename__ = "evidence"

    evidence_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    doc_id: Mapped[str | None] = mapped_column(String(80), nullable=True)  # FK once source_document exists
    source_type: Mapped[str] = mapped_column(String(30))
    ref: Mapped[str] = mapped_column(Text, default="")
    page: Mapped[str | None] = mapped_column(String(20), nullable=True)
    locator: Mapped[str] = mapped_column(Text, default="")
    quote: Mapped[str] = mapped_column(Text, default="")


class FeedbackLogRow(Base):
    """Every analyst decision on AI output (blueprint 1.3 / 6.6). Written by erw.services.approvals,
    read by Site Lab. ``decision``: accepted | edited | rejected | sent_back."""

    __tablename__ = "feedback_log"

    feedback_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), index=True)
    output_id: Mapped[str] = mapped_column(String(40))
    proposal_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    stage: Mapped[int] = mapped_column(Integer)
    agent_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    decision: Mapped[str] = mapped_column(String(20))
    reason_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    minutes_spent: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
