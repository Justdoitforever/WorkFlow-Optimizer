"""Stage 5: Value the shares. Blueprint 1.1, 2.4, 4.4, 4.5."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from erw.domain.models import StageId
from erw.domain.stages.base import StageSpec


class MethodResult(BaseModel):
    method: str  # dcf | comps | sotp | ddm | residual_income | nav | ...
    case: str = "base"
    value_per_share: float | None = None
    weight: float = 0.0  # 0..1


class Check(BaseModel):
    name: str
    status: Literal["pass", "fail", "override"] = "fail"
    detail: str = ""  # required reason when status is override


class ValuationView(BaseModel):
    wacc_build: dict[str, Any] = Field(default_factory=dict)  # each input with its source
    methods: list[MethodResult] = Field(default_factory=list)
    sensitivities: dict[str, Any] = Field(default_factory=dict)
    reverse_dcf: dict[str, Any] = Field(default_factory=dict)
    football_field: list[dict[str, Any]] = Field(default_factory=list)
    value_bridge: list[dict[str, Any]] = Field(default_factory=list)
    checks: list[Check] = Field(default_factory=list)


class ValuationStage(StageSpec):
    id = StageId.VALUATION
    title = "5. Valuation"
    summary = "DCF, multiples, SOTP and others from the forecast, with WACC build, reverse DCF and checks."
    fields_in = "Forecast, prices, rates, peers"
    approval_rule = "All checks pass or have accepted overrides; method weights sum to 100%."
    payload_model = ValuationView

    def rule_issues(self, model: ValuationView) -> list[str]:
        issues = [f"check failed: {c.name}" for c in model.checks if c.status == "fail"]
        issues += [
            f"override on '{c.name}' needs a reason"
            for c in model.checks
            if c.status == "override" and not c.detail
        ]
        if model.methods:
            # weights must sum to 100% within each case
            cases: dict[str, float] = {}
            for m in model.methods:
                cases[m.case] = cases.get(m.case, 0.0) + m.weight
            for case, total in cases.items():
                if abs(total - 1.0) > 1e-6:
                    issues.append(f"method weights for case '{case}' sum to {total:.0%}, not 100%")
        else:
            issues.append("no valuation methods")
        return issues
