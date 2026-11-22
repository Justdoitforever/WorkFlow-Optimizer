"""'What this stage builds on': readable inherited inputs and per-stage overrides."""

from __future__ import annotations

import json

from app.components import inherited_view as iv
from erw.domain.models import StageId, StageInput
from tests.fixtures_payloads import VALID

INHERITED = {s.key: VALID[s] for s in StageId}


def test_every_upstream_stage_has_a_readable_summary():
    for key, payload in INHERITED.items():
        rows = iv.summary_rows(key, payload)
        assert rows and all(isinstance(label, str) and isinstance(value, str) for label, value in rows)
    brief = dict(iv.summary_rows("brief", VALID[StageId.BRIEF]))
    assert "COST" in brief["Company"]
    assert "approved of" in dict(iv.summary_rows("history", VALID[StageId.HISTORY]))["Facts"]


def test_valuation_and_view_show_money():
    val = {
        "football_field": [
            {"case": "base", "blended": 168.5},
            {"case": "probability-weighted", "blended": 164.3},
        ],
        "wacc_build": {"wacc": 0.1223},
        "methods": [{"method": "dcf"}],
    }
    rows = dict(iv.summary_rows("valuation", val))
    assert (
        rows["Weighted value"] == "$164.30"
        and "base $168.50" in rows["Value per case"]
        and rows["WACC"] == "12%"
    )
    assert dict(iv.summary_rows("view", {"price_target": 164.0}))["Price target / value"] == "$164.00"


def test_field_options_cover_upstream_fields():
    opts = iv.field_options({"brief": VALID[StageId.BRIEF]})
    values = [o["value"] for o in opts]
    assert "brief.horizon" in values and all(v.startswith("brief.") for v in values)


def test_override_replaces_one_field_keeps_the_rest_and_the_reason():
    inherited = {"brief": VALID[StageId.BRIEF]}
    ov = iv.apply_override("{}", inherited, "brief.horizon", "18 months", "Longer view for this valuation")
    assert ov["brief"]["horizon"] == "18 months"
    assert ov["brief"]["question"] == VALID[StageId.BRIEF]["question"]  # rest of the payload kept
    assert ov["brief"][iv.REASONS]["horizon"] == "Longer view for this valuation"
    eff = StageInput(inherited=inherited, overrides=ov).effective()
    assert (
        eff["brief"]["horizon"] == "18 months" and eff["brief"]["company"] == VALID[StageId.BRIEF]["company"]
    )
    rows = iv.override_rows(ov, inherited)
    assert [(k, f) for k, f, *_ in rows] == [("brief", "horizon")]


def test_override_values_parse_json_and_stack():
    inherited = {"forecast": {"case_weights": {"base": 0.5}, "assumptions": []}}
    ov = iv.apply_override("{}", inherited, "forecast.case_weights", '{"base": 1.0}', "single case")
    ov = iv.apply_override(json.dumps(ov), inherited, "forecast.assumptions", "[1, 2]", "test")
    assert ov["forecast"]["case_weights"] == {"base": 1.0} and ov["forecast"]["assumptions"] == [1, 2]
    assert len(iv.override_rows(ov, inherited)) == 2
    assert iv.load("{bad") == {}


def test_panel_moves_inherited_inputs_into_the_bottom_section(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.components.stage_panel import panel, pid
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    ids, texts = [], []

    def walk(c):
        if getattr(c, "id", None) is not None:
            ids.append(c.id)
        kids = getattr(c, "children", None)
        for k in kids if isinstance(kids, list | tuple) else [kids]:
            if isinstance(k, str):
                texts.append(k)
            elif hasattr(k, "to_plotly_json"):
                walk(k)

    walk(panel(StageId.FORECAST))
    assert "What this stage builds on" in texts and "Inherited inputs" not in texts
    for kind in ("inherited", "overrides", "inh-cards", "ovr-field", "ovr-apply", "ovr-list"):
        assert pid(kind, StageId.FORECAST) in ids
    assert texts.index("What this stage builds on") < texts.index("Approve stage")  # the next-step bar
    app = create_app()
    assert app.layout() is not None
    assert any("inh-cards" in k for k in app.callback_map)
    _factory.cache_clear()
