"""Settings work the same on any computer and from any working directory."""

from __future__ import annotations

import os

from erw import config

UTF8_BOM = bytes([0xEF, 0xBB, 0xBF])  # what Windows Notepad may write at the start of .env


def _clear(monkeypatch):
    for k in list(os.environ):
        if k.startswith("ERW_"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config, "_dotenv_loaded", True)  # ignore the developer's own .env


def test_defaults_live_inside_the_repo(monkeypatch, tmp_path):
    _clear(monkeypatch)
    monkeypatch.chdir(tmp_path)  # started from somewhere else
    s = config.settings()
    assert s.db_url == f"sqlite:///{(config.PROJECT_ROOT / 'data' / 'erw.db').as_posix()}"
    assert s.cache_dir == config.PROJECT_ROOT / "data" / "cache"
    assert s.analyst == "analyst" and s.port == 8050
    assert s.sec_user_agent == config.DEFAULT_SEC_USER_AGENT


def test_relative_paths_resolve_against_the_repo_and_empty_means_default(monkeypatch, tmp_path):
    _clear(monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ERW_DB_URL", "sqlite:///data/other.db")
    monkeypatch.setenv("ERW_CACHE_DIR", "data/cache2")
    monkeypatch.setenv("ERW_PORT", "")
    monkeypatch.setenv("ERW_SEC_USER_AGENT", "  ")
    s = config.settings()
    assert s.db_url == f"sqlite:///{(config.PROJECT_ROOT / 'data' / 'other.db').as_posix()}"
    assert s.cache_dir == config.PROJECT_ROOT / "data" / "cache2"
    assert s.port == 8050
    assert s.sec_user_agent == config.DEFAULT_SEC_USER_AGENT


def test_absolute_and_non_sqlite_urls_are_kept(monkeypatch, tmp_path):
    _clear(monkeypatch)
    absolute = f"sqlite:///{(tmp_path / 'x.db').as_posix()}"
    monkeypatch.setenv("ERW_DB_URL", absolute)
    assert config.settings().db_url == absolute
    monkeypatch.setenv("ERW_DB_URL", "postgresql://u@h/db")
    assert config.settings().db_url == "postgresql://u@h/db"
    monkeypatch.setenv("ERW_DB_URL", "sqlite:///:memory:")
    assert config.settings().db_url == "sqlite:///:memory:"


def test_dotenv_with_byte_order_mark(monkeypatch, tmp_path):
    _clear(monkeypatch)
    env = tmp_path / ".env"
    env.write_bytes(UTF8_BOM + b'ERW_ANALYST="Notepad User"\r\nERW_PORT=9000\r\n')
    try:
        config.load_dotenv(env)
        s = config.settings()
        assert s.analyst == "Notepad User" and s.port == 9000
    finally:  # load_dotenv writes os.environ directly; don't leak into later tests
        os.environ.pop("ERW_ANALYST", None)
        os.environ.pop("ERW_PORT", None)


def test_erw_home_moves_env_database_and_cache(monkeypatch, tmp_path):
    # the live server runs code from a clean clone but keeps the user's own database and .env
    _clear(monkeypatch)
    monkeypatch.setattr(config, "_dotenv_loaded", False)
    (tmp_path / ".env").write_text("ERW_ANALYST=from-home", encoding="utf-8")
    monkeypatch.setenv("ERW_HOME", str(tmp_path))
    monkeypatch.delenv("ERW_ANALYST", raising=False)
    s = config.settings()
    monkeypatch.delenv("ERW_ANALYST", raising=False)  # set by the .env read above
    assert s.db_url == f"sqlite:///{(tmp_path.resolve() / 'data' / 'erw.db').as_posix()}"
    assert s.cache_dir == tmp_path.resolve() / "data" / "cache"
    assert s.analyst == "from-home"
