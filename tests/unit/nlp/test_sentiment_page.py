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
