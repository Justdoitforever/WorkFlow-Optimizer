"""Coverage: Coverage -> Industry -> Company (blueprint 1.1 "After approval", 2.2 G, 6.6).

A run whose Stage 6 output is APPROVED is a completed run. For each company (ticker):

* the master valuation model is the model of its latest completed run; earlier completed runs are
  earlier master-model versions (v1, v2, ...), so updating the model means running the process again;
* every completed run also produces one research report. Reports are never overwritten: each is kept
  in the archive, dated by its Stage 6 approval and pinned to the model version it came from.

Everything here reads the frozen approved stage outputs; nothing is recalculated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from erw.domain.models import ResearchRun, StageId, Status
from erw.services.repository import Repository

UNCLASSIFIED = "Unclassified"

# Industry pack ids -> display names. Unknown ids are title-cased.
PACK_NAMES = {
    "semis_accelerated_compute": "Semiconductors",
    "semiconductors": "Semiconductors",
    "consumer_staples_retail": "Consumer Staples Retail",
    "retail": "Retail",
    "saas": "Software (SaaS)",
    "banks": "Banks",
    "reits": "REITs",
    "energy_ep": "Energy (E&P)",
}


@dataclass
class CompletedRun:
    run: ResearchRun
    approved_at: datetime | None
    approved_by: str
    payloads: dict[StageId, dict[str, Any]]  # approved payload per stage
    output_ids: dict[StageId, str]
    model_version: int = 0  # set per company, 1 = first master model

    @property
    def brief(self) -> dict[str, Any]:
        return self.payloads.get(StageId.BRIEF, {})

    @property
    def view(self) -> dict[str, Any]:
        return self.payloads.get(StageId.VIEW, {})

    @property
    def report_title(self) -> str:
        doc = (self.view.get("report_doc") or "").strip()
        first = doc.splitlines()[0].lstrip("# ").strip() if doc else ""
        return first or self.run.title


@dataclass
class Company:
    ticker: str
    name: str
    cik: str
    industry: str
    runs: list[CompletedRun] = field(default_factory=list)  # oldest first

    @property
    def master(self) -> CompletedRun:
        return self.runs[-1]

    @property
    def reports(self) -> list[CompletedRun]:
        """Report archive, newest first."""
        return list(reversed(self.runs))


def industry_of(business: dict[str, Any]) -> str:
    """Industry for grouping: the Stage 2 industry pack, else the SEC SIC description, else Unclassified."""
    pack = (business.get("industry_pack_id") or "").strip()
    if pack:
        from erw.ingest import industry_library as lib

        module = lib.module_by_id(pack)  # the industry library names every current pack
        if module is not None:
            return module.label
        return PACK_NAMES.get(pack, pack.replace("_", " ").title())  # retired pack ids in older runs
    profile = business.get("business_map") or {}
    sic = str(profile.get("industry_sic") or business.get("industry_sic") or "").strip()
    if sic:
        # "3674 SEMICONDUCTORS & RELATED DEVICES" -> "Semiconductors & Related Devices"
        parts = sic.split(" ", 1)
        return (parts[1] if parts[0].isdigit() and len(parts) > 1 else sic).title()
    return UNCLASSIFIED


def _completed(repo: Repository, run: ResearchRun) -> CompletedRun | None:
    view_row = repo.latest(run.run_id, StageId.VIEW)
    if view_row is None or view_row.status != Status.APPROVED.value:
        return None
    payloads, ids = {}, {}
    for s in StageId:
        row = repo.approved(run.run_id, s)
        if row is not None:
            payloads[s] = row.payload_json
            ids[s] = row.output_id
    return CompletedRun(
        run=run,
        approved_at=view_row.approved_at,
        approved_by=view_row.approved_by or "",
        payloads=payloads,
        output_ids=ids,
    )


def completed_runs(session_factory: sessionmaker[Session]) -> list[ResearchRun]:
    """Runs whose Stage 6 is approved (kept for callers that only need the runs)."""
    return [c.run for c in _all_completed(session_factory)]


def _all_completed(session_factory: sessionmaker[Session]) -> list[CompletedRun]:
    with session_factory() as s:
        repo = Repository(s)
        done = [c for run in repo.list_runs() if (c := _completed(repo, run)) is not None]
    return sorted(done, key=lambda c: (c.approved_at or datetime.min, c.run.created_at))


def companies(session_factory: sessionmaker[Session]) -> list[Company]:
    """Covered companies with their completed runs (oldest first), sorted by industry then ticker."""
    by_ticker: dict[str, Company] = {}
    for c in _all_completed(session_factory):
        company = c.brief.get("company") or {}
        ticker = (company.get("ticker") or c.run.ticker or "-").upper()
        co = by_ticker.get(ticker)
        if co is None:
            co = by_ticker[ticker] = Company(
                ticker=ticker,
                name=company.get("name") or ticker,
                cik=company.get("cik") or "",
                industry=UNCLASSIFIED,
            )
        co.runs.append(c)
        c.model_version = len(co.runs)
        # the latest completed run decides the name and industry shown
        co.name = company.get("name") or co.name
        co.cik = company.get("cik") or co.cik
        co.industry = industry_of(c.payloads.get(StageId.BUSINESS, {}))
    return sorted(by_ticker.values(), key=lambda co: (co.industry == UNCLASSIFIED, co.industry, co.ticker))


def by_industry(session_factory: sessionmaker[Session]) -> dict[str, list[Company]]:
    out: dict[str, list[Company]] = {}
    for co in companies(session_factory):
        out.setdefault(co.industry, []).append(co)
    return out


def company(session_factory: sessionmaker[Session], ticker: str) -> Company | None:
    return next((co for co in companies(session_factory) if co.ticker == ticker.upper()), None)
