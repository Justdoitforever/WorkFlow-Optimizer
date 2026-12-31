"""The bubble: what the badge and the panel say, from the database only."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from erw.services import news
from tests.unit.news.helpers import CIK, FakeSec, sub
from tests.unit.news.test_news_check import DOCS, ROWS

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def bubble(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    monkeypatch.setenv("ERW_PORT", "8061")
    monkeypatch.delenv("ERW_HOME", raising=False)
    monkeypatch.delenv("ERW_NEWS_SCHEDULE", raising=False)
    from app.components import news_bubble
    from app.services import _factory

    _factory.cache_clear()
    monkeypatch.setattr(news_bubble, "_SCHED", None)
    yield news_bubble
    _factory.cache_clear()


def text_of(component) -> str:
    return json.dumps(component, default=lambda o: o.to_plotly_json(), ensure_ascii=False)


def test_the_app_draws_the_badge_and_an_empty_panel_without_a_check(bubble):
    from app.main import create_app

    app = create_app()
    page = text_of(app.layout())
    assert '"news-open"' in page and '"news-badge"' in page and '"news-panel"' in page
    assert not bubble.automatic()  # a test server does not check on its own
    assert bubble.scheduler()._thread is None  # and building the app starts no thread


def test_before_any_check_the_badge_warns_and_never_says_no_news(bubble, session_factory, tmp_path):
    sec = FakeSec(tmp_path, {CIK: sub(ROWS)}, dict(DOCS))
    news.watch_add(session_factory, "ACME", sec)
    text, cls, title, line, line_cls = bubble.badge_view()
    assert text == "!" and "problem" in cls and "has not been checked yet" in line
    body = text_of(bubble.body_view())
    assert "Not checked yet" in body and "No major news" not in body


def test_a_company_that_could_not_be_checked_never_shows_no_news(bubble, session_factory, tmp_path):
    sec = FakeSec(tmp_path, {CIK: sub(ROWS)}, dict(DOCS))
    news.watch_add(session_factory, "ACME", sec)
    sec.down = True
    news.run_check(session_factory, sec, None, now=lambda: NOW, tone_backend=None)
    text, cls, _title, line, line_cls = bubble.badge_view()
    assert text == "!" and "failed" in line and "erw-news-problem" in line_cls
    body = text_of(bubble.body_view())
    assert "Could not be checked" in body and "No major news" not in body and "No items" not in body


def test_the_panel_lists_headlines_with_summary_source_link_and_suggestions(
    bubble, session_factory, tmp_path
):
    sec = FakeSec(tmp_path, {CIK: sub(ROWS)}, dict(DOCS))
    news.watch_add(session_factory, "ACME", sec)
    news.run_check(session_factory, sec, None, now=lambda: NOW, tone_backend=None)
    text, cls, title, line, _ = bubble.badge_view()
    assert text == "1" and "has" in cls and "all 1 company read" in line
    body = text_of(bubble.body_view())
    assert "Acme Reports Third Quarter 2026 Results" in body and "Ann Lee will succeed Bob Ray" in body
    assert (
        "Open the source" in body and '"target": "_blank"' in body and "Start a research run on ACME" in body
    )
    assert "About this check" in body and "routine filing(s)" in body
    dates = [i.event_date for i in news.items(session_factory)]
    assert dates == sorted(dates, reverse=True)  # newest first
    # an empty, successfully checked company may say "no major news"
    sec.tickers["BETA"] = type(sec.tickers["ACME"])("0000055555", "Beta Inc", "BETA")
    sec.subs["0000055555"] = sub([], cik="0000055555")
    news.watch_add(session_factory, "BETA", sec)
    news.run_check(session_factory, sec, None, now=lambda: NOW, tone_backend=None)
    assert "No major news since" in text_of(bubble.body_view())


def test_a_suggestion_only_navigates(bubble, session_factory, tmp_path, runs):
    sec = FakeSec(tmp_path, {CIK: sub(ROWS)}, dict(DOCS))
    run = runs.start("Is the margin durable?", "ACME")
    co = news.tracked(session_factory)[0]
    news.check_company(session_factory, co, sec, None, now=NOW)
    by = {i.kind: i for i in news.items(session_factory)}
    assert bubble.go(by["executive_change"].item_id, 0) == {
        "tab": "research",
        "run": run.run_id,
        "stage": "2",
    }
    assert bubble.go(by["results"].item_id, 0) == {"tab": "research", "run": run.run_id, "stage": "3"}
    assert (
        "no longer" in bubble.go("n_missing", 0)["msg"]
        and "no longer applies" in bubble.go(by["results"].item_id, 9)["msg"]
    )
    # a watchlist-only company: the run box is opened with the ticker, no run is created
    sec.tickers["BETA"] = type(sec.tickers["ACME"])("0000055555", "Beta Inc", "BETA")
    sec.subs["0000055555"] = sub(
        [{"form": "10-K", "filed": "2026-11-20", "acc": "0000055555-26-000001"}], cik="0000055555"
    )
    news.watch_add(session_factory, "BETA", sec)
    beta = next(c for c in news.tracked(session_factory) if c.ticker == "BETA")
    news.check_company(session_factory, beta, sec, None, now=NOW)
    (item,) = [i for i in news.items(session_factory) if i.ticker == "BETA"]
    assert bubble.go(item.item_id, 0) == {"tab": "research", "ticker": "BETA"}
    assert len(runs.list()) == 1
