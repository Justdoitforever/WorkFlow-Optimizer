"""Stage 6 report rendered in the app instead of raw JSON."""

from __future__ import annotations

import json

from app.components.report_view import report_view
from app.pages import stage6_view
from erw.domain.models import StageId
from tests.fixtures_payloads import VALID


def text(component) -> str:
    return json.dumps(component.to_plotly_json(), default=str)


def test_renders_report_text_stats_and_claim_types():
    view = dict(VALID[StageId.VIEW])
    view.update(
        report_doc="# ACME: buy\n\nBody text.",
        rating_or_conviction="Buy",
        price_target=123.0,
        claims=[
            {"text": "Revenue was $1B", "claim_type": "reported_fact", "object_refs": ["https://x.test/10k"]}
        ],
        risks=["Competition"],
    )
    out = text(report_view(view))
    assert "# ACME: buy" in out and "Buy" in out and "$123.00" in out
    assert "erw-claim-reported_fact" in out and "https://x.test/10k" in out and "Competition" in out


def test_empty_and_bad_payloads_show_a_hint():
    assert "No report yet" in text(report_view({}))
    assert stage6_view.parse("{oops") == {}
    assert stage6_view.parse('{"report_doc": "x"}') == {"report_doc": "x"}


def test_claim_without_evidence_is_called_out():
    out = text(report_view({"report_doc": "x", "claims": [{"text": "t", "claim_type": "guidance"}]}))
    assert "No evidence linked" in out


def test_stage6_shows_scorecard_key_questions_and_adds_answer_slots():
    brief = {
        "key_questions": [{"question": "Durable?", "stage": 2}, {"question": "Priced in?", "stage": 5}],
        "decision_rules": [{"metric": "expected_return", "op": ">=", "threshold": 0.15, "action": "own"}],
    }
    valuation = {
        "wacc_build": {"share_price": {"value": 100.0}},
        "football_field": [{"case": "probability-weighted", "blended": 105.0}],
    }
    view = {"report_doc": "x", "key_question_answers": [{"question": "durable", "answer": "Yes"}]}
    out = text(report_view(view, brief=brief, valuation=valuation))
    assert "Decision scorecard" in out and "Not met" in out and "+5.0%" in out
    assert "Key questions" in out and "Not answered yet" in out  # "Priced in?" has no answer
    filled = json.loads(stage6_view.add_answer_slots(json.dumps(view), brief))
    assert [a["question"] for a in filled["key_question_answers"]] == ["durable", "Priced in?"]
    assert stage6_view.add_answer_slots(json.dumps(filled), brief) is None  # nothing left to add


def test_plan_card_lists_the_stage_questions():
    from app.components import plan_view

    qs = [{"question": "Durable?", "stage": 2}, {"question": "Priced?", "stage": 5}]
    inherited = {"brief": {"key_questions": qs}}
    assert "Durable?" in text(plan_view.plan_card(2, inherited))
    assert "Priced?" not in text(plan_view.plan_card(2, inherited))
    assert "answered in stages 2, 5" in text(plan_view.plan_card(3, inherited))
    six = text(plan_view.plan_card(6, inherited))
    assert "Durable?" in six and "Priced?" in six
    assert plan_view.plan_card(1, inherited) is None and plan_view.plan_card(4, {}) is None
