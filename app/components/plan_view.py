"""Research plan pieces shown across the run (Stage 1 brief -> every later stage).

* ``plan_card``: at the top of stages 2-6, the brief's key questions assigned to that stage (Stage 6
  lists them all, with whether each is answered). Built from the stage's inherited input, the same
  JSON the "What this stage builds on" section reads (``pid("inherited", stage)``).
* ``scorecard_block`` / ``questions_block``: the decision scorecard (brief rules checked against the
  approved valuation, erw.services.scorecard) and the key questions with their answers, used in the
  rendered report (Stage 6 and Coverage).
"""

from __future__ import annotations

import json
from typing import Any

from dash import MATCH, Input, Output, State, html

from app.components.stage_panel import CLAIM_LABEL, pid
from erw.domain.models import ClaimType, Framing, StageId
from erw.domain.stages.stage6_templates import framing_of, template_for
from erw.domain.stages.stage6_view import norm_question
from erw.services import scorecard as sc

STATUS = {
    "met": ("Met", "bi-check-circle-fill", "erw-sc-met"),
    "not_met": ("Not met", "bi-x-circle-fill", "erw-sc-notmet"),
    "not_computable": ("Not computable yet", "bi-dash-circle", "erw-sc-na"),
    "incomplete": ("Incomplete rule", "bi-exclamation-circle", "erw-sc-na"),
}
STAGE_NAMES = {2: "Business", 3: "History", 4: "Forecast", 5: "Valuation", 6: "View"}


def load(text: Any) -> dict[str, Any]:
    if isinstance(text, dict):
        return text
    try:
        data = json.loads(text) if isinstance(text, str) and text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def key_questions(brief: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        q
        for q in brief.get("key_questions") or []
        if isinstance(q, dict) and str(q.get("question", "")).strip()
    ]


def answers_by_question(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        norm_question(a.get("question", "")): a
        for a in view.get("key_question_answers") or []
        if isinstance(a, dict) and str(a.get("answer", "")).strip()
    }


def _pct(v: float | None) -> str:
    return f"{v:+.1%}" if v is not None else "-"


# ------------------------------------------------------------------ blocks used in the rendered report
def scorecard_block(
    brief: dict[str, Any], valuation: dict[str, Any] | None, forecast: dict[str, Any] | None = None
) -> html.Div | None:
    rules = [r for r in brief.get("decision_rules") or [] if isinstance(r, dict)]
    if not rules:
        return None
    results = sc.evaluate(rules, valuation, forecast)
    rows = []
    for r in results:
        label, icon, cls = STATUS[r.status]
        rows.append(
            html.Tr(
                [
                    html.Td(r.sentence if r.status != "incomplete" else r.label),
                    html.Td(_pct(r.value), className="text-nowrap erw-num"),
                    html.Td(html.Span([html.I(className=f"bi {icon} me-1"), label], className=cls)),
                ]
            )
        )
    acts = sc.triggered(results)
    return html.Div(
        [
            html.Div(
                [html.I(className="bi bi-clipboard-check"), "Decision scorecard"], className="erw-form-title"
            ),
            html.Div(
                sc.summary(results),
                className="erw-sc-summary " + ("erw-sc-met" if acts else "erw-sc-notmet"),
            ),
            html.Table(
                [
                    html.Thead(
                        html.Tr([html.Th("Rule (from the brief)"), html.Th("Value"), html.Th("Result")])
                    ),
                    html.Tbody(rows),
                ],
                className="table table-sm mb-1",
            ),
            html.Small(
                "Values come from the approved valuation"
                + (
                    f"; expected return is measured to the {sc.expected_basis(valuation or {})}"
                    if any(r.metric == "expected_return" for r in results)
                    else ""
                )
                + ". Rules with the same action must all be met.",
                className="erw-hint",
            ),
        ],
        className="erw-report-block",
    )


def questions_block(brief: dict[str, Any], view: dict[str, Any]) -> html.Div | None:
    qs = key_questions(brief)
    extra = [
        a
        for a in view.get("key_question_answers") or []
        if isinstance(a, dict) and str(a.get("question", "")).strip()
    ]
    if not qs and not extra:
        return None
    answers = answers_by_question(view)
    if not qs:  # no brief at hand (older runs): show the answers as written
        qs = [{"question": a.get("question", ""), "stage": 0} for a in extra]
    items = []
    for q in qs:
        a = answers.get(norm_question(q.get("question", "")))
        stage = int(q.get("stage") or 0)
        head = [
            html.Span(f"Stage {stage}", className="erw-pill me-2") if stage else None,
            html.B(q.get("question", "")),
        ]
        if a is None:
            body: Any = html.Div("Not answered yet", className="text-danger erw-kq-answer")
        else:
            try:
                ct = ClaimType(a.get("claim_type") or ClaimType.ANALYST_JUDGMENT)
            except ValueError:
                ct = ClaimType.ANALYST_JUDGMENT
            refs = [*(a.get("evidence_ids") or []), *(a.get("object_refs") or [])]
            body = html.Div(
                [
                    html.Span(
                        CLAIM_LABEL.get(ct, ct.value), className=f"erw-claim erw-claim-{ct.value} me-2"
                    ),
                    a.get("answer", ""),
                    html.Div(
                        [
                            html.Span("Evidence: ", className="erw-muted"),
                            *[
                                x
                                for r in refs
                                for x in (
                                    html.A(r if len(r) < 60 else r[:57] + "…", href=r, target="_blank")
                                    if str(r).startswith("http")
                                    else html.Code(r),
                                    html.Span(" · "),
                                )
                            ][:-1],
                        ],
                        className="erw-claim-ev",
                    )
                    if refs
                    else None,
                ],
                className="erw-kq-answer",
            )
        items.append(html.Li([html.Div(head), body]))
    return html.Div(
        [
            html.Div(
                [html.I(className="bi bi-question-circle"), "Key questions"], className="erw-form-title"
            ),
            html.Ul(items, className="erw-kq-list"),
        ],
        className="erw-report-block",
    )


# ------------------------------------------------------------------ card at the top of each stage
def plan_card(stage: int, inherited: dict[str, Any]) -> Any:
    """Top of a stage: the brief's key questions for it (Stage 6: all of them, plus the report template
    the brief's framing selects)."""
    if stage <= 1:
        return None
    questions = _questions_card(stage, inherited)
    if stage == StageId.VIEW:
        return html.Div([template_card(inherited), questions])
    return questions


def template_card(inherited: dict[str, Any]) -> html.Div:
    """The Stage 6 report template for the brief's framing: reader, rating choices, required fields and
    the sections with what to write in each (erw.domain.stages.stage6_templates)."""
    t = template_for(framing_of(inherited))
    other = "sell-side" if t.framing == Framing.BUY_SIDE else "buy-side"
    required = [f.label + (f" ({f.min_items}+)" if f.min_items > 1 else "") for f in t.fields if f.required]
    return html.Div(
        [
            html.Div(
                [html.I(className="bi bi-layout-text-sidebar-reverse"), f"Report template: {t.name}"],
                className="erw-card-title mb-1",
            ),
            html.Div(
                [html.B("For: "), t.reader, html.Span(" · ", className="erw-muted"), t.purpose],
                className="erw-muted mb-2",
            ),
            html.Div(
                [
                    html.Span(
                        [html.B(t.rating_label), ": ", " / ".join(t.rating_options)], className="erw-chip"
                    ),
                    html.Span([html.B("Also required"), ": ", "; ".join(required)], className="erw-chip"),
                ],
                className="erw-chips mb-2",
            ),
            html.Details(
                [
                    html.Summary(f"Sections and what to write ({len(t.sections)})"),
                    html.Ol(
                        [
                            html.Li(
                                [
                                    html.B(s.title),
                                    html.Span(" required", className="erw-req") if s.required else None,
                                    html.Div(s.guidance, className="erw-muted"),
                                ]
                            )
                            for s in t.sections
                        ],
                        className="erw-template-sections",
                    ),
                ],
                className="erw-history",
            ),
            html.Small(
                f"Picked by the brief's framing (Stage 1); switch it there for the {other} template.",
                className="erw-hint d-block mt-2",
            ),
        ],
        className="erw-card erw-plan-card",
    )


def _questions_card(stage: int, inherited: dict[str, Any]) -> Any:
    """Key questions this stage must answer (Stage 6: all of them), from the approved brief."""
    brief = inherited.get(StageId.BRIEF.key) or {}
    qs = key_questions(brief)
    mine = qs if stage == StageId.VIEW else [q for q in qs if int(q.get("stage") or 0) == stage]
    if not mine:
        if not qs:
            return None
        later = sorted({int(q.get("stage") or 0) for q in qs} - {0})
        return html.Div(
            [
                html.I(className="bi bi-signpost-2"),
                f"No key question is assigned to this stage. The brief's questions are answered in stage"
                f"{'s' if len(later) != 1 else ''} {', '.join(map(str, later))}.",
            ],
            className="erw-plan-note",
        )
    rows = [
        html.Li(
            [
                html.Span(
                    f"{q.get('stage')} · {STAGE_NAMES.get(int(q.get('stage') or 0), '?')}",
                    className="erw-pill",
                )
                if stage == StageId.VIEW
                else None,
                html.Div(
                    [
                        html.Div(q.get("question", ""), className="erw-plan-q"),
                        html.Div(q.get("why", ""), className="erw-muted") if q.get("why") else None,
                    ]
                ),
            ]
        )
        for q in mine
    ]
    defaults = "key_questions" in (brief.get("defaults_used") or [])
    if defaults:  # filled because the brief left them blank: guidance, not a gate
        title = (
            "Default key questions for this report (optional; set your own in Stage 1 to require answers)"
            if stage == StageId.VIEW
            else "Default key questions for this stage (optional guidance)"
        )
    else:
        title = (
            "Key questions to answer in this report (each needs an evidenced answer before approval)"
            if stage == StageId.VIEW
            else "Key questions this stage should answer"
        )
    return html.Div(
        [
            html.Div([html.I(className="bi bi-question-circle"), title], className="erw-card-title mb-2"),
            html.Ul(rows, className="erw-plan-list"),
        ],
        className="erw-card erw-plan-card",
    )


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(pid("plan", MATCH), "children"),
        Input(pid("inherited", MATCH), "children"),
        State(pid("plan", MATCH), "id"),
    )
    def _plan(inherited_text, plan_id):  # type: ignore[no-untyped-def]
        return plan_card(int(plan_id["stage"]), load(inherited_text))
