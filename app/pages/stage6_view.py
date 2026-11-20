"""Stage 6 work area: the research report rendered in the app (blueprint 2.2 F).

Shows the Stage 6 output as a formatted report (summary, decision scorecard, key questions with their
answers, report text, catalysts, risks, claims with their types and evidence) instead of raw JSON. The
scorecard checks the brief's decision rules against the approved valuation; the key questions come from
the approved brief (both read from this stage's inherited input). The JSON stays under "Advanced" in the
center card and is still what the review gate saves; this view refreshes whenever it changes.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, html, no_update

from app.components.plan_view import answers_by_question, key_questions
from app.components.plan_view import load as load_json
from app.components.report_view import report_view
from app.components.stage_panel import pid
from erw.domain.models import StageId
from erw.domain.stages.stage1_brief import is_default
from erw.domain.stages.stage6_view import norm_question

STAGE = StageId.VIEW
PREVIEW = "view-preview"
STUBS = "view-kq-stubs"


def parse(payload_text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(payload_text) if payload_text and payload_text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def add_answer_slots(payload_text: str | None, brief: dict[str, Any]) -> str | None:
    """Add an empty answer for every key question in the brief that has none. None if nothing to add."""
    data = parse(payload_text)
    answers = [a for a in data.get("key_question_answers") or [] if isinstance(a, dict)]
    have = {norm_question(a.get("question", "")) for a in answers}
    added = [
        {
            "question": q["question"],
            "answer": "",
            "claim_type": "analyst_judgment",
            "evidence_ids": [],
            "object_refs": [],
        }
        for q in key_questions(brief)
        if norm_question(q["question"]) not in have
    ]
    if not added:
        return None
    data["key_question_answers"] = answers + added
    return json.dumps(data, indent=2, default=str)


def work_area() -> html.Div:
    return html.Div(
        [
            html.Div(
                [
                    html.Small(
                        "The report as it will be archived in Coverage. Edit it under "
                        "“Advanced: stage output as JSON” below, then Save draft. Answer each key "
                        "question under key_question_answers (claim_type and evidence like a claim).",
                        className="erw-hint",
                    ),
                    dbc.Button(
                        [html.I(className="bi bi-input-cursor-text"), "Add answer slots"],
                        id=STUBS,
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                        title="Adds an empty answer to the JSON for each unanswered key question",
                    ),
                ],
                className="erw-kq-head mb-3",
            ),
            html.Div(id=PREVIEW),
        ]
    )


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    payload = pid("payload", STAGE)

    @app.callback(
        Output(PREVIEW, "children"),
        Input(payload, "value"),
        Input(pid("inherited", STAGE), "children"),
    )
    def _preview(payload_text, inherited_text):  # type: ignore[no-untyped-def]
        inherited = load_json(inherited_text)
        view = parse(payload_text)
        brief = inherited.get(StageId.BRIEF.key) or {}
        missing = [
            q["question"]
            for q in key_questions(brief)
            if norm_question(q["question"]) not in answers_by_question(view)
        ]
        optional = is_default(brief, "key_questions")
        note = (
            html.Div(
                [
                    html.I(
                        className="bi bi-info-circle me-1" if optional else "bi bi-exclamation-triangle me-1"
                    ),
                    f"{len(missing)} key question{'s' if len(missing) != 1 else ''} still unanswered; "
                    + (
                        "these are default questions, so answering them is optional."
                        if optional
                        else "approval is blocked until each has an answer with evidence."
                    ),
                ],
                className="erw-plan-note mb-3",
            )
            if missing
            else None
        )
        return html.Div(
            [
                note,
                report_view(
                    view,
                    "Start a draft for this stage to write the report.",
                    brief=brief,
                    valuation=inherited.get(StageId.VALUATION.key) or {},
                    forecast=inherited.get(StageId.FORECAST.key) or {},
                ),
            ]
        )

    @app.callback(
        Output(payload, "value", allow_duplicate=True),
        Input(STUBS, "n_clicks"),
        State(payload, "value"),
        State(pid("inherited", STAGE), "children"),
        prevent_initial_call=True,
    )
    def _stubs(n, payload_text, inherited_text):  # type: ignore[no-untyped-def]
        if not n:
            return no_update
        out = add_answer_slots(payload_text, load_json(inherited_text).get(StageId.BRIEF.key) or {})
        return out if out is not None else no_update
