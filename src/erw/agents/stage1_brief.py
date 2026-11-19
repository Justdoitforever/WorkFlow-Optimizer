"""Stage 1 agent: pre-fill the Research Brief from SEC EDGAR (blueprint 3.2, "scoping").

Identity fields (company name, ticker, CIK) come from EDGAR; dates and defaults are conventions the
analyst can change. The research question and decision criteria are left for the analyst: they are
judgment, not public data.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from erw.agents.base import AgentContext, register
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.domain.stages.stage1_brief import suggested_key_questions
from erw.ingest.company import CompanyProfile, lookup
from erw.ingest.sec import SUBMISSIONS_URL, SecClient, SecError, default_client

DEFAULT_DELIVERABLES = [
    "3-statement model",
    "Scenario analysis (base / upside / downside)",
    "DCF valuation",
    "Comparable-company multiples",
    "Investment memo",
]
AUTOFILL_NOTE = (
    "Auto-filled from SEC EDGAR (company name, ticker, CIK); as-of date, horizon, deadline and "
    "deliverables are defaults. Add your research question and decision criteria, then review."
)


def tidy_name(name: str) -> str:
    """EDGAR conformed names are upper case with suffixes like '/NEW'; make them readable."""
    base = name.split("/")[0].strip()
    if base.isupper():
        small = {"OF", "AND", "THE", "&"}
        base = " ".join(w if w in small or len(w) <= 2 else w.capitalize() for w in base.split())
        base = base.replace(" Of ", " of ").replace(" And ", " and ")
    return base


def brief_from_profile(profile: CompanyProfile, today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    return {
        "question": "",
        "company": {"name": tidy_name(profile.name), "ticker": profile.ticker, "cik": profile.cik},
        "as_of_date": today.isoformat(),
        "horizon": "12 months",
        "framing": "buy_side",
        "run_type": "new_idea",
        "deliverables": list(DEFAULT_DELIVERABLES),
        "decision_criteria": [],
        "deadline": (today + timedelta(days=14)).isoformat(),
        # starting key questions for a new idea; the analyst edits or replaces them before approval
        "key_questions": suggested_key_questions("new_idea"),
    }


class BriefAgent:
    """'Run agent' on Stage 1: looks up the ticker / CIK / name typed in the brief and proposes the
    company identity from EDGAR."""

    agent_id = "sec-edgar-brief"
    stage = StageId.BRIEF

    def __init__(self, client: SecClient | None = None) -> None:
        self.client = client

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        company = (ctx.current_payload or {}).get("company") or {}
        query = company.get("cik") or company.get("ticker") or company.get("name") or ""
        if not query:
            return []
        try:
            profile = lookup(self.client or default_client(), str(query))
        except SecError:
            return []
        if profile is None:
            return []
        value = {"name": tidy_name(profile.name), "ticker": profile.ticker, "cik": profile.cik}
        return [
            Proposal(
                agent_id=self.agent_id,
                target_path="company",
                proposed_value=value,
                rationale=(
                    f"EDGAR match for '{query}': {profile.name}, SIC {profile.sic} {profile.sic_description}"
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


register(BriefAgent())
