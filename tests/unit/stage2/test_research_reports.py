"""Stage 2: research reports added under the peer set feed drivers, KPIs and talking points."""

from __future__ import annotations

import base64
import json

from app.pages import stage2_business as page
from erw.agents.stage2_packs import pack_by_id
from erw.agents.stage2_reports import analyze, pack_names, stated_items
from erw.agents.stage2_research import ResearchAgent
from erw.agents.stage2_sources import user_documents
from erw.domain.models import ClaimType, StageId, StageInput, UserInput
from erw.domain.stages.stage2_business import BusinessView
from tests.unit.layout.test_stage_layout import ids_in_order, key
from tests.unit.stage2 import fakes

SELL_SIDE = """Acme Securities | NVIDIA Corp (NVDA) | Overweight | Price target $250
We reiterate Overweight and raise our price target to $250, based on 32x CY27 EPS of $7.80.
Key drivers for our estimates are hyperscaler capex, Blackwell pricing and networking attach.
We model data center revenue growth of 45% in FY28, driven by units shipped and higher ASP.
Key metrics to watch: gross margin, inventory days and purchase commitments.
We believe the market underestimates networking attach as a second growth engine.
Key risks to our price target include tighter export controls on China and slower hyperscaler capex.
A catalyst is the GTC event in March, where we expect Rubin pricing details.
Free cash flow of $180bn in FY28 supports buybacks; an FCF yield of 3% looks undemanding.
"""

INDUSTRY = """Global AI Accelerator Market Report 2026
The addressable market for AI accelerators reaches $600bn by 2030, a 28% CAGR over the forecast period.
Market share of custom ASICs rises to 25% by 2030 as hyperscalers ramp in-house chips.
Key drivers of market size are model training compute, inference adoption and power availability.
"""


def _docs(*pairs):
    return user_documents(
        [{"input_id": f"uin_{i}", "kind": k, "content": t} for i, (k, t) in enumerate(pairs)], fetch=False
    )


def test_input_kind_sets_the_document_type():
    docs = _docs(("sell_side_report", "Notes on NVDA"), ("industry_report", "Market notes"), ("chat", "hi"))
    assert [d.doc_type for d in docs] == ["analyst_report", "industry_report", "user_upload"]
    # untyped documents are still recognised from their wording
    assert _docs(("document", INDUSTRY))[0].doc_type == "industry_report"


def test_stated_key_driver_lists_are_taken_as_written():
    items = stated_items(
        "Key drivers for our estimates are hyperscaler capex, Blackwell pricing and networking."
    )
    assert items == [
        ("Hyperscaler capex", "driver"),
        ("Blackwell pricing", "driver"),
        ("Networking", "driver"),
    ]
    assert ("Purchase commitments", "kpi") in stated_items(
        "Key metrics to watch: gross margin and purchase commitments."
    )


def test_page_furniture_after_key_metrics_is_not_a_metric():
    # a broker's cover-page box ("Trading data and key metrics" then the price range), and a table row
    assert stated_items("Trading data and key metrics 52-wk range US$367.46-193.41 Market cap.") == []
    assert stated_items("Key metrics: 527 Adj, net new ARR and gross margin") == [
        ("Net new ARR", "kpi"),
        ("Gross margin", "kpi"),
    ]
    # a name with a short number in it is still a name
    assert ("Top 10 customers' share", "kpi") in stated_items("Key metrics: Top 10 customers' share.")


def test_report_drivers_kpis_and_talking_points_with_their_passages():
    pack = pack_by_id("semis_accelerated_compute")
    found = analyze(_docs(("sell_side_report", SELL_SIDE)), pack, pack_names(pack))
    drivers = {d.name: d for d in found.drivers}
    kpis = {k.name: k for k in found.kpis}
    assert {"Pricing / ASP", "Hyperscaler capex", "Networking attach"} <= set(drivers)
    assert drivers["Hyperscaler capex"].kind == "revenue"
    # the metrics the report values the stock on are valuation anchors
    assert "valuation anchor" in kpis["EPS"].why.lower() and "Free cash flow" in kpis
    assert "Purchase commitments" in kpis
    # pack items (gross margin, inventory days) are not proposed twice
    assert "Gross margin" not in kpis and "Inventory days" not in kpis
    ext = {f.factor: f for f in found.external}
    assert ext["Export controls (China) (risk in research)"].direction == "-"
    assert "Hyperscaler capex cycle (risk in research)" in ext
    internal = {f.factor for f in found.internal}
    assert "Pricing / ASP (catalyst in research)" in internal
    assert any(f.startswith("The market underestimates networking attach") for f in internal)
    for item in [*found.drivers, *found.kpis, *found.external, *found.internal]:
        assert item.sources and all(s.claim_type == ClaimType.ANALYST_JUDGMENT for s in item.sources)
        assert all(s.quote and s.source_type == "analyst_report" for s in item.sources)


def test_agent_adds_research_items_to_the_sections(tmp_path):
    client, _ = fakes.client(tmp_path)
    brief = {"company": {"name": "NVIDIA", "ticker": "NVDA", "cik": fakes.CIK}}
    inputs = [
        UserInput(kind="sell_side_report", content=SELL_SIDE),
        UserInput(kind="industry_report", content=INDUSTRY),
    ]
    ctx = __import__("erw.agents.base", fromlist=["AgentContext"]).AgentContext(
        "run_x", StageId.BUSINESS, StageInput(inherited={"brief": brief}, user_inputs=inputs), {}
    )
    result = ResearchAgent(client, fetch_urls=False).run(ctx)
    research = [
        p
        for p in result.proposals
        if p.claim_type == ClaimType.ANALYST_JUDGMENT and p.target_path != "peers[]"
    ]
    targets = {p.target_path for p in research}
    assert {"driver_tree[]", "kpis[]", "external_factors[]", "internal_factors[]"} <= targets
    assert any("research report" in n for n in result.notes)
    # industry research counts too: market size from the industry report
    names = {p.proposed_value.get("name") for p in research}
    assert "Market size and growth" in names
    # every item validates and passes the Stage 2 rule (definition and source on drivers and KPIs)
    view = {"driver_tree": [], "kpis": [], "external_factors": [], "internal_factors": []}
    for p in research:
        view[p.target_path.removesuffix("[]")].append(p.proposed_value)
    model = BusinessView.model_validate(view)
    assert all(d.definition and d.source for d in model.driver_tree)
    assert all(k.definition and k.source for k in model.kpis)


def test_no_research_reports_says_how_to_add_them(tmp_path):
    client, _ = fakes.client(tmp_path)
    brief = {"company": {"name": "NVIDIA", "ticker": "NVDA", "cik": fakes.CIK}}
    from erw.agents.base import AgentContext

    inp = StageInput(
        inherited={"brief": brief}, user_inputs=[UserInput(kind="chat", content="Remember the CEO change.")]
    )
    result = ResearchAgent(client, fetch_urls=False).run(AgentContext("r", StageId.BUSINESS, inp, {}))
    assert any("Sell-side report" in n for n in result.notes)


def test_inputs_card_sits_between_the_peer_set_and_the_other_sections():
    from app.components.stage_panel import panel

    order = ids_in_order(panel(StageId.BUSINESS, page.work_area(), inputs_in_work_area=True))
    peers, rest = order.index(page.sid("sections-peers")), order.index(page.sid("sections"))
    text = order.index(key("uin-text", StageId.BUSINESS))
    assert peers < order.index(page.sid("upload")) < text < rest
    assert order.count(key("uin-text", StageId.BUSINESS)) == 1  # the panel leaves its own card out
    kinds = [
        o["value"] for o in _component(panel(StageId.BUSINESS, page.work_area(), True), "uin-kind").options
    ]
    assert kinds[:2] == ["sell_side_report", "industry_report"]


def _component(root, kind):
    want = key(kind, StageId.BUSINESS)

    def walk(c):
        cid = getattr(c, "id", None)
        if cid is not None and json.dumps(cid, sort_keys=True) == want:
            return c
        kids = getattr(c, "children", None)
        for k in kids if isinstance(kids, list | tuple) else [kids]:
            if hasattr(k, "to_plotly_json") and (hit := walk(k)) is not None:
                return hit
        return None

    return walk(root)


def test_uploaded_text_report_keeps_its_file_name_as_title():
    contents = "data:text/plain;base64," + base64.b64encode(SELL_SIDE.encode()).decode()
    text = page.decode_upload(contents, "acme_nvda.txt")
    assert text.splitlines()[0] == "acme_nvda.txt"
    doc = _docs(("sell_side_report", text))[0]
    assert doc.title == "acme_nvda.txt" and doc.doc_type == "analyst_report"
