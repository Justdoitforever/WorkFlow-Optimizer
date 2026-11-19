"""Stage 2 agent: public company profile from SEC EDGAR as a starting business map.

Only facts EDGAR states (industry code, listing, fiscal year end, recent filings) are proposed. Peers,
drivers, KPIs and moat stay with the analyst and their own sources (industry packs come later).
"""

from __future__ import annotations

from erw.agents.base import AgentContext, register
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.ingest.company import lookup
from erw.ingest.sec import SUBMISSIONS_URL, SecClient, SecError, default_client


class BusinessAgent:
    agent_id = "sec-edgar-profile"
    stage = StageId.BUSINESS

    def __init__(self, client: SecClient | None = None) -> None:
        self.client = client

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        company = ctx.input.effective().get("brief", {}).get("company", {})
        query = company.get("cik") or company.get("ticker") or company.get("name")
        if not query:
            return []
        try:
            profile = lookup(self.client or default_client(), str(query))
        except SecError:
            return []
        if profile is None:
            return []
        filings = [
            {"form": f.form, "filed": f.filed, "period": f.period, "accession": f.accession, "url": f.url}
            for f in profile.filings[:8]
        ]
        value = {
            "legal_name": profile.name,
            "industry_sic": f"{profile.sic} {profile.sic_description}".strip(),
            "exchanges": profile.exchanges,
            "fiscal_year_end": profile.fiscal_year_end,
            "state_of_incorporation": profile.state_of_incorporation,
            "filer_category": profile.filer_category,
            "edgar": profile.sec_url,
            "recent_filings": filings,
        }
        latest_10k = profile.latest("10-K", "20-F", "40-F")
        return [
            Proposal(
                agent_id=self.agent_id,
                target_path="business_map",
                proposed_value=value,
                rationale=(
                    "Company profile and recent filings from EDGAR. Read the latest annual report "
                    "(Item 1 Business, Item 1A Risk Factors) for products, customers and competitors."
                    + (
                        f" Latest: {latest_10k.form} filed {latest_10k.filed}, {latest_10k.url}"
                        if latest_10k
                        else ""
                    )
                ),
                evidence=[
                    Evidence(
                        source_type="sec_submissions",
                        ref=profile.cik,
                        locator=SUBMISSIONS_URL.format(cik=profile.cik),
                    )
                ],
                claim_type=ClaimType.REPORTED_FACT,
                confidence=0.95,
            )
        ]


register(BusinessAgent())
