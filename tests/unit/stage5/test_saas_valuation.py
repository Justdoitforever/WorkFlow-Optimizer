"""Software valuation by stage (erw.engine.saas_valuation, methods.software_stage, the weighted price
target), its exhibits (erw.exhibits.saas) and its report text and checks, on CRWD, SNOW, CRM and ADBE
companyfacts fixtures with synthetic peer sets. Banks, semis and retail keep their methods."""

from __future__ import annotations

import copy
from datetime import date, timedelta
from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage5_valuation import method_proposals
from erw.domain.models import StageId, StageInput
from erw.engine import methods as mt
from erw.engine import saas_valuation as sv
from erw.engine import target as tg
from erw.engine import valuation as val
from erw.exhibits import catalog
from erw.exhibits import saas as sx
from erw.exhibits.data import ReportData
from erw.ingest import terminal_export as te
from erw.services import report_checks as rc
from erw.services.report_draft import saas as saas_text
from erw.services.report_draft.writer import Writer
from tests.unit.stage5.saas_fixture import (
    GROWTH_PEERS,
    PRICE,
    VALUATION_DATE,
    business,
    forecast,
    history,
    peer_points,
)

NAMES = ("crwd", "snow", "crm", "adbe")


@pytest.fixture(scope="module")
def models() -> dict[str, dict[str, Any]]:
    return {n: forecast(n) for n in NAMES}


def choice(f: dict[str, Any], name: str) -> dict[str, Any]:
    return mt.choose(mt.facts_from(business(name), f)).as_dict()


def inputs(f: dict[str, Any], name: str, **target: Any) -> dict[str, Any]:
    b = f["schedules"]["base"]
    ch = choice(f, name)
    st = ch["stage"]
    t = {
        "method": st["primary"],
        "multiple": 9.0 if st["primary"] == "ev_sales" else 25.0,
        "weights": st["weights"],
        "fcf_basis": st["fcf_basis"],
        "earnings_basis": st["earnings_basis"],
        "peer_points": peer_points(),
        "cross_multiples": {"pe": 28.0},
        **target,
    }
    return {
        "share_price": {"value": PRICE[name], "date": VALUATION_DATE, "source": "test"},
        "valuation_date": VALUATION_DATE,
        "bridge": {"diluted_shares": b["diluted_shares"], "cash": b["cash"], "debt": b["debt"]},
        "method": ch,
        "target": t,
    }


@pytest.fixture(scope="module")
def valued(models: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {n: val.compute(models[n], inputs(models[n], n)) for n in NAMES}


# ------------------------------------------------------------------ stage and methods
@pytest.mark.parametrize("name", ["crwd", "snow"])
def test_unprofitable_growth_software_gets_ev_ntm_revenue_and_dcf(models, name: str) -> None:
    ch = choice(models[name], name)
    st = ch["stage"]
    assert st["id"] == "growth_unprofitable" and st["label"] == "High growth, not yet profitable"
    assert (
        ch["primary"]["method"] == "ev_sales" and ch["primary"]["label"] == "EV/NTM revenue, against growth"
    )
    assert st["weights"] == {"ev_sales": 0.6, "dcf": 0.4}
    assert "pe" in {e["method"] for e in ch["excluded"]}
    assert "GAAP operating margin -" in st["reason"] and "EV/NTM revenue, against growth 60%" in st["reason"]


@pytest.mark.parametrize("name", ["crm", "adbe"])
def test_scaled_profitable_software_gets_ev_fcf_non_gaap_pe_and_dcf(models, name: str) -> None:
    ch = choice(models[name], name)
    st = ch["stage"]
    assert st["id"] == "scaled_profitable"
    assert ch["primary"]["method"] == "ev_fcf"
    assert st["weights"] == {"ev_fcf": 0.4, "pe": 0.3, "dcf": 0.3}
    assert st["earnings_basis"] == "non_gaap" and st["fcf_basis"] == "pre_sbc"
    labels = {c["method"]: c["label"] for c in ch["cross_checks"]}
    assert labels["pe"] == "P/E on non-GAAP EPS" and labels["dcf"] == "DCF (SBC as a cost)"


@pytest.mark.parametrize(
    "sic,primary",
    [("6021 National Commercial Banks", "p_b"), ("3674 Semiconductors", "pe"), ("5331 Variety Stores", "pe")],
)
def test_banks_semis_and_retail_keep_their_methods(models, sic: str, primary: str) -> None:
    f = mt.facts_from({"business_map": {"industry_sic": sic}}, models["crm"])
    ch = mt.choose(f)
    assert ch.primary["method"] == primary and ch.stage is None
    assert "stage" not in ch.as_dict()


def test_internet_platforms_are_not_given_saas_stages(models) -> None:
    f = mt.facts_from({"business_map": {"industry_sic": "7370 Computer Programming"}}, models["crm"])
    assert mt.software_stage(f) is None  # 7370 is the internet-platforms module: no valuation stages


# ------------------------------------------------------------------ NTM multiples
def test_ntm_revenue_comes_from_the_quarterly_forecast_with_its_source(models, valued) -> None:
    f = models["crwd"]
    rows = f["schedules"]["quarters"]["base"]["rows"]
    c = valued["crwd"]["saas"]["company_ntm"]
    assert c["revenue"] == pytest.approx(sum(r["revenue"] for r in rows[:4]))
    assert (
        c["revenue_source"]
        == f"our quarterly forecast, {rows[0]['quarter']}E to {rows[3]['quarter']}E (Stage 4)"
    )
    assert c["revenue_ltm_source"].startswith("reported, Q")
    assert c["growth"] == pytest.approx(c["revenue"] / c["revenue_ltm"] - 1, abs=1e-4)
    assert c["ev_ntm_revenue"] == pytest.approx(c["ev"] / c["revenue"])
    # FCF before SBC is the peers' basis; after SBC is lower by the NTM SBC
    assert c["fcf_pre_sbc"] - c["fcf_after_sbc"] == pytest.approx(c["sbc"])
    assert c["ev_source"].startswith(f"share price {PRICE['crwd']:,.2f} on {VALUATION_DATE}")


def test_no_share_price_gives_no_ev_multiple(models) -> None:
    inp = inputs(models["crm"], "crm")
    inp["share_price"] = {"value": None}
    c = sv.company_ntm(models["crm"], val.merge_inputs(inp, models["crm"]["schedules"]["base"]))
    assert "ev" not in c and "ev_ntm_revenue" not in c
    assert c["revenue"] is not None


def test_peer_points_carry_basis_and_source() -> None:
    comps = {
        "source": "Bloomberg as of 2026-12-08",
        "as_of": "2026-12-08",
        "rows": [
            {
                "ticker": "AAA",
                "ev_sales_ntm": 12.0,
                "revenue_growth_ntm": 0.25,
                "fcf_margin_ntm": 0.3,
                "in_stats": True,
            },
            {
                "ticker": "BBB",
                "ev_sales_ntm": 4.0,
                "trailing_cols": ["ev_sales_ntm"],
                "revenue_growth": 0.1,
                "fcf_margin": 0.2,
            },
            {"ticker": "CCC", "ev_sales_ntm": 9.0, "in_stats": False},
        ],
    }
    pts = sv.peer_points(comps)
    assert [p["ticker"] for p in pts] == ["AAA", "BBB"]  # a competitor kept out of the median is out here too
    assert pts[0]["ev_sales_basis"] == "NTM" and pts[0]["growth_ntm"] == 0.25
    assert pts[1]["ev_sales_basis"] == "trailing" and pts[1]["growth_trailing"] == 0.1
    assert pts[1]["fcf_margin_basis"] == "trailing"


# ------------------------------------------------------------------ growth-adjusted valuation
def test_regression_reads_the_company_off_the_line(valued) -> None:
    reg = valued["crwd"]["saas"]["regression"]
    assert reg["usable"] and reg["n"] == 7 and reg["r2"] > 0.9
    f = reg["fits"][reg["x"]]
    assert reg["implied"] == pytest.approx(f["intercept"] + f["slope"] * f["x0"], abs=1e-3)
    assert "7 peers, R²" in reg["reason"]


def test_too_few_peers_or_a_poor_fit_is_shown_not_used(models) -> None:
    c = sv.company_ntm(models["crwd"], val.merge_inputs(inputs(models["crwd"], "crwd"), {}))
    few = sv.growth_adjusted(peer_points(GROWTH_PEERS[:4]), c)
    assert (
        not few["usable"] and "only 4 peers" in few["reason"] and few["reason"].startswith("Shown, not used")
    )
    noisy = [
        (t, evs, g, m, evf, s)
        for (t, _e, g, m, evf, s), evs in zip(GROWTH_PEERS, (4, 18, 5, 15, 6, 14, 5), strict=True)
    ]
    poor = sv.growth_adjusted(peer_points(noisy), c)
    assert not poor["usable"] and "the fit is poor" in poor["reason"]


def test_trailing_multiples_are_never_the_main_method(models) -> None:
    c = sv.company_ntm(models["crwd"], val.merge_inputs(inputs(models["crwd"], "crwd"), {}))
    pts = peer_points()
    pts[0]["ev_sales_basis"] = "trailing"
    reg = sv.growth_adjusted(pts, c)
    assert not reg["usable"] and "trailing for AAA" in reg["reason"]


def test_no_peers_means_no_fit_and_says_so(models) -> None:
    c = sv.company_ntm(models["crwd"], val.merge_inputs(inputs(models["crwd"], "crwd"), {}))
    reg = sv.growth_adjusted([], c)
    assert reg == {**reg, "usable": False} and "No peer has revenue growth" in reg["reason"]
    assert "implied" not in reg


# ------------------------------------------------------------------ SaaS DCF
def test_high_growth_dcf_fades_over_ten_years_to_mature_peer_margins(valued) -> None:
    d = valued["crwd"]["saas"]["dcf"]["base"]
    assert d["explicit_years"] == 5 and d["fade_years"] == 5 and len(d["rows"]) == 10
    tm = d["terminal_margin"]
    assert tm["value"] == pytest.approx(0.28 - 0.08)  # mature peers' median FCF margin less their SBC
    assert tm["peers"] == ["EEE", "FFF", "GGG"]
    assert d["rows"][-1]["fcf_margin"] == pytest.approx(tm["value"])
    assert d["per_share"] > 0 and d["treatment"] == "deduct" and d["new_shares"] == 0


def test_scaled_company_dcf_keeps_the_model_years(valued) -> None:
    d = valued["adbe"]["saas"]["dcf"]["base"]
    assert d["fade_years"] == 0 and len(d["rows"]) == 5
    assert "below 15%" in d["fade_note"]


def test_sbc_is_counted_once_either_way(models) -> None:
    f = models["crm"]
    deduct = val.compute(f, inputs(f, "crm"))
    inp = inputs(f, "crm")
    inp["saas"] = {"sbc_treatment": "dilute"}
    dilute = val.compute(f, inp)
    a, b = deduct["saas"]["dcf"]["base"], dilute["saas"]["dcf"]["base"]
    assert a["new_shares"] == 0 and a["shares"] == pytest.approx(f["schedules"]["base"]["diluted_shares"])
    assert b["new_shares"] > 0 and b["shares"] > a["shares"]
    # dilute: forecast-year cash flow before SBC = after SBC + SBC
    assert b["rows"][0]["fcf"] == pytest.approx(a["rows"][0]["fcf"] + a["rows"][0]["sbc"])
    for out in (deduct, dilute):
        chk = next(c for c in out["checks"] if c["name"] == "SaaS DCF counts SBC once")
        assert chk["status"] == "pass"


def test_without_mature_peers_a_high_growth_dcf_has_no_terminal_margin_and_says_so(models) -> None:
    # all growing 16%+: holding the last forecast year's margin would value a company still scaling on a
    # margin it has not reached; the DCF waits for a terminal margin and names what is missing
    f = models["crwd"]
    out = val.compute(f, inputs(f, "crwd", peer_points=peer_points(GROWTH_PEERS[:4])))
    d = out["saas"]["dcf"]["base"]
    assert d.get("per_share") is None and d["terminal_margin"]["value"] is None
    assert "no terminal margin: 0 mature peers" in d["note"] and "at least 3 needed" in d["note"]
    assert "saas_dcf_margin_x_growth" not in out.get("sensitivities", {})
    # nor does the general five-year DCF stand in for it in the price target
    row = next(r for r in out["price_target"]["cross_checks"] if r["method"] == "dcf")
    assert row.get("value") is None and "no terminal margin" in row["note"]
    assert all(w["method"] != "dcf" for w in out["price_target"].get("weights") or [])
    # an analyst's terminal margin values it
    inp = inputs(f, "crwd", peer_points=peer_points(GROWTH_PEERS[:4]))
    inp["saas"] = {"terminal_margin": 0.2}
    assert val.compute(f, inp)["saas"]["dcf"]["base"]["per_share"] > 0


@pytest.mark.parametrize("pts", [[], None])
def test_no_peers_read_means_no_terminal_margin(models, pts) -> None:
    # peers that could not be read (or none at all): no margin comes out of them
    f = models["crwd"]
    d = val.compute(f, inputs(f, "crwd", peer_points=pts))["saas"]["dcf"]["base"]
    assert d.get("per_share") is None and d["terminal_margin"]["value"] is None


def test_a_mature_peer_without_sbc_is_left_out_never_zero(models) -> None:
    pts = peer_points()
    eee = next(p for p in pts if p["ticker"] == "EEE")
    eee.pop("sbc_margin", None)
    tm = sv.terminal_margin(pts, {}, 0.01, 0.2, "FY2030E")
    assert tm["value"] is None and "left out, no SBC in their filings: EEE" in tm["source"]
    for p in pts:
        p["fcf_margin_basis"] = "trailing"
    pts.append({**eee, "ticker": "HHH", "sbc_margin": 0.08})
    tm = sv.terminal_margin(pts, {}, 0.01, 0.2, "FY2030E")
    assert tm["value"] is not None and "EEE" not in tm["peers"] and "HHH" in tm["peers"]
    assert "trailing, from the peers' latest 10-Ks" in tm["source"]


def test_dcf_sensitivity_to_terminal_margin_and_growth(valued) -> None:
    g = valued["crwd"]["sensitivities"]["saas_dcf_margin_x_growth"]["grid"]
    assert len(g) == 5 and all(len(r) == 5 for r in g.values())
    mid_col = [r[list(r)[2]] for r in g.values()]
    assert mid_col == sorted(mid_col)  # a higher terminal margin is worth more


# ------------------------------------------------------------------ the weighted price target
@pytest.mark.parametrize("name", NAMES)
def test_price_target_is_the_weighted_methods(valued, name: str) -> None:
    pt = valued[name]["price_target"]
    ws = pt["weights"]
    assert sum(w["weight"] for w in ws) == pytest.approx(1.0)
    assert pt["target"] == pytest.approx(sum(w["weight"] * w["value"] for w in ws))
    assert pt["weights_note"].startswith("Price target = ")
    chk = next(c for c in valued[name]["checks"] if c["name"] == "Price target equals its weighted methods")
    assert chk["status"] == "pass"
    dcf = next(w for w in ws if w["method"] == "dcf")
    assert dcf["value"] == pytest.approx(valued[name]["saas"]["dcf"]["base"]["per_share"])


def test_ev_fcf_is_on_fcf_before_sbc_and_labelled(valued) -> None:
    pt = valued["crm"]["price_target"]
    assert pt["metric"] == "fcf_pre_sbc" and pt["label"] == "EV/FCF (FCF before SBC, the peers' basis)"


def test_growth_company_label_is_ev_ntm_revenue(valued) -> None:
    pt = valued["snow"]["price_target"]
    assert pt["label"] == "EV/NTM revenue" and "60% EV/NTM revenue" in pt["weights_note"]


def test_a_weighted_method_without_a_value_is_left_out_and_said(models) -> None:
    f = models["crm"]
    out = val.compute(f, inputs(f, "crm", cross_multiples={}))  # no P/E multiple typed, no peer median
    pt = out["price_target"]
    assert [w["method"] for w in pt["weights"]] == ["ev_fcf", "dcf"]
    assert "Left out (no value yet): P/E on forward EPS" in pt["weights_note"]
    assert pt["target"] == pytest.approx(sum(w["weight"] * w["value"] for w in pt["weights"]))


def test_no_weights_keeps_the_primary_target(models) -> None:
    f = models["crm"]
    out = val.compute(f, inputs(f, "crm", weights={}))
    assert "weights" not in out["price_target"] and "primary_target" not in out["price_target"]


# ------------------------------------------------------------------ the agent
def test_agent_proposes_stage_weights_and_the_regression_multiple(models) -> None:
    f = models["crwd"]
    inherited = {"brief": {"company": {"ticker": "CRWD"}}, "business": business("crwd"), "forecast": f}
    base_inp = inputs(f, "crwd")
    cur = {k: v for k, v in base_inp.items() if k != "method"}
    cur["target"] = {"peer_points": peer_points()}
    ctx = AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited=inherited, user_inputs=[]),
        current_payload={"inputs": cur},
    )
    props = method_proposals(ctx, cur)
    tgt = next(p for p in props if p.target_path == "inputs.target").proposed_value
    assert tgt["method"] == "ev_sales" and tgt["weights"] == {"ev_sales": 0.6, "dcf": 0.4}
    reg = val.compute(f, base_inp)["saas"]["regression"]
    assert tgt["multiple"] == pytest.approx(round(reg["implied"], 1))
    why = next(p for p in props if p.target_path == "inputs.target").rationale
    assert "peers' EV/NTM revenue line" in why and "High growth, not yet profitable" in why


# ------------------------------------------------------------------ exhibits
def data(f: dict[str, Any], v: dict[str, Any], ticker: str = "CRWD") -> ReportData:
    return ReportData(company=ticker, ticker=ticker, hist=history(ticker.lower()), forecast=f, valuation=v)


def test_valuation_exhibits_apply_with_peers_and_report_their_fit(models, valued) -> None:
    d = data(models["crwd"], valued["crwd"])
    keys = {c.key for c, _ in catalog.available(d)}
    assert {"saas_ev_ntm_growth", "saas_rule_of_40", "saas_margin_bridge"} <= keys
    b = catalog.build("saas_ev_ntm_growth", d)
    assert not b.missing and "across 7 peers" in b.takeaway and "R²" in b.units
    r = catalog.build("saas_rule_of_40", d)
    assert r.takeaway.startswith("Rule of 40 score of ")


def test_arr_and_retention_are_left_out_with_a_note_when_not_reported(models, valued) -> None:
    d = data(models["crwd"], valued["crwd"])
    gone = dict(sx.left_out(d))
    assert gone["ARR bridge"] == "the approved history has no ARR figure"
    assert "Net revenue retention and current RPO growth" in gone


def test_arr_bridge_and_retention_from_the_saas_template(models, valued) -> None:
    f = copy.deepcopy(models["crwd"])
    f["schedules"]["saas"] = {
        "arr": {
            "periods": ["FY2024", "FY2025", "FY2026", "FY2027E"],
            "opening": [2560.0, 3440.0, 4240.0, 5000.0],
            "new": [1000.0, 950.0, 900.0, 1000.0],
            "churn": [-120.0, -150.0, -140.0, -150.0],
            "closing": [3440.0, 4240.0, 5000.0, 5850.0],
            "reported": [True, True, True, False],
            "source": "company 10-K and earnings releases (Stage 3)",
        },
        "nrr": {"FY2024": {"value": 1.19}, "FY2025": {"value": 1.15}, "FY2026": {"value": 1.12}},
        "crpo": {"Q3 FY2025": 3900.0, "Q3 FY2026": 4600.0},
    }
    d = data(f, valued["crwd"])
    a = catalog.build("saas_arr_bridge", d)
    assert not a.missing and a.takeaway.startswith("Net new ARR of $850m in FY27E")
    r = catalog.build("saas_retention", d)
    assert "net revenue retention 112% in fy26" in r.takeaway.lower() and "+18% y/y" in r.takeaway
    assert sx.left_out(d) == []


def test_fcf_less_sbc_exhibit(models, valued) -> None:
    f = models["crm"]
    s = sx.fcf_sbc(data(f, valued["crm"], "CRM"))
    assert s and len(s["periods"]) == s["n_hist"] + 5
    for a, b in zip(s["pre"], s["after"], strict=True):
        assert b < a  # SBC is a cost every year


def test_margin_bridge_adds_up(models, valued) -> None:
    b = sx.margin_bridge(data(models["adbe"], valued["adbe"], "ADBE"))
    assert b["start"] + sum(v for _, v in b["steps"]) == pytest.approx(b["end"])


def test_no_saas_exhibit_for_a_company_valued_another_way(models) -> None:
    f = models["crm"]
    inp = inputs(f, "crm")
    inp["method"] = mt.choose(mt.facts_from({"business_map": {"industry_sic": "3674 Semis"}}, f)).as_dict()
    inp["target"] = {"method": "pe", "multiple": 20.0}
    v = val.compute(f, inp)
    assert "saas" not in v
    d = data(f, v, "CRM")
    assert not {c.key for c, _ in catalog.available(d)} & {
        "saas_rule_of_40",
        "saas_ev_ntm_growth",
        "saas_fcf_sbc",
    }
    assert sx.left_out(d) == []


# ------------------------------------------------------------------ report text and checks
def test_valuation_text_names_each_method_and_basis(models, valued) -> None:
    class C:
        def __init__(self, d: ReportData) -> None:
            self.d = d

        def r(self, *n: int) -> list[str]:
            return []

    w = Writer()
    saas_text.valuation_lines(C(data(models["crm"], valued["crm"], "CRM")), w)
    body = w.body()
    assert "our price target weights 40% EV/NTM FCF (FCF before SBC)" in body
    assert "EV/NTM revenue" in body and "[[chart:saas_rule_of_40]]" in body
    assert "Our DCF counts stock-based compensation as a cost" in body
    w2 = Writer()
    saas_text.estimates_lines(C(data(models["crm"], valued["crm"], "CRM")), w2)
    assert "[[chart:saas_fcf_sbc]]" in w2.body() and "Not shown, for lack of approved data" in w2.body()


def test_report_check_target_matches_the_methods(valued) -> None:
    v = valued["snow"]
    pt = v["price_target"]
    inherited = {StageId.VALUATION.key: v}
    good = {
        "price_target": round(pt["target"], 2),
        "sections": [
            {"id": "s5", "title": "Valuation", "body": "EV/NTM revenue against growth and our DCF."}
        ],
    }
    items = rc.method_items(good, inherited)
    assert [i.level for i in items] == ["pass"]
    bad = {
        "price_target": round(pt["primary_target"], 2),
        "sections": [{"id": "s5", "title": "Valuation", "body": "We use EV/Sales."}],
    }
    items = rc.method_items(bad, inherited)
    codes = {i.id for i in items}
    assert {"consistency.target_methods", "consistency.method_named", "consistency.multiple_basis"} <= codes
    tm = next(i for i in items if i.id == "consistency.target_methods")
    assert "primary method alone" in tm.text and tm.fix and tm.fix["value"] == round(pt["target"], 2)


# ------------------------------------------------------------------ terminal exports and peer filings
def test_terminal_ntm_growth_and_fcf_margin() -> None:
    p = te.fill_multiples(
        {"enterprise_value": 100.0, "revenue_ntm": 12.0, "revenue_ltm": 10.0, "fcf_ntm": -1.2}
    )
    assert p["revenue_growth_ntm"] == pytest.approx(0.2) and p["fcf_margin_ntm"] == pytest.approx(-0.1)
    q = te.fill_multiples({"revenue_ntm": 12.0})
    assert "revenue_growth_ntm" not in q or q["revenue_growth_ntm"] is None


def test_raw_terminal_layout_reads_ltm_revenue() -> None:
    from erw.ingest import terminal_tables as tt

    headers = ["Ticker", "EV/Sales NTM", "Revenue NTM", "Revenue LTM", "EV/EBITDA LTM"]
    out = tt.read_peers([headers, ["AAA US", "10.0", "1200", "1000", "30"]])
    row = out.peers[0]
    assert row["revenue_ltm"] == pytest.approx(1000) and row["revenue_ntm"] == pytest.approx(1200)
    assert any("EV/EBITDA LTM" in u for u in out.unread)  # trailing multiples still kept out


def test_ltm_revenue_is_time_weighted_when_the_valuation_date_is_past_the_reported_year(models) -> None:
    """NTM growth against a fiscal year that ended long before the valuation date would count more than a
    year of growth: without the current year's quarters the LTM is time-weighted over the model's years."""
    f = copy.deepcopy(models["crm"])
    f["schedules"].pop("current_year", None)
    f["schedules"].pop("quarters", None)
    inp = val.merge_inputs(inputs(f, "crm"), {})
    e0 = date.fromisoformat(f["schedules"]["base"]["fy_end"])
    late = sv.company_ntm(f, inp, e0 + timedelta(days=300))
    s = tg.series(f, "base", e0)
    assert s["revenue"][0] < late["revenue_ltm"] < s["revenue"][1]
    assert "time-weighted to the 12 months to" in late["revenue_ltm_source"]
    assert late["growth"] == pytest.approx(late["revenue"] / late["revenue_ltm"] - 1, abs=1e-4)
    near = sv.company_ntm(f, inp, e0 + timedelta(days=30))
    assert near["revenue_ltm"] == s["revenue"][0] and near["revenue_ltm_source"].startswith("reported, FY")


def test_one_peer_reads_in_the_singular_and_trailing_growth_is_not_called_missing(models) -> None:
    c = sv.company_ntm(models["crwd"], val.merge_inputs(inputs(models["crwd"], "crwd"), {}))
    one = sv.growth_adjusted(peer_points(GROWTH_PEERS[:1]), c)
    assert "only 1 peer has both figures" in one["reason"]
    trailing = [
        {**p, "growth_ntm": None, "growth_trailing": p["growth_ntm"], "ev_sales_basis": "trailing"}
        for p in peer_points()
    ]
    t = sv.growth_adjusted(trailing, c)
    assert not t["usable"] and "growth or FCF margin is missing" not in t["reason"]


def test_exhibits_read_the_saas_template_statement_block(models, valued) -> None:
    """The Stage 4 SaaS template (session saas-template) writes ``statements[case]["saas"]``: the ARR bridge
    reads its roll-forward; a single reported NRR year leaves the Stage 3 KPI history in charge."""
    f = copy.deepcopy(models["crwd"])
    st = f["statements"]["base"]
    n = len(st["periods"])
    ending = [4000.0 + 900.0 * i for i in range(n)]
    st["saas"] = {
        "arr": {
            "beginning": [None, *ending[:-1]],
            "ending": ending,
            "net_new": [None] + [900.0] * (n - 1),
            "nrr": [1.12] + [1.1] * (n - 1),
        },
        "rpo": {"crpo": [4600.0] + [None] * (n - 1)},
    }
    d = data(f, valued["crwd"])
    a = sx.arr_rows(d)
    assert a["closing"] == ending and a["n_hist"] == 1 and "SaaS template" in a["source"]
    assert catalog.build("saas_arr_bridge", d).takeaway.startswith("Net new ARR of $900m")
    assert sx.retention(d)["nrr"] == []  # one reported year, no KPI history: no trend, never the forecast


def test_template_reported_years_give_the_retention_trend_and_arr_history(models, valued) -> None:
    """``schedules.base.saas`` holds the reported KPI years: they give NRR and cRPO a trend and put the
    reported ARR year ends ahead of the template's roll-forward."""
    f = copy.deepcopy(models["crwd"])
    st = f["statements"]["base"]
    n = len(st["periods"])
    ending = [4000.0 + 900.0 * i for i in range(n)]
    st["saas"] = {"arr": {"ending": ending, "net_new": [None] + [900.0] * (n - 1)}}
    f["schedules"]["base"]["saas"] = {
        "arr": {"label": "ARR", "by_year": {"FY2024": 2600.0, "FY2025": 3300.0}},
        "nrr": {"label": "Net retention", "by_year": {"FY2024": 1.19, "FY2025": 1.15, "FY2026": 1.12}},
    }
    d = data(f, valued["crwd"])
    assert [p for p, _ in sx.retention(d)["nrr"]] == ["FY2024", "FY2025", "FY2026"]
    a = sx.arr_rows(d)
    assert a["n_hist"] == 3 and a["closing"][:3] == [2600.0, 3300.0, 4000.0]
    assert a["net_new"][:3] == [None, 700.0, 700.0]


def test_the_stage4_saas_template_feeds_the_valuation_and_its_exhibits() -> None:
    """End to end on the Stage 4 SaaS template's own payload (session saas-template): ARR from its
    roll-forward (CRWD, led by the next forecast year), NRR from its reported years (SNOW), cRPO growth
    (CRM); the price target equals its weighted methods and the DCF counts SBC once."""
    from tests.unit.engine.test_saas_model import _model

    for name, key, start in (
        ("crwd", "saas_arr_bridge", "Net new ARR of "),
        ("snow", "saas_retention", "Net revenue retention "),
        ("crm", "saas_retention", "Current RPO "),
    ):
        f = _model(name)
        assert f["statements"]["base"].get("template") == "saas"
        v = val.compute(f, inputs(f, name))
        failing = {c["name"] for c in v["checks"] if c.get("status") == "fail"}
        assert not failing & {"Price target equals its weighted methods", "SaaS DCF counts SBC once"}
        d = data(f, v, name.upper())
        assert key in {c.key for c, _ in catalog.available(d)}
        lead = catalog.build(key, d).takeaway
        assert lead.startswith(start)
        if key == "saas_arr_bridge":
            a = sx.arr_rows(d)
            assert a["periods"][a["n_hist"]] in lead  # the next forecast year, not the last


def test_the_target_label_names_only_the_methods_that_make_it(models) -> None:
    # EV/Sales without a multiple is left out: the target is the DCF alone and is never called EV/NTM revenue
    from erw.services import scorecard

    f = models["crwd"]
    inp = inputs(f, "crwd", multiple=None)
    inp["saas"] = {"terminal_margin": 0.2}
    out = val.compute(f, inp)
    assert [w["method"] for w in out["price_target"]["weights"]] == ["dcf"]
    label = scorecard.price_target_label(out)
    assert label.startswith("DCF") and "EV/NTM revenue" not in label
    both = val.compute(f, {**inputs(f, "crwd"), "saas": {"terminal_margin": 0.2}})
    label2 = scorecard.price_target_label(both)
    assert label2.startswith("60% 9.0x EV/NTM revenue + 40% DCF"), label2
