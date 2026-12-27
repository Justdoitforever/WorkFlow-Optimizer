"""BEA (U.S. Bureau of Economic Analysis): national accounts, from the BEA API. Needs the free key
``ERW_BEA_API_KEY`` (there is no keyless endpoint); without it the caller is told which key to get.

A series id is ``<table>:<line>:<frequency>`` of the NIPA dataset, e.g. ``T10101:1:Q`` (real GDP, percent
change from the preceding quarter at an annual rate) or ``T10105:1:Q`` (GDP in current dollars).
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import date

from erw.ingest.sources.base import Http, Obs, Series, SourceError, require_key

URL = "https://apps.bea.gov/api/data/?{query}"
PAGE_URL = "https://apps.bea.gov/iTable/?reqid=19&step=2&isuri=1&categories=survey"
SOURCE = "U.S. Bureau of Economic Analysis"
MAX_AGE_S = 24 * 3600


def _date(period: str) -> str | None:
    if len(period) == 6 and period[4] == "Q" and period[5] in "1234":
        return f"{period[:4]}-{(int(period[5]) - 1) * 3 + 1:02d}-01"
    if len(period) == 7 and period[4] == "M":
        return f"{period[:4]}-{period[5:]}-01"
    if len(period) == 4 and period.isdigit():
        return f"{period}-01-01"
    return None


def series(series_id: str, start: date, http: Http, today: date | None = None) -> Series:
    key = require_key("bea")
    try:
        table, line, freq = series_id.split(":")
    except ValueError as exc:
        raise SourceError(f"not a BEA series id (table:line:frequency): {series_id!r}") from exc
    end = (today or date.today()).year
    query = urllib.parse.urlencode(
        {
            "UserID": key,
            "method": "GetData",
            "datasetname": "NIPA",
            "TableName": table,
            "Frequency": freq,
            "Year": ",".join(str(y) for y in range(start.year, end + 1)),
            "ResultFormat": "json",
        }
    )
    url = URL.format(query=query)
    body = http.get(url, provider="bea", max_age_s=MAX_AGE_S, secret=key)
    try:
        results = json.loads(body)["BEAAPI"]["Results"]
        rows = results["Data"]
    except (ValueError, KeyError, TypeError) as exc:
        http.forget(url, provider="bea", secret=key)
        raise SourceError(f"BEA returned no data for {series_id}") from exc
    obs = []
    for r in rows:
        if str(r.get("LineNumber")) != line:
            continue
        d = _date(str(r.get("TimePeriod") or ""))
        try:
            v = float(str(r.get("DataValue")).replace(",", ""))
        except ValueError:
            continue
        if d:
            obs.append(Obs(d, v))
    if not obs:
        raise SourceError(f"BEA has no observations for {series_id} since {start.year}")
    obs.sort(key=lambda o: o.date)
    return Series("bea", series_id, tuple(obs), PAGE_URL, SOURCE)
