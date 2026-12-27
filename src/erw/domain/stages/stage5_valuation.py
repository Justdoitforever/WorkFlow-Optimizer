"""Stage 5: Value the shares. Blueprint 1.1, 2.4, 4.4, 4.5."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from erw.domain.models import StageId
from erw.domain.stages.base import RuleCheck, StageSpec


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
    # engine-built valuations (erw.engine.valuation): the analyst's inputs, the detailed results and the
    # base-case terminal value share; a hand-built payload may leave them empty
    inputs: dict[str, Any] = Field(default_factory=dict)
    results: dict[str, Any] = Field(default_factory=dict)
    tv_share: float | None = None
    # broker-style valuation (erw.engine.methods / erw.engine.target); empty on older payloads
    method_choice: dict[str, Any] = Field(default_factory=dict)  # primary, cross-checks, exclusions
    price_target: dict[str, Any] = Field(default_factory=dict)
    comps: dict[str, Any] = Field(default_factory=dict)  # peer table + multiple-vs-growth fit
    multiple_bands: dict[str, Any] = Field(default_factory=dict)  # history mean +-1 sd per multiple
    scenarios: dict[str, Any] = Field(default_factory=dict)  # bull / base / bear with named drivers
    market_data: dict[str, Any] = Field(default_factory=dict)  # imported terminal data, labelled
    # football-field rows that are not valuation methods: broker targets, consensus target, 52-week range
    football_extra: list[dict[str, Any]] = Field(default_factory=list)
    # dated broker price targets from the uploaded notes: {notes, prices, price_source}
    broker_targets: dict[str, Any] = Field(default_factory=dict)
    # target multiples the brokers state, by method: {method: {median, n, brokers}}
    broker_multiples: dict[str, Any] = Field(default_factory=dict)
    # reasonableness check (erw.engine.sanity): the analyst's justification per valuation flag,
    # {flag id: {note, at, value, shown, label, period, benchmark}}. Advisory: never blocks approval.
    sanity_notes: dict[str, Any] = Field(default_factory=dict)
    # who is buying and selling the shares (erw.agents.stage5_signals): insider transactions (Form 4),
    # 13F ownership and FINRA short interest, {key, name, reading, as_of, source, url, value, detail}.
    # Context only: no valuation number depends on them.
    market_signals: list[dict[str, Any]] = Field(default_factory=list)


class ValuationStage(StageSpec):
    id = StageId.VALUATION
    title = "5. Valuation"
    summary = "DCF, multiples, SOTP and others from the forecast, with WACC build, reverse DCF and checks."
    fields_in = "Forecast, prices, rates, peers"
    approval_rule = (
        "All checks pass or have accepted overrides; method weights sum to 100%; results match the "
        "approved forecast and the inputs."
    )
    payload_model = ValuationView
    checks = (
        RuleCheck("At least one valuation method", ("no valuation methods",)),
        RuleCheck("Every check passes or has an override with a reason", ("check failed", "override on")),
        RuleCheck("Method weights sum to 100% in each case", ("method weights",)),
        RuleCheck("The valuation matches the approved forecast", ("out of date", "no approved forecast")),
    )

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

    def context_issues(self, model: ValuationView, inherited: dict[str, Any]) -> list[str]:
        """An engine-built valuation must match the approved forecast it was calculated from."""
        if not model.inputs:
            return []
        from erw.engine.valuation import is_fresh

        forecast = inherited.get(StageId.FORECAST.key) or {}
        if not forecast:
            return ["no approved forecast (Stage 4) to value"]
        if not is_fresh(model.model_dump(mode="json"), forecast):
            return ["valuation is out of date with the inputs or the approved forecast: press Calculate"]
        return []
