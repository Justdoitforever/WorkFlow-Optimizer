"""Stage 4 engine: history -> base year and rates -> default cases -> integrated statements -> checks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from erw.agents.stage3_history import _fact_row
from erw.agents.stage4_forecast import ForecastAgent
from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.engine.forecast import default_cases, project, recalc, required_drivers
from erw.engine.history import base_rates, base_year, history_table
from erw.ingest.xbrl import extract

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "companyfacts_nvda.json"


@pytest.fixture(scope="module")
def facts() -> list[dict]:
    return [_fact_row(f) for f in extract(json.loads(FIX.read_text(encoding="utf-8")))]


@pytest.fixture(scope="module")
def model(facts):
    t = history_table(facts)
    base, rates = base_year(t), base_rates(t)
    return (
        base,
        rates,
        recalc({"schedules": {"base": base, "base_rates": rates}, "assumptions": default_cases(base, rates)}),
    )


def test_base_year_and_rates(model):
    base, rates, _ = model
    assert base["label"] == "FY2026A" and base["fy_end"] == "2026-01-25"
    assert base["periods"] == ["FY2027E", "FY2028E", "FY2029E", "FY2030E", "FY2031E"]
    assert base["revenue"] == 215_938 and base["cash"] == 10_605 and base["debt"] == 8_468
    assert base["other_net_assets"] == pytest.approx(
        base["equity"] + base["debt"] - base["cash"] - base["nwc"]
    )
    assert rates["gross_margin"]["by_year"]["FY2026"] == pytest.approx(0.7107, abs=1e-4)
    assert rates["revenue_growth"]["last"] == pytest.approx(215_938 / 130_497 - 1, abs=1e-4)
    assert "10-K" in base["sources"]["revenue"]


def test_unapproved_facts_stay_out(facts):
    rejected = [dict(f, status="rejected") if f["line_item"] == "revenue" else f for f in facts]
    assert base_year(history_table(rejected)) is None


def test_default_cases_fade_to_terminal(model):
    base, rates, payload = model
    cases = {a["case"] for a in payload["assumptions"]}
    assert cases == {"base", "upside", "downside"}
    growth = next(
        a for a in payload["assumptions"] if a["case"] == "base" and a["driver"] == "revenue_growth"
    )
    assert list(growth["values"].values())[-1] == pytest.approx(0.03)
    assert not any(a["is_outlier"] for a in payload["assumptions"] if a["case"] == "base")
    assert "History" in growth["rationale"]


def test_statements_integrate_and_checks_pass(model):
    base, _, payload = model
    assert all(payload["model_checks"].values()), payload["model_checks"]
    st = payload["statements"]["base"]
    assert st["periods"][0] == "FY2026A" and len(st["periods"]) == 6
    bs = st["balance_sheet"]
    for i in range(len(st["periods"])):
        assert bs["total_assets"][i] == pytest.approx(bs["liabilities_and_equity"][i], abs=1.0)
    cf = st["cash_flow"]
    for i in range(1, len(st["periods"])):
        assert bs["cash"][i - 1] + cf["net_change_cash"][i] == pytest.approx(bs["cash"][i], abs=0.05)
        assert bs["retained_earnings"][i - 1] + cf["net_income"][i] + cf["dividends"][i] + cf["buybacks"][
            i
        ] == pytest.approx(bs["retained_earnings"][i], abs=0.05)
    assert all(all(v) for v in st["checks"].values())
    up, down = payload["statements"]["upside"], payload["statements"]["downside"]
    assert (
        up["income_statement"]["revenue"][-1]
        > st["income_statement"]["revenue"][-1]
        > down["income_statement"]["revenue"][-1]
    )


def test_operating_margin_when_no_gross_profit(model):
    base, rates, _ = model
    b = dict(base, gross_profit=None)
    assert "ebit_margin" in required_drivers(b) and "gross_margin" not in required_drivers(b)
    st = project(b, {d: {p: 0.1 for p in b["periods"]} for d in required_drivers(b)})
    assert st["income_statement"]["operating_income"][1] == pytest.approx(
        st["income_statement"]["revenue"][1] * 0.1, abs=0.01
    )


def test_outlier_flag_and_negative_cash(model):
    _, _, payload = model
    edited = json.loads(json.dumps(payload))
    for a in edited["assumptions"]:
        if a["case"] == "base" and a["driver"] == "revenue_growth":
            a["values"] = {p: 3.0 for p in a["values"]}  # 300% a year
        if a["case"] == "base" and a["driver"] == "buyback_pct":
            a["values"] = {p: 5.0 for p in a["values"]}
    out = recalc(edited)
    flagged = {(a["case"], a["driver"]) for a in out["assumptions"] if a["is_outlier"]}
    assert ("base", "revenue_growth") in flagged
    assert out["model_checks"]["cash_never_negative"] is False


def test_rule_recomputes(model):
    _, _, payload = model
    spec = STAGES[StageId.FORECAST]
    assert spec.approval_issues(payload) == []
    stale = json.loads(json.dumps(payload))
    stale["statements"]["base"]["income_statement"]["revenue"][2] += 1000
    assert any("out of date" in i for i in spec.approval_issues(stale))
    outlier = json.loads(json.dumps(payload))
    for a in outlier["assumptions"]:
        if a["case"] == "base" and a["driver"] == "revenue_growth":
            a["values"] = {p: 3.0 for p in a["values"]}
    outlier = recalc(outlier)
    assert any("needs a justification" in i for i in spec.approval_issues(outlier))
    for a in outlier["assumptions"]:
        if a["is_outlier"]:
            a["outlier_justification"] = "stress test"
    assert not any("justification" in i for i in spec.approval_issues(outlier))
    assert spec.approval_issues({"assumptions": [{"driver": "revenue_growth"}]})  # no base year
    assert spec.approval_issues({}) == []  # hand-entered / empty forecasts keep the old rule


def test_agent_proposals(facts):
    from erw.agents.base import AgentContext
    from erw.domain.models import StageInput

    ctx = AgentContext("r", StageId.FORECAST, StageInput(inherited={"history": {"facts": facts}}), {})
    props = ForecastAgent().propose(ctx)
    paths = [p.target_path for p in props]
    assert paths == [
        "schedules.base",
        "schedules.base_rates",
        "schedules.current_year",  # the fixture reports quarters of the first forecast year
        "assumptions[]",
        "assumptions[]",
        "assumptions[]",
        "case_weights",
    ]
    assert props[0].evidence and props[0].evidence[0].page.startswith("https://www.sec.gov/")
    assert ForecastAgent().propose(AgentContext("r", StageId.FORECAST, StageInput(), {})) == []


def test_grid_round_trip(model):
    from app.pages.stage4_forecast import apply_grid, grid_rows

    _, _, payload = model
    rows, cols = grid_rows(payload, "base")
    assert cols[4]["id"] == "FY2027E" and rows[0]["driver"] == "revenue_growth"
    assert rows[0]["method"].startswith("Last year")
    rows[0]["FY2027E"] = 40.0
    rows[0]["justification"] = "guidance"
    out = recalc(apply_grid(payload, "base", rows))
    g = next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == "revenue_growth")
    assert g["values"]["FY2027E"] == pytest.approx(0.40) and g["outlier_justification"] == "guidance"
    assert out["statements"]["base"]["income_statement"]["revenue"][1] == pytest.approx(
        215_938 * 1.4, abs=0.1
    )


def test_buyback_price_starts_at_the_share_price_and_grows_with_revenue(facts, tmp_path, monkeypatch):
    """Dress rehearsal 2, gap 10: the buyback price defaulted to 30x EPS ($501 for a $245 share)."""
    from datetime import UTC, datetime

    from erw.agents.base import AgentContext
    from erw.domain.models import StageInput, UserInput

    monkeypatch.setenv("ERW_CACHE_DIR", str(tmp_path))  # the price cache goes to a fresh folder
    stamp = int(datetime(2026, 11, 20, tzinfo=UTC).timestamp())
    chart = {"chart": {"result": [{"timestamp": [stamp], "indicators": {"quote": [{"close": [180.5]}]}}]}}
    inherited = {"history": {"facts": facts}, "brief": {"company": {"ticker": "NVDA"}}}

    def buyback(props, case="base"):
        rows = next(
            p.proposed_value
            for p in props
            if p.target_path == "assumptions[]" and p.proposed_value[0]["case"] == case
        )
        return next(r for r in rows if r["driver"] == "buyback_price")

    ctx = AgentContext("r", StageId.FORECAST, StageInput(inherited=inherited), {})
    props = ForecastAgent(price_fetch=lambda t: chart).propose(ctx)
    base, up = buyback(props), buyback(props, "upside")
    vals = list(base["values"].values())
    growth = next(
        r
        for r in next(p.proposed_value for p in props if p.target_path == "assumptions[]")
        if r["driver"] == "revenue_growth"
    )["values"]
    assert vals[0] == pytest.approx(180.5 * (1 + list(growth.values())[0]), abs=0.01)
    assert all(b > a for a, b in zip(vals, vals[1:], strict=False))  # grows with revenue
    assert list(up["values"].values())[-1] > vals[-1]  # the upside case grows faster
    assert "$180.50" in base["method"] and "Yahoo Finance" in base["method"]

    # a price typed under Add inputs wins
    typed = StageInput(
        inherited=inherited, user_inputs=[UserInput(kind="chat", content="share price 175.00 on 2026-11-21")]
    )
    props = ForecastAgent(price_fetch=lambda t: chart).propose(AgentContext("r", StageId.FORECAST, typed, {}))
    assert "$175.00" in buyback(props)["method"]

    # no price readable: a labelled placeholder and a note naming the source, never presented as the price
    monkeypatch.setenv("ERW_CACHE_DIR", str(tmp_path / "empty"))  # nothing cached either
    ctx = AgentContext("r", StageId.FORECAST, StageInput(inherited=inherited), {})
    props = ForecastAgent(price_fetch=lambda t: None).propose(ctx)
    assert "No share price could be read" in buyback(props)["method"]
    assert any("no share price could be read for NVDA" in n for n in ctx.notes)
