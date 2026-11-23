"""A Stage 4 draft is stored with its statements recomputed, whichever way it is written.

Regression for the ADBE run: every suggestion was accepted (the base year among them) and Save draft
pressed, yet the checklist stayed on "statements are out of date: press Save draft to recalculate". The
page only recalculates when an input on it changes, and accepting a proposal wrote the base year without
statements, so both the accept and the save stored a forecast the approval check called stale.
"""

from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path

import pytest

from erw.agents.stage3_history import _fact_row
from erw.domain.models import Decision, Proposal, StageId
from erw.domain.stages import STAGES
from erw.engine.forecast import default_cases, recalc
from erw.engine.history import base_rates, base_year, history_table
from erw.ingest.xbrl import extract
from tests.fixtures_payloads import VALID

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "companyfacts_nvda.json"


@lru_cache(maxsize=1)
def _table():  # type: ignore[no-untyped-def]
    facts = [_fact_row(f) for f in extract(json.loads(FIX.read_text(encoding="utf-8")))]
    return history_table(facts)


def _base() -> dict:
    return copy.deepcopy(base_year(_table()))


def _rates() -> dict:
    return copy.deepcopy(base_rates(_table()))


def _stale(stage_payload: dict) -> list[str]:
    return [i for i in STAGES[StageId.FORECAST].approval_issues(stage_payload) if "out of date" in i]


@pytest.fixture
def run_id(runs):
    return runs.start("Stage 4 recalculation", "COST").run_id


def _approve_upstream(wf, run_id):
    for s in StageId:
        if s < StageId.FORECAST:
            wf.create_draft(run_id, s, VALID[s])
            wf.approve_stage(run_id, s)


def test_prepare_recomputes_an_engine_forecast_and_leaves_others_alone():
    base = _base()
    raw = {"schedules": {"base": base, "base_rates": _rates()}, "assumptions": default_cases(base, _rates())}
    assert raw.get("statements") in (None, {})
    stored = STAGES[StageId.FORECAST].prepare(raw)
    assert stored["statements"] == recalc(raw)["statements"] and stored["statements"]
    assert not _stale(stored)
    # no engine assumptions or no base year: nothing to recompute, the payload is kept as given
    plain = {"statements": {"x": 1}}
    assert STAGES[StageId.FORECAST].prepare(plain) is plain
    no_base = {"assumptions": raw["assumptions"], "schedules": {}}
    assert STAGES[StageId.FORECAST].prepare(no_base) is no_base


def test_accepting_the_base_year_then_saving_an_unrecalculated_page_is_not_stale(wf, run_id):
    _approve_upstream(wf, run_id)
    base, rates = _base(), _rates()
    # the agent's draft: assumptions only, the base year and rates still to be accepted
    wf.create_draft(run_id, StageId.FORECAST, {"assumptions": default_cases(base, rates), "statements": {}})
    props = [
        Proposal(agent_id="test", target_path="schedules.base", proposed_value=base, rationale="base year"),
        Proposal(
            agent_id="test", target_path="schedules.base_rates", proposed_value=rates, rationale="rates"
        ),
    ]
    wf.add_proposals(run_id, StageId.FORECAST, props)
    out = wf.decide_proposals(run_id, StageId.FORECAST, [p.proposal_id for p in props], Decision.ACCEPTED)
    assert out.payload["statements"], "accepting the base year stores the recalculated statements"
    assert not _stale(out.payload)

    # the page saves what it holds, which (as on the ADBE run) never recalculated: still not stale
    page_text = dict(out.payload, statements={}, model_checks={})
    saved = wf.update_draft(run_id, StageId.FORECAST, page_text)
    assert saved.payload["statements"] == out.payload["statements"]
    assert not _stale(saved.payload)
