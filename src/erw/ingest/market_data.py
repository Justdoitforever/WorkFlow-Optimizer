"""Free market data for the WACC build-up, cached on disk and labelled with its source and date.

* Damodaran (NYU Stern, free): US industry betas, D/E and tax rates (``Betas.html``), the implied equity
  risk premium by month (``ERPbymonth.xlsx``) and the interest-coverage -> rating -> default-spread table
  (``ratings.html``). Cached for 7 days.
* Price history: Tiingo when ``ERW_TIINGO_KEY`` is set (:mod:`erw.ingest.prices_tiingo`); else, or when
  Tiingo cannot answer, Yahoo Finance's chart endpoint, unofficial and keyless, cached for a day and always
  labelled "unofficial" (and why Tiingo was not used). Used for a regression beta (weekly returns vs the
  S&P 500) and the last close. Turn both off with ``ERW_PRICE_HISTORY=0``.

Nothing here requires a key or an account. Every function returns None (or empty) when offline, so the
agent falls back to asking the analyst.
"""

from __future__ import annotations

import io
import json
import math
import os
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from erw.ingest import prices_tiingo

UA = {"User-Agent": "Mozilla/5.0 (research workbench; personal use)"}
DAMODARAN = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/"
BETAS_URL = DAMODARAN + "Betas.html"
RATINGS_URL = DAMODARAN + "ratings.html"
ERP_URL = "https://pages.stern.nyu.edu/~adamodar/pc/implprem/ERPbymonth.xlsx"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{t}?range={r}&interval={i}"
PRICE_SOURCE = "Yahoo Finance chart (unofficial, no key)"
WEEK = 7 * 86400
DAY = 86400
Fetcher = Callable[[str], bytes | None]


def _fetch(url: str, timeout: float = 15.0) -> bytes | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:  # noqa: S310
            return bytes(r.read())
    except Exception:
        return None


def cache_dir() -> Path:
    from erw.config import settings

    d = Path(settings().cache_dir) / "market"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cached(name: str, url: str, max_age: float, fetch: Fetcher | None, base: Path | None) -> bytes | None:
    path = (base or cache_dir()) / name
    if path.is_file() and time.time() - path.stat().st_mtime < max_age:
        return path.read_bytes()
    body = (fetch or _fetch)(url)
    if body:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return body
    return path.read_bytes() if path.is_file() else None  # stale beats nothing


# ------------------------------------------------------------------ Damodaran
class _Table(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: str | None = None

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = ""

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(" ".join(self._cell.split()))
            self._cell = None
        elif tag == "tr" and self._row:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell += data


def _pct(s: str) -> float | None:
    s = s.strip().replace(",", "")
    try:
        return float(s[:-1]) / 100 if s.endswith("%") else float(s)
    except ValueError:
        return None


def _as_of(text: str) -> str:
    import re

    m = re.search(r"(?:as of|Updated in)\s+([A-Z][a-z]+ \d{4})", text)
    return m.group(1) if m else ""


def parse_betas(html: str) -> dict[str, Any]:
    t = _Table()
    t.feed(html)
    out: dict[str, Any] = {}
    for r in t.rows:
        if len(r) < 8 or not r[0] or r[0] == "Industry Name":
            continue
        out[r[0]] = {
            "n": _pct(r[1]),
            "beta": _pct(r[2]),
            "de": _pct(r[3]),
            "tax": _pct(r[4]),
            "unlevered": _pct(r[5]),
            "cash_share": _pct(r[6]),
            "unlevered_cash_adj": _pct(r[7]),
        }
    return {
        "industries": out,
        "as_of": _as_of(html),
        "source": "Damodaran, Betas by Sector (US)",
        "url": BETAS_URL,
    }


def damodaran_betas(fetch: Fetcher | None = None, base: Path | None = None) -> dict[str, Any] | None:
    body = _cached("damodaran_betas.html", BETAS_URL, WEEK, fetch, base)
    got = parse_betas(body.decode("latin-1")) if body else None
    return got if got and got["industries"] else None


def parse_spreads(html: str) -> dict[str, Any]:
    """Rows (coverage low, high, rating, spread) for large non-financial firms and for financial firms."""
    t = _Table()
    t.feed(html)
    big, fin = [], []
    for r in t.rows:
        vals = [c for c in r if c != ""]
        if len(vals) < 8:
            continue
        try:
            a = (float(vals[0]), float(vals[1]), vals[2], _pct(vals[3]))
            b = (float(vals[4]), float(vals[5]), vals[6], _pct(vals[7]))
        except ValueError:
            continue
        big.append(a)
        fin.append(b)
    return {
        "large": big,
        "financial": fin,
        "as_of": _as_of(html),
        "source": "Damodaran, Ratings, Interest Coverage Ratios and Default Spread",
        "url": RATINGS_URL,
    }


def damodaran_spreads(fetch: Fetcher | None = None, base: Path | None = None) -> dict[str, Any] | None:
    body = _cached("damodaran_ratings.html", RATINGS_URL, WEEK, fetch, base)
    got = parse_spreads(body.decode("latin-1")) if body else None
    return got if got and got["large"] else None


def synthetic_rating(
    coverage: float | None, table: dict[str, Any], financial: bool = False
) -> dict[str, Any] | None:
    """Rating and default spread for an interest coverage ratio (EBIT / interest expense)."""
    if coverage is None:
        return None
    rows = table["financial" if financial else "large"]
    for lo, hi, rating, spread in rows:
        if lo < coverage <= hi or (coverage > hi and hi >= 100000):
            return {"coverage": coverage, "rating": rating, "spread": spread}
    return None


def parse_erp(data: bytes) -> dict[str, Any] | None:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return None
    head = [str(h or "") for h in rows[0]]
    col = next((i for i, h in enumerate(head) if "sustainable payout" in h.lower()), None)
    if col is None:
        col = next((i for i, h in enumerate(head) if h.startswith("ERP")), None)
    if col is None:
        return None
    for r in reversed(rows[1:]):
        if isinstance(r[0], datetime) and isinstance(r[col], int | float):
            return {
                "erp": float(r[col]),
                "month": r[0].date().isoformat(),
                "measure": head[col],
                "source": "Damodaran, implied ERP by month (ERPbymonth.xlsx)",
                "url": ERP_URL,
            }
    return None


def damodaran_erp(fetch: Fetcher | None = None, base: Path | None = None) -> dict[str, Any] | None:
    body = _cached("damodaran_erp.xlsx", ERP_URL, WEEK, fetch, base)
    try:
        return parse_erp(body) if body else None
    except Exception:
        return None


# SIC prefix -> Damodaran industry (US). Longest prefix wins; checked against the January 2026 table.
SIC_INDUSTRY: dict[str, str] = {
    "3674": "Semiconductor",
    "3559": "Semiconductor Equip",
    "3672": "Electronics (General)",
    "357": "Computers/Peripherals",
    "3661": "Telecom. Equipment",
    "3663": "Telecom. Equipment",
    "7372": "Software (System & Application)",
    "7371": "Computer Services",
    "7373": "Computer Services",
    "7374": "Computer Services",
    "7370": "Software (Internet)",
    "7375": "Software (Internet)",
    "6021": "Bank (Money Center)",
    "6022": "Banks (Regional)",
    "6029": "Banks (Regional)",
    "6035": "Banks (Regional)",
    "6036": "Banks (Regional)",
    "6712": "Banks (Regional)",
    "6211": "Brokerage & Investment Banking",
    "6282": "Investments & Asset Management",
    "6311": "Insurance (Life)",
    "6331": "Insurance (Prop/Cas.)",
    "63": "Insurance (General)",
    "64": "Insurance (General)",
    "6798": "R.E.I.T.",
    "65": "Real Estate (Operations & Services)",
    "61": "Financial Svcs. (Non-bank & Insurance)",
    "62": "Financial Svcs. (Non-bank & Insurance)",
    "5331": "Retail (General)",
    "5311": "Retail (General)",
    "5399": "Retail (General)",
    "5411": "Retail (Grocery and Food)",
    "5412": "Retail (Grocery and Food)",
    "5912": "Retail (Special Lines)",
    "5961": "Retail (Distributors)",
    "52": "Retail (Building Supply)",
    "55": "Retail (Automotive)",
    "56": "Apparel",
    "58": "Restaurant/Dining",
    "59": "Retail (Special Lines)",
    "53": "Retail (General)",
    "54": "Retail (Grocery and Food)",
    "57": "Retail (Special Lines)",
    "50": "Retail (Distributors)",
    "51": "Food Wholesalers",
    "2834": "Drugs (Pharmaceutical)",
    "2836": "Drugs (Biotechnology)",
    "2835": "Drugs (Biotechnology)",
    "8731": "Drugs (Biotechnology)",
    "384": "Healthcare Products",
    "80": "Hospitals/Healthcare Facilities",
    "1311": "Oil/Gas (Production and Exploration)",
    "2911": "Oil/Gas (Integrated)",
    "138": "Oilfield Svcs/Equip.",
    "4922": "Oil/Gas Distribution",
    "491": "Utility (General)",
    "493": "Utility (General)",
    "494": "Utility (Water)",
    "3711": "Auto & Truck",
    "3714": "Auto Parts",
    "3721": "Aerospace/Defense",
    "3724": "Aerospace/Defense",
    "3728": "Aerospace/Defense",
    "4512": "Air Transport",
    "4011": "Transportation (Railroads)",
    "4213": "Trucking",
    "28": "Chemical (Diversified)",
    "33": "Steel",
    "10": "Metals & Mining",
    "35": "Machinery",
    "36": "Electrical Equipment",
    "20": "Food Processing",
    "2080": "Beverage (Alcoholic)",
    "2086": "Beverage (Soft)",
    "21": "Tobacco",
    "2844": "Household Products",
    "48": "Telecom. Services",
    "4813": "Telecom. Services",
    "4841": "Cable TV",
    "7812": "Entertainment",
    "7990": "Recreation",
    "70": "Hotel/Gaming",
    "1531": "Homebuilding",
    "15": "Engineering/Construction",
    "16": "Engineering/Construction",
    "27": "Publishing & Newspapers",
    "7311": "Advertising",
    "73": "Business & Consumer Services",
}


def industry_for(sic: str) -> str | None:
    best = ""
    for p in SIC_INDUSTRY:
        if sic.startswith(p) and len(p) > len(best):
            best = p
    return SIC_INDUSTRY[best] if best else None


def relever(unlevered: float, de: float, tax: float) -> float:
    """Hamada: levered beta = unlevered x (1 + (1 - t) x D/E)."""
    return unlevered * (1 + (1 - tax) * de)


# ------------------------------------------------------------------ price history
def prices_enabled() -> bool:
    return os.environ.get("ERW_PRICE_HISTORY", "1").strip().lower() not in ("0", "false", "no", "off")


def parse_chart(data: bytes, adjusted: bool = True) -> dict[str, Any] | None:
    """``adjusted=False`` reads the closes as traded (split-adjusted only): the dividend-adjusted series
    understates past prices, which is right for returns and wrong for a past price multiple."""
    try:
        res = json.loads(data)["chart"]["result"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    ts = res.get("timestamp") or []
    q = (res.get("indicators") or {}).get("adjclose") or [{}]
    traded = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    closes = (q[0].get("adjclose") or traded) if adjusted else traded
    pts = [
        (datetime.fromtimestamp(t, UTC).date().isoformat(), float(c))
        for t, c in zip(ts, closes, strict=False)
        if isinstance(c, int | float) and math.isfinite(c)
    ]
    meta = res.get("meta") or {}
    last = meta.get("regularMarketPrice")
    when = meta.get("regularMarketTime")
    return {
        "points": pts,
        "last": float(last) if isinstance(last, int | float) else (pts[-1][1] if pts else None),
        "last_date": datetime.fromtimestamp(when, UTC).date().isoformat()
        if when
        else (pts[-1][0] if pts else ""),
        "currency": meta.get("currency", ""),
        "source": PRICE_SOURCE,
    }


def price_history(
    ticker: str,
    rng: str = "5y",
    interval: str = "1wk",
    fetch: Fetcher | None = None,
    base: Path | None = None,
    adjusted: bool = True,
) -> dict[str, Any] | None:
    """Prices from Tiingo when a key is set, else from Yahoo; ``source`` says which, and why not Tiingo.
    ``fetch`` reads the Yahoo chart through a stub."""
    if not prices_enabled() or not ticker:
        return None
    if fetch is None and prices_tiingo.enabled() and not ticker.startswith("^"):
        try:
            return prices_tiingo.history(ticker, rng, interval, adjusted)
        except prices_tiingo.TiingoError as exc:
            h = _yahoo_history(ticker, rng, interval, None, base, adjusted)
            return {**h, "source": prices_tiingo.fallback_label(h["source"], str(exc))} if h else None
    return _yahoo_history(ticker, rng, interval, fetch, base, adjusted)


def _yahoo_history(
    ticker: str, rng: str, interval: str, fetch: Fetcher | None, base: Path | None, adjusted: bool = True
) -> dict[str, Any] | None:
    t = ticker.upper().replace(".", "-")
    url = CHART_URL.format(t=urllib.parse.quote(t), r=rng, i=interval)
    body = _cached(f"chart_{t}_{rng}_{interval}.json", url, DAY, fetch, base)
    return parse_chart(body, adjusted) if body else None


def returns(points: list[tuple[str, float]]) -> dict[str, float]:
    return {d: p1 / p0 - 1 for (_, p0), (d, p1) in zip(points, points[1:], strict=False) if p0}


def regression_beta(stock: list[tuple[str, float]], market: list[tuple[str, float]]) -> dict[str, Any] | None:
    """OLS beta of the stock's returns on the market's, on matching dates, with Blume's adjustment
    (0.67 x raw + 0.33, as Bloomberg's adjusted beta)."""
    rs, rm = returns(stock), returns(market)
    pairs = [(rm[d], rs[d]) for d in rs if d in rm]
    if len(pairs) < 26:
        return None
    mx = sum(x for x, _ in pairs) / len(pairs)
    my = sum(y for _, y in pairs) / len(pairs)
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    syy = sum((y - my) ** 2 for _, y in pairs)
    if not sxx:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in pairs)
    b = sxy / sxx
    r2 = sxy * sxy / (sxx * syy) if syy else 0.0
    resid = sum((y - my - b * (x - mx)) ** 2 for x, y in pairs)
    se = math.sqrt(resid / (len(pairs) - 2) / sxx) if len(pairs) > 2 else None
    return {
        "beta": b,
        "adjusted": 0.67 * b + 0.33,
        "r2": r2,
        "se": se,
        "n": len(pairs),
        "start": min(d for d in rs if d in rm),
        "end": max(d for d in rs if d in rm),
    }


def beta_from_prices(
    ticker: str, fetch: Fetcher | None = None, base: Path | None = None, rng: str = "2y"
) -> dict[str, Any] | None:
    """Weekly regression beta vs the S&P 500 over ``rng`` (2 years weekly: the Bloomberg default). Both
    series come from one source: Tiingo dates a week by its last trading day, Yahoo by its first."""
    if not prices_enabled() or not ticker:
        return None
    s = m = None
    why = ""
    if fetch is None and prices_tiingo.enabled():
        try:
            s = prices_tiingo.history(ticker, rng, "1wk")
            m = prices_tiingo.history(prices_tiingo.MARKET_PROXY, rng, "1wk")
            s["source"] += f", with the {prices_tiingo.MARKET_PROXY} fund for the S&P 500"
        except prices_tiingo.TiingoError as exc:
            s, why = None, str(exc)
    if s is None:
        s = _yahoo_history(ticker, rng, "1wk", fetch, base)
        m = _yahoo_history("^GSPC", rng, "1wk", fetch, base)
        if s and why:
            s["source"] = prices_tiingo.fallback_label(s["source"], why)
    if not s or not m:
        return None
    got = regression_beta(s["points"], m["points"])
    if got:
        got.update(index="S&P 500", frequency="weekly", source=s["source"], as_of=date.today().isoformat())
    return got
