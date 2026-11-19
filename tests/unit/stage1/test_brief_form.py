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
    assert values[0] == "new_idea" and values[1] == "buy_side"


def test_checklist_marks_missing_items():
    items = form.checklist(json.dumps({"question": "Q"}))
    classes = [li.className for li in items]
    assert classes[0] == "erw-check-ok"
    assert classes.count("erw-check-bad") == len(items) - 1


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
