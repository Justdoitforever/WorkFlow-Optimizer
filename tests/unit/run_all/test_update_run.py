"""The earnings update: what the update run starts from (roll-forward), the comparisons the note makes,
and the note itself. Where there is nothing to compare with, no beat or miss is stated."""

from __future__ import annotations

import copy

import pytest

from erw.domain.models import RunType, StageId, Status, UserInput
from erw.domain.stages.stage6_templates import SELL_SIDE, UPDATE_LAYOUT, report_template, template_for
from erw.engine import quarters as qt
from erw.services import coverage as cov
from erw.services import new_filings as nf
from erw.services import report_draft as rdft
from erw.services import run_all, update_run
from erw.services.repository import Repository
from tests.fixtures_payloads import VALID
from tests.unit.exhibits.test_exhibits import industrial
from tests.unit.run_all.test_new_filings import HISTORY, TYPED_FORECAST, Edgar, completed

FILINGS = [
    {
        "form": "10-Q",
        "accession": "0000000000-26-000002",
        "filed": "2026-07-30",
        "report_date": "2026-06-30",
        "items": "",
        "url": "https://www.sec.gov/Archives/edgar/data/1/000000000026000002/q2.htm",
        "label": "10-Q for the period to 2026-06-30, filed 2026-07-30",
    }
]


def q(item, start, end, value, unit="USD", scale=1_000_000):
    return {
        "line_item": item,
        "period": f"3M {start}..{end}",
        "value": value,
        "unit": unit,
        "scale": scale,
        "source": "10-Q; us-gaap:Revenues",
        "status": "approved",
    }


def quarters_2025_and_q1():
    """Quarterly revenue and EPS for FY2025 and Q1 FY2026 (fiscal years end on 31 December)."""
    ends = ["2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31"]
    rev = [340.0, 360.0, 370.0, 394.1, 380.0]
    eps = [1.00, 1.10, 1.15, 1.20, 1.18]
    out = []
    for i in range(5):
        out.append(q("revenue", ends[i], ends[i + 1], rev[i]))
        out.append(q("eps_diluted", ends[i], ends[i + 1], eps[i], unit="USD/shares", scale=1))
    return out


def base_and_new():
    """(the earlier approved history and forecast, the history after Q2 FY2026 was added)."""
    inh = industrial()
    base_hist = {"facts": inh["history"]["facts"] + quarters_2025_and_q1()}
    block = qt.current_year_block(base_hist["facts"], {"periods": ["FY2026E"]}, ["2024-12-31", "2025-12-31"])
    forecast = copy.deepcopy(inh["forecast"])
    forecast["schedules"] = {"current_year": block}
    new_hist = {
        "facts": base_hist["facts"]
        + [
            q("revenue", "2026-03-31", "2026-06-30", 410.0),
            q("eps_diluted", "2026-03-31", "2026-06-30", 1.30, unit="USD/shares", scale=1),
        ]
    }
    return inh, base_hist, forecast, new_hist


# ------------------------------------------------------------------ creating the update, roll-forward
def test_one_click_carries_the_approved_run_and_starts_stage_3_on_its_history(wf, runs, session_factory):
    extra = {StageId.VIEW: {"rating_or_conviction": VALID[StageId.VIEW].get("rating_or_conviction", "")}}
    base = completed(wf, runs, extra=extra)
    nf.check_company(session_factory, cov.company(session_factory, "NVDA"), Edgar())

    made = update_run.create(wf, runs, base.run_id)

    with session_factory() as s:
        run = Repository(s).get_run(made.run_id)
        link = update_run.link(s, made.run_id)
        assert link.base_run_id == base.run_id and link.since == "2026-05-20"
        assert [f["form"] for f in link.filings] == ["8-K", "10-Q", "8-K"]
    assert run.run_type == RunType.EARNINGS_UPDATE and run.ticker == "NVDA"
    assert made.carried == [1, 2] and not made.held
    for st in (StageId.BRIEF, StageId.BUSINESS):
        out = wf.approved(made.run_id, st)
        assert out is not None and out.payload == wf.approved(base.run_id, st).payload
        assert "Carried over unchanged" in out.note and base.run_id in out.note
    # Stage 3: a draft that holds the approved history, so the agent proposes only what is new
    hist = wf.current(made.run_id, StageId.HISTORY)
    assert hist.status == Status.DRAFT and hist.payload["facts"] == HISTORY["facts"]
    assert base.run_id in hist.note
    # nothing later is touched, and nothing beyond Stages 1 and 2 is approved
    assert all(
        wf.current(made.run_id, st) is None for st in (StageId.FORECAST, StageId.VALUATION, StageId.VIEW)
    )
    assert "Press Run all" in made.message and "carried over as approved" in made.message


def test_later_stages_start_from_the_approved_run_when_they_are_reached(wf, runs, session_factory):
    base = completed(wf, runs)
    nf.check_company(session_factory, cov.company(session_factory, "NVDA"), Edgar())
    made = update_run.create(wf, runs, base.run_id)
    wf.submit(made.run_id, StageId.HISTORY)
    wf.approve(made.run_id, StageId.HISTORY)

    forecast = wf.create_draft(made.run_id, StageId.FORECAST)
    assert forecast.payload == wf.approved(base.run_id, StageId.FORECAST).payload  # assumptions carried
    wf.submit(made.run_id, StageId.FORECAST)
    wf.approve(made.run_id, StageId.FORECAST)
    valuation = wf.create_draft(made.run_id, StageId.VALUATION)
    assert valuation.payload == wf.approved(base.run_id, StageId.VALUATION).payload
    wf.submit(made.run_id, StageId.VALUATION)
    wf.approve(made.run_id, StageId.VALUATION)

    view = wf.create_draft(made.run_id, StageId.VIEW)
    old = wf.approved(base.run_id, StageId.VIEW).payload
    assert view.payload["layout"] == UPDATE_LAYOUT
    assert view.payload["rating_or_conviction"] == old["rating_or_conviction"]  # the standing view
    assert view.payload.get("risks") == old.get("risks")
    assert not view.payload.get("report_doc") and not view.payload.get("sections")  # the text is new
    assert view.payload.get("price_target") is None  # the target comes from the updated valuation
    assert report_template(view.payload, view.input.inherited).name == "Earnings update note"


def test_inputs_the_analyst_added_are_carried_with_the_stage(wf, runs, session_factory):
    base = runs.start("NVDA new idea", "NVDA")
    for s in StageId:
        payload = copy.deepcopy(VALID[s])
        if s == StageId.HISTORY:
            payload = {**payload, "statements_tie": True, **copy.deepcopy(HISTORY)}
        if s == StageId.FORECAST:
            payload.update(copy.deepcopy(TYPED_FORECAST))
        wf.create_draft(base.run_id, s, payload)
        if s == StageId.FORECAST:
            wf.add_user_input(base.run_id, s, UserInput(kind="note", content="CET1 15.0%"))
        wf.submit(base.run_id, s)
        wf.approve(base.run_id, s)
    chk = nf.FilingCheck("NVDA", True, "2026-05-20", nf.filings_since(Edgar().submissions_doc, "2026-05-20"))
    made = update_run.create(wf, runs, base.run_id, chk)
    wf.submit(made.run_id, StageId.HISTORY)
    wf.approve(made.run_id, StageId.HISTORY)
    draft = wf.create_draft(made.run_id, StageId.FORECAST)
    assert [u.content for u in draft.input.user_inputs] == ["CET1 15.0%"]


def test_a_run_that_is_not_an_update_is_not_seeded(wf, runs):
    run = runs.start("plain", "COST")
    wf.create_draft(run.run_id, StageId.BRIEF)
    with wf.Session() as s:
        assert update_run.seed(Repository(s), run.run_id, StageId.BRIEF) is None
    assert update_run.context(run.run_id, wf.Session) is None


def test_an_update_needs_a_completed_run(wf, runs):
    run = runs.start("half done", "NVDA")
    wf.create_draft(run.run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    chk = nf.FilingCheck("NVDA", True, "2026-05-20", nf.filings_since(Edgar().submissions_doc, "2026-05-20"))
    with pytest.raises(update_run.UpdateError, match="completed run"):
        update_run.create(wf, runs, run.run_id, chk)
    assert len(runs.list()) == 1


def test_run_all_on_the_update_goes_to_stage_3_and_never_approves_it(wf, runs, session_factory):
    base = completed(wf, runs)
    nf.check_company(session_factory, cov.company(session_factory, "NVDA"), Edgar())
    made = update_run.create(wf, runs, base.run_id)
    calls = []

    def agent(wf_, run_id, stage):
        calls.append(stage)
        return "0 suggestions", None

    job = run_all.run(wf, made.run_id, run_agent=agent)
    assert calls == [StageId.HISTORY]
    assert [(s["stage"], s["action"]) for s in job["steps"]] == [(1, "skipped"), (2, "skipped"), (3, "ran")]
    assert wf.status(made.run_id, StageId.HISTORY) == Status.DRAFT


def test_roll_keeps_stages_whole_and_turns_the_report_into_the_update_note():
    assert update_run.roll(StageId.FORECAST, {"assumptions": {"g": 1}}) == {"assumptions": {"g": 1}}
    view = {"rating_or_conviction": "Buy", "price_target": 100.0, "report_doc": "# Old", "risks": ["a", "b"]}
    assert update_run.roll(StageId.VIEW, view) == {
        "rating_or_conviction": "Buy",
        "risks": ["a", "b"],
        "layout": UPDATE_LAYOUT,
    }


# ------------------------------------------------------------------ results against estimates
def test_the_new_quarter_is_compared_with_our_estimate_and_the_street():
    _inh, base_hist, forecast, new_hist = base_and_new()
    street = [
        {
            "metric": "revenue",
            "period": "Q2 FY2026",
            "value": 400.0,
            "broker": "A",
            "report_date": "2026-07-01",
        },
        {
            "metric": "revenue",
            "period": "Q2 FY2026",
            "value": 404.0,
            "broker": "B",
            "report_date": "2026-07-10",
        },
        # written after the results: it holds the actual, and is not consensus
        {
            "metric": "revenue",
            "period": "Q2 FY2026",
            "value": 410.0,
            "broker": "C",
            "report_date": "2026-07-31",
        },
        {
            "metric": "eps",
            "period": "Q2 FY2026",
            "value": 1.45,
            "broker": "A",
            "report_date": "2026-07-01",
            "basis": "non_gaap",
        },
    ]
    res = update_run.results(new_hist, base_hist, forecast, None, street, released="2026-07-30")
    assert res.period == "Q2 FY2026" and res.quarter
    rev = next(r for r in res.rows if r.line.key == "revenue")
    ours = qt.estimate(forecast["schedules"]["current_year"], [], "base")["remaining"]["Q2 FY2026"]
    assert rev.actual == 410.0 and rev.year_ago == 360.0
    assert rev.ours == pytest.approx(ours) and rev.ours_how
    assert update_run.verdict(rev.vs_ours) == ("above" if 410.0 > ours * 1.005 else "in line with")
    assert (rev.street, rev.street_n) == (402.0, 2)  # the note dated after the results is left out
    assert update_run.verdict(rev.vs_street) == "above"
    eps = next(r for r in res.rows if r.line.key == "eps_diluted")
    assert eps.actual == 1.30 and eps.ours is None and "no quarterly estimate" in eps.ours_how
    assert eps.street is None and "not on a GAAP basis" in eps.street_note  # never GAAP against adjusted


def test_a_new_fiscal_year_is_compared_with_the_earlier_forecast_year():
    inh = industrial()
    base_hist = inh["history"]
    new_hist = {
        "facts": base_hist["facts"]
        + [
            {**base_hist["facts"][0], "period": "FY 2025-12-31..2026-12-31", "value": 1650.0},
            {
                "line_item": "eps_diluted",
                "period": "FY 2025-12-31..2026-12-31",
                "value": 5.0,
                "unit": "USD/shares",
                "scale": 1,
                "source": "10-K 2026",
                "status": "approved",
            },
        ]
    }
    res = update_run.results(
        new_hist, base_hist, inh["forecast"], inh["valuation"], [], released="2027-02-20"
    )
    assert res.period == "FY2026" and not res.quarter
    rev = next(r for r in res.rows if r.line.key == "revenue")
    assert (rev.actual, rev.ours) == (1650.0, 1610.0)  # FY2026E of the earlier approved base case
    assert rev.vs_ours == pytest.approx(1650 / 1610 - 1) and update_run.verdict(rev.vs_ours) == "above"
    assert rev.street is None and "no Street estimate for FY2026" in rev.street_note


def test_no_new_period_means_no_comparison():
    inh = industrial()
    assert update_run.results(inh["history"], inh["history"], inh["forecast"]) is None
    assert update_run.results({}, inh["history"], inh["forecast"]) is None


def test_a_street_figure_without_a_date_is_not_called_consensus():
    _inh, base_hist, forecast, new_hist = base_and_new()
    street = [{"metric": "revenue", "period": "Q2 FY2026", "value": 400.0, "broker": "A"}]
    res = update_run.results(new_hist, base_hist, forecast, None, street, released="2026-07-30")
    rev = next(r for r in res.rows if r.line.key == "revenue")
    assert rev.street is None and "dated before the results" in rev.street_note


def test_verdict_bands():
    assert update_run.verdict(0.004) == "in line with" and update_run.verdict(-0.004) == "in line with"
    assert update_run.verdict(0.02) == "above" and update_run.verdict(-0.02) == "below"
    assert update_run.verdict(None) == ""


# ------------------------------------------------------------------ guidance
def test_guidance_changes_by_metric_and_period():
    before = [
        {"metric": "revenue", "period": "FY2026", "low": 1580.0, "high": 1620.0, "report_date": "2026-04-30"},
        {"metric": "revenue", "period": "Q2 FY2026", "value": 400.0, "report_date": "2026-04-30"},
        {"metric": "operating_margin", "period": "FY2026", "value": 0.2, "unit": "pct"},
        {"metric": "capex", "period": "FY2026", "value": 90.0},
    ]
    now = [
        *before[:1],
        {"metric": "revenue", "period": "FY2026", "low": 1620.0, "high": 1640.0, "report_date": "2026-07-30"},
        {"metric": "operating_margin", "period": "FY2026", "value": 0.2, "unit": "pct"},
        {
            "metric": "revenue",
            "period": "Q3 FY2026",
            "low": 415.0,
            "high": 425.0,
            "report_date": "2026-07-30",
        },
        {"metric": "capex", "period": "FY2026", "low": 85.0, "high": 95.0, "report_date": "2026-07-30"},
    ]
    kinds = {(c.period, c.metric): c.kind for c in update_run.guidance_changes(now, before)}
    assert kinds == {
        ("FY2026", "revenue"): "raised",  # the newest row for the period is the one compared
        ("FY2026", "operating_margin"): "unchanged",
        ("Q3FY2026", "revenue"): "new",
        ("Q2FY2026", "revenue"): "withdrawn",
        ("FY2026", "capex"): "widened",
    }
    assert update_run.guidance_changes([], []) == []


# ------------------------------------------------------------------ the note
def update_source(history=None, forecast=None, base_forecast=None, base_history=None, view=None, street=None):
    inh, base_hist, fc, new_hist = base_and_new()
    inh = {**inh, "history": history or new_hist, "forecast": forecast or fc}
    src = rdft.load(None, inh, view or {"layout": UPDATE_LAYOUT}, context={}, edgar=False)
    src.data.street_rows = list(street or [])
    src.update = {
        "base_run_id": "run_base",
        "base_title": "ACME new idea",
        "base_approved": "2026-05-02",
        "since": "2026-04-30",
        "filings": FILINGS,
        "history": inh["history"],
        "base": {
            "history": base_history or base_hist,
            "forecast": base_forecast or fc,
            "valuation": inh["valuation"],
            "view": {"rating_or_conviction": "Buy", "price_target": 120.0},
        },
    }
    return src


def test_the_update_note_template_keeps_the_framing_and_names_its_sections():
    t = template_for("sell_side", UPDATE_LAYOUT)
    assert t.name == "Earnings update note" and t.layout == UPDATE_LAYOUT
    assert t.rating_options == SELL_SIDE.rating_options
    assert [s.topic for s in t.sections][:6] == [
        "update_results",
        "update_guidance",
        "update_estimates",
        "update_thesis",
        "update_rating",
        "catalysts",
    ]
    assert t.sections[-1].topic == "disclosures"
    buy = template_for("buy_side", UPDATE_LAYOUT)
    assert buy.layout == UPDATE_LAYOUT and buy.rating_options != t.rating_options  # every framing has one


def test_the_note_states_the_results_with_labels_and_sources():
    street = [
        {
            "metric": "revenue",
            "period": "Q2 FY2026",
            "value": 400.0,
            "broker": "A",
            "report_date": "2026-07-01",
        }
    ]
    src = update_source(street=street)
    draft = rdft.draft(src, template_for("sell_side", UPDATE_LAYOUT), {"layout": UPDATE_LAYOUT})
    by_topic = {s.topic: s for s in draft.sections}
    res = by_topic["update_results"]
    assert res.title == "Results versus our estimate and consensus" and not res.opinion
    assert "Revenue for Q2 FY26 was $410m, up 13.9% from $360m a year earlier" in res.body
    assert "our estimate of" in res.body and "the consensus of $400m (1 broker" in res.body
    assert "Diluted EPS, GAAP for Q2 FY26 was $1.30" in res.body
    assert "| Line | Q2 FY26 | Year ago | Our estimate | vs ours | Consensus | vs consensus |" in res.body
    kinds = {c["claim_type"] for c in res.claims}
    assert {"reported_fact", "analyst_assumption", "consensus"} <= kinds
    filed = next(c for c in res.claims if "filed: 10-Q" in c["text"])
    assert filed["claim_type"] == "reported_fact"
    # the opinion sections are labelled as drafts for the analyst's judgment
    assert by_topic["update_thesis"].opinion and by_topic["update_rating"].opinion
    assert "Draft for your judgment" in by_topic["update_rating"].label
    assert "Our earlier report (approved 2026-05-02) had a Buy rating and a target of $120.00" in (
        by_topic["update_rating"].body
    )


def test_without_a_linked_run_the_note_compares_nothing():
    src = update_source()
    src.update = None
    c_sections = rdft.draft(src, template_for("sell_side", UPDATE_LAYOUT), {"layout": UPDATE_LAYOUT}).sections
    for topic in ("update_results", "update_guidance", "update_thesis", "update_rating"):
        sec = next((s for s in c_sections if s.topic == topic), None)
        assert sec is None or (sec.claims == [] and "not linked to an earlier approved run" in sec.body)


def test_with_no_new_period_the_note_says_so_and_states_no_result():
    _inh, base_hist, _fc, _new = base_and_new()
    src = update_source(history=base_hist)  # only the release is out: Stage 3 has nothing new
    draft = rdft.draft(src, template_for("sell_side", UPDATE_LAYOUT), {"layout": UPDATE_LAYOUT})
    res = next(s for s in draft.sections if s.topic == "update_results")
    assert "holds no period that the earlier run did not have" in res.body
    assert all("filed:" in c["text"] for c in res.claims)  # only what was filed, no figure
    assert "was $" not in res.body and "| Line |" not in res.body


def test_guidance_section_says_nothing_about_guidance_it_does_not_have():
    src = update_source()
    draft = rdft.draft(src, template_for("sell_side", UPDATE_LAYOUT), {"layout": UPDATE_LAYOUT})
    sec = next((s for s in draft.sections if s.topic == "update_guidance"), None)
    assert sec is None or sec.claims == []


def test_guidance_section_reports_a_raise_as_guidance():
    _inh, _base_hist, fc, _new = base_and_new()
    before = {
        **fc,
        "guidance_track": [{"metric": "revenue", "period": "FY2026", "low": 1580.0, "high": 1620.0}],
    }
    now = {
        **fc,
        "guidance_track": [
            {
                "metric": "revenue",
                "period": "FY2026",
                "low": 1620.0,
                "high": 1640.0,
                "report_date": "2026-07-30",
                "doc_id": "doc_1",
            }
        ],
    }
    src = update_source(forecast=now, base_forecast=before)
    draft = rdft.draft(src, template_for("sell_side", UPDATE_LAYOUT), {"layout": UPDATE_LAYOUT})
    sec = next(s for s in draft.sections if s.topic == "update_guidance")
    assert "FY26 revenue guidance raised to $1,620m to $1,640m from $1,580m to $1,620m" in sec.body
    assert [c["claim_type"] for c in sec.claims] == ["guidance"]


# ------------------------------------------------------------------ rolling the model forward
class Row:
    def __init__(self, payload):
        self.payload_json = payload


def test_assumptions_roll_onto_the_new_forecast_years():
    from erw.engine.history import base_year, history_table

    history = industrial()["history"]
    periods = base_year(history_table(history["facts"]))["periods"]
    first, second, last = periods[0], periods[1], periods[-1]
    payload = {
        "case_weights": {"base": 1.0},
        "assumptions": [
            # reaches every forecast year: kept as approved
            {
                "driver": "revenue_growth",
                "case": "base",
                "values": dict.fromkeys(periods, 0.1),
                "rationale": "Mine.",
            },
            # one year has since been reported, and the last forecast year is new
            {"driver": "gross_margin", "case": "base", "values": {"FY2025E": 0.4, first: 0.41, second: 0.42}},
            # typed for periods the model does not have
            {"driver": "Opex / revenue", "case": "base", "values": {"FY28": 0.1}},
        ],
    }
    out, how = update_run.rolled_forecast(payload, Row(history))
    by = {a["driver"]: a for a in out["assumptions"]}
    assert set(by) == {"revenue_growth", "gross_margin"}
    assert by["revenue_growth"] == payload["assumptions"][0]
    gm = by["gross_margin"]["values"]
    assert list(gm) == periods and gm[first] == 0.41 and gm[last] == 0.42 and "FY2025E" not in gm
    assert "added at the earnings update" in by["gross_margin"]["rationale"]
    assert "2 assumption row(s) kept" in how and "1 driver(s) extended" in how
    assert "Opex / revenue" in how and "the agent proposes them" in how
    assert out["case_weights"] == {"base": 1.0} and payload["assumptions"][1]["values"].get("FY2025E") == 0.4


def test_assumptions_are_carried_untouched_when_the_base_year_cannot_be_read():
    payload = {"assumptions": [{"driver": "revenue_growth", "case": "base", "values": {"FY2026E": 0.1}}]}
    out, how = update_run.rolled_forecast(payload, Row({"facts": []}))
    assert out == payload and "carried as approved" in how
    out, how = update_run.rolled_forecast(payload, None)
    assert out == payload and "carried as approved" in how
    assert update_run.rolled_forecast({}, Row({"facts": []})) == ({}, "no assumptions to roll forward")


def test_the_valuation_is_recalculated_only_from_approved_inputs(monkeypatch):
    from erw.engine import valuation as val

    typed = {"methods": [{"name": "DCF", "value_per_share": 100.0}]}
    out, how = update_run.revalued(typed, Row({"statements": {"base": {}}}))
    assert out == typed and "typed by hand" in how and "not recalculated" in how  # said, never silent
    engine = {
        "inputs": {"wacc": 0.09},
        "methods": [{"name": "DCF", "value_per_share": 100.0}],
        "notes": "mine",
    }
    assert update_run.revalued(engine, None)[0] == engine  # no approved forecast yet: nothing recalculated

    monkeypatch.setattr(
        val,
        "compute",
        lambda forecast, inputs: {"inputs": inputs, "methods": [{"name": "DCF", "value_per_share": 110.0}]},
    )
    out, how = update_run.revalued(engine, Row({"statements": {"base": {}}}))
    assert (
        out["methods"][0]["value_per_share"] == 110.0
        and out["inputs"] == {"wacc": 0.09}
        and out["notes"] == "mine"
    )
    assert "recalculated on the new forecast with the inputs you approved" in how

    def boom(forecast, inputs):
        raise ValueError("no revenue line")

    monkeypatch.setattr(val, "compute", boom)
    out, how = update_run.revalued(engine, Row({"statements": {"base": {}}}))
    assert (
        out == engine and "not recalculated" in how and "no revenue line" in how and "press Calculate" in how
    )


def test_an_older_period_the_earlier_run_did_not_list_is_not_a_new_result():
    _inh, base_hist, forecast, new_hist = base_and_new()
    # the earlier run already held Q2 FY2026 but not the FY2025 quarters: they are added now, and are old
    earlier = {
        "facts": [
            f
            for f in new_hist["facts"]
            if not (f["period"].startswith("3M") and f["period"].endswith("2025-12-31"))
        ]
    }
    assert update_run.results(new_hist, earlier, forecast) is None


def test_nothing_is_new_when_the_earlier_periods_cannot_be_read():
    _inh, _base_hist, forecast, new_hist = base_and_new()
    typed = {"facts": [{"line_item": "Revenue", "period": "FY25", "value": 1464.1, "status": "approved"}]}
    assert update_run.results(new_hist, typed, forecast) is None
    assert update_run.results(new_hist, {"facts": []}, forecast) is None


# ------------------------------------------------------------------ figures from the earnings release
RELEASE = "8-K 0000000000-26-000003 filed 2026-07-28 (earnings release, unaudited): Revenue"


def release_history(filed_too: bool = False):
    """The update's history when the new quarter comes from the release (and, optionally, the 10-Q too)."""
    _inh, base_hist, forecast, _new = base_and_new()
    rows = [
        {**q("revenue", "2026-03-31", "2026-06-30", 409.0), "source": RELEASE},
        {**q("eps_diluted", "2026-03-31", "2026-06-30", 1.29, unit="USD/shares", scale=1), "source": RELEASE},
    ]
    if filed_too:
        rows.append(q("revenue", "2026-03-31", "2026-06-30", 410.0))
    return base_hist, forecast, {"facts": base_hist["facts"] + rows}


def test_release_figures_are_compared_and_marked_unaudited():
    base_hist, forecast, hist = release_history()
    res = update_run.results(hist, base_hist, forecast)
    assert res is not None and [r.actual for r in res.rows] == [409.0, 1.29]
    assert all(r.unaudited for r in res.rows) and res.unaudited == ["Revenue", "Diluted EPS, GAAP"]


def test_the_filed_figure_is_read_over_the_release_figure():
    base_hist, forecast, hist = release_history(filed_too=True)  # the release row comes first in Stage 3
    res = update_run.results(hist, base_hist, forecast)
    rev = next(r for r in res.rows if r.line.key == "revenue")
    eps = next(r for r in res.rows if r.line.key == "eps_diluted")
    assert rev.actual == 410.0 and not rev.unaudited  # the 10-Q's figure
    assert eps.actual == 1.29 and eps.unaudited and res.unaudited == ["Diluted EPS, GAAP"]


def test_the_note_labels_release_figures_in_the_text_and_the_table_source():
    _base_hist, _forecast, hist = release_history()
    draft = rdft.draft(
        update_source(history=hist), template_for("sell_side", UPDATE_LAYOUT), {"layout": UPDATE_LAYOUT}
    )
    body = next(s for s in draft.sections if s.topic == "update_results").body
    assert "figures below are from the earnings release and are unaudited" in body
    assert "was $409m" in body and "(earnings release, unaudited)" in body
    assert "| Revenue* |" in body and "| Diluted EPS, GAAP* |" in body
    assert "* The company's earnings release, unaudited (as approved in Stage 3)" in body
    assert "Company filings (SEC XBRL, as approved in Stage 3);" not in body  # not called filed figures


def test_the_note_stars_only_the_release_lines_when_the_filing_gives_the_rest():
    _base_hist, _forecast, hist = release_history(filed_too=True)
    draft = rdft.draft(
        update_source(history=hist), template_for("sell_side", UPDATE_LAYOUT), {"layout": UPDATE_LAYOUT}
    )
    body = next(s for s in draft.sections if s.topic == "update_results").body
    assert "| Revenue |" in body and "| Diluted EPS, GAAP* |" in body
    assert "Company filings (SEC XBRL, as approved in Stage 3); * the company's earnings release" in body
    assert "The Diluted EPS, GAAP" in body and "are from the earnings release and are unaudited" in body


def test_filed_figures_carry_no_release_label():
    draft = rdft.draft(update_source(), template_for("sell_side", UPDATE_LAYOUT), {"layout": UPDATE_LAYOUT})
    body = next(s for s in draft.sections if s.topic == "update_results").body
    assert "unaudited" not in body and "*" not in body.split("_Source")[0].split("| Line |")[1]
    assert "Company filings (SEC XBRL, as approved in Stage 3);" in body


def test_with_only_the_release_filed_the_note_points_at_stage_3s_release_reader():
    _inh, base_hist, _fc, _new = base_and_new()
    src = update_source(history=base_hist)
    src.update["filings"] = [
        {
            **FILINGS[0],
            "form": "8-K",
            "items": "2.02",
            "label": "Earnings release (8-K Item 2.02) filed 2026-07-28",
        }
    ]
    draft = rdft.draft(src, template_for("sell_side", UPDATE_LAYOUT), {"layout": UPDATE_LAYOUT})
    body = next(s for s in draft.sections if s.topic == "update_results").body
    assert "Only the earnings release is filed so far" in body
    assert "Stage 3's agents read its statements" in body and "Stage 3's notes say why" in body
    assert "reach SEC's data with the 10-Q" not in body and "was $" not in body


def test_gaap_and_non_gaap_guidance_are_never_merged():
    now = [
        {"metric": "eps", "basis": "gaap", "period": "FY2027", "low": 21.25, "high": 21.45, "unit": "usd"},
        {"metric": "eps", "basis": "non_gaap", "period": "FY2027", "low": 28.0, "high": 28.2, "unit": "usd"},
        {"metric": "revenue", "basis": "", "period": "Q1 FY2027", "low": 7300.0, "high": 7350.0},
    ]
    before = [
        {"metric": "eps", "basis": "non_gaap", "period": "FY2027", "low": 27.0, "high": 27.2, "unit": "usd"}
    ]
    changes = update_run.guidance_changes(now, before)
    kinds = {(c.metric, (c.now or {}).get("basis")): c.kind for c in changes}
    assert kinds == {("eps", "gaap"): "new", ("eps", "non_gaap"): "raised", ("revenue", ""): "new"}


def test_the_note_names_the_basis_of_each_guidance_line():
    _inh, _base_hist, fc, _new = base_and_new()
    track = [
        {"metric": "eps", "basis": "gaap", "period": "FY2027", "low": 21.25, "high": 21.45, "unit": "usd"},
        {"metric": "eps", "basis": "non_gaap", "period": "FY2027", "low": 28.0, "high": 28.2, "unit": "usd"},
        {"metric": "revenue", "basis": "", "period": "Q1 FY2027", "low": 7300.0, "high": 7350.0},
    ]
    src = update_source(forecast={**fc, "guidance_track": track}, base_forecast=fc)
    draft = rdft.draft(src, template_for("sell_side", UPDATE_LAYOUT), {"layout": UPDATE_LAYOUT})
    body = next(s for s in draft.sections if s.topic == "update_guidance").body
    assert "GAAP EPS of $21.25 to $21.45" in body and "non-GAAP EPS of $28.00 to $28.20" in body
    assert body.count("EPS of") == 2 and "Q1 FY" in body and "Q1FY" not in body


def test_last_years_year_in_progress_block_is_not_rolled_onto_the_new_year():
    # the earlier run held FY(first-1)'s reported quarters; the update's first forecast year is `first`.
    # Carried on, the model set `first` to last year's estimate (ADBE rehearsal: FY2027E = FY2026E's total)
    from erw.engine.history import base_year, history_table

    history = industrial()["history"]
    periods = base_year(history_table(history["facts"]))["periods"]
    first = periods[0]
    last_fy = f"FY{int(first[2:6]) - 1}"
    rows = [{"driver": "revenue_growth", "case": "base", "values": dict.fromkeys(periods, 0.1)}]
    stale = {"fy": last_fy, "period": f"{last_fy}E", "apply": True, "quarters": {f"Q1 {last_fy}": 100.0}}
    payload = {"assumptions": rows, "schedules": {"current_year": stale, "quarters": {"base": []}, "keep": 1}}
    out, how = update_run.rolled_forecast(payload, Row(history))
    assert out["schedules"] == {"keep": 1}
    assert f"year-in-progress figures for {last_fy} are not carried" in how and first[:6] in how
    assert payload["schedules"]["current_year"] is stale  # the earlier run's payload is not touched
    # a block for the year that is still the first forecast year is the analyst's: carried
    live = {**stale, "fy": first[:6], "period": first}
    out, how = update_run.rolled_forecast(
        {"assumptions": rows, "schedules": {"current_year": live}}, Row(history)
    )
    assert out["schedules"]["current_year"] == live and "not carried" not in how
