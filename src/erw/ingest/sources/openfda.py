"""openFDA (U.S. Food and Drug Administration): a drug company's approvals, from the Drugs@FDA endpoint
(``api.fda.gov/drug/drugsfda.json``). Keyless (1,000 requests a day); ``ERW_OPENFDA_API_KEY`` (free) raises
the limit.

Applications are matched by sponsor name. FDA abbreviates sponsor names ("VERTEX PHARMS INC"), so the
search asks for the first word of the company's name and each sponsor returned is then checked against the
whole name with FDA's abbreviations written out (:func:`sponsor_matches`). Approvals held by a unit with
another name are not found; the result says which sponsor names were counted.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import date

from erw.ingest.sources.base import Http, SourceError, api_key, core_name, same_company

URL = "https://api.fda.gov/drug/drugsfda.json?{query}"
PAGE_URL = "https://www.accessdata.fda.gov/scripts/cder/daf/index.cfm"
SOURCE = "openFDA Drugs@FDA, U.S. Food and Drug Administration"
MAX_AGE_S = 24 * 3600
PAGE = 100
MAX_PAGES = 20
YEARS = 3


# how Drugs@FDA shortens words in a sponsor's name
ABBREVIATIONS = {
    "pharms": "pharmaceuticals",
    "pharm": "pharmaceutical",
    "labs": "laboratories",
    "lab": "laboratory",
    "intl": "international",
    "theraps": "therapeutics",
    "therap": "therapeutics",
    "biopharm": "biopharma",
    "hlthcare": "healthcare",
    "prods": "products",
    "inds": "industries",
    "mfg": "manufacturing",
}


def sponsor_matches(sponsor: str, core: str) -> bool:
    """Whether a Drugs@FDA sponsor name is the company, with FDA's abbreviations written out."""
    words = [ABBREVIATIONS.get(w, w) for w in re.sub(r"[.,]", " ", sponsor.lower()).split()]
    return same_company(" ".join(words), core)


@dataclass(frozen=True)
class Approval:
    date: str  # ISO date of the original approval
    application: str  # "NDA021436", "BLA125514"
    brand: str
    ingredients: str
    kind: str  # NDA | BLA | ANDA (a generic)

    @property
    def url(self) -> str:
        digits = "".join(ch for ch in self.application if ch.isdigit())
        return f"{PAGE_URL}?event=overview.process&ApplNo={digits}"


@dataclass
class Approvals:
    company: str
    searched: str
    since: str
    applications: int = 0  # applications on file under the counted sponsor names
    recent: list[Approval] = field(default_factory=list)  # original approvals since ``since``, newest first
    sponsors: list[str] = field(default_factory=list)
    url: str = PAGE_URL
    source: str = SOURCE

    def new_drugs(self) -> list[Approval]:
        """Recent original approvals of new drugs and biologics (generics left out)."""
        return [a for a in self.recent if a.kind in ("NDA", "BLA")]


def approvals(company: str, http: Http, today: date | None = None) -> Approvals:
    """The company's FDA drug applications. Raises SourceError when openFDA cannot be read."""
    core = core_name(company)
    if not core:
        raise SourceError("no company name to search openFDA for")
    today = today or date.today()
    since = date(today.year - YEARS, today.month, 1).isoformat()
    out = Approvals(company=company, searched=core, since=since)
    key = api_key("openfda")
    sponsors: set[str] = set()
    first = re.sub(r"[^a-z0-9]", "", core.split()[0])
    if not first:
        raise SourceError(f"cannot search openFDA for the name {company!r}")
    for page in range(MAX_PAGES):
        # sponsor names are stored whole and in capitals: a prefix search on the first word finds them
        params = {
            "search": f"sponsor_name:{first.upper()}*",
            "limit": str(PAGE),
            "skip": str(page * PAGE),
        }
        if key:
            params["api_key"] = key
        url = URL.format(query=urllib.parse.urlencode(params))
        try:
            body = http.get(url, provider="openfda", max_age_s=MAX_AGE_S, secret=key)
        except SourceError as exc:
            if str(exc).startswith("HTTP 404"):  # openFDA answers 404 for "no matches"
                break
            raise
        try:
            data = json.loads(body)
            results = data["results"]
            total = int(data["meta"]["results"]["total"])
        except (ValueError, KeyError, TypeError) as exc:
            http.forget(url, provider="openfda", secret=key)
            raise SourceError("openFDA returned no result list") from exc
        for r in results:
            sponsor = str(r.get("sponsor_name") or "")
            if not sponsor_matches(sponsor, core):
                continue
            sponsors.add(sponsor)
            out.applications += 1
            app = str(r.get("application_number") or "")
            kind = "".join(ch for ch in app if ch.isalpha())
            products = r.get("products") or []
            for s in r.get("submissions") or []:
                d = str(s.get("submission_status_date") or "")
                if s.get("submission_type") != "ORIG" or s.get("submission_status") != "AP" or len(d) != 8:
                    continue
                iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
                if iso < since:
                    continue
                first = products[0] if products else {}
                names = sorted({str(i.get("name") or "") for i in first.get("active_ingredients") or []})
                out.recent.append(
                    Approval(
                        iso, app, str(first.get("brand_name") or ""), ", ".join(n for n in names if n), kind
                    )
                )
        if (page + 1) * PAGE >= total:
            break
    else:
        raise SourceError(f"openFDA lists more than {MAX_PAGES * PAGE} applications for {core!r}")
    out.recent.sort(key=lambda a: a.date, reverse=True)
    out.sponsors = sorted(sponsors)
    return out
