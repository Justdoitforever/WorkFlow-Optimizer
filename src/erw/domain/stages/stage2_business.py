"""Stage 2: Understand the business and industry. Blueprint 1.1, 2.4."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from erw.domain.models import ClaimType, StageId, new_id
from erw.domain.stages.base import RuleCheck, StageSpec


def _item_id() -> str:
    return new_id("s2")


class SourceRef(BaseModel):
    """Where one Stage 2 item came from (blueprint 6.1 lineage, per item not per section).

    ``url`` opens the original (filing page, web page); ``locator`` and ``quote`` say where in it.
    User uploads have no URL: ``ref`` names the upload and ``quote`` holds the passage used."""

    source_id: str = Field(default_factory=lambda: new_id("src"))
    source_type: str = ""  # 10-K | 8-K | earnings_call | analyst_report | user_upload | url | industry_pack
    title: str = ""
    url: str = ""
    ref: str = ""  # accession number, upload name, pack id
    locator: str = ""  # e.g. "Item 1. Business > Competition"
    quote: str = ""
    published: str = ""  # filing / publication date
    claim_type: ClaimType = ClaimType.REPORTED_FACT


class Peer(BaseModel):
    ticker: str
    reason: str = ""
    name: str = ""
    origin: str = "user"  # suggested (agent, accepted) | user (added by the analyst)
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)
    # Who names it (erw.agents.stage2_peers). Empty on peers saved before the ranking existed: read
    # those with ``stage2_peers.stored_tier``, which works from ``sources``.
    tier: str = ""  # management | analyst | document | pack | user
    named_by: list[str] = Field(default_factory=list)  # "10-K Item 1 Competition", "UBS (2026-09-10)"
    relation: str = ""  # competitor | valuation_comp | both
    listed: bool = True  # False: private or not SEC-listed, so no valuation multiple (ticker is empty)
    priority: int = 0  # the agent's rank within the run that suggested it (1 = first)


class Kpi(BaseModel):
    name: str
    definition: str = ""
    source: str = ""
    unit: str = ""
    why: str = ""  # why it matters for this company / industry
    level: str = "company"  # industry | company
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)


class Driver(BaseModel):
    name: str
    definition: str = ""
    source: str = ""
    children: list[Driver] = Field(default_factory=list)
    kind: str = ""  # revenue | cost
    level: str = "industry"  # industry | company
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)


class ExternalFactor(BaseModel):
    factor: str
    sensitivity: str = ""
    direction: str = ""  # + / - / mixed
    category: str = ""  # macro | regulation | supply chain | competition | demand | ...
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)


class InternalFactor(BaseModel):
    """Company-controlled factors: strategy, capacity, concentration, management, capital allocation."""

    factor: str
    detail: str = ""
    category: str = ""
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)


class BusinessView(BaseModel):
    business_map: dict[str, Any] = Field(default_factory=dict)
    segments: list[dict[str, Any]] = Field(default_factory=list)
    peers: list[Peer] = Field(default_factory=list)
    peer_set_reason: str = ""  # required if fewer than 3 peers
    driver_tree: list[Driver] = Field(default_factory=list)
    kpis: list[Kpi] = Field(default_factory=list)
    external_factors: list[ExternalFactor] = Field(default_factory=list)
    internal_factors: list[InternalFactor] = Field(default_factory=list)
    industry_pack_id: str = ""
    # the industry modules matched to each segment and the fit check (erw.services.industry_fit.Fit as a
    # dict: modules [{segment, module_id, module, revenue_share, why, chosen_by}], coverage, flags)
    industry_fit: dict[str, Any] = Field(default_factory=dict)
    pack_overrides: list[dict[str, Any]] = Field(default_factory=list)
    moat: str = ""
    mgmt_governance: str = ""
    esg_material: list[str] = Field(default_factory=list)
    # FinBERT tone summaries of earnings calls (erw.nlp.finbert.TranscriptSentiment.summary), added
    # through accepted proposals; AI-generated, so read as context, never as reported fact
    earnings_call_sentiment: list[dict[str, Any]] = Field(default_factory=list)


def _walk(drivers: list[Driver]) -> list[Driver]:
    out = []
    for d in drivers:
        out.append(d)
        out.extend(_walk(d.children))
    return out


class BusinessStage(StageSpec):
    id = StageId.BUSINESS
    title = "2. Business & industry"
    summary = "Business map, peers, driver tree, KPIs, external factors and the industry pack."
    fields_in = "Brief, uploaded docs, URLs"
    approval_rule = "Every driver and KPI has a definition and a data source; 3+ peers or a stated reason."
    payload_model = BusinessView
    checks = (
        RuleCheck("Every driver has a definition and a data source", ("driver '",)),
        RuleCheck("Every KPI has a definition and a data source", ("kpi '",)),
        RuleCheck("3 or more peers, or a stated reason for fewer", ("peer set",)),
    )

    def rule_issues(self, model: BusinessView) -> list[str]:
        issues = []
        for d in _walk(model.driver_tree):
            if not d.definition or not d.source:
                issues.append(f"driver '{d.name}' needs a definition and a source")
        for k in model.kpis:
            if not k.definition or not k.source:
                issues.append(f"KPI '{k.name}' needs a definition and a source")
        if len(model.peers) < 3 and not model.peer_set_reason:
            issues.append("peer set needs 3 or more names or a stated reason")
        return issues
