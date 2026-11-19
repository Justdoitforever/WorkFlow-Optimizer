"""Settings, read from environment variables (see .env.example).

Values in ``<repo>/.env`` are loaded once as defaults; real environment variables win.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Generic client name sent to SEC EDGAR when ERW_SEC_USER_AGENT is not set. SEC's fair-access policy
# asks for a name and contact email; set ERW_SEC_USER_AGENT="Your Name you@example.com" in .env.
DEFAULT_SEC_USER_AGENT = "WorkFlow-Optimizer personal research tool"

_dotenv_loaded = False


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env reader: KEY=VALUE lines, # comments, optional quotes. Never overrides os.environ."""
    global _dotenv_loaded
    if _dotenv_loaded and path is None:
        return
    _dotenv_loaded = True
    env_file = path or PROJECT_ROOT / ".env"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Settings:
    db_url: str
    host: str
    port: int
    debug: bool
    analyst: str  # recorded as approved_by / decided_by
    sec_user_agent: str = DEFAULT_SEC_USER_AGENT
    cache_dir: Path = PROJECT_ROOT / "data" / "cache"


def settings() -> Settings:
    """Read fresh on each call so tests can override with environment variables."""
    load_dotenv()
    default_db = f"sqlite:///{(PROJECT_ROOT / 'data' / 'erw.db').as_posix()}"
    return Settings(
        db_url=os.environ.get("ERW_DB_URL", default_db),
        host=os.environ.get("ERW_HOST", "127.0.0.1"),  # blueprint 7.5: bind to localhost only
        port=int(os.environ.get("ERW_PORT", "8050")),
        debug=os.environ.get("ERW_DEBUG", "1") == "1",
        analyst=os.environ.get("ERW_ANALYST", "analyst"),
        sec_user_agent=os.environ.get("ERW_SEC_USER_AGENT", "").strip() or DEFAULT_SEC_USER_AGENT,
        cache_dir=Path(os.environ.get("ERW_CACHE_DIR", str(PROJECT_ROOT / "data" / "cache"))),
    )
