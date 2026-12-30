"""Stage 4: Forecast performance. Blueprint 1.1, 2.4, 4.1-4.5."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from erw.domain.models import StageId
from erw.domain.stages.base import RuleCheck, StageSpec


class Assumption(BaseModel):
    driver: str
    case: str = "base"
    values: dict[str, float] = Field(default_factory=dict)  # period -> value
    rationale: str = ""
    method: str = ""  # how the default was set, e.g. "3-yr average (FY2024-FY2026)"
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
    # Optional outside reference points for the drivers (erw.agents.stage4_anchors): a public data series
    # approved in Stage 2, or an industry benchmark from SEC XBRL frames. They change no number in the
    # model: {key, kind, driver, name, reading, value, as_of, source, url}.
    driver_anchors: list[dict[str, Any]] = Field(default_factory=list)
    # Legacy: discount-rate and terminal inputs were once set at Stage 4. They are Stage 5's now (the
    # forecast is the cash flows; the discount rate prices them). Older forecasts may still carry them
    # here ({value, source, claim_type} per key); Stage 5 layers them under its own inputs.
    discount_inputs: dict[str, Any] = Field(default_factory=dict)
    # reasonableness check (erw.engine.sanity): the analyst's justification per flag,
    # {flag id: {note, at, value, shown, label, period, benchmark}}. Advisory: never blocks approval.
    sanity_notes: dict[str, Any] = Field(default_factory=dict)


def _rounded(obj: Any) -> Any:
    if isinstance(obj, float):
        return round(obj, 1)
    if isinstance(obj, dict):
        return {k: _rounded(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_rounded(v) for v in obj]
    return obj


def _failed_years(payload: dict[str, Any], name: str) -> str:
    """ " (base FY2028E, FY2029E)" for a per-year check of the linked model, else ""."""
    bad = []
    for case, st in (payload.get("statements") or {}).items():
        flags = (st.get("checks") or {}).get(name)
        if flags:
            years = [p for p, ok in zip(st["periods"][1:], flags, strict=False) if not ok]
            if years:
                bad.append(f"{case} {', '.join(years)}")
    return f" ({'; '.join(bad)})" if bad else ""


class ForecastStage(StageSpec):
    id = StageId.FORECAST
    title = "4. Forecast"
    summary = (
        "Linked three-statement model (income statement, balance sheet, cash flow) driven by adjustable "
        "inputs, with base, upside and downside cases."
    )
    fields_in = "Approved history, industry pack, guidance"
    approval_rule = (
        "Model checks pass every year (balance sheet balances, cash ties, retained earnings roll forward) "
        "and statements match the assumptions; every outlier assumption has a written justification; "
        "case weights sum to 100%."
    )
    payload_model = ForecastView

    def prepare(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Store an engine-built forecast with its statements recomputed, so a draft can never be saved
        stale: accepting the agent's base year or drivers, or saving a page that never recalculated,
        would otherwise leave the "out of date" approval check unfixable from the page."""
        if not payload.get("assumptions") or not (payload.get("schedules") or {}).get("base"):
            return payload
        from erw.engine.forecast import recalc  # late import: domain -> engine, as in rule_issues
        from erw.ingest.share_splits import restate_drivers

        return recalc(restate_drivers(payload))

    def context_issues(self, model: ForecastView, inherited: dict[str, Any]) -> list[str]:
        """The base year must be on the share basis of the approved history: a forecast re-approved
        unchanged after Stage 3 recorded a stock split would carry EPS off by the split's factor."""
        from erw.ingest.share_splits import STEP_4, base_mismatch

        history = inherited.get(StageId.HISTORY.key) or {}
        issues = []
        if history.get("facts") and not model.assumptions and not model.statements:
            # nothing failed because there was nothing to check: Stage 5 then had nothing to value
            issues.append("no forecast: the approved history has figures but this stage has no assumptions")
        why = base_mismatch(history, (model.schedules or {}).get("base") or {})
        return [*issues, f"{why} {STEP_4}"] if why else issues

    checks = (
        RuleCheck("The base year is on the history's share basis", ("share basis",)),
        RuleCheck(
            "The model has a base year and is recalculated", ("no base year", "no forecast", "out of date")
        ),
        RuleCheck("Model checks pass in every year", ("check failed",)),
        RuleCheck("Every outlier assumption has a justification", ("outlier assumption",)),
        RuleCheck("Case weights sum to 100%", ("case weights",)),
    )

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
                issues += [
                    f"check failed: {name}{_failed_years(fresh, name)}"
                    for name, ok in checks.items()
                    if not ok
                ]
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
