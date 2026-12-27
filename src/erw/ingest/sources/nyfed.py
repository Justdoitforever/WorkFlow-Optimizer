"""Federal Reserve Bank of New York: the reference rates it publishes, from the Markets Data API
(``markets.newyorkfed.org/api``, keyless). A series id is a rate: ``effr`` (the effective federal funds
rate), ``obfr`` (unsecured), or ``sofr`` (secured).
"""

from __future__ import annotations

import json
from datetime import date

from erw.ingest.sources.base import Http, Obs, Series, SourceError

URL = "https://markets.newyorkfed.org/api/rates/{kind}/{rate}/search.json?startDate={start}&endDate={end}"
PAGE_URL = "https://www.newyorkfed.org/markets/reference-rates/{rate}"
SOURCE = "Federal Reserve Bank of New York, reference rates"
KINDS = {"effr": "unsecured", "obfr": "unsecured", "sofr": "secured"}
MAX_AGE_S = 12 * 3600


def series(series_id: str, start: date, http: Http, today: date | None = None) -> Series:
    rate = series_id.lower()
    if rate not in KINDS:
        raise SourceError(f"not a New York Fed rate (effr, obfr, sofr): {series_id!r}")
    end = today or date.today()
    url = URL.format(kind=KINDS[rate], rate=rate, start=start.isoformat(), end=end.isoformat())
    body = http.get(url, provider="nyfed", max_age_s=MAX_AGE_S)
    try:
        rows = json.loads(body)["refRates"]
        obs = sorted(
            (Obs(str(r["effectiveDate"]), float(r["percentRate"])) for r in rows if "percentRate" in r),
            key=lambda o: o.date,
        )
    except (ValueError, KeyError, TypeError) as exc:
        http.forget(url, provider="nyfed")
        raise SourceError(f"the New York Fed returned no rates for {series_id}") from exc
    if not obs:
        raise SourceError(f"the New York Fed has no {series_id} rates since {start.isoformat()}")
    return Series("nyfed", rate, tuple(obs), PAGE_URL.format(rate=rate), SOURCE)
