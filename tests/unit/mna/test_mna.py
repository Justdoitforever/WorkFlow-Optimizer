"""M&A tab: the sale-of-company analyses and the merger model against figures worked by hand, the industry
reference ranges from saved merger-filing excerpts, the page's form, and the Excel model."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook

from app.pages import mna as page
from app.registry import TABS
from erw.engine import mna
from erw.export.mna_xlsx import workbook
from erw.ingest import fairness_opinions as fo

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec"


# ------------------------------------------------------------------ the analyses
def test_dcf_synergies_and_lbo_match_hand_worked_figures() -> None:
    # 100 a year for two years, then 100 for ever at 10%: worth 100 / 10% = 1,000
    assert mna.dcf_value([100, 100], 0.10, growth=0.0) == pytest.approx(1000.0)
    assert mna.dcf_value([100, 100], 0.10, exit_multiple=10, exit_metric=100) == pytest.approx(1000.0)
    assert mna.dcf_value([100], 0.03, growth=0.03) is None  # WACC must exceed growth
    # 100 pre-tax at 25% tax for ever at 10% = 750; a one-time cost of 110 pre-tax in year 1 takes 75 off
    assert mna.synergy_value(100, 0.25, 0.10) == pytest.approx(750.0)
    assert mna.synergy_value(100, 0.25, 0.10, one_time_cost=110) == pytest.approx(675.0)
    # 5x debt on 100 EBITDA, 50 a year pays debt to 400; exit at 10x = 1,000; equity 600; no return asked
    lbo = mna.lbo_price(
        100,
        leverage=5,
        interest_rate=0,
        tax_rate=0,
        growth=0,
        cash_conversion=0.5,
        exit_multiple=10,
        years=2,
        irr=0,
    )
    assert (lbo["exit_debt"], lbo["exit_equity"], lbo["ev"]) == (400, 600, 1100)
    higher = mna.lbo_price(
        100,
        leverage=5,
        interest_rate=0,
        tax_rate=0,
        growth=0,
        cash_conversion=0.5,
        exit_multiple=10,
        years=2,
        irr=0.2,
    )
    assert higher["ev"] == pytest.approx(500 + 600 / 1.44)  # a buyer that needs 20% pays less


TARGET: dict[str, Any] = {
    "price": 20.0,
    "shares": 50.0,
    "net_debt": 100.0,
    "ebitda_ltm": 100.0,
    "precedents": {"ev_ebitda_ltm": [10, 12]},
    "premiums": [0.2, 0.4],
    "offer_price": 30.0,
}


def test_value_ranges_per_share_and_what_the_offer_implies() -> None:
    out = mna.takeover_valuation(TARGET)
    rows = {r["key"]: r for r in out["rows"]}
    # EV 1,000 to 1,200 less 100 net debt over 50M shares
    assert (rows["precedents_ev_ebitda_ltm"]["low"], rows["precedents_ev_ebitda_ltm"]["high"]) == (18.0, 22.0)
    assert "control" in rows["precedents_ev_ebitda_ltm"]["basis"]
    assert (rows["premiums"]["low"], rows["premiums"]["high"]) == (24.0, 28.0)
    offer = out["offer"]
    assert (
        offer["premium"] == pytest.approx(0.5)
        and offer["equity_value"] == 1500
        and offer["enterprise_value"] == 1600
    )
    assert {m["key"]: m["value"] for m in offer["multiples"]} == {"ev_ebitda_ltm": 16.0}


def test_an_analysis_with_missing_inputs_is_left_out_with_the_reason_never_defaulted() -> None:
    out = mna.takeover_valuation({**TARGET, "comps": {"pe_ntm": [15, 20]}, "lbo": {"leverage": 5}})
    keys = {r["key"] for r in out["rows"]}
    assert "dcf" not in keys and "lbo" not in keys and "comps_pe_ntm" not in keys and "range_52w" not in keys
    why = {s["label"]: s["why"] for s in out["skipped"]}
    assert "eps ntm" in why["Selected companies: P/E on NTM EPS"]
    assert {"Discounted cash flow", "Leveraged buyout", "52-week trading range"} <= set(why)
    assert mna.takeover_valuation({"price": 20})["rows"] == []  # no shares: nothing per share


def test_dcf_with_synergies_sits_above_the_standalone_dcf() -> None:
    t = {
        **TARGET,
        "tax_rate": 0.25,
        "dcf": {"fcf": [100, 100], "wacc": [0.10, 0.10], "growth": [0.0, 0.0]},
        "synergies": {"run_rate": 100},
    }
    rows = {r["key"]: r for r in mna.takeover_valuation(t)["rows"]}
    assert rows["dcf"]["low"] == pytest.approx((1000 - 100) / 50)
    assert rows["dcf_synergies"]["low"] == pytest.approx((1750 - 100) / 50)


# ------------------------------------------------------------------ the merger model
ACQ = {"price": 50.0, "shares": 100.0, "net_income": [500.0], "tax_rate": 0.2}
TGT = {"shares": 50.0, "net_income": [100.0], "price": 20.0, "book_equity": 500.0}


def test_a_stock_deal_at_a_higher_pe_than_the_acquirers_is_dilutive() -> None:
    m = mna.merger_model(ACQ, TGT, {"offer_price": 30.0, "pct_stock": 1.0})
    y = m["years"][0]
    assert m["new_shares"] == 30 and m["exchange_ratio"] == pytest.approx(0.6)
    assert m["target_ownership"] == pytest.approx(30 / 130)
    assert (m["acquirer_pe"], m["offer_pe"]) == (10.0, 15.0)
    assert y["pro_forma_eps"] == pytest.approx(600 / 130) and y["accretion"] == pytest.approx(
        600 / 130 / 5 - 1
    )
    assert y["breakeven_synergies"] == pytest.approx(62.5)  # 50 after tax at 20%
    filled = mna.merger_model(ACQ, TGT, {"offer_price": 30.0, "pct_stock": 1.0, "synergies": 62.5})
    assert filled["years"][0]["accretion"] == pytest.approx(0.0)


def test_a_debt_funded_cash_deal_with_purchase_accounting() -> None:
    d = {
        "offer_price": 30.0,
        "pct_stock": 0.0,
        "debt_rate": 0.05,
        "intangibles_pct": 0.2,
        "intangibles_life": 10,
    }
    m = mna.merger_model(ACQ, TGT, d)
    assert m["sources"] == {"new_shares_value": 0.0, "new_debt": 1500.0, "cash_on_hand": 0.0}
    # excess 1,000 over book: 200 intangibles, 40 deferred tax, 840 goodwill; 20 a year amortised
    assert (m["intangibles"], m["deferred_tax_liability"], m["goodwill"], m["annual_amortisation"]) == (
        200,
        40,
        840,
        20,
    )
    y = m["years"][0]
    assert y["pro_forma_net_income"] == pytest.approx(600 - 75 * 0.8 - 20 * 0.8)
    assert y["cash_accretion"] == pytest.approx((600 - 60) / 100 / 5 - 1)  # +8% before amortisation


def test_the_merger_model_names_what_is_missing_instead_of_assuming_it() -> None:
    m = mna.merger_model({"price": 50.0}, TGT, {"offer_price": 30.0})
    assert "acquirer shares" in m["error"] and "acquirer net income" in m["error"] and "years" not in m
    no_book = mna.merger_model(ACQ, {**TGT, "book_equity": None}, {"offer_price": 30.0})
    assert no_book["goodwill"] is None and "book equity" in no_book["notes"][0]


def test_accretion_falls_as_the_premium_rises() -> None:
    g = mna.accretion_grid(ACQ, TGT, {"debt_rate": 0.05}, [0.1, 0.5], [0.0, 1.0])
    assert g["rows"][0]["accretion"][0] > g["rows"][1]["accretion"][0]
    assert g["rows"][0]["accretion"][1] > g["rows"][1]["accretion"][1]
    assert "error" in mna.accretion_grid(ACQ, {**TGT, "price": None}, {}, [0.1], [0.0])


# ------------------------------------------------------------------ industry reference
def _filings() -> list[dict[str, Any]]:
    return [
        {"company": name, "analyses": fo.analyses(fo.text_of((FIX / file).read_bytes()))}
        for name, file in (("Smartsheet", "fairness_smartsheet.htm"), ("Confluent", "fairness_confluent.htm"))
    ]


def test_reference_ranges_are_the_middle_of_the_advisers_ranges() -> None:
    r = fo.reference_ranges(_filings())
    rev = r["comps"]["ev_revenue_ntm"]  # 3.5-6.0x and 5.0-7.0x
    assert (rev["low"], rev["high"], rev["n"]) == (4.25, 6.5, 2) and rev["companies"] == [
        "Confluent",
        "Smartsheet",
    ]
    assert r["dcf"]["wacc"]["n"] == 2 and r["dcf"]["growth"]["low"] == 0.025
    got = page.fills({"ranges": r})
    assert (got["c_ev_revenue_ntm_lo"], got["c_ev_revenue_ntm_hi"]) == (4.25, 6.5)
    assert got["growth_lo"] == 2.5  # percent fields are filled as percentages
    assert page.fills(None) == {} and page.fills({"error": "x"}) == {}


def test_research_that_fails_shows_the_error_and_fills_nothing(monkeypatch) -> None:
    def down() -> Any:
        raise OSError("network down")

    monkeypatch.setattr("erw.ingest.sec.default_client", down)
    res = page.run_research("7372")
    assert "network down" in res["error"] and "filings" not in res
    text = json.dumps(page.research_view(res).to_plotly_json(), default=str)
    assert "Could not be read" in text and "Nothing was filled in" in text
    assert page.fills(res) == {}


# ------------------------------------------------------------------ the page and the workbook
FORM = {
    "t_name": "Target Co",
    "t_price": 20,
    "t_shares": 50,
    "t_net_debt": 100,
    "t_ebitda_ltm": 100,
    "t_net_income": "100, 110",
    "t_book_equity": 500,
    "t_tax": 25,
    "p_ev_ebitda_ltm_lo": 10,
    "p_ev_ebitda_ltm_hi": 12,
    "prem_lo": 20,
    "prem_hi": 40,
    "dcf_fcf": "100, 100",
    "wacc_lo": 10,
    "wacc_hi": 10,
    "growth_lo": 0,
    "growth_hi": 0,
    "syn_run": 100,
    "syn_phase": "50, 100",
    "d_offer": 30,
    "d_stock": 100,
    "a_price": 50,
    "a_shares": 100,
    "a_net_income": "500, 520",
    "a_tax": 20,
}


def test_the_form_feeds_the_engine_with_percentages_as_fractions() -> None:
    res = page.calculate(FORM)
    assert res["t"]["premiums"] == [0.2, 0.4] and res["t"]["tax_rate"] == 0.25
    assert res["d"]["synergy_phase"] == [0.5, 1.0] and res["d"]["pct_stock"] == 1.0
    assert {r["key"] for r in res["valuation"]["rows"]} == {
        "precedents_ev_ebitda_ltm",
        "premiums",
        "dcf",
        "dcf_synergies",
    }
    assert len(res["merger"]["years"]) == 2 and len(res["grid"]["rows"]) == len(page.GRID_PREMIUMS)
    for view in (page.valuation_view(res), page.merger_view(res)):
        assert "Year 1" in json.dumps(view.to_plotly_json(), default=str) or "Premiums paid" in json.dumps(
            view.to_plotly_json(), default=str
        )
    target_only = page.calculate({k: v for k, v in FORM.items() if not k.startswith("a_")})
    assert target_only["merger"] == {} and target_only["valuation"]["rows"]


def test_the_tab_is_registered_and_the_workbook_has_the_model() -> None:
    assert [t.label for t in TABS] == ["Research", "Coverage", "M&A", "Site Lab"]
    assert page.layout() is not None and all(len(o["value"]) >= 4 for o in page.industry_options())
    res = page.calculate(FORM)
    wb = load_workbook(
        io.BytesIO(workbook(res["t"], res["a"], res["d"], res["valuation"], res["merger"], res["grid"]))
    )
    assert wb.sheetnames == ["Inputs", "Value ranges", "Offer", "Merger model", "Accretion grid"]
    cells = {r[0].value: r[1].value for r in wb["Merger model"].iter_rows() if r[0].value}
    assert cells["Pro forma EPS"] == pytest.approx(res["merger"]["years"][0]["pro_forma_eps"])
    assert wb["Value ranges"]["A2"].value == "Precedent transactions: EV / LTM EBITDA"
