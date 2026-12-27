"""U.S. Department of the Treasury: the daily par yield curve (``home.treasury.gov``, one CSV a year,
keyless). The primary source for Treasury yields; the same file Stage 5 reads for the risk-free rate.

A series id is a maturity column ("10 Yr", "2 Yr", "3 Mo") or a spread of two ("10 Yr-2 Yr").
"""

from __future__ import annotations

import csv
import io
from datetime import date

from erw.ingest.sources.base import Http, Obs, Series, SourceError

URL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
    "{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
)
PAGE_URL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView"
    "?type=daily_treasury_yield_curve&field_tdr_date_value={year}"
)
SOURCE = "U.S. Department of the Treasury, daily par yield curve"
MAX_AGE_S = 12 * 3600
PAST_YEAR_MAX_AGE_S = 30 * 86400  # a finished year's file no longer changes


def _year(year: int, columns: list[str], http: Http, current: bool) -> list[Obs]:
    url = URL.format(year=year)
    age = MAX_AGE_S if current else PAST_YEAR_MAX_AGE_S
    text = http.get(url, provider="treasury", max_age_s=age).decode("utf-8", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or any(c not in rows[0] for c in columns):
        http.forget(url, provider="treasury")
        raise SourceError(f"the Treasury yield curve file for {year} has no column {' / '.join(columns)}")
    idx = [rows[0].index(c) for c in columns]
    out = []
    for r in rows[1:]:
        try:
            m, d, y = (int(x) for x in r[0].split("/"))
            vals = [float(r[i]) for i in idx]
        except (ValueError, IndexError):
            continue
        out.append(Obs(date(y, m, d).isoformat(), vals[0] - vals[1] if len(vals) == 2 else vals[0]))
    return out


def series(series_id: str, start: date, http: Http, today: date | None = None) -> Series:
    today = today or date.today()
    columns = [c.strip() for c in series_id.split("-")]
    if len(columns) not in (1, 2):
        raise SourceError(f"not a Treasury series id (a maturity, or two joined by '-'): {series_id!r}")
    obs: list[Obs] = []
    for year in range(start.year, today.year + 1):
        try:
            obs += _year(year, columns, http, current=year == today.year)
        except SourceError:
            if year != today.year or not obs:  # early January: this year's file may not exist yet
                raise
    obs = sorted((o for o in obs if o.date >= start.isoformat()), key=lambda o: o.date)
    if not obs:
        raise SourceError(f"the Treasury yield curve has no {series_id} since {start.isoformat()}")
    return Series("treasury", series_id, tuple(obs), PAGE_URL.format(year=obs[-1].date[:4]), SOURCE)
