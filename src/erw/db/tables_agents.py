"""Agent run history (agent panel: "last run", inputs used, re-run suggested)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from erw.db.base import Base


class AgentRunRow(Base):
    """One press of Run agent: which agent, on which draft, built on which upstream versions."""

    __tablename__ = "agent_run"

    agent_run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), index=True)
    stage: Mapped[int] = mapped_column(Integer)
    output_id: Mapped[str] = mapped_column(String(40))
    agent_id: Mapped[str] = mapped_column(String(80))
    upstream_output_ids: Mapped[list[str]] = mapped_column(JSON)  # approved upstream versions used
    proposals: Mapped[int] = mapped_column(Integer, default=0)
    suppressed: Mapped[list[dict[str, Any]]] = mapped_column(JSON)  # skipped: rejected before
    notes: Mapped[list[str]] = mapped_column(JSON)  # agent remarks, e.g. failed checks
    note: Mapped[str] = mapped_column(Text, default="")
    ran_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
