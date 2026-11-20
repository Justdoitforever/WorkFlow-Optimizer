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
    # Legacy: discount-rate and terminal inputs were once set at Stage 4. They are Stage 5's now (the
    # forecast is the cash flows; the discount rate prices them). Older forecasts may still carry them
    # here ({value, source, claim_type} per key); Stage 5 layers them under its own inputs.
    discount_inputs: dict[str, Any] = Field(default_factory=dict)


def _rounded(obj: Any) -> Any:
    if isinstance(obj, float):
        return round(obj, 1)
    if isinstance(obj, dict):
        return {k: _rounded(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_rounded(v) for v in obj]
    return obj


class ForecastStage(StageSpec):
    id = StageId.FORECAST
    title = "4. Forecast"
    summary = "Driver-based integrated forecast with base, upside and downside cases."
    fields_in = "Approved history, industry pack, guidance"
    approval_rule = (
        "Model checks pass and statements match the assumptions; every outlier assumption has a "
        "written justification; case weights sum to 100%."
    )
    payload_model = ForecastView

    def rule_issues(self, model: ForecastView) -> list[str]:
        issues: list[str] = []
        assumptions = model.assumptions
        if model.assumptions:
            # engine-built forecast: recompute, so stale statements or hand-cleared flags cannot pass
            from erw.engine.forecast import recalc

            payload = model.model_dump(mode="json")
            if not (model.schedules or {}).get("base"):
                issues.append("no base year: run the Stage 4 agent or add schedules.base")
            else:
                fresh = recalc(payload)
                if _rounded(fresh["statements"]) != _rounded(payload["statements"]):
                    issues.append("statements are out of date: press Save draft to recalculate")
                checks = fresh["model_checks"]
                issues += [f"check failed: {name}" for name, ok in checks.items() if not ok]
                assumptions = [Assumption.model_validate(a) for a in fresh["assumptions"]]
        else:
            issues += [f"check failed: {name}" for name, ok in model.model_checks.items() if not ok]
        issues += [
            f"outlier assumption '{a.driver}' ({a.case}) needs a justification"
            for a in assumptions
            if a.is_outlier and not a.outlier_justification.strip()
        ]
        if model.case_weights and abs(sum(model.case_weights.values()) - 1.0) > 1e-6:
            issues.append("case weights must sum to 100%")
        return issues
