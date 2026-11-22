"""Industry inputs feed the calculation, cross-checks default to the peer median, broker targets over time."""

from __future__ import annotations

from datetime import date

import pytest

from erw.engine import methods as mt
from erw.engine import target as tg
from erw.engine import valuation as v
from tests.unit.stage5.test_valuation_engine import INPUTS, forecast

VD = date(2026, 1, 1)


def bank(industry=None, **target):
    fcst = forecast()
    choice = mt.choose(mt.Facts(sic="6021", net_income=110.0, revenue=1000.0)).as_dict()
    inputs = {**INPUTS, "method": choice, "target": {"multiple": 1.5, **target}, "industry": industry or {}}
    return fcst, v.compute(fcst, inputs)


# ------------------------------------------------------------------ bank: CET1 excess capital, tangible book
def test_bank_inputs_ask_for_what_the_excess_capital_needs():
    choice = mt.choose(mt.Facts(sic="6021", net_income=110.0, revenue=1000.0))
    assert {"cet1_ratio", "cet1_target", "rwa", "tangible_book"} <= {i["key"] for i in choice.industry_inputs}
    generic = mt.choose(mt.Facts(sic="5331", net_income=110.0, revenue=1000.0))
    assert not generic.industry_inputs


def test_excess_capital_is_valued_at_face_value_not_at_the_multiple():
    _, plain = bank()
    _, out = bank({"cet1_ratio": 0.15, "cet1_target": 0.12, "rwa": 1000.0})
    pt, base = out["price_target"], plain["price_target"]
    xps = pt["excess_capital_per_share"]
    assert pt["excess_capital"] == pytest.approx(30.0) and xps > 0
    # multiple x (book - excess) + excess: lower than multiple x book when the multiple is above 1
    assert pt["equity_per_share"] == pytest.approx(1.5 * (pt["metric_ntm_at_target"] - xps) + xps)
    assert pt["equity_per_share"] == pytest.approx(base["equity_per_share"] - 0.5 * xps)
    assert "Excess capital" in pt["capital_note"]
    # the implied multiple and the sensitivity grid follow the same formula
    fcst = forecast()
    inp = v.merge_inputs({**INPUTS, "industry": {"cet1_ratio": 0.15, "cet1_target": 0.12, "rwa": 1000.0}})
    one = tg.price_target(fcst, inp, "p_b", 1.5, "base", VD, 12, False)
    assert tg.implied_multiple(one["equity_per_share"], fcst, inp, "p_b", VD, 12) == pytest.approx(1.5)
    grid = out["sensitivities"]["target_multiple_x_metric"]
    assert grid


def test_capital_shortfall_adds_nothing_and_says_so():
    _, plain = bank()
    _, out = bank({"cet1_ratio": 0.10, "cet1_target": 0.12, "rwa": 1000.0})
    pt = out["price_target"]
    assert "excess_capital_per_share" not in pt and "short of the target" in pt["capital_note"]
    assert pt["target"] == pytest.approx(plain["price_target"]["target"])
    _, part = bank({"cet1_ratio": 0.15})  # target and RWA missing: nothing to compute, nothing claimed
    assert "capital_note" not in part["price_target"]


def test_tangible_book_adds_a_p_tbv_cross_check():
    fcst, plain = bank()
    assert not any(c["method"] == "p_tbv" for c in plain["price_target"]["cross_checks"])
    s = tg.series(fcst)
    tbv = s["equity"][0] * 0.8
    _, out = bank({"tangible_book": tbv})
    row = next(c for c in out["price_target"]["cross_checks"] if c["method"] == "p_tbv")
    d = row["detail"]
    assert d["gap"] == pytest.approx(s["equity"][0] * 0.2)
    assert d["return"] == pytest.approx(s["net_income"][1] / tbv)  # ROTCE above ROE
    assert d["return"] > out["price_target"]["roe_fwd"]
    if row["value"] is not None:
        assert "ROTCE" in row["note"] and row["multiple"] == pytest.approx(d["multiple"])
        assert any(r.get("method") == "p_tbv" for r in out["football_field"])
    else:
        assert row["note"]
    assert v.is_fresh(out, fcst)


# ------------------------------------------------------------------ insurer: book ex-AOCI, reserves
def test_reserve_development_lowers_the_roe_behind_the_justified_multiple():
    fcst = forecast()
    choice = mt.choose(mt.Facts(sic="6331", net_income=110.0, revenue=1000.0)).as_dict()
    base_in = {**INPUTS, "method": choice, "target": {"multiple": 1.5}}
    plain = v.compute(fcst, base_in)["price_target"]
    s = tg.series(fcst)
    ind = {"reserve_development": 20.0, "book_ex_aoci": s["equity"][0] * 1.1}
    pt = v.compute(fcst, {**base_in, "industry": ind})["price_target"]
    tax = v._num(v.merge_inputs(base_in)["tax_rate"]) or 0.0
    assert pt["roe_underlying"] == pytest.approx(pt["roe_fwd"] - 20.0 * (1 - tax) / s["equity"][0], abs=1e-5)
    assert pt["justified_pb_reported"] == pytest.approx(plain["justified_pb"])
    if pt["justified_pb"] is not None and plain["justified_pb"] is not None:
        assert pt["justified_pb"] < plain["justified_pb"]
    assert "reserve development" in pt["roe_note"]
    row = next(c for c in pt["cross_checks"] if c["method"] == "p_b_ex_aoci")
    assert row["detail"]["gap"] == pytest.approx(-s["equity"][0] * 0.1)  # unrealised losses added back
    assert row["detail"]["return"] == pytest.approx(
        (s["net_income"][1] - 20.0 * (1 - tax)) / (s["equity"][0] * 1.1),
        abs=1e-5,
    )


# ------------------------------------------------------------------ REIT: gains on sale out of FFO
def test_gains_on_sale_come_out_of_ffo():
    fcst = forecast()
    inp = v.merge_inputs(INPUTS, fcst["schedules"]["base"])
    plain = tg.price_target(fcst, inp, "p_ffo", 15.0, "base", VD, 12, False)
    adj = tg.price_target(
        fcst, {**inp, "industry": {"gains_on_sale": 10.0}}, "p_ffo", 15.0, "base", VD, 12, False
    )
    sh = tg.series(fcst)["shares"][1]
    assert adj["metric_ntm_at_target"] < plain["metric_ntm_at_target"]
    assert plain["metric_ntm_at_target"] - adj["metric_ntm_at_target"] == pytest.approx(10.0 / sh, rel=0.05)
    assert "gains on property sales" in adj["ffo_adjustment"]
    # other methods do not read it
    pe = tg.price_target(
        fcst, {**inp, "industry": {"gains_on_sale": 10.0}}, "pe", 15.0, "base", VD, 12, False
    )
    assert pe["target"] == pytest.approx(
        tg.price_target(fcst, inp, "pe", 15.0, "base", VD, 12, False)["target"]
    )


# ------------------------------------------------------------------ cross-checks default to the peer median
def retail(target):
    fcst = forecast()
    choice = mt.choose(mt.facts_from({"business_map": {"industry_sic": "5331 Retail"}}, fcst)).as_dict()
    out = v.compute(fcst, {**INPUTS, "method": choice, "target": {"multiple": 20.0, **target}})
    return fcst, out, {c["method"]: c for c in out["price_target"]["cross_checks"]}


def test_cross_check_uses_the_peer_median_when_no_multiple_is_typed():
    med = {"ev_ebitda": {"median": 11.0, "n": 4, "source": "Bloomberg, 2026-11-20"}}
    fcst, out, rows = retail({"peer_medians": med})
    r = rows["ev_ebitda"]
    assert r["multiple"] == 11.0 and r["multiple_source"] == "peer median" and r["value"] is not None
    assert "median of 4 peers" in r["note"] and "Bloomberg" in r["note"]
    assert v.is_fresh(out, fcst)  # the medians are stored with the inputs
    _, _, typed = retail({"peer_medians": med, "cross_multiples": {"ev_ebitda": 12.0}})
    assert typed["ev_ebitda"]["multiple"] == 12.0 and typed["ev_ebitda"]["multiple_source"] == "entered"
    assert typed["ev_ebitda"]["value"] > r["value"]


def test_too_few_peers_never_fill_the_multiple():
    _, _, rows = retail({"peer_medians": {"ev_ebitda": {"median": 11.0, "n": 2}}})
    assert rows["ev_ebitda"].get("value") is None and "too few" in rows["ev_ebitda"]["note"]
    _, _, none = retail({})
    assert none["ev_ebitda"].get("value") is None and "no peer multiples" in none["ev_ebitda"]["note"]


def test_page_adds_medians_from_the_comps_and_recompute_is_stable():
    from app.pages import stage5_valuation as page

    fcst = forecast()
    choice = mt.choose(mt.facts_from({"business_map": {"industry_sic": "5331 Retail"}}, fcst)).as_dict()
    payload = v.compute(fcst, {**INPUTS, "method": choice, "target": {"multiple": 20.0}})
    comps = {
        "rows": [{"ticker": "AAA"}],
        "source": "FactSet, 2026-11-20",
        "stats": {"ev_ebitda": {"median": 10.0, "n": 3, "column": "ev_ebitda_ntm"}},
    }
    form = page.form_values(payload, fcst)
    new, _ = page.recompute(form, payload, fcst, None, {"comps": comps})
    assert new is not None
    r = next(c for c in new["price_target"]["cross_checks"] if c["method"] == "ev_ebitda")
    assert r["multiple"] == 10.0 and r["multiple_source"] == "peer median"
    assert new["inputs"]["target"]["peer_medians"]["ev_ebitda"]["n"] == 3
    # the form holds no typed multiple, so a second pass (comps now in the payload) changes nothing
    again, _ = page.recompute(page.form_values(new, fcst), new, fcst, None, None)
    assert again is None
    assert "peer median" in str(page.target_results(new))


# ------------------------------------------------------------------ broker price targets over time
HISTORY = {
    "Goldman Sachs": [
        {"report_date": "2026-03-01", "price_target": 150.0, "rating": "Buy", "doc_title": "GS initiation"},
        {
            "report_date": "2026-08-15",
            "price_target": 175.0,
            "prior_price_target": 150.0,
            "pt_action": "raise",
            "rating": "Buy",
            "doc_title": "GS Q2 note",
            "page": 1,
        },
    ],
    "Morgan Stanley": [{"report_date": "2026-06-10", "price_target": 140.0, "rating": "Equal-weight"}],
    "No target": [{"report_date": "2026-06-11", "price_target": None, "rating": "Hold"}],
    "Undated": [{"report_date": "", "price_target": 120.0}],
}
PRICES = {"points": [("2026-01-05", 100.0), ("2026-03-02", 110.0), ("2026-09-01", 130.0)], "source": "Yahoo"}


def test_broker_targets_keep_dated_targets_and_prices_since_the_first_note():
    from app.pages import stage5_valuation as page

    bt = page.broker_targets(HISTORY, PRICES)
    assert [n["broker"] for n in bt["notes"]] == ["Goldman Sachs", "Morgan Stanley", "Goldman Sachs"]
    assert [p[0] for p in bt["prices"]] == ["2026-03-02", "2026-09-01"] and bt["price_source"] == "Yahoo"
    assert page.broker_targets({"x": [{"report_date": "", "price_target": 1.0}]}) == {}
    assert page.broker_targets(None) == {}


def test_market_blocks_and_page_draw_the_history():
    from app.pages import stage5_valuation as page

    fcst = forecast()
    inherited = {"forecast": fcst, "brief": {"company": {"ticker": "NVDA"}}, "business": {}}
    m = page.market_blocks(inherited, [], None, [], None, HISTORY, PRICES)
    assert len(m["broker_targets"]["notes"]) == 3
    assert "broker_targets" not in page.market_blocks(inherited, [], None, [], None)
    choice = mt.choose(mt.Facts(sic="3674", net_income=110.0, revenue=1000.0)).as_dict()
    payload = {**v.compute(fcst, {**INPUTS, "method": choice, "target": {"multiple": 25.0}}), **m}
    view = str(page.results(payload))
    assert "Broker price targets over time" in view and "GS Q2 note, p. 1" in view
    assert "Morgan Stanley" in view
    old = v.compute(fcst, {**INPUTS, "method": choice, "target": {"multiple": 25.0}})
    assert "Broker price targets over time" not in str(page.results(old))
