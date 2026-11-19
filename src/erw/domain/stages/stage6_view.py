"""Stage 6: Form and explain the view. Blueprint 1.1, 2.4, 6.2."""

from __future__ import annotations

from pydantic import BaseModel, Field

from erw.domain.models import ClaimType, StageId
from erw.domain.stages.base import StageSpec

DEFAULT_DISCLAIMER = (
    "Personal research for educational purposes only. Not investment advice and not an offer "
    "to buy or sell any security."
)


class Claim(BaseModel):
    text: str
    claim_type: ClaimType = ClaimType.AI_GENERATED
    evidence_ids: list[str] = Field(default_factory=list)
    object_refs: list[str] = Field(default_factory=list)  # approved stage outputs / model objects


class Catalyst(BaseModel):
    event: str
    date: str = ""


class ViewOutput(BaseModel):
    market_view: str = ""  # consensus if available, else what the reverse DCF implies
    variant_view: str = ""
    rating_or_conviction: str = ""
    price_target: float | None = None
    fair_value_range: tuple[float, float] | None = None
    position_size: str = ""  # buy-side framing
    catalysts: list[Catalyst] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    thesis_breaks: list[str] = Field(default_factory=list)
    kpis_to_monitor: list[str] = Field(default_factory=list)
    premortem: str = ""
    claims: list[Claim] = Field(default_factory=list)
    report_doc: str = ""  # markdown
    disclaimer: str = DEFAULT_DISCLAIMER


class ViewStage(StageSpec):
    id = StageId.VIEW
    title = "6. View & report"
    summary = "Recommendation, catalysts, risks, pre-mortem and a report drafted only from approved evidence."
    fields_in = "All approved outputs, consensus (optional)"
    approval_rule = (
        "Zero claims without evidence; every number traces to an approved object; disclaimer present."
    )
    payload_model = ViewOutput

    def rule_issues(self, model: ViewOutput) -> list[str]:
        issues = []
        for i, c in enumerate(model.claims):
            if c.claim_type == ClaimType.AI_GENERATED:
                issues.append(f"claim {i + 1} is still AI-generated; accept it with a claim type")
            elif c.claim_type != ClaimType.ANALYST_JUDGMENT and not (c.evidence_ids or c.object_refs):
                issues.append(f"claim {i + 1} has no evidence: '{c.text[:60]}'")
        if not model.disclaimer.strip():
            issues.append("disclaimer missing")
        return issues
