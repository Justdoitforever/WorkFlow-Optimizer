"""Engine, sessions and schema setup.

from erw.db.session import init_db, get_sessionmaker
init_db()                       # alembic upgrade head on the configured database
Session = get_sessionmaker()    # sessionmaker bound to settings().db_url
with Session.begin() as s: ...
"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from erw.config import settings

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def make_engine(db_url: str) -> Engine:
    if db_url.startswith("sqlite:///") and ":memory:" not in db_url:
        Path(db_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(db_url, future=True)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn, _record):  # type: ignore[no-untyped-def]
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

    return engine


def alembic_config(db_url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def init_db(db_url: str | None = None) -> None:
    """Create or upgrade the schema to the latest Alembic revision."""
    command.upgrade(alembic_config(db_url or settings().db_url), "head")


@lru_cache(maxsize=4)
def _engine_for(db_url: str) -> Engine:
    return make_engine(db_url)


def get_sessionmaker(db_url: str | None = None) -> sessionmaker[Session]:
    return sessionmaker(bind=_engine_for(db_url or settings().db_url), expire_on_commit=False)


def cli() -> None:
    """``erw-db upgrade`` creates/updates the database; ``erw-db revision -m msg`` autogenerates."""
    args = sys.argv[1:] or ["upgrade"]
    cfg = alembic_config(settings().db_url)
    if args[0] == "upgrade":
        command.upgrade(cfg, "head")
    elif args[0] == "revision":
        msg = args[args.index("-m") + 1] if "-m" in args else "change"
        command.revision(cfg, message=msg, autogenerate=True)
    else:
        raise SystemExit(f"unknown command {args[0]!r}")
