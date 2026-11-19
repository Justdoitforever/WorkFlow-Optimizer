"""Stage 2 research agent: peers, drivers, KPIs and factors from a 10-K and the analyst's inputs."""

from __future__ import annotations

from erw.agents.base import AGENTS, AgentContext
from erw.agents.stage2_research import CompositeBusinessAgent, ResearchAgent, candidate_names
from erw.agents.stage2_sources import classify, html_to_text, sections, text_fragment_url, user_documents
from erw.domain.models import ClaimType, StageId, StageInput, UserInput
from erw.domain.stages.stage2_business import BusinessView
from tests.unit.stage2 import fakes


def _ctx(user_inputs=()):
    brief = {"company": {"name": "NVIDIA", "ticker": "NVDA", "cik": fakes.CIK}}
    inp = StageInput(inherited={"brief": brief}, user_inputs=list(user_inputs))
    return AgentContext("run_x", StageId.BUSINESS, inp, {})


def _by_target(props):
    out = {}
    for p in props:
        out.setdefault(p.target_path, []).append(p)
    return out


def test_html_sections_skip_toc_and_hidden_header():
    text = html_to_text(fakes.TENK_HTML)
    assert "hidden xbrl header" not in text
    parts = sections(text)
    assert "full-stack accelerated computing" in parts["business"]
    assert parts["competition"].lstrip().startswith("Competition")
    assert "export control" in parts["risk"] and "Item 7" not in parts["risk"]
    assert "Customer A accounted for 18%" in parts["mdna"]


def test_candidate_names_and_classify():
    names = candidate_names("Our competitors include Advanced Micro Devices, Intel and Broadcom Inc.")
    assert names == ["Advanced Micro Devices", "Intel", "Broadcom"]
    assert classify(fakes.TRANSCRIPT) == "earnings_call"
    assert classify("Rating: Overweight. Price target $200.") == "analyst_report"


def test_text_fragment_url_scrolls_to_quote():
    quote = "Our current competitors include suppliers of GPUs and custom chips"
    url = text_fragment_url("https://x.test/doc.htm#old", quote)
    assert url.startswith("https://x.test/doc.htm#:~:text=Our%20current%20competitors")
    assert text_fragment_url("", "q") == ""


def test_agent_suggests_peers_drivers_kpis_factors_with_per_item_sources(tmp_path):
    client, _ = fakes.client(tmp_path)
    transcript = UserInput(kind="document", content=fakes.TRANSCRIPT)
    result = ResearchAgent(client, fetch_urls=False).run(_ctx([transcript]))
    t = _by_target(result.proposals)
    assert result.pack_id == "semis_accelerated_compute"
    assert t["industry_pack_id"][0].proposed_value == "semis_accelerated_compute"

    peers = {p.proposed_value["ticker"]: p for p in t["peers[]"]}
    assert {"AMD", "INTC", "AVGO", "GOOGL", "AMZN", "MRVL"} <= set(peers)
    assert "NVDA" not in peers  # never the company itself
    assert "HWM" not in peers  # "How do you see..." is a question, not Howmet
    amd = peers["AMD"].proposed_value
    assert {s["source_type"] for s in amd["sources"]} == {"10-K", "earnings_call"}
    tenk = next(s for s in amd["sources"] if s["source_type"] == "10-K")
    assert tenk["url"] == fakes.TENK_URL and tenk["locator"] == "Item 1. Business > Competition"
    assert "Advanced Micro Devices" in tenk["quote"]
    assert peers["AMD"].claim_type == ClaimType.REPORTED_FACT
    assert peers["MRVL"].claim_type == ClaimType.GUIDANCE  # only named on the call

    drivers = {p.proposed_value["name"]: p.proposed_value for p in t["driver_tree[]"]}
    asp = drivers["Units shipped x ASP"]
    assert asp["level"] == "company" and asp["kind"] == "revenue"
    assert [s["source_type"] for s in asp["sources"]][:2] == ["industry_pack", "10-K"]
    assert drivers["Wafer and packaging cost"]["kind"] == "cost"

    kpis = {p.proposed_value["name"]: p.proposed_value for p in t["kpis[]"]}
    assert kpis["Gross margin"]["level"] == "company" and kpis["Gross margin"]["why"]

    ext = {p.proposed_value["factor"]: p.proposed_value for p in t["external_factors[]"]}
    assert ext["Export controls (China)"]["sensitivity"].startswith("Medium")
    assert ext["Trade, tariffs and export controls"]["sources"][0]["locator"] == "Item 1A. Risk Factors"
    internal = {p.proposed_value["factor"]: p.proposed_value for p in t["internal_factors[]"]}
    assert "18%" in internal["Customer concentration"]["detail"]
    assert "Capital allocation" in internal

    # every item has its own sources, the proposal mirrors them as evidence, and the items validate
    for p in result.proposals:
        if p.target_path.endswith("[]"):
            assert p.proposed_value["sources"] and p.evidence
    view = BusinessView.model_validate(
        {
            lst.removesuffix("[]"): [p.proposed_value for p in ps]
            for lst, ps in t.items()
            if lst.endswith("[]")
        }
    )
    assert view.peers and view.internal_factors


def test_without_filing_text_falls_back_to_pack_and_says_why(tmp_path):
    client, _ = fakes.client(tmp_path, tenk_status=403)
    result = ResearchAgent(client, fetch_urls=False).run(_ctx())
    assert any("ERW_SEC_USER_AGENT" in n for n in result.notes)
    peers = [p for p in result.proposals if p.target_path == "peers[]"]
    assert peers and all(p.claim_type == ClaimType.ANALYST_ASSUMPTION for p in peers)
    assert all(p.proposed_value["sources"][0]["source_type"] == "industry_pack" for p in peers)


def test_rerun_skips_items_already_in_the_output(tmp_path):
    client, _ = fakes.client(tmp_path)
    ctx = _ctx()
    ctx.current_payload = {
        "industry_pack_id": "semis_accelerated_compute",
        "peers": [{"ticker": "AMD"}],
        "kpis": [{"name": "Gross margin"}],
    }
    t = _by_target(ResearchAgent(client, fetch_urls=False).run(ctx).proposals)
    assert "industry_pack_id" not in t
    assert "AMD" not in {p.proposed_value["ticker"] for p in t["peers[]"]}
    assert "Gross margin" not in {p.proposed_value["name"] for p in t["kpis[]"]}


def test_user_documents_and_registration():
    docs = user_documents(
        [{"input_id": "u1", "kind": "url", "content": "https://example.com/report"}], fetch=False
    )
    assert docs[0].url == "https://example.com/report" and docs[0].doc_type == "url"
    assert isinstance(AGENTS[StageId.BUSINESS], CompositeBusinessAgent)
