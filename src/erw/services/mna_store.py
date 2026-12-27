"""Saved M&A analyses: the M&A tab's inputs and the industry reference they used, kept by name."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from erw.db.tables_mna import MnaAnalysisRow
from erw.domain.models import new_id, utcnow


def save(
    sf: sessionmaker[Session], name: str, inputs: dict[str, Any], research: dict[str, Any] | None = None
) -> tuple[str, bool]:
    """Save under ``name`` (replacing the analysis of that name). Returns (analysis_id, created)."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the analysis a name (for example the target's name).")
    kept = {k: v for k, v in inputs.items() if v not in (None, "")}
    now = utcnow()
    with sf() as s:
        row = s.scalars(select(MnaAnalysisRow).where(MnaAnalysisRow.name == name)).first()
        created = row is None
        if row is None:
            row = MnaAnalysisRow(
                analysis_id=new_id("mna"), name=name, inputs=kept, created_at=now, updated_at=now
            )
            s.add(row)
        else:
            row.inputs, row.updated_at = kept, now
        row.research = research or None
        s.commit()
        return row.analysis_id, created


def listing(sf: sessionmaker[Session]) -> list[dict[str, Any]]:
    """Saved analyses, most recently saved first: {id, name, updated_at}."""
    with sf() as s:
        rows = s.scalars(select(MnaAnalysisRow).order_by(MnaAnalysisRow.updated_at.desc())).all()
        return [{"id": r.analysis_id, "name": r.name, "updated_at": r.updated_at} for r in rows]


def load(sf: sessionmaker[Session], analysis_id: str) -> dict[str, Any] | None:
    with sf() as s:
        r = s.get(MnaAnalysisRow, analysis_id)
        if r is None:
            return None
        return {"id": r.analysis_id, "name": r.name, "inputs": dict(r.inputs or {}), "research": r.research}


def delete(sf: sessionmaker[Session], analysis_id: str) -> bool:
    with sf() as s:
        r = s.get(MnaAnalysisRow, analysis_id)
        if r is None:
            return False
        s.delete(r)
        s.commit()
        return True
