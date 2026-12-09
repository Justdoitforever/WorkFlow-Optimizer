"""Broker-style valuation: method choice by industry, price target, cross-checks, peer fit, bands."""

from __future__ import annotations

import copy
from datetime import date

import pytest

from erw.engine import methods as mt
from erw.engine import target as tg
from erw.engine import valuation as v
from tests.unit.stage5.test_valuation_engine import INPUTS, forecast


# ------------------------------------------------------------------ method choice
@pytest.mark.parametrize(
    ("sic", "pack", "growth", "ni", "profile", "primary", "excluded"),
    [
        ("3674", "", 0.50, 70000.0, "semis", "pe", set()),  # NVDA
        # software is valued by stage (industry library, software_saas.valuation_stages)
        ("7372", "", 0.10, 7000.0, "software", "ev_fcf", set()),  # ADBE: scaled and profitable
        (
            "7372",
            "",
            0.30,
            500.0,
            "software",
            "ev_fcf",
            set(),
        ),  # profitable high growth: EV/NTM revenue cross
        ("5331", "", 0.07, 7000.0, "retail", "pe", set()),  # COST
        ("6021", "", 0.03, 50000.0, "bank", "p_b", {"dcf", "ev_ebitda", "ev_sales"}),  # JPM
        ("6798", "", 0.05, 900.0, "reit", "p_ffo", {"pe"}),  # O / PLD
        ("6331", "", 0.05, 900.0, "insurer", "p_b", {"dcf", "ev_ebitda"}),
        ("1311", "", 0.02, 900.0, "cyclical", "ev_ebitda", set()),
        ("4911", "", 0.04, 900.0, "utility", "pe", set()),
        ("2836", "", 0.40, -300.0, "pharma", "ev_sales", {"pe"}),  # loss-making biotech
        ("9999", "", 0.05, 100.0, "general", "pe", set()),  # generic fallback
    ],
)
def test_method_choice_fits_the_business(sic, pack, growth, ni, profile, primary, excluded):
    f = mt.Facts(
        sic=sic,
        pack_id=pack,
        revenue=1000.0,
        net_income=ni,
        fwd_net_income=ni,
        operating_income=max(ni, 50.0),
        da=10.0,
        revenue_growth=growth,
        fcf_margin=0.3,
    )
    c = mt.choose(f)
    assert c.profile == profile
    assert c.primary["method"] == primary
    assert c.primary["reason"]
    assert all(x["reason"] for x in c.cross_checks)
    assert {e["method"] for e in c.excluded} == excluded
    if profile not in ("bank", "insurer", "broker"):
        assert any(x["method"] == "dcf" for x in c.cross_checks)


def test_industry_inputs_only_for_that_industry():
    reit = mt.choose(mt.Facts(sic="6798", net_income=1.0, revenue=10.0))
    bank = mt.choose(mt.Facts(sic="6022", net_income=1.0, revenue=10.0))
    semi = mt.choose(mt.Facts(sic="3674", net_income=1.0, revenue=10.0))
    assert {i["key"] for i in reit.industry_inputs} >= {"cap_rate"}
    assert {i["key"] for i in bank.industry_inputs} >= {"cet1_ratio"}
    assert semi.industry_inputs == []


def test_peak_margins_and_segments_and_rule_of_40():
    f = mt.Facts(
        sic="3674",
        revenue=100.0,
        operating_income=60.0,
        net_income=50.0,
        da=5.0,
        history_operating_margins=[0.25, 0.30, 0.35],
        segments=["Compute", "Graphics"],
    )
    c = mt.choose(f)
    assert "mid-cycle" in c.primary["reason"]
    assert any(x["method"] == "sotp" for x in c.cross_checks)
    sw = mt.choose(mt.Facts(sic="7372", revenue=100.0, net_income=10.0, revenue_growth=0.3, fcf_margin=0.2))
    assert sw.rule_of_40 and sw.rule_of_40["passes"]


def test_facts_from_stage_payloads():
    fcst = forecast()
    f = mt.facts_from({"business_map": {"industry_sic": "7372 Services-Prepackaged Software"}}, fcst)
    assert f.sic == "7372" and f.sic_description.startswith("Services")
    assert f.revenue == 1000.0 and f.revenue_growth is not None


# ------------------------------------------------------------------ NTM + price target
def test_ntm_time_weights_fiscal_years():
    ends = ["2025-12-31", "2026-12-31", "2027-12-31", "2028-12-31"]
    vals = [None, 100.0, 200.0, 300.0]
    assert tg.ntm(vals, ends, date(2026, 1, 1)) == pytest.approx(100.0, rel=0.01)
    assert tg.ntm(vals, ends, date(2026, 7, 2)) == pytest.approx(150.0, rel=0.02)
    assert tg.ntm(vals, ends, date(2028, 7, 1)) is None  # runs past the forecast


def test_pe_target_is_multiple_times_forward_eps_plus_dividends():
    fcst = forecast()
    s = tg.series(fcst)
    pt = tg.price_target(fcst, INPUTS, "pe", 20.0, "base", date(2026, 1, 1), 12, add_dividends=False)
    eps2 = s["eps"][2]  # FY2027 = 12 months out
    assert pt["metric_ntm_at_target"] == pytest.approx(eps2, rel=0.01)
    assert pt["target"] == pytest.approx(20 * pt["metric_ntm_at_target"])
    with_div = tg.price_target(fcst, INPUTS, "pe", 20.0, "base", date(2026, 1, 1), 12, add_dividends=True)
    assert with_div["target"] == pytest.approx(pt["target"] + with_div["dividends"])


def test_ev_target_bridges_with_net_debt_at_the_target_date():
    fcst = forecast()
    inp = v.merge_inputs(INPUTS, fcst["schedules"]["base"])
    pt = tg.price_target(fcst, inp, "ev_ebitda", 10.0, "base", date(2026, 1, 1), 12, False)
    eq = pt["ev"] - pt["net_debt_at_target"] + pt["other_bridge"]
    assert pt["equity_per_share"] == pytest.approx(eq / pt["shares"])
    # the implied multiple of that value round-trips
    x = tg.implied_multiple(pt["equity_per_share"], fcst, inp, "ev_ebitda", date(2026, 1, 1), 12)
    assert x == pytest.approx(10.0)


def test_compute_adds_price_target_cross_checks_and_checks():
    fcst = forecast()
    choice = mt.choose(mt.facts_from({"business_map": {"industry_sic": "5331 Retail"}}, fcst)).as_dict()
    inputs = {
        **INPUTS,
        "method": choice,
        "target": {"multiple": 20.0, "cross_multiples": {"ev_ebitda": 12.0}},
    }
    out = v.compute(fcst, inputs)
    pt = out["price_target"]
    assert pt["method"] == "pe" and pt["target"] > 0
    assert set(pt["cases"]) == {"base", "upside", "downside"}
    assert pt["probability_weighted"] is not None
    methods = {c["method"]: c for c in pt["cross_checks"]}
    assert methods["dcf"]["value"] is not None and methods["ev_ebitda"]["value"] is not None
    assert pt["dcf_implied_multiple"] > 0
    names = [c["name"] for c in out["checks"]]
    assert any(n.startswith("Price target within") for n in names)
    assert "Target multiple has a written justification" in names
    assert "target_multiple_x_metric" in out["sensitivities"]
    assert any(r.get("kind") == "method" for r in out["football_field"])
    assert out["results"]["price_target"] == pytest.approx(pt["target"], abs=0.01)
    assert v.is_fresh(out, fcst)


def test_bank_excludes_dcf_checks_and_values_on_book():
    fcst = forecast()
    choice = mt.choose(mt.Facts(sic="6021", net_income=110.0, revenue=1000.0)).as_dict()
    out = v.compute(fcst, {**INPUTS, "method": choice, "target": {"multiple": 1.5}})
    names = [c["name"] for c in out["checks"]]
    assert "DCF checks" in names and not any(n.startswith("Terminal value share") for n in names)
    assert not any(c["method"] == "dcf" for c in out["price_target"]["cross_checks"])
    assert out["price_target"]["justified_pb"] is not None
    ri = next(c for c in out["price_target"]["cross_checks"] if c["method"] == "residual_income")
    assert ri["value"] and ri["value"] > 0


def test_bank_gate_ignores_inputs_only_a_dcf_uses():
    """Dress rehearsal 2 (JPM): a bank valued on P/B was blocked by the cost-of-debt check and by the exit
    multiple and debt-shield tax rate still on defaults, though no method it uses reads them."""
    fcst = forecast()
    choice = mt.choose(mt.Facts(sic="6021", net_income=110.0, revenue=1000.0)).as_dict()
    unsourced = {
        k: {"value": INPUTS[k]["value"], "source": "Default: x"} for k in ("tax_rate", "exit_multiple")
    }
    far = {"cost_of_debt": {"value": 0.30, "source": "Default: x"}}  # far from the forecast's debt rate
    bank = v.compute(fcst, {**INPUTS, **unsourced, **far, "method": choice, "target": {"multiple": 1.5}})
    by = {c["name"]: c["status"] for c in bank["checks"]}
    assert by["Every discount-rate and terminal input has its own source"] == "pass"
    assert not any(n.startswith("Cost of debt within") for n in by)
    # and the scenario table shows no DCF value for it
    scen = bank["scenarios"]
    assert all(c["dcf"] is None for c in scen["cases"].values()) and scen["expected_dcf"] is None
    assert all(c["target"] for c in scen["cases"].values())
    # the cost of equity still needs its sources: it sets the justified P/B
    beta = {"beta": {"value": 1.2, "source": "Default: x"}}
    bank = v.compute(fcst, {**INPUTS, **beta, "method": choice, "target": {"multiple": 1.5}})
    assert {c["name"]: c["status"] for c in bank["checks"]}[
        "Every discount-rate and terminal input has its own source"
    ] == "fail"
    # a business valued with a DCF keeps both checks
    plain = {c["name"]: c["status"] for c in v.compute(fcst, {**INPUTS, **unsourced, **far})["checks"]}
    assert plain["Every discount-rate and terminal input has its own source"] == "fail"
    assert any(n.startswith("Cost of debt within") for n in plain)
    with_dcf = v.compute(fcst, {**INPUTS, "method": mt.choose(mt.Facts(sic="5331")).as_dict()})
    assert all(c["dcf"] for c in with_dcf["scenarios"]["cases"].values())


def test_old_payload_without_method_is_unchanged():
    fcst = forecast()
    out = v.compute(fcst, copy.deepcopy(INPUTS))
    assert "price_target" not in out and "method_choice" not in out


# ------------------------------------------------------------------ peers, bands, NAV
def test_peer_fit_reads_multiple_at_company_growth():
    fit = tg.peer_fit([(0.1, 20.0), (0.2, 30.0), (0.3, 40.0)], 0.25)
    assert fit["slope"] == pytest.approx(100.0) and fit["implied"] == pytest.approx(35.0)
    assert fit["r2"] == pytest.approx(1.0)
    assert "note" in tg.peer_fit([(0.1, 20.0)], 0.2)


def test_band_mean_and_sd():
    b = tg.band([10.0, 12.0, 14.0])
    assert b["mean"] == pytest.approx(12.0) and b["plus1"] > 12 > b["minus1"]


def test_nav_and_justified_pb():
    assert tg.justified_pb(0.15, 0.10, 0.03) == pytest.approx(12 / 7)
    fcst = forecast()
    inp = v.merge_inputs(INPUTS, fcst["schedules"]["base"])
    n = tg.nav(fcst, inp, 0.06, "base", date(2026, 1, 1))
    assert n["per_share"] > 0 and n["gross_asset_value"] == pytest.approx(n["noi"] / 0.06)


# ------------------------------------------------------------------ page form round trip
def test_target_form_round_trip_and_override_flag():
    from app.pages import stage5_valuation as page

    fcst = forecast()
    choice = mt.choose(mt.Facts(sic="6798", net_income=100.0, revenue=1000.0)).as_dict()
    inputs = {
        **INPUTS,
        "method": choice,
        "target": {"multiple": 15.0, "justification": "peers"},
        "industry": {"cap_rate": 0.055},
    }
    payload = v.compute(fcst, inputs)
    f = page.form_values(payload, fcst)
    assert f["pt_method"] == "p_ffo" and f["pt_multiple"] == 15.0
    assert f["industry"][0]["key"] == "cap_rate" and f["industry"][0]["value"] == pytest.approx(5.5)
    back = page.inputs_from_form(f, fcst)
    assert back["industry"]["cap_rate"] == pytest.approx(0.055)
    assert back["target"]["multiple"] == 15.0 and not back["method"].get("analyst_override")
    f["pt_method"] = "nav"
    assert page.inputs_from_form(f, fcst)["method"]["analyst_override"] is True
    view = page.results(payload)
    assert "Price target" in str(view)
    assert page.target_evidence(payload) is not None


# ------------------------------------------------------------------ scenarios
def test_scenarios_name_the_drivers_and_weight_the_targets():
    from erw.engine import scenarios as sc

    fcst = forecast()
    choice = mt.choose(mt.Facts(sic="5331", net_income=110.0, revenue=1000.0)).as_dict()
    out = v.compute(fcst, {**INPUTS, "method": choice, "target": {"multiple": 20.0}})
    s = out["scenarios"]
    assert [c["name"] for c in s["cases"].values()] == ["Bull", "Base", "Bear"]
    bull = s["cases"]["upside"]
    assert bull["drivers"] and bull["drivers"][0]["label"] and "vs base" in bull["summary"]
    assert any(d["key"] == "revenue_growth" for d in bull["drivers"])
    assert s["expected_target"] == pytest.approx(out["price_target"]["probability_weighted"])
    assert s["skew"] is not None and s["probabilities_sum"] == pytest.approx(1.0)
    assert sc.fmt_driver(
        {"label": "Units", "value": 110.0, "base": 100.0, "diff": 10.0, "unit": "count"}
    ).endswith("(+10% vs base)")
    from app.pages import stage5_valuation as page

    assert "Bull" in str(page.scenarios_view(out))


def test_bank_page_hides_dcf_controls_and_says_what_applies():
    """Dress rehearsal 2, gap 9: Stage 5 showed the WACC, cost-of-debt and exit-multiple controls, the DCF
    detail and the reverse DCF for a bank whose method choice leaves the DCF out."""
    import json

    from app.pages import stage5_valuation as page

    def dump(c):
        return json.dumps(c, default=lambda o: o.to_plotly_json() if hasattr(o, "to_plotly_json") else str(o))

    fcst = forecast()
    choice = mt.choose(mt.Facts(sic="6021", net_income=110.0, revenue=1000.0)).as_dict()
    bank = {
        "inputs": {"method": choice},
        **v.compute(fcst, {**INPUTS, "method": choice, "target": {"multiple": 1.5}}),
    }
    assert not page.dcf_applies(bank)
    keys = page.RATE_KEYS
    styles = dict(zip(keys, page.rate_row_styles(bank, keys), strict=True))
    assert styles["cost_of_debt"] == {"display": "none"} and styles["exit_multiple"] == {"display": "none"}
    assert styles["beta"] is None and styles["terminal_growth"] is None  # the cost of equity still applies
    note = dump(page.dcf_note(bank))
    assert "leaves the DCF out" in note and "cost of equity" in note and choice["label"] in note
    shown = dump(page.results(bank))
    for title in ("DCF detail", "Discount rate (WACC build)", "Reverse DCF: what the price implies"):
        assert f'"{title}"' not in shown  # section titles
    assert "Cost of equity" in shown and "DCF probability-weighted" not in shown
    assert "WACC" not in dump(page.rate_readout([], dcf=False))
    # a business valued with a DCF keeps all of it
    plain = v.compute(fcst, {**INPUTS, "method": mt.choose(mt.Facts(sic="5331")).as_dict()})
    assert page.dcf_applies(plain) and page.dcf_note(plain) is None
    assert set(page.rate_row_styles(plain, keys)) == {None}
    assert '"DCF detail"' in dump(page.results(plain))
