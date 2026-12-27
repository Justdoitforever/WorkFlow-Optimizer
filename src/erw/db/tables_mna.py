"""M&A tab: saved analyses (the form's inputs and the industry reference used, by name)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from erw.db.base import Base


class MnaAnalysisRow(Base):
    """One saved sale-of-company analysis. Saving under an existing name replaces its inputs."""

    __tablename__ = "mna_analysis"

    analysis_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    inputs: Mapped[dict[str, Any]] = mapped_column(JSON)  # the form's values, as typed
    research: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # industry reference shown
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
