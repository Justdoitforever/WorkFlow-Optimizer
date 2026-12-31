"""News alerts: the watchlist, the last check per company, the items found and the schedule.

* ``news_watch``: companies the analyst plans to cover (added by ticker, checked against SEC EDGAR).
* ``news_company``: the last look for news per tracked company: when, whether SEC EDGAR could be read
  (``ok``), the error when it could not, and notes (the investor-relations site's status, filings the
  window could not reach). ``ok_at`` is the last *successful* check: the next one starts from there, so
  time the computer was off, or a failed check, is caught up.
* ``news_item``: one event (a filing or a press release; the same event from both sources is one row).
  ``read_at`` / ``dismissed_at`` are the analyst's, and are kept when a later check finds the item again.
* ``news_state``: small key/value settings and the last run of the scheduled check.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from erw.db.base import Base


class NewsWatchRow(Base):
    __tablename__ = "news_watch"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    cik: Mapped[str] = mapped_column(String(10), default="")
    name: Mapped[str] = mapped_column(Text, default="")
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NewsCompanyRow(Base):
    __tablename__ = "news_company"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    cik: Mapped[str] = mapped_column(String(10), default="")
    name: Mapped[str] = mapped_column(Text, default="")
    sic: Mapped[str] = mapped_column(String(120), default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str] = mapped_column(Text, default="")
    since: Mapped[str] = mapped_column(String(10), default="")  # the window the last check covered from
    notes: Mapped[list[str]] = mapped_column(JSON)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NewsItemRow(Base):
    __tablename__ = "news_item"

    item_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    importance: Mapped[int] = mapped_column(Integer, default=1)
    headline: Mapped[str] = mapped_column(Text, default="")
    event_date: Mapped[str] = mapped_column(String(10), index=True)  # YYYY-MM-DD
    source: Mapped[str] = mapped_column(String(10), default="edgar")  # edgar | ir
    form: Mapped[str] = mapped_column(String(20), default="")
    accession: Mapped[str] = mapped_column(String(25), default="")
    url: Mapped[str] = mapped_column(Text, default="")
    detail: Mapped[dict[str, Any]] = mapped_column(JSON)  # tags, summary, other sources of the same event
    found_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NewsStateRow(Base):
    __tablename__ = "news_state"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
