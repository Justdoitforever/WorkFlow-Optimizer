"""The target decoder on synthetic reports: each target method, the labels, the typed inputs and the
failure paths (what cannot be read is reported and nothing is proposed for it)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from erw.engine import expectations as ex
from erw.ingest import kpi_vocab as kv
from erw.ingest import research_extract as rx
from erw.ingest import target_method as tm
from erw.services import target_decoder as td
from erw.services.target_decoder import estimates as es
from erw.services.target_decoder.labels import FILINGS, IMPLIED, STATED, YOURS
from tests.unit.target_decoder import synth

PE = "Valuation. Our $55 price target is based on 20x our FY2027 EPS estimate of $2.75."
EV_EBITDA = "Valuation. Our $50 price target is based on 11x FY2027E EV/EBITDA."
BLEND = (
    "Valuation. Our $52 price target is an equal-weighted blend of 20x FY2027E P/E and 11x FY2027E EV/EBITDA."
)
DCF = (
    "Valuation. Our $50 price target is derived from a discounted cash flow analysis using a WACC of "
    "9.0% and a terminal growth rate of 3.0%."
)
DCF_BLEND = (
    "Valuation. Our $50 price target is based on a 50/50 blend of our DCF (WACC of 9.0%, terminal growth "
    "of 3.0%) and 11x FY2027E EV/EBITDA."
)
SOTP = (
    "Valuation. Our $50 price target is based on a sum-of-the-parts analysis: Tools at $30 per share and "
    "Services at $20 per share."
)
CASH = "Valuation. Our $58 price target is based on 20x FY2027E EPS of $2.75 plus $3 per share of net cash."
LOST = (
    "Valuation. Our $50 price target is based on an EV/EBITDA multiple applied to our FY2027 EBITDA estimate."
)
NO_ESTIMATE = "Valuation. Our $50 price target is based on 15x FY2029E EV/FCF."
NO_METHOD = "We rate the shares Buy with a $50 price target. Demand remains healthy."


def decode(text: str, target: float | None, co: Any = None, ov: dict[str, Any] | None = None, **kw: Any):
    return td.decode(synth.report(text, target, **kw), co or synth.company(), ov, today=synth.TODAY)


def figures(d: dict[str, Any]) -> list[dict[str, Any]]:
    """Every labelled figure in a decode, wherever it sits."""
    out: list[dict[str, Any]] = []

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            if {"label", "value", "origin", "unit"} <= set(x):
                out.append(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(d)
    return out


# ------------------------------------------------------------------------------------ each target method
@pytest.mark.parametrize(
    ("text", "target", "kind", "rebuilt"),
    [
        (PE, 55.0, "multiple", 55.0),  # 20 x $2.75
        (EV_EBITDA, 50.0, "multiple", 49.4),  # (11 x 440 + 300 - 200) / 100
        (BLEND, 52.0, "blend", 52.2),  # half of each
        (SOTP, 50.0, "sotp", 50.0),
        (CASH, 58.0, "multiple", 58.0),  # 20 x $2.75 + $3
    ],
)
def test_a_stated_method_is_rebuilt_and_checked_against_the_printed_target(text, target, kind, rebuilt):
    d = decode(text, target)
    a = d["arithmetic"]
    assert a["kind"] == kind
    assert a["value"] == pytest.approx(rebuilt, abs=0.01)
    assert a["reproduced"] is True
    assert d["status"] == "decoded"
    assert a["diff"] == pytest.approx(rebuilt - target, abs=0.01)


def test_the_multiple_and_its_estimate_are_stated_with_page_and_quote():
    a = decode(PE, 55.0)["arithmetic"]
    c = a["components"][0]
    assert (c["method"], c["period"]) == ("P/E", "FY2027")
    assert c["multiple"]["value"] == 20.0
    assert c["multiple"]["origin"] == STATED and c["multiple"]["page"] == 1
    assert "20x" in c["multiple"]["quote"]
    assert c["estimate"]["value"] == 2.75 and c["estimate"]["origin"] == STATED


def test_an_enterprise_multiple_walks_to_equity_with_the_filed_balance_sheet():
    a = decode(EV_EBITDA, 50.0)["arithmetic"]
    assert a["balance"]["shares"]["origin"] == FILINGS
    assert a["balance"]["net_cash"]["value"] == pytest.approx(100.0)
    assert a["components"][0]["estimate"]["value"] == 440.0  # the report's own table row
    assert a["components"][0]["estimate"]["page"] == 2


def test_a_target_the_method_does_not_reproduce_says_by_how_much():
    d = decode(EV_EBITDA, 60.0)
    a = d["arithmetic"]
    assert a["reproduced"] is False and d["status"] == "partial"
    assert a["diff_pct"] == pytest.approx(49.4 / 60 - 1, abs=1e-4)
    assert "does not reproduce" in d["headline"]
    need = next(i for i in a["implied"] if i["key"] == "implied_multiple")
    assert need["origin"] == IMPLIED
    assert need["value"] == pytest.approx((60 * 100 - 100) / 440, abs=0.01)


def test_a_dcf_is_rebuilt_from_the_printed_cash_flows_and_the_stated_rates():
    d = decode(DCF, 50.0)
    a = d["arithmetic"]
    assert a["kind"] == "dcf"
    dcf = a["dcf"]
    assert dcf is not None and dcf["value"] == pytest.approx(a["value"])
    stated = {f["key"]: f for f in dcf["figures"]}
    assert stated["dcf.wacc"]["value"] == pytest.approx(0.09)
    assert stated["dcf.terminal_growth"]["value"] == pytest.approx(0.03)
    assert stated["dcf.wacc"]["origin"] == STATED
    assert [r["year"] for r in dcf["rows"]][:3] == ["FY2026", "FY2027", "FY2028"]
    assert a["reproduced"] is True


def test_a_dcf_blended_with_a_multiple_uses_the_stated_weights():
    a = decode(DCF_BLEND, 50.0)["arithmetic"]
    assert a["kind"] == "dcf_blend"
    assert a["components"][0]["weight"] == 0.5
    assert a["value"] == pytest.approx(0.5 * a["dcf"]["value"] + 0.5 * 49.4)


def test_a_dcf_without_printed_cash_flows_is_not_rebuilt():
    d = decode(DCF, 50.0, values=[v for v in synth.ESTIMATES if v["metric"] != "fcf"])
    a = d["arithmetic"]
    assert a["value"] is None and a["reproduced"] is None
    assert d["status"] == "partial"
    assert any("free cash flow" in m["why"].lower() for m in d["missing"])


# ------------------------------------------------------------------------------------ what could not be read
def test_a_multiple_that_cannot_be_read_is_not_guessed():
    d = decode(LOST, 50.0)
    a = d["arithmetic"]
    assert a["components"][0]["multiple"]["value"] is None
    assert a["value"] is None and a["reproduced"] is None
    assert d["status"] == "partial"
    assert [m["key"] for m in a["missing"]] == ["multiple.EV/EBITDA"]
    assert any("EV/EBITDA multiple" in u for u in d["unread"])
    # what the target needs is shown, as an implied figure and never as the analyst's
    need = a["implied"][0]
    assert need["origin"] == IMPLIED and need["value"] == pytest.approx(11.136, abs=0.01)
    assert "not the analyst's" in d["headline"]


def test_a_typed_multiple_completes_the_arithmetic_and_is_marked_as_the_users():
    d = decode(LOST, 50.0, ov={"multiple.EV/EBITDA": 11.0})
    a = d["arithmetic"]
    assert a["components"][0]["multiple"]["origin"] == YOURS
    assert a["value"] == pytest.approx(49.4) and a["reproduced"] is True
    assert d["overrides"] == {"multiple.EV/EBITDA": 11.0}
    assert "a figure you typed" in d["headline"]


def test_an_estimate_the_report_does_not_print_is_not_filled_in():
    d = decode(NO_ESTIMATE, 50.0)
    a = d["arithmetic"]
    assert a["components"][0]["estimate"]["value"] is None
    assert a["value"] is None
    need = next(i for i in a["implied"] if i["key"] == "implied_estimate")
    assert need["origin"] == IMPLIED
    assert need["value"] == pytest.approx((50 * 100 - 100) / 15, abs=0.01)  # the cash flow 15x needs


def test_a_target_with_no_stated_method_is_not_decoded():
    d = decode(NO_METHOD, 50.0)
    assert d["status"] == "not_decoded"
    assert d["arithmetic"]["kind"] == "unknown" and d["arithmetic"]["components"] == []
    assert any("valuation method" in u.lower() for u in d["unread"])
    # the multiples the target stands at on the report's own estimates: implied, for orientation only
    assert d["arithmetic"]["implied"]
    assert {i["origin"] for i in d["arithmetic"]["implied"]} == {IMPLIED}


def test_a_report_with_no_target_is_not_decoded_and_nothing_is_solved_for_it():
    d = decode("Sector update. Demand remains healthy across tool makers.", None)
    assert d["status"] == "not_decoded"
    assert "no price target" in d["headline"]
    assert d["arithmetic"]["target"]["value"] is None
    assert d["arithmetic"]["implied"] == []
    assert d["expectations"].get("at_target") is None
    assert d["expectations"]["at_price"] is not None  # the price can still be read


def test_where_the_shares_trade_is_not_taken_for_the_multiple_behind_the_target():
    text = (
        "Valuation. The shares currently trade at 14x FY2027E EV/EBITDA, and our $50 price target is based "
        "on 11x FY2027E EV/EBITDA."
    )
    d = decode(text, 50.0)
    comps = d["arithmetic"]["components"]
    assert [c["multiple"]["value"] for c in comps] == [11.0]
    assert any("trade" in f["label"] and f["value"] == 14.0 for f in d["read"])


def test_reader_kinds():
    assert tm.read([PE], {"price_target": 55.0}).kind == "multiple"
    assert tm.read([BLEND], {"price_target": 52.0}).kind == "blend"
    assert tm.read([DCF], {"price_target": 50.0}).kind == "dcf"
    assert tm.read([DCF_BLEND], {"price_target": 50.0}).kind == "dcf_blend"
    assert tm.read([SOTP], {"price_target": 50.0}).kind == "sotp"
    assert tm.read([NO_METHOD], {"price_target": 50.0}).kind == "unknown"
    r = tm.read([BLEND], {"price_target": 52.0})
    assert r.weights_stated and [c.weight for c in r.components] == [0.5, 0.5]


# ------------------------------------------------------------------------------------ labels
@pytest.mark.parametrize("text,target", [(PE, 55.0), (EV_EBITDA, 50.0), (DCF, 50.0), (LOST, 50.0)])
def test_every_figure_carries_its_origin_and_implied_is_never_stated(text, target):
    d = decode(text, target)
    figs = figures(d)
    assert figs
    for f in figs:
        assert f["origin"], f["label"]
        if f["origin"] == STATED and f["value"] is not None and f["label"] != "Valuation method":
            assert f["page"] or f["source"], f["label"]
        if "needs" in f["label"] or "implied" in f["label"].lower():
            assert f["origin"] != STATED, f["label"]


# ------------------------------------------------------------------------------------ implied expectations
def test_the_target_needs_a_longer_period_and_faster_growth_than_the_price():
    e = decode(EV_EBITDA, 50.0)["expectations"]
    assert e["applies"] is True
    ap, at = e["at_price"], e["at_target"]
    assert ap["per_share"] == 40.0
    assert e["target_today"]["origin"] == IMPLIED and e["target_today"]["value"] < 50.0
    assert at["period"]["status"] == ap["period"]["status"] == ex.OK
    assert at["period"]["years"] > ap["period"]["years"] > 0
    assert at["growth"]["value"] > ap["growth"]["value"]
    assert e["fixed_years"] == 10 and at["growth"]["years"] == 10
    # the drivers say where each came from: the report's estimates first, then the filed history
    assert e["paths"]["growth"][0]["value"] == pytest.approx(1610.0 / 1464.1 - 1, abs=1e-4)
    assert e["held"]


def test_the_value_at_the_implied_period_is_the_price():
    e = decode(EV_EBITDA, 50.0)["expectations"]
    dr = e["drivers"]
    d = ex.Drivers(
        sales0=dr["sales0"],
        growth=dr["growth"],
        margin=dr["margin"],
        cash_tax=dr["cash_tax"],
        fixed_rate=dr["fixed_rate"],
        wc_rate=dr["wc_rate"],
        cost_of_capital=dr["cost_of_capital"],
        base_margin=dr["base_margin"],
        continuing=ex.Continuing(**dr["continuing"]),
        nonoperating=dr["nonoperating"],
        debt=dr["debt"],
        shares=dr["shares"],
    )
    whole = e["at_price"]["period"]["whole_years"]
    lo = ex.value(d, whole - 1).shareholder_value / 100
    hi = ex.value(d, whole).shareholder_value / 100
    assert lo <= 40.0 <= hi


def test_the_cost_of_capital_sensitivity_is_one_point_either_side():
    e = decode(EV_EBITDA, 50.0)["expectations"]
    steps = [round(s["step"], 4) for s in e["sensitivity_target"]]
    assert -0.01 in steps and 0.01 in steps
    by = {round(s["step"], 4): s for s in e["sensitivity_target"]}
    assert by[-0.01]["period"] < by[0.01]["period"]  # a lower rate needs fewer years


def test_a_price_below_the_value_with_no_growth_is_said_so_not_solved():
    e = decode(EV_EBITDA, 50.0, co=synth.company(price=20.0))["expectations"]
    assert e["at_price"]["period"]["status"] == ex.BELOW_NO_GROWTH
    assert e["at_price"]["period"]["years"] is None


def test_a_target_that_thirty_years_cannot_reach_is_said_so():
    e = decode(EV_EBITDA, 400.0)["expectations"]
    p = e["at_target"]["period"]
    assert p["status"] == ex.BEYOND_MAX and p["years"] is None and p["max_years"] == 30


def test_without_a_cost_of_capital_the_expectations_are_not_run():
    co = synth.company(rates={}, rates_ok=False)
    d = decode(EV_EBITDA, 50.0, co=co)
    e = d["expectations"]
    assert e.get("at_price") is None and e.get("at_target") is None
    assert any(m["key"] == "cost_of_capital" for m in d["missing"])
    assert d["arithmetic"]["reproduced"] is True  # the analyst's arithmetic does not need it
    typed = decode(EV_EBITDA, 50.0, co=co, ov={"cost_of_capital": 0.08})["expectations"]
    assert typed["at_price"]["period"]["status"] == ex.OK
    assert next(f for f in typed["figures"] if f["key"] == "cost_of_capital")["origin"] == YOURS


def test_without_a_share_price_only_the_target_is_read():
    e = decode(EV_EBITDA, 50.0, co=synth.company(price=None))["expectations"]
    assert e.get("at_price") is None
    assert any(m["key"] == "share_price" for m in e["missing"])


def test_a_financial_company_gets_the_analysts_arithmetic_only():
    co = synth.company(
        enterprise_ok=False,
        enterprise_reason="This is a financial company (bank); the enterprise cash flow method does not "
        "describe it.",
        profile="bank",
    )
    d = decode(PE, 55.0, co=co)
    e = d["expectations"]
    assert e["applies"] is False and "financial company" in e["reason"]
    assert e.get("at_price") is None and e.get("at_target") is None
    assert d["arithmetic"]["reproduced"] is True


def test_flags_are_observations_with_evidence_not_a_call():
    d = decode(EV_EBITDA, 50.0)
    assert d["flags"]
    for f in d["flags"]:
        assert f["kind"] and f["text"]
        low = f["text"].lower()
        assert "buy" not in low.split() and "sell" not in low.split()


# ------------------------------------------------------------------------------------ estimates by period
def rows(metric: str) -> dict[int, dict[str, Any]]:
    return es.series(synth.ESTIMATES, metric)


def test_a_fiscal_year_estimate_is_the_table_row():
    f, why = es.for_period(rows("ebitda"), "FY2027", 12, synth.TODAY)
    assert f is not None and f.value == 440.0 and not why


def test_a_calendar_year_blends_two_fiscal_years_for_an_off_calendar_year_end():
    # a June year end: calendar 2026 is half of FY2026 and half of FY2027
    f, _ = es.for_period(rows("ebitda"), "CY2026", 6, synth.TODAY)
    assert f is not None and f.value == pytest.approx(0.5 * 390 + 0.5 * 440)


def test_the_next_twelve_months_blend_by_the_months_left_in_the_year():
    f, _ = es.for_period(rows("ebitda"), "NTM", 12, date(2026, 6, 30))
    assert f is not None and f.value == pytest.approx(0.5 * 390 + 0.5 * 440, rel=0.01)


def test_a_period_the_report_does_not_print_gives_nothing_and_says_why():
    f, why = es.for_period(rows("ebitda"), "FY2030", 12, synth.TODAY)
    assert f is None and "FY2030" in why


# ------------------------------------------------------------------------------------ stored reports
def store(base: Path, run_id: str, doc: dict[str, Any], doc_id: str, **kw: Any) -> None:
    folder = base / run_id
    folder.mkdir(parents=True, exist_ok=True)
    rec = {
        **doc,
        "doc_id": doc_id,
        "run_id": run_id,
        "sha256": doc_id,
        "added_at": "2026-06-16T00:00:00",
        "kpi_rules": kv.RULES_VERSION,
        "view_rules": rx.VIEW_RULES,
        **kw,
    }
    (folder / f"{doc_id}.json").write_text(json.dumps(rec), encoding="utf-8")


def test_reports_are_listed_by_ticker_across_runs_and_the_runless_store(tmp_path):
    store(tmp_path, "run_1", synth.report(PE, 55.0), "doc_a", broker="Alpha Research")
    store(tmp_path, td.store_id("nwt"), synth.report(EV_EBITDA, 50.0), "doc_b", broker="Beta Partners")
    store(tmp_path, "run_1", {**synth.report(PE, 55.0), "doc_type": "transcript"}, "doc_c")
    got = td.reports(tmp_path)
    assert list(got) == ["NWT"]
    assert {(r["broker"], r["has_run"]) for r in got["NWT"]} == {
        ("Alpha Research", True),
        ("Beta Partners", False),
    }


def test_typed_inputs_are_stored_per_report_and_unknown_keys_are_dropped(tmp_path):
    store(tmp_path, "run_1", synth.report(LOST, 50.0), "doc_a")
    saved = td.save_overrides("run_1", "doc_a", {"multiple.EV/EBITDA": 11, "nonsense": 3}, tmp_path)
    assert saved == {"multiple.EV/EBITDA": 11.0}
    assert td.load_overrides("run_1", "doc_a", tmp_path) == saved
    d = td.decode_document("run_1", "doc_a", td.Fetchers(today=synth.TODAY), tmp_path, co=synth.company())
    assert d is not None and d["arithmetic"]["reproduced"] is True
    assert td.save_overrides("run_1", "doc_a", {"multiple.EV/EBITDA": None}, tmp_path) == {}
    assert td.decode_document("run_1", "missing", base=tmp_path, co=synth.company()) is None


def test_side_by_side_has_one_row_per_report():
    ds = [decode(PE, 55.0), decode(LOST, 50.0), decode(NO_ESTIMATE, 50.0)]
    rows_ = td.side_by_side(ds)
    assert [r["status"] for r in rows_] == ["decoded", "partial", "partial"]
    assert rows_[0]["method"] == "20x P/E FY2027" and rows_[0]["reproduced"] is True
    assert rows_[0]["upside"] == pytest.approx(55 / 40 - 1)
    assert rows_[1]["implied_multiple"] == pytest.approx(11.136, abs=0.01)
    assert rows_[2]["implied_multiple"] is None  # an implied estimate is not a multiple
    assert rows_[2]["implied_estimate"]["value"] == pytest.approx(326.67, abs=0.01)
    assert all(r["period_target"] and r["period_price"] for r in rows_)
