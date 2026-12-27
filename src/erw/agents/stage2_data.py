"""Stage 2 agent: free, official data for the company's industry, each item with its source.

Runs after Stage 2's main agent and proposes:

* ``external_factors[]``: one per macro or industry series the industry library maps to the company's
  industry (:mod:`erw.ingest.data_series`: jet fuel and passengers for an airline, the yield curve and
  loan growth for a bank, retail sales for a retailer, a generic macro set for every company). The
  factor's ``sensitivity`` is the reading (current value, change from a year earlier, three-month trend)
  and ``series`` keeps the numbers, the series id, the observation date and the URL, so Stage 4 can use
  the accepted reading as a driver reference and the Stage 6 draft can quote it;
* ``internal_factors[]``: per-company public records where the library says they apply: a drug company's
  active trials (ClinicalTrials.gov) and recent approvals (openFDA), a government contractor's federal
  contract obligations (USAspending.gov, only when material against revenue).

A series or record that cannot be read gives no proposal and a note naming the source and the reason
(including the free API key a provider needs, if that is why). What does not apply to the industry is not
asked for. Nothing is guessed: a record is matched to the company by name and the names counted are listed.
"""

from __future__ import annotations

import os
from datetime import date
from typing import Any

from erw.agents.base import AgentContext, register_extra
from erw.agents.stage2_research import evidence
from erw.domain.models import ClaimType, Proposal, StageId
from erw.domain.stages.stage2_business import ExternalFactor, InternalFactor, SourceRef
from erw.ingest import data_series as ds
from erw.ingest.sources import Http, SourceError, clinicaltrials, openfda, usaspending

SOURCE_TYPE = "public_data"
PHASE_NAMES = {"PHASE3": "Phase 3", "PHASE2": "Phase 2", "PHASE1": "Phase 1", "PHASE4": "Phase 4"}


def enabled() -> bool:
    """ERW_PUBLIC_DATA=0 turns the agent off (the tests do: no test reaches the network)."""
    return os.environ.get("ERW_PUBLIC_DATA", "1").strip() != "0"


def _money(v: float) -> str:
    return f"${v / 1e9:,.1f} billion" if abs(v) >= 1e9 else f"${v / 1e6:,.0f} million"


def series_source(r: ds.Reading) -> SourceRef:
    return SourceRef(
        source_type=SOURCE_TYPE,
        title=f"{r.source}: {r.label}",
        url=r.url,
        ref=f"{r.provider}:{r.series_id}",
        locator=f"Series {r.series_id}, observation {r.date}",
        quote=r.text,
        published=r.date,
        claim_type=ClaimType.REPORTED_FACT,
    )


def factor_of(r: ds.Reading) -> ExternalFactor:
    return ExternalFactor(
        factor=r.factor,
        sensitivity=r.short[0].upper() + r.short[1:],
        direction=r.direction,
        category=r.category,
        series={
            "key": r.key,
            "provider": r.provider,
            "series_id": r.series_id,
            "label": r.label,
            "value": r.value,
            "date": r.date,
            "period": r.period,
            "change_1y": r.change_1y,
            "change_3m": r.change_3m,
            "change_unit": r.change_unit,
            "trend": r.trend,
            "url": r.url,
            "source": r.source,
            "anchor": r.anchor,
        },
        sources=[series_source(r)],
    )


class DataAgent:
    agent_id = "stage2-data"
    stage = StageId.BUSINESS
    # a re-run recognises a factor by its name, so a newer reading updates the proposal still waiting
    item_keys = {"external_factors": ("factor",), "internal_factors": ("factor",)}

    def __init__(self, client: Any = None, http: Http | None = None, today: date | None = None) -> None:
        self.client, self.http, self.today = client, http, today

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        if not enabled():
            return []
        notes: list[str] = []
        props = self.run(ctx.input.effective().get("brief", {}), ctx.current_payload or {}, notes)
        ctx.notes.extend(notes)
        return props

    # ------------------------------------------------------------------ the company
    def _company(self, brief: dict[str, Any], notes: list[str]) -> tuple[str, str, str]:
        """(name, cik, sic) from the brief and SEC EDGAR; sic is "" when EDGAR could not be read."""
        company = brief.get("company") or {}
        name = str(company.get("name") or "").strip()
        query = str(company.get("cik") or company.get("ticker") or "").strip()
        if not query:
            return name, "", ""
        try:
            client = self.client
            if client is None:
                from erw.ingest.sec import default_client

                client = self.client = default_client()
            match = client.resolve(query)
            if match is None:
                raise SourceError(f"no EDGAR company matches {query!r}")
            sub = client.submissions(match.cik)
            return name or str(sub.get("name") or ""), str(match.cik), str(sub.get("sic") or "")
        except Exception as exc:  # noqa: BLE001 - reported; the industry is then taken from Stage 2 only
            notes.append(
                f"Public data: could not read the company's SIC code from SEC EDGAR ({type(exc).__name__}: "
                f"{exc}); the industry was taken from Stage 2's industry pack only."
            )
            return name, "", ""

    def _revenue(self, cik: str) -> float | None:
        """Latest fiscal-year revenue from SEC XBRL, or None when it cannot be read."""
        if not cik or self.client is None:
            return None
        try:
            from erw.ingest.xbrl import extract

            facts = extract(self.client.companyfacts(cik), years=1, quarters=0)
            rev = [f for f in facts if f.key == "revenue" and f.period_type == "FY"]
            return rev[-1].value if rev else None
        except Exception:  # noqa: BLE001 - the share of revenue is then left out, not guessed
            return None

    # ------------------------------------------------------------------ run
    def run(self, brief: dict[str, Any], payload: dict[str, Any], notes: list[str]) -> list[Proposal]:
        from erw.services.esg_governance import industry_modules

        http = self.http
        if http is None:
            from erw.ingest.sources import default_http

            http = self.http = default_http()
        name, cik, sic = self._company(brief, notes)
        mods = industry_modules(payload, sic)
        ids = [m.id for m in mods]
        industry = " and ".join(m.label for m in mods)
        fit = (payload.get("industry_fit") or {}).get("modules")
        known = bool(sic or payload.get("industry_pack_id") or fit)
        if not known:
            notes.append(
                "Public data: the company's industry is not known yet (no SIC code, no industry pack), so "
                "only the general macro series were read."
            )
        props: list[Proposal] = []
        have = {
            str(f.get("factor") or "").lower(): f
            for f in payload.get("external_factors") or []
            if isinstance(f, dict)
        }
        found, problems = ds.readings(ids, http, self.today)
        for r in found:
            old = have.get(r.factor.lower())
            if old is not None:
                old_date = str((old.get("series") or {}).get("date") or "")
                if old_date and old_date != r.date:
                    notes.append(
                        f"Public data: {r.factor} is in Stage 2 with the reading of {old_date}; the latest: "
                        f"{r.short}. Delete the factor and run the agent again to take the new reading."
                    )
                continue
            rationale = r.definition or r.label
            if r.anchor:
                rationale += f" Reference point for Stage 4: {r.anchor[0].lower() + r.anchor[1:]}"
            props.append(self._proposal("external_factors[]", factor_of(r), rationale))
        if problems:
            notes.append("Public data, not read (nothing proposed for these): " + " ".join(problems))
        have_internal = {
            str(f.get("factor") or "").lower()
            for f in payload.get("internal_factors") or []
            if isinstance(f, dict)
        }
        for key, cfg in (ds.company_data(ids) if known else {}).items():
            if not name:
                notes.append(f"Public data: no company name in the brief to look up {cfg.get('label', key)}.")
                continue
            try:
                item = getattr(self, f"_{key}")(name, cik, cfg, http, notes)
            except SourceError as exc:
                notes.append(f"Public data: {cfg.get('label', key)} not read ({exc}); nothing proposed.")
                continue
            if item is not None and item.factor.lower() not in have_internal:
                why = f"{cfg.get('why', '')} Applies to {industry}.".strip()
                props.append(self._proposal("internal_factors[]", item, why))
        return props

    def _proposal(self, target: str, item: Any, rationale: str) -> Proposal:
        return Proposal(
            agent_id=self.agent_id,
            target_path=target,
            proposed_value=item.model_dump(mode="json"),
            rationale=rationale,
            evidence=[evidence(s) for s in item.sources],
            claim_type=ClaimType.REPORTED_FACT,
            confidence=0.8,
        )

    # ------------------------------------------------------------------ per-company records
    def _clinical_trials(
        self, name: str, cik: str, cfg: dict[str, Any], http: Http, notes: list[str]
    ) -> InternalFactor | None:
        p = clinicaltrials.pipeline(name, http, self.today)
        if not p.trials:
            notes.append(
                f"Public data: ClinicalTrials.gov returned no active trial whose lead sponsor's name starts "
                f"with '{p.searched}' (trials run under another name are not found); nothing proposed."
            )
            return None
        phases = p.by_phase()
        mix = ", ".join(
            f"{phases[k]} in {PHASE_NAMES[k]}" for k in ("PHASE3", "PHASE2", "PHASE1") if phases[k]
        )
        detail = (
            f"{len(p.trials)} active trials led by {', '.join(p.sponsors)}"
            + (f": {mix}" if mix else "")
            + f" (ClinicalTrials.gov, {p.as_of})."
        )
        nxt = p.next_readouts()
        if nxt:
            detail += " Next Phase 3 primary completions: " + "; ".join(
                f"{t.title} ({t.nct}, {t.completion})" for t in nxt
            )
            detail += "."
        sources = [
            SourceRef(
                source_type=SOURCE_TYPE,
                title=f"{p.source}: active trials, lead sponsor {p.searched}",
                url=p.url,
                ref=f"clinicaltrials:{p.searched}",
                locator=f"Lead sponsor search, {p.as_of}",
                quote=detail[:500],
                published=p.as_of,
            )
        ] + [
            SourceRef(
                source_type=SOURCE_TYPE,
                title=f"ClinicalTrials.gov {t.nct}: {t.title}"[:200],
                url=t.url,
                ref=t.nct,
                locator=f"{PHASE_NAMES.get(t.phase, t.phase)}, primary completion {t.completion}",
                quote=t.title,
                published=p.as_of,
            )
            for t in nxt
        ]
        return InternalFactor(factor="Clinical pipeline", detail=detail, category="pipeline", sources=sources)

    def _fda_approvals(
        self, name: str, cik: str, cfg: dict[str, Any], http: Http, notes: list[str]
    ) -> InternalFactor | None:
        a = openfda.approvals(name, http, self.today)
        new = a.new_drugs()
        if not new:
            notes.append(
                f"Public data: openFDA lists no original new-drug or biologic approval since {a.since} "
                f"under a sponsor name starting with '{a.searched}'"
                + (f" ({a.applications} application(s) on file)" if a.applications else "")
                + "; approvals held by a unit with another name are not found. Nothing proposed."
            )
            return None
        listed = "; ".join(
            f"{x.brand.title()}" + (f" ({x.ingredients.lower()})" if x.ingredients else "") + f", {x.date}"
            for x in new[:8]
        )
        detail = (
            f"{len(new)} new drug or biologic approval{'s' if len(new) != 1 else ''} since {a.since} "
            f"(Drugs@FDA, sponsor {', '.join(a.sponsors)}): {listed}."
        )
        sources = [
            SourceRef(
                source_type=SOURCE_TYPE,
                title=f"{a.source}: {x.application} {x.brand}".strip(),
                url=x.url,
                ref=x.application,
                locator=f"Original approval {x.date}",
                quote=f"{x.brand} ({x.ingredients}) approved {x.date}",
                published=x.date,
            )
            for x in new[:8]
        ]
        return InternalFactor(
            factor="Recent FDA approvals", detail=detail, category="pipeline", sources=sources
        )

    def _federal_contracts(
        self, name: str, cik: str, cfg: dict[str, Any], http: Http, notes: list[str]
    ) -> InternalFactor | None:
        c = usaspending.contracts(name, http, self.today)
        years = sorted(c.by_year)
        latest = c.by_year[years[-1]] if years else 0.0
        if not c.recipients or latest <= 0:
            notes.append(
                f"Public data: USAspending.gov lists no federal contract recipient whose name starts with "
                f"'{c.searched}' for fiscal {years[-1] if years else ''}; nothing proposed."
            )
            return None
        revenue = self._revenue(cik)
        min_share, min_amount = float(cfg.get("min_revenue_share") or 0), float(cfg.get("min_amount") or 0)
        if revenue and latest / revenue < min_share:
            notes.append(
                f"Public data: federal contract obligations of {_money(latest)} in fiscal {years[-1]} are "
                f"{latest / revenue:.1%} of revenue, under {min_share:.0%}: not a material customer, "
                "left out."
            )
            return None
        if not revenue and latest < min_amount:
            notes.append(
                f"Public data: federal contract obligations of {_money(latest)} in fiscal {years[-1]} are "
                f"under {_money(min_amount)} and revenue could not be read to size them: left out."
            )
            return None
        detail = f"Federal contract obligations of {_money(latest)} in fiscal {years[-1]}"
        prior = c.by_year.get(years[-1] - 1)
        if prior and prior > 0:
            ch = latest / prior - 1
            move = "up" if ch >= 0 else "down"
            detail += f", {move} {abs(ch):.0%} from {_money(prior)} in fiscal {years[-1] - 1}"
        if revenue:
            detail += f"; equal to about {latest / revenue:.0%} of the latest fiscal year's revenue"
        detail += (
            f" (USAspending.gov; obligations are amounts the government committed in the year, not revenue "
            f"recognised). Recipients counted: {', '.join(c.recipients[:6])}"
            + (f" and {len(c.recipients) - 6} more" if len(c.recipients) > 6 else "")
            + "."
        )
        src = SourceRef(
            source_type=SOURCE_TYPE,
            title=f"{c.source}: contract obligations, recipient {c.searched}",
            url=c.url,
            ref=f"usaspending:{c.searched}",
            locator=f"Contracts (award types A-D), fiscal {years[0]} to {years[-1]}",
            quote=detail[:500],
            published=f"{years[-1]}-09-30",
        )
        return InternalFactor(
            factor="Federal contract revenue", detail=detail, category="concentration", sources=[src]
        )


register_extra(DataAgent())
