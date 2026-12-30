"""What every stage spec provides. One file per stage so stage work never collides.

A stage spec defines:
  * ``payload_model``: pydantic schema of the stage's own output ("Fields out", blueprint 2.4).
    Every later stage receives it as ``StageInput.inherited[<stage key>]``.
  * ``approval_issues(payload, inherited=None)``: the stage's approval rule. Any issue blocks approval.
    ``rule_issues(model)`` checks the stage's own output; ``context_issues(model, inherited)`` checks it
    against the approved upstream outputs (e.g. Stage 6 must answer every key question in the brief).
    ``inherited`` is ``StageInput.inherited``; callers without it get the payload-only rule.
  * ``checks``: the approval rule as a list of plain-language requirements, for the checklist the analyst
    sees. They add no rule of their own: each one only groups the issues ``approval_issues`` reports
    (``rule_checklist``), so the checklist can never say "done" while approval is blocked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError

from erw.domain.models import StageId


@dataclass(frozen=True)
class RuleCheck:
    """One requirement of a stage's approval rule, worded as what must be true ("Statements tie").

    ``match``: lower-case fragments of the issue texts this requirement covers. An issue belongs to the
    first check, in the order listed, that has a fragment it contains. A check with no fragments takes
    every issue not claimed before it."""

    label: str
    match: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuleItem:
    """A requirement as it stands for one draft: met, or not met with the issues to fix."""

    label: str
    issues: list[str] = field(default_factory=list)

    @property
    def done(self) -> bool:
        return not self.issues


OTHER_CHECK = "Stage output is complete and valid"


def rule_checklist(checks: tuple[RuleCheck, ...], issues: list[str]) -> list[RuleItem]:
    """Every check with the issues it covers; issues no check covers get an item of their own, so
    nothing that blocks approval is ever left off the list."""
    grouped: list[list[str]] = [[] for _ in checks]
    other: list[str] = []
    for issue in issues:
        low = issue.lower()
        for i, check in enumerate(checks):
            if not check.match or any(m in low for m in check.match):
                grouped[i].append(issue)
                break
        else:
            other.append(issue)
    items = [RuleItem(c.label, g) for c, g in zip(checks, grouped, strict=True)]
    if other or not items:
        items.append(RuleItem(OTHER_CHECK, other))
    return items


class StageSpec:
    id: ClassVar[StageId]
    title: ClassVar[str]
    summary: ClassVar[str]
    fields_in: ClassVar[str]  # human description of inputs, blueprint 2.4
    approval_rule: ClassVar[str]  # human description, shown at the gate
    payload_model: ClassVar[type[BaseModel]]
    checks: ClassVar[tuple[RuleCheck, ...]] = ()  # the approval rule as requirements, for the checklist

    def empty_payload(self) -> dict[str, Any]:
        return self.payload_model().model_dump(mode="json")

    def prepare(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Normalise a draft payload before it is stored (e.g. fill defaults). Default: unchanged."""
        return payload

    def settle(
        self,
        payload: dict[str, Any],
        inherited: dict[str, Any],
        before: dict[str, Any] | None = None,
        *,
        typed: bool = False,
        now: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """The draft after a change from ``before``, on the approved stages it was written on (``inherited``)
        and, for a new version, those it moves to (``now``). ``typed``: the analyst's typing, not an
        agent's text. Default: unchanged."""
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

    def checklist(self, issues: list[str]) -> list[RuleItem]:
        """``approval_issues``' result as the stage's requirements, each met or not met."""
        return rule_checklist(self.checks, issues)

    def rule_issues(self, model: Any) -> list[str]:
        """Stage-specific approval rule. Override in each stage."""
        return []

    def context_issues(self, model: Any, inherited: dict[str, Any]) -> list[str]:
        """Approval rule against the approved upstream outputs. Override where a stage needs it."""
        return []
