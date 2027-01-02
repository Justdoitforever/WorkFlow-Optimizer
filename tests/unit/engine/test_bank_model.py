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


def _model(name: str, capital: dict[str, Any] | None = None, drop: tuple[str, ...] = ()) -> dict[str, Any]:
    facts = [f for f in bank_facts(companyfacts(name)) if f.get("model_key") not in drop]
    t = history_table(facts)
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
    assert industry_library.forecast_template("retail") == "retail"
    for other in ("software", "semiconductors", "insurance", "", None):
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
    avg_loans_net = (bs["loans"][0] + bs["loans"][1]) / 2
    ii = d["loan_yield"][p] * avg_loans_net + d["other_yield"][p] * (avg_ea - avg_loans_net)
    assert inc["interest_income"][1] == pytest.approx(ii, rel=1e-4)
    assert inc["net_interest_income"][1] == pytest.approx(
        inc["interest_income"][1] - inc["interest_expense"][1], abs=0.05
    )
    # the NIM is an output of the yields and costs, not an input
    assert "nim" not in d
    assert st["ratios"]["nim"][1] == pytest.approx(inc["net_interest_income"][1] / avg_ea, rel=1e-3)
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
    assert by["upside"]["loan_yield"][p] > by["base"]["loan_yield"][p] > by["downside"]["loan_yield"][p]
    assert by["upside"]["deposit_cost"][p] < by["base"]["deposit_cost"][p] < by["downside"]["deposit_cost"][p]
    assert by["upside"]["nco_rate"][p] < by["base"]["nco_rate"][p] < by["downside"]["nco_rate"][p]
    note = next(a for a in jpm["assumptions"] if a["case"] == "upside" and a["driver"] == "loan_yield")
    assert "standard deviation of nim" in note["rationale"]


@pytest.mark.parametrize("name", ["jpm_bank", "usb_bank"])
def test_the_margin_is_ordered_in_every_year(name: str) -> None:
    st = _model(name)["statements"]
    up, base, down = (st[c]["ratios"]["nim"][1:] for c in ("upside", "base", "downside"))
    assert all(u > b > d for u, b, d in zip(up, base, down, strict=True))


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
    assert {"loan_growth", "loan_yield", "deposit_cost", "efficiency_ratio", "cet1_target"} <= drivers
    assert "nim" not in drivers  # USB reports the spread lines: the margin is built, not assumed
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
    assert {"loan_growth", "loan_yield", "deposit_cost", "efficiency_ratio"} <= keys
    assert "growth_y1" not in keys and "nim" not in keys
    periods = out["schedules"]["base"]["periods"]
    moved = fc.recalc(disc.write(out, "base", "loan_growth", 0.08))
    vals = fc._drivers_by_case(moved["assumptions"])["base"]["loan_growth"]
    assert vals[periods[0]] == pytest.approx(0.08)
    assert vals[periods[-1]] == pytest.approx(
        fc._drivers_by_case(out["assumptions"])["base"]["loan_growth"][periods[-1]]
    )
    y0 = fc._drivers_by_case(out["assumptions"])["base"]["loan_yield"][periods[0]]
    wider = fc.recalc(disc.write(out, "base", "loan_yield", y0 + 0.005))
    assert (
        wider["statements"]["base"]["income_statement"]["net_interest_income"][1]
        > out["statements"]["base"]["income_statement"]["net_interest_income"][1]
    )


def test_sliders_shown_follow_the_template() -> None:
    from erw.engine import inputs_catalog as catalog

    bank = set(catalog.shown(_model("usb_bank")))
    assert {"loan_growth", "deposit_growth", "loan_yield", "deposit_cost", "efficiency_ratio"} <= bank
    assert {"nco_rate", "tax_rate"} <= bank and "nim" not in bank
    assert not bank & {"growth_y1", "gross_margin", "ebit_margin", "dso", "capex_pct", "debt_rate"}
    t = history_table(bank_facts(companyfacts("usb_bank")))
    base, rates = base_year(t), base_rates(t)
    assert base is not None
    general = fc.recalc(
        {"schedules": {"base": base, "base_rates": rates}, "assumptions": fc.default_cases(base, rates)}
    )
    assert not set(catalog.shown(general)) & {"loan_growth", "nim", "efficiency_ratio", "nco_rate"}


# ------------------------------------------------------------------ the spread build
def test_the_base_year_spread_reproduces_reported_net_interest_income(usb: dict[str, Any]) -> None:
    """Each yield and cost is the reported interest over the balance it is earned or paid on, so the base
    year's own ratios rebuild its interest lines."""
    st = usb["statements"]["base"]
    inc, r = st["income_statement"], st["ratios"]
    assert inc["interest_income"][0] - inc["interest_expense"][0] == pytest.approx(
        inc["net_interest_income"][0], rel=0.01
    )
    rates = usb["schedules"]["base_rates"]
    for k in ("loan_yield", "other_yield", "deposit_cost", "funding_cost", "nib_share"):
        assert r[k][0] == pytest.approx(rates[k]["last"], rel=1e-3), k
    # the first forecast year starts from the base year's level: no jump from how balances are averaged
    assert r["nim"][1] == pytest.approx(r["nim"][0], abs=0.002)


def test_without_interest_on_deposits_one_cost_of_funds_is_used_and_said() -> None:
    out = _model("usb_bank", drop=("deposit_interest_expense",))
    base = out["schedules"]["base"]
    assert bm.spread_mode(base) == "funding"
    drivers = set(fc._drivers_by_case(out["assumptions"])["base"])
    assert {"loan_yield", "cost_of_funds"} <= drivers and not drivers & {
        "deposit_cost",
        "funding_cost",
        "nim",
    }
    assert any("one cost of funds on all deposits and borrowings" in n for n in base["bank"]["notes"])
    assert all(all(v) for v in out["statements"]["base"]["checks"].values())


def test_without_interest_income_and_expense_the_margin_is_assumed_and_says_why() -> None:
    out = _model("usb_bank", drop=("interest_income",))
    base = out["schedules"]["base"]
    assert bm.spread_mode(base) == ""
    assert "nim" in fc._drivers_by_case(out["assumptions"])["base"]
    note = next(n for n in base["bank"]["notes"] if "NIM x average earning assets" in n)
    assert "interest income" in note


def test_interest_lines_that_do_not_add_up_to_nii_are_not_used() -> None:
    """A filing whose interest income less expense is not its net interest income (a tag on another basis)
    must not drive the margin: the build falls back to NIM and names the mismatch."""
    facts = bank_facts(companyfacts("usb_bank"))
    t = history_table(facts)
    end = t.fy_ends[-1]
    t.flows["interest_income"][end] = t.flows["interest_income"][end] * 1.5
    got = bm.spread_of(t)
    assert got["mode"] == "" and "equals net interest income" in got["missing"][0]


def test_a_filing_without_the_deposit_mix_prices_all_deposits() -> None:
    out = _model("usb_bank", drop=("interest_bearing_deposits", "noninterest_bearing_deposits"))
    base = out["schedules"]["base"]
    assert bm.spread_mode(base) == "deposits" and not bm.has_mix(base)
    assert "nib_share" not in fc._drivers_by_case(out["assumptions"])["base"]
    assert any("deposit cost is on all deposits" in n for n in base["bank"]["notes"])


def test_old_stage3_runs_recover_the_spread_lines_from_the_line_id() -> None:
    facts = [
        {k: v for k, v in f.items() if k != "model_key"} if str(f["line_item"]).startswith("co.") else f
        for f in bank_facts(companyfacts("usb_bank"))
    ]
    t = history_table(facts)
    end = t.fy_ends[-1]
    assert t.flow("deposit_interest_expense", end) is not None
    assert t.flow("loan_interest_income", end) is not None
    assert t.stock("noninterest_bearing_deposits", end) is not None
