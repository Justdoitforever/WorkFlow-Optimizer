"""Company + deliverables start: the brief can be approved with the company and at least one expected
deliverable (both required); the rest are labelled defaults the analyst may change for more direction."""

from __future__ import annotations

import json
from datetime import date

from app.pages import stage1_brief as form
from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.domain.stages.stage1_brief import DEFAULT_RULES, apply_defaults, default_question, is_default
from erw.services.scorecard import evaluate, triggered
from tests.fixtures_payloads import VALID

COMPANY = {"name": "NVIDIA Corporation", "ticker": "NVDA", "cik": "0001045810"}
DELIVERABLES = ["3-statement model", "DCF valuation"]
TODAY = date(2026, 11, 19)


def test_deliverables_are_required_not_defaulted():
    brief = apply_defaults({"company": COMPANY}, TODAY)
    assert brief.get("deliverables", []) == []
    assert STAGES[StageId.BRIEF].approval_issues(brief) == ["deliverables is empty"]
    stale = apply_defaults(
        {"company": COMPANY, "deliverables": DELIVERABLES, "defaults_used": ["deliverables"]}
    )
    assert "deliverables" not in stale["defaults_used"]  # older briefs stop showing it as a default


def test_company_and_deliverables_brief_is_approvable_with_labelled_defaults():
    brief = apply_defaults({"company": COMPANY, "deliverables": DELIVERABLES}, TODAY)
    assert STAGES[StageId.BRIEF].approval_issues(brief) == []
    assert brief["deliverables"] == DELIVERABLES
    assert brief["question"] == "Is NVIDIA Corporation (NVDA) attractive to own over the next 12 months?"
    assert brief["run_type"] == "new_idea" and brief["framing"] == "sell_side"
    assert brief["as_of_date"] == "2026-11-19" and brief["deadline"] == "2026-12-03"
    assert len(brief["key_questions"]) == 3 and all(2 <= q["stage"] <= 6 for q in brief["key_questions"])
    assert brief["decision_rules"] == DEFAULT_RULES
    assert set(brief["defaults_used"]) == {
        "question",
        "key_questions",
        "decision_rules",
        "horizon",
        "as_of_date",
        "deadline",
    }


def test_written_fields_stay_the_analysts():
    brief = apply_defaults(
        {
            "company": COMPANY,
            "question": "Does Vera Rubin extend the lead?",
            "key_questions": [
                {"question": "Q one?", "stage": 2, "why": ""},
                {"question": "Q two?", "stage": 5, "why": ""},
            ],
            "decision_criteria": ["Buy below $140", "Sell above $250"],
        },
        TODAY,
    )
    assert brief["question"] == "Does Vera Rubin extend the lead?"
    assert [q["question"] for q in brief["key_questions"]] == ["Q one?", "Q two?"]
    assert "decision_rules" not in brief or brief["decision_rules"] == []
    assert not {"question", "key_questions", "decision_rules"} & set(brief["defaults_used"])


def test_defaults_follow_company_horizon_and_research_type():
    brief = apply_defaults({"company": COMPANY}, TODAY)
    later = apply_defaults(dict(brief, horizon="24 months", run_type="earnings_update"), TODAY)
    assert later["question"] == default_question(COMPANY, "24 months")
    assert [q["stage"] for q in later["key_questions"]] == [3, 4, 6]  # earnings-update questions
    one_own = apply_defaults(dict(brief, key_questions=[{"question": "Mine?", "stage": 3}]), TODAY)
    assert one_own["key_questions"][0]["question"] == "Mine?" and len(one_own["key_questions"]) == 3
    assert is_default(one_own, "key_questions")  # topped up to the 2 needed


def test_existing_complete_briefs_are_unchanged():
    assert apply_defaults(VALID[StageId.BRIEF]) == VALID[StageId.BRIEF]


def test_start_run_with_company_and_deliverables_reaches_stage_2(wf, runs):
    run = runs.start("NVDA", "NVDA")
    brief = {"company": COMPANY, "deliverables": DELIVERABLES}  # defaults filled on save
    wf.create_draft(run.run_id, StageId.BRIEF, brief)
    approved = wf.approve(run.run_id, StageId.BRIEF)
    assert is_default(approved.payload, "question")
    nxt = wf.create_draft(run.run_id, StageId.BUSINESS)
    assert nxt.input.inherited["brief"]["company"]["ticker"] == "NVDA"


def test_default_rules_score_against_a_valuation():
    valuation = {
        "football_field": [
            {"case": "downside", "blended": 85.0},
            {"case": "probability-weighted", "blended": 164.0},
        ],
        "wacc_build": {"share_price": {"value": 159.2}},
    }
    results = evaluate(DEFAULT_RULES, valuation)
    # expected return +3% misses the 15% hurdle; the downside case (-47%) stays inside the -50% limit
    assert [r.status for r in results] == ["not_met", "not_met"]
    assert triggered(results) == []
    deeper = {
        **valuation,
        "football_field": [{"case": "downside", "blended": 70.0}, valuation["football_field"][1]],
    }
    assert triggered(evaluate(DEFAULT_RULES, deeper)) == ["avoid"]  # -56% breaches -50%


def test_form_blank_fields_become_defaults_and_note_says_so():
    start = json.dumps({"company": COMPANY, "deliverables": DELIVERABLES})
    values = form.fields_from_payload(start)
    out = json.loads(form.payload_from_fields(start, values))
    assert out["question"].startswith("Is NVIDIA Corporation (NVDA) attractive")
    assert is_default(out, "key_questions")
    note = json.dumps(form.defaults_note(json.dumps(out)).to_plotly_json(), default=str)
    assert "Using defaults" in note and "question" in note
    items = json.dumps([li.to_plotly_json() for li in form.checklist(json.dumps(out))], default=str)
    assert "default" in items and "erw-check-bad" not in items


def test_stage6_default_key_questions_do_not_block():
    spec = STAGES[StageId.VIEW]
    view = dict(VALID[StageId.VIEW])
    brief = apply_defaults({"company": COMPANY, "framing": "buy_side"}, TODAY)  # VALID is a buy-side view
    assert spec.context_issues(spec.parse(view), {"brief": brief}) == []
    own = dict(brief, key_questions=[{"question": "Mine?", "stage": 3}, {"question": "Yours?", "stage": 5}])
    own["defaults_used"] = [u for u in brief["defaults_used"] if u != "key_questions"]
    assert any("not answered" in i for i in spec.context_issues(spec.parse(view), {"brief": own}))
