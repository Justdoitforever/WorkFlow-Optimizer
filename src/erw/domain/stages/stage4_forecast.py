"""Stage 4: Forecast performance. Blueprint 1.1, 2.4, 4.1-4.5."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from erw.domain.models import StageId
from erw.domain.stages.base import StageSpec


class Assumption(BaseModel):
    driver: str
    case: str = "base"
    values: dict[str, float] = Field(default_factory=dict)  # period -> value
    rationale: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    is_outlier: bool = False  # far outside history or peers
    outlier_justification: str = ""


class ForecastView(BaseModel):
    assumptions: list[Assumption] = Field(default_factory=list)
    schedules: dict[str, Any] = Field(default_factory=dict)
    statements: dict[str, Any] = Field(default_factory=dict)  # case -> {IS, BS, CF}
    case_weights: dict[str, float] = Field(default_factory=dict)
    guidance_track: list[dict[str, Any]] = Field(default_factory=list)
    model_checks: dict[str, bool] = Field(default_factory=dict)


class ForecastStage(StageSpec):
    id = StageId.FORECAST
    title = "4. Forecast"
    summary = "Driver-based integrated forecast with base, upside and downside cases."
    fields_in = "Approved history, industry pack, guidance"
    approval_rule = "Model checks pass; every outlier assumption has a written justification."
    payload_model = ForecastView

    def rule_issues(self, model: ForecastView) -> list[str]:
        issues = [f"check failed: {name}" for name, ok in model.model_checks.items() if not ok]
        issues += [
            f"outlier assumption '{a.driver}' ({a.case}) needs a justification"
            for a in model.assumptions
            if a.is_outlier and not a.outlier_justification.strip()
        ]
        if model.case_weights and abs(sum(model.case_weights.values()) - 1.0) > 1e-6:
            issues.append("case weights must sum to 100%")
        return issues
