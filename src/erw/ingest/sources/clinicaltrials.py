"""ClinicalTrials.gov (U.S. National Library of Medicine): a drug company's active trials by phase, from
API v2 (``clinicaltrials.gov/api/v2/studies``, keyless).

Trials are matched by lead sponsor: the search asks for the company's name and every returned trial's lead
sponsor is then checked against it (:func:`erw.ingest.sources.base.same_company`), so a trial of another
sponsor that merely mentions the company is not counted. Trials a subsidiary runs under a different name
are not found; the result says which sponsor names were counted.
"""

from __future__ import annotations

import json
import urllib.parse
from dataclasses import dataclass, field
from datetime import date

from erw.ingest.sources.base import Http, SourceError, core_name, same_company

URL = "https://clinicaltrials.gov/api/v2/studies?{query}"
PAGE_URL = "https://clinicaltrials.gov/search?{query}"
SOURCE = "ClinicalTrials.gov, U.S. National Library of Medicine"
ACTIVE = ("RECRUITING", "ACTIVE_NOT_RECRUITING", "ENROLLING_BY_INVITATION", "NOT_YET_RECRUITING")
PHASES = ("PHASE1", "PHASE2", "PHASE3", "PHASE4")
MAX_AGE_S = 24 * 3600
MAX_PAGES = 5


@dataclass(frozen=True)
class Trial:
    nct: str
    title: str
    phase: str  # the latest phase the trial covers: PHASE1 .. PHASE4, or "" (not a phased drug trial)
    status: str
    completion: str  # primary completion date, as registered ("2027-03" or "2027-03-31")
    sponsor: str

    @property
    def url(self) -> str:
        return f"https://clinicaltrials.gov/study/{self.nct}"


@dataclass
class Pipeline:
    company: str
    searched: str
    as_of: str
    trials: list[Trial] = field(default_factory=list)  # active trials the company leads
    sponsors: list[str] = field(default_factory=list)  # the lead-sponsor names counted
    other_sponsors: int = 0  # returned trials led by someone else (left out)
    url: str = ""
    source: str = SOURCE

    def by_phase(self) -> dict[str, int]:
        return {p: sum(1 for t in self.trials if t.phase == p) for p in PHASES}

    def next_readouts(self, n: int = 5) -> list[Trial]:
        """Phase 3 trials with the nearest primary completion dates from ``as_of`` on."""
        late = [t for t in self.trials if t.phase == "PHASE3" and t.completion >= self.as_of[:7]]
        return sorted(late, key=lambda t: t.completion)[:n]


def pipeline(company: str, http: Http, today: date | None = None) -> Pipeline:
    """The company's active trials. Raises SourceError when ClinicalTrials.gov cannot be read."""
    core = core_name(company)
    if not core:
        raise SourceError("no company name to search ClinicalTrials.gov for")
    out = Pipeline(company=company, searched=core, as_of=(today or date.today()).isoformat())
    out.url = PAGE_URL.format(query=urllib.parse.urlencode({"lead": core, "aggFilters": "status:rec act"}))
    token = ""
    for _ in range(MAX_PAGES):
        params = {
            "query.lead": core,
            "filter.overallStatus": "|".join(ACTIVE),
            "pageSize": "1000",
            "fields": "NCTId,BriefTitle,Phase,LeadSponsorName,OverallStatus,PrimaryCompletionDate",
        }
        if token:
            params["pageToken"] = token
        url = URL.format(query=urllib.parse.urlencode(params))
        body = http.get(url, provider="clinicaltrials", max_age_s=MAX_AGE_S)
        try:
            data = json.loads(body)
            studies = data["studies"]
        except (ValueError, KeyError, TypeError) as exc:
            http.forget(url, provider="clinicaltrials")
            raise SourceError("ClinicalTrials.gov returned no study list") from exc
        for s in studies:
            p = s.get("protocolSection") or {}
            sponsor = str(((p.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name"))
            if not same_company(sponsor, core):
                out.other_sponsors += 1
                continue
            phases = [x for x in (p.get("designModule") or {}).get("phases") or [] if x in PHASES]
            status = p.get("statusModule") or {}
            ident = p.get("identificationModule") or {}
            out.trials.append(
                Trial(
                    nct=str(ident.get("nctId") or ""),
                    title=str(ident.get("briefTitle") or ""),
                    phase=max(phases) if phases else "",
                    status=str(status.get("overallStatus") or ""),
                    completion=str((status.get("primaryCompletionDateStruct") or {}).get("date") or ""),
                    sponsor=sponsor,
                )
            )
        token = str(data.get("nextPageToken") or "")
        if not token:
            break
    else:
        raise SourceError(f"ClinicalTrials.gov lists more than {MAX_PAGES * 1000} trials for {core!r}")
    out.sponsors = sorted({t.sponsor for t in out.trials})
    return out
