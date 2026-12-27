"""BTS (U.S. Bureau of Transportation Statistics): airline traffic and other monthly transportation
statistics, from the open data portal (``data.bts.gov``, dataset "Monthly Transportation Statistics",
keyless). A series id is a column of that dataset, e.g. ``u_s_airline_traffic_total_non_seasonally_adjusted``.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from datetime import date

from erw.ingest.sources.base import Http, Obs, Series, SourceError

DATASET = "crem-w557"
URL = "https://data.bts.gov/resource/" + DATASET + ".json?{query}"
PAGE_URL = "https://data.bts.gov/Research-and-Statistics/Monthly-Transportation-Statistics/" + DATASET
SOURCE = "U.S. Bureau of Transportation Statistics, Monthly Transportation Statistics"
MAX_AGE_S = 24 * 3600


def series(series_id: str, start: date, http: Http) -> Series:
    if not re.fullmatch(r"[a-z0-9_]+", series_id):
        raise SourceError(f"not a BTS column name: {series_id!r}")
    query = urllib.parse.urlencode(
        {
            "$select": f"date,{series_id}",
            "$where": f"{series_id} IS NOT NULL AND date >= '{start.isoformat()}T00:00:00'",
            "$order": "date",
            "$limit": "500",
        }
    )
    url = URL.format(query=query)
    body = http.get(url, provider="bts", max_age_s=MAX_AGE_S)
    try:
        rows = json.loads(body)
        obs = tuple(Obs(str(r["date"])[:10], float(r[series_id])) for r in rows)
    except (ValueError, KeyError, TypeError) as exc:
        http.forget(url, provider="bts")
        raise SourceError(f"BTS returned no usable rows for {series_id}") from exc
    if not obs:
        raise SourceError(f"BTS has no observations for {series_id} since {start.isoformat()}")
    return Series("bts", series_id, obs, PAGE_URL, SOURCE)
