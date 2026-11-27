"""The Stage 4 page for a bank shows what the bank template uses and nothing it ignores: the bank's own
driver tree (yields and funding costs) instead of segment revenue builds, and no minimum-cash / interest
basis settings (a bank has no revolver). Other companies keep both."""

from __future__ import annotations

import json
from typing import Any

from erw.agents.base import AgentContext
from erw.agents.stage4_drivers import DriverTreeAgent
from erw.domain.models import StageId, StageInput
from erw.engine import forecast as fc
from erw.engine.history import base_rates, base_year, history_table
from tests.unit.engine.bank_fixture import bank_facts, companyfacts
from tests.unit.engine.test_bank_model import _model


def _text(component: Any) -> str:
    return json.dumps(component.to_plotly_json(), default=lambda o: o.to_plotly_json())


def _general() -> dict[str, Any]:
    t = history_table(bank_facts(companyfacts("usb_bank")))
    base, rates = base_year(t), base_rates(t)
    assert base is not None
    return fc.recalc(
        {"schedules": {"base": base, "base_rates": rates}, "assumptions": fc.default_cases(base, rates)}
    )


def test_a_bank_gets_its_own_driver_tree_and_no_segment_builds() -> None:
    from app.components import bank_tree, driver_tree

    usb = _model("usb_bank")
    view = bank_tree.view(usb, "base")
    assert view is not None
    text = _text(view)
    for line in (
        "Interest income",
        "Yield on loans",
        "Cost of interest-bearing deposits",
        "Net interest margin",
    ):
        assert line in text, line
    assert "Loans are modelled as one book" in text  # what the filing does not give is said
    body = driver_tree.render(usb, "base")
    assert any(getattr(x, "className", "") == "erw-bank-tree" for x in body)
    assert bank_tree.view(_general(), "base") is None


def test_cash_settings_are_hidden_for_a_bank_only() -> None:
    from app.pages.stage4_forecast import P, bank_settings

    bank = dict(bank_settings(_model("usb_bank")))
    assert bank[f"{P}-mincash-setting"]["style"] == {"display": "none"}
    assert bank[f"{P}-basis-setting"]["style"] == {"display": "none"}
    assert bank[f"{P}-bank-settings-note"]["style"] == {}
    general = dict(bank_settings(_general()))
    assert general[f"{P}-mincash-setting"]["style"] == {}
    assert general[f"{P}-bank-settings-note"]["style"] == {"display": "none"}


def test_the_driver_tree_agent_proposes_no_segment_trees_for_a_bank() -> None:
    facts = bank_facts(companyfacts("usb_bank"))
    inp = StageInput(
        inherited={
            "brief": {"company": {"ticker": ""}},
            "business": {"industry_pack_id": "banks"},
            "history": {"facts": facts, "lines": []},
        }
    )
    ctx = AgentContext(run_id="r", stage=StageId.FORECAST, input=inp)
    assert DriverTreeAgent().propose(ctx) == []
    assert any("bank forecast template is the Stage 2 bank driver tree" in n for n in ctx.notes)
