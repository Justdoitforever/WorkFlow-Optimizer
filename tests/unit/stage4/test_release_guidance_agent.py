"""Company guidance from the earnings release in Stage 4: the agent that proposes it
(erw.agents.release_agents.ReleaseGuidanceAgent) and the year it sets when no quarter is reported yet
(erw.engine.quarters). Synthetic filer, no network."""

from __future__ import annotations

from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.release_agents import ReleaseGuidanceAgent
from erw.domain.models import ClaimType, StageId, StageInput
from erw.engine import quarters as qt
from tests.unit.ingest import release_fixture as fx

FY_ENDS = ["2024-12-31", "2025-12-31"]


def q(end: str, start: str, value: float) -> dict[str, Any]:
    return {"line_item": "revenue", "period": f"3M {start}..{end}", "value": value, "unit": "USD",
            "scale": 1_000_000, "status": "approved", "source": "10-Q x; us-gaap:Revenues; u"}  # fmt: skip


def year(end: str, value: float) -> dict[str, Any]:
    return {"line_item": "revenue", "period": f"FY {end[:4]}-01-01..{end}", "value": value, "unit": "USD",
            "scale": 1_000_000, "status": "approved", "source": "10-K x; us-gaap:Revenues; u"}  # fmt: skip


HISTORY = [
    year("2024-12-31", 900.0),
    year("2025-12-31", 1030.0),
    q("2025-03-31", "2025-01-01", 240.0),
    q("2025-06-30", "2025-04-01", 250.0),
    q("2025-09-30", "2025-07-01", 260.0),
]
GUIDE = {"metric": "revenue", "basis": "", "period": "FY2026", "value": 1160.0, "low": 1150.0,
         "high": 1170.0, "unit": "usd_m", "report_date": "2026-01-28",
         "doc_title": "Earnings release filed 2026-01-28"}  # fmt: skip
BASE = {"periods": ["FY2026E", "FY2027E"], "revenue": 1030.0}


def test_a_guided_year_with_no_reported_quarter_is_the_guidance():
    block = qt.current_year_block(HISTORY, BASE, FY_ENDS, [GUIDE])
    assert block["guided"] and block["apply"] and block["quarters"] == {}
    assert "1,150" in block["reason"] and "Earnings release filed 2026-01-28" in block["reason"]
    got = {c: qt.estimate(block, [GUIDE], c)["total"] for c in ("base", "upside", "downside")}
    assert got == {"base": 1160.0, "upside": 1170.0, "downside": 1150.0}
    est = qt.estimate(block, [GUIDE], "base")
    assert (
        est["done"] == 0 and est["ytd"] == 0.0 and "no quarter of the year is reported yet" in est["method"]
    )
    # split like last year's quarters (Q4 FY2025 = 1,030 less the three reported)
    assert est["remaining"]["Q1 FY2026"] == pytest.approx(1160.0 * 240.0 / 1030.0, abs=0.01)
    assert sum(est["remaining"].values()) == pytest.approx(1160.0, abs=0.01)


def test_without_guidance_the_year_stays_with_the_annual_drivers():
    block = qt.current_year_block(HISTORY, BASE, FY_ENDS, [])
    assert not block["apply"] and "guided" not in block and "annual drivers" in block["reason"]
    assert qt.estimate(block, [], "base") is None
    # guidance for another year, or on another line, does not set this one
    other = [{**GUIDE, "period": "FY2027"}, {**GUIDE, "metric": "eps", "unit": "usd"}]
    assert not qt.current_year_block(HISTORY, BASE, FY_ENDS, other)["apply"]


def test_a_guided_block_gives_nothing_once_the_guidance_is_gone():
    block = qt.current_year_block(HISTORY, BASE, FY_ENDS, [GUIDE])
    assert qt.estimate(block, [], "base") is None  # the row was rejected: nothing is guessed in its place
    assert qt.estimate({**block, "apply": False}, [GUIDE], "base") is None  # switched off by the analyst


# ------------------------------------------------------------------ the agent
def ctx(payload: dict[str, Any] | None = None) -> AgentContext:
    inp = StageInput(
        inherited={
            "brief": {"company": {"ticker": "ACME", "cik": fx.CIK, "name": "Acme Corp"}},
            "business": {"industry_pack_id": "software_saas"},
            "history": {"facts": HISTORY},
        }
    )
    return AgentContext("r", StageId.FORECAST, inp, payload or {})


def test_the_agent_proposes_the_releases_guidance_with_range_basis_and_period(tmp_path):
    c = ctx()
    props = ReleaseGuidanceAgent(fx.client(tmp_path)).propose(c)
    rows = {(p.proposed_value["metric"], p.proposed_value["basis"], p.proposed_value["period"]): p
            for p in props if p.target_path == "guidance_track[]"}  # fmt: skip
    rev = rows[("revenue", "", "FY2026")]
    assert (rev.proposed_value["low"], rev.proposed_value["high"], rev.proposed_value["unit"]) == (
        1150.0,
        1170.0,
        "usd_m",
    )
    assert rev.proposed_value["report_date"] == "2026-01-28" and rev.claim_type == ClaimType.GUIDANCE
    assert rev.evidence and "0000000001-26-000003" in rev.evidence[0].ref
    assert ("eps", "non_gaap", "FY2026") in rows and ("operating_margin", "gaap", "Q1 FY2026") in rows
    assert any("Free cash flow" in n and "not read" in n for n in c.notes)


def test_with_a_base_year_it_also_proposes_the_guided_year(tmp_path):
    c = ctx({"schedules": {"base": BASE}})
    props = ReleaseGuidanceAgent(fx.client(tmp_path)).propose(c)
    (block,) = [p for p in props if p.target_path == "schedules.current_year"]
    assert block.proposed_value["guided"] and block.proposed_value["fy"] == "FY2026"
    assert "company guidance 1,150-1,170" in block.rationale and "the midpoint" in block.rationale


def test_guidance_already_accepted_is_not_proposed_again(tmp_path):
    first = ReleaseGuidanceAgent(fx.client(tmp_path)).propose(ctx())
    tracked = [p.proposed_value for p in first if p.target_path == "guidance_track[]"]
    again = ReleaseGuidanceAgent(fx.client(tmp_path)).propose(ctx({"guidance_track": tracked}))
    assert not [p for p in again if p.target_path == "guidance_track[]"]


@pytest.mark.parametrize("broken", ["companyfacts/", "submissions/", "ex991.htm"])
def test_when_edgar_cannot_be_read_no_guidance_is_proposed(tmp_path, broken):
    c = ctx()
    assert ReleaseGuidanceAgent(fx.client(tmp_path, fail=broken)).propose(c) == []
    assert any("could not be read" in n for n in c.notes)


def test_a_release_without_guidance_says_so(tmp_path):
    c = ctx()
    html = fx.release(guidance="")
    assert ReleaseGuidanceAgent(fx.client(tmp_path, html=html)).propose(c) == []
    assert any("gives no guidance" in n for n in c.notes)


def test_last_years_block_does_not_stop_the_guided_year(tmp_path):
    # an earnings update: the accepted base year and its year-in-progress block are still last year's
    # (FY2025, three quarters reported) while Stage 3 now holds FY2025. The agent proposes FY2026's
    # guided year instead of leaving FY2025's block to be applied to FY2026 (ADBE rehearsal)
    old_base = {"periods": ["FY2025E", "FY2026E"], "revenue": 900.0}
    old = {"fy": "FY2025", "period": "FY2025E", "apply": True,
           "quarters": {"Q1 FY2025": 240.0, "Q2 FY2025": 250.0, "Q3 FY2025": 260.0}}  # fmt: skip
    c = ctx({"schedules": {"base": old_base, "current_year": old}})
    props = ReleaseGuidanceAgent(fx.client(tmp_path)).propose(c)
    (block,) = [p for p in props if p.target_path == "schedules.current_year"]
    assert block.proposed_value["fy"] == "FY2026" and block.proposed_value["guided"]
    # a block for the year the model forecasts now is still the analyst's: nothing is proposed over it
    live = {"fy": "FY2026", "period": "FY2026E", "apply": False, "guided": True, "quarters": {}}
    c = ctx({"schedules": {"base": BASE, "current_year": live}})
    props = ReleaseGuidanceAgent(fx.client(tmp_path)).propose(c)
    assert not [p for p in props if p.target_path == "schedules.current_year"]
