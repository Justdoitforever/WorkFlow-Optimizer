"""One result shape for every check on a report (Stage 6).

Shared by the quality rubric (``erw.services.report_quality``: structure and completeness) and the
report-versus-model consistency checks, so either kind can be listed, scored and linked the same way.
No imports from the rest of the package: anything may depend on this module.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

PASS, PARTIAL, FAIL, NA, JUDGMENT = "pass", "partial", "fail", "na", "judgment"
STATUSES = (PASS, PARTIAL, FAIL, NA, JUDGMENT)
# what a status is worth; "na" and "judgment" are never scored
SCORE: dict[str, float] = {PASS: 1.0, PARTIAL: 0.5, FAIL: 0.0}
# ``stage``: the stage key where the fix is made
STAGE_KEYS = ("brief", "business", "history", "forecast", "valuation", "view")


@dataclass(frozen=True)
class CheckResult:
    """The outcome of one check.

    * ``status``: "pass" | "partial" | "fail"; "na" when the check does not apply to this company
      (``reason`` says why, and it is left out of any score); "judgment" when rules cannot decide.
    * ``evidence``: what was found, with the numbers or section names.
    * ``fix``: one specific action, empty on a pass.
    * ``stage`` / ``target``: where the fix is made. ``stage`` is a stage key (STAGE_KEYS); ``target``
      a place inside it: for Stage 6 a section id, or "fields", "claims", "exhibits", "questions",
      "sections" (the same words as ``report_doc.Check.target``).
    """

    id: str
    status: str
    title: str
    evidence: str = ""
    fix: str = ""
    stage: str = ""
    target: str = ""
    reason: str = ""
    group: str = ""

    @property
    def score(self) -> float | None:
        return SCORE.get(self.status)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
