"""Stage workspace layout: agent panel as a header dropdown, full-width work area, inputs below it."""

from __future__ import annotations

import json

from app.components import agent_dropdown
from app.components.stage_panel import panel, pid
from erw.domain.models import StageId


def ids_in_order(component) -> list[str]:
    out: list[str] = []

    def walk(c):
        cid = getattr(c, "id", None)
        if cid is not None:
            out.append(json.dumps(cid, sort_keys=True) if isinstance(cid, dict) else cid)
        kids = getattr(c, "children", None)
        for k in kids if isinstance(kids, list | tuple) else [kids]:
            if hasattr(k, "to_plotly_json"):
                walk(k)

    walk(component)
    return out


def key(kind: str, stage: StageId) -> str:
    return json.dumps(pid(kind, stage), sort_keys=True)


def test_order_header_agent_then_work_area_then_inputs_then_gate():
    for stage in StageId:
        order = ids_in_order(panel(stage))
        pos = {
            k: order.index(key(k, stage))
            for k in (
                "status",
                "agent-toggle",
                "agent-collapse",
                "proposals",
                "payload",
                "uin-text",
                "uin-list",
                "gate",
            )
        }
        assert pos["agent-toggle"] < pos["agent-collapse"] < pos["proposals"]  # panel sits in the header
        assert pos["proposals"] < pos["payload"]  # agent panel above the work area
        assert pos["payload"] < pos["uin-text"] < pos["gate"]  # inputs below the work area, above the gate


def test_existing_agent_ids_kept():
    order = set(ids_in_order(panel(StageId.HISTORY)))
    # the agent panel's contents come from app/components/agent_panel.py: row decisions replaced the
    # old prop-id / decide form, filtered bulk actions replaced accept-all
    for kind in (
        "run-agent",
        "proposals",
        "agent-tick",
        "flt-type",
        "flt-status",
        "bulk-accept",
        "bulk-reject",
        "agent-history",
        "agent-learn",
        "agent-count",
        "agent-open",
    ):
        assert key(kind, StageId.HISTORY) in order


def test_count_label():
    assert agent_dropdown.count_label(0) == ("0 pending", "erw-agent-count")
    assert agent_dropdown.count_label(3) == ("3 pending", "erw-agent-count erw-agent-count-wait")
    assert agent_dropdown.pending_count(None, StageId.BRIEF) == 0


def test_pending_count_reads_the_current_draft(db_url, monkeypatch, wf, runs):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.services import _factory
    from erw.domain.models import Proposal

    _factory.cache_clear()
    run = runs.start("COST", "COST")
    wf.create_draft(run.run_id, StageId.BRIEF)
    wf.add_proposals(run.run_id, StageId.BRIEF, [Proposal(target_path="question", proposed_value="Q?")])
    assert agent_dropdown.pending_count(run.run_id, StageId.BRIEF) == 1
    _factory.cache_clear()


def test_dropdown_callbacks_registered(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    app = create_app()
    outputs = " ".join(app.callback_map)
    for kind in ("agent-open", "agent-collapse", "agent-count"):
        assert f"stage-{kind}" in outputs
    _factory.cache_clear()
