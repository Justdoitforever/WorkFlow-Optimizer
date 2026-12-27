"""EIA (U.S. Energy Information Administration): energy prices, from API v2. Needs the free key
``ERW_EIA_API_KEY`` (there is no keyless endpoint); without it the caller is told which key to get.

A series id is ``<route>:<series>:<frequency>``, e.g. ``petroleum/pri/spt:EER_EPJK_PF4_RGC_DPG:weekly``
(U.S. Gulf Coast kerosene-type jet fuel spot price).
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import date

from erw.ingest.sources.base import Http, Obs, Series, SourceError, require_key

URL = "https://api.eia.gov/v2/{route}/data/?{query}"
PAGE_URL = "https://www.eia.gov/opendata/browser/{route}"
SOURCE = "U.S. Energy Information Administration"
MAX_AGE_S = 12 * 3600


def _date(period: str) -> str | None:
    if len(period) == 10:
        return period
    if len(period) == 7:
        return period + "-01"
    return None


def series(series_id: str, start: date, http: Http) -> Series:
    key = require_key("eia")
    try:
        route, name, freq = series_id.split(":")
    except ValueError as exc:
        raise SourceError(f"not an EIA series id (route:series:frequency): {series_id!r}") from exc
    query = urllib.parse.urlencode(
        {
            "api_key": key,
            "frequency": freq,
            "data[0]": "value",
            "facets[series][]": name,
            "start": start.isoformat() if freq in ("daily", "weekly") else start.isoformat()[:7],
            "sort[0][column]": "period",
            "sort[0][direction]": "asc",
            "length": "5000",
        }
    )
    url = URL.format(route=route, query=query)
    body = http.get(url, provider="eia", max_age_s=MAX_AGE_S, secret=key)
    try:
        rows = json.loads(body)["response"]["data"]
    except (ValueError, KeyError, TypeError) as exc:
        http.forget(url, provider="eia", secret=key)
        raise SourceError(f"EIA returned no data block for {series_id}") from exc
    obs = []
    for r in rows:
        d = _date(str(r.get("period") or ""))
        try:
            v = float(r.get("value"))
        except (TypeError, ValueError):
            continue
        if d:
            obs.append(Obs(d, v))
    if not obs:
        raise SourceError(f"EIA has no observations for {series_id} since {start.isoformat()}")
    return Series("eia", series_id, tuple(obs), PAGE_URL.format(route=route), SOURCE)
