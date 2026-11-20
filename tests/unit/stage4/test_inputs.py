"""Stage 4 adjustable inputs: slider <-> box sync, CAPM / WACC maths, payload round trip, recompute."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.pages import stage4_forecast as page
from erw.agents.stage3_history import _fact_row
from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.engine import discount as disc
from erw.engine.forecast import default_cases, recalc
from erw.engine.history import base_rates, base_year, history_table
from erw.ingest.xbrl import extract

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "companyfacts_nvda.json"


@pytest.fixture(scope="module")
def payload() -> dict:
    facts = [_fact_row(f) for f in extract(json.loads(FIX.read_text(encoding="utf-8")))]
    t = history_table(facts)
    base, rates = base_year(t), base_rates(t)
    return recalc(
        {"schedules": {"base": base, "base_rates": rates}, "assumptions": default_cases(base, rates)}
    )


# ------------------------------------------------------------------ slider <-> box
def test_sync_box_wins_and_clamps():
    assert disc.sync("risk_free", 4.5, 5.25, "box") == (5.25, 5.25)
    assert disc.sync("risk_free", 4.5, 99, "box") == (10.0, 10.0)  # clamped to the 0-10% range
    assert disc.sync("beta", 1.3, 9, "slider") == (1.3, 1.3)
    assert disc.from_display("erp", "abc") is None and disc.from_display("erp", "") is None


def test_display_scale():
    assert disc.to_display("erp", 0.055) == 5.5 and disc.from_display("erp", 5.5) == 0.055
    assert disc.to_display("beta", 1.15) == 1.15 and disc.to_display("exit_multiple", 14.0) == 14.0
    assert set(disc.marks("beta")) == {0.3, 1.65, 3.0}


# ------------------------------------------------------------------ CAPM / WACC
def test_capm_and_wacc_maths():
    inp = disc.discount_inputs({})
    for k, v in {
        "risk_free": 0.04,
        "beta": 1.5,
        "erp": 0.05,
        "size_premium": 0.01,
        "cost_of_debt": 0.06,
        "tax_rate": 0.25,
        "target_debt_weight": 0.2,
        "terminal_beta": 1.0,
    }.items():
        inp[k] = {"value": v}
    r = disc.rates(inp)
    assert r["cost_of_equity"] == pytest.approx(0.04 + 1.5 * 0.05 + 0.01)  # 12.5%
    assert r["after_tax_cost_of_debt"] == pytest.approx(0.045)
    assert r["wacc"] == pytest.approx(0.8 * 0.125 + 0.2 * 0.045)  # 10.9%
    assert r["terminal_wacc"] == pytest.approx(0.8 * (0.04 + 0.05 + 0.01) + 0.2 * 0.045)


def test_market_weight_used_when_no_target():
    r = disc.rates(disc.discount_inputs({}), market_debt_weight=0.1)
    assert r["debt_weight"] == 0.1
    assert disc.rates(disc.discount_inputs({}))["debt_weight"] == 0.0


def test_terminal_growth_guard(payload):
    bad = disc.write(payload, "base", "terminal_growth", 0.12)
    assert any("Terminal growth" in w for w in disc.warnings(bad))
    issues = STAGES[StageId.FORECAST].approval_issues(recalc(bad))
    assert any("terminal growth" in i for i in issues)
    ok = disc.write(payload, "base", "terminal_growth", 0.025)
    assert not any("terminal growth" in i for i in STAGES[StageId.FORECAST].approval_issues(recalc(ok)))


# ------------------------------------------------------------------ payload round trip + recompute
def test_driver_slider_sets_every_year_and_recomputes(payload):
    periods = payload["schedules"]["base"]["periods"]
    out = recalc(disc.write(payload, "base", "capex_pct", 0.05))
    capex = next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == "capex_pct")
    assert set(capex["values"].values()) == {0.05}
    st = out["statements"]["base"]
    assert st["cash_flow"]["capex"][1] == pytest.approx(st["income_statement"]["revenue"][1] * 0.05, abs=0.01)
    assert disc.read(out, "base")["capex_pct"] == 0.05
    upside = next(a for a in out["assumptions"] if a["case"] == "upside" and a["driver"] == "capex_pct")
    assert set(upside["values"].values()) != {0.05}  # other cases untouched
    assert len(capex["values"]) == len(periods)


def test_growth_path_fades_linearly(payload):
    out = disc.write(disc.write(payload, "base", "growth_y1", 0.40), "base", "growth_final", 0.04)
    g = next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == "revenue_growth")
    vals = list(g["values"].values())
    assert vals[0] == 0.40 and vals[-1] == 0.04
    assert vals == sorted(vals, reverse=True)
    assert disc.read(out, "base")["growth_y1"] == 0.40


def test_discount_inputs_use_stage5_shape(payload):
    out = disc.write(payload, "base", "tax_shield", 0.25)
    out = disc.write(out, "base", "beta", 1.4)
    di = out["discount_inputs"]
    assert di["tax_rate"]["value"] == 0.25 and di["beta"]["value"] == 1.4  # Stage 5 key names
    assert di["beta"]["source"] == disc.ANALYST_SOURCE and di["beta"]["claim_type"] == "analyst_assumption"
    assert disc.read(out, "base")["tax_shield"] == 0.25
    cleared = disc.write(out, "base", "target_debt_weight", None)
    assert cleared["discount_inputs"]["target_debt_weight"]["value"] is None


def test_case_weights(payload):
    out = disc.write(payload, "base", "weight_base", 0.6)
    assert out["case_weights"] == {"base": 0.6, "upside": 0.25, "downside": 0.25}
    assert any("Case weights" in w for w in disc.warnings(out))


def test_available_inputs_follow_the_model(payload):
    keys = disc.available(payload)
    assert {"gross_margin", "opex_pct", "growth_y1", "risk_free"} <= keys and "ebit_margin" not in keys
    assert "growth_y1" not in disc.available({})  # no model yet: discount inputs only


# ------------------------------------------------------------------ page helpers
def test_page_values_and_apply(payload):
    sl, bx, hints = page.input_values(payload, "base")
    assert sl == bx and len(sl) == len(page.KEYS)
    i = page.KEYS.index("risk_free")
    assert sl[i] == 4.5 and "Treasury" in hints[i]
    assert hints[page.KEYS.index("gross_margin")].startswith("History")
    changed = page.apply_input(payload, "base", "erp", 5.5)
    assert changed["discount_inputs"]["erp"]["value"] == 0.055
    assert page.apply_input(payload, "base", "erp", None) is None
    styles = page.row_styles(payload)
    assert styles[page.KEYS.index("ebit_margin")] == {"display": "none"}
    text = json.dumps([c.to_plotly_json() for c in page.readout(payload)], default=str)
    assert "Cost of equity" in text and "WACC" in text


def test_stage4_readout_matches_stage5_wacc():
    """Stage 5 layers Stage 4's discount_inputs under its own; both must give the same rates."""
    from erw.engine import valuation as val

    p = {}
    for key, value in (
        ("beta", 1.5),
        ("size_premium", 0.01),
        ("tax_shield", 0.25),
        ("target_debt_weight", 0.2),
        ("risk_free", 0.042),
        ("terminal_beta", 1.1),
    ):
        p = disc.write(p, "base", key, value)
    mine = disc.rates(disc.discount_inputs(p))
    theirs = val.wacc_rates(val.merge_inputs({}, None, p["discount_inputs"]))
    for k in ("cost_of_equity", "after_tax_cost_of_debt", "debt_weight", "wacc", "terminal_wacc"):
        assert mine[k] == pytest.approx(theirs[k]), k
