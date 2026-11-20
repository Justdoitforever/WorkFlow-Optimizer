"""Stage 5 valuation engine: DCF maths, timing, bridge, comps, reverse DCF, sensitivities, checks."""

from __future__ import annotations

import copy
from datetime import date

import pytest

from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.engine import forecast as fc
from erw.engine import valuation as v
from erw.services import scorecard

BASE = {
    "label": "FY2025A",
    "fy_end": "2025-12-31",
    "periods": [f"FY{y}E" for y in range(2026, 2031)],
    "revenue": 1000.0,
    "gross_profit": 400.0,
    "operating_income": 150.0,
    "net_income": 110.0,
    "da": 30.0,
    "capex": 40.0,
    "cash": 200.0,
    "debt": 100.0,
    "equity": 600.0,
    "nwc": 100.0,
    "diluted_shares": 50.0,
    "other_net_assets": 400.0,
}
SOURCED = {
    k: {"value": val, "source": "test source"}
    for k, val in (
        ("risk_free", 0.04),
        ("erp", 0.05),
        ("beta", 1.2),
        ("terminal_beta", 1.0),
        ("cost_of_debt", 0.05),
        ("tax_rate", 0.21),
        ("terminal_growth", 0.03),
        ("exit_multiple", 12.0),
    )
}
INPUTS = {
    **SOURCED,
    "share_price": {"value": 40.0, "date": "2026-01-01", "source": "test"},
    "valuation_date": "2026-01-01",
    "mid_year": False,
}


def forecast() -> dict:
    return fc.recalc(
        {
            "assumptions": fc.default_cases(BASE, {}),
            "schedules": {"base": copy.deepcopy(BASE)},
            "case_weights": {"base": 0.5, "upside": 0.25, "downside": 0.25},
        }
    )


def flat_path(n: int = 5, fcf: float = 100.0) -> v.CasePath:
    periods = [f"Y{i}" for i in range(1, n + 1)]
    return v.CasePath(
        periods, [1000.0] * n, [150.0] * n, [30.0] * n, [fcf] * n, [110.0] * n, 1000.0, [0.2] * n
    )


def test_dcf_matches_hand_calculation_year_end():
    times = v.timing([None] * 5, date(2026, 1, 1), mid_year=False)
    d = v.dcf(flat_path(), 0.10, 0.10, 0.03, 12.0, "ev_ebit", times, mid_year=False)
    pv = sum(100 / 1.1**t for t in range(1, 6))
    tv = 100 * 1.03 / (0.10 - 0.03)
    assert d["pv_fcf"] == pytest.approx(pv)
    assert d["perpetuity"]["ev"] == pytest.approx(pv + tv / 1.1**5)
    assert d["exit"]["ev"] == pytest.approx(pv + 12 * 150 / 1.1**5)
    assert d["perpetuity"]["implied_exit_multiple"] == pytest.approx(tv / 150)


def test_mid_year_and_stub_timing():
    mid = v.timing([None] * 3, date(2026, 1, 1), mid_year=True)
    assert [t for _, t, _ in mid] == [0.5, 1.5, 2.5]
    # first fiscal year ends in about 6 months: half of its cash flow is still to come
    ends = v.year_ends(date(2025, 6, 30), 2)
    (frac, t, end), _ = v.timing(ends, date(2026, 1, 1), mid_year=True)
    assert frac == pytest.approx(0.495, abs=0.01)
    assert t == pytest.approx(end / 2)
    assert end < 0.5


def test_equity_bridge_and_per_share():
    inp = v.merge_inputs(
        {
            "bridge": {
                "cash": 200,
                "investments": 50,
                "debt": 100,
                "leases": 20,
                "minorities": 10,
                "other": 5,
                "diluted_shares": 50,
            }
        }
    )
    assert v.per_share(1000.0, inp) == pytest.approx((1000 + 200 + 50 - 100 - 20 - 10 + 5) / 50)


def test_comps_median_iqr_and_value():
    peers = [
        {"ticker": t, "multiple": "ev_ebit", "value": x}
        for t, x in (("A", 8), ("B", 10), ("C", 12), ("D", 14), ("E", 99))
    ]
    peers.append({"ticker": "F", "multiple": "pe", "value": 30})  # other multiple: ignored
    inp = v.merge_inputs(
        {"bridge": {"cash": 0, "debt": 0, "diluted_shares": 10}, "comps_multiple": "ev_ebit", "peers": peers}
    )
    c = v.comps(flat_path(), inp)
    assert c["n"] == 5 and c["median"] == 12 and c["p25"] == 10 and c["p75"] == 14
    assert c["per_share"]["median"] == pytest.approx(12 * 150 / 10)


def test_compute_payload_shapes_and_weighted_value():
    out = v.compute(forecast(), INPUTS)
    cases = {r["case"]: r for r in out["football_field"]}
    assert {"base", "upside", "downside", "probability-weighted", "current price"} <= set(cases)
    w = {"base": 0.5, "upside": 0.25, "downside": 0.25}
    expected = sum(cases[c]["blended"] * wt for c, wt in w.items())
    assert cases["probability-weighted"]["blended"] == pytest.approx(expected, abs=0.02)
    assert cases["upside"]["blended"] > cases["base"]["blended"] > cases["downside"]["blended"]
    for case in w:
        assert sum(m["weight"] for m in out["methods"] if m["case"] == case) == pytest.approx(1.0)
    assert out["wacc_build"]["share_price"]["value"] == 40.0
    assert out["wacc_build"]["wacc"] == pytest.approx(0.04 + 1.2 * 0.05, abs=0.01)


def test_reverse_dcf_solves_to_the_price():
    f = forecast()
    rd = v.compute(f, INPUTS)["reverse_dcf"]
    path = v.reproject(f, "base", growth_scale=rd["implied_growth_scale_vs_base"])
    value = v.base_value(v._with_path(f, "base", path), v.merge_inputs(INPUTS, BASE))
    assert value == pytest.approx(40.0, abs=0.05)
    assert list(rd["implied_growth_path"]) == BASE["periods"]


def test_reproject_at_identity_matches_forecast():
    f = forecast()
    same = v.reproject(f, "base", 1.0, 0.0)
    orig = v.case_paths(f)["base"]
    assert same is not None
    assert same.fcf == pytest.approx(orig.fcf) and same.revenue == pytest.approx(orig.revenue)


def test_sensitivities_move_the_right_way():
    s = v.compute(forecast(), INPUTS)["sensitivities"]
    rows = list(s["wacc_x_terminal_growth"]["grid"].values())
    assert rows[0]["g 3.0%"] > rows[-1]["g 3.0%"]  # higher WACC, lower value
    assert list(rows[2].values()) == sorted(rows[2].values())  # higher terminal growth, higher value
    ex = list(s["exit_multiple_x_wacc"]["grid"].values())
    col = list(ex[0])[2]
    assert ex[-1][col] > ex[0][col]  # higher exit multiple, higher value
    gm = list(s["growth_x_margin"]["grid"].values())
    assert list(gm[2].values()) == sorted(gm[2].values())  # higher margin, higher value


def test_checks_fail_then_override_with_reason():
    raw = {**INPUTS, "risk_free": {"value": 0.04, "source": "Default: placeholder"}}
    sourced = "Every discount-rate and terminal input has its own source"
    assert {c["name"]: c for c in v.compute(forecast(), raw)["checks"]}[sourced]["status"] == "fail"
    ok = v.compute(forecast(), {**raw, "check_overrides": {sourced: "placeholder for a class exercise"}})
    assert {c["name"]: c for c in ok["checks"]}[sourced]["status"] == "override"
    comps_only = v.compute(forecast(), {**INPUTS, "method_weights": {"dcf_perpetuity": 0.5, "comps": 0.5}})
    by = {c["name"]: c["status"] for c in comps_only["checks"]}
    assert by["Every weighted method is computable"] == "fail"  # comps weighted, no peers


def test_scorecard_reads_engine_output():
    f = forecast()
    out = v.compute(f, INPUTS)
    weighted = {r["case"]: r for r in out["football_field"]}["probability-weighted"]["blended"]
    rules = [
        {"metric": "expected_return", "op": ">=", "threshold": 0.15, "action": "own"},
        {"metric": "tv_share", "op": "<=", "threshold": 0.9, "action": "own"},
        {"metric": "reverse_dcf_growth", "op": "<=", "threshold": 0.4, "action": "own"},
        {"metric": "downside_return", "op": ">=", "threshold": -0.5, "action": "own"},
    ]
    res = scorecard.evaluate(rules, out, f)
    assert res[0].value == pytest.approx(weighted / 40 - 1, abs=1e-6)
    assert all(r.status in ("met", "not_met") for r in res)


def test_stage5_approval_requires_fresh_results():
    f = forecast()
    out = v.compute(f, INPUTS)
    spec = STAGES[StageId.VALUATION]
    assert not [i for i in spec.approval_issues(out, {"forecast": f}) if "out of date" in i]
    stale = copy.deepcopy(out)
    stale["inputs"]["beta"]["value"] = 2.0
    assert any("out of date" in i for i in spec.approval_issues(stale, {"forecast": f}))
    assert spec.approval_issues(out, {}) == ["no approved forecast (Stage 4) to value"] or any(
        "no approved forecast" in i for i in spec.approval_issues(out, {})
    )


def test_legacy_per_year_forecast_is_read():
    legacy = {
        "statements": {
            "base": {
                "FY28": {"revenue": 550.0, "ebit": 300.0, "da": 6.0, "fcf": 240.0, "tax": 51.0},
                "FY29": {"revenue": 600.0, "ebit": 330.0, "da": 7.0, "fcf": 260.0, "tax": 56.0},
            }
        },
        "assumptions": [{"driver": "Revenue growth", "case": "base", "values": {"FY28": 0.1, "FY29": 0.09}}],
    }
    p = v.case_paths(legacy)["base"]
    assert p.periods == ["FY28", "FY29"] and p.base_revenue == pytest.approx(500.0)
    out = v.compute(legacy, {**INPUTS, "bridge": {"diluted_shares": 10, "cash": 0, "debt": 0}})
    assert {r["case"] for r in out["football_field"]} >= {"base", "probability-weighted"}


def test_value_bridge_attributes_changes():
    f = forecast()
    prev = v.compute(f, INPUTS)
    cur_inputs = {**INPUTS, "beta": {"value": 1.4, "source": "new"}}
    out = v.compute(f, cur_inputs, previous={"forecast": f, "valuation": prev, "label": "v1"})
    steps = out["value_bridge"]
    total = steps[0]["value"] + sum(s.get("delta") or 0 for s in steps[1:-1])
    assert total == pytest.approx(steps[-1]["value"], abs=0.05)
    rate = next(s for s in steps if s["step"] == "Discount rate")
    assert rate["delta"] < 0  # higher beta lowers value


def test_stage4_discount_inputs_layer_under_stage5_overrides():
    f = forecast()
    f["discount_inputs"] = {
        "beta": {"value": 1.5, "source": "Stage 4 slider"},
        "erp": {"value": 0.06, "source": "Stage 4 slider"},
    }
    merged = v.merge_inputs(
        {
            "beta": {"value": 1.1, "source": "mine"},
            "erp": {"value": 0.04, "source": "x"},
            "override_keys": ["beta"],
        },
        BASE,
        f["discount_inputs"],
    )
    assert merged["beta"]["value"] == 1.1  # Stage 5 override wins
    assert merged["erp"]["value"] == 0.06  # not overridden: Stage 4 value flows through
    legacy = v.merge_inputs({"erp": {"value": 0.04, "source": "x"}}, BASE, f["discount_inputs"])
    assert legacy["erp"]["value"] == 0.04  # older payloads without override_keys keep their values


def test_stage4_change_makes_stage5_stale_unless_overridden():
    f = forecast()
    f["discount_inputs"] = {"beta": {"value": 1.2, "source": "Stage 4"}}
    out = v.compute(f, {**INPUTS, "override_keys": []})
    assert v.is_fresh(out, f)
    f2 = copy.deepcopy(f)
    f2["discount_inputs"]["beta"]["value"] = 1.6
    assert not v.is_fresh(out, f2)
    pinned = v.compute(f, {**INPUTS, "override_keys": ["beta"]})
    assert v.is_fresh(pinned, f2)


def test_size_premium_and_target_debt_weight():
    inp = v.merge_inputs(
        {
            **INPUTS,
            "size_premium": {"value": 0.02, "source": "s"},
            "target_debt_weight": {"value": 0.3, "source": "s"},
        },
        BASE,
    )
    r = v.wacc_rates(inp)
    assert r["cost_of_equity"] == pytest.approx(0.04 + 1.2 * 0.05 + 0.02)
    assert r["debt_weight"] == pytest.approx(0.3)
    assert r["wacc"] == pytest.approx(0.7 * r["cost_of_equity"] + 0.3 * 0.05 * (1 - 0.21))


# ------------------------------------------------------------------ inputs vs the forecast they value
def _check_named(out, prefix):
    return next(c for c in out["checks"] if c["name"].startswith(prefix))


def test_cost_of_debt_checked_against_forecast_interest_rate():
    f = forecast()
    rate = v.forecast_driver(f, "debt_rate")[0]
    near = v.compute(f, {**INPUTS, "cost_of_debt": {"value": rate + 0.01, "source": "s"}})
    assert _check_named(near, "Cost of debt within")["status"] == "pass"
    far = v.compute(f, {**INPUTS, "cost_of_debt": {"value": rate + 0.06, "source": "s"}})
    assert _check_named(far, "Cost of debt within")["status"] == "fail"


def test_terminal_growth_checked_against_final_year_growth():
    f = forecast()
    final = v.forecast_driver(f, "revenue_growth")[-1]
    ok = v.compute(f, {**INPUTS, "terminal_growth": {"value": final, "source": "s"}})
    assert _check_named(ok, "Terminal growth no higher")["status"] == "pass"
    hot = v.compute(f, {**INPUTS, "terminal_growth": {"value": final + 0.02, "source": "s"}})
    check = _check_named(hot, "Terminal growth no higher")
    assert check["status"] == "fail" and "final forecast year" in check["detail"]


def test_consistency_checks_skip_hand_built_forecasts():
    assert v.consistency_checks(INPUTS, {"assumptions": []}, {}) == []
