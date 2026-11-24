"""Stage 1 brief form: payload <-> fields round trip and page wiring."""

from __future__ import annotations

import json

from app.pages import stage1_brief as form
from erw.domain.models import StageId
from erw.domain.stages import STAGES
from tests.fixtures_payloads import VALID


def _payload(**overrides):
    data = json.loads(json.dumps(VALID[StageId.BRIEF]))
    data.update(overrides)
    return json.dumps(data)


def test_round_trip_keeps_a_valid_brief_valid():
    text = _payload(deliverables=["DCF valuation", "Investment memo", "Channel checks"])
    rebuilt = json.loads(form.payload_from_fields(text, form.fields_from_payload(text)))
    original = json.loads(text)
    assert rebuilt == original
    assert STAGES[StageId.BRIEF].approval_issues(rebuilt) == []


def test_known_and_other_deliverables_are_split_and_rejoined():
    text = _payload(deliverables=["Investment memo", "Channel checks"])
    values = dict(zip([n for n, _ in form.FIELDS], form.fields_from_payload(text), strict=True))
    assert values["deliverables"] == ["Investment memo"]
    assert values["deliverables-other"] == "Channel checks"


def test_fields_write_payload_and_keep_unknown_keys():
    text = json.dumps({"question": "", "extra_note": "keep me", "company": {"name": "", "cik": "1"}})
    values = dict(zip([n for n, _ in form.FIELDS], form.fields_from_payload(text), strict=True))
    values.update(
        {
            "question": "  Is COST a buy?  ",
            "ticker": "cost",
            "as-of": "2026-11-19",
            "horizon": "12 months",
            "deadline": "2026-12-15",
            "deliverables": ["Investment memo", "DCF valuation"],
            "criterion-0": "Buy if IRR > 10%",
            "criterion-2": "Sell if renewal < 89%",
            "kq-q-0": "Is the moat durable?",
            "kq-stage-0": "2",
            "kq-q-1": "What does the price imply?",
            "kq-stage-1": "5",
        }
    )
    out = json.loads(form.payload_from_fields(text, [values[n] for n, _ in form.FIELDS]))
    assert out["extra_note"] == "keep me"
    assert out["question"] == "Is COST a buy?"
    assert out["company"] == {"name": "", "cik": "1", "ticker": "COST"}
    assert out["deliverables"] == ["DCF valuation", "Investment memo"]  # checklist order
    assert out["decision_criteria"] == ["Buy if IRR > 10%", "Sell if renewal < 89%"]
    assert STAGES[StageId.BRIEF].approval_issues(out) == []


def test_more_criteria_than_rows_are_not_lost():
    criteria = [f"criterion {i}" for i in range(7)]
    text = _payload(decision_criteria=criteria)
    rebuilt = json.loads(form.payload_from_fields(text, form.fields_from_payload(text)))
    assert rebuilt["decision_criteria"] == criteria


def test_bad_json_gives_empty_form_defaults():
    values = form.fields_from_payload("{not json")
    assert values[0] == "new_idea" and values[1] == "sell_side"


def test_checklist_marks_missing_items():
    items = form.checklist(json.dumps({"question": "Q"}))
    labels = {li.children[1]: li.className for li in items}
    assert labels["Question"] == "erw-check-ok"
    # nothing to check yet, so these two pass
    assert labels["Each key question has a stage"] == labels["Decision rules complete"] == "erw-check-ok"
    assert [li.className for li in items].count("erw-check-bad") == len(items) - 3


def test_research_page_wires_brief_form(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    app = create_app()
    layout = app.layout()
    found = set()

    def walk(c):
        if getattr(c, "id", None) is not None:
            found.add(json.dumps(c.id, sort_keys=True) if isinstance(c.id, dict) else c.id)
        kids = getattr(c, "children", None)
        for k in kids if isinstance(kids, list | tuple) else [kids]:
            if hasattr(k, "to_plotly_json"):
                walk(k)

    walk(layout)
    for name, _ in form.FIELDS:
        assert form.fid(name) in found
    assert json.dumps({"type": "stage-payload", "stage": 1}, sort_keys=True) in found
    _factory.cache_clear()


def _values(text):
    return dict(zip([n for n, _ in form.FIELDS], form.fields_from_payload(text), strict=True))


def test_key_questions_and_rules_round_trip_with_percent_thresholds():
    text = _payload(
        key_questions=[
            {"question": "Durable?", "stage": 2, "why": "drivers"},
            {"question": "Priced in?", "stage": 5, "why": ""},
        ],
        decision_rules=[
            {"metric": "expected_return", "op": ">=", "threshold": 0.15, "action": "own", "label": ""}
        ],
    )
    v = _values(text)
    assert v["kq-q-0"] == "Durable?" and v["kq-stage-0"] == "2" and v["kq-stage-1"] == "5"
    assert v["rule-metric-0"] == "expected_return" and v["rule-thr-0"] == 15.0  # shown in %
    rebuilt = json.loads(form.payload_from_fields(text, [v[n] for n, _ in form.FIELDS]))
    assert rebuilt["key_questions"] == json.loads(text)["key_questions"]
    assert rebuilt["decision_rules"][0]["threshold"] == 0.15  # stored as a fraction


def test_brief_rules_for_key_questions_and_decision_rules():
    spec = STAGES[StageId.BRIEF]
    base = json.loads(_payload())
    one = dict(base, key_questions=[{"question": "Only one?", "stage": 3}])
    assert "need at least 2 key questions" in spec.approval_issues(one)
    no_stage = dict(base, key_questions=[{"question": "A?", "stage": 2}, {"question": "B?", "stage": 0}])
    assert any(i.startswith("key question 2 needs a stage") for i in spec.approval_issues(no_stage))
    bad_rule = dict(base, decision_rules=[{"metric": "nope", "op": ">=", "threshold": 0.1}])
    assert any(i.startswith("decision rule 1") for i in spec.approval_issues(bad_rule))
    # one free-text criterion plus one checked rule makes two criteria
    mixed = dict(
        base,
        decision_criteria=["Buy if renewal > 90%"],
        decision_rules=[{"metric": "expected_return", "op": ">=", "threshold": 0.15, "action": "own"}],
    )
    assert spec.approval_issues(mixed) == []


def test_suggest_fills_key_questions_and_rules_from_research_type():
    text = json.dumps({"run_type": "earnings_update", "key_questions": [{"question": "Mine?", "stage": 4}]})
    out = json.loads(form.suggest(text))
    assert out["key_questions"][0]["question"] == "Mine?"  # kept
    assert len(out["key_questions"]) == 4 and {q["stage"] for q in out["key_questions"][1:]} == {3, 4, 6}
    assert out["decision_rules"][0]["metric"] == "expected_return"


def test_framing_is_a_visible_required_choice_not_under_more_direction():
    """Dress rehearsal 2, gap 9: framing defaulted to buy-side and sat under "more direction"."""
    layout = form.work_area()
    details = next(c for c in layout.children if type(c).__name__ == "Details")
    assert "brief-framing" not in json.dumps(details.to_plotly_json(), default=str)
    whole = json.dumps(layout.to_plotly_json(), default=str)
    assert "brief-framing" in whole and "Who the research is for" in whole
    framing = _find(layout, "brief-framing")
    assert framing.value == "sell_side" and framing.options[0]["value"] == "sell_side"


def _find(node, cid):
    if getattr(node, "id", None) == cid:
        return node
    kids = getattr(node, "children", None)
    for k in kids if isinstance(kids, list) else [kids] if kids is not None else []:
        if hasattr(k, "to_plotly_json") and (hit := _find(k, cid)) is not None:
            return hit
    return None
