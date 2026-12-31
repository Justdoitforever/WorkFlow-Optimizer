"""The industry builds of the general model (premiums and float, AUM roll-forward, rate base, production
with decline, same-property growth, marketed products plus pipeline) and the model guide that offers
them. Synthetic companies only; nothing here is a real company's figure."""

from __future__ import annotations

from typing import Any

import pytest

from erw.agents import stage4_drivers as sd
from erw.engine import driver_tree as dt
from erw.engine import gap_audit, model_guide
from erw.engine import methods as mt
from erw.ingest import industry_library as il
from tests.unit.stage4.test_driver_tree import accept, company, flow, propose, stock

YEARS = (2021, 2022, 2023, 2024, 2025)
PERIODS = ["FY2026E", "FY2027E", "FY2028E"]


def kpi(key: str, label: str, values: dict[int, float], unit: str = "USD") -> list[dict[str, Any]]:
    return flow(
        f"user.segments.kpi.{key}",
        values,
        statement="segments",
        line_label=label,
        unit=unit,
        scale=1_000_000 if unit == "USD" else 1,
    )


def insurer(nii: bool = True, combined: dict[int, float] | None = None) -> list[dict[str, Any]]:
    """An insurer: premiums + investment income + a little other revenue; no gross profit line."""
    prem = {2021: 800.0, 2022: 860.0, 2023: 930.0, 2024: 1000.0, 2025: 1080.0}
    inv = {2021: 900.0, 2022: 950.0, 2023: 1000.0, 2024: 1100.0, 2025: 1200.0}
    income = {2021: 30.0, 2022: 37.0, 2023: 39.0, 2024: 42.0, 2025: 46.0}
    revenue = {y: prem[y] + income[y] + 10.0 for y in YEARS}
    facts = company(revenue, gross=False)
    facts += flow(
        "co.segments.filed.PremiumsEarnedNet", prem, statement="segments", line_label="Net premiums earned"
    )
    facts += [
        {**f, "line_item": "co.balance.us-gaap.investments", "statement": "balance"} for f in stock("x", inv)
    ]
    if nii:
        facts += flow(
            "co.segments.filed.NetInvestmentIncome",
            income,
            statement="segments",
            line_label="Net investment income",
        )
    if combined:
        facts += kpi("combined_ratio", "Combined ratio", combined, unit="%")
    return facts


def tree_of(trees: list, pattern: str | None = None) -> dict[str, Any]:
    builds = [p.proposed_value for p in trees if p.target_path.startswith("schedules.driver_trees.")]
    return next(t for t in builds if pattern is None or t["pattern"] == pattern)


def base_row(out: dict, driver: str) -> dict[str, Any]:
    return next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == driver)


# ------------------------------------------------------------------ the guides are consistent data
def test_every_guide_names_builds_methods_and_measures_that_exist():
    kinds = {k for k, _rx, _m in dt.KPI_KINDS} | {"components", ""}
    module_ids = {m.id for m in il.modules()}
    for mid in il.guided_modules():
        g = il.model_guide(mid)
        assert mid in module_ids and not g["generic"], mid
        assert g["summary"] and g["build"]["label"], mid
        assert all(p in dt.PATTERNS for p in g["build"]["patterns"]), mid
        val = g["valuation"]
        for key in [
            val.get("primary"),
            *val.get("cross", []),
            *[e["method"] for e in val.get("excluded", [])],
        ]:
            assert not key or key in mt.METHODS, (mid, key)
        measures = {m["key"] for m in il.module_by_id(mid).measures} | {f["key"] for f in il.families()}
        for n in g["needs"]:
            assert n["kind"] in kinds, (mid, n)
            assert n["label"] and n["where"], (mid, n)
            assert not n["measure"] or n["measure"] in measures, (mid, n)
            # a figure a build starts from must be one the build can find
            if n["required"]:
                assert n["kind"], (mid, n)


def test_a_module_without_a_guide_says_no_industry_build_exists():
    g = il.model_guide("airlines")
    assert g["generic"] and g["module"] == "airlines"
    assert "No industry build exists" in g["summary"] and g["limits"]


@pytest.mark.parametrize(
    ("module", "sic"),
    [
        ("insurance", "6331"),
        ("reits", "6798"),
        ("oil_gas_ep", "1311"),
        ("utilities", "4911"),
        ("pharma_biotech", "2834"),
        ("asset_managers", "6282"),
    ],
)
def test_the_guide_and_the_stage5_method_choice_agree(module: str, sic: str):
    """The guide tells the analyst how the industry is valued; Stage 5 proposes the method. One answer."""
    assert il.module_for_sic(sic).id == module
    f = mt.Facts(sic=sic, revenue=1000.0, net_income=120.0, operating_income=180.0, fwd_net_income=130.0)
    choice = mt.choose(f)
    val = il.model_guide(module)["valuation"]
    assert choice.primary["method"] == val["primary"]
    assert {c["method"] for c in choice.cross_checks} >= set(val["cross"])
    assert {e["method"] for e in choice.excluded} == {e["method"] for e in val["excluded"]}
    assert choice.as_dict()["industry"] == {"module": module, "how": f"SEC SIC code {sic}"}


# ------------------------------------------------------------------ recognising the industry
def test_an_unknown_industry_is_said_and_no_industry_is_named():
    """No SIC code read and no Stage 2 industry: nothing is suggested, and 'could not tell' is not turned
    into 'a general company'."""
    g = model_guide.resolve({}, [], None)
    assert g["known"] is False and g["module"] == "" and g["label"] == ""
    assert "not known" in g["how"] and "build" not in g
    assert model_guide.build_note(g) == model_guide.UNKNOWN
    assert mt.choose(mt.Facts()).as_dict().get("industry") is None


def test_a_sic_code_no_module_covers_gets_the_generic_guide_with_the_reason():
    g = model_guide.resolve({"industry_sic": "9995 Non-operating establishments"}, [], None)
    assert g["known"] and g["generic"] and "no industry of the library covers" in g["how"]
    assert "no industry build exists" in model_guide.build_note(g)


def test_the_guide_says_what_stage3_has_and_where_to_find_the_rest():
    g = model_guide.resolve({"industry_pack_id": "insurance"}, insurer(nii=False), None)
    assert not g["ready"] and [n["label"] for n in g["missing"]] == ["Net investment income"]
    have = {n["label"]: n["have"] for n in g["needs"]}
    assert have == {
        "Net premiums earned": True,
        "Total investments": True,
        "Net investment income": False,
        "Combined ratio": False,
    }
    note = model_guide.build_note(g)
    assert "cannot start yet" in note and "Net investment income (Income statement" in note
    assert model_guide.resolve({"industry_pack_id": "insurance"}, insurer(), None)["ready"]
    # Stage 3 not read: nothing is marked present or missing
    blind = model_guide.resolve({"industry_pack_id": "insurance"}, None, None)
    assert blind["stage3"] is False and blind["missing"] == [] and not blind["ready"]


# ------------------------------------------------------------------ insurance
def test_the_insurance_build_starts_from_filed_premiums_investments_and_investment_income():
    payload, trees = propose(insurer(), {"industry_pack_id": "insurance"})
    t = tree_of(trees)
    assert t["pattern"] == "premiums_float"
    r = dt.run(t, "base", payload["schedules"]["base"]["periods"])
    assert r.complete
    nodes = {n["key"]: n for n in t["nodes"]}
    # the base year adds up to the reported revenue: premiums + investment income + the rest
    assert nodes["premiums"]["base"] == 1080.0 and nodes["other_revenue"]["base"] == pytest.approx(10.0)
    assert nodes["investment_yield"]["base"] == pytest.approx(46.0 / 1150.0)
    out = accept(payload, trees)
    assert base_row(out, "revenue_growth")["method"].startswith("Driver tree: Premiums + investment income")


def test_without_investment_income_the_insurance_build_is_not_proposed():
    """A source the build needs is missing: no premiums build, no invented yield; the note says what."""
    from erw.agents.base import AgentContext
    from erw.domain.models import StageId, StageInput

    facts = insurer(nii=False)
    payload, trees = propose(facts, {"industry_pack_id": "insurance"})
    assert tree_of(trees)["pattern"] != "premiums_float"
    inp = StageInput(inherited={"history": {"facts": facts}, "business": {"industry_pack_id": "insurance"}})
    ctx = AgentContext(run_id="", stage=StageId.FORECAST, input=inp, current_payload=payload)
    sd.DriverTreeAgent().propose(ctx)
    assert any("cannot start yet" in n and "Net investment income" in n for n in ctx.notes)


def test_a_combined_ratio_drives_the_margin_and_none_leaves_it_alone():
    cr = {2021: 97.0, 2022: 96.0, 2023: 95.0, 2024: 94.0, 2025: 93.0}
    payload, trees = propose(insurer(combined=cr), {"industry_pack_id": "insurance"})
    t = tree_of(trees, "premiums_float")
    nodes = {n["key"]: n for n in t["nodes"]}
    # percent as filed becomes a fraction; the default is the 3-year average, never one good year held
    assert nodes["combined_ratio"]["base"] == pytest.approx(0.93)
    first = nodes["combined_ratio"]["values"]["base"]["FY2026E"]
    assert first == pytest.approx(0.94) and "3-yr average" in nodes["combined_ratio"]["method"]
    out = accept(payload, trees)
    row = base_row(out, "ebit_margin")
    assert row["method"].startswith("Driver tree: Premiums + investment income")
    assert "base-year gap" in row["rationale"]
    # no combined ratio in Stage 3: the build still gives revenue, and the margin row is not touched
    payload2, trees2 = propose(insurer(), {"industry_pack_id": "insurance"})
    before = base_row(payload2, "ebit_margin")
    after = base_row(accept(payload2, trees2), "ebit_margin")
    assert not after["method"].startswith("Driver tree") and after["values"] == before["values"]


def test_the_premiums_build_is_never_proposed_for_one_segment():
    tree = dt.new_tree("k", "seg:x", "Personal lines", "FY2025", 500.0, {})
    assert "premiums_float" in dt.WHOLE_COMPANY
    assert dt.build_margin({"revenue": 1000.0}, [tree], "base", PERIODS) is None


# ------------------------------------------------------------------ asset managers
def _manager(flows: bool = True, years: tuple[int, ...] = YEARS) -> list[dict[str, Any]]:
    aum = {2021: 1000.0, 2022: 950.0, 2023: 1100.0, 2024: 1250.0, 2025: 1400.0}
    net = {2021: 30.0, 2022: 20.0, 2023: 40.0, 2024: 50.0, 2025: 60.0}
    revenue = {y: aum[y] * 0.004 for y in years}
    facts = company(revenue, gross=False)
    facts += [
        {
            **f,
            "line_item": "user.segments.kpi.aum",
            "statement": "segments",
            "line_label": "Assets under management",
        }
        for f in stock("x", {y: aum[y] for y in years})
    ]
    if flows:
        facts += kpi("net_flows", "Net flows", {y: net[y] for y in years})
    return facts


def test_aum_rolls_forward_with_flows_and_the_average_market_movement():
    payload, trees = propose(_manager(), {"industry_pack_id": "asset_managers"})
    t = tree_of(trees)
    assert t["pattern"] == "aum_flows"
    nodes = {n["key"]: n for n in t["nodes"]}
    assert nodes["net_flow_rate"]["base"] == pytest.approx(60.0 / 1250.0)
    # market movement = what is left of the change in AUM after flows; the default is its average
    moves = [
        (950 - 1000 - 20) / 1000,
        (1100 - 950 - 40) / 950,
        (1250 - 1100 - 50) / 1100,
        (1400 - 1250 - 60) / 1250,
    ]
    mkt = nodes["market_return"]["values"]["base"]["FY2026E"]
    assert mkt == pytest.approx(sum(moves) / 4, abs=1e-5) and "Average of" in nodes["market_return"]["method"]
    r = dt.run(t, "base", ["FY2026E"])
    aum1 = 1400.0 * (1 + nodes["net_flow_rate"]["values"]["base"]["FY2026E"] + mkt)
    assert r.nodes["FY2026E"]["balance"] == pytest.approx(aum1)
    assert r.revenue["FY2026E"] == pytest.approx((1400.0 + aum1) / 2 * nodes["fee_rate"]["base"], rel=1e-6)
    # the cases move net flows, not the market
    up = nodes["net_flow_rate"]["values"]["upside"]["FY2026E"]
    assert up > nodes["net_flow_rate"]["values"]["base"]["FY2026E"]


def test_without_net_flows_the_general_balance_build_is_used_and_said():
    _, trees = propose(_manager(flows=False), {"industry_pack_id": "asset_managers"})
    assert tree_of(trees)["pattern"] == "balance_yield"
    g = model_guide.resolve({"industry_pack_id": "asset_managers"}, _manager(flows=False), None)
    assert [n["label"] for n in g["missing"]] == ["Net flows"]


def test_the_balance_build_computes_revenue_though_yield_is_a_reserved_word():
    """Found by the back-test: "avg(balance) * yield" was not a formula to the parser, so the build chosen
    for a company with a balance and no flows stopped the whole model."""
    assert dt.names("avg(balance) * yield") == {"balance", "yield"}
    assert dt.evaluate("avg(balance) * yield", {"balance": 12.0, "yield": 0.5}, {"balance": 8.0}) == 5.0
    for bad in ("a if b else c", "not a", "lambda: 1", "yield"):
        if bad == "yield":
            assert dt.names(bad) == {"yield"}
        else:
            assert dt.evaluate(bad, {"a": 1.0, "b": 1.0, "c": 1.0}, {}) is None
    payload, trees = propose(_manager(flows=False), {"industry_pack_id": "asset_managers"})
    out = accept(payload, trees)
    assert base_row(out, "revenue_growth")["method"].startswith("Driver tree: Average balance x yield")
    assert out["statements"]["base"]["income_statement"]["revenue"][1] is not None


def test_two_years_of_market_movement_are_not_averaged_into_a_forecast():
    """Fewer than three reported years: no market return is assumed, the build is incomplete and writes
    no revenue row."""
    payload, trees = propose(_manager(years=(2023, 2024, 2025)), {"industry_pack_id": "asset_managers"})
    t = tree_of(trees, "aum_flows")
    node = next(n for n in t["nodes"] if n["key"] == "market_return")
    assert node["values"] == {} and "enter a value" in node["method"]
    assert not dt.run(t, "base", payload["schedules"]["base"]["periods"]).complete
    out = accept(payload, trees)
    assert not base_row(out, "revenue_growth")["method"].startswith("Driver tree: Balance roll-forward")


# ------------------------------------------------------------------ utilities, producers, property, drugs
def test_rate_base_rolls_forward_and_revenue_follows_it():
    rb = {2021: 4000.0, 2022: 4300.0, 2023: 4600.0, 2024: 5000.0, 2025: 5400.0}
    facts = company({y: rb[y] * 0.25 for y in YEARS}, gross=False)
    facts += [
        {**f, "line_item": "user.segments.kpi.rate_base", "statement": "segments", "line_label": "Rate base"}
        for f in stock("x", rb)
    ]
    payload, trees = propose(facts, {"industry_pack_id": "utilities"})
    t = tree_of(trees)
    assert t["pattern"] == "rate_base"
    nodes = {n["key"]: n for n in t["nodes"]}
    assert nodes["rate_base_additions"]["base"] == 400.0
    r = dt.run(t, "base", ["FY2026E"])
    add = nodes["rate_base_additions"]["values"]["base"]["FY2026E"]
    assert r.nodes["FY2026E"]["rate_base"] == pytest.approx(5400.0 + add)
    assert r.revenue["FY2026E"] == pytest.approx((5400.0 + 5400.0 + add) / 2 * nodes["revenue_yield"]["base"])


def test_rate_base_growth_in_per_cent_is_not_taken_for_the_rate_base():
    assert dt.classify_kpi("Rate base") == "rate_base"
    assert dt.classify_kpi("Rate base growth") != "rate_base"


def test_a_decline_rate_is_never_assumed_for_a_producer():
    """Production x price is the default; the decline build is offered, and until the analyst enters the
    decline and the new volumes it computes nothing."""
    vol = {2021: 100.0, 2022: 104.0, 2023: 110.0, 2024: 113.0, 2025: 118.0}
    facts = company({y: vol[y] * 20.0 for y in YEARS}, gross=False)
    facts += kpi("production", "Production (MMBoe)", vol, unit="count")
    payload, trees = propose(facts, {"industry_pack_id": "oil_gas_ep"})
    t = tree_of(trees)
    assert t["pattern"] == "units_price"
    assert "production_decline" in [a["pattern"] for a in t["alternatives"]]
    periods = payload["schedules"]["base"]["periods"]
    alt = dt.build(t, "production_decline", periods)
    nodes = {n["key"]: n for n in alt["nodes"]}
    assert nodes["decline"]["values"] == {} and nodes["additions"]["values"] == {}
    assert "enter your own" in nodes["decline"]["method"]
    r = dt.run(alt, "base", periods)
    assert not r.complete and periods[0] not in r.revenue
    for p in periods:
        alt = dt.set_value(dt.set_value(alt, "decline", "base", p, 0.25), "additions", "base", p, 35.0)
    done = dt.run(alt, "base", periods)
    assert done.complete and done.nodes[periods[0]]["units"] == pytest.approx(118.0 * 0.75 + 35.0)


def test_same_property_growth_is_used_only_when_its_unit_is_stated():
    rev = {2021: 500.0, 2022: 530.0, 2023: 560.0, 2024: 600.0, 2025: 640.0}
    growth = {2021: 3.0, 2022: 4.0, 2023: 5.0, 2024: 4.5, 2025: 4.0}
    stated = company(rev, gross=False) + kpi("ss", "Same-property NOI growth", growth, unit="%")
    payload, trees = propose(stated, {"industry_pack_id": "reits"})
    t = tree_of(trees)
    assert t["pattern"] == "property_noi"
    nodes = {n["key"]: n for n in t["nodes"]}
    assert nodes["same_store_growth"]["base"] == pytest.approx(0.04)
    assert nodes["net_investment"]["values"]["base"]["FY2026E"] == 0.0
    assert "None assumed" in nodes["net_investment"]["method"]
    # 4.0 with no unit could be 4% or 400%: not used, and the general build stands
    unclear = company(rev, gross=False) + kpi("ss", "Same-property NOI growth", growth, unit="number")
    assert tree_of(propose(unclear, {"industry_pack_id": "reits"})[1])["pattern"] == "growth"
    assert sd._rate_values("same_store", {"FY2025": 4.0}, {"number"})[0] == {}
    assert sd._rate_values("combined_ratio", {"FY2025": 93.0}, set())[0] == {"FY2025": 0.93}


def test_the_pipeline_build_is_offered_to_a_drug_company_and_adds_nothing_until_filled():
    rev = {2021: 900.0, 2022: 950.0, 2023: 1000.0, 2024: 1040.0, 2025: 1100.0}
    payload, trees = propose(company(rev), {"industry_pack_id": "pharma_biotech"})
    t = tree_of(trees)
    assert t["pattern"] == "growth" and "marketed_pipeline" in [a["pattern"] for a in t["alternatives"]]
    periods = payload["schedules"]["base"]["periods"]
    alt = dt.build(t, "marketed_pipeline", periods)
    same = dt.run(alt, "base", periods)
    assert same.complete and same.revenue[periods[0]] == pytest.approx(
        dt.run(t, "base", periods).revenue[periods[0]]
    )
    alt = dt.set_value(
        dt.set_value(alt, "pipeline_sales", "base", periods[0], 200.0),
        "success_probability",
        "base",
        periods[0],
        0.6,
    )
    assert dt.run(alt, "base", periods).revenue[periods[0]] == pytest.approx(same.revenue[periods[0]] + 120.0)
    # another industry is not offered it
    other = tree_of(propose(company(rev), {"industry_pack_id": "retail"})[1])
    assert "marketed_pipeline" not in [a["pattern"] for a in other["alternatives"]]


# ------------------------------------------------------------------ what reaches the builds from Stage 3
def test_an_accrued_balance_is_not_the_measure_it_is_named_after():
    pattern = r"net investment income|investment income"
    assert gap_audit._measure_part("Net Investment Income", pattern)
    assert not gap_audit._measure_part("Accrued Investment Income Receivable", pattern)


def test_segment_revenue_lines_are_still_not_kpis_but_filed_measures_are():
    assert sd._not_a_kpi("co.segments.segment.revenues.acme.usmember")
    assert not sd._not_a_kpi("co.segments.filed.PremiumsEarnedNet")
    assert sd._line_label("co.balance.us-gaap.investments", "co.balance.us-gaap.investments") == "investments"
    assert dt.classify_kpi("investments") == "invested_assets"
    assert dt.classify_kpi("Short-term investments") == ""


# ------------------------------------------------------------------ the panel
def test_the_panel_shows_the_build_the_gaps_and_the_methods_not_computed():
    from app.components import model_guide as panel

    g = model_guide.resolve({"industry_pack_id": "insurance"}, insurer(nii=False), None)
    text = str(panel.panel(g))
    assert "Model guide: Insurance" in text and "missing: Income statement" in text
    assert "P/B against ROE" in text and "not computed here" in text
    assert "cannot start yet" in panel.status_line(g)
    unknown = str(panel.panel(model_guide.resolve({}, None, None)))
    assert "not known yet" in unknown and "Model guide" not in unknown
    assert panel.panel({}) is None
