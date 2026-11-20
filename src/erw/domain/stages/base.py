"""What every stage spec provides. One file per stage so stage work never collides.

A stage spec defines:
  * ``payload_model``: pydantic schema of the stage's own output ("Fields out", blueprint 2.4).
    Every later stage receives it as ``StageInput.inherited[<stage key>]``.
  * ``approval_issues(payload, inherited=None)``: the stage's approval rule. Any issue blocks approval.
    ``rule_issues(model)`` checks the stage's own output; ``context_issues(model, inherited)`` checks it
    against the approved upstream outputs (e.g. Stage 6 must answer every key question in the brief).
    ``inherited`` is ``StageInput.inherited``; callers without it get the payload-only rule.
"""

from __future__ import annotations

from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError

from erw.domain.models import StageId


class StageSpec:
    id: ClassVar[StageId]
    title: ClassVar[str]
    summary: ClassVar[str]
    fields_in: ClassVar[str]  # human description of inputs, blueprint 2.4
    approval_rule: ClassVar[str]  # human description, shown at the gate
    payload_model: ClassVar[type[BaseModel]]

    def empty_payload(self) -> dict[str, Any]:
        return self.payload_model().model_dump(mode="json")

    def prepare(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Normalise a draft payload before it is stored (e.g. fill defaults). Default: unchanged."""
        return payload

    def parse(self, payload: dict[str, Any]) -> BaseModel:
        return self.payload_model.model_validate(payload)

    def approval_issues(self, payload: dict[str, Any], inherited: dict[str, Any] | None = None) -> list[str]:
        try:
            model = self.parse(payload)
        except ValidationError as exc:
            return [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
        issues = self.rule_issues(model)
        if inherited is not None:
            issues += self.context_issues(model, inherited)
        return issues

    def rule_issues(self, model: Any) -> list[str]:
        """Stage-specific approval rule. Override in each stage."""
        return []

    def context_issues(self, model: Any, inherited: dict[str, Any]) -> list[str]:
        """Approval rule against the approved upstream outputs. Override where a stage needs it."""
        return []
