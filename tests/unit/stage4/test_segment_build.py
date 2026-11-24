"""Gap 1 of the dress rehearsal: approved Stage 3 KPIs and segments reach the Stage 4 revenue build, the
current year respects reported quarters and guidance, the next four quarters are laid out, and the cases
stay coherent. Synthetic data only (no company is named in the logic or here)."""

from __future__ import annotations

from typing import Any

from erw.engine import driver_tree as dt
from erw.engine import quarters as Q
from erw.engine.forecast import recalc, scenario_checks
from erw.engine.history import history_table
from tests.unit.stage4.test_driver_tree import company, propose, quarterly, seg

REV = {2022: 800.0, 2023: 880.0, 2024: 960.0, 2025: 1000.0}
GUIDE_Q4 = {
    "metric": "revenue",
    "period": "Q4 FY2026",
    "value": 290.0,
    "low": 285.0,
    "high": 295.0,
    "unit": "usd_m",
    "cited_by": "Company call",
}


def q3m(item: str, values: dict[tuple[int, int], float], concept: str = "us-gaap:Revenues") -> list[dict]:
    """Quarterly facts as Stage 3 stores them from 10-Qs: '3M start..end' (calendar fiscal year)."""
    ends = {1: ("01-01", "03-31"), 2: ("04-01", "06-30"), 3: ("07-01", "09-30"), 4: ("10-01", "12-31")}
    return [
        {
            "line_item": item,
            "period": f"3M {y}-{ends[q][0]}..{y}-{ends[q][1]}",
            "value": v,
            "unit": "USD",
            "scale": 1_000_000,
            "status": "approved",
            "source": f"10-Q filed; {concept}; https://www.sec.gov/x",
        }
        for (y, q), v in values.items()
    ]


# 2025 quarters add up to 1,000; 2026 Q1-Q3 reported
QUARTERS = {(2025, 1): 240.0, (2025, 2): 245.0, (2025, 3): 250.0, (2025, 4): 265.0}
QUARTERS |= {(2026, 1): 260.0, (2026, 2): 268.0, (2026, 3): 275.0}


def three_segments() -> list[dict[str, Any]]:
    """Three segments, none 85% of revenue (so a company-wide KPI belongs to no single one)."""
    facts = company(REV)
    shares = {"alpha": 0.6, "beta": 0.3, "gamma": 0.1}
    for member, sh in shares.items():
        facts += seg(
            "segment",
            "revenues",
            f"{member}member",
            member.capitalize(),
            {y: v * sh for y, v in REV.items()},
        )
    return facts


def tree_values(props: list) -> list[dict[str, Any]]:
    return [p.proposed_value for p in props if p.target_path.startswith("schedules.driver_trees.")]


def accept_all(payload: dict, props: list) -> dict:
    from erw.services.approvals import set_path

    for p in props:
        payload = set_path(payload, p.target_path, p.proposed_value)
    return recalc(payload)


# ------------------------------------------------------------------ fiscal quarters
def test_fiscal_quarter_follows_the_company_year_end():
    ends = ["2023-12-01", "2024-11-29", "2025-11-28"]  # 52/53-week years ending late November
    assert Q.fiscal_quarter("2026-02-27", ends) == (2026, 1)
    assert Q.fiscal_quarter("2026-08-28", ends) == (2026, 3)
    assert Q.fiscal_quarter("2025-11-28", ends) == (2025, 4)
    jan = ["2025-01-26", "2026-01-25"]  # a year ending in January is named for that January
    assert Q.fiscal_quarter("2026-04-26", jan) == (2027, 1)
    assert Q.fiscal_quarter("2025-10-26", jan) == (2026, 3)


def test_q4_is_derived_only_from_the_same_measure():
    facts = company(REV) + q3m("revenue", {(2025, 1): 240.0, (2025, 2): 245.0, (2025, 3): 250.0}, "")
    t = history_table(facts)
    q = Q.quarterly(facts, "revenue", t.fy_ends)
    assert q["Q4 FY2025"]["value"] == 265.0 and q["Q4 FY2025"]["derived"]
    # quarters tagged as another concept than the year: no Q4 is made up from the difference
    other = [dict(f, source="10-K; us-gaap:Revenues; x") for f in company(REV) if f["line_item"] == "revenue"]
    other += q3m("revenue", {(2025, 1): 240.0, (2025, 2): 245.0, (2025, 3): 250.0}, "us-gaap:NetSales")
    assert "Q4 FY2025" not in Q.quarterly(other, "revenue", t.fy_ends)


def test_quarters_of_another_measure_are_never_added_to_the_year():
    facts = [f for f in company(REV) if f["line_item"] != "revenue"]
    facts += [
        dict(f, source="10-K; us-gaap:Revenues; x") for f in company(REV) if f["line_item"] == "revenue"
    ]
    facts += q3m("revenue", {k: v for k, v in QUARTERS.items() if k[0] == 2026}, "us-gaap:RevenuesNet")
    payload, trees = propose(facts)
    block = payload["schedules"]["current_year"]
    assert block["apply"] is False and "us-gaap:RevenuesNet" in block["reason"]
    out = accept_all(payload, trees)
    first = out["statements"]["base"]["income_statement"]["revenue"][1]
    assert abs(first - 803.0) > 1  # not year-to-date (803) + anything: the annual drivers set it
    assert not any(str(a["method"]).startswith(dt.CURRENT_METHOD) for a in out["assumptions"])


# ------------------------------------------------------------------ the current year
def test_current_year_is_ytd_plus_guidance_with_the_range_for_the_cases():
    block = {"fy": "FY2026", "period": "FY2026E", "apply": True, "quarters": {"Q1 FY2026": 260.0}}
    block["quarters"] |= {"Q2 FY2026": 268.0, "Q3 FY2026": 275.0}
    base = Q.estimate(block, [GUIDE_Q4], "base")
    assert base["total"] == 803.0 + 290.0 and "Guidance 285-295" in base["method"]
    assert Q.estimate(block, [GUIDE_Q4], "upside")["total"] == 803.0 + 295.0
    assert Q.estimate(block, [GUIDE_Q4], "downside")["total"] == 803.0 + 285.0
    # full-year guidance wins: the remainder is the guided year less year-to-date
    fy = {"metric": "revenue", "period": "FY2026", "low": 1090.0, "high": 1100.0, "unit": "usd_m"}
    assert Q.estimate(block, [GUIDE_Q4, fy], "base")["total"] == 1095.0


def test_current_year_without_guidance_uses_last_year_then_the_run_rate():
    block = {"fy": "FY2026", "period": "FY2026E", "apply": True}
    block["quarters"] = {"Q1 FY2026": 260.0, "Q2 FY2026": 268.0, "Q3 FY2026": 275.0}
    block["prior"] = {f"Q{q} FY2025": v for (y, q), v in QUARTERS.items() if y == 2025}
    e = Q.estimate(block, [], "base")
    g = 803.0 / 735.0 - 1
    assert abs(e["remaining"]["Q4 FY2026"] - 265.0 * (1 + g)) < 1e-3
    assert "year-to-date growth" in e["methods"]["Q4 FY2026"]
    block["prior"] = {}
    e = Q.estimate(block, [], "base")
    assert e["remaining"]["Q4 FY2026"] == 275.0 and "run-rate" in e["methods"]["Q4 FY2026"]


def test_no_segments_no_kpis_falls_back_to_growth_and_sets_the_current_year():
    facts = company(REV) + q3m("revenue", QUARTERS)
    payload, trees = propose(facts)
    payload["guidance_track"] = [GUIDE_Q4]
    t = trees[0].proposed_value
    assert t["pattern"] == "growth" and "No operating driver is reported for this company" in t["reason"]
    out = accept_all(payload, trees)
    rev = out["statements"]["base"]["income_statement"]["revenue"]
    assert abs(rev[1] - 1093.0) < 0.01
    up = out["statements"]["upside"]["income_statement"]["revenue"][1]
    assert abs(up - 1098.0) < 0.01
    row = next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == "revenue_growth")
    assert "from reported quarters" in row["method"] and "Guidance 285-295" in row["rationale"]
    # recalculating again changes nothing
    again = recalc(out)
    assert again["assumptions"] == out["assumptions"]


def test_a_hand_edited_first_year_is_kept():
    facts = company(REV) + q3m("revenue", QUARTERS)
    payload, trees = propose(facts)
    payload["guidance_track"] = [GUIDE_Q4]
    out = accept_all(payload, trees)
    tree = next(iter(dt.trees_of(out)))
    tree["active"] = False  # the analyst works in the grid instead
    i = next(
        i for i, a in enumerate(out["assumptions"]) if a["case"] == "base" and a["driver"] == "revenue_growth"
    )
    out["assumptions"][i]["values"]["FY2026E"] = 0.25
    again = recalc(out)
    row = again["assumptions"][i]
    assert row["values"]["FY2026E"] == 0.25
    assert abs(again["statements"]["base"]["income_statement"]["revenue"][1] - 1250.0) < 0.01


# ------------------------------------------------------------------ company-wide KPIs
def arr_facts() -> list[dict[str, Any]]:
    facts = three_segments() + q3m("revenue", QUARTERS)
    facts += quarterly("doc.segments.arr", "Total ending ARR", {"Q2 FY2026": 1080.0, "Q3 FY2026": 1100.0})
    facts += [
        dict(f, style="ratio", unit="pure", scale=1)
        for f in quarterly("doc.segments.nnarr_growth", "Net new ARR growth", {"Q3 FY2026": -0.3})
    ]
    return facts


def test_a_company_wide_kpi_builds_all_segments_together():
    payload, trees = propose(arr_facts())
    payload["guidance_track"] = [GUIDE_Q4]
    group = next(p.proposed_value for p in trees if str(p.target_path).startswith("schedules.driver_trees."))
    assert group["target"].startswith(dt.GROUP_PREFIX) and len(group["members"]) == 3
    assert group["pattern"] == "arr" and group["active"] is True
    assert group["anchor"]["levels"]["arr"] == 1100.0 + 20.0  # Q3 + one quarter of the latest change
    assert "Total ending ARR is reported by quarter" in group["reason"]
    nn = next(n for n in group["nodes"] if n["key"] == "net_new_arr")
    assert nn["values"]["base"]["FY2027E"] == 80.0 and "x 4" in nn["method"]
    segs = [t for t in tree_values(trees) if t["target"].startswith(dt.SEG_PREFIX)]
    assert len(segs) == 3
    assert all("company-wide build 'All segments' sets this segment's growth" in s["reason"] for s in segs)
    assert all("No operating driver is reported for this company" not in s["reason"] for s in segs)
    out = accept_all(payload, trees)
    st = out["statements"]["base"]
    rev = st["income_statement"]["revenue"]
    assert abs(rev[1] - 1093.0) < 0.01  # year-to-date 803 + Q4 guidance 290
    # the build ties to consolidated revenue: segments + unallocated rest = total, every year
    for i in range(len(rev)):
        total = sum(line["values"][i] for line in st["segments"]["lines"]) + st["segments"]["other"][i]
        assert abs(total - rev[i]) < 0.05
    rows = [
        a for a in out["assumptions"] if a["case"] == "base" and str(a["driver"]).startswith(dt.SEG_PREFIX)
    ]
    assert len(rows) == 3 and all("ARR roll-forward" in a["method"] for a in rows)
    # the ratio KPI is listed, not used as a level
    inv = payload["schedules"]["kpis"] if "kpis" in payload["schedules"] else None
    inv = inv or next(p.proposed_value for p in trees if p.target_path == "schedules.kpis")
    by = {r["label"]: r for r in inv}
    assert (
        by["Net new ARR growth"]["kind"] == "ratio" and "not the measure" in by["Net new ARR growth"]["used"]
    )
    assert by["Total ending ARR"]["used"].startswith("Drives the revenue build 'All segments'")


def test_a_group_build_is_proposed_off_when_a_member_has_its_own_kpi():
    facts = arr_facts() + quarterly(
        "doc.segments.alpha_units",
        "Alpha units shipped",
        {f"Q{i} FY{y}": 10.0 for y in (2024, 2025) for i in (1, 2, 3, 4)},
    )
    _, trees = propose(facts)
    group = next(t for t in tree_values(trees) if t["target"].startswith(dt.GROUP_PREFIX))
    assert group["active"] is False and "Alpha already has a build from its own KPIs" in group["reason"]


def test_a_kpi_reported_for_one_quarter_only_builds_nothing_and_says_why():
    facts = three_segments() + q3m("revenue", QUARTERS)
    facts += quarterly("doc.segments.arr", "Total ending ARR", {"Q3 FY2026": 1100.0})
    payload, trees = propose(facts)
    assert not any(t["target"].startswith(dt.GROUP_PREFIX) for t in tree_values(trees))


# ------------------------------------------------------------------ quarters and scenarios
def test_next_four_quarters_follow_the_model_and_show_guidance():
    facts = company(REV) + q3m("revenue", QUARTERS)
    payload, trees = propose(facts)
    payload["guidance_track"] = [GUIDE_Q4]
    out = accept_all(payload, trees)
    q = out["schedules"]["quarters"]["base"]
    labels = [r["quarter"] for r in q["rows"]]
    assert labels == ["Q4 FY2026", "Q1 FY2027", "Q2 FY2027", "Q3 FY2027"]
    assert abs(q["rows"][0]["revenue"] - 290.0) < 0.01 and q["rows"][0]["guidance"]["low"] == 285.0
    fy27 = out["statements"]["base"]["income_statement"]["revenue"][2]
    assert abs(q["rows"][1]["revenue"] - fy27 * 240.0 / 1000.0) < 0.01
    assert q["seasonality"] == "FY2025 quarterly mix"


def test_cases_that_cross_are_flagged_not_blocked():
    def st(rev: list[float]) -> dict:
        return {"periods": ["FY2025A", "FY2026E", "FY2027E"], "income_statement": {"revenue": rev}}

    checks = scenario_checks(
        {"base": st([1, 110, 120]), "upside": st([1, 108, 130]), "downside": st([1, 100, 125])}
    )
    msgs = {(c["case"], c["line"]): c for c in checks}
    assert msgs[("upside", "revenue")]["periods"] == ["FY2026E"]
    assert msgs[("downside", "revenue")]["periods"] == ["FY2027E"]
    assert "offset from base" in msgs[("upside", "revenue")]["message"]
    assert scenario_checks({"base": st([1, 110, 120]), "upside": st([1, 111, 121])}) == []


# ------------------------------------------------------------------ edits across cases, and the panel
def test_an_edit_reaches_the_other_cases_per_scope():
    from erw.engine import case_edits as ce

    def row(case: str, v: float, method: str = "") -> dict:
        return {"driver": "opex_pct", "case": case, "values": {"FY2026E": v}, "method": method}

    before = {"assumptions": [row("base", 0.50), row("upside", 0.48), row("downside", 0.53)]}
    after = {"assumptions": [row("base", 0.45), row("upside", 0.48), row("downside", 0.53)]}
    one = ce.spread_assumptions(before, after, "base", "case")
    assert [a["values"]["FY2026E"] for a in one["assumptions"]] == [0.45, 0.48, 0.53]
    every = ce.spread_assumptions(before, after, "base", "all")
    assert [a["values"]["FY2026E"] for a in every["assumptions"]] == [0.45, 0.45, 0.45]
    kept = ce.spread_assumptions(before, after, "base", "offset")
    assert [round(a["values"]["FY2026E"], 6) for a in kept["assumptions"]] == [0.45, 0.43, 0.48]
    # an edit to the upside case under "offset" is that case's own offset: nothing else moves
    up = {"assumptions": [row("base", 0.50), row("upside", 0.40), row("downside", 0.53)]}
    assert ce.spread_assumptions(before, up, "upside", "offset") == up
    # rows a driver tree owns are never written by hand
    locked = {
        "assumptions": [
            row("base", 0.45),
            row("upside", 0.48, "Driver tree: Growth %"),
            row("downside", 0.53),
        ]
    }
    out = ce.spread_assumptions(before, locked, "base", "all")
    assert out["assumptions"][1]["values"]["FY2026E"] == 0.48


def test_panel_shows_current_year_quarters_and_kpis_and_switches_the_year_off():
    from app.components import driver_tree as panel

    payload, trees = propose(arr_facts())
    payload["guidance_track"] = [GUIDE_Q4]
    out = accept_all(payload, trees)
    text = str(
        panel.render(out, "base", {"revenue": {"Q4 FY2026": {"median": 289.0, "n": 2, "brokers": {}}}})
    )
    assert (
        "1,093 $M" in text
        and "Growth set by the company-wide build 'All segments'" in text
        and "Next 4 quarters" in text
        and "289 (2)" in text
    )
    assert "KPIs from Stage 3 (2)" in text and "All segments" in text
    off = panel.set_current_year(out, False)
    assert off is not None and off["schedules"]["current_year"]["apply"] is False
    assert panel.set_current_year(out, True) is None  # already on
    # an ARR build anchored on the quarters starts from the current year either way; with the group off,
    # the segments' own growth builds set the year again
    group = next(t for t in dt.trees_of(off) if t["target"].startswith(dt.GROUP_PREFIX))
    off2, _ = panel.edit(off, "base", "active", group["key"], False)
    rev = recalc(off2)["statements"]["base"]["income_statement"]["revenue"][1]
    assert abs(rev - 1093.0) > 1
    assert "start from this year either way" in str(panel.current_year_view(off, "base"))
    # editing the group build in the panel releases its member rows from hand edits
    group = next(t for t in dt.trees_of(out) if t["target"].startswith(dt.GROUP_PREFIX))
    new, _ = panel.edit(out, "base", "active", group["key"], False)
    assert new is not None
    assert all(
        not str(a["method"]).startswith("Driver tree: ARR")
        for a in recalc(new)["assumptions"]
        if a["case"] == "base" and a["driver"].startswith(dt.SEG_PREFIX)
    )
