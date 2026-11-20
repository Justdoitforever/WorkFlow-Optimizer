"""Fast review: SEC XBRL matching, accept verified, triage groups, status at a glance."""

from __future__ import annotations

import json

import pytest

from app.components import agent_dropdown
from app.components import agent_panel as ap
from erw.db.tables import FeedbackLogRow
from erw.domain.models import ClaimType, Decision, Evidence, Proposal, StageId
from erw.services import agent_runs as ar
from erw.services import triage as tr
from erw.services import verify as vf
from erw.services.stale import WorkflowError
from tests.fixtures_payloads import VALID

URL = "https://www.sec.gov/Archives/edgar/data/1045810/000104581025000116/"
Q1 = "10-Q 0001045810-25-000116 filed 2025-05-28"
K26 = "10-K 0001045810-26-000021 filed 2026-02-25"

CF = {
    "cik": 1045810,
    "facts": {
        "us-gaap": {
            "Revenues": {
                "units": {
                    "USD": [
                        {
                            "start": "2024-01-29",
                            "end": "2024-04-28",
                            "val": 26044000000,
                            "accn": "0001045810-24-000124",
                            "form": "10-Q",
                            "filed": "2024-05-29",
                        },  # noqa: E501
                        {
                            "start": "2024-01-29",
                            "end": "2024-04-28",
                            "val": 26044000000,
                            "accn": "0001045810-25-000116",
                            "form": "10-Q",
                            "filed": "2025-05-28",
                        },  # noqa: E501
                        {
                            "start": "2024-04-29",
                            "end": "2024-07-28",
                            "val": 30040000000,
                            "accn": "0001045810-25-000116",
                            "form": "10-Q",
                            "filed": "2025-05-28",
                        },  # noqa: E501
                        {
                            "start": "2024-04-29",
                            "end": "2024-07-28",
                            "val": 99,
                            "accn": "x",
                            "form": "8-K",
                            "filed": "2026-01-01",
                        },  # noqa: E501
                    ]
                }
            },
            "Goodwill": {
                "units": {
                    "USD": [
                        {
                            "end": "2025-01-26",
                            "val": 5188000000,
                            "accn": "0001045810-25-000023",
                            "form": "10-K",
                            "filed": "2025-02-26",
                        },  # noqa: E501
                        {
                            "end": "2025-01-26",
                            "val": 5200000000,
                            "accn": "0001045810-26-000021",
                            "form": "10-K",
                            "filed": "2026-02-25",
                        },  # noqa: E501
                    ]
                }
            },
            "EarningsPerShareDiluted": {
                "units": {
                    "USD/shares": [
                        {
                            "start": "2024-01-29",
                            "end": "2024-04-28",
                            "val": 0.6,
                            "accn": "0001045810-25-000116",
                            "form": "10-Q",
                            "filed": "2025-05-28",
                        },  # noqa: E501
                    ]
                }
            },
        }
    },
}


def fact(item, period, value, concept="us-gaap:Revenues", src=Q1, unit="USD", scale=1_000_000, **extra):
    return {
        "line_item": item,
        "period": period,
        "value": value,
        "unit": unit,
        "scale": scale,
        "source": f"{src}; {concept}; {URL}",
        "status": "approved",
        **extra,
    }


REV1 = fact("revenue", "3M 2024-01-29..2024-04-28", 26044.0)
REV2 = fact("revenue", "3M 2024-04-29..2024-07-28", 30040.0)


def prop(value, path="facts[]", ct=ClaimType.REPORTED_FACT):
    return Proposal(
        agent_id="sec-xbrl-history",
        target_path=path,
        proposed_value=value,
        claim_type=ct,
        evidence=[Evidence(source_type="10-Q", ref="0001045810-25-000116", page=URL)],
    )


# ------------------------------------------------------------------ parsing and matching
def test_parse_source_period_and_cik():
    c = vf.parse_source(REV1["source"])
    assert (
        c and c.accession == "0001045810-25-000116" and c.concept == "us-gaap:Revenues" and c.form == "10-Q"
    )
    assert vf.parse_source("hand-typed") is None
    assert vf.parse_period("FY 2023-01-30..2024-01-28") == ("2023-01-30", "2024-01-28")
    assert vf.parse_period("9M 2024-01-29..2024-10-27") == ("2024-01-29", "2024-10-27")
    assert vf.parse_period("at 2025-01-26") == (None, "2025-01-26")
    assert vf.parse_period("FY2024E") is None
    assert vf.cik_of([REV1]) == "0001045810"


def test_tolerance_is_half_the_last_shown_digit():
    assert vf.tolerance(26044.0, 1_000_000) == pytest.approx(500_000, rel=1e-3)
    assert vf.tolerance(0.17, 1) == pytest.approx(0.005, rel=1e-3)
    assert vf.tolerance(26044.5, 1_000_000) == pytest.approx(50_000, rel=1e-2)


def test_check_fact_match_differs_missing_and_unchecked():
    assert vf.check_fact(REV1, CF).status == "match"
    # an 8-K value for the same period is ignored
    assert vf.check_fact(REV2, CF).status == "match"
    off = vf.check_fact(fact("revenue", "3M 2024-01-29..2024-04-28", 26100.0), CF)
    assert off.status == "differs" and off.sec_value == 26044.0 and off.diff == pytest.approx(56.0)
    assert "26,100" in off.sentence() and "26,044" in off.sentence() and "+56" in off.sentence()
    # rounding: 26,044.4m vs 26,044m shown with one decimal is a difference; 26,044 (0 dp) of 26,044.4m is not
    cf = json.loads(json.dumps(CF))
    cf["facts"]["us-gaap"]["Revenues"]["units"]["USD"][1]["val"] = 26044400000
    assert vf.check_fact(REV1, cf).status == "match"
    assert vf.check_fact(fact("revenue", "3M 2024-01-29..2024-04-28", 26044.1), cf).status == "differs"
    # wrong start date (a 6M figure is not the quarter)
    assert vf.check_fact(fact("revenue", "6M 2024-01-29..2024-07-28", 56084.0), CF).status == "missing"
    # a unit SEC doesn't have for that concept
    assert (
        vf.check_fact(fact("revenue", "3M 2024-01-29..2024-04-28", 26044.0, unit="EUR"), CF).status
        == "missing"
    )
    ext = vf.check_fact(fact("x", "at 2025-01-26", 1.0, concept="nvda:Thing", src=K26), CF)
    assert ext.status == "unchecked" and "company extension" in ext.detail
    seg = vf.check_fact(fact("co.segments.segment.revenues.nvda.x", "3M 2024-01-29..2024-04-28", 26044.0), CF)
    assert seg.status == "unchecked" and "segment" in seg.detail
    assert vf.check_fact({**REV1, "source": "typed by hand"}, CF).status == "unchecked"
    assert vf.check_fact(REV1, None).status == "unchecked"
    eps = fact(
        "eps_diluted",
        "3M 2024-01-29..2024-04-28",
        0.6,
        "us-gaap:EarningsPerShareDiluted",
        unit="USD/shares",
        scale=1,
    )  # noqa: E501
    assert vf.check_fact(eps, CF).status == "match"


def test_a_value_restated_later_does_not_verify():
    # cited filing says 5,188; the latest 10-K restated it to 5,200
    old = fact(
        "goodwill",
        "at 2025-01-26",
        5188.0,
        "us-gaap:Goodwill",
        src="10-K 0001045810-25-000023 filed 2025-02-26",
    )
    chk = vf.check_fact(old, CF)
    assert chk.status == "differs" and chk.sec_value == 5200.0 and "latest filing" in chk.detail
    new = fact("goodwill", "at 2025-01-26", 5200.0, "us-gaap:Goodwill", src=K26)
    assert vf.check_fact(new, CF).status == "match"
    # cited filing doesn't hold that value
    wrong = fact("goodwill", "at 2025-01-26", 5188.0, "us-gaap:Goodwill", src=K26)
    assert vf.check_fact(wrong, CF).status == "differs"


def test_check_proposal_needs_every_figure_and_a_reported_fact():
    assert vf.check_proposal(prop([REV1, REV2]), CF).verified
    assert vf.check_proposal(prop(REV1), CF).verified  # a single fact row
    mixed = vf.check_proposal(prop([REV1, fact("revenue", "3M 2024-04-29..2024-07-28", 31000.0)]), CF)
    assert mixed.status == "differs" and mixed.matched == 1 and "1 differ" in mixed.summary()
    part = vf.check_proposal(prop([REV1, fact("x", "at 2025-01-26", 1.0, concept="nvda:T", src=K26)]), CF)
    assert part.status == "partial" and not part.verified and "not checkable" in part.summary()
    judged = vf.check_proposal(prop([REV1], ct=ClaimType.ANALYST_JUDGMENT), CF)
    assert judged.status == "partial" and not judged.verified
    flag = vf.check_proposal(prop({"title": "x", "severity": "low"}, path="flags[]"), CF)
    assert flag.status == "unchecked" and not flag.facts


def test_companyfacts_unreachable_means_nothing_verifies():
    class Down:
        def companyfacts(self, cik):
            raise OSError("offline")

    assert vf.companyfacts_for("0001045810", Down()) is None
    assert vf.companyfacts_for(None) is None


# ------------------------------------------------------------------ bulk accept and status
@pytest.fixture
def run_id(runs):
    return runs.start("NVDA idea", "NVDA").run_id


def test_accept_verified_records_analyst_decisions_and_status(wf, run_id, session_factory):
    history_draft(wf, run_id)
    good, bad, flag = (
        prop([REV1, REV2]),
        prop([fact("revenue", "3M 2024-01-29..2024-04-28", 26100.0)]),
        prop({"title": "EPS revised", "severity": "low", "status": "open"}, path="flags[]"),
    )
    wf.add_proposals(run_id, StageId.HISTORY, [good, bad, flag])
    cur = wf.current(run_id, StageId.HISTORY)
    checks = vf.check_all(cur.proposals, CF)
    assert [p.proposal_id for p in vf.verified_pending(cur, checks)] == [good.proposal_id]

    accepted, skipped = vf.accept_verified(
        wf, run_id, StageId.HISTORY, [good.proposal_id, bad.proposal_id], CF
    )
    assert (accepted, skipped) == (1, [bad.proposal_id])
    cur = wf.current(run_id, StageId.HISTORY)
    by_id = {p.proposal_id: p for p in cur.proposals}
    assert by_id[good.proposal_id].decision == Decision.ACCEPTED
    assert by_id[bad.proposal_id].decision is None and by_id[flag.proposal_id].decision is None
    assert REV1 in cur.payload["facts"]
    with session_factory() as s:
        notes = [r.note for r in s.query(FeedbackLogRow).filter_by(proposal_id=good.proposal_id)]
    assert notes and notes[0].startswith(vf.VERIFIED_NOTE)

    wf.decide_proposal(run_id, StageId.HISTORY, flag.proposal_id, Decision.ACCEPTED)
    st = vf.review_status(wf, wf.current(run_id, StageId.HISTORY))
    assert (st.total, st.verified, st.reviewed, st.pending, st.done) == (3, 1, 1, 1, 2)
    assert "1 verified against SEC XBRL, 1 reviewed by you" in st.sentence()
    assert agent_dropdown.count_label(1, st) == (
        "1 pending · 2/3 done",
        "erw-agent-count erw-agent-count-wait",
    )
    assert agent_dropdown.step_label(StageId.HISTORY, st).endswith("· 2/3")
    assert (
        agent_dropdown.step_label(StageId.HISTORY, vf.ReviewStatus())
        == agent_dropdown.STAGES[StageId.HISTORY].title
    )

    # nothing left that verifies: a second run accepts nothing
    assert vf.accept_verified(wf, run_id, StageId.HISTORY, [good.proposal_id], CF) == (0, [good.proposal_id])


def history_draft(wf, run_id):
    for st in (StageId.BRIEF, StageId.BUSINESS):
        wf.create_draft(run_id, st, VALID[st])
        wf.submit(run_id, st)
        wf.approve(run_id, st)
    wf.create_draft(run_id, StageId.HISTORY)


def test_accept_verified_needs_a_draft(wf, run_id):
    with pytest.raises(WorkflowError):
        vf.accept_verified(wf, run_id, StageId.HISTORY, [], CF)


# ------------------------------------------------------------------ triage
def test_triage_groups_and_order():
    payload = {"facts": [{**REV1, "value": 20000.0}]}
    rev = prop([REV1, REV2])
    off = prop([fact("revenue", "3M 2024-04-29..2024-07-28", 31000.0)])
    gw = prop([fact("goodwill", "at 2025-01-26", 5000.0, "us-gaap:Goodwill", src=K26)])
    minor = prop([fact("co.balance.nvda.thing", "at 2025-01-26", 1.0, concept="nvda:Thing", src=K26)])
    judged = prop([REV1], ct=ClaimType.AI_GENERATED)
    flag_low = prop({"title": "EPS revised", "severity": "low"}, path="flags[]")
    flag_high = prop({"title": "Restatement", "severity": "high"}, path="flags[]")
    layout_bs = prop([{"line_id": "a", "statement": "balance"}], path="lines[]")
    layout_is = prop([{"line_id": "b", "statement": "income"}], path="lines[]")
    allp = [rev, off, gw, minor, judged, flag_low, flag_high, layout_bs, layout_is]
    checks = vf.check_all(allp, CF)
    groups = tr.triage_all(allp, payload, checks)
    ids = {k: [t.proposal.proposal_id for t in v] for k, v in groups.items()}
    assert ids["verified"] == [rev.proposal_id]
    assert set(ids["judgment"]) == {judged.proposal_id, flag_high.proposal_id}
    assert ids["check"][0] == off.proposal_id  # differs from SEC: first
    assert set(ids["check"]) == {off.proposal_id, gw.proposal_id, layout_is.proposal_id}
    assert set(ids["low"]) == {minor.proposal_id, flag_low.proposal_id, layout_bs.proposal_id}
    t = next(x for x in groups["verified"] if x.proposal is rev)
    assert t.change == pytest.approx(26044 / 20000 - 1) and any(
        "off the current value" in r for r in t.reasons
    )
    assert tr.triage(gw, {}, None).reasons[-1] == "new figures"
    # decided proposals are not triaged
    rev.decision = Decision.ACCEPTED
    assert not tr.triage_all([rev], payload, checks)["verified"]


def test_triage_other_stages_by_target_name():
    assert tr.impact(Proposal(target_path="wacc_build.beta", proposed_value=1.1))[0] == 3
    assert tr.impact(Proposal(target_path="notes", proposed_value="x"))[0] == 2
    cur = {"wacc_build": {"beta": 1.0}}
    assert tr.change(Proposal(target_path="wacc_build.beta", proposed_value=1.1), cur) == pytest.approx(0.1)


# ------------------------------------------------------------------ panel rendering
def dump(c) -> str:
    return json.dumps(c.to_plotly_json() if hasattr(c, "to_plotly_json") else c, default=str)


def test_cards_show_check_groups_and_status(wf, run_id, monkeypatch):
    monkeypatch.setattr(vf, "companyfacts_for", lambda cik, client=None: CF)
    history_draft(wf, run_id)
    good = prop([REV1, REV2])
    bad = prop([fact("revenue", "3M 2024-01-29..2024-04-28", 26100.0)])
    wf.add_proposals(run_id, StageId.HISTORY, [good, bad])
    cur = wf.current(run_id, StageId.HISTORY)
    out = dump(ap.proposal_cards(StageId.HISTORY, cur, ar.Filters(), wf))
    assert "Check numbers" in out and "Matches SEC XBRL" in out
    assert "All 2 figures match SEC XBRL" in out and "vs SEC 26,044" in out
    assert "0 of 2" in out and "verified against SEC XBRL" in out
    assert "erw-ap-card-pending" in out
    summary = dump(ap.verified_summary(cur, [good], vf.check_all(cur.proposals, CF)))
    assert "1 proposal" in summary and "2 figures" in summary and vf.VERIFIED_NOTE in summary
