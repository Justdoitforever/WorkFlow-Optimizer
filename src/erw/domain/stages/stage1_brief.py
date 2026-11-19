"""Stage 1: Define the question (Research Brief). Blueprint 1.1, 2.4."""

from __future__ import annotations

from pydantic import BaseModel, Field

from erw.domain.models import Framing, RunType, StageId
from erw.domain.stages.base import StageSpec


class Company(BaseModel):
    name: str = ""
    ticker: str = ""
    cik: str = ""


class KeyQuestion(BaseModel):
    """A question the run must answer, assigned to the stage where it gets answered (2-6).
    Stage 6 cannot be approved until each one has an evidenced answer."""

    question: str = ""
    stage: int = 0  # 2..6
    why: str = ""  # why the answer matters for the decision


class DecisionRule(BaseModel):
    """A measurable decision criterion: "<action> if <metric> <op> <threshold>", checked against the
    approved valuation by erw.services.scorecard (metric ids are listed there). Fractions: 0.15 = 15%."""

    metric: str = ""
    op: str = ">="  # >= <= > <
    threshold: float | None = None
    action: str = "own"  # own | add | avoid | trim | exit | recheck
    label: str = ""


class ResearchBrief(BaseModel):
    question: str = ""
    company: Company = Field(default_factory=Company)
    as_of_date: str = ""  # YYYY-MM-DD
    horizon: str = ""  # e.g. "12 months"
    framing: Framing = Framing.BUY_SIDE
    run_type: RunType = RunType.NEW_IDEA
    deliverables: list[str] = Field(default_factory=list)
    decision_criteria: list[str] = Field(default_factory=list)  # free text: what would make me buy / sell
    deadline: str = ""
    key_questions: list[KeyQuestion] = Field(default_factory=list)
    decision_rules: list[DecisionRule] = Field(default_factory=list)  # checked scorecard


# Suggested key questions per research type: (question, stage, why)
SUGGESTED_QUESTIONS: dict[str, list[tuple[str, int, str]]] = {
    RunType.NEW_IDEA.value: [
        (
            "Is the business durable: what drives revenue and margins, and what could break them?",
            2,
            "Sets the forecast drivers and the downside case",
        ),
        ("Are reported earnings clean and repeatable?", 3, "Decides which history enters the model"),
        (
            "What growth and margins does the current price imply, and are they achievable?",
            5,
            "Tells us whether we disagree with the market",
        ),
    ],
    RunType.EARNINGS_UPDATE.value: [
        ("What changed this quarter versus our estimates and guidance?", 3, "Separates noise from news"),
        ("Do the changes move the forecast drivers?", 4, "Decides whether estimates change"),
        ("Does the thesis still hold at the new value?", 6, "Decides hold, add or trim"),
    ],
    RunType.PORTFOLIO_DECISION.value: [
        ("What is the expected return versus our hurdle and alternatives?", 5, "Sizing starts here"),
        ("How bad is the downside case, and what position size does it allow?", 5, "Caps the position"),
        ("What would make us exit?", 6, "Sets the exit triggers"),
    ],
    RunType.EVENT.value: [
        ("What does the event change in the business or the numbers?", 2, "Scopes the update"),
        ("How much does the event move value in each case?", 5, "Sizes the impact"),
        ("Is the market over- or under-reacting?", 6, "Decides whether to act"),
    ],
}
SUGGESTED_RULES = [
    {"metric": "expected_return", "op": ">=", "threshold": 0.15, "action": "own"},
    {"metric": "downside_return", "op": ">=", "threshold": -0.35, "action": "own"},
]


def suggested_key_questions(run_type: str) -> list[dict[str, object]]:
    """Starting key questions for a research type, as brief rows (the analyst edits them)."""
    rows = SUGGESTED_QUESTIONS.get(run_type) or SUGGESTED_QUESTIONS[RunType.NEW_IDEA.value]
    return [{"question": q, "stage": stage, "why": why} for q, stage, why in rows]


class BriefStage(StageSpec):
    id = StageId.BRIEF
    title = "1. Research brief"
    summary = "Decide what the research is for and turn it into a structured, editable brief."
    fields_in = "Chat, trigger event, coverage context"
    approval_rule = (
        "All fields filled; at least 2 key questions, each assigned to a stage; at least 2 decision "
        "criteria (free text or checked rules)."
    )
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
        from erw.services.scorecard import METRICS, OPS  # late import: domain -> service menu only

        questions = [q for q in model.key_questions if q.question.strip()]
        if len(questions) < 2:
            issues.append("need at least 2 key questions")
        for i, q in enumerate(questions, start=1):
            if not 2 <= q.stage <= 6:
                issues.append(f"key question {i} needs a stage (2-6)")
        rules = [r for r in model.decision_rules if r.metric or r.threshold is not None or r.label]
        for i, r in enumerate(rules, start=1):
            if r.metric not in METRICS or r.op not in OPS or r.threshold is None:
                issues.append(f"decision rule {i} needs a metric, an operator and a threshold")
        texts = [c for c in model.decision_criteria if c.strip()]
        if len(texts) + len(rules) < 2:
            issues.append("need at least 2 decision criteria")
        return issues
