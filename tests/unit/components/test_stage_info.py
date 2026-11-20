"""Stage header pills: one Inputs and one Approval rule pill per stage, text only inside a popover."""

from __future__ import annotations

import json

import dash_bootstrap_components as dbc

from app.components.stage_info import info_pills, pill_id
from erw.domain.models import StageId
from erw.domain.stages import STAGES


def test_every_stage_gets_two_click_popovers_with_its_text():
    seen = set()
    for stage, spec in STAGES.items():
        pills = info_pills(spec)
        pops = [c for c in pills.children if isinstance(c, dbc.Popover)]
        assert [p.target for p in pops] == [pill_id(stage, "inputs"), pill_id(stage, "rule")]
        assert all(p.trigger == "legacy" for p in pops)  # click to open, click anywhere to close
        text = json.dumps(pills.to_plotly_json(), default=str)
        assert spec.fields_in in text and spec.approval_rule in text
        seen.update(p.target for p in pops)
    assert len(seen) == 2 * len(StageId)  # ids unique across stages


def test_pill_text_is_hidden_until_clicked():
    pills = info_pills(STAGES[StageId.BRIEF])
    buttons = [c for c in pills.children if not isinstance(c, dbc.Popover)]
    labels = json.dumps([b.to_plotly_json() for b in buttons], default=str)
    assert "Inputs" in labels and "Approval rule" in labels
    assert STAGES[StageId.BRIEF].approval_rule not in labels  # the rule text lives only in the popover


def _text_outside_popovers(node) -> str:
    """All strings in a layout tree, skipping anything inside a dbc.Popover."""
    if isinstance(node, dbc.Popover):
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, (list, tuple)):
        return " ".join(_text_outside_popovers(c) for c in node)
    children = getattr(node, "children", None)
    return _text_outside_popovers(children) if children is not None else ""


def test_stage_headers_show_only_pill_labels_on_every_stage():
    """The real stage panel (all six stages): Inputs / Approval rule text appears only inside popovers."""
    from app.components.stage_panel import panel

    for stage, spec in STAGES.items():
        layout = panel(stage)
        visible = _text_outside_popovers(layout)
        assert "Inputs" in visible and "Approval rule" in visible
        assert spec.approval_rule not in visible, stage
        assert spec.fields_in not in visible, stage
        assert spec.approval_rule in json.dumps(layout.to_plotly_json(), default=str)
