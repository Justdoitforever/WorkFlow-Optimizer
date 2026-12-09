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


def test_bank_and_saas_sliders_share_the_template_rows() -> None:
    """A company uses one industry template at most, so the bank and SaaS inputs share numbered rows: the
    sync callback's size does not grow with each template (tests/unit/perf/test_page_speed.py)."""
    from app.pages import stage4_forecast as page
    from erw.engine import discount as disc
    from erw.engine import forecast as fc

    assert not set(page.KEYS) & {s.key for s in disc.SPECS if s.group in ("bank", "saas")}
    crwd = _model("crwd")
    smap = page.slot_map(crwd)
    rows = {smap[k]: k for k in page.TPL_KEYS if k in smap}
    assert {"saas_growth", "saas_retention", "sm_pct"} <= set(rows)
    styles = page.row_styles(crwd)
    assert styles[page.KEYS.index(rows["sm_pct"])] == {}
    labels = page.slider_props(crwd, "base")["label"]
    # the build's growth slider names CrowdStrike's own driver (new-logo ARR)
    growth = labels[page.KEYS.index(rows["saas_growth"])]
    assert "New-logo ARR" in json.dumps(growth, default=str)
    # a value typed in the row lands on the driver it maps to
    moved = page.apply_input(crwd, "base", rows["sm_pct"], 50)
    assert moved is not None
    periods = crwd["schedules"]["base"]["periods"]
    assert fc._drivers_by_case(moved["assumptions"])["base"]["sm_pct"][periods[0]] == 0.5
    # a company with no template: every template row hidden
    general = json.loads(json.dumps(crwd))
    general["schedules"]["base"]["template"] = None
    hidden = page.row_styles(general)
    assert all(hidden[page.KEYS.index(k)] == {"display": "none"} for k in page.TPL_KEYS)


def test_a_bank_shows_its_own_drivers_in_the_template_rows() -> None:
    from app.pages import stage4_forecast as page
    from tests.unit.engine.test_bank_model import _model as bank_model

    jpm = bank_model("jpm_bank")
    smap = page.slot_map(jpm)
    shown = {smap[k] for k in page.TPL_KEYS if k in smap and page.row_styles(jpm)[page.KEYS.index(k)] == {}}
    assert shown and all(page.disc.SPEC[d].group == "bank" for d in shown)
