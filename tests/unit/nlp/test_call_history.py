"""Call-sentiment history for the Coverage company page."""

from __future__ import annotations

from app.pages import stage2_sentiment as page
from erw.domain.models import Decision, StageId
from erw.services.call_sentiment import company_calls
from tests.fixtures_payloads import VALID


def _summary(source, tone, qa):
    return {
        "source": source,
        "model": "test",
        "sentences": 10,
        "tone": tone,
        "shares": {"positive": 0.5, "neutral": 0.3, "negative": 0.2},
        "by_section": {"Prepared remarks": tone + 0.1, "Q&A": qa},
        "outlook_tone": tone,
    }


def _accept(wf, run_id, stage, summary):
    out = wf.add_proposals(run_id, stage, [page.build_proposal(summary, wf.current(run_id, stage))])
    pending = [p for p in out.proposals if p.decision is None]
    wf.decide_proposal(run_id, stage, pending[-1].proposal_id, Decision.ACCEPTED)


def _approve(wf, run_id, stage, payload):
    wf.create_draft(run_id, stage, payload)
    wf.submit(run_id, stage)
    wf.approve(run_id, stage)


def test_company_calls_collects_across_runs_oldest_first(wf, runs, session_factory):
    first = runs.start("Initiation", "NWF")
    _approve(wf, first.run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    _accept(wf, first.run_id, StageId.BUSINESS, _summary("Q1 call", 0.6, 0.5))
    _accept(wf, first.run_id, StageId.BUSINESS, _summary("Q2 call", 0.4, 0.2))

    update = runs.start("Q3 update", "nwf")
    _approve(wf, update.run_id, StageId.BRIEF, {**VALID[StageId.BRIEF], "run_type": "earnings_update"})
    _approve(wf, update.run_id, StageId.BUSINESS, {**VALID[StageId.BUSINESS], "earnings_call_sentiment": []})
    _accept(wf, update.run_id, StageId.HISTORY, _summary("Q3 call", -0.1, -0.6))

    runs.start("Other company", "XYZ")
    points = company_calls(session_factory, "NWF")
    assert [p.source for p in points] == ["Q1 call", "Q2 call", "Q3 call"]
    assert points[-1].stage == StageId.HISTORY and points[-1].qa == -0.6
    assert company_calls(session_factory, "XYZ") == []
    assert company_calls(session_factory, "") == []


def test_section_renders_empty_and_with_data(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.components import call_sentiment_chart as chart
    from app.services import _factory, runs, workflow

    _factory.cache_clear()
    assert "No scored calls yet" in str(chart.section("NWF").to_plotly_json())
    wf = workflow()
    run = runs().start("Initiation", "NWF")
    _approve(wf, run.run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    _accept(wf, run.run_id, StageId.BUSINESS, _summary("Q1 call", 0.6, 0.5))
    _accept(wf, run.run_id, StageId.BUSINESS, _summary("Q2 call", 0.2, -0.3))
    card = str(chart.section("NWF").to_plotly_json())
    assert "Latest call (Q2 call) net tone +0.20, -0.40 vs the previous call" in card
    fig = chart.figure(company_calls(_factory(), "NWF"))
    assert [t.name for t in fig.data] == ["Net tone", "Prepared remarks", "Q&A"]
    assert list(fig.data[2].y) == [0.5, -0.3]
    _factory.cache_clear()
