"""Agent panel: row editing, filters and bulk rules, run history, suppression, override stats, agents."""

from __future__ import annotations

import json
from datetime import date

import pytest

from app.components import agent_panel as ap
from erw.agents.base import AGENTS, EXTRA_AGENTS, AgentContext
from erw.agents.stage5_valuation import ValuationAgent, parse_fred_csv, parse_treasury_csv, user_price
from erw.agents.stage6_view import ViewAgent, refs
from erw.domain.models import (
    ClaimType,
    Decision,
    Evidence,
    Proposal,
    ReasonCode,
    StageId,
    StageInput,
    UserInput,
)
from erw.services import agent_runs as ar
from erw.services.stale import WorkflowError
from tests.fixtures_payloads import VALID

SEC = "https://www.sec.gov/x"


def approve(wf, run_id, stage):
    wf.create_draft(run_id, stage, VALID[stage])
    wf.submit(run_id, stage)
    return wf.approve(run_id, stage)


@pytest.fixture
def run_id(runs):
    return runs.start("COST idea", "COST").run_id


def prop(path, value, ct=ClaimType.REPORTED_FACT, ev=True, agent="fake-agent"):
    evidence = [Evidence(source_type="10-K", ref="0000909832-25-000001", page=SEC)] if ev else []
    return Proposal(agent_id=agent, target_path=path, proposed_value=value, claim_type=ct, evidence=evidence)


def dump(component) -> str:
    return json.dumps(component.to_plotly_json(), default=str)


# ------------------------------------------------------------------ pure editor helpers
def test_editor_kinds_and_edits():
    assert ap.editor_kind(12.5) == "scalar"
    assert ap.edited_value(12.5, {"value": "1,234.5"}) == 1234.5
    assert ap.edited_value(3, {"value": "4"}) == 4
    rec = {"value": 0.05, "source": "x"}
    assert ap.editor_kind(rec) == "record"
    assert ap.edited_value(rec, {"value": "0.051", "source": "FRED"}) == {"value": 0.051, "source": "FRED"}
    rows = [{"ticker": "WMT", "reason": "a"}, {"ticker": "TGT", "reason": "b"}]
    assert ap.editor_kind(rows) == "records"
    fields = {"0:ticker": "WMT", "0:reason": "big box", "1:ticker": "", "1:reason": ""}
    assert ap.edited_value(rows, fields) == [{"ticker": "WMT", "reason": "big box"}]  # blank row dropped
    assert ap.editor_kind(["a", "b"]) == "lines"
    assert ap.edited_value(["a"], {"lines": "x\n\ny\n"}) == ["x", "y"]
    nested = {"a": {"b": 1}}
    assert ap.editor_kind(nested) == "json"
    assert ap.edited_value(nested, {"json": '{"a": {"b": 2}}'}) == {"a": {"b": 2}}
    with pytest.raises(WorkflowError):
        ap.edited_value(1.0, {"value": "abc"})


def test_get_path_and_stage_refs():
    assert ap.get_path({"inputs": {"beta": {"value": 1}}}, "inputs.beta") == {"value": 1}
    assert ap.get_path({"facts": [1]}, "facts[]") == [1]
    p = prop("key_question_answers[]", {"object_refs": ["stage5:out_1", "stage3:out_2"]}, ev=False)
    assert ap.stage_refs(p) == [5, 3]


def test_card_shows_evidence_links_and_flags_missing():
    with_ev = dump(ap.card(StageId.HISTORY, prop("facts[]", [1]), {}))
    assert SEC in with_ev and "Accept" in with_ev and "Reject" in with_ev and "Edit" in with_ev
    no_ev = dump(ap.card(StageId.HISTORY, prop("x", 1, ev=False), {}))
    assert "No evidence" in no_ev and "erw-ap-card-noev" in no_ev
    goto = dump(ap.card(StageId.VIEW, prop("risks[]", {"object_refs": ["stage5:o"]}, ev=False), {}))
    assert "Open Stage 5" in goto and "prop-goto" in goto


# ------------------------------------------------------------------ filters and bulk
def test_filters_and_bulk_rules(wf, run_id):
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    wf.add_proposals(
        run_id,
        StageId.BRIEF,
        [
            prop("horizon", "18 months"),
            prop("deadline", "2026-12-31", ClaimType.ANALYST_ASSUMPTION),
            prop("question", "Q?", ClaimType.AI_GENERATED, ev=False),
        ],
    )
    props = wf.current(run_id, StageId.BRIEF).proposals
    assert len(ar.filter_proposals(props, ar.Filters(claim_type="facts"))) == 1
    assert len(ar.filter_proposals(props, ar.Filters(claim_type="judgments"))) == 2
    assert len(ar.filter_proposals(props, ar.Filters(missing_evidence=True))) == 1
    assert len(ar.filter_proposals(props, ar.Filters(field="deadline"))) == 1
    with pytest.raises(WorkflowError, match="reviewed"):
        ar.bulk_decide(wf, run_id, StageId.BRIEF, props, Decision.ACCEPTED)
    facts = ar.filter_proposals(props, ar.Filters(claim_type="facts"))
    assert "Accepted 1" in ar.bulk_decide(wf, run_id, StageId.BRIEF, facts, Decision.ACCEPTED)
    assert wf.current(run_id, StageId.BRIEF).payload["horizon"] == "18 months"
    rest = wf.current(run_id, StageId.BRIEF).proposals
    msg = ar.bulk_decide(wf, run_id, StageId.BRIEF, rest, Decision.REJECTED, ReasonCode.OFF_SCOPE)
    assert "Rejected 2" in msg
    assert ar.filter_proposals(wf.current(run_id, StageId.BRIEF).proposals, ar.Filters()) == []


# ------------------------------------------------------------------ run history, suppression, overrides
class FakeAgent:
    agent_id = "fake-agent"
    stage = StageId.BUSINESS

    def propose(self, ctx: AgentContext):
        ctx.notes.append("note from agent")
        return [prop("peers", [{"ticker": "WMT"}]), prop("moat", "scale")]


def test_run_history_rerun_and_suppression(wf, run_id, monkeypatch):
    monkeypatch.setitem(AGENTS, StageId.BUSINESS, FakeAgent())
    # the fake agent alone: the real Stage 2 extras (industry fit) read SEC and the local cache
    monkeypatch.setitem(EXTRA_AGENTS, StageId.BUSINESS, [])
    approve(wf, run_id, StageId.BRIEF)
    msg, _ = ar.run_agent(wf, run_id, StageId.BUSINESS)
    assert "2 proposal(s)" in msg and "note from agent" in msg
    last = ar.last_run(wf, run_id, StageId.BUSINESS)
    assert last and last.proposals == 2 and len(last.upstream_output_ids) == 1
    assert last.notes == ["note from agent"]
    assert not ar.rerun_suggested(wf, run_id, StageId.BUSINESS, last)

    proposals = wf.current(run_id, StageId.BUSINESS).proposals
    peers = next(p for p in proposals if p.target_path == "peers")
    wf.decide_proposal(
        run_id, StageId.BUSINESS, peers.proposal_id, Decision.REJECTED, reason_code=ReasonCode.OFF_SCOPE
    )
    msg, info = ar.run_agent(wf, run_id, StageId.BUSINESS)
    # peers: rejected before -> skipped; moat: still pending from the first run -> not duplicated
    assert info.proposals == 0 and len(info.suppressed) == 1
    assert "rejected the same value before" in msg and "1 already waiting" in msg

    peers_stat = next(s for s in ar.override_stats(wf, StageId.BUSINESS) if s.field == "peers")
    assert peers_stat.rejected == 1 and "off scope" in peers_stat.sentence()

    # an upstream stage re-approved -> re-run suggested
    wf.edit_approved(
        run_id, StageId.BRIEF, dict(VALID[StageId.BRIEF], horizon="24 months"), note="new horizon"
    )
    assert ar.rerun_suggested(wf, run_id, StageId.BUSINESS, ar.last_run(wf, run_id, StageId.BUSINESS))


def test_suppression_notes_rationale():
    rejected = {("fake-agent", "peers", ar.value_key(["WMT"])): 2}
    kept, skipped = ar.suppress([prop("peers", ["WMT"]), prop("peers", ["TGT"])], rejected)
    assert len(kept) == 1 and skipped[0]["times"] == 2
    assert "rejected before" in kept[0].rationale


# ------------------------------------------------------------------ Stage 5 and Stage 6 agents
def ctx_for(stage, inherited, payload=None, user_inputs=None, parents=None):
    return AgentContext(
        "run_x",
        stage,
        StageInput(inherited=inherited, user_inputs=user_inputs or []),
        payload or {},
        parent_output_ids=parents or [],
    )


def test_stage5_agent_inputs_price_and_checks():
    assert parse_fred_csv("observation_date,DGS10\n2026-11-16,5.13\n2026-11-17,.\n") == (0.0513, "2026-11-16")
    csv_text = 'Date,"1 Mo","10 Yr"\n11/19/2026,4.20,5.04\n11/18/2026,4.10,5.07\n'
    assert parse_treasury_csv(csv_text, date(2026, 11, 18)) == (0.0507, "2026-11-18")
    assert parse_treasury_csv(csv_text, date(2026, 11, 20)) == (0.0504, "2026-11-19")
    quote = (
        0.0504,
        "2026-11-19",
        "US Treasury daily par yield curve, 10-year",
        "https://home.treasury.gov/x",
    )
    agent = ValuationAgent(
        research_methods=lambda s, p: {"error": "offline in tests"}, fetch_rate=lambda d: quote
    )
    payload = {
        "inputs": {"beta": {"value": 1.6, "source": "Regression vs S&P 500, 5y monthly"}},
        "checks": [{"name": "Weights sum", "status": "fail", "detail": "90%"}],
    }
    price_note = UserInput(kind="manual", content="NVDA share price $159.20 on 2026-11-17 (Nasdaq)")
    ctx = ctx_for(StageId.VALUATION, {"brief": {"as_of_date": "2026-11-19"}}, payload, [price_note])
    props = {p.target_path: p for p in agent.propose(ctx)}
    assert props["inputs.risk_free"].proposed_value["value"] == 0.0504
    assert props["inputs.risk_free"].evidence[0].page == "https://home.treasury.gov/x"
    assert props["inputs.risk_free"].claim_type == ClaimType.REPORTED_FACT
    assert "inputs.erp" in props and "inputs.beta" not in props  # beta already has a real source
    price = props["inputs.share_price"].proposed_value
    assert price["value"] == 159.2 and price["date"] == "2026-11-17"
    assert any("Weights sum" in n for n in ctx.notes)

    offline = ValuationAgent(
        research_methods=lambda s, p: {"error": "offline in tests"}, fetch_rate=lambda d: None
    )
    c2 = ctx_for(StageId.VALUATION, {})
    assert all(p.target_path != "inputs.risk_free" for p in offline.propose(c2))
    assert any("Risk-free" in n for n in c2.notes) and any("Share price" in n for n in c2.notes)


def test_user_price_needs_a_number():
    c = ctx_for(StageId.VALUATION, {}, user_inputs=[UserInput(kind="chat", content="no number here")])
    assert user_price(c) is None


def test_stage6_agent_answers_from_approved_outputs():
    brief = {
        "company": {"name": "Costco", "ticker": "COST"},
        "key_questions": [
            {"question": "What does the price imply?", "stage": 5},
            {"question": "Are earnings clean?", "stage": 3},
        ],
    }
    valuation = {
        "wacc_build": {"share_price": {"value": 100.0}},
        "football_field": [
            {"case": "base", "blended": 110.0},
            {"case": "upside", "blended": 150.0},
            {"case": "downside", "blended": 70.0},
            {"case": "probability-weighted", "blended": 112.5},
        ],
    }
    inherited = {
        "brief": brief,
        "business": {"external_factors": [{"factor": "Tariffs", "direction": "-"}]},
        "history": {
            "facts": [{"status": "approved"}],
            "flags": [{"title": "Big one-off", "severity": "high"}],
        },
        "forecast": {"case_weights": {"base": 0.5, "upside": 0.25, "downside": 0.25}},
        "valuation": valuation,
    }
    parents = ["o1", "o2", "o3", "o4", "o5"]
    ctx = ctx_for(StageId.VIEW, inherited, {}, parents=parents)
    assert refs(ctx) == {1: "stage1:o1", 2: "stage2:o2", 3: "stage3:o3", 4: "stage4:o4", 5: "stage5:o5"}
    props = ViewAgent().propose(ctx)
    assert all(p.claim_type == ClaimType.AI_GENERATED for p in props)
    answers = [p.proposed_value for p in props if p.target_path == "key_question_answers[]"]
    assert len(answers) == 2
    a5 = next(a for a in answers if a["question"].startswith("What does"))
    # its own answer, from the drafted valuation sentences, citing the approved valuation
    assert "$" in a5["answer"] and "stage5:o5" in a5["object_refs"]
    assert len({a["answer"] for a in answers}) == len(answers)  # no two questions share an answer
    # catalysts are dated events or say "date not found"; an external factor is not a catalyst or a risk
    cats = [p for p in props if p.target_path == "catalysts[]"]
    assert cats and all(p.proposed_value["date"] or "No date was found" in p.rationale for p in cats)
    assert {p.proposed_value for p in props if p.target_path == "risks[]"} == {"Big one-off"}
    drafts = [p.proposed_value for p in props if p.target_path == "draft_sections[]"]
    assert drafts and not any(p.target_path == "report_doc" for p in props)
    body = " ".join(d["body"] for d in drafts)
    assert "$112.50" in body and "TODO" not in body
    for d in drafts:  # every drafted sentence is a labelled claim of that section
        assert d["label"] and all(c["text"] in d["body"] and c["claim_type"] for c in d["_claims"])
    # EDGAR was not asked (no SEC contact in tests): said in the notes, and nothing drafted from it
    assert any("SEC EDGAR was not asked" in n for n in ctx.notes)
    assert not any("sec.gov" in e for d in drafts for c in d["_claims"] for e in c["evidence_ids"])

    sections = [{"id": f"s{i}", "title": d["title"], "body": "My own words."} for i, d in enumerate(drafts)]
    answered = {
        "key_question_answers": [{"question": "Are earnings clean", "answer": "Yes"}],
        "sections": sections,
    }
    later = ViewAgent().propose(ctx_for(StageId.VIEW, inherited, answered, parents=parents))
    assert len([p for p in later if p.target_path == "key_question_answers[]"]) == 1
    assert not any(p.target_path == "draft_sections[]" for p in later)  # written sections are left alone


def test_registry_has_stage5_and_stage6_agents():
    import erw.agents  # noqa: F401

    assert AGENTS[StageId.VALUATION].agent_id == "valuation-inputs"
    assert AGENTS[StageId.VIEW].agent_id == "view-drafter"


def test_app_builds_with_new_panel(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    app = create_app()
    text = dump(app.layout())
    for kind in ("agent-tick", "flt-type", "bulk-accept", "agent-history", "agent-learn"):
        assert f"stage-{kind}" in text
    assert "stage-decide" not in text and "Ask the agent" in text
    _factory.cache_clear()


def test_stage6_drafts_merge_into_the_editor():
    from erw.services.report_doc import merge_drafts

    val = {
        "wacc_build": {"share_price": {"value": 100.0}},
        "football_field": [{"case": "probability-weighted", "blended": 112.5}],
    }
    inh = {
        "brief": {"company": {"name": "Costco", "ticker": "COST"}, "framing": "sell_side"},
        "valuation": val,
    }
    props = ViewAgent().propose(ctx_for(StageId.VIEW, inh, {}))
    drafts = [p.proposed_value for p in props if p.target_path == "draft_sections[]"]
    merged = merge_drafts({"draft_sections": drafts})
    titles = [s["title"] for s in merged["sections"]]
    assert titles == [d["title"] for d in drafts]  # the template's order
    assert {c["section_id"] for c in merged["claims"]} <= {s["id"] for s in merged["sections"]}
    # a section the analyst wrote keeps its text; the drafted one is added below it
    own = {"sections": [{"id": "s1", "title": titles[0], "body": "My view."}], "draft_sections": drafts[:1]}
    assert merge_drafts(own)["sections"][0]["body"].startswith("My view.")
