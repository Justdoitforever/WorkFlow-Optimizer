"""Bottom-up driver trees: pattern library, evaluation, compile into the linked model, the proposing agent
across dissimilar companies (segments with costs, KPI-driven, bank revenue lines, no segments), the
Revenue build panel's edits, and older payloads."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from app.components import driver_tree as panel
from erw.agents.base import AgentContext
from erw.agents.stage4_drivers import DriverTreeAgent
from erw.agents.stage4_forecast import ForecastAgent
from erw.domain.models import StageId, StageInput
from erw.engine import driver_tree as dt
from erw.engine.forecast import recalc
from erw.engine.history import base_year, history_table
from erw.services.approvals import set_path

YEARS = (2022, 2023, 2024, 2025)


# ------------------------------------------------------------------ synthetic Stage 3 facts
def flow(item: str, values: dict[int, float], **extra: Any) -> list[dict[str, Any]]:
    return [
        {
            "line_item": item,
            "period": f"FY {y}-01-01..{y}-12-31",
            "value": v,
            "unit": extra.pop("unit", "USD") if False else extra.get("unit", "USD"),
            "scale": extra.get("scale", 1_000_000),
            "status": "approved",
            "source": "test",
            **{k: v for k, v in extra.items() if k not in ("unit", "scale")},
        }
        for y, v in values.items()
    ]


def stock(item: str, values: dict[int, float]) -> list[dict[str, Any]]:
    return [
        {
            "line_item": item,
            "period": f"at {y}-12-31",
            "value": v,
            "unit": "USD",
            "scale": 1_000_000,
            "status": "approved",
            "source": "test",
        }
        for y, v in values.items()
    ]


def seg(
    axis: str, concept: str, member: str, label: str, values: dict[int, float], **extra: Any
) -> list[dict]:
    head = f"co.segments.{axis}.{concept}"
    return flow(
        f"{head}.acme.{member}",
        values,
        statement="segments",
        line_label=label,
        parent=head,
        style="item",
        **extra,
    )


def company(revenue: dict[int, float], gross: bool = True) -> list[dict[str, Any]]:
    facts = flow("revenue", revenue)
    if gross:
        facts += flow("gross_profit", {y: v * 0.6 for y, v in revenue.items()})
    facts += flow("operating_income", {y: v * 0.2 for y, v in revenue.items()})
    facts += flow("net_income", {y: v * 0.15 for y, v in revenue.items()})
    facts += stock("cash", {y: 100.0 for y in revenue})
    facts += stock("equity", {y: 1000.0 for y in revenue})
    facts += stock("debt", {y: 0.0 for y in revenue})
    return facts


def propose(facts: list[dict], business: dict | None = None) -> tuple[dict, list]:
    inp = StageInput(inherited={"history": {"facts": facts}, "business": business or {}})
    ctx = AgentContext(run_id="", stage=StageId.FORECAST, input=inp)
    payload: dict[str, Any] = {}
    for p in ForecastAgent().propose(ctx):
        payload = set_path(payload, p.target_path, p.proposed_value)
    ctx2 = AgentContext(run_id="", stage=StageId.FORECAST, input=inp, current_payload=payload)
    trees = DriverTreeAgent().propose(ctx2)
    return payload, trees


def accept(payload: dict, trees: list) -> dict:
    for p in trees:
        payload = set_path(payload, p.target_path, p.proposed_value)
    return recalc(payload)


# ------------------------------------------------------------------ formulas
def test_formula_arithmetic_prev_avg_and_safety():
    env, prev = {"a": 10.0, "b": 2.0}, {"a": 6.0}
    assert dt.evaluate("a * b + 1", env, prev) == 21.0
    assert dt.evaluate("prev(a) * (1 + b)", env, prev) == 18.0
    assert dt.evaluate("avg(a) * b", env, prev) == 16.0
    assert dt.evaluate("a / 0", env, prev) is None  # no division by zero
    assert dt.evaluate("missing * 2", env, prev) is None
    assert dt.names("avg(stores) * sales_per_store") == {"stores", "sales_per_store"}
    for bad in ("__import__('os')", "a.b", "a ** 2", "[1]", "open('x')", "'text'"):
        with pytest.raises(dt.FormulaError):
            dt.parse(bad)


def test_kpi_classification_is_generic():
    assert dt.classify_kpi("Digital Media ending ARR") == "arr"
    assert dt.classify_kpi("Net new ARR") == "net_new_arr"
    assert dt.classify_kpi("Warehouses in operation") == "stores"
    assert dt.classify_kpi("Paid members") == "subscribers"
    assert dt.classify_kpi("Vehicle deliveries") == "units"
    assert dt.classify_kpi("Average loans") == "balance"
    assert dt.classify_kpi("Gross merchandise volume (GMV)") == "gmv"
    # a backlog: a build only where the industry's model guide names the order book (capital goods)
    assert dt.classify_kpi("Remaining performance obligations") == "backlog"
    assert dt.PATTERN_FOR_KIND["backlog"] in dt.GUIDE_ONLY
    assert dt.classify_text("Units shipped x ASP") == "units_price"
    assert dt.classify_text("Same-store sales") == "stores"


# ------------------------------------------------------------------ patterns
def _tree(series: dict[str, dict[str, float]], base_rev: float, pattern: str) -> dict:
    t = dt.new_tree(
        "k",
        "seg:x",
        "Seg",
        "FY2025",
        base_rev,
        {n: dt.Series(n, n, "usd_m", v) for n, v in series.items()},
    )
    return dt.build(t, pattern, ["FY2026E", "FY2027E"])


def test_units_price_implies_price_and_rebuilds_base_year():
    t = _tree(
        {"revenue": {"FY2024": 900.0, "FY2025": 1000.0}, "units": {"FY2024": 9.0, "FY2025": 10.0}},
        1000,
        "units_price",
    )
    price = next(n for n in t["nodes"] if n["key"] == "price")
    assert price["history"] == {"FY2024": 100.0, "FY2025": 100.0} and price["base"] == 100.0
    units = next(n for n in t["nodes"] if n["key"] == "units")
    assert "growing 11.1%" in units["method"]
    r = dt.run(t, "base", ["FY2026E", "FY2027E"])
    assert r.complete and r.revenue["FY2026E"] == pytest.approx(units["values"]["base"]["FY2026E"] * 100.0)
    up = dt.run(t, "upside", ["FY2026E", "FY2027E"])
    assert up.revenue["FY2026E"] > r.revenue["FY2026E"]


def test_arr_roll_forward():
    t = _tree(
        {
            "revenue": {"FY2024": 950.0, "FY2025": 1050.0},
            "arr": {"FY2023": 900.0, "FY2024": 1000.0, "FY2025": 1100.0},
        },
        1050,
        "arr",
    )
    nodes = {n["key"]: n for n in t["nodes"]}
    assert nodes["net_new_arr"]["base"] == 100.0 and nodes["arr"]["role"] == "derived"
    assert nodes["realization"]["base"] == pytest.approx(1050 / 1050)
    r = dt.run(t, "base", ["FY2026E", "FY2027E"])
    assert r.nodes["FY2026E"]["arr"] == pytest.approx(1200.0)
    assert r.revenue["FY2026E"] == pytest.approx((1100 + 1200) / 2 * 1.0)


def test_stores_with_comps():
    t = _tree(
        {
            "revenue": {"FY2024": 2000.0, "FY2025": 2200.0},
            "stores": {"FY2023": 95.0, "FY2024": 100.0, "FY2025": 110.0},
        },
        2200,
        "stores",
    )
    nodes = {n["key"]: n for n in t["nodes"]}
    assert nodes["sales_per_store"]["base"] == pytest.approx(2200 / 105, abs=1e-5)
    assert nodes["comp"]["base"] == pytest.approx((2200 / 105) / (2000 / 97.5) - 1, abs=1e-5)
    t = dt.set_value(t, "comp", "base", "FY2026E", 0.0)
    t = dt.set_value(t, "stores", "base", "FY2026E", 120.0)
    r = dt.run(t, "base", ["FY2026E", "FY2027E"])
    assert r.revenue["FY2026E"] == pytest.approx(115 * 2200 / 105, rel=1e-6)


def test_incomplete_tree_reports_what_is_missing():
    t = _tree({"revenue": {"FY2024": 900.0, "FY2025": 1000.0}}, 1000, "growth")
    t, key = dt.add_driver(t, "Installed base")
    t = dt.set_formula(t, "installed_base * 2", ["FY2026E", "FY2027E"])
    r = dt.run(t, "base", ["FY2026E", "FY2027E"])
    assert not r.complete and "Installed base FY2026E" in r.missing[0]
    t = dt.set_value(t, key, "base", "FY2026E", 600.0)
    r = dt.run(t, "base", ["FY2026E", "FY2027E"])
    assert (
        r.revenue["FY2026E"] == 1200.0 and r.revenue["FY2027E"] == 1200.0
    )  # a later year repeats the last input
    with pytest.raises(dt.FormulaError):
        dt.set_formula(t, "import os", ["FY2026E"])


# ------------------------------------------------------------------ the agent on dissimilar companies
REV = {2022: 800.0, 2023: 900.0, 2024: 1000.0, 2025: 1100.0}


def segmented_company() -> list[dict]:
    """Two product segments with their own cost of revenue (margin from the mix)."""
    facts = company(REV)
    a = {y: v * 0.7 for y, v in REV.items()}
    b = {y: v * 0.3 for y, v in REV.items()}
    b[2025] = 1100 * 0.3
    facts += seg("segment", "revenues", "softwaremember", "Software", a)
    facts += seg("segment", "revenues", "hardwaremember", "Hardware", b)
    facts += seg("segment", "costofrevenue", "softwaremember", "Software", {y: v * 0.1 for y, v in a.items()})
    facts += seg("segment", "costofrevenue", "hardwaremember", "Hardware", {y: v * 0.7 for y, v in b.items()})
    return facts


def test_segments_with_costs_get_growth_and_mix_margin():
    payload, trees = propose(segmented_company())
    assert [t.proposed_value["label"] for t in trees] == ["Software", "Hardware"]
    assert all(t.proposed_value["pattern"] == "growth" for t in trees)  # no operating KPI reported
    assert all("." not in t.target_path.removeprefix("schedules.driver_trees.") for t in trees)
    out = accept(payload, trees)
    base_rows = {a["driver"]: a for a in out["assumptions"] if a["case"] == "base"}
    gm = base_rows["gross_margin"]
    assert gm["method"].startswith("Driver tree: segment gross margins")
    # software (90% margin) grows as fast as hardware (30%) here, so the mix margin stays near 60%
    assert list(gm["values"].values())[0] == pytest.approx(0.6, abs=0.01)
    assert out["model_checks"]["balance_sheet_balances"] and out["model_checks"]["all_drivers_complete"]
    # faster software growth lifts the margin
    sw = trees[0].proposed_value
    sw = dt.set_value(sw, "growth", "base", "FY2026E", 0.5)
    lifted = recalc(set_path(out, f"schedules.driver_trees.{sw['key']}", sw))
    gm2 = next(a for a in lifted["assumptions"] if a["case"] == "base" and a["driver"] == "gross_margin")
    assert gm2["values"]["FY2026E"] > gm["values"]["FY2026E"]


def test_growth_fallback_matches_the_default_assumptions():
    payload, trees = propose(segmented_company())
    before = recalc(payload)
    after = accept(payload, trees)
    for case in ("base", "upside", "downside"):
        a = before["statements"][case]["income_statement"]["revenue"]
        b = after["statements"][case]["income_statement"]["revenue"]
        assert b == pytest.approx(a, rel=1e-3)


def test_kpi_line_drives_its_segment():
    facts = segmented_company()
    facts += flow(
        "user.segments.kpi.software_subs",
        {2023: 9.0, 2024: 10.0, 2025: 11.0},
        statement="segments",
        line_label="Software subscribers",
        unit="count",
        scale=1,
    )
    payload, trees = propose(facts)
    sw = trees[0].proposed_value
    assert sw["pattern"] == "subscribers_arpu" and "Software subscribers" in sw["reason"]
    assert trees[1].proposed_value["pattern"] == "growth"
    out = accept(payload, trees)
    row = next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == sw["target"])
    assert row["method"] == "Driver tree: Subscribers x ARPU"


def test_bank_revenue_lines_and_pretax_margin():
    rev = {2023: 1000.0, 2024: 1100.0, 2025: 1200.0}
    facts = flow("revenue", rev) + flow("net_income", {y: v * 0.25 for y, v in rev.items()})
    facts += flow("pretax_income", {y: v * 0.33 for y, v in rev.items()})
    facts += flow("interest_expense", {y: v * 0.4 for y, v in rev.items()})
    facts += stock("cash", {y: 500.0 for y in rev}) + stock("equity", {y: 3000.0 for y in rev})
    for m, share in (("retailmember", 0.6), ("wholesalemember", 0.4)):
        label = m.removesuffix("member").capitalize()
        facts += seg(
            "segment", "revenuesnetofinterestexpense", m, label, {y: v * share for y, v in rev.items()}
        )
        facts += seg(
            "segment", "interestincomeexpensenet", m, label, {y: v * share * 0.7 for y, v in rev.items()}
        )
        facts += seg("segment", "noninterestincome", m, label, {y: v * share * 0.3 for y, v in rev.items()})
        facts += seg(
            "segment",
            "incomelossfromcontinuingoperationsbeforeincometaxes",
            m,
            label,
            {y: v * share * 0.33 for y, v in rev.items()},
        )
    payload, trees = propose(facts)
    t = trees[0].proposed_value
    assert t["pattern"] == "components"
    assert {n["label"] for n in t["nodes"]} >= {"Net interest income", "Non-interest income (fees)"}
    out = accept(payload, trees)
    em = next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == "ebit_margin")
    assert em["method"].startswith("Driver tree: segment operating margins")
    assert list(em["values"].values())[0] == pytest.approx(0.33, abs=0.005)


def test_no_segments_no_pack_falls_back_to_total_growth_and_proposes_nothing_else():
    payload, trees = propose(company(REV))
    assert len(trees) == 1
    t = trees[0].proposed_value
    assert t["target"] == "revenue_growth" and t["pattern"] == "growth" and t["alternatives"] == []
    assert "No operating driver is reported" in t["reason"]
    before, after = recalc(payload), accept(payload, trees)
    assert after["statements"]["base"]["income_statement"]["revenue"] == pytest.approx(
        before["statements"]["base"]["income_statement"]["revenue"], rel=1e-3
    )


def test_stage2_and_pack_hints_are_alternatives_never_numbers():
    business = {
        "industry_pack_id": "semis_accelerated_compute",
        "driver_tree": [
            {"name": "Hardware market share", "definition": "share of the server market", "kind": "revenue"}
        ],
    }
    _payload, trees = propose(segmented_company(), business)
    hw = next(t.proposed_value for t in trees if t.proposed_value["label"] == "Hardware")
    sw = next(t.proposed_value for t in trees if t.proposed_value["label"] == "Software")
    assert hw["pattern"] == "growth"
    assert any(
        a["pattern"] == "market_share" and "Hardware market share" in a["reason"] for a in hw["alternatives"]
    )
    assert not any("Hardware market share" in a["reason"] for a in sw["alternatives"])
    assert any(
        a["pattern"] == "units_price" and "add unit volumes" in a["reason"] for a in sw["alternatives"]
    )


def test_existing_trees_are_not_overwritten_on_rerun():
    payload, trees = propose(segmented_company())
    payload = accept(payload, trees)
    inp = StageInput(inherited={"history": {"facts": segmented_company()}})
    again = DriverTreeAgent().propose(
        AgentContext(run_id="", stage=StageId.FORECAST, input=inp, current_payload=payload)
    )
    assert again == []


# ------------------------------------------------------------------ segment choice
def test_segments_allow_a_corporate_remainder_and_prefer_costed_axes():
    facts = company(REV)
    # geography adds up exactly but reports no costs; segments leave a 4% corporate remainder with costs
    facts += seg("geography", "revenues", "usmember", "US", {y: v * 0.5 for y, v in REV.items()})
    facts += seg("geography", "revenues", "intlmember", "International", {y: v * 0.5 for y, v in REV.items()})
    for m, s in (("amember", 0.56), ("bmember", 0.40)):
        facts += seg("segment", "revenues", m, m[0].upper(), {y: v * s for y, v in REV.items()})
        facts += seg("segment", "costofrevenue", m, m[0].upper(), {y: v * s * 0.4 for y, v in REV.items()})
    base = base_year(history_table(facts))
    assert base is not None
    assert [s["label"] for s in base["segments"]] == ["A", "B"]


# ------------------------------------------------------------------ old payloads, inactive trees
def test_payload_without_trees_is_unchanged():
    payload, _trees = propose(segmented_company())
    assert dt.compile_into(payload) is payload
    assert recalc(payload)["statements"]


def test_inactive_or_foreign_trees_do_not_drive_the_model():
    payload, trees = propose(segmented_company())
    before = recalc(payload)
    t = copy.deepcopy(trees[0].proposed_value)
    t = dt.set_value(t, "growth", "base", "FY2026E", 0.9)
    off = recalc(set_path(payload, f"schedules.driver_trees.{t['key']}", {**t, "active": False}))
    assert (
        off["statements"]["base"]["income_statement"]["revenue"]
        == before["statements"]["base"]["income_statement"]["revenue"]
    )
    foreign = recalc(set_path(payload, "schedules.driver_trees.x", {**t, "key": "x", "target": "seg:nope"}))
    assert (
        foreign["statements"]["base"]["income_statement"]["revenue"]
        == before["statements"]["base"]["income_statement"]["revenue"]
    )


# ------------------------------------------------------------------ Revenue build panel (pure parts)
def test_panel_grid_edit_switch_and_custom_formula():
    payload, trees = propose(segmented_company())
    payload = accept(payload, trees)
    key = trees[0].proposed_value["key"]
    periods = payload["schedules"]["base"]["periods"]
    tree = payload["schedules"]["driver_trees"][key]
    rows, cols = panel.grid(tree, "base", periods)
    assert [r["key"] for r in rows][-2:] == ["revenue", "growth_out"]
    assert any(c["id"] == periods[0] for c in cols)
    # edit growth in the grid (display %)
    g = next(r for r in rows if r["key"] == "growth")
    g[periods[0]] = 25.0
    g["label"] = "Software growth"
    new, _msg = panel.edit(payload, "base", "grid", key, rows)
    assert new is not None
    t2 = new["schedules"]["driver_trees"][key]
    node = next(n for n in t2["nodes"] if n["key"] == "growth")
    assert node["values"]["base"][periods[0]] == pytest.approx(0.25) and node["label"] == "Software growth"
    assert node["method"] == "Analyst input"
    # switch pattern: units x price needs data this company does not have
    assert panel.edit(payload, "base", "pattern", key, "growth")[0] is None
    opts = {o["value"]: o["disabled"] for o in panel._pattern_options(tree)}
    assert opts["units_price"] and not opts["growth"] and not opts["custom"]
    # add a driver, then a custom formula over it
    new, msg = panel.edit(new, "base", "add", key, 1, "Seats")
    assert "seats" in msg
    new, msg = panel.edit(new, "base", "formula", key, "seats * 2")
    assert new is not None and new["schedules"]["driver_trees"][key]["pattern"] == "custom"
    assert panel.edit(new, "base", "formula", key, "seats **")[1].startswith("Formula not used")
    # the incomplete custom tree leaves the model on its previous drivers, with the gap shown
    out = recalc(new)
    assert out["model_checks"]["all_drivers_complete"]
    assert "Incomplete" in str(panel.render(out, "base"))


# ------------------------------------------------------------------ hand edits, all-or-none, idempotence
def _row(payload: dict, case: str, driver: str) -> dict:
    return next(a for a in payload["assumptions"] if a["case"] == case and a["driver"] == driver)


def test_compile_is_idempotent_and_the_approval_rule_passes():
    from erw.domain.stages.stage4_forecast import ForecastStage, ForecastView

    payload, trees = propose(segmented_company())
    once = accept(payload, trees)
    twice = recalc(once)
    assert twice["assumptions"] == once["assumptions"] and twice["statements"] == once["statements"]
    issues = ForecastStage().rule_issues(ForecastView.model_validate(once))
    assert not [i for i in issues if "out of date" in i]


def test_a_hand_edit_in_the_grid_survives_until_the_tree_is_edited():
    payload, trees = propose(segmented_company())
    out = accept(payload, trees)
    sw = trees[0].proposed_value
    target, key = sw["target"], sw["key"]
    p0 = out["schedules"]["base"]["periods"][0]
    _row(out, "base", target)["values"][p0] = 0.42  # analyst types in the assumptions grid
    again = recalc(out)
    assert _row(again, "base", target)["values"][p0] == 0.42
    assert dt.hand_edited(again, "base", target)
    assert "Overridden in the assumptions grid" in str(panel.render(again, "base"))
    # editing the tree in the Revenue build panel makes it drive the row again
    rows, _cols = panel.grid(
        again["schedules"]["driver_trees"][key], "base", again["schedules"]["base"]["periods"]
    )
    next(r for r in rows if r["key"] == "growth")[p0] = 30.0
    new, _msg = panel.edit(again, "base", "grid", key, rows)
    final = recalc(new)
    assert _row(final, "base", target)["values"][p0] == pytest.approx(0.30)


def test_segment_rows_are_written_all_or_none():
    payload, trees = propose(segmented_company())
    # only the first segment's tree, and the case has no row for the second segment
    second = trees[1].proposed_value["target"]
    payload["assumptions"] = [a for a in payload["assumptions"] if a["driver"] != second]
    out = accept(payload, trees[:1])
    first = trees[0].proposed_value["target"]
    assert not any(a["driver"] == first and a["method"].startswith("Driver tree") for a in out["assumptions"])


def test_switching_a_tree_off_unlocks_its_rows_and_on_takes_them_back():
    from app.pages import stage4_forecast as page

    payload, trees = propose(segmented_company())
    out = accept(payload, trees)
    sw = trees[0].proposed_value
    target, key = sw["target"], sw["key"]
    periods = out["schedules"]["base"]["periods"]
    assert _row(out, "base", target)["method"].startswith(dt.TREE_METHOD)
    driven = dict(_row(out, "base", target)["values"])
    # off: values kept, label released, so the assumptions grid accepts edits again
    new, _ = panel.edit(out, "base", "active", key, False)
    off = recalc(new)
    row = _row(off, "base", target)
    assert row["method"] == dt.RELEASED and row["values"] == driven
    assert _row(off, "base", "gross_margin")["method"] == dt.RELEASED  # the mix needs every segment
    assert recalc(off)["assumptions"] == off["assumptions"]  # idempotent
    rows, _cols = page.grid_rows(off, "base")
    next(r for r in rows if r["driver"] == target)[periods[0]] = 12.0
    edited = recalc(page.apply_grid(off, "base", rows))
    assert _row(edited, "base", target)["values"][periods[0]] == pytest.approx(0.12)
    # on again: the tree takes the row back
    new, _ = panel.edit(edited, "base", "active", key, True)
    on = recalc(new)
    assert _row(on, "base", target)["method"].startswith(dt.TREE_METHOD)
    assert _row(on, "base", target)["values"] == pytest.approx(driven)


def test_an_incomplete_tree_releases_its_row():
    payload, trees = propose(segmented_company())
    out = accept(payload, trees)
    key, target = trees[0].proposed_value["key"], trees[0].proposed_value["target"]
    new, _ = panel.edit(out, "base", "add", key, 1, "Seats")
    new, _ = panel.edit(new, "base", "formula", key, "seats * 2")
    assert _row(recalc(new), "base", target)["method"] == dt.RELEASED


def test_street_rows_follow_the_current_key_rules_not_the_saved_key():
    from erw.ingest.research_extract import segment_slug

    payload, trees = propose(segmented_company())
    out = accept(payload, trees)
    tree = copy.deepcopy(out["schedules"]["driver_trees"][trees[0].proposed_value["key"]])
    tree["series"]["revenue"]["street_metric"] = "seg.an_old_slug"  # saved under an older rule
    periods = out["schedules"]["base"]["periods"]
    live = f"seg.{segment_slug(tree['label'])}"
    street = {live: {dt.fy(periods[0]): {"median": 999.0, "n": 2, "brokers": {"A": 998.0, "B": 1000.0}}}}
    rows, _cols = panel.grid(tree, "base", periods, street)
    srow = next(r for r in rows if r["kind"] == "street")
    assert srow[periods[0]] == 999.0 and "A, B" in srow["method"]


# ------------------------------------------------------------------ per-segment industry hints
def _retailer_with_card_lending() -> list[dict]:
    facts = company(REV)
    facts += seg(
        "segment", "revenues", "merchandisemember", "Merchandise", {y: v * 0.8 for y, v in REV.items()}
    )
    facts += seg(
        "segment", "revenues", "creditcardmember", "Credit card", {y: v * 0.2 for y, v in REV.items()}
    )
    return facts


def _alts(trees: list, label: str) -> dict[str, str]:
    t = next(t.proposed_value for t in trees if t.proposed_value["label"] == label)
    return {a["pattern"]: a["reason"] for a in t["alternatives"]}


def test_each_segment_takes_hints_from_its_own_industry():
    business = {
        "industry_pack_id": "retail",
        "industry_fit": {
            "modules": [
                {"segment": "Merchandise", "module_id": "retail"},
                {"segment": "Credit card", "module_id": "banks"},
            ]
        },
    }
    _payload, trees = propose(_retailer_with_card_lending(), business)
    card, stores = _alts(trees, "Credit card"), _alts(trees, "Merchandise")
    assert "balance_yield" in card and "this segment's industry in Stage 2" in card["balance_yield"]
    assert "stores" not in card
    assert "stores" in stores and "balance_yield" not in stores
    # hints are alternatives only: no data for them, so both builds stay growth %
    assert all(t.proposed_value["pattern"] == "growth" for t in trees)


def test_without_an_industry_fit_every_segment_takes_the_company_pack():
    _payload, trees = propose(_retailer_with_card_lending(), {"industry_pack_id": "retail"})
    assert "stores" in _alts(trees, "Credit card") and "stores" in _alts(trees, "Merchandise")
    assert "balance_yield" not in _alts(trees, "Credit card")


def test_a_segment_missing_from_the_fit_falls_back_to_the_company_pack():
    from erw.agents.stage4_drivers import segment_packs

    business = {
        "industry_pack_id": "retail",
        "industry_fit": {"modules": [{"segment": "Credit card", "module_id": "banks"}]},
    }
    assert segment_packs(business, "Credit card") == (["banks"], True)
    assert segment_packs(business, "Merchandise") == (["retail"], False)
    assert segment_packs(business, None) == (["banks"], True)
    assert segment_packs({}, "Merchandise") == ([], False)


@pytest.mark.parametrize(
    ("text", "pattern"),
    [
        ("Capacity x load factor x yield: available seat miles times load factor times yield", "units_price"),
        ("Rate base x allowed return", "balance_yield"),
        ("Premiums: policies x rate. Policies in force times premium per policy", "subscribers_arpu"),
        ("Transactions x fee per transaction", "units_price"),
        ("Occupancy x rent: leased area times rent per unit", "units_price"),
        ("Franchise royalties and fees", "base_rate"),
        ("Net investment income: yield on the invested float", "balance_yield"),
        ("Stores x sales per store", "stores"),
        ("Customers x ARPU", "subscribers_arpu"),
        ("Higher-yield international services", ""),  # a bare "yield" is not a balance
        ("Performance fees", ""),
    ],
)
def test_pack_wording_maps_to_generic_patterns(text: str, pattern: str):
    assert dt.classify_text(text) == pattern


def test_every_pack_driver_maps_to_a_known_pattern_or_none():
    from erw.agents.stage2_packs import PACKS

    for pack in PACKS:
        for item in pack.revenue_drivers:
            assert dt.classify_text(f"{item.name} {item.definition}") in {"", *dt.PATTERNS}


# ------------------------------------------------------------------ quarterly KPIs and Street rows
def quarterly(item: str, label: str, values: dict[str, float]) -> list[dict[str, Any]]:
    return [
        {
            "line_item": item,
            "line_label": label,
            "period": q,
            "value": v,
            "unit": "USD",
            "scale": 1_000_000,
            "statement": "segments",
            "status": "approved",
            "source": "Q3 earnings deck",
        }
        for q, v in values.items()
    ]


def test_quarterly_kpi_after_the_base_year_is_reported_honestly_and_shown_for_reference():
    facts = company(REV) + quarterly(
        "doc.segments.total_ending_arr", "Total ending ARR", {"Q2 FY2026": 270.0, "Q3 FY2026": 275.0}
    )
    _, trees = propose(facts)
    t = trees[0].proposed_value
    assert t["pattern"] == "growth"
    assert "Total ending ARR is reported for Q2 FY2026 to Q3 FY2026 only" in t["reason"]
    assert "no FY2025 figure" in t["reason"] and "No operating driver is reported" not in t["reason"]
    assert t["series"]["arr"]["quarters"] == {"Q2 FY2026": 270.0, "Q3 FY2026": 275.0}
    rows, _ = panel.grid(t, "base", ["FY2026E", "FY2027E"])
    ref = next(r for r in rows if r["key"] == "ref:arr")
    assert ref["label"] == "Reported: Total ending ARR" and "Q2 FY2026 270" in ref["method"]
    assert ref["FY2026E"] is None


def test_quarterly_kpi_with_a_base_year_q4_anchors_the_build():
    q = {f"Q{i} FY{y}": 50.0 * (y - 2020) + i for y in (2024, 2025) for i in range(1, 5)}
    facts = company(REV) + quarterly("doc.segments.total_ending_arr", "Total ending ARR", q)
    _, trees = propose(facts)
    t = trees[0].proposed_value
    assert t["pattern"] == "arr"
    assert t["series"]["arr"]["values"] == {"FY2024": 204.0, "FY2025": 254.0}


def test_quarters_to_fiscal_years():
    from erw.agents.stage4_drivers import _fy_from_quarters

    q = {"Q1 FY2025": 1.0, "Q2 FY2025": 2.0, "Q3 FY2025": 3.0, "Q4 FY2025": 4.0, "Q1 FY2026": 5.0}
    assert _fy_from_quarters("arr", q) == {"FY2025": 4.0}  # year-end level: its Q4
    assert _fy_from_quarters("units", q) == {"FY2025": 10.0}  # flow: four quarters summed
    assert _fy_from_quarters("units", {"Q1 FY2026": 5.0}) == {}


def test_growth_row_never_shows_brokers_revenue_in_dollars():
    _, trees = propose(company(REV))
    t = trees[0].proposed_value
    assert next(n for n in t["nodes"] if n["key"] == "growth")["street_metric"] == "revenue_growth"
    street = {"revenue": {"FY2026": {"median": 1250.0, "n": 3, "brokers": ["A", "B", "C"]}}}
    old = copy.deepcopy(t)  # a tree proposed before the fix: growth node carries the revenue key
    next(n for n in old["nodes"] if n["key"] == "growth")["street_metric"] = "revenue"
    for tree in (t, old):
        rows, _ = panel.grid(tree, "base", ["FY2026E"], street)
        keys = [r["key"] for r in rows]
        assert keys.index("street:revenue") == keys.index("revenue") + 1
        assert keys.count("street:revenue") == 1


def test_the_broader_kpi_of_a_kind_is_preferred():
    facts = company(REV)
    facts += quarterly("doc.segments.ai_first_arr", "AI-first ending ARR", {"Q3 FY2026": 65.0})
    facts += quarterly("doc.segments.arr", "Total ending ARR", {"Q2 FY2026": 270.0, "Q3 FY2026": 275.0})
    _, trees = propose(facts)
    assert trees[0].proposed_value["series"]["arr"]["label"] == "Total ending ARR"
