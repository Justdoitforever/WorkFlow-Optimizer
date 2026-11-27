"""The bank forecast template (erw.engine.bank_model): chosen by the industry module, built from the bank's
own lines, balanced, with cases in order and capital never guessed. JPM and USB companyfacts fixtures."""

from __future__ import annotations

from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage4_forecast import ForecastAgent
from erw.domain.models import StageId, StageInput, UserInput
from erw.engine import bank_model as bm
from erw.engine import forecast as fc
from erw.engine.history import base_rates, base_year, history_table
from erw.ingest import industry_library
from tests.unit.engine.bank_fixture import bank_facts, companyfacts

CAPITAL = {"cet1_ratio": 0.15, "rwa": 1_850_000.0, "source": "test input"}


def _model(name: str, capital: dict[str, Any] | None = None) -> dict[str, Any]:
    t = history_table(bank_facts(companyfacts(name)))
    base = base_year(t)
    assert base is not None
    base["template"], base["bank"] = "bank", bm.bank_base(t, [])
    rates = {**base_rates(t), **bm.bank_rates(t)}
    payload = {
        "schedules": {"base": base, "base_rates": rates, "bank_capital": capital or {}},
        "assumptions": fc.default_cases(base, rates, {"value": 300.0, "date": "2026-11-24"}, capital),
        "case_weights": {"base": 0.5, "upside": 0.25, "downside": 0.25},
    }
    return fc.recalc(payload)


@pytest.fixture(scope="module")
def jpm() -> dict[str, Any]:
    return _model("jpm_bank")


@pytest.fixture(scope="module")
def usb() -> dict[str, Any]:
    return _model("usb_bank")


def test_the_industry_library_picks_the_bank_template_for_banks_only() -> None:
    assert industry_library.forecast_template("banks") == "bank"
    for other in ("software", "semiconductors", "retail", "insurance", "", None):
        assert industry_library.forecast_template(other) == ""


@pytest.mark.parametrize("name", ["jpm_bank", "usb_bank"])
def test_bank_forecast_balances_and_every_check_passes(name: str) -> None:
    out = _model(name)
    assert out["model_checks"] == {
        "all_drivers_complete": True,
        "balance_sheet_balances": True,
        "equity_roll_forward": True,
    }
    st = out["statements"]["base"]
    assert st["model"] == "bank-v1"
    bs = st["balance_sheet"]
    for a, le in zip(bs["total_assets"], bs["liabilities_and_equity"], strict=True):
        assert a == pytest.approx(le, abs=1.0)
    assert all(v is None for v in st["unlevered_fcf"])  # no FCFF for a bank


def test_base_year_is_the_banks_own_reported_lines(usb: dict[str, Any]) -> None:
    b = usb["schedules"]["base"]["bank"]
    assert b["net_interest_income"] == pytest.approx(16_649)
    assert b["fee_income"] == pytest.approx(11_891)
    assert b["noninterest_expense"] == pytest.approx(16_837)
    assert b["provision"] == pytest.approx(2_186)
    assert b["deposits"] == pytest.approx(522_216)
    assert b["loans"] == pytest.approx(383_730)
    assert b["net_income_common"] == pytest.approx(7_194)
    inc = usb["statements"]["base"]["income_statement"]
    assert inc["revenue"][0] == pytest.approx(16_649 + 11_891)


def test_drivers_build_the_lines_as_documented(jpm: dict[str, Any]) -> None:
    st = jpm["statements"]["base"]
    d = fc._drivers_by_case(jpm["assumptions"])["base"]
    p = st["periods"][1]
    inc, bs = st["income_statement"], st["balance_sheet"]
    avg_ea = (bs["earning_assets"][0] + bs["earning_assets"][1]) / 2
    assert inc["net_interest_income"][1] == pytest.approx(d["nim"][p] * avg_ea, rel=1e-4)
    assert inc["noninterest_expense"][1] == pytest.approx(
        d["efficiency_ratio"][p] * inc["revenue"][1], rel=1e-4
    )
    avg_loans = (bs["loans_gross"][0] + bs["loans_gross"][1]) / 2
    nco = d["nco_rate"][p] * avg_loans
    assert inc["provision"][1] == pytest.approx(nco + bs["allowance"][1] - bs["allowance"][0], rel=1e-4)
    assert bs["allowance"][1] == pytest.approx(d["reserve_ratio"][p] * bs["loans_gross"][1], rel=1e-4)
    assert inc["net_income_common"][1] == pytest.approx(
        inc["net_income"][1] - inc["preferred_dividends"][1], abs=0.05
    )


@pytest.mark.parametrize("name", ["jpm_bank", "usb_bank"])
def test_bull_above_base_above_bear(name: str) -> None:
    st = _model(name)["statements"]
    for line in ("eps_diluted", "ppnr", "net_income_common"):
        up, base, down = (st[c]["income_statement"][line][1:] for c in ("upside", "base", "downside"))
        assert all(u > b > d for u, b, d in zip(up, base, down, strict=True)), line
    assert not [c for c in _model(name)["schedules"]["scenario_checks"] if c.get("kind") != "spread"]


def test_cases_move_by_the_banks_own_history(jpm: dict[str, Any]) -> None:
    by = fc._drivers_by_case(jpm["assumptions"])
    p = jpm["schedules"]["base"]["periods"][0]
    assert by["upside"]["nim"][p] > by["base"]["nim"][p] > by["downside"]["nim"][p]
    assert by["upside"]["nco_rate"][p] < by["base"]["nco_rate"][p] < by["downside"]["nco_rate"][p]
    note = next(a for a in jpm["assumptions"] if a["case"] == "upside" and a["driver"] == "nim")["rationale"]
    assert "standard deviation of nim" in note


def test_without_cet1_capital_is_not_available_never_guessed(jpm: dict[str, Any]) -> None:
    st = jpm["statements"]["base"]
    assert all(v is None for v in st["ratios"]["cet1_ratio"])
    assert all(v is None for v in st["capital"]["rwa"])
    assert "not available" in st["schedules"]["capital_note"]


def test_a_cet1_target_limits_buybacks() -> None:
    free = _model("jpm_bank", CAPITAL)
    tight = _model("jpm_bank", {**CAPITAL, "cet1_ratio": 0.15})
    by = fc._drivers_by_case(tight["assumptions"])["base"]
    assert by["cet1_target"]  # held at the reported ratio by default
    # raise the target: buybacks are cut to hold it
    for a in tight["assumptions"]:
        if a["driver"] == "cet1_target":
            a["values"] = {p: 0.17 for p in a["values"]}
    tight = fc.recalc(tight)
    cap_free = free["statements"]["base"]["capital"]
    cap_tight = tight["statements"]["base"]["capital"]
    assert sum(cap_tight["buybacks"][1:]) < sum(cap_free["buybacks"][1:])
    assert tight["statements"]["base"]["schedules"]["capital_bound"]
    assert min(cap_tight["cet1_ratio"][1:]) >= 0.17 - 1e-6 or cap_tight["buybacks"][1] == 0


def test_capital_input_needs_both_ratio_and_rwa() -> None:
    got = bm.parse_capital("CET1 15.0%, RWA $1.85 trillion, 10-K 2025 p.104")
    assert got and got["cet1_ratio"] == pytest.approx(0.15) and got["rwa"] == pytest.approx(1_850_000)
    assert bm.parse_capital("Standardized CET1 ratio 11.2%; risk-weighted assets 470,000") == {
        "cet1_ratio": pytest.approx(0.112),
        "rwa": pytest.approx(470_000),
        "source": "your input: Standardized CET1 ratio 11.2%; risk-weighted assets 470,000",
    }
    assert bm.parse_capital("CET1 15.0%") is None  # a ratio alone cannot become dollars of capital
    assert bm.parse_capital("the share price is 300") is None


def _ctx(pack: str, facts: list[dict[str, Any]], text: str = "") -> AgentContext:
    inp = StageInput(
        inherited={
            "brief": {"company": {"ticker": ""}},
            "business": {"industry_pack_id": pack},
            "history": {"facts": facts, "lines": []},
        }
    )
    if text:
        inp.user_inputs.append(UserInput(kind="chat", content=text))
    return AgentContext(run_id="r", stage=StageId.FORECAST, input=inp)


def _proposed(props: list[Any], path: str) -> Any:
    return next((p.proposed_value for p in props if p.target_path == path), None)


def test_agent_uses_the_bank_template_for_a_bank_pack_and_reads_capital_input() -> None:
    facts = bank_facts(companyfacts("usb_bank"))
    ctx = _ctx("banks", facts, "CET1 10.8%, RWA $470 billion (Q4 2025 earnings release)")
    props = ForecastAgent(price_fetch=lambda *a, **k: []).propose(ctx)
    base = _proposed(props, "schedules.base")
    assert base["template"] == "bank" and base["bank"]["deposits"] == pytest.approx(522_216)
    cap = _proposed(props, "schedules.bank_capital")
    assert cap["rwa"] == pytest.approx(470_000) and cap["cet1_ratio"] == pytest.approx(0.108)
    drivers = {a["driver"] for p in props if p.target_path == "assumptions[]" for a in p.proposed_value}
    assert {"loan_growth", "nim", "efficiency_ratio", "nco_rate", "cet1_target"} <= drivers
    assert not drivers & {"gross_margin", "ebit_margin", "dso", "capex_pct", "debt_rate"}


def test_agent_keeps_the_general_model_for_other_industries_and_missing_bank_lines() -> None:
    facts = bank_facts(companyfacts("usb_bank"))
    props = ForecastAgent(price_fetch=lambda *a, **k: []).propose(_ctx("software", facts))
    assert "template" not in _proposed(props, "schedules.base")
    # a bank whose filings lack deposits: the general model, and the note names what is missing
    no_deposits = [f for f in facts if f.get("model_key") != "deposits"]
    ctx = _ctx("banks", no_deposits)
    props = ForecastAgent(price_fetch=lambda *a, **k: []).propose(ctx)
    assert "template" not in _proposed(props, "schedules.base")
    assert any("deposits" in n and "general three-statement model" in n for n in ctx.notes)


def test_agent_says_capital_is_not_available_without_an_input() -> None:
    ctx = _ctx("banks", bank_facts(companyfacts("usb_bank")))
    props = ForecastAgent(price_fetch=lambda *a, **k: []).propose(ctx)
    assert _proposed(props, "schedules.bank_capital") is None
    assert any("CET1 and risk-weighted assets are not in SEC XBRL" in n for n in ctx.notes)


def test_old_stage3_runs_without_bank_tags_still_find_the_lines() -> None:
    # facts filed before the bank model keys existed carry no model_key: the line id still says what it is
    facts = [
        {k: v for k, v in f.items() if k != "model_key"} if str(f["line_item"]).startswith("co.") else f
        for f in bank_facts(companyfacts("usb_bank"))
    ]
    for f in facts:
        if f["line_item"] in (
            "co.income.us-gaap.interestincomeexpensenet",
            "co.income.us-gaap.noninterestincome",
            "co.income.us-gaap.noninterestexpense",
            "co.income.us-gaap.provisionforloanleaseandotherlosses",
            "co.balance.us-gaap.deposits",
            "co.balance.us-gaap.financingreceivableexcludingaccruedinterestafterallowanceforcreditloss",
        ):
            f["model_key"] = {
                "interestincomeexpensenet": "net_interest_income",
                "noninterestincome": "noninterest_income",
                "noninterestexpense": "noninterest_expense",
                "provisionforloanleaseandotherlosses": "provision_credit_losses",
                "deposits": "deposits",
            }.get(f["line_item"].rsplit(".", 1)[1], "loans")
    t = history_table(facts)
    end = t.fy_ends[-1]
    assert t.stock("loan_allowance", end) == pytest.approx(7_605)
    assert t.stock("preferred_stock", end) == pytest.approx(6_808)
    assert t.flow("net_income_common", end) == pytest.approx(7_194)


def test_slider_moves_a_bank_driver_and_keeps_the_fade() -> None:
    from erw.engine import discount as disc

    out = _model("usb_bank")
    keys = disc.available(out)
    assert {"loan_growth", "nim", "efficiency_ratio"} <= keys and "growth_y1" not in keys
    periods = out["schedules"]["base"]["periods"]
    moved = fc.recalc(disc.write(out, "base", "loan_growth", 0.08))
    vals = fc._drivers_by_case(moved["assumptions"])["base"]["loan_growth"]
    assert vals[periods[0]] == pytest.approx(0.08)
    assert vals[periods[-1]] == pytest.approx(
        fc._drivers_by_case(out["assumptions"])["base"]["loan_growth"][periods[-1]]
    )
    wider = fc.recalc(disc.write(out, "base", "nim", 0.035))
    assert (
        wider["statements"]["base"]["income_statement"]["net_interest_income"][1]
        > out["statements"]["base"]["income_statement"]["net_interest_income"][1]
    )


def test_sliders_shown_follow_the_template() -> None:
    from erw.engine import inputs_catalog as catalog

    bank = set(catalog.shown(_model("usb_bank")))
    assert {"loan_growth", "deposit_growth", "nim", "efficiency_ratio", "nco_rate", "tax_rate"} <= bank
    assert not bank & {"growth_y1", "gross_margin", "ebit_margin", "dso", "capex_pct", "debt_rate"}
    t = history_table(bank_facts(companyfacts("usb_bank")))
    base, rates = base_year(t), base_rates(t)
    assert base is not None
    general = fc.recalc(
        {"schedules": {"base": base, "base_rates": rates}, "assumptions": fc.default_cases(base, rates)}
    )
    assert not set(catalog.shown(general)) & {"loan_growth", "nim", "efficiency_ratio", "nco_rate"}
