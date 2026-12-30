"""Tiingo prices (erw.ingest.prices_tiingo): the main source when a key is set; a failure falls back to
Yahoo with the reason in the label, or to nothing. The key never leaves the request header. No network."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from datetime import date, timedelta
from typing import Any

import pytest

from erw.ingest import market_data as md
from erw.ingest import prices_tiingo as tg
from erw.ingest import prices_yahoo

KEY = "test-key-not-real"


def row(day: str, close: float, adj: float | None = None, split: float = 1.0) -> dict[str, Any]:
    return {
        "date": f"{day}T00:00:00.000Z",
        "close": close,
        "adjClose": close if adj is None else adj,
        "splitFactor": split,
    }


def series(n: int = 800, base: float = 100.0, slope: float = 1.0) -> bytes:
    """``n`` calendar days to today, with moves that differ from week to week."""
    first = date.today() - timedelta(days=n - 1)
    return json.dumps(
        [row((first + timedelta(days=i)).isoformat(), base + slope * ((i * 7) % 31) / 10) for i in range(n)]
    ).encode()


@pytest.fixture(autouse=True)
def _tiingo(monkeypatch, tmp_path):
    monkeypatch.setenv(tg.KEY_ENV, KEY)
    monkeypatch.setenv("ERW_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(tg, "_failed", {})


def failing(message: str, every: bool = True):
    def fetch(url: str, key: str) -> bytes:
        raise tg.TiingoError(message, every=every)

    return fetch


def yahoo_chart(url: str) -> bytes:
    stamps = [1_700_000_000 + 604_800 * i for i in range(60)]
    k = 2 if "GSPC" in url else 1
    closes = [100 + (i * 7 * k) % 13 for i in range(60)]
    quote = {"quote": [{"close": closes}], "adjclose": [{"adjclose": closes}]}
    return json.dumps({"chart": {"result": [{"timestamp": stamps, "indicators": quote}]}}).encode()


def test_prices_before_a_split_are_on_todays_share_basis() -> None:
    body = json.dumps(
        [
            row("2026-06-02", 400.0, 99.0),
            row("2026-06-03", 101.0, 100.5, split=4.0),  # the first day at the new basis is not divided
            row("2026-06-04", 102.0),
        ]
    ).encode()
    assert tg.parse(body) == [
        ("2026-06-02", 100.0, 99.0),
        ("2026-06-03", 101.0, 100.5),
        ("2026-06-04", 102.0, 102.0),
    ]
    reverse = json.dumps([row("2021-07-30", 13.0), row("2021-08-02", 104.0, split=0.125)]).encode()
    assert [c for _, c, _ in tg.parse(reverse)] == [104.0, 104.0]


@pytest.mark.parametrize(
    "body",
    [
        b"<html>",
        b'{"detail": "limit"}',
        json.dumps([{"date": "2026-06-02", "close": 5.0, "adjClose": 5.0}]).encode(),  # no split factor
        json.dumps([row("2026-06-02", 0.0)]).encode(),
    ],
)
def test_an_answer_that_cannot_be_read_gives_no_price(body: bytes) -> None:
    with pytest.raises(tg.TiingoError):
        tg.parse(body)


def test_one_request_serves_every_range_and_the_key_is_not_stored(tmp_path) -> None:
    calls: list[str] = []

    def fetch(url: str, key: str) -> bytes:
        calls.append(url)
        assert key == KEY
        return series()

    rows = tg.daily("brk.b", tmp_path, fetch)
    assert tg.daily("BRK-B", tmp_path, fetch) == rows
    assert len(calls) == 1 and "/BRK-B/" in calls[0] and KEY not in calls[0]
    assert all(KEY not in p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.json"))
    year = tg.points(rows, "1y", "1d", adjusted=False)
    weeks = tg.points(rows, "1y", "1wk", adjusted=False)
    assert len(year) == 367 and 52 <= len(weeks) <= 54 and weeks[-1] == year[-1]


def test_a_limit_stops_requests_for_every_ticker_and_an_unknown_ticker_only_its_own(tmp_path) -> None:
    calls: list[str] = []

    def fetch(url: str, key: str) -> bytes:
        calls.append(url)
        raise tg.TiingoError("unknown", every=False) if "ZZZZ" in url else tg.TiingoError("limit", every=True)

    for t in ("ZZZZ", "ZZZZ", "AAA", "BBB"):
        with pytest.raises(tg.TiingoError):
            tg.daily(t, tmp_path, fetch, now=1e9)
    assert len(calls) == 2
    with pytest.raises(tg.TiingoError):
        tg.daily("BBB", tmp_path, fetch, now=1e9 + tg.PAUSE_S + 1)
    assert len(calls) == 3


def test_an_old_last_price_is_not_the_current_price(tmp_path) -> None:
    old = json.dumps([row("2020-01-02", 10.0)]).encode()
    with pytest.raises(tg.TiingoError, match="from 2020-01-02"):
        tg.daily("GONE", tmp_path, lambda u, k: old)


def test_http_errors_never_show_the_key(monkeypatch) -> None:
    def refuse(req: Any, timeout: float = 0) -> Any:
        assert req.get_header("Authorization") == f"Token {KEY}" and KEY not in req.full_url
        raise urllib.error.HTTPError(req.full_url, 401, KEY, {}, io.BytesIO(b""))  # type: ignore[arg-type]

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(tg.TiingoError) as exc:
        tg._urllib_fetch("https://api.tiingo.com/x", KEY)
    assert exc.value.every and "refused the key" in str(exc.value) and KEY not in str(exc.value)


def test_price_history_uses_tiingo_and_a_failure_is_named_in_yahoos_label(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(tg, "_urllib_fetch", lambda u, k: series())
    h = md.price_history("AAA", "5d", "1d")
    assert h and h["source"] == tg.SOURCE and h["last_date"] == date.today().isoformat()
    monkeypatch.setattr(tg, "_urllib_fetch", failing("its request limit is reached (HTTP 429)"))
    monkeypatch.setattr(md, "_fetch", yahoo_chart)
    h = md.price_history("BBB")
    assert h and "unofficial" in h["source"] and "Tiingo was not used: its request limit" in h["source"]
    monkeypatch.setattr(md, "_fetch", lambda url: None)
    assert md.price_history("CCC") is None  # neither source: no price
    monkeypatch.setenv("ERW_PRICE_HISTORY", "0")
    assert md.price_history("AAA") is None  # off means off, cached or not


def test_beta_takes_the_share_and_the_market_from_one_source(monkeypatch) -> None:
    monkeypatch.setattr(tg, "_urllib_fetch", lambda u, k: series(slope=2.0 if "SPY" in u else 5.0))
    got = md.beta_from_prices("AAA")
    assert got and got["n"] > 100 and got["source"].startswith(tg.SOURCE) and "SPY" in got["source"]

    def no_spy(url: str, key: str) -> bytes:
        if "SPY" in url:
            raise tg.TiingoError("it does not know the ticker", every=False)
        return series()

    monkeypatch.setattr(tg, "_urllib_fetch", no_spy)
    monkeypatch.setenv("ERW_CACHE_DIR", str(md.cache_dir() / "other"))
    monkeypatch.setattr(md, "_fetch", yahoo_chart)
    got = md.beta_from_prices("AAA")
    assert got and "Yahoo" in got["source"] and "Tiingo was not used" in got["source"]


def test_weekly_closes_say_which_source_they_came_from(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(tg, "_urllib_fetch", lambda u, k: series())
    prices, source = tg.weekly("AAA", tmp_path)
    assert source == tg.SOURCE and len(prices) > 100
    monkeypatch.setattr(tg, "_urllib_fetch", failing("it could not be reached (URLError)"))
    assert tg.weekly("BBB", tmp_path) == ([], "")  # Yahoo is off in tests: nothing, not a guess
    monkeypatch.setattr(prices_yahoo, "load", lambda *a, **k: [("2026-12-21", 5.0)])
    prices, source = tg.weekly("BBB", tmp_path)
    assert prices == [("2026-12-21", 5.0)] and "Tiingo was not used: it could not be reached" in source
    monkeypatch.setenv(tg.KEY_ENV, "")
    assert tg.weekly("AAA", tmp_path)[1] == prices_yahoo.SOURCE  # no key: Yahoo, nothing to explain
