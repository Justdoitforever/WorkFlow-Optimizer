"""The Stage 4 page for the SaaS template: the statements show the mix, S&M / G&A and deferred revenue, and
the Schedules tab shows the revenue build, billings, FCF less SBC, dilution and what is not reported."""

from __future__ import annotations

import json
from typing import Any

from erw.agents.base import AgentContext
from erw.agents.stage4_drivers import DriverTreeAgent
from erw.domain.models import StageId, StageInput
from tests.unit.engine.saas_fixture import saas_facts
from tests.unit.engine.test_saas_model import NAMES, _model


def _text(component: Any) -> str:
    return json.dumps(component.to_plotly_json(), default=lambda o: o.to_plotly_json())


def test_statements_show_the_saas_lines_and_the_schedules_the_build() -> None:
    from app.pages.stage4_forecast import render

    out = _model("crwd")
    panes, _strip, note = render(out, "base")
    inc, bs, cf, sched = (_text(p) for p in panes[:4])
    for line in (
        "Subscription",
        "Professional services",
        "Sales and marketing",
        "General and administrative",
    ):
        assert line in inc, line
    assert "Selling, general and administrative" not in inc  # S&M and G&A replace the total
    assert "Deferred revenue, current" in bs
    assert "Increase / (decrease) in deferred revenue" in cf and "capitalised software" in cf
    for block in (
        "ARR bridge",
        "Beginning ARR",
        "Expansion, net of churn",
        "Billings (calculated)",
        "FCF less SBC",
        "Rule of 40",
        "Issued for SBC",
        "Magic number",
        "Not reported, so not modelled or estimated",
        "Gross revenue retention (",
    ):
        assert block in sched, block
    assert "SaaS template" in _text(note)


def test_a_company_without_arr_shows_no_arr_bridge() -> None:
    from app.pages.stage4_forecast import render

    sched = _text(render(_model("crm"), "base")[0][3])
    assert "ARR bridge" not in sched and "Beginning ARR" not in sched
    assert "Current RPO (next 12 months)" in sched
    assert "ARR (" in sched  # listed as not reported, with the reason


def test_the_driver_tree_agent_proposes_no_segment_trees_for_a_saas_build() -> None:
    inp = StageInput(
        inherited={
            "brief": {"company": {"ticker": "", "name": NAMES["crwd"]}},
            "business": {"industry_pack_id": "software_saas"},
            "history": {"facts": saas_facts("crwd"), "lines": []},
        }
    )
    ctx = AgentContext(run_id="r", stage=StageId.FORECAST, input=inp)
    assert DriverTreeAgent().propose(ctx) == []
    assert any("SaaS: no segment revenue trees" in n and "ARR bridge" in n for n in ctx.notes)
