"""FRED (Federal Reserve Bank of St. Louis): US macro and industry series, many republished from BLS,
BEA, Census, EIA, BTS and the Federal Reserve Board.

Without a key the series' CSV download is used (``fred.stlouisfed.org/graph/fredgraph.csv``, one series a
request). With ``ERW_FRED_API_KEY`` (free) the documented API is used instead
(``api.stlouisfed.org/fred/series/observations``).
"""

from __future__ import annotations

import json
from datetime import date

from erw.ingest.sources.base import Http, Obs, Series, SourceError, api_key

CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={id}&cosd={start}"
API_URL = (
    "https://api.stlouisfed.org/fred/series/observations?series_id={id}&observation_start={start}"
    "&file_type=json&api_key={key}"
)
PAGE_URL = "https://fred.stlouisfed.org/series/{id}"
SOURCE = "FRED, Federal Reserve Bank of St. Louis"
MAX_AGE_S = 12 * 3600


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:  # FRED writes "." for a day with no value
        return None


def series(series_id: str, start: date, http: Http) -> Series:
    key = api_key("fred")
    obs: list[Obs] = []
    if key:
        url = API_URL.format(id=series_id, start=start.isoformat(), key=key)
        body = http.get(url, provider="fred", max_age_s=MAX_AGE_S, secret=key)
        try:
            rows = json.loads(body)["observations"]
        except (ValueError, KeyError, TypeError) as exc:
            http.forget(url, provider="fred", secret=key)
            raise SourceError(f"FRED returned no observations for {series_id}") from exc
        for r in rows:
            v = _number(str(r.get("value")))
            if v is not None:
                obs.append(Obs(str(r["date"]), v))
    else:
        url = CSV_URL.format(id=series_id, start=start.isoformat())
        text = http.get(url, provider="fred", max_age_s=MAX_AGE_S).decode("utf-8", errors="replace")
        lines = text.strip().splitlines()
        if not lines or series_id not in lines[0]:
            http.forget(url, provider="fred")
            raise SourceError(f"FRED returned no series {series_id} (it answered with something else)")
        for line in lines[1:]:
            d, _, raw = line.partition(",")
            v = _number(raw.strip())
            if v is not None and len(d) == 10:
                obs.append(Obs(d, v))
    if not obs:
        raise SourceError(f"FRED has no observations for {series_id} since {start.isoformat()}")
    return Series("fred", series_id, tuple(obs), PAGE_URL.format(id=series_id), SOURCE)
