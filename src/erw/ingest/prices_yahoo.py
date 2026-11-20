"""Optional: daily share-price history for report exhibits (price chart, P/E and P/B bands).

Free and keyless, from the JSON behind Yahoo Finance's public chart pages
(``query1.finance.yahoo.com/v8/finance/chart``). It is unofficial: the endpoint can change or rate-limit
without notice and Yahoo's terms allow personal, non-commercial use, so every exhibit built from it says
"Yahoo Finance (unofficial)" in its source line, and the result is cached for a day under
``data/cache/prices/`` so the report never calls out twice in a day. Weekly closes for five years are
plenty for a price chart and a valuation band.

Turn it off with ``ERW_PRICES_YAHOO=0``: the charts that need prices are then simply not offered.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SOURCE = "Yahoo Finance (unofficial)"
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{t}?range={r}&interval={i}"
TTL_SECONDS = 24 * 3600
TIMEOUT_SECONDS = 10.0


def enabled() -> bool:
    return os.environ.get("ERW_PRICES_YAHOO", "1").strip().lower() not in ("0", "false", "no", "off")


def _cache_file(cache_dir: Path, ticker: str) -> Path:
    return cache_dir / "prices" / f"yahoo_{ticker.upper()}.json"


def fetch_raw(ticker: str, range_: str = "5y", interval: str = "1wk") -> dict[str, Any] | None:
    url = URL.format(t=ticker.upper(), r=range_, i=interval)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (research workbench)"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:  # noqa: S310 - fixed https host
            data: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            return data
    except Exception:  # noqa: BLE001 - optional source: any failure means "no prices"
        return None


def parse(raw: dict[str, Any] | None) -> list[tuple[str, float]]:
    """[(ISO date, close)] oldest first, from a v8 chart response. Uses the split-adjusted close (not the
    dividend-adjusted one), which matches per-share figures restated for splits in later filings."""
    try:
        res = (raw or {})["chart"]["result"][0]
        stamps = res["timestamp"]
        quote = res["indicators"]
        closes = quote["quote"][0]["close"]
    except (KeyError, IndexError, TypeError):
        return []
    out = []
    for ts, c in zip(stamps, closes, strict=False):
        if isinstance(c, (int, float)) and c > 0:
            out.append((datetime.fromtimestamp(int(ts), UTC).date().isoformat(), round(float(c), 4)))
    return out


def load(
    ticker: str, cache_dir: Path, fetch: Any = None, now: float | None = None
) -> list[tuple[str, float]]:
    """Cached price history (empty when turned off, offline or unknown)."""
    ticker = (ticker or "").strip().upper()
    if not ticker or (fetch is None and not enabled()):
        return []
    now = time.time() if now is None else now
    path = _cache_file(cache_dir, ticker)
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if now - float(cached.get("fetched", 0)) < TTL_SECONDS:
            return [(d, float(c)) for d, c in cached.get("prices") or []]
    except (OSError, ValueError, TypeError):
        pass
    prices = parse((fetch or fetch_raw)(ticker))
    if prices:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"fetched": now, "prices": prices}), encoding="utf-8")
        except OSError:
            pass
    return prices
