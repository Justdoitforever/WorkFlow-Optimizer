"""The Stage 3 earnings-release agent (erw.agents.release_agents.ReleaseAgent) and the rule that a filed
10-K / 10-Q replaces release figures (erw.agents.stage3_history). Synthetic filer, no network."""

from __future__ import annotations

from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.release_agents import ReleaseAgent
from erw.agents.stage3_history import HistoryAgent
from erw.domain.models import StageId, StageInput
from erw.ingest.release_tables import MARK
from erw.services.approvals import set_path
from tests.unit.ingest import release_fixture as fx

KPI_TEXT = (
    "<p>Annual Recurring Revenue (ARR) grew 20% year-over-year to $1.20 billion as of December 31, 2025.</p>"
    "<p>AI-first ARR was $90 million.</p>"
)


def inp(industry: str = "software_saas") -> StageInput:
    return StageInput(
        inherited={
            "brief": {"company": {"ticker": "ACME", "cik": fx.CIK, "name": "Acme Corp"}},
            "business": {"industry_pack_id": industry},
        }
    )


def run(tmp_path, payload: dict[str, Any] | None = None, **kw: Any):
    ctx = AgentContext("r", StageId.HISTORY, inp(), payload or {})
    client = fx.client(tmp_path, html=fx.release(KPI_TEXT), **kw)
    return ReleaseAgent(client).propose(ctx), ctx


def facts(props) -> list[dict[str, Any]]:
    return [r for p in props if p.target_path == "facts[]" for r in p.proposed_value]


def test_release_statements_kpis_and_what_the_release_lacks(tmp_path):
    props, ctx = run(tmp_path)
    rows = {(r["line_item"], r["period"]): r for r in facts(props)}
    fy = rows[("revenue", "FY 2025-01-01..2025-12-31")]
    assert fy["value"] == 1030.0 and MARK in fy["source"] and "Total revenue" in fy["source"]
    assert rows[("total_assets", "at 2025-12-31")]["value"] == 1250.0
    # the industry's measure, with its period end and the sentence it came from; the part of it is not read
    arr = rows[("doc.segments.arr", "at 2025-12-31")]
    assert arr["value"] == 1200.0 and arr["unit"] == "USD" and arr["statement"] == "segments"
    assert "grew 20% year-over-year to $1.20 billion" in arr["source"] and MARK not in arr["source"]
    assert len([k for k in rows if k[0] == "doc.segments.arr"]) == 1
    # every proposal names its evidence; release rows are reported facts at less than filing confidence
    assert all(p.evidence and p.confidence <= 0.85 for p in props)
    # the release does not print cost of revenue as filed: the year has a gap, and the flag says which
    (flag,) = [p.proposed_value for p in props if p.target_path == "flags[]"]
    assert flag["severity"] == "medium" and "Cost of revenue" in flag["title"]
    assert any("Cost of revenue" in n and "not read" in n for n in ctx.notes)
    # the 10-K and 10-Q text could not be fetched here: said, and the release was still read
    assert any("10-K" in n and "could not be read" in n for n in ctx.notes)


def test_accepted_release_figures_are_not_proposed_again(tmp_path):
    props, _ctx = run(tmp_path)
    payload: dict[str, Any] = {}
    for p in props:
        payload = set_path(payload, p.target_path, p.proposed_value)
    again, _ = run(tmp_path, payload)
    assert facts(again) == []


@pytest.mark.parametrize("broken", ["companyfacts/", "submissions/", "-index.htm", "ex991.htm"])
def test_when_edgar_cannot_be_read_nothing_is_proposed_and_the_notes_say_so(tmp_path, broken):
    props, ctx = run(tmp_path, fail=broken)
    assert props == []
    assert any("could not be read" in n and "HTTP 403" in n for n in ctx.notes)


def test_a_company_without_an_industry_module_still_gets_its_statements(tmp_path):
    ctx = AgentContext("r", StageId.HISTORY, inp(industry=""), {})
    props = ReleaseAgent(fx.client(tmp_path, html=fx.release(KPI_TEXT))).propose(ctx)
    lines = {r["line_item"] for r in facts(props)}
    assert "revenue" in lines and not [ln for ln in lines if ln.startswith("doc.segments.")]
    assert any("No industry module" in n for n in ctx.notes)


def test_the_filed_10k_replaces_the_release_and_differences_are_flagged(tmp_path):
    props, _ctx = run(tmp_path)
    payload: dict[str, Any] = {}
    for p in props:
        payload = set_path(payload, p.target_path, p.proposed_value)
    # the 10-K arrives: revenue as released, net income 2 lower than the release said
    cf = fx.companyfacts()
    k = {"form": "10-K", "accn": "0000000001-26-000011", "filed": "2026-02-20"}
    cf["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(
        {"start": "2025-01-01", "end": "2025-12-31", "val": 1030e6, **k}
    )
    cf["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"].append(
        {"start": "2025-01-01", "end": "2025-12-31", "val": 123e6, **k}
    )
    ctx = AgentContext("r", StageId.HISTORY, inp(), payload)
    filed = HistoryAgent(fx.client(tmp_path / "later", cf)).propose(ctx)
    new = {(r["line_item"], r["period"]): r for r in facts(filed)}
    assert new[("revenue", "FY 2025-01-01..2025-12-31")]["value"] == 1030.0
    assert MARK not in new[("net_income", "FY 2025-01-01..2025-12-31")]["source"]
    (flag,) = [
        p.proposed_value
        for p in filed
        if p.target_path == "flags[]" and "earnings release" in p.proposed_value["title"]
    ]
    assert "1 filed figure(s) differ" in flag["title"] and "release 125.00, filed 123.00" in flag["title"]
    assert flag["severity"] == "medium"
    # the release then has nothing new to add
    for p in filed:
        payload = set_path(payload, p.target_path, p.proposed_value)
    after = ReleaseAgent(fx.client(tmp_path / "later", cf, html=fx.release(KPI_TEXT))).propose(
        AgentContext("r", StageId.HISTORY, inp(), payload)
    )
    assert not [r for r in facts(after) if MARK in r["source"]]
