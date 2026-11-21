"""The Stage 2 industry-fit agent and its card (made-up company; no network)."""

from __future__ import annotations

from app.components.industry_fit import fit_card
from erw.agents import industry_fit_agent as agent_mod
from erw.agents.base import EXTRA_AGENTS, AgentContext
from erw.domain.models import ClaimType, StageId, StageInput
from erw.domain.stages.stage2_business import BusinessView
from erw.services import company_measures as cm


def seg_fact(member: str, value: float) -> dict:
    slug = member.lower().replace(" ", "")
    return {
        "line_item": f"co.segments.segment.revenues.acme.{slug}member",
        "line_label": member,
        "statement": "segments",
        "period": "FY2025",
        "value": value,
    }


FACTS = [seg_fact("Consumer Banking", 600), seg_fact("Retail Stores", 400)]
TEXT = (
    "Consumer Banking\nWe take deposits and make loans.\n\n"
    "Retail Stores\nWe sell merchandise in our stores.\n"
)


def _ctx(monkeypatch, payload: dict, facts: list[dict] | None = None, text: str = TEXT) -> AgentContext:
    monkeypatch.setattr(agent_mod, "_business_text", lambda brief, p: (text, "5311", "10-K filed 2026-02-01"))
    monkeypatch.setattr(cm, "_parts", lambda run_id, sf=None: {"history": {"facts": facts or []}})
    monkeypatch.setattr(cm, "filing_found", lambda run_id, sf=None, client=None: [])
    inp = StageInput(inherited={"brief": {"company": {"name": "Acme Corp", "ticker": "ACME", "cik": "1234"}}})
    return AgentContext("run_none", StageId.BUSINESS, inp, payload)


def test_registered_for_stage_2():
    assert any(a.agent_id == "industry-fit" for a in EXTRA_AGENTS[StageId.BUSINESS])


def test_proposes_a_module_per_segment_and_the_pack_of_the_largest(monkeypatch):
    ctx = _ctx(monkeypatch, {"industry_pack_id": "retail"}, FACTS)
    props = agent_mod.IndustryFitAgent().propose(ctx)
    fit_prop = next(p for p in props if p.target_path == "industry_fit")
    rows = {m["segment"]: m["module_id"] for m in fit_prop.proposed_value["modules"]}
    assert rows == {"Consumer Banking": "banks", "Retail Stores": "retail"}
    assert fit_prop.claim_type == ClaimType.ANALYST_ASSUMPTION and fit_prop.evidence
    assert "Consumer Banking (60% of segment revenue): Banks" in fit_prop.rationale
    assert "only 40% of segment revenue" in fit_prop.rationale  # the SIC flag is spelled out
    pack = next(p for p in props if p.target_path == "industry_pack_id")
    assert pack.proposed_value == "banks" and "Retail" in pack.rationale

    # the payload model takes it, and an accepted fit is not proposed again
    accepted = {"industry_pack_id": "banks", "industry_fit": fit_prop.proposed_value}
    assert BusinessView(**accepted).industry_fit["primary"] == "banks"
    assert agent_mod.IndustryFitAgent().propose(_ctx(monkeypatch, accepted, FACTS)) == []


def test_before_stage_3_it_reads_the_10k_wording_and_says_so(monkeypatch):
    text = "We have two reportable segments: Consumer Banking and Retail Stores.\n" + TEXT
    props = agent_mod.IndustryFitAgent().propose(_ctx(monkeypatch, {}, [], text))
    (p,) = props  # no pack in use yet: the main agent proposes that one
    assert p.proposed_value["segments_from"] == "10-K text"
    assert {m["module_id"] for m in p.proposed_value["modules"]} == {"banks", "retail"}
    assert p.confidence < 0.6

    # no segments and only the SIC code to go on: the main agent already proposes the pack from it
    ctx = _ctx(monkeypatch, {}, [], "Nothing about segments here.")
    assert agent_mod.IndustryFitAgent().propose(ctx) == [] and ctx.notes == []

    # no segments, but the business section describes the business: matched as a whole, and it says so
    ctx = _ctx(monkeypatch, {}, [], "We sell merchandise in our stores and warehouses.")
    (p,) = agent_mod.IndustryFitAgent().propose(ctx)
    assert p.proposed_value["segments_from"] == "none" and any("after Stage 3" in n for n in ctx.notes)
    assert [m["module_id"] for m in p.proposed_value["modules"]] == ["retail"]


def test_a_row_set_by_the_analyst_is_kept(monkeypatch):
    payload = {
        "industry_pack_id": "banks",
        "industry_fit": {
            "modules": [
                {"segment": "Retail Stores", "module_id": "internet_platforms", "chosen_by": "analyst"}
            ]
        },
    }
    (p,) = [
        x
        for x in agent_mod.IndustryFitAgent().propose(_ctx(monkeypatch, payload, FACTS))
        if x.target_path == "industry_fit"
    ]
    rows = {m["segment"]: (m["module_id"], m["chosen_by"]) for m in p.proposed_value["modules"]}
    assert rows["Retail Stores"] == ("internet_platforms", "analyst")
    assert rows["Consumer Banking"] == ("banks", "rules")


def test_card_shows_rows_coverage_and_flags(monkeypatch):
    assert fit_card({}) == [] and fit_card(None) == []
    props = agent_mod.IndustryFitAgent().propose(_ctx(monkeypatch, {"industry_pack_id": "retail"}, FACTS))
    value = next(p for p in props if p.target_path == "industry_fit").proposed_value
    (card,) = fit_card({"industry_fit": value})
    text = str(card)
    assert "Consumer Banking" in text and "Banks" in text and "60%" in text
    assert "only 40% of segment revenue" in text and "Segments from the company's filings" in text
