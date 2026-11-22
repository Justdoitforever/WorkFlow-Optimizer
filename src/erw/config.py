"""Settings, read from environment variables (see .env.example).

Values in ``<home>/.env`` are loaded once as defaults; real environment variables win.

``<home>`` is the repo folder unless ``ERW_HOME`` (a real environment variable, not a .env value) names
another folder: then ``.env``, ``data/erw.db`` and ``data/cache`` all come from there. The live server
(``scripts/live_server.py``) runs code from its own clean clone with ``ERW_HOME`` set to the user's main
checkout, so it uses the real database and settings without copying them.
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


def home() -> Path:
    """Folder holding ``.env`` and ``data/``: ``ERW_HOME`` if set, else the repo."""
    value = os.environ.get("ERW_HOME", "").strip()
    return Path(value).expanduser().resolve() if value else PROJECT_ROOT


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env reader: KEY=VALUE lines, # comments, optional quotes. Never overrides os.environ."""
    global _dotenv_loaded
    if _dotenv_loaded and path is None:
        return
    _dotenv_loaded = True
    env_file = path or home() / ".env"
    if not env_file.is_file():
        return
    # utf-8-sig: Windows Notepad may save .env with a byte-order mark, which would hide the first key
    for raw in env_file.read_text(encoding="utf-8-sig").splitlines():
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
    reviewer: str = ""  # a second person who approves stages; empty = the analyst approves their own


def _env(name: str, default: str) -> str:
    """Environment value, with an empty value treated as not set (``ERW_PORT=`` in .env)."""
    value = os.environ.get(name, "").strip()
    return value or default


def _repo_path(value: str) -> Path:
    """Relative paths in .env are relative to the repo (or ERW_HOME), not to wherever the app started."""
    path = Path(value).expanduser()
    return path if path.is_absolute() else home() / path


def _db_url(value: str) -> str:
    """``sqlite:///data/erw.db`` -> absolute path under the repo, so any clone and any working
    directory use the same database file. Other URLs are left alone."""
    prefix = "sqlite:///"
    if value.startswith(prefix) and ":memory:" not in value:
        return prefix + _repo_path(value[len(prefix) :]).as_posix()
    return value


def settings() -> Settings:
    """Read fresh on each call so tests can override with environment variables."""
    load_dotenv()
    return Settings(
        db_url=_db_url(_env("ERW_DB_URL", "sqlite:///data/erw.db")),
        host=_env("ERW_HOST", "127.0.0.1"),  # blueprint 7.5: bind to localhost only
        port=int(_env("ERW_PORT", "8050")),
        debug=_env("ERW_DEBUG", "1") == "1",
        analyst=_env("ERW_ANALYST", "analyst"),
        sec_user_agent=_env("ERW_SEC_USER_AGENT", DEFAULT_SEC_USER_AGENT),
        cache_dir=_repo_path(_env("ERW_CACHE_DIR", "data/cache")),
        reviewer=_env("ERW_REVIEWER", ""),
    )
