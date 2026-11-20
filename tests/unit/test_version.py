"""Footer line and /healthz: which commit the server runs (app/version.py)."""

from __future__ import annotations

from app import version


def test_supervisor_commit_wins(monkeypatch):
    monkeypatch.setenv("ERW_COMMIT", "abc1234def")
    monkeypatch.setenv("ERW_COMMIT_TIME", "2026-11-20T14:03:00+00:00")
    version.current.cache_clear()
    try:
        v = version.current()
    finally:
        version.current.cache_clear()
    assert v.commit == "abc1234" and not v.dirty
    assert v.line().startswith("Running commit abc1234 (committed 2026-11-2")


def test_line_says_when_commit_is_unknown_or_has_edits():
    assert version.Version("", "", "2026-11-20 14:05", False).line().startswith("Running an unknown commit")
    edited = version.Version("abc1234", "", "2026-11-20 14:05", True).line()
    assert edited == "Running commit abc1234 + uncommitted edits (started 2026-11-20 14:05)"


def test_healthz_reports_the_commit(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    monkeypatch.setenv("ERW_COMMIT", "abc1234")
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    version.current.cache_clear()
    try:
        body = create_app().server.test_client().get("/healthz").get_json()
    finally:
        version.current.cache_clear()
        _factory.cache_clear()
    assert body["ok"] is True and body["commit"] == "abc1234"
