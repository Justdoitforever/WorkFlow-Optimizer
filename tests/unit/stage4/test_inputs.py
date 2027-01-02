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
    assert disc.sync("capex_pct", 4.5, 5.25, "box") == (5.25, 5.25)
    assert disc.sync("capex_pct", 4.5, 99, "box") == (30.0, 30.0)  # clamped to the 0-30% range
    assert disc.sync("tax_rate", 21, 90, "slider") == (21.0, 21.0)
    assert disc.from_display("da_pct", "abc") is None and disc.from_display("da_pct", "") is None


def test_display_scale():
    assert disc.to_display("debt_rate", 0.055) == 5.5 and disc.from_display("debt_rate", 5.5) == 0.055
    assert set(disc.marks("capex_pct")) == {0, 15, 30}


def test_stage4_has_operating_inputs_only():
    """Discount rate, capital structure and terminal value are Stage 5's inputs."""
    assert not set(disc.DISCOUNT_KEYS) & set(disc.SPEC)
    assert {"tax_rate", "debt_rate", "growth_final", "weight_base"} <= set(disc.SPEC)
    assert set(disc.GROUPS) == {
        "revenue",
        "margins",
        "reinvestment",
        "tax_capital",
        "financing",
        "bank",  # the bank forecast template's drivers (shown for banks only)
        "saas",  # the SaaS forecast template's drivers (shown for SaaS companies only)
        "retail",  # the retail forecast template's drivers (shown for retailers on it only)
        "weights",
    }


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


def test_discount_keys_are_not_written_at_stage4(payload):
    out = disc.write(payload, "base", "terminal_growth", 0.12)
    assert "discount_inputs" not in out or not out["discount_inputs"]
    # a legacy forecast carrying a bad terminal growth no longer fails Stage 4 (Stage 5 checks it)
    legacy = recalc({**payload, "discount_inputs": {"terminal_growth": {"value": 0.2}}})
    assert not any("terminal growth" in i for i in STAGES[StageId.FORECAST].approval_issues(legacy))


# ------------------------------------------------------------------ payload round trip + recompute
def test_driver_slider_sets_every_year_and_recomputes(payload):
    periods = payload["schedules"]["base"]["periods"]
    out = recalc(disc.write(payload, "base", "capex_pct", 0.05))
    capex = next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == "capex_pct")
    assert set(capex["values"].values()) == {0.05}
    st = out["statements"]["base"]
    assert -st["cash_flow"]["capex"][1] == pytest.approx(
        st["income_statement"]["revenue"][1] * 0.05, abs=0.01
    )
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


def test_case_weights(payload):
    out = disc.write(payload, "base", "weight_base", 0.6)
    assert out["case_weights"] == {"base": 0.6, "upside": 0.25, "downside": 0.25}
    assert any("Case weights" in w for w in disc.warnings(out))


def test_available_inputs_follow_the_model(payload):
    keys = disc.available(payload)
    assert {"gross_margin", "opex_pct", "growth_y1", "debt_rate"} <= keys and "ebit_margin" not in keys
    assert "risk_free" not in keys
    assert disc.available({}) == {"weight_base", "weight_upside", "weight_downside"}  # no model yet


# ------------------------------------------------------------------ page helpers
def test_page_values_and_apply(payload):
    sl, bx, hints = page.input_values(payload, "base")
    assert sl == bx and len(sl) == len(page.KEYS)
    assert "risk_free" not in page.KEYS
    assert hints[page.KEYS.index("gross_margin")].startswith("History")
    changed = page.apply_input(payload, "base", "debt_rate", 5.5)
    debt = next(a for a in changed["assumptions"] if a["case"] == "base" and a["driver"] == "debt_rate")
    assert set(debt["values"].values()) == {0.055}
    assert page.apply_input(payload, "base", "debt_rate", None) is None
    styles = page.row_styles(payload)
    assert styles[page.KEYS.index("ebit_margin")] == {"display": "none"}
    text = json.dumps([c.to_plotly_json() for c in page.readout(payload)], default=str)
    assert "Stage 5" in text and "terminal growth" in text


def test_stage4_readout_matches_stage5_wacc():
    """Older forecasts' discount_inputs: the shared reader and Stage 5's layering give the same rates."""
    from erw.engine import valuation as val

    p = {
        "discount_inputs": {  # a legacy forecast that still carries Stage 4 discount inputs
            "beta": {"value": 1.5},
            "size_premium": {"value": 0.01},
            "tax_rate": {"value": 0.25},
            "target_debt_weight": {"value": 0.2},
            "risk_free": {"value": 0.042},
            "terminal_beta": {"value": 1.1},
        }
    }
    mine = disc.rates(disc.discount_inputs(p))
    theirs = val.wacc_rates(val.merge_inputs({}, None, p["discount_inputs"]))
    for k in ("cost_of_equity", "after_tax_cost_of_debt", "debt_weight", "wacc", "terminal_wacc"):
        assert mine[k] == pytest.approx(theirs[k]), k
