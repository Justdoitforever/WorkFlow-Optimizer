"""Run all, the auto-accept log, earnings-update runs and the new-filings check.

* ``run_auto``: one row per run that used "Run all": the per-run auto-accept switch and the job's last
  state (which stage it is on, what it did, why it stopped), so the page can show it after a reload or a
  restart of the app.
* ``auto_accept_log``: every proposal "Run all" accepted on its own, with the reason it was safe, so each
  one can be reviewed and taken back (``undone_at``).
* ``run_update``: an earnings-update run and the approved run it was made from, with the filings that
  prompted it.
* ``filing_check``: the last look at SEC EDGAR for filings newer than a company's approved run (one row
  per ticker). ``ok`` false means EDGAR could not be read: nothing is said about new filings then.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from erw.db.base import Base


class RunAutoRow(Base):
    __tablename__ = "run_auto"

    run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    auto_accept: Mapped[bool] = mapped_column(Boolean, default=True)
    job: Mapped[dict[str, Any]] = mapped_column(JSON)  # erw.services.run_all: status, steps, stop reason
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AutoAcceptLogRow(Base):
    __tablename__ = "auto_accept_log"

    log_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), index=True)
    stage: Mapped[int] = mapped_column(Integer)
    output_id: Mapped[str] = mapped_column(String(40))
    proposal_id: Mapped[str] = mapped_column(String(40))
    target_path: Mapped[str] = mapped_column(String(200))
    label: Mapped[str] = mapped_column(Text, default="")  # what was accepted, in words
    reason: Mapped[str] = mapped_column(Text, default="")  # why it was safe
    figures: Mapped[int] = mapped_column(Integer, default=0)
    had_value: Mapped[bool] = mapped_column(Boolean, default=False)  # the field held a value before
    old_value: Mapped[Any] = mapped_column(JSON, nullable=True)  # ... this one (replaced fields only)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RunUpdateRow(Base):
    __tablename__ = "run_update"

    run_id: Mapped[str] = mapped_column(String(40), primary_key=True)  # the update run
    base_run_id: Mapped[str] = mapped_column(String(40), index=True)  # the approved run it updates
    ticker: Mapped[str] = mapped_column(String(20), default="")
    since: Mapped[str] = mapped_column(String(10), default="")  # the base run's data date
    filings: Mapped[list[dict[str, Any]]] = mapped_column(JSON)  # the new filings found then
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FilingCheckRow(Base):
    __tablename__ = "filing_check"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    cik: Mapped[str] = mapped_column(String(10), default="")
    run_id: Mapped[str] = mapped_column(String(40), default="")  # the approved run it was checked against
    since: Mapped[str] = mapped_column(String(10), default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str] = mapped_column(Text, default="")
    filings: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
