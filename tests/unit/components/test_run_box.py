"""Research page run box: one search box opens a run or starts a new one (app/components/run_box.py)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from dash import no_update

from app.components import run_box
from erw.domain import models
from erw.domain.models import StageId, Status
from erw.services.repository import Repository
from tests.fixtures_payloads import VALID


def _text(component) -> str:  # type: ignore[no-untyped-def]
    if component is None:
        return ""
    if isinstance(component, str):
        return component
    if isinstance(component, list):
        return " ".join(_text(c) for c in component)
    return _text(getattr(component, "children", None))


def test_progress_is_first_stage_not_approved():
    assert run_box.progress({}) == (StageId.BRIEF, "not_started")
    statuses = {StageId.BRIEF: Status.APPROVED, StageId.BUSINESS: Status.APPROVED}
    statuses[StageId.HISTORY] = "in_review"
    assert run_box.progress(statuses) == (StageId.HISTORY, "in_review")
    assert run_box.progress(dict.fromkeys(StageId, Status.APPROVED)) == (None, run_box.DONE)


def test_run_statuses_reads_the_workflow(wf, runs):
    run = runs.start("Own it?", "NVDA")
    assert run_box.progress(run_box.run_statuses(wf, run.run_id)) == (StageId.BRIEF, "not_started")
    wf.create_draft(run.run_id, StageId.BRIEF, VALID[StageId.BRIEF], author="tester")
    wf.approve(run.run_id, StageId.BRIEF)
    assert run_box.progress(run_box.run_statuses(wf, run.run_id)) == (StageId.BUSINESS, "not_started")


def test_badge_names_stage_and_status():
    badge = run_box.status_badge(StageId.HISTORY, "in_review")
    assert _text(badge) == "Stage 3 Historical results · In review"
    assert "erw-badge-in_review" in run_box.status_badge(StageId.HISTORY, "in_review").className
    assert _text(run_box.status_badge(None, run_box.DONE)) == "All 6 stages approved"


def test_options_at_rest_list_every_run_with_status(runs):
    a, b = runs.start("Own it after the beat?", "NVDA"), runs.start("Membership fees priced in?", "COST")
    opts = run_box.options([a, b], {a.run_id: (StageId.HISTORY, "in_review")})
    assert [o["value"] for o in opts] == ["head:open", a.run_id, b.run_id]
    opts = opts[1:]
    assert opts[0]["search"] == "NVDA Own it after the beat?"
    assert "Stage 3 Historical results" in _text(opts[0]["label"])
    assert "Stage 1 Research brief · Not started" in _text(opts[1]["label"])  # no status known yet


def test_typing_adds_start_choices_and_keeps_every_run(runs):
    a, b = runs.start("Own it after the beat?", "NVDA"), runs.start("Membership fees priced in?", "COST")
    opts = run_box.options([a, b], {}, "cost")
    values = [o["value"] for o in opts]
    # every run stays, so the open run is never dropped as "not an option"; the dropdown filters by "search"
    assert values == ["head:open", a.run_id, b.run_id, "head:new", "new:cost", "ask:cost"]
    heads = [o for o in opts if o.get("disabled")]
    assert [o["value"] for o in heads] == ["head:open", "head:new"]
    assert all(o["search"] == "cost" for o in heads + opts[-2:])  # kept by the client filter
    assert "with a question" in _text(opts[-1]["label"])


def test_open_header_is_always_first_and_hidden_when_no_run_matches(runs):
    a = runs.start("Own it after the beat?", "NVDA")
    opts = run_box.options([a], {}, "msft")
    assert [o["value"] for o in opts] == ["head:open", a.run_id, "head:new", "new:msft", "ask:msft"]
    assert opts[0]["search"] == ""  # nothing to open: the dropdown's filter drops the heading


def test_matches_needs_every_word():
    run = type("R", (), {"ticker": "NVDA", "title": "Own it after the beat?"})()
    assert run_box.matches(run, "nvda beat")
    assert not run_box.matches(run, "nvda margin")


@pytest.mark.parametrize(
    ("value", "parsed"),
    [
        ("run_abc", ("open", "run_abc")),
        ("new: Costco ", ("new", "Costco")),
        ("ask:COST", ("ask", "COST")),
        ("head:new", ("none", "")),
        (None, ("none", "")),
    ],
)
def test_parse(value, parsed):
    assert run_box.parse(value) == parsed


# ------------------------------------------------------------------ the page callback


@pytest.fixture
def page(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.pages import research
    from app.services import _factory

    _factory.cache_clear()
    started: list[tuple[str, str]] = []

    def fake_start(company, question=""):  # type: ignore[no-untyped-def]
        started.append((company, question))
        run = research.runs().start(question or company, company.upper())
        return run, f"Found {company}.", True

    monkeypatch.setattr(research, "start_run", fake_start)
    research.started = started  # type: ignore[attr-defined]
    yield research
    _factory.cache_clear()


def test_layout_has_one_box_and_hidden_run_id(page):
    run = page.runs().start("Own it?", "NVDA")
    layout = page.layout()
    box = _find(layout, "research-find")
    hidden = _find(layout, "research-run")
    assert box.value == run.run_id and hidden.value == run.run_id and hidden.type == "hidden"
    assert [o["value"] for o in box.options] == ["head:open", run.run_id]
    assert _find(layout, "research-new").is_open is False


def _find(component, cid):  # type: ignore[no-untyped-def]
    if getattr(component, "id", None) == cid:
        return component
    kids = getattr(component, "children", None)
    for kid in kids if isinstance(kids, list) else [kids]:
        if kid is not None and not isinstance(kid, str) and (hit := _find(kid, cid)) is not None:
            return hit
    return None


def test_typing_refreshes_options_only(page):
    out = page.run_box_action("research-find.search_value", "cost", None, None, None, None)
    assert [o["value"] for o in out[0]][-2:] == ["new:cost", "ask:cost"]
    assert all(v is no_update for v in out[1:])


def test_picking_a_run_opens_it_and_clears_the_old_message(page):
    a, b = page.runs().start("A?", "NVDA"), page.runs().start("B?", "COST")
    out = page.run_box_action("research-find.value", None, b.run_id, a.run_id, None, None)
    assert out[2] == b.run_id and out[3] is False and out[6] is None
    same = page.run_box_action("research-find.value", None, a.run_id, a.run_id, None, None)
    assert all(v is no_update for v in same[1:])  # only the options refresh (dropping typed choices)
    assert [o["value"] for o in same[0]] == ["head:open", b.run_id, a.run_id]


def test_runs_started_in_one_clock_tick_list_newest_first(runs, session_factory):
    # Windows clocks tick every ~15 ms, so two quick starts can share created_at: insertion order decides
    tick = datetime(2026, 1, 2, tzinfo=UTC)
    made = [models.ResearchRun(title=q, created_by="t", created_at=tick) for q in ("A?", "B?", "C?")]
    for run in made:
        with session_factory.begin() as s:
            Repository(s).add_run(run)
    assert [r.run_id for r in runs.list()] == [r.run_id for r in reversed(made)]


def test_new_run_choice_starts_at_once(page):
    out = page.run_box_action("research-find.value", None, "new:cost", None, None, None)
    assert page.started == [("cost", "")]
    new_id = out[2]
    assert out[1] == new_id and new_id.startswith("run")
    assert new_id in [o["value"] for o in out[0]]
    assert "Found cost." in _text(out[6].children)


def test_question_choice_opens_the_form_and_keeps_the_open_run(page):
    a = page.runs().start("A?", "NVDA")
    out = page.run_box_action("research-find.value", None, "ask:COST", a.run_id, None, None)
    assert out[1] == a.run_id  # the box goes back to the open run
    assert out[2] is no_update and out[3] is True and out[4] == "COST" and out[5] == ""
    assert page.started == []


def test_form_start_uses_company_and_question(page):
    out = page.run_box_action("research-start.n_clicks", None, None, None, "COST", "Fees priced in?")
    assert page.started == [("COST", "Fees priced in?")]
    assert out[3] is False and out[4] == "" and out[5] == ""
    enter = page.run_box_action("research-title.n_submit", None, None, None, "MSFT", "")
    assert page.started[-1] == ("MSFT", "") and enter[2].startswith("run")


def test_form_needs_company_or_question(page):
    out = page.run_box_action("research-start.n_clicks", None, None, None, " ", "")
    assert page.started == [] and "Type a company" in _text(out[6].children)


def test_cancel_closes_the_form(page):
    out = page.run_box_action("research-new-cancel.n_clicks", None, None, None, None, None)
    assert out[3] is False and all(v is no_update for i, v in enumerate(out) if i != 3)
