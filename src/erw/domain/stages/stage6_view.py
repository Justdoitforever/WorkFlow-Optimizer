"""Stage 6: Form and explain the view. Blueprint 1.1, 2.4, 6.2."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from erw.domain.models import ClaimType, StageId
from erw.domain.stages.base import RuleCheck, StageSpec

# words only the errors of erw.services.report_consistency use (each names both statements)
CONTRADICTION_PHRASES = (
    "use one value, or say how the two differ",
    "build the row from those rows",
    "show both on one basis",
    "correct whichever is out of date",
    "has no meaning: give the change in dollars",
    "correct the percentage or the amount",
    "correct the verb or the figures",
    "correct the values or the case names",
    "correct the weights",
    "correct the weighted value",
    "they come from two dcfs",
    "correct the figure or the wording",
)
DEFAULT_DISCLAIMER = (
    "Personal research for educational purposes only. Not investment advice and not an offer "
    "to buy or sell any security."
)


class Claim(BaseModel):
    text: str
    claim_type: ClaimType = ClaimType.AI_GENERATED
    evidence_ids: list[str] = Field(default_factory=list)
    object_refs: list[str] = Field(default_factory=list)  # approved stage outputs / model objects
    # Report editor: the section whose text contains this claim (the claim's ``text`` is the exact
    # sentence tagged in that section). Empty for claims that are not tied to report text.
    section_id: str = ""
    # a consensus claim: the date the consensus was taken (ISO), so the reader and the report checks know
    # how old the Street figure is. Empty for other claims and when no date is known.
    as_of: str = ""


class ReportSection(BaseModel):
    """One section of the report as edited in the Stage 6 editor. ``report_doc`` is assembled from these
    (title line + sections) whenever they change, so readers of ``report_doc`` keep working."""

    id: str
    title: str
    body: str = ""  # Markdown


class Exhibit(BaseModel):
    """A chart or table in the report (erw.exhibits). ``chart`` names an entry of the exhibit library
    (erw.exhibits.catalog); the figure is rebuilt from the approved stages whenever the report renders, so
    it always matches them. The exhibit sits at the end of its section; numbers follow reading order and
    text refers to it as ``[[<id>]]``, shown as "Exhibit N"."""

    id: str
    chart: str
    section_id: str = ""
    title: str = ""  # the takeaway title; empty = the chart's computed takeaway
    caption: str = ""  # optional note under the exhibit
    settings: str = ""  # chart-specific input, e.g. risk ratings for the risk matrix


class KeyQuestionAnswer(BaseModel):
    """The answer to one of the brief's key questions (matched on the question text)."""

    question: str
    answer: str = ""
    claim_type: ClaimType = ClaimType.ANALYST_JUDGMENT
    evidence_ids: list[str] = Field(default_factory=list)
    object_refs: list[str] = Field(default_factory=list)


def norm_question(text: str) -> str:
    return " ".join(str(text).lower().split()).rstrip("?")


class Catalyst(BaseModel):
    event: str
    date: str = ""


class ViewOutput(BaseModel):
    market_view: str = ""  # consensus if available, else what the reverse DCF implies
    variant_view: str = ""
    rating_or_conviction: str = ""
    price_target: float | None = None
    fair_value_range: tuple[float, float] | None = None
    position_size: str = ""  # buy-side framing
    catalysts: list[Catalyst] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    thesis_breaks: list[str] = Field(default_factory=list)
    kpis_to_monitor: list[str] = Field(default_factory=list)
    premortem: str = ""
    claims: list[Claim] = Field(default_factory=list)
    key_question_answers: list[KeyQuestionAnswer] = Field(default_factory=list)
    report_doc: str = ""  # markdown
    # Report editor: report title and sections; when present, report_doc is built from them
    report_title: str = ""
    sections: list[ReportSection] = Field(default_factory=list)
    exhibits: list[Exhibit] = Field(default_factory=list)
    # report quality (erw.services.report_quality): {"rubric": id, "self": [criterion ids the analyst
    # ticked], "excluded": [criterion ids set aside]}. Advisory only; never read by the approval rule.
    quality: dict[str, Any] = Field(default_factory=dict)
    # which figures follow the approved stages and which are the analyst's own (erw.services.figures)
    figures: dict[str, Any] = Field(default_factory=dict)
    disclaimer: str = DEFAULT_DISCLAIMER
    # report layout (erw.domain.stages.stage6_templates.LAYOUTS): "" = the framing's own template;
    # "cfa_research_challenge" lays a sell-side call out under the CFA Research Challenge headings
    layout: str = ""
    # optional sections the analyst added to the template (their topics, e.g. "esg" in a sell-side note)
    optional_sections: list[str] = Field(default_factory=list)


class ViewStage(StageSpec):
    id = StageId.VIEW
    title = "6. View & report"
    summary = "Recommendation, catalysts, risks, pre-mortem and a report drafted only from approved evidence."
    fields_in = "All approved outputs, consensus (optional)"
    approval_rule = (
        "Every key question you wrote in the brief answered with evidence (default key questions are "
        "optional); zero claims without evidence; every number traces to an approved object (no number, "
        "price target or upside in the text contradicts the approved Stages 3-5, and every exhibit "
        "reference exists); disclaimer present."
    )
    payload_model = ViewOutput
    checks = (
        # erw.services.report_checks.blocking(): first, so a section title in the issue text that
        # happens to say "claim" or "key question" cannot file it under another line
        RuleCheck(
            "Numbers, price target and exhibit references agree with the approved model",
            (
                "the approved value is",
                "matches no approved stage 5 value",
                "does not exist",
                "refers to an exhibit that is not in the report",
                "scenario probabilities sum",
            ),
        ),
        RuleCheck(
            "The report agrees with itself: one value per measure, tables that add up",
            CONTRADICTION_PHRASES,
        ),
        RuleCheck("Every key question is answered with evidence", ("key question",)),
        RuleCheck("Every claim has a claim type and evidence", ("claim ",)),
        RuleCheck("The disclaimer is present", ("disclaimer",)),
        RuleCheck("The report has everything its template requires"),  # template issues: all the rest
    )

    def prepare(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Accepted drafted sections (``draft_sections[]`` proposals of the drafting engine) are merged
        into the report's sections and claims (erw.services.report_doc.merge_drafts)."""
        if not payload.get("draft_sections"):
            return payload
        from erw.services.report_doc import merge_drafts  # late: services import the stage specs

        return merge_drafts(payload)

    def settle(
        self,
        payload: dict[str, Any],
        inherited: dict[str, Any],
        before: dict[str, Any] | None = None,
        *,
        typed: bool = False,
        now: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """The report's figures stay linked to the approved stages through the change, and take their
        values in ``now`` (erw.services.figures). If that fails the text is saved as it is, and says so."""
        from erw.services import figures  # late: services import the stage specs

        try:
            out = figures.settle(payload, inherited, before, typed=typed)
            return figures.refresh(out, now) if now is not None else out
        except Exception as exc:  # noqa: BLE001 - a linking fault must never lose the analyst's text
            return {**payload, "figures": {"problem": f"{type(exc).__name__}: {exc}"}}

    def rule_issues(self, model: ViewOutput) -> list[str]:
        issues = []
        for i, c in enumerate(model.claims):
            if c.claim_type == ClaimType.AI_GENERATED:
                issues.append(f"claim {i + 1} is still AI-generated; accept it with a claim type")
            elif c.claim_type != ClaimType.ANALYST_JUDGMENT and not (c.evidence_ids or c.object_refs):
                issues.append(f"claim {i + 1} has no evidence: '{c.text[:60]}'")
        for i, a in enumerate(model.key_question_answers, start=1):
            short = a.question[:60]
            if not a.answer.strip():
                issues.append(f"key question {i} has no answer: '{short}'")
            elif a.claim_type == ClaimType.AI_GENERATED:
                issues.append(
                    f"answer to key question {i} is still AI-generated; accept it with a claim type"
                )
            elif a.claim_type != ClaimType.ANALYST_JUDGMENT and not (a.evidence_ids or a.object_refs):
                issues.append(f"answer to key question {i} has no evidence: '{short}'")
        if not model.disclaimer.strip():
            issues.append("disclaimer missing")
        return issues

    def context_issues(self, model: ViewOutput, inherited: dict[str, Any]) -> list[str]:
        """Checks against the approved brief:

        * every key question the analyst wrote needs an answer here (default key questions, filled
          because the brief left them blank, guide the report but do not block it);
        * the report meets the template its framing selects (buy-side memo or sell-side report,
          erw.domain.stages.stage6_templates); a framing that was only defaulted guides, not blocks.
        """
        from erw.domain.stages.stage6_templates import template_for  # late: templates import Framing only

        brief = inherited.get(StageId.BRIEF.key) or {}
        defaults = brief.get("defaults_used") or []
        issues = []
        if "key_questions" not in defaults:
            answered = {norm_question(a.question) for a in model.key_question_answers if a.answer.strip()}
            for q in brief.get("key_questions") or []:
                text = str((q or {}).get("question", "")).strip()
                if text and norm_question(text) not in answered:
                    issues.append(f"key question not answered: '{text[:60]}'")
        if brief and "framing" not in defaults:
            issues += template_for(brief.get("framing"), model.layout, model.optional_sections).issues(
                model.model_dump(mode="json")
            )
        # the report against the approved model: a number that contradicts it, a price target or upside
        # that disagrees, a reference to an exhibit that does not exist (erw.services.report_checks)
        from erw.services.report_checks import blocking  # late: the checks read every stage

        issues += blocking(model.model_dump(mode="json"), inherited)
        return issues
