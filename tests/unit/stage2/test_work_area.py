"""Stage 2 work area: sections, sources with lineage per item, add/remove peers, and the review gate."""

from __future__ import annotations

import json

import pytest

from app.pages import stage2_business as page
from erw.agents.base import AgentContext
from erw.agents.stage2_research import ResearchAgent
from erw.domain.models import Decision, StageId
from erw.domain.stages import STAGES
from erw.services import WorkflowError
from tests.fixtures_payloads import VALID
from tests.unit.stage2 import fakes


def _payload_and_proposals(tmp_path):
    client, _ = fakes.client(tmp_path)
    from erw.domain.models import StageInput

    inp = StageInput(inherited={"brief": {"company": {"name": "NVIDIA", "cik": fakes.CIK}}})
    props = (
        ResearchAgent(client, fetch_urls=False).run(AgentContext("r", StageId.BUSINESS, inp, {})).proposals
    )
    accepted_peer = next(p for p in props if p.target_path == "peers[]")
    payload = {"peers": [accepted_peer.proposed_value]}
    pending = [p.model_dump(mode="json") for p in props if p is not accepted_peer]
    return payload, pending, accepted_peer


def _walk_ids(c, found):
    cid = getattr(c, "id", None)
    if cid is not None:
        found.append(cid)
    kids = getattr(c, "children", None)
    for k in kids if isinstance(kids, list | tuple) else [kids]:
        if hasattr(k, "to_plotly_json"):
            _walk_ids(k, found)
    return found


def test_sections_split_accepted_and_pending(tmp_path):
    payload, pending, accepted = _payload_and_proposals(tmp_path)
    peers = page.section_entries(payload, pending, "peers")
    assert (
        peers[0]["status"] == "accepted" and peers[0]["item"]["ticker"] == accepted.proposed_value["ticker"]
    )
    assert all(e["status"] == "pending" for e in peers[1:]) and len(peers) > 3
    factors = page.section_entries(payload, pending, "factors")
    assert {e["list"] for e in factors} == {"external_factors", "internal_factors"}


def test_sources_index_links_each_source_to_the_items_it_supports(tmp_path):
    payload, pending, _ = _payload_and_proposals(tmp_path)
    srcs = page.sources_index(page.section_entries(payload, pending, "peers"))
    comp = next(s for s in srcs if s["source"]["locator"] == "Item 1. Business > Competition")
    assert srcs[0]["source"]["source_type"] == "10-K"  # filings listed first
    names = {i["name"].split()[0] for i in comp["items"]}
    assert {"AMD", "INTC", "AVGO"} <= names
    assert all(i["item_id"] for i in comp["items"])


def test_render_has_items_and_sources_tabs_with_open_and_show_in_app(tmp_path):
    payload, pending, _ = _payload_and_proposals(tmp_path)
    ids = _walk_ids(__import__("dash").html.Div(page.render_sections(payload, pending)), [])
    tabs = [i for i in ids if isinstance(i, dict) and i.get("type") == "s2-tabs"]
    assert {t["section"] for t in tabs} == set(page.SECTIONS)
    gotos = [i for i in ids if isinstance(i, dict) and i.get("type") == "s2-goto"]
    assert gotos and all(g["item"] for g in gotos)
    item_anchors = {i for i in ids if isinstance(i, str) and i.startswith("s2item-")}
    assert {f"s2item-{g['item']}" for g in gotos} <= item_anchors  # every jump has a target
    decides = [i for i in ids if isinstance(i, dict) and i.get("type") == "s2-decide"]
    assert {d["d"] for d in decides} == {"accepted", "rejected"}
    html_text = json.dumps(page.render_sections(payload, pending)[0].to_plotly_json(), default=str)
    assert "#:~:text=" in html_text  # open-original links jump to the quoted passage


def test_add_and_remove_peer():
    payload = page.add_peer({}, "amd", "Advanced Micro Devices", "Closest GPU rival")
    peer = payload["peers"][0]
    assert peer["ticker"] == "AMD" and peer["origin"] == "user"
    assert peer["sources"][0]["claim_type"] == "analyst_judgment"
    with pytest.raises(WorkflowError):
        page.add_peer(payload, "AMD", "", "")
    with pytest.raises(WorkflowError):
        page.add_peer(payload, " ", "", "")
    assert page.remove_item(payload, peer["item_id"])["peers"] == []


def test_dedupe_new_against_pending(tmp_path):
    _, pending, accepted = _payload_and_proposals(tmp_path)
    assert page.dedupe_new([accepted], [accepted.model_dump(mode="json")]) == []
    assert page.dedupe_new([accepted], pending) == [accepted]


def test_accepted_suggestions_pass_the_stage2_gate(wf, runs, tmp_path, monkeypatch):
    client, _ = fakes.client(tmp_path)
    run_id = runs.start("NVDA", "NVDA").run_id
    brief = dict(VALID[StageId.BRIEF])
    brief["company"] = {"name": "NVIDIA", "ticker": "NVDA", "cik": fakes.CIK}
    wf.create_draft(run_id, StageId.BRIEF, brief)
    wf.approve(run_id, StageId.BRIEF)
    cur = wf.create_draft(run_id, StageId.BUSINESS, {})
    props = (
        ResearchAgent(client, fetch_urls=False)
        .run(AgentContext(run_id, StageId.BUSINESS, cur.input, cur.payload))
        .proposals
    )
    wf.add_proposals(run_id, StageId.BUSINESS, props)
    for p in props:
        wf.decide_proposal(run_id, StageId.BUSINESS, p.proposal_id, Decision.ACCEPTED)
    out = wf.current(run_id, StageId.BUSINESS)
    assert STAGES[StageId.BUSINESS].approval_issues(out.payload) == []
    assert len(out.payload["peers"]) >= 3 and out.payload["industry_pack_id"] == "semis_accelerated_compute"
    approved = wf.approve(run_id, StageId.BUSINESS)
    assert approved.status.value == "approved"


def test_work_area_callbacks_wire_to_existing_ids(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from dash import Dash, html

    from app.components.stage_panel import panel
    from app.services import _factory

    _factory.cache_clear()
    app = Dash(__name__, suppress_callback_exceptions=True)
    app.layout = html.Div(
        [
            __import__("dash").dcc.Dropdown(id="research-run"),
            panel(StageId.BUSINESS, page.work_area(), inputs_in_work_area=True),
        ]
    )
    page.register_callbacks(app)
    ids = {json.dumps(i, sort_keys=True) if isinstance(i, dict) else i for i in _walk_ids(app.layout, [])}
    for cb in app.callback_map.values():
        for dep in cb["inputs"] + cb["state"]:
            dep_id = dep["id"]
            if isinstance(dep_id, str) and dep_id.startswith("{"):
                dep_id = json.loads(dep_id)
            if isinstance(dep_id, dict):
                if any(v in ("ALL", "MATCH") or isinstance(v, list) for v in dep_id.values()):
                    continue  # wildcard: rendered with the items
                assert json.dumps(dep_id, sort_keys=True) in ids, dep
            else:
                assert dep_id in ids, dep
    _factory.cache_clear()
