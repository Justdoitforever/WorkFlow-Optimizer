"""BLS (U.S. Bureau of Labor Statistics): prices, employment and wages, from the public data API.

Works without a key (``api.bls.gov/publicAPI/v2/timeseries/data/<id>``: 25 requests a day, so answers are
cached for a day). ``ERW_BLS_API_KEY`` (free registration) raises the limit to 500 a day.
"""

from __future__ import annotations

import json
from datetime import date

from erw.ingest.sources.base import Http, Obs, Series, SourceError, api_key

URL = "https://api.bls.gov/publicAPI/v2/timeseries/data/{id}?startyear={y0}&endyear={y1}"
PAGE_URL = "https://data.bls.gov/timeseries/{id}"
SOURCE = "U.S. Bureau of Labor Statistics"
MAX_AGE_S = 24 * 3600


def _date(year: str, period: str) -> str | None:
    if period.startswith("M") and period[1:].isdigit() and 1 <= int(period[1:]) <= 12:
        return f"{year}-{int(period[1:]):02d}-01"
    if period.startswith("Q") and period[1:].isdigit() and 1 <= int(period[1:]) <= 4:
        return f"{year}-{(int(period[1:]) - 1) * 3 + 1:02d}-01"
    return None  # M13 (annual average) and other summary rows are not observations


def series(series_id: str, start: date, http: Http, today: date | None = None) -> Series:
    end = (today or date.today()).year
    url = URL.format(id=series_id, y0=start.year, y1=end)
    key = api_key("bls")
    if key:
        url += f"&registrationkey={key}"
    body = http.get(url, provider="bls", max_age_s=MAX_AGE_S, secret=key)
    try:
        data = json.loads(body)
    except ValueError as exc:
        http.forget(url, provider="bls", secret=key)
        raise SourceError(f"BLS returned something that is not JSON for {series_id}") from exc
    if data.get("status") != "REQUEST_SUCCEEDED":
        http.forget(url, provider="bls", secret=key)
        raise SourceError(f"BLS did not answer for {series_id}: {'; '.join(data.get('message') or [])[:200]}")
    rows = ((data.get("Results") or {}).get("series") or [{}])[0].get("data") or []
    obs = []
    for r in rows:
        d = _date(str(r.get("year")), str(r.get("period")))
        try:
            v = float(str(r.get("value")).replace(",", ""))
        except ValueError:
            continue
        if d:
            obs.append(Obs(d, v))
    if not obs:
        http.forget(url, provider="bls", secret=key)
        why = "; ".join(data.get("message") or []) or "no data rows"
        raise SourceError(f"BLS has no observations for {series_id}: {why[:200]}")
    obs.sort(key=lambda o: o.date)
    return Series("bls", series_id, tuple(obs), PAGE_URL.format(id=series_id), SOURCE)
