"""Stage 1: Define the question (Research Brief). Blueprint 1.1, 2.4."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from pydantic import BaseModel, Field

from erw.domain.models import Framing, RunType, StageId
from erw.domain.stages.base import RuleCheck, StageSpec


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
    # Fields filled with defaults because the analyst left them blank (see apply_defaults). Shown as
    # defaults in the form, Stage 6 and Coverage; a field leaves this list once the analyst writes it.
    defaults_used: list[str] = Field(default_factory=list)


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


# ---------------------------------------------- defaults (company + deliverables -> runnable)
DEFAULT_HORIZON = "12 months"
DEFAULT_DEADLINE_DAYS = 14
DEFAULT_DELIVERABLES = [
    "3-statement model",
    "Scenario analysis (base / upside / downside)",
    "DCF valuation",
    "Comparable-company multiples",
    "Investment memo",
]
# Default decision rules when the analyst gives none: a return hurdle and a downside limit.
DEFAULT_RULES: list[dict[str, Any]] = [
    {"metric": "expected_return", "op": ">=", "threshold": 0.15, "action": "own", "label": ""},
    {"metric": "downside_return", "op": "<=", "threshold": -0.50, "action": "avoid", "label": ""},
]
_DEFAULT_QUESTION = re.compile(r"^Is .+ attractive to own over the next .+\?$")


def default_question(company: dict[str, Any] | None, horizon: str = "") -> str:
    """For example: "Is NVIDIA Corporation (NVDA) attractive to own over the next 12 months?"."""
    company = company or {}
    name = str(company.get("name") or "").strip()
    ticker = str(company.get("ticker") or "").strip().upper()
    who = f"{name} ({ticker})" if name and ticker else (name or ticker or "the company")
    return f"Is {who} attractive to own over the next {horizon or DEFAULT_HORIZON}?"


def _suggested_texts() -> set[str]:
    return {q.strip().lower() for rows in SUGGESTED_QUESTIONS.values() for q, _, _ in rows}


def _rule_key(r: dict[str, Any]) -> tuple[Any, Any, Any, Any]:
    return (r.get("metric"), r.get("op"), r.get("threshold"), r.get("action"))


def apply_defaults(data: dict[str, Any] | None, today: date | None = None) -> dict[str, Any]:
    """Fill what the analyst left blank, so a brief with the company and deliverables can be approved.

    Research type and framing default to new idea / sell-side (a new run starts from the analyst's last
    framing, ``RunService.last_framing``); the research question, key questions
    (the research type's suggestions), decision rules (DEFAULT_RULES), horizon, as-of date and
    deadline get defaults when empty. Deliverables are required and never defaulted. Every field
    filled this way is listed in ``defaults_used``; anything the analyst writes stays theirs. Default
    key questions and the default question follow later changes to the company, horizon and research
    type. Pure: returns a new dict.
    """
    out = dict(data or {})
    today = today or date.today()
    used = {str(u) for u in out.get("defaults_used") or []}
    out["framing"] = out.get("framing") or "sell_side"
    out["run_type"] = out.get("run_type") or "new_idea"

    blanks = {
        "horizon": DEFAULT_HORIZON,
        "as_of_date": today.isoformat(),
        "deadline": (today + timedelta(days=DEFAULT_DEADLINE_DAYS)).isoformat(),
    }
    for key, value in blanks.items():
        if not str(out.get(key) or "").strip():
            out[key] = value
            used.add(key)
    # deliverables are a required input, never defaulted (start_run pre-ticks DEFAULT_DELIVERABLES)
    used.discard("deliverables")

    question = str(out.get("question") or "").strip()
    if not question or ("question" in used and _DEFAULT_QUESTION.match(question)):
        out["question"] = default_question(out.get("company"), out["horizon"])
        used.add("question")
    else:
        used.discard("question")

    suggested = _suggested_texts()
    rows = [
        q
        for q in out.get("key_questions") or []
        if isinstance(q, dict) and str(q.get("question", "")).strip()
    ]
    if "key_questions" in used and all(str(q["question"]).strip().lower() in suggested for q in rows):
        rows = []  # untouched defaults: follow the current research type
    if len(rows) < 2:
        have = {str(q["question"]).strip().lower() for q in rows}
        extra = [
            q for q in suggested_key_questions(out["run_type"]) if str(q["question"]).lower() not in have
        ]
        rows += extra[: max(0, 3 - len(rows))]
        used.add("key_questions")
    else:
        used.discard("key_questions")
    out["key_questions"] = rows

    texts = [c for c in out.get("decision_criteria") or [] if str(c).strip()]
    rules = [r for r in out.get("decision_rules") or [] if isinstance(r, dict)]
    complete = [r for r in rules if r.get("metric") and r.get("threshold") is not None]
    defaults = {_rule_key(r) for r in DEFAULT_RULES}
    if "decision_rules" in used and not texts and all(_rule_key(r) in defaults for r in complete):
        complete = []  # untouched defaults: rebuild them
    if len(texts) + len(complete) < 2:
        have_rules = {(r.get("metric"), r.get("op")) for r in complete}
        for r in DEFAULT_RULES:
            if len(texts) + len(complete) >= 2:
                break
            if (r["metric"], r["op"]) not in have_rules:
                complete.append(dict(r))
        out["decision_rules"] = complete
        used.add("decision_rules")
    elif not all(_rule_key(r) in defaults for r in complete) or texts:
        used.discard("decision_rules")

    if used or "defaults_used" in out:
        out["defaults_used"] = sorted(used)
    return out


def is_default(brief: dict[str, Any] | None, field: str) -> bool:
    """True when ``field`` of the brief was filled by apply_defaults rather than written by the analyst."""
    return field in ((brief or {}).get("defaults_used") or [])


def suggested_key_questions(run_type: str) -> list[dict[str, object]]:
    """Starting key questions for a research type, as brief rows (the analyst edits them)."""
    rows = SUGGESTED_QUESTIONS.get(run_type) or SUGGESTED_QUESTIONS[RunType.NEW_IDEA.value]
    return [{"question": q, "stage": stage, "why": why} for q, stage, why in rows]


class BriefStage(StageSpec):
    id = StageId.BRIEF
    title = "1. Research brief"
    summary = (
        "Name the company and the deliverables to start; optionally say what the research is for to give "
        "it direction."
    )
    fields_in = "Chat, trigger event, coverage context"
    approval_rule = (
        "Company ticker or CIK and at least one expected deliverable. Everything else has a default if "
        "left blank (question, 2+ key questions with stages, 2+ decision criteria, horizon, dates)."
    )
    payload_model = ResearchBrief
    checks = (
        RuleCheck("The company has a ticker or CIK", ("company needs",)),
        RuleCheck("At least one expected deliverable", ("deliverables is empty",)),
        RuleCheck("Question, dates and horizon are filled in", (" is empty",)),
        RuleCheck("At least 2 key questions, each with a stage", ("key question",)),
        RuleCheck("At least 2 decision criteria, each complete", ("decision criteria", "decision rule")),
    )

    def prepare(self, payload: dict[str, Any]) -> dict[str, Any]:
        return apply_defaults(payload)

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
