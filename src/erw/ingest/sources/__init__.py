"""Free, official data sources, one module per provider. Each allows automated access through a
documented API; none is a paid tier.

Series providers (``series(series_id, start, http) -> Series``):

========  =====================================================  ==========================================
provider  what                                                   key
========  =====================================================  ==========================================
fred      macro and industry series (St. Louis Fed)              optional ``ERW_FRED_API_KEY``
bls       prices, jobs, wages (Bureau of Labor Statistics)       optional ``ERW_BLS_API_KEY``
bts       airline traffic (Bureau of Transportation Statistics)  none
treasury  the daily par yield curve (U.S. Treasury)              none
nyfed     the federal funds rate and SOFR (New York Fed)         none
eia       energy prices (Energy Information Administration)      needs ``ERW_EIA_API_KEY`` (free)
bea       national accounts (Bureau of Economic Analysis)        needs ``ERW_BEA_API_KEY`` (free)
census    retail sales, orders (Census Bureau)                   needs ``ERW_CENSUS_API_KEY`` (free)
========  =====================================================  ==========================================

Company providers: :mod:`clinicaltrials` (a drug company's trials), :mod:`openfda` (its FDA approvals,
optional ``ERW_OPENFDA_API_KEY``) and :mod:`usaspending` (federal contract obligations), all keyless.

Which series belongs to which industry is data: the ``data_series`` table of the industry library, read by
:mod:`erw.ingest.data_series`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from erw.ingest.sources import bea, bls, bts, census, eia, fred, nyfed, treasury
from erw.ingest.sources.base import (
    KEYS,
    Http,
    MissingKey,
    Obs,
    Series,
    SourceError,
    api_key,
    default_http,
    usable,
)

SERIES_PROVIDERS: dict[str, Callable[[str, date, Http], Series]] = {
    "fred": fred.series,
    "bls": bls.series,
    "bts": bts.series,
    "eia": eia.series,
    "bea": bea.series,
    "census": census.series,
    "treasury": treasury.series,
    "nyfed": nyfed.series,
}
NAMES = {
    "fred": "FRED",
    "bls": "BLS",
    "bts": "BTS",
    "eia": "EIA",
    "bea": "BEA",
    "census": "Census Bureau",
    "openfda": "openFDA",
    "treasury": "U.S. Treasury",
    "nyfed": "New York Fed",
}


def key_status() -> list[dict[str, object]]:
    """Each provider's key: the variable, where to sign up, whether it is needed and whether it is set."""
    return [
        {
            "provider": p,
            "name": NAMES.get(p, p),
            "env": var,
            "signup": where,
            "required": req,
            "set": bool(api_key(p)),
        }
        for p, (var, where, req) in KEYS.items()
    ]


__all__ = [
    "KEYS",
    "NAMES",
    "SERIES_PROVIDERS",
    "Http",
    "MissingKey",
    "Obs",
    "Series",
    "SourceError",
    "api_key",
    "default_http",
    "key_status",
    "usable",
]
