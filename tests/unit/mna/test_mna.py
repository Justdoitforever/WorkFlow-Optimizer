"""M&A tab: the sale-of-company analyses and the merger model against figures worked by hand, the industry
reference ranges from saved merger-filing excerpts, the page's form, and the Excel model."""

from __future__ import annotations

import io
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook

from app.pages import mna as page
from app.registry import TABS
from erw.engine import mna
from erw.export.mna_xlsx import workbook
from erw.ingest import fairness_opinions as fo
from erw.services import mna_load, peer_data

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


FULL = {
    **FORM,
    "t_high": 26,
    "t_low": 15,
    "t_revenue_ntm": 600,
    "t_eps_ntm": 2.0,
    "c_ev_revenue_ntm_lo": 2,
    "c_ev_revenue_ntm_hi": 3,
    "c_pe_ntm_lo": 9,
    "c_pe_ntm_hi": 12,
    "wacc_lo": 9,
    "wacc_hi": 11,
    "growth_lo": 2,
    "growth_hi": 3,
    "dcf_fcf": "90, 100, 110",
    "syn_cost": 40,
    "lbo_lev": 5,
    "lbo_rate": 8,
    "lbo_growth": 6,
    "lbo_conv": 50,
    "lbo_years": 4,
    "lbo_exit_lo": 9,
    "lbo_exit_hi": 11,
    "lbo_irr_lo": 18,
    "lbo_irr_hi": 24,
    "d_stock": 40,
    "d_debt": 70,
    "d_debt_rate": 6,
    "d_cash_rate": 3,
    "d_fees": 2,
    "d_intang": 20,
    "d_life": 10,
}


def _book(values: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    res = page.calculate(values)
    data = workbook(res["t"], res["a"], res["d"], res["valuation"], res["merger"], res["grid"])
    return res, load_workbook(io.BytesIO(data))


def test_the_tab_is_registered_and_the_workbook_has_every_sheet() -> None:
    assert [t.label for t in TABS] == ["Research", "Coverage", "M&A", "Broker targets", "Site Lab"]
    assert page.layout() is not None and all(len(o["value"]) >= 4 for o in page.industry_options())
    _res, wb = _book(FULL)
    assert wb.sheetnames == ["Inputs", "Valuation", "DCF", "LBO", "Offer", "Merger", "Grid"]


@pytest.mark.parametrize("values", [FULL, FORM, {k: v for k, v in FORM.items() if not k.startswith("a_")}])
def test_the_workbooks_live_formulas_give_the_engines_figures(values) -> None:
    """Every figure is a formula on the Inputs sheet, and evaluates to what the page shows."""
    from tests.unit.export.formula_eval import Evaluator

    res, wb = _book(values)
    ev = Evaluator(wb)
    rows = res["valuation"]["rows"]
    assert len(rows) >= 4
    for i, r in enumerate(rows, start=2):
        ws = wb["Valuation"]
        assert ws[f"A{i}"].value == r["label"] and str(ws[f"B{i}"].value).startswith("=MIN(")
        assert ev.value("Valuation", f"B{i}") == pytest.approx(r["low"]), r["label"]
        assert ev.value("Valuation", f"C{i}") == pytest.approx(r["high"]), r["label"]
    offer = res["valuation"]["offer"]
    got = {row[0].value: ev.value("Offer", row[1].coordinate) for row in wb["Offer"].iter_rows(min_row=2)}
    assert got["Enterprise value ($M)"] == pytest.approx(offer["enterprise_value"])
    assert got["Premium to the unaffected price"] == pytest.approx(offer["premium"])
    for m in offer["multiples"]:
        assert got[f"Implied {m['label']}"] == pytest.approx(m["value"])
    if not res["merger"]:
        assert "Merger" not in wb.sheetnames
        return
    m, ws = res["merger"], wb["Merger"]
    line = {row[0].value: row for row in ws.iter_rows() if row[0].value}
    one = lambda label: ev.value("Merger", line[label][1].coordinate)  # noqa: E731
    assert one("New debt") == pytest.approx(m["sources"]["new_debt"])
    assert one("Acquirer cash used") == pytest.approx(m["sources"]["cash_on_hand"])
    assert one("Goodwill") == pytest.approx(m["goodwill"])
    assert one("Target holders' ownership of the combined company") == pytest.approx(m["target_ownership"])
    for y, year in enumerate(m["years"], start=1):
        for label, key in (
            ("Pro forma net income", "pro_forma_net_income"),
            ("Pro forma EPS", "pro_forma_eps"),
            ("Accretion / (dilution)", "accretion"),
            ("Accretion before amortisation", "cash_accretion"),
            ("Pre-tax synergies needed to break even", "breakeven_synergies"),
        ):
            assert ev.value("Merger", line[label][y].coordinate) == pytest.approx(year[key]), (label, y)


def test_changing_an_input_cell_moves_the_formulas() -> None:
    from tests.unit.export.formula_eval import Evaluator

    _res, wb = _book(FULL)
    before = Evaluator(wb).value("Valuation", "B2")
    ws = wb["Inputs"]
    row = next(r for r in ws.iter_rows() if r[0].value == "52-week low")
    row[1].value = 11.0
    assert before == 15.0 and Evaluator(wb).value("Valuation", "B2") == 11.0


# ------------------------------------------------------------------ saved analyses
def test_an_analysis_is_saved_replaced_opened_and_deleted(session_factory) -> None:
    from erw.services import mna_store

    with pytest.raises(ValueError, match="name"):
        mna_store.save(session_factory, "  ", FORM)
    aid, created = mna_store.save(session_factory, "Target Co", {**FORM, "t_high": None}, {"sic": "7372"})
    assert created and [r["name"] for r in mna_store.listing(session_factory)] == ["Target Co"]
    got = mna_store.load(session_factory, aid)
    assert got is not None and got["inputs"]["t_net_income"] == "100, 110" and "t_high" not in got["inputs"]
    assert got["research"] == {"sic": "7372"}
    assert page.calculate(got["inputs"])["valuation"]["rows"] == page.calculate(FORM)["valuation"]["rows"]
    again, created = mna_store.save(session_factory, "Target Co", {**FORM, "d_offer": 33})
    assert again == aid and not created  # the same name replaces
    reopened = mna_store.load(session_factory, aid)
    assert reopened is not None and reopened["inputs"]["d_offer"] == 33 and reopened["research"] is None
    assert mna_store.delete(session_factory, aid) and not mna_store.delete(session_factory, aid)
    assert mna_store.load(session_factory, aid) is None and mna_store.listing(session_factory) == []


# ------------------------------------------------------------------ premiums paid, read from filings
PREMIUM_TEXT = """Opinion of the Financial Adviser

Premiums Paid Analysis

Using publicly available information, Northgate Partners reviewed selected all-cash transactions. The
25th percentile, median and 75th percentile premiums observed were approximately 16%, 30% and 42%,
respectively. Based on the results of this analysis and its professional judgment and experience,
Northgate Partners applied a premium range of 20% to 40% to the closing price per share of Company
common stock of $50.00. This analysis indicated a range of implied equity values per share of $60.00 to
$70.00.

Miscellaneous

Nothing further.
"""


def test_the_advisers_stated_premium_range_is_read_and_observed_medians_are_not() -> None:
    prem = [a for a in fo.analyses(PREMIUM_TEXT) if a["kind"] == "premiums_paid"]
    assert len(prem) == 1 and prem[0]["details"] == {"premium": [0.2, 0.4]}
    assert "applied a premium range of 20% to 40%" in prem[0]["quote"]
    for wording, expected in (
        ("selected a range of premia to unaffected stock price of 20% to 60%.", [0.2, 0.6]),
        (
            "used an illustrative reference range of approximately 15% to 40% applied to the Company's "
            "closing price of $5.47.",
            [0.15, 0.4],
        ),
    ):
        got = fo._premium_range(f"Based on its judgment, the adviser {wording}")
        assert got is not None and got[0] == expected
    # quartiles of past deals, or a range of something else: nothing is read
    assert fo._premium_range("The 25th and 75th percentile premiums observed were 16% and 42%.") is None
    assert fo._premium_range("Revenue growth was in a range of 10% to 20% over the period.") is None
    # a real filing's table: "Representative Premium Ranges ... Premia to 1-Day Spot Share Price 15% - 45%"
    confluent = fo.analyses(fo.text_of((FIX / "fairness_confluent.htm").read_bytes()))
    assert [a["details"]["premium"] for a in confluent if a["kind"] == "premiums_paid"] == [[0.15, 0.45]]


def test_premium_ranges_reach_the_reference_and_fill_the_form() -> None:
    filings = [
        {"company": name, "analyses": [{"kind": "premiums_paid", "details": {"premium": rng}}]}
        for name, rng in (("A", [0.2, 0.4]), ("B", [0.15, 0.4]), ("C", [0.2, 0.6]))
    ]
    ranges = fo.reference_ranges(filings)
    assert ranges["premiums"]["premium"]["low"] == 0.2 and ranges["premiums"]["premium"]["high"] == 0.4
    assert ranges["premiums"]["premium"]["n"] == 3
    filled = page.fills({"ranges": ranges})
    assert filled == {"prem_lo": 20.0, "prem_hi": 40.0} and {"prem_lo", "prem_hi"} <= set(page.FILL_KEYS)
    assert page.fills({"ranges": fo.reference_ranges([])}) == {}  # no stated range: the fields stay yours


# ------------------------------------------------------------------ load by ticker
def _prices(last: float = 60.0, days: int = 260) -> dict[str, Any]:
    start = date(2026, 11, 20)
    pts = [((start - timedelta(days=i)).isoformat(), 40.0 + (i % 30)) for i in range(days)]
    return {"last": last, "last_date": "2026-11-20", "source": "Yahoo Finance (unofficial)", "points": pts}


def test_a_ticker_loads_the_reported_figures_price_and_52_week_range(edgar, monkeypatch) -> None:
    client, _ = edgar
    monkeypatch.setattr(peer_data, "_price", lambda ticker: _prices())
    got = mna_load.company("nwt", "target", client, today=date(2026, 11, 20))
    v = got["values"]
    assert v["t_name"] and v["t_price"] == 60.0 and v["t_shares"] == 150.0
    assert v["t_revenue_ltm"] == 1500.0 and v["t_net_debt"] == -300.0 and v["t_book_equity"] == 1200.0
    assert v["t_ebitda_ltm"] == pytest.approx(450.0)  # operating income 375 + D&A 75
    assert (v["t_low"], v["t_high"]) == (40.0, 69.0) and "Yahoo Finance" in got["source"]
    assert set(v) <= set(page.LOAD_KEYS["t"]) and not any("ntm" in k or "tax" in k for k in v)
    a = mna_load.company("NWT", "acquirer", client, today=date(2026, 11, 20))["values"]
    assert set(a) == set(page.LOAD_KEYS["a"]) and a["a_ebitda"] == pytest.approx(450.0)
    values, msg = page.load_company("t", "NWT")
    assert values["t_price"] == 60.0 and "last fiscal year" in msg


def test_no_price_or_a_short_history_fills_no_price_figures_and_says_so(edgar, monkeypatch) -> None:
    client, _ = edgar
    got = mna_load.company("NWT", "target", client)  # the fixture's price source gives nothing
    assert "t_price" not in got["values"] and "t_high" not in got["values"]
    assert got["values"]["t_shares"] == 150.0 and any("no share price" in n for n in got["notes"])
    monkeypatch.setattr(peer_data, "_price", lambda ticker: _prices(days=40))
    short = mna_load.company("NWT", "target", client, today=date(2026, 11, 20))
    assert short["values"]["t_price"] == 60.0 and "t_high" not in short["values"]
    assert any("52-week" in n for n in short["notes"])


def test_a_ticker_that_cannot_be_checked_or_read_loads_nothing(edgar) -> None:
    client, transport = edgar
    assert "Enter a ticker" in mna_load.company("  ", "target", client)["error"]
    unknown = mna_load.company("ZZZZ", "target", client)
    assert "values" not in unknown and "not in SEC's list" in unknown["error"]
    foreign = mna_load.company("ALPS", "target", client)  # euro statements on a 20-F
    assert "values" not in foreign and "EUR" in foreign["error"]
    no_xbrl = mna_load.company("KYRBY", "target", client)
    assert "values" not in no_xbrl and "no XBRL annual statements" in no_xbrl["error"]
    timed_out = mna_load.company("HFL", "target", client)
    assert "values" not in timed_out and "timed out" in timed_out["error"]
    peer_data.reset()
    transport.down = True  # the ticker list itself cannot be read: "could not be checked", not "not listed"
    down = mna_load.company("NWT", "target", client)
    assert "values" not in down and "not in SEC's list" not in down["error"]
    assert "could not be" in down["error"] or "could not be read" in down["error"]
    values, msg = page.load_company("t", "")
    assert values == {} and "Enter a ticker" in msg.children
