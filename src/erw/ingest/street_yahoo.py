"""Optional fallback: Street consensus from Yahoo Finance's public quote pages, via ``yfinance``.

Unofficial and keyless. Yahoo has no public API: ``yfinance`` reads the endpoints behind its web pages,
which can change or rate-limit without notice, and Yahoo's terms allow personal, non-commercial use only.
So this is used only when no broker report covers an input, labelled "Yahoo Finance (unofficial)", and
cached for a day under ``data/cache/street/`` so a page refresh never calls out again.

What it gives: revenue (and its growth) for the current and next fiscal year (mean, low, high, analyst
count), the 12-month price-target range and the mean rating. Margins, capex, tax rate, WACC, terminal
growth and multiples are not in it.

Turn it off with ``ERW_STREET_YAHOO=0``. If ``yfinance`` is not installed it is skipped silently.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

SOURCE = "Yahoo Finance (unofficial)"
URL = "https://finance.yahoo.com/quote/{t}/analysis"
TTL_SECONDS = 24 * 3600
TIMEOUT_SECONDS = 12.0


def enabled() -> bool:
    return os.environ.get("ERW_STREET_YAHOO", "1").strip().lower() not in ("0", "false", "no", "off")


def _cache_file(cache_dir: Path, ticker: str) -> Path:
    return cache_dir / "street" / f"yahoo_{ticker.upper()}.json"


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f  # NaN -> None


def fetch_raw(ticker: str) -> dict[str, Any] | None:
    """Live call through yfinance (None if not installed or anything fails)."""
    try:
        import yfinance as yf  # type: ignore[import-not-found, import-untyped, unused-ignore]
    except ImportError:
        return None
    t = yf.Ticker(ticker)
    info = t.info or {}
    out: dict[str, Any] = {
        "ticker": ticker.upper(),
        "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "next_fy_end": info.get("nextFiscalYearEnd"),
        "recommendation": info.get("recommendationKey"),
        "n_opinions": info.get("numberOfAnalystOpinions"),
        "revenue": [],
        "price_targets": {},
    }
    rev = t.revenue_estimate
    if rev is not None and not rev.empty:
        out["revenue"] = [
            {k: (_num(v) if k != "period" and k != "currency" else v) for k, v in r.items()}
            for r in rev.reset_index().to_dict("records")
        ]
    pt = t.analyst_price_targets or {}
    out["price_targets"] = {k: _num(v) for k, v in pt.items()}
    return out


def _with_timeout(fn: Any, *args: Any) -> Any:
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["v"] = fn(*args)
        except Exception as e:  # network, parsing, rate limits: a fallback never breaks the page
            box["e"] = e

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(TIMEOUT_SECONDS)
    return box.get("v")


def load(ticker: str, cache_dir: Path, fetch: Any = None, now: float | None = None) -> dict[str, Any] | None:
    """Cached raw data for ``ticker``; refreshed once a day. ``fetch`` is injectable for tests."""
    if not ticker or not enabled():
        return None
    path = _cache_file(cache_dir, ticker)
    now = now if now is not None else time.time()
    cached: dict[str, Any] | None = None
    if path.is_file():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cached = None
        if cached is not None and now - path.stat().st_mtime < TTL_SECONDS:
            return cached
    fresh = _with_timeout(fetch or fetch_raw, ticker)
    if fresh:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(fresh, indent=1), encoding="utf-8")
        except OSError:
            pass
        return dict(fresh)
    return cached  # stale cache beats nothing


def _fy0(raw: dict[str, Any]) -> int | None:
    v = raw.get("next_fy_end")
    if isinstance(v, (int, float)) and v > 1e9:
        return datetime.fromtimestamp(v, UTC).year
    return None


def to_rows(raw: dict[str, Any] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Estimate rows (``source_kind="aggregator"``) and one price-target view, in the shared shape."""
    if not raw:
        return [], []
    fetched = str(raw.get("fetched_at") or "")[:10] or date.today().isoformat()
    fy0 = _fy0(raw)
    url = URL.format(t=raw.get("ticker", ""))
    common = {
        "broker": SOURCE,
        "source_kind": "aggregator",
        "doc_id": "yahoo",
        "doc_title": f"{SOURCE}, analysis page",
        "report_date": fetched,
        "page": None,
        "url": url,
    }
    rows: list[dict[str, Any]] = []
    for r in raw.get("revenue") or []:
        offset = {"0y": 0, "+1y": 1}.get(str(r.get("period")))
        if offset is None or fy0 is None:
            continue
        year = fy0 + offset
        n = int(r["numberOfAnalysts"]) if _num(r.get("numberOfAnalysts")) else None
        avg, lo, hi, ago = (_num(r.get(k)) for k in ("avg", "low", "high", "yearAgoRevenue"))
        if avg:
            rows.append(
                {
                    **common,
                    "metric": "revenue",
                    "period": f"FY{year}",
                    "value": avg / 1e6,
                    "unit": "usd_m",
                    "low": lo / 1e6 if lo else None,
                    "high": hi / 1e6 if hi else None,
                    "n_analysts": n,
                    "quote": f"Revenue estimate FY{year}: avg ${avg / 1e9:.2f}B, {n} analysts",
                }
            )
        g = _num(r.get("growth"))
        if g is not None:
            rows.append(
                {
                    **common,
                    "metric": "revenue_growth",
                    "period": f"FY{year}",
                    "value": g,
                    "unit": "pct",
                    "low": (lo / ago - 1) if lo and ago else None,
                    "high": (hi / ago - 1) if hi and ago else None,
                    "n_analysts": n,
                    "quote": f"Sales growth FY{year} {g:.1%} (avg of {n} analysts)",
                }
            )
    pt = raw.get("price_targets") or {}
    views: list[dict[str, Any]] = []
    if pt.get("mean"):
        views.append(
            {
                **common,
                "rating": str(raw.get("recommendation") or "").replace("_", " ").title() or None,
                "price_target": pt.get("mean"),
                "low": pt.get("low"),
                "high": pt.get("high"),
                "median": pt.get("median"),
                "n_analysts": raw.get("n_opinions"),
                "valuation_method": None,
                "quote": f"Mean target ${pt['mean']:.0f} (low {pt.get('low')}, high {pt.get('high')})",
            }
        )
    return rows, views
