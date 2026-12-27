"""U.S. Census Bureau: the economic indicator time series (retail sales, manufacturers' orders, housing),
from ``api.census.gov/data/timeseries/eits``. Needs the free key ``ERW_CENSUS_API_KEY`` (the API answers
"Missing Key" without one); without it the caller is told which key to get.

A series id is ``<program>:<category_code>:<data_type_code>:<seasonally_adj>``, e.g. ``marts:44X72:SM:yes``
(retail and food services sales, seasonally adjusted, $ millions).
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import date

from erw.ingest.sources.base import Http, Obs, Series, SourceError, require_key

URL = "https://api.census.gov/data/timeseries/eits/{program}?{query}"
PAGE_URL = "https://www.census.gov/econ/currentdata/"
SOURCE = "U.S. Census Bureau, Economic Indicators"
MAX_AGE_S = 24 * 3600


def series(series_id: str, start: date, http: Http) -> Series:
    key = require_key("census")
    try:
        program, category, dtype, adj = series_id.split(":")
    except ValueError as exc:
        raise SourceError(f"not a Census series id (program:category:type:adjusted): {series_id!r}") from exc
    query = urllib.parse.urlencode(
        {
            "get": "cell_value,time_slot_id,error_data",
            "time": f"from {start.isoformat()[:7]}",
            "category_code": category,
            "data_type_code": dtype,
            "seasonally_adj": adj,
            "for": "us:*",
            "key": key,
        }
    )
    url = URL.format(program=program, query=query)
    body = http.get(url, provider="census", max_age_s=MAX_AGE_S, secret=key)
    try:
        table = json.loads(body)
        head = table[0]
        i_val, i_time, i_err = head.index("cell_value"), head.index("time"), head.index("error_data")
    except (ValueError, IndexError, TypeError) as exc:  # an HTML page ("Missing Key", "Invalid Key")
        http.forget(url, provider="census", secret=key)
        raise SourceError(f"Census returned no table for {series_id} (is the key valid?)") from exc
    obs = []
    for row in table[1:]:
        if str(row[i_err]).lower() == "yes":  # the row is the estimate's sampling error, not the value
            continue
        try:
            obs.append(Obs(f"{row[i_time]}-01"[:10], float(str(row[i_val]).replace(",", ""))))
        except ValueError:
            continue
    if not obs:
        raise SourceError(f"Census has no observations for {series_id} since {start.isoformat()[:7]}")
    obs.sort(key=lambda o: o.date)
    return Series("census", series_id, tuple(obs), PAGE_URL, SOURCE)
