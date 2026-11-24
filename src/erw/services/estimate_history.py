"""Our approved headline estimates over time, for the estimate-changes table (reads only).

No copy is stored: every approved Stage 4 and Stage 5 version stays in ``stage_output`` with its payload
frozen (a SQLite trigger forbids changing it once it leaves draft) and its ``approved_at`` kept when a
later version supersedes it. So each approval can be read back exactly as it was signed off.

One *estimate version* is an approved Stage 4 forecast plus the price target Stage 5 approved on it
(the Stage 5 version whose parents include that forecast). A forecast with no target approved on it yet
is a version too, with no target. A forecast whose target was later approved is kept only with that
target, so "previous" is never a half-finished state with the same numbers and a missing target.

Versions are collected across every run for the same ticker, so a new run (a re-run, or an update that
rolls the forecast a year on) compares against the last approved estimates of the company, whichever run
they were in. Each version gets a short code, ``E1``, ``E2`` ... (oldest first), that the analyst can name
as a baseline.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from erw.db.tables import ResearchRunRow, StageOutputRow
from erw.domain.models import StageId
from erw.engine import estimate_changes as ec


@dataclass
class Version:
    code: str  # "E1", "E2" ... oldest first
    run_id: str
    run_title: str
    forecast_id: str
    forecast_version: int
    valuation_id: str  # "" when no target was approved on this forecast
    valuation_version: int | None
    approved_at: datetime | None
    approved_by: str
    headline: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str]:
        return (self.forecast_id, self.valuation_id)

    @property
    def label(self) -> str:
        when = self.approved_at.strftime("%Y-%m-%d") if self.approved_at else "?"
        stages = f"Stage 4 v{self.forecast_version}"
        if self.valuation_version is not None:
            stages += f", Stage 5 v{self.valuation_version}"
        return f"{self.code}, approved {when}, {self.run_title or 'run'} [{self.run_id[-6:]}] ({stages})"

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "label": self.label,
            "run_id": self.run_id,
            "forecast_id": self.forecast_id,
            "valuation_id": self.valuation_id,
            "key": list(self.key),
            "approved_at": self.approved_at.isoformat() if self.approved_at else "",
            "headline": self.headline,
        }


def _when(row: StageOutputRow) -> datetime:
    return row.approved_at or row.created_at


def versions(session_factory: sessionmaker[Session], ticker: str) -> list[Version]:
    """Every approved estimate version for ``ticker`` across its runs, oldest first."""
    t = (ticker or "").strip().upper()
    if not t:
        return []
    with session_factory() as s:
        runs = {
            r.run_id: r.title
            for r in s.scalars(select(ResearchRunRow).where(func.upper(ResearchRunRow.ticker) == t))
        }
        if not runs:
            return []
        rows = list(
            s.scalars(
                select(StageOutputRow).where(
                    StageOutputRow.run_id.in_(list(runs)),
                    StageOutputRow.stage.in_([int(StageId.FORECAST), int(StageId.VALUATION)]),
                    StageOutputRow.approved_at.is_not(None),
                )
            )
        )
        forecasts = [r for r in rows if r.stage == int(StageId.FORECAST)]
        valuations = [r for r in rows if r.stage == int(StageId.VALUATION)]
        found: list[tuple[datetime, Version]] = []
        for f in forecasts:
            on_it = [v for v in valuations if f.output_id in (v.parent_output_ids or [])]
            base_hl = ec.headline(f.payload_json)
            if not base_hl.get("values"):
                continue  # an older forecast shape with no linked model: nothing to compare
            pairs: list[StageOutputRow | None] = list(on_it) or [None]
            for v in pairs:
                hl = ec.headline(f.payload_json, v.payload_json if v is not None else None)
                when = max(_when(f), _when(v)) if v is not None else _when(f)
                found.append(
                    (
                        when,
                        Version(
                            code="",
                            run_id=f.run_id,
                            run_title=runs.get(f.run_id, ""),
                            forecast_id=f.output_id,
                            forecast_version=f.version,
                            valuation_id=v.output_id if v is not None else "",
                            valuation_version=v.version if v is not None else None,
                            approved_at=when,
                            approved_by=(v.approved_by if v is not None else f.approved_by) or "",
                            headline=hl,
                        ),
                    )
                )
    found.sort(key=lambda x: _naive(x[0]))
    out = [v for _w, v in found]
    for i, ver in enumerate(out, start=1):
        ver.code = f"E{i}"
    return out


def _naive(d: datetime) -> datetime:
    return d.replace(tzinfo=None) if d.tzinfo else d


def previous(found: list[Version], current: tuple[str, str]) -> Version | None:
    """The last approved version before ``current`` (forecast id, valuation id). ``current`` need not be
    approved: a draft forecast compares with the latest version."""
    got = ec.previous_of([v.as_dict() for v in found], current)
    return next((v for v in found if v.code == got["code"]), None) if got else None


def pick(found: list[Version], code: str) -> Version | None:
    """The version the analyst named as a baseline ("E2", case and spaces ignored)."""
    got = ec.by_code([v.as_dict() for v in found], code)
    return next((v for v in found if v.code == got["code"]), None) if got else None


def run_key(session_factory: sessionmaker[Session], run_id: str) -> tuple[str, str]:
    """(approved forecast id, id of the approved valuation built on it or "") for one run."""
    with session_factory() as s:
        f = _approved(s, run_id, StageId.FORECAST)
        v = _approved(s, run_id, StageId.VALUATION)
        if f is None:
            return ("", "")
        return (
            f.output_id,
            v.output_id if v is not None and f.output_id in (v.parent_output_ids or []) else "",
        )


def _approved(s: Session, run_id: str, stage: StageId) -> StageOutputRow | None:
    q = (
        select(StageOutputRow)
        .where(
            StageOutputRow.run_id == run_id,
            StageOutputRow.stage == int(stage),
            StageOutputRow.status == "approved",
        )
        .order_by(StageOutputRow.version.desc())
        .limit(1)
    )
    return s.scalars(q).first()


def history_for(session_factory: sessionmaker[Session], ticker: str, run_id: str | None) -> dict[str, Any]:
    """What the report and the Excel model need: ``{"versions": [as_dict ...], "current": [f_id, v_id]}``."""
    found = versions(session_factory, ticker)
    cur = run_key(session_factory, run_id) if run_id else ("", "")
    return {"versions": [v.as_dict() for v in found], "current": list(cur)}
