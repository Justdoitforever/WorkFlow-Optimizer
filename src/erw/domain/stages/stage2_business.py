"""Stage 2: Understand the business and industry. Blueprint 1.1, 2.4."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from erw.domain.models import StageId
from erw.domain.stages.base import StageSpec


class Peer(BaseModel):
    ticker: str
    reason: str = ""


class Kpi(BaseModel):
    name: str
    definition: str = ""
    source: str = ""
    unit: str = ""


class Driver(BaseModel):
    name: str
    definition: str = ""
    source: str = ""
    children: list[Driver] = Field(default_factory=list)


class ExternalFactor(BaseModel):
    factor: str
    sensitivity: str = ""
    direction: str = ""  # + / - / mixed


class BusinessView(BaseModel):
    business_map: dict[str, Any] = Field(default_factory=dict)
    segments: list[dict[str, Any]] = Field(default_factory=list)
    peers: list[Peer] = Field(default_factory=list)
    peer_set_reason: str = ""  # required if fewer than 3 peers
    driver_tree: list[Driver] = Field(default_factory=list)
    kpis: list[Kpi] = Field(default_factory=list)
    external_factors: list[ExternalFactor] = Field(default_factory=list)
    industry_pack_id: str = ""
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
