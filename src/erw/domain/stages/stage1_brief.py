"""Stage 1: Define the question (Research Brief). Blueprint 1.1, 2.4."""

from __future__ import annotations

from pydantic import BaseModel, Field

from erw.domain.models import Framing, RunType, StageId
from erw.domain.stages.base import StageSpec


class Company(BaseModel):
    name: str = ""
    ticker: str = ""
    cik: str = ""


class ResearchBrief(BaseModel):
    question: str = ""
    company: Company = Field(default_factory=Company)
    as_of_date: str = ""  # YYYY-MM-DD
    horizon: str = ""  # e.g. "12 months"
    framing: Framing = Framing.BUY_SIDE
    run_type: RunType = RunType.NEW_IDEA
    deliverables: list[str] = Field(default_factory=list)
    decision_criteria: list[str] = Field(default_factory=list)  # what would make me buy / sell
    deadline: str = ""


class BriefStage(StageSpec):
    id = StageId.BRIEF
    title = "1. Research brief"
    summary = "Decide what the research is for and turn it into a structured, editable brief."
    fields_in = "Chat, trigger event, coverage context"
    approval_rule = "All fields filled; at least 2 measurable decision criteria."
    payload_model = ResearchBrief

    def rule_issues(self, model: ResearchBrief) -> list[str]:
        issues = []
        for name in ("question", "as_of_date", "horizon", "deadline"):
            if not getattr(model, name):
                issues.append(f"{name} is empty")
        if not model.company.ticker and not model.company.cik:
            issues.append("company needs a ticker or CIK")
        if not model.deliverables:
            issues.append("deliverables is empty")
        if len([c for c in model.decision_criteria if c.strip()]) < 2:
            issues.append("need at least 2 decision criteria")
        return issues
