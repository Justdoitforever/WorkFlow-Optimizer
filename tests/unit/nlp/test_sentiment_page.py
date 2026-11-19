"""Stage 2 sentiment card: rendering, proposal building and wiring (no model needed)."""

from __future__ import annotations

import json

from app.pages import stage2_sentiment as page
from erw.domain.models import ClaimType, Decision, StageId
from erw.nlp import finbert
from tests.unit.nlp.test_finbert import CALL, KeywordBackend


def _res():
    return finbert.analyze(CALL, KeywordBackend(), source="Northwind Q3 FY26")


def test_results_view_renders():
    assert page.results_view(_res()).to_plotly_json()


def test_proposal_appends_to_existing_summaries(wf, runs):
    from tests.unit.test_pipeline import approve_stage

    run_id = runs.start("Northwind", "NWF").run_id
    approve_stage(wf, run_id, StageId.BRIEF)
    summary = _res().summary()
    out = wf.add_proposals(
        run_id, StageId.BUSINESS, [page.build_proposal(summary, wf.current(run_id, StageId.BUSINESS))]
    )
    prop = out.proposals[0]
    assert prop.target_path == "earnings_call_sentiment" and prop.claim_type == ClaimType.AI_GENERATED
    assert prop.evidence[0].ref == "Northwind Q3 FY26"
    wf.decide_proposal(run_id, StageId.BUSINESS, prop.proposal_id, Decision.ACCEPTED)
    cur = wf.current(run_id, StageId.BUSINESS)
    assert cur.payload["earnings_call_sentiment"] == [summary]
    second = page.build_proposal(summary, cur)
    assert len(second.proposed_value) == 2


def test_stage2_card_is_wired(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    app = create_app()
    found = set()

    def walk(c):
        if getattr(c, "id", None) is not None:
            found.add(json.dumps(c.id, sort_keys=True) if isinstance(c.id, dict) else c.id)
        kids = getattr(c, "children", None)
        for k in kids if isinstance(kids, list | tuple) else [kids]:
            if hasattr(k, "to_plotly_json"):
                walk(k)

    walk(app.layout())
    for name in ("upload", "source", "text", "run", "propose", "msg", "results", "store", "file"):
        assert page.sid(name) in found
    for cb in app.callback_map.values():
        for dep in cb["inputs"] + cb["state"]:
            key = json.dumps(dep["id"], sort_keys=True) if isinstance(dep["id"], dict) else dep["id"]
            if isinstance(dep["id"], str) and dep["id"].startswith("sent-"):
                assert key in found
    _factory.cache_clear()


# ------------------------------------------------------------------ earnings-update reader (Stage 3)
def test_compare_reports_change_per_metric():
    now = {
        "tone": 0.1,
        "by_section": {"Prepared remarks": 0.3, "Q&A": -0.2},
        "outlook_tone": None,
        "shares": {"negative": 0.3},
    }
    prev = {
        "tone": 0.25,
        "by_section": {"Prepared remarks": 0.3, "Q&A": 0.1},
        "outlook_tone": 0.2,
        "shares": {"negative": 0.2},
    }
    rows = {r["metric"]: r for r in finbert.compare(now, prev)}
    assert round(rows["Net tone"]["change"], 6) == -0.15
    assert round(rows["Q&A"]["change"], 6) == -0.3
    assert rows["Outlook language"]["change"] is None
    assert rows["Negative share"]["higher_is_better"] is False
    assert page.comparison_view(now, prev).to_plotly_json()


def test_proposal_records_change_vs_previous_call():
    now, prev = _res().summary(), {**_res().summary(), "tone": 0.5, "source": "Q2 call"}
    prop = page.build_proposal(now, None, previous=prev)
    record = prop.proposed_value[-1]
    assert record["compared_with"]["source"] == "Q2 call"
    assert round(record["compared_with"]["changes"]["Net tone"], 6) == round(now["tone"] - 0.5, 6)
    assert "vs Q2 call" in prop.rationale


def test_earnings_update_detection_and_prior_calls(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.services import _factory, runs, workflow
    from tests.fixtures_payloads import VALID

    _factory.cache_clear()
    wf = workflow()
    old = runs().start("Northwind new idea", "NWF")
    wf.create_draft(old.run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    wf.submit(old.run_id, StageId.BRIEF)
    wf.approve(old.run_id, StageId.BRIEF)
    earlier = {**_res().summary(), "source": "Q2 FY26 call"}
    out = wf.add_proposals(old.run_id, StageId.BUSINESS, [page.build_proposal(earlier, None)])
    wf.decide_proposal(old.run_id, StageId.BUSINESS, out.proposals[0].proposal_id, Decision.ACCEPTED)

    new = runs().start("Northwind Q3 update", "NWF")
    assert not page.is_earnings_update(new.run_id)
    wf.create_draft(new.run_id, StageId.BRIEF, {**VALID[StageId.BRIEF], "run_type": "earnings_update"})
    assert page.is_earnings_update(new.run_id)
    prior = page.prior_calls(new.run_id)
    assert [c["source"] for c in prior] == ["Q2 FY26 call"]
    assert page.prior_calls(old.run_id) == []  # nothing earlier than the first run
    other = runs().start("Different company", "XYZ")
    assert page.prior_calls(other.run_id) == []
    _factory.cache_clear()


def test_stage3_earnings_card_is_wired(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    app = create_app()
    found = set()

    def walk(c):
        if getattr(c, "id", None) is not None and isinstance(c.id, str):
            found.add(c.id)
        kids = getattr(c, "children", None)
        for k in kids if isinstance(kids, list | tuple) else [kids]:
            if hasattr(k, "to_plotly_json"):
                walk(k)

    walk(app.layout())
    for name in ("wrap", "upload", "text", "run", "propose", "compare", "compare-view", "prior", "store"):
        assert page.EARNINGS.id(name) in found
    for cb in app.callback_map.values():
        for dep in cb["inputs"] + cb["state"]:
            if isinstance(dep["id"], str) and dep["id"].startswith("sent"):
                assert dep["id"] in found, dep
    _factory.cache_clear()
