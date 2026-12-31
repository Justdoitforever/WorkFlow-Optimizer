"""Suggested updates: each item is mapped to the stage it touches, with why; nothing is applied."""

# ruff: noqa: E501 - fixture text is kept as the documents write it

from __future__ import annotations

from datetime import UTC, datetime

from erw.db.tables import ResearchRunRow, StageOutputRow
from erw.db.tables_auto import FilingCheckRow, RunUpdateRow
from erw.ingest import news_events as ne
from erw.services import news
from erw.services import news_suggest as sg

T0 = datetime(2026, 11, 1, tzinfo=UTC)


def add_run(session_factory, run_id, ticker, *, done=False, at=T0):
    with session_factory.begin() as s:
        s.add(
            ResearchRunRow(
                run_id=run_id,
                title=f"{ticker} question",
                ticker=ticker,
                run_type="new_idea",
                framing="buy_side",
                created_by="a",
                created_at=at,
            )
        )
        if done:
            s.add(
                StageOutputRow(
                    output_id=f"o_{run_id}", run_id=run_id, stage=6, version=1, status="approved", payload_json={},
                    input_json={}, parent_output_ids=[], evidence_ids=[], author="a", note="", approved_at=at, created_at=at,
                )
            )  # fmt: skip


def item(kind, date="2026-11-20", tags=None, **detail):
    et = ne.EVENTS.get(kind)
    return news.Item(
        "n_1",
        "ACME",
        kind,
        et.importance if et else 3,
        "headline",
        date,
        detail={"tags": tags or [kind], **detail},
    )


def actions(found):
    return [(s.action, s.stage) for s in found]


def test_a_watchlist_company_with_no_run_gets_one_suggestion_to_start_one(session_factory):
    res = sg.research(session_factory)
    (only,) = sg.suggest(item("results"), res.get("ACME"))
    assert (
        only.action == sg.START and "Start a research run on ACME" == only.label and "watchlist" in only.why
    )


def test_results_offer_the_earnings_update_for_a_completed_run(session_factory):
    add_run(session_factory, "run_1", "ACME", done=True)
    res = sg.research(session_factory)["ACME"]
    assert res.done and res.master_run_id == "run_1"
    (s1,) = sg.suggest(item("results"), res)
    assert s1.action == sg.UPDATE and s1.run_id == "run_1" and "Run the earnings update" == s1.label
    assert "nothing in the approved run changes" in s1.why
    # ... or open the update run that already exists
    add_run(session_factory, "run_2", "ACME")
    with session_factory.begin() as s:
        s.add(
            RunUpdateRow(
                run_id="run_2",
                base_run_id="run_1",
                ticker="ACME",
                since="2026-08-01",
                filings=[],
                created_at=T0,
            )
        )
    (s2,) = sg.suggest(item("quarterly_report"), sg.research(session_factory)["ACME"])
    assert s2.action == sg.OPEN_RUN and s2.run_id == "run_2"


def test_results_already_in_the_approved_run_are_said_to_be(session_factory):
    add_run(session_factory, "run_1", "ACME", done=True)
    with session_factory.begin() as s:
        s.add(
            FilingCheckRow(
                ticker="ACME",
                cik="1",
                run_id="run_1",
                since="2026-11-25",
                ok=True,
                error="",
                filings=[],
                checked_at=T0,
            )
        )
    (only,) = sg.suggest(item("results", "2026-11-20"), sg.research(session_factory)["ACME"])
    assert only.action == sg.NONE and only.label == "Already in your research" and "2026-11-25" in only.why
    (newer,) = sg.suggest(item("results", "2026-11-26"), sg.research(session_factory)["ACME"])
    assert newer.action == sg.UPDATE


def test_results_for_a_run_in_progress_point_at_stage_3(session_factory):
    add_run(session_factory, "run_1", "ACME")
    (only,) = sg.suggest(item("results"), sg.research(session_factory)["ACME"])
    assert (only.action, only.stage, only.run_id) == (sg.STAGE, 3, "run_1")


def test_each_kind_goes_to_the_stage_it_touches(session_factory):
    add_run(session_factory, "run_1", "ACME")
    res = sg.research(session_factory)["ACME"]
    assert actions(sg.suggest(item("guidance"), res)) == [(sg.STAGE, 4)]
    assert actions(sg.suggest(item("acquisition"), res)) == [(sg.MNA, 0), (sg.STAGE, 4)]
    assert actions(sg.suggest(item("split"), res)) == [(sg.STAGE, 3), (sg.STAGE, 5)]
    assert actions(sg.suggest(item("executive_change"), res)) == [(sg.STAGE, 2), (sg.STAGE, 6)]
    assert actions(sg.suggest(item("annual_report"), res)) == [(sg.STAGE, 2), (sg.STAGE, 3)]
    assert actions(sg.suggest(item("impairment"), res)) == [(sg.STAGE, 3), (sg.STAGE, 4)]
    assert actions(sg.suggest(item("financing"), res)) == [(sg.STAGE, 4)]
    for s in sg.suggest(item("split"), res):
        assert s.why and "Stage" in s.label and "ACME question" in s.why


def test_results_with_guidance_offer_both(session_factory):
    add_run(session_factory, "run_1", "ACME", done=True)
    found = sg.suggest(item("results", tags=["results", "guidance"]), sg.research(session_factory)["ACME"])
    assert actions(found) == [(sg.UPDATE, 0), (sg.STAGE, 4)]


def test_an_item_that_touches_nothing_says_so(session_factory):
    add_run(session_factory, "run_1", "ACME")
    (only,) = sg.suggest(item("results_date"), sg.research(session_factory)["ACME"])
    assert only.action == sg.NONE and only.label == "Nothing in your research is affected" and only.why


def test_an_industry_event_uses_the_librarys_targets(session_factory):
    add_run(session_factory, "run_1", "ACME")
    ev = next(e for e in ne.industry_events("airlines") if e["key"] == "traffic_update")
    it = item("traffic_update", industry={"key": ev["key"], "label": ev["label"], "affects": ev["affects"]})
    (only,) = sg.suggest(it, sg.research(session_factory)["ACME"])
    assert (only.action, only.stage) == (sg.STAGE, 4) and "load factor" in only.why


def test_stage_links_open_the_run_in_progress_before_the_approved_one(session_factory):
    add_run(session_factory, "run_1", "ACME", done=True)
    add_run(session_factory, "run_2", "ACME", at=datetime(2026, 11, 5, tzinfo=UTC))
    res = sg.research(session_factory)["ACME"]
    assert res.run_id == "run_2" and not res.done and res.master_run_id == "run_1"
