"""End-of-day US share prices from Tiingo (``/tiingo/daily/<ticker>/prices``), with the owner's free key.

The main price source when ``ERW_TIINGO_KEY`` is set (in ``.env``). Without a key, or when Tiingo cannot
answer, the callers (``market_data.price_history``, :func:`weekly`) use Yahoo's unofficial chart, and its
source label then says why Tiingo was not used.

* The key goes to api.tiingo.com only, in a request header: never in a URL, the cache, a note or an error.
* **Free tier** (tiingo.com pricing page, read 2026-12-29): 50 requests an hour, 1,000 a day, 500 tickers a
  month, for the key owner's own use, no redistribution. So one request per ticker fetches the whole history
  every caller needs, and it is cached for a day in ``data/cache/prices/tiingo_<TICKER>.json``. After a
  refused key or a limit reply no request is sent for :data:`PAUSE_S`.
* **Two series.** Tiingo's ``close`` is as traded on the day; ``splitFactor`` marks each split on its first
  day at the new basis. ``traded`` here is the close divided by every later split (the basis per-share
  figures are on after ``erw.ingest.share_splits``); ``adjusted`` is Tiingo's ``adjClose``, for dividends too,
  which is right for returns and wrong for a past price multiple.
* Prices arrive the evening of the trading day. Tiingo has no index levels: SPY, the S&P 500 fund, stands in
  for the index in a regression beta and is named.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

KEY_ENV = "ERW_TIINGO_KEY"
URL = "https://api.tiingo.com/tiingo/daily/{t}/prices?startDate={start}"
SOURCE = "Tiingo (end-of-day)"
MARKET_PROXY = "SPY"
YEARS = 5
TTL_S = 24 * 3600
PAUSE_S = 600
STALE_DAYS = 10  # an older last price is a delisted or renamed ticker, not the current price
RANGE_DAYS = {"5d": 7, "1y": 366, "2y": 731, "5y": 1827}

Fetcher = Callable[[str, str], bytes]  # (url, key) -> body
Row = tuple[str, float, float]  # date, traded (split-adjusted), adjusted (splits and dividends)
_lock = threading.Lock()
_failed: dict[str, tuple[float, str]] = {}  # ticker, or "" for every ticker -> (when, why)


class TiingoError(RuntimeError):
    """Tiingo gave no usable price. ``every``: no other ticker would work now either (key, limit, network)."""

    def __init__(self, message: str, every: bool = False) -> None:
        super().__init__(message)
        self.every = every


def key() -> str:
    from erw.config import load_dotenv

    load_dotenv()
    return os.environ.get(KEY_ENV, "").strip()


def enabled() -> bool:
    return bool(key())


def symbol(ticker: str) -> str:
    return (ticker or "").strip().upper().replace(".", "-")


def _urllib_fetch(url: str, token: str) -> bytes:
    req = urllib.request.Request(
        url, headers={"Authorization": f"Token {token}", "Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 - fixed https host
            return bytes(resp.read())
    except urllib.error.HTTPError as exc:
        why = {
            401: "it refused the key",
            403: "it refused the key",
            404: "it does not know the ticker",
            429: "its request limit is reached",
        }.get(exc.code, "it returned an error")
        raise TiingoError(f"{why} (HTTP {exc.code})", every=exc.code != 404) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TiingoError(f"it could not be reached ({type(exc).__name__})", every=True) from None


def parse(body: bytes) -> list[Row]:
    return parse_all(body)[0]


def parse_all(body: bytes) -> tuple[list[Row], list[tuple[str, float]]]:
    """(rows, splits as (date, new shares per old share)), oldest first. A row whose split factor cannot be
    read makes the whole series unusable: prices before it would be on an unknown share basis."""
    try:
        data = json.loads(body)
    except ValueError:
        raise TiingoError("its answer could not be read") from None
    if not isinstance(data, list):
        # e.g. {"detail": "..."}: an error in words. Not repeated: it may echo the request
        raise TiingoError("it answered with a message instead of prices", every=True)
    raw: list[tuple[str, float, float, float]] = []
    for r in data:
        try:
            day, close = date.fromisoformat(str(r["date"])[:10]).isoformat(), float(r["close"])
            adj, split = float(r["adjClose"]), float(r["splitFactor"])
        except (KeyError, TypeError, ValueError):
            raise TiingoError("a price row could not be read") from None
        if not (close > 0 and adj > 0 and split > 0):
            raise TiingoError("a price row could not be read")
        raw.append((day, close, adj, split))
    out: list[Row] = []
    later = 1.0  # product of the splits after the row
    for day, close, adj, split in sorted(raw, reverse=True):
        out.append((day, round(close / later, 4), round(adj, 4)))
        later *= split
    return out[::-1], sorted((day, split) for day, _, _, split in raw if split != 1)


def daily(
    ticker: str,
    cache_dir: Path | None = None,
    fetch: Fetcher | None = None,
    now: float | None = None,
) -> list[Row]:
    """Five years of daily prices (cached a day). Raises :class:`TiingoError` when there are none."""
    t, token = symbol(ticker), key()
    if not token:
        raise TiingoError("no key is set", every=True)
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]*", t):
        raise TiingoError("it has share prices only")  # an index such as ^GSPC
    if cache_dir is None:
        from erw.config import settings

        cache_dir = Path(settings().cache_dir)
    now = time.time() if now is None else now
    path = cache_dir / "prices" / f"tiingo_{t}.json"
    with _lock:  # one request at a time: peers are loaded in parallel and share the hourly limit
        try:
            hit = json.loads(path.read_text(encoding="utf-8"))
            if 0 <= now - float(hit["fetched"]) < TTL_S:
                return [(str(d), float(c), float(a)) for d, c, a in hit["rows"]]
        except (OSError, ValueError, TypeError, KeyError):
            pass
        for k in ("", t):
            if k in _failed and 0 <= now - _failed[k][0] < PAUSE_S:
                raise TiingoError(_failed[k][1], every=not k)
        today = date.fromtimestamp(now)
        start = (today - timedelta(days=RANGE_DAYS["5y"])).isoformat()
        try:
            url = URL.format(t=urllib.parse.quote(t), start=start)
            rows, found = parse_all((fetch or _urllib_fetch)(url, token))
            if not rows:
                raise TiingoError("it has no prices for the ticker")
            if rows[-1][0] < (today - timedelta(days=STALE_DAYS)).isoformat():
                raise TiingoError(f"its last price for the ticker is from {rows[-1][0]}")
        except TiingoError as exc:
            _failed["" if exc.every else t] = (now, str(exc))
            raise
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"fetched": now, "rows": rows, "splits": found}), encoding="utf-8")
        except OSError:
            pass  # not cached: asked again next time
        return rows


def splits(
    ticker: str, cache_dir: Path | None = None, fetch: Fetcher | None = None
) -> list[tuple[str, float]]:
    """Splits in the last five years, (date, new shares per old share), from the prices already fetched.
    Raises :class:`TiingoError` when it has none for the ticker; [] also when the cached answer is from
    before splits were kept."""
    if cache_dir is None:
        from erw.config import settings

        cache_dir = Path(settings().cache_dir)
    daily(ticker, cache_dir, fetch)
    try:
        hit = json.loads((cache_dir / "prices" / f"tiingo_{symbol(ticker)}.json").read_text(encoding="utf-8"))
        return [(str(d), float(f)) for d, f in hit.get("splits") or []]
    except (OSError, ValueError, TypeError):
        return []


def points(rows: list[Row], rng: str, interval: str, adjusted: bool) -> list[tuple[str, float]]:
    """(date, price) over ``rng`` back from the last row; ``1wk`` keeps each week's last trading day."""
    since = (date.fromisoformat(rows[-1][0]) - timedelta(days=RANGE_DAYS[rng])).isoformat()
    pts = [(d, a if adjusted else c) for d, c, a in rows if d >= since]
    if interval == "1wk":
        pts = list({date.fromisoformat(d).isocalendar()[:2]: (d, v) for d, v in pts}.values())
    return pts


def history(ticker: str, rng: str = "5y", interval: str = "1wk", adjusted: bool = True) -> dict[str, Any]:
    """The shape of ``market_data.parse_chart``. ``last`` is always the last close as traded."""
    rows = daily(ticker)
    return {
        "points": points(rows, rng, interval, adjusted),
        "last": rows[-1][1],
        "last_date": rows[-1][0],
        "currency": "USD",
        "source": SOURCE,
    }


def fallback_label(source: str, why: str) -> str:
    """The other source's label when Tiingo was asked first and could not answer."""
    return f"{source}; Tiingo was not used: {why}"


def weekly(ticker: str, cache_dir: Path, yahoo_fetch: Any = None) -> tuple[list[tuple[str, float]], str]:
    """(five years of weekly closes as traded, source label) for the charts and the buyback price: Tiingo
    when a key is set, else Yahoo (``prices_yahoo.load``). ([], "") when neither has any."""
    from erw.ingest import prices_yahoo

    label = prices_yahoo.SOURCE
    if ticker and yahoo_fetch is None and enabled():
        try:
            return points(daily(ticker, cache_dir), "5y", "1wk", adjusted=False), SOURCE
        except TiingoError as exc:
            label = fallback_label(label, str(exc))
    prices = prices_yahoo.load(ticker, cache_dir, fetch=yahoo_fetch)
    return (prices, label) if prices else ([], "")


__all__ = [
    "KEY_ENV",
    "MARKET_PROXY",
    "SOURCE",
    "TiingoError",
    "daily",
    "enabled",
    "fallback_label",
    "history",
    "parse",
    "points",
    "splits",
    "weekly",
]
