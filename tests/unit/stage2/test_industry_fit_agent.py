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
    # no pack in use yet: the main agent proposes that one, so no industry_pack_id proposal here
    assert not [x for x in props if x.target_path == "industry_pack_id"]
    (p,) = [x for x in props if x.target_path == "industry_fit"]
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


def test_peers_for_each_segments_module(monkeypatch):
    """A bank segment inside a retailer: the pack in use is retail, so bank peers are proposed too,
    each saying which segment it is for; peers already listed and the company itself are skipped."""
    from erw.agents.stage2_packs import pack_by_id

    bank_peers = pack_by_id("banks").sample_peers
    payload = {"industry_pack_id": "retail", "peers": [{"ticker": bank_peers[0]}]}
    props = agent_mod.IndustryFitAgent().propose(_ctx(monkeypatch, payload, FACTS))
    peers = [p for p in props if p.target_path == "peers[]"]
    tickers = [p.proposed_value["ticker"] for p in peers]
    assert tickers and set(tickers) <= set(bank_peers) and bank_peers[0] not in tickers
    assert len(tickers) <= 3 and "ACME" not in tickers
    assert all(
        "Consumer Banking segment, 60% of segment revenue" in p.proposed_value["reason"] for p in peers
    )
    assert all(p.agent_id == "industry-fit" and p.evidence for p in peers)

    # one business: nothing beyond the main agent's own pack peers
    one = [seg_fact("Retail Stores", 400), seg_fact("Online Stores", 100)]
    props = agent_mod.IndustryFitAgent().propose(_ctx(monkeypatch, {"industry_pack_id": "retail"}, one))
    assert not [p for p in props if p.target_path == "peers[]"]


def test_suggested_pack_and_fit_show_in_the_work_area_not_only_the_agent_panel(monkeypatch):
    """Dress rehearsal 2, gap 9: the industry pack and fit were only in the collapsed agent panel."""
    from app.pages import stage2_business as page

    props = agent_mod.IndustryFitAgent().propose(_ctx(monkeypatch, {"industry_pack_id": "retail"}, FACTS))
    fit = next(p for p in props if p.target_path == "industry_fit")
    pending = [
        {
            "proposal_id": "p1",
            "target_path": "industry_pack_id",
            "proposed_value": "banks",
            "rationale": "Industry pack 'Banks' from SIC 6021.",
            "decision": None,
        },
        {
            "proposal_id": "p2",
            "target_path": "industry_fit",
            "proposed_value": fit.proposed_value,
            "rationale": "",
            "decision": None,
        },
    ]
    (card,) = fit_card({}, pending)
    text = _dump(card)
    assert "Banks" in text and "Suggested" in text and "Consumer Banking" in text
    assert '"proposal": "p1"' in text and '"proposal": "p2"' in text  # Accept / Reject on each
    assert '"type": "s2-decide"' in text  # the work area's own decision buttons
    # once accepted, the pack is shown as in use, with no buttons
    (card,) = fit_card({"industry_pack_id": "banks"}, [dict(pending[0], decision="accepted")])
    text = _dump(card)
    assert "In use" in text and "s2-decide" not in text
    # on the page: above the peer set, which stays the first block
    first = page.render_sections({}, pending)[0]
    shown = _dump(first)
    assert shown.index("Industry pack") < shown.index("Peer")


def _dump(component):
    import json

    return json.dumps(
        component, default=lambda o: o.to_plotly_json() if hasattr(o, "to_plotly_json") else str(o)
    )
