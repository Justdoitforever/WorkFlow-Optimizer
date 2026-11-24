"""Decision scorecard maths and the Stage 6 key-question rules."""

from __future__ import annotations

import copy

import pytest

from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.services import scorecard as sc
from tests.fixtures_payloads import VALID

# Shapes as written by the Stage 5 output of the NVDA demo run (rounded)
VALUATION = {
    "wacc_build": {"share_price": {"value": 159.2, "source": "after-hours"}},
    "football_field": [
        {"case": "base", "low": 153.5, "high": 190.9, "blended": 168.5},
        {"case": "upside", "low": 213.4, "high": 267.4, "blended": 235.0},
        {"case": "downside", "low": 78.4, "high": 95.9, "blended": 85.4},
        {"case": "probability-weighted", "blended": 164.3},
        {"case": "current price", "blended": 159.2},
    ],
    "reverse_dcf": {"price": 159.2, "implied_growth_path": {"FY28": 0.325, "FY29": 0.162}},
    "checks": [
        {"name": "Terminal value share of EV below 75%", "status": "pass", "detail": "Base perpetuity: 68%"}
    ],
}


def test_metrics_from_stage5_shapes():
    m = {k: v.compute(VALUATION, {}) for k, v in sc.METRICS.items()}
    assert m["expected_return"] == pytest.approx(164.3 / 159.2 - 1)
    assert m["base_return"] == pytest.approx(168.5 / 159.2 - 1)
    assert m["downside_return"] == pytest.approx(85.4 / 159.2 - 1)
    assert m["upside_return"] == pytest.approx(235.0 / 159.2 - 1)
    assert m["reverse_dcf_growth"] == pytest.approx(0.325)
    assert m["tv_share"] == pytest.approx(0.68)


def test_case_returns_use_the_price_targets_cases_when_stage5_has_them():
    """Dress rehearsal 2 (ADBE): the Avoid rule read the DCF downside ($340.94, +52%) while the report's
    bear case was the 7.5x multiple ($224.55, +0%). With a multiple-based target, the case rules are
    measured on its bull and bear cases; without one, on the DCF cases as before."""
    pt = {
        "target": 170.0,
        "probability_weighted": 165.0,
        "cases": {"base": {"target": 170.0}, "upside": {"target": 200.0}, "downside": {"target": 120.0}},
    }
    val = {**VALUATION, "price_target": pt}
    m = {k: v.compute(val, {}) for k, v in sc.METRICS.items()}
    assert m["downside_return"] == pytest.approx(120.0 / 159.2 - 1)
    assert m["upside_return"] == pytest.approx(200.0 / 159.2 - 1)
    assert m["base_return"] == pytest.approx(170.0 / 159.2 - 1)
    assert sc.target_weighted_value(val, {}) == pytest.approx(165.0)
    assert sc.target_case_value(VALUATION, "downside") == pytest.approx(85.4)  # no target: the DCF case
    assert sc.target_weighted_value(VALUATION, {}) == pytest.approx(164.3)


def test_weighted_value_falls_back_to_methods_and_case_weights():
    valuation = {
        "wacc_build": {"share_price": 100.0},
        "methods": [
            {"method": "dcf", "case": "base", "value_per_share": 120, "weight": 0.5},
            {"method": "comps", "case": "base", "value_per_share": 100, "weight": 0.5},
            {"method": "dcf", "case": "downside", "value_per_share": 60, "weight": 1.0},
        ],
    }
    forecast = {"case_weights": {"base": 0.75, "downside": 0.25}}
    assert sc.case_value(valuation, "base") == pytest.approx(110)
    assert sc.weighted_value(valuation, forecast) == pytest.approx(0.75 * 110 + 0.25 * 60)
    assert sc.METRICS["expected_return"].compute(valuation, forecast) == pytest.approx(0.975 - 1)


def test_nvda_demo_scores_below_a_15pct_hurdle():
    rules = [
        {"metric": "expected_return", "op": ">=", "threshold": 0.15, "action": "own"},
        {"metric": "downside_return", "op": ">=", "threshold": -0.5, "action": "own"},
        {"metric": "reverse_dcf_growth", "op": ">", "threshold": 0.40, "action": "avoid"},
    ]
    res = sc.evaluate(rules, VALUATION)
    assert [r.status for r in res] == ["not_met", "met", "not_met"]
    assert res[0].value == pytest.approx(0.0320, abs=1e-3)
    assert sc.triggered(res) == []  # "own" needs both of its rules
    assert sc.summary(res).startswith("No action triggered")


def test_missing_data_and_incomplete_rules():
    res = sc.evaluate(
        [
            {"metric": "expected_return", "op": ">=", "threshold": 0.1, "action": "own"},
            {"metric": "", "op": ">=", "threshold": None, "action": "own", "label": "half-written"},
        ],
        {},
    )
    assert [r.status for r in res] == ["not_computable", "incomplete"]
    single = sc.evaluate([{"metric": "tv_share", "op": "<", "threshold": 0.8, "action": "own"}], VALUATION)
    assert sc.triggered(single) == ["own"]


def test_stage6_needs_an_evidenced_answer_for_every_brief_key_question():
    spec = STAGES[StageId.VIEW]
    inherited = {"brief": VALID[StageId.BRIEF]}
    view = copy.deepcopy(VALID[StageId.VIEW])
    assert spec.approval_issues(view, inherited) == []
    view["key_question_answers"] = view["key_question_answers"][:1]
    issues = spec.approval_issues(view, inherited)
    assert any(i.startswith("key question not answered: 'What does the price imply?'") for i in issues)
    assert spec.approval_issues(view) == []  # without the brief only the payload rule runs
    view = copy.deepcopy(VALID[StageId.VIEW])
    view["key_question_answers"][0]["evidence_ids"] = []
    assert any("has no evidence" in i for i in spec.approval_issues(view, inherited))
