"""USAspending.gov (U.S. Department of the Treasury): what the federal government obligated to a company
under contracts, by fiscal year, from the public API (``api.usaspending.gov``, keyless).

Recipients are matched by name: the search asks for the company's name and each returned recipient is then
checked against it (:func:`erw.ingest.sources.base.same_company`), so another company that merely shares a
word is not counted. A subsidiary registered under a different name is not found; the result lists the
recipient names counted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date

from erw.ingest.sources.base import Http, SourceError, core_name, same_company

URL = "https://api.usaspending.gov/api/v2/search/spending_by_category/recipient/"
PAGE_URL = "https://www.usaspending.gov/search"
SOURCE = "USAspending.gov, U.S. Department of the Treasury"
CONTRACTS = ["A", "B", "C", "D"]  # contract award types (not grants, loans or direct payments)
MAX_AGE_S = 7 * 86400
PAGE = 100
MAX_PAGES = 5


@dataclass
class Contracts:
    company: str
    searched: str
    by_year: dict[int, float] = field(default_factory=dict)  # federal fiscal year -> contract obligations, $
    recipients: list[str] = field(default_factory=list)  # the recipient names counted
    url: str = PAGE_URL
    source: str = SOURCE


def latest_fiscal_year(today: date) -> int:
    """The latest federal fiscal year that has ended (it runs October to September)."""
    return today.year if today.month >= 10 else today.year - 1


def _year(core: str, fy: int, http: Http) -> tuple[float, set[str]]:
    total, names = 0.0, set()
    for page in range(1, MAX_PAGES + 1):
        body_out = json.dumps(
            {
                "filters": {
                    "recipient_search_text": [core],
                    "award_type_codes": CONTRACTS,
                    "time_period": [{"start_date": f"{fy - 1}-10-01", "end_date": f"{fy}-09-30"}],
                },
                "limit": PAGE,
                "page": page,
            },
            sort_keys=True,
        ).encode()
        body = http.get(URL, provider="usaspending", max_age_s=MAX_AGE_S, data=body_out)
        try:
            data = json.loads(body)
            results = data["results"]
        except (ValueError, KeyError, TypeError) as exc:
            http.forget(URL, provider="usaspending", data=body_out)
            raise SourceError("USAspending returned no result list") from exc
        for r in results:
            name = str(r.get("name") or "")
            if same_company(name, core) and r.get("amount") is not None:
                total += float(r["amount"])
                names.add(name)
        if not (data.get("page_metadata") or {}).get("hasNext"):
            return total, names
    return total, names  # recipients are listed largest first: the pages read hold the bulk


def contracts(company: str, http: Http, today: date | None = None, years: int = 2) -> Contracts:
    """Contract obligations to the company in the latest ``years`` fiscal years. Raises SourceError."""
    core = core_name(company)
    if not core:
        raise SourceError("no company name to search USAspending for")
    out = Contracts(company=company, searched=core)
    last = latest_fiscal_year(today or date.today())
    names: set[str] = set()
    for fy in range(last - years + 1, last + 1):
        amount, got = _year(core, fy, http)
        out.by_year[fy] = amount
        names |= got
    out.recipients = sorted(names)
    return out
