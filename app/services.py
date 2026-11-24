"""Process-wide service objects for the UI (single local user in v1)."""

from __future__ import annotations

from functools import lru_cache

from erw.config import settings
from erw.db.session import get_sessionmaker, init_db
from erw.services import RunService, StageWorkflow


@lru_cache(maxsize=1)
def _factory():  # type: ignore[no-untyped-def]
    init_db()
    return get_sessionmaker()


def session_factory():  # type: ignore[no-untyped-def]
    return _factory()


def workflow() -> StageWorkflow:
    cfg = settings()
    return StageWorkflow(_factory(), analyst=cfg.analyst, reviewer=cfg.reviewer)


def runs() -> RunService:
    return RunService(_factory(), analyst=settings().analyst)
