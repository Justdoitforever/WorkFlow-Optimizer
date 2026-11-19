"""Settings, read from environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    db_url: str
    host: str
    port: int
    debug: bool
    analyst: str  # recorded as approved_by / decided_by


def settings() -> Settings:
    """Read fresh on each call so tests can override with environment variables."""
    default_db = f"sqlite:///{(PROJECT_ROOT / 'data' / 'erw.db').as_posix()}"
    return Settings(
        db_url=os.environ.get("ERW_DB_URL", default_db),
        host=os.environ.get("ERW_HOST", "127.0.0.1"),  # blueprint 7.5: bind to localhost only
        port=int(os.environ.get("ERW_PORT", "8050")),
        debug=os.environ.get("ERW_DEBUG", "1") == "1",
        analyst=os.environ.get("ERW_ANALYST", "analyst"),
    )
