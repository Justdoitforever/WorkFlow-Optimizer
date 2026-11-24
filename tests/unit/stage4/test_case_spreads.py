"""Gap 3 of dress rehearsal 2: segment defaults from each segment's own history inside a company-wide KPI
build, a reasoned net new ARR (or any level KPI) run rate, and case spreads sized from the company's own
volatility or the brokers' range, with a check when the revenue spread collapses. Synthetic data only."""

from __future__ import annotations

from typing import Any

import pytest

from erw.agents import stage4_drivers as sd
from erw.engine import driver_tree as dt
from erw.engine import forecast as fc
from tests.unit.stage4.test_driver_tree import company, flow, propose, quarterly, seg
from tests.unit.stage4.test_segment_build import GUIDE_Q4, QUARTERS, accept_all, q3m, tree_values

YEARS = (2021, 2022, 2023, 2024, 2025)


def _members_company() -> list[dict[str, Any]]:
    """A membership retailer reporting by region (no ARR anywhere): three regions with different trends
    and a company-wide paid-members KPI no region owns."""
    regions = {
        "usa": ("United States", {2021: 600.0, 2022: 660.0, 2023: 720.0, 2024: 790.0, 2025: 860.0}),
        "canada": ("Canada", {2021: 200.0, 2022: 206.0, 2023: 212.0, 2024: 216.0, 2025: 220.0}),
        "other": ("Other International", {2021: 100.0, 2022: 96.0, 2023: 92.0, 2024: 89.0, 2025: 86.0}),
    }
    total = {y: sum(v[1][y] for v in regions.values()) for y in YEARS}
    facts = company(total)
    for member, (label, vals) in regions.items():
        facts += seg("segment", "revenues", f"{member}member", label, vals)
    facts += flow(
        "user.segments.kpi.paid_members",
        {2021: 60.0, 2022: 64.0, 2023: 67.0, 2024: 71.0, 2025: 74.0},
        statement="segments",
        line_label="Paid members",
        unit="count",
        scale=1,
    )
    return facts


def _seg_rows(out: dict, case: str) -> dict[str, dict[str, float]]:
    return {
        a["driver"]: a["values"]
        for a in out["assumptions"]
        if a["case"] == case and str(a["driver"]).startswith(dt.SEG_PREFIX)
    }


def _rev(out: dict, case: str) -> list[float]:
    return list(out["statements"][case]["income_statement"]["revenue"])


# ------------------------------------------------------------------ the spread itself
def test_spread_is_the_company_own_volatility_never_a_fixed_number():
    calm = {"FY2021": 100.0, "FY2022": 110.0, "FY2023": 121.5, "FY2024": 133.0, "FY2025": 147.0}
    wild = {"FY2021": 100.0, "FY2022": 140.0, "FY2023": 120.0, "FY2024": 170.0, "FY2025": 150.0}
    a = dt.spread_of([("revenue growth", calm, False)])
    b = dt.spread_of([("revenue growth", wild, False)])
    assert a["basis"] == b["basis"] == "history"
    assert 0 < a["value"] < 0.01 < b["value"]  # each company's own history, not one number for both
    assert "standard deviation of revenue growth FY2022-FY2025" in a["method"]
    # the brokers disagreeing more than the history moved widens it, and the note says so
    c = dt.spread_of(
        [("revenue growth", calm, False)],
        {"half_range": 0.02, "label": "revenue growth", "period": "FY2027E", "brokers": ["A", "B"]},
    )
    assert (
        c["value"] == 0.02
        and c["basis"] == "street"
        and "2 brokers' revenue growth for FY2027E" in c["method"]
    )
    # a hyper-growth history is capped (and labelled)
    huge = {"FY2022": 1.0, "FY2023": 2.5, "FY2024": 1.2, "FY2025": 5.0}
    assert dt.spread_of([("units", huge, False)])["value"] == dt.SPREAD_CAP
    # no history and no brokers: a labelled default, the only fixed number, and it says so
    none = dt.spread_of([("revenue growth", {"FY2025": 1.0}, False)])
    assert none["basis"] == "default" and "set the cases yourself" in none["method"]


def test_case_offsets_keep_bull_above_base_above_bear():
    for i in range(5):
        up, down = dt.case_shift("upside", i, 5, 0.03), dt.case_shift("downside", i, 5, 0.03)
        assert up > 0 > down and dt.case_shift("base", i, 5, 0.03) == 0.0
    assert dt.case_shift("upside", 4, 5, 0.03) == pytest.approx(0.015)  # fades to half


def test_default_cases_without_a_build_use_the_revenue_history():
    from tests.unit.stage4.test_driver_tree import accept

    payload, _ = propose(company({2021: 100.0, 2022: 150.0, 2023: 160.0, 2024: 230.0, 2025: 240.0}))
    out = accept(payload, [])
    up = next(a for a in out["assumptions"] if a["case"] == "upside" and a["driver"] == "revenue_growth")
    base = next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == "revenue_growth")
    assert "standard deviation of revenue growth" in up["rationale"] and "+5pp" not in up["rationale"]
    gap = up["values"]["FY2026E"] - base["values"]["FY2026E"]
    assert gap == pytest.approx(fc.revenue_spread(payload["schedules"]["base_rates"])["value"], abs=1e-4)


# ------------------------------------------------------------------ segments inside a company-wide build
def test_segments_keep_their_own_trends_and_add_up_to_the_kpi_build():
    payload, trees = propose(_members_company())
    group = next(t for t in tree_values(trees) if t["target"].startswith(dt.GROUP_PREFIX))
    assert group["pattern"] == "subscribers_arpu" and group["active"] is True
    out = accept_all(payload, trees)
    rows = _seg_rows(out, "base")
    by_label = {
        lbl: rows[f"{dt.SEG_PREFIX}{lid}"]
        for lid, lbl in ((m, m.rsplit(".", 1)[-1]) for m in group["members"])
    }
    usa, canada, other = by_label["usamember"], by_label["canadamember"], by_label["othermember"]
    p1 = "FY2026E"
    assert usa[p1] > canada[p1] > other[p1]  # not one company-wide rate for every region
    assert other[p1] < 0  # the shrinking region keeps shrinking relative to the others
    # the KPI build ties to the sum of the segments every year, and the note shows the gap
    run = dt.run(out["schedules"]["driver_trees"][group["key"]], "base", out["schedules"]["base"]["periods"])
    st = out["statements"]["base"]
    for i, p in enumerate(st["periods"][1:], start=1):
        seg_sum = sum(line["values"][i] for line in st["segments"]["lines"])
        assert seg_sum == pytest.approx(run.revenue[p], abs=0.05)
    row = next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"].endswith("othermember"))
    assert "own trend, scaled to the build" in row["method"]
    assert "segments' own trends sum to" in row["rationale"] and "Paid members" not in row["method"]


def test_each_segment_stays_in_case_order_and_revenue_moves_with_the_case():
    payload, trees = propose(_members_company())
    out = accept_all(payload, trees)
    b, u, d = (_seg_rows(out, c) for c in ("base", "upside", "downside"))
    for driver in b:
        for p in b[driver]:
            assert d[driver][p] < b[driver][p] < u[driver][p]
    rb, ru, rd = _rev(out, "base"), _rev(out, "upside"), _rev(out, "downside")
    assert all(x < y < z for x, y, z in zip(rd[2:], rb[2:], ru[2:], strict=True))
    # the subscribers lever moves the cases by their own growth volatility, said in its note
    group = next(
        t for t in out["schedules"]["driver_trees"].values() if str(t.get("target", "")).startswith("group:")
    )
    subs = next(n for n in group["nodes"] if n["key"] == "subscribers")
    assert subs["spread"]["basis"] == "history" and "subscribers / users (year end) growth" in subs["method"]
    assert not [c for c in out["schedules"]["scenario_checks"] if c.get("kind") == "spread"]


def test_a_segment_without_history_grows_at_the_build_rate_and_says_so():
    split = dt.split_group(
        dt.Result({"FY2025": 300.0, "FY2026E": 330.0, "FY2027E": 360.0}, {}, []),
        {"label": "Paid members", "base_label": "FY2025"},
        ["FY2026E", "FY2027E"],
        {"a": 200.0, "b": 100.0},
        {"a": {"FY2026E": 0.05, "FY2027E": 0.05}},
    )
    assert split is not None
    growth, revenue, note = split
    assert revenue["a"]["FY2026E"] + revenue["b"]["FY2026E"] == pytest.approx(330.0)
    assert growth["a"]["FY2026E"] < growth["b"]["FY2026E"]  # b follows the build, a its slower own trend
    assert "1 segment(s) without a history of their own grow at the build's rate" in note


# ------------------------------------------------------------------ net new ARR (any level KPI by quarter)
def _arr_facts(quarters_: dict[str, float]) -> list[dict[str, Any]]:
    from tests.unit.stage4.test_segment_build import three_segments

    return (
        three_segments()
        + q3m("revenue", QUARTERS)
        + quarterly("doc.segments.arr", "Total ending ARR", quarters_)
    )


def _group(facts: list[dict], guidance: list[dict] | None = None) -> dict:
    from erw.agents.base import AgentContext
    from erw.agents.stage4_drivers import DriverTreeAgent
    from erw.domain.models import StageId, StageInput

    payload, _ = propose(facts)
    payload["guidance_track"] = guidance or []
    inp = StageInput(inherited={"history": {"facts": facts}, "business": {}})
    ctx = AgentContext(run_id="", stage=StageId.FORECAST, input=inp, current_payload=payload)
    trees = DriverTreeAgent().propose(ctx)
    return next(t for t in tree_values(trees) if t["target"].startswith(dt.GROUP_PREFIX))


def test_net_new_arr_uses_guidance_for_the_year_end_and_the_quarters_trend():
    guide = {"metric": "kpi.arr", "period": "FY2026", "value": 1160.0, "label": "Total ARR", "cited_by": "Co"}
    g = _group(_arr_facts({"Q2 FY2026": 1080.0, "Q3 FY2026": 1100.0}), [GUIDE_Q4, guide])
    assert g["anchor"]["levels"]["arr"] == 1160.0  # the guided year end, not Q3 + one more +20
    nn = next(n for n in g["nodes"] if n["key"] == "net_new_arr")
    # Q3 reported +20 and Q4 guided +60: average 40 x 4 = 160 a year (not the last quarter's 80)
    assert nn["values"]["base"]["FY2027E"] == pytest.approx(160.0)
    assert "1 reported, 1 guided" in nn["method"] and "seasonality is not known" in nn["method"]
    arr = next(n for n in g["nodes"] if n["key"] == "arr")
    assert "from guidance (Total ARR, Co)" in arr["method"]


def test_four_quarters_of_changes_carry_the_seasonality():
    q = {"Q2 FY2025": 900.0, "Q3 FY2025": 920.0, "Q4 FY2025": 1000.0, "Q1 FY2026": 1010.0}
    q |= {"Q2 FY2026": 1030.0, "Q3 FY2026": 1050.0}
    g = _group(_arr_facts(q))
    nn = next(n for n in g["nodes"] if n["key"] == "net_new_arr")
    # Q4 FY2025 +80, Q1 +10, Q2 +20, Q3 +20: the strong fourth quarter is in the run rate (130)
    assert nn["values"]["base"]["FY2027E"] == pytest.approx(130.0)
    assert "the last four quarters' changes" in nn["method"] and "seasonality is in it" in nn["method"]


def test_the_cases_move_arr_growth_not_a_few_per_cent_of_the_flow():
    g = _group(_arr_facts({"Q2 FY2026": 1080.0, "Q3 FY2026": 1100.0}))
    nn = next(n for n in g["nodes"] if n["key"] == "net_new_arr")
    end = g["anchor"]["levels"]["arr"]
    spread = nn["spread"]["value"]
    assert nn["values"]["upside"]["FY2027E"] - nn["values"]["base"]["FY2027E"] == pytest.approx(end * spread)
    assert (
        nn["values"]["downside"]["FY2027E"]
        < nn["values"]["base"]["FY2027E"]
        < nn["values"]["upside"]["FY2027E"]
    )
    assert "Upside / downside" in nn["method"]


# ------------------------------------------------------------------ brokers' range and guidance helpers
STREET = {
    "revenue": {
        "A": {"FY2026": 100.0, "FY2027": 110.0},
        "B": {"FY2026": 100.0, "FY2027": 114.0},
        "C": {"FY2027": 200.0},  # no year before: its growth is unknown, so it is not used
    }
}


def test_brokers_range_is_half_the_spread_of_their_own_growth():
    r = sd.street_range(STREET, "revenue", "Total revenue", ["FY2026E", "FY2027E"])
    assert r is not None and r["period"] == "FY2027E" and r["brokers"] == ["A", "B"]
    assert r["half_range"] == pytest.approx(0.02)
    assert sd.street_range({"revenue": {"A": STREET["revenue"]["A"]}}, "revenue", "x", ["FY2027E"]) is None


def test_guidance_for_a_level_is_read_only_for_its_own_metric_and_full_years():
    track = [
        {"metric": "kpi.arr", "period": "FY2026", "value": 1160.0, "label": "ARR", "cited_by": "Co"},
        {"metric": "kpi.arr", "period": "Q4 FY2026", "value": 1150.0},
        {"metric": "revenue", "period": "FY2026", "value": 9.0},
    ]
    assert sd.guided_levels(track, "kpi.arr") == {"FY2026": {"value": 1160.0, "source": "ARR, Co"}}
    assert sd.guided_levels(track, "") == {}


def test_unreadable_broker_notes_give_no_range_and_say_nothing_about_brokers(monkeypatch):
    from erw.services import research_docs

    def boom(*_a: Any, **_k: Any) -> list:
        raise OSError("documents folder unreadable")

    monkeypatch.setattr(research_docs, "forecast_lines", boom)
    assert sd._street_lines("run_x") == {}
    from erw.agents.base import AgentContext
    from erw.agents.stage4_drivers import DriverTreeAgent
    from erw.domain.models import StageId, StageInput

    facts = _members_company()
    payload, _ = propose(facts)
    inp = StageInput(inherited={"history": {"facts": facts}, "business": {}})
    trees = DriverTreeAgent().propose(
        AgentContext(run_id="run_x", stage=StageId.FORECAST, input=inp, current_payload=payload)
    )
    for t in tree_values(trees):
        assert "street_range" not in t
        for n in t["nodes"]:
            assert "broker" not in str((n.get("spread") or {}).get("method") or "")


# ------------------------------------------------------------------ the collapse check
def _statements(rev: dict[str, list[float]], oi: dict[str, list[float]]) -> dict[str, Any]:
    periods = ["FY2025A", "FY2026E", "FY2027E", "FY2028E"]
    return {
        c: {"periods": periods, "income_statement": {"revenue": rev[c], "operating_income": oi[c]}}
        for c in rev
    }


RATES = {"revenue_growth": {"by_year": {"FY2022": 0.10, "FY2023": 0.14, "FY2024": 0.08, "FY2025": 0.12}}}


def test_a_collapsed_revenue_spread_is_warned_with_its_basis():
    rev = {
        "base": [100.0, 110.0, 121.0, 133.0],
        "upside": [100.0, 110.2, 121.3, 133.3],
        "downside": [100.0, 109.8, 120.7, 132.6],
    }
    oi = {
        "base": [20.0, 22.0, 24.0, 26.0],
        "upside": [20.0, 24.0, 27.0, 30.0],
        "downside": [20.0, 19.0, 20.0, 21.0],
    }
    checks = fc.scenario_checks(_statements(rev, oi), RATES)
    spread = [c for c in checks if c.get("kind") == "spread"]
    assert len(spread) == 1 and spread[0]["periods"] == ["FY2027E"]
    msg = spread[0]["message"]
    assert "Revenue spread collapsed" in msg and "mostly margins separate the cases" in msg
    assert "revenue growth volatility" in msg and "FY2022-FY2025" in msg


def test_a_spread_matching_the_history_passes_and_no_history_means_no_check():
    rev = {
        "base": [100.0, 110.0, 121.0, 133.0],
        "upside": [100.0, 112.0, 126.0, 141.0],
        "downside": [100.0, 108.0, 116.0, 125.0],
    }
    oi = {c: [10.0, 11.0, 12.0, 13.0] for c in rev}
    assert not [c for c in fc.scenario_checks(_statements(rev, oi), RATES) if c.get("kind") == "spread"]
    flat = {c: [100.0, 110.0, 121.0, 133.0] for c in rev}
    assert not [c for c in fc.scenario_checks(_statements(flat, oi), {}) if c.get("kind") == "spread"]
    # the brokers' range alone is a basis too
    assert [c for c in fc.scenario_checks(_statements(flat, oi), {}, 0.03) if c.get("kind") == "spread"]


def test_guidance_accepted_after_the_build_updates_the_implied_ratio_and_its_text():
    """Dress rehearsal 2: the ARR note said 26,746 while the row showed 26,601 (guidance came later)."""
    payload, trees = propose(_arr_facts({"Q2 FY2026": 1080.0, "Q3 FY2026": 1100.0}))
    group = next(t for t in tree_values(trees) if t["target"].startswith(dt.GROUP_PREFIX))
    built = group["anchor"]["revenue"]["base"]
    guide = dict(GUIDE_Q4, value=320.0, low=315.0, high=325.0)
    payload["guidance_track"] = [guide]  # accepted after the build: FY2026E = 803 + 320
    out = accept_all(payload, trees)
    assert abs(built - 1123.0) > 10
    t = out["schedules"]["driver_trees"][group["key"]]
    real = next(n for n in t["nodes"] if n["key"] == "realization")
    assert "revenue 1,123" in real["method"] and f"{built:,.0f}" not in real["method"]
    avg = float(real["method"].rsplit("average level ", 1)[1].replace(",", ""))
    assert real["values"]["base"]["FY2027E"] == pytest.approx(1123.0 / avg, rel=1e-3)
    assert out["statements"]["base"]["income_statement"]["revenue"][1] == pytest.approx(1123.0, abs=0.01)
    # compiling again changes nothing (the refresh is recorded in the tree)
    from erw.engine.forecast import recalc

    again = recalc(out)
    assert again["schedules"]["driver_trees"][group["key"]] == t
