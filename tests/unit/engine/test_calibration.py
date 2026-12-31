"""The rules every template's default drivers follow (SaaS rehearsal gap 8): a calibrated current year is
shared among the build's drivers and later years glide (no cliff), a year-on-year jump beyond the company's
own history is flagged, and a scenario value stays inside a range tied to that history and the industry's.
The rules on their own, then through the general, bank and SaaS templates."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from erw.engine import bank_model as bm
from erw.engine import calibration as cal
from erw.engine import forecast as fc
from erw.engine import sanity
from erw.engine.history import base_rates, base_year, history_table
from erw.ingest import industry_library
from tests.unit.engine import test_saas_model as saas_tests
from tests.unit.engine import test_sanity as sanity_tests
from tests.unit.engine.bank_fixture import bank_facts, companyfacts
from tests.unit.engine.test_latest import REV, REV_Q, annual, q3m
from tests.unit.stage4.test_driver_tree import propose
from tests.unit.stage4.test_segment_build import accept_all

P5 = ["FY2026E", "FY2027E", "FY2028E", "FY2029E", "FY2030E"]


def hist(by_year: dict[str, float], latest: float | None = None) -> dict[str, Any]:
    vals = list(by_year.values())
    out: dict[str, Any] = {"by_year": dict(by_year), "last": vals[-1], "min": min(vals), "max": max(vals)}
    if latest is not None:
        out["latest"] = {"value": latest, "period": "twelve months to 2026-09-30"}
    return out


# ------------------------------------------------------------------ 1. share and glide
def test_glide_fades_the_current_years_change_in_a_straight_line_to_the_last_year() -> None:
    values = dict(zip(P5, [0.15, 0.03, 0.03, 0.03, 0.03], strict=True))
    out = cal.glide(values, P5, 0.12)
    assert list(out.values()) == pytest.approx([0.15, 0.12, 0.09, 0.06, 0.03])
    assert values["FY2027E"] == 0.03  # the path passed in is not changed
    # nothing to glide over with two forecast years, or without a change
    assert cal.glide(values, P5[:2], 0.12) == values
    assert cal.glide(values, P5, 0.0) == values


def test_share_keeps_the_builds_own_mix() -> None:
    got = cal.share({"retention": 0.20, "new": 0.05}, 0.30)
    assert got == pytest.approx({"retention": 0.24, "new": 0.06})
    # a part at or below zero has no proportion to keep: the difference is added in equal amounts
    got = cal.share({"retention": -0.02, "new": 0.05}, 0.09)
    assert got == pytest.approx({"retention": 0.01, "new": 0.08})
    assert cal.share({}, 0.1) == {}


# ------------------------------------------------------------------ 2. jumps
def test_a_cliff_after_one_calibrated_year_is_a_jump() -> None:
    h = hist({"FY2023": 0.05, "FY2024": 0.04, "FY2025": 0.045})
    got = cal.jumps(
        dict(zip(P5, [0.157, 0.034, 0.031, 0.027, 0.023], strict=True)), P5, h, "growth", "FY2025"
    )
    assert got is not None
    # the fall after the calibrated year is the larger of the two moves
    assert (got["from"], got["to"]) == ("FY2026E", "FY2027E") and got["move"] == pytest.approx(-0.123)
    assert got["largest"] == pytest.approx(0.01) and got["steps"] == 2
    # the same change glided is not
    glided = cal.glide(dict(zip(P5, [0.050, 0.034, 0.031, 0.027, 0.023], strict=True)), P5, 0.0)
    assert cal.jumps(glided, P5, h, "growth", "FY2025") is None


def test_the_first_year_is_measured_from_the_latest_reported_level() -> None:
    h = hist({"FY2023": 0.066, "FY2024": 0.068, "FY2025": 0.066}, latest=0.074)
    flat = dict.fromkeys(P5, 0.074)
    assert cal.jumps(flat, P5, h, "margin", "FY2025") is None  # starts where the company is
    stale = dict.fromkeys(P5, 0.04)
    got = cal.jumps(stale, P5, h, "margin", "FY2025")
    assert got is not None and got["from_value"] == pytest.approx(0.074) and got["to"] == "FY2026E"


def test_a_steady_glide_is_never_a_jump_however_fast() -> None:
    # growth that never moved by more than a point in the history, gliding down 2.4 points a year
    h = hist({"FY2022": 0.11, "FY2023": 0.10, "FY2024": 0.11, "FY2025": 0.105})
    path = dict(zip(P5, [0.127, 0.103, 0.078, 0.054, 0.03], strict=True))
    assert cal.jumps(path, P5, h, "growth", "FY2025") is None
    # the same first year followed by a drop to the old path is one
    cliff = dict(zip(P5, [0.127, 0.056, 0.047, 0.039, 0.03], strict=True))
    got = cal.jumps(cliff, P5, h, "growth", "FY2025")
    assert got is not None and got["to"] == "FY2027E" and got["typical"] == pytest.approx(0.009, abs=1e-3)


def test_a_first_year_set_from_reported_quarters_is_not_measured_against_last_year() -> None:
    h = hist({"FY2023": 0.05, "FY2024": 0.04, "FY2025": 0.045})
    path = dict(zip(P5, [0.12, 0.10, 0.08, 0.06, 0.04], strict=True))
    got = cal.jumps(path, P5, h, "growth", "FY2025")
    assert got is not None and got["from"] == "FY2025"
    assert cal.jumps(path, P5, h, "growth", "FY2025", first_reported=True) is None


def test_too_short_a_history_lists_only_an_unmistakable_cliff() -> None:
    two = hist({"FY2024": 0.05, "FY2025": 0.042})
    assert cal.largest_step(two["by_year"]) is None
    # the rehearsal's case: 15.7% of last year's revenue from new customers, then 3.4%
    got = cal.jumps(dict(zip(P5, [0.157, 0.034, 0.031, 0.027, 0.023], strict=True)), P5, two, "growth")
    assert got is not None and got["largest"] is None and got["move"] == pytest.approx(-0.123)
    # a move 1.7x the path's typical one is not enough without a history to measure it against
    mild = dict(zip(P5, [0.122, 0.092, 0.074, 0.056, 0.038], strict=True))
    assert cal.jumps(mild, P5, two, "growth", first_reported=True) is None
    # a kind with no notion of a step (an amount) is not checked
    assert cal.jumps(dict.fromkeys(P5, 500.0), P5, hist({"a": 1.0, "b": 2.0, "c": 3.0}), "amount") is None


# ------------------------------------------------------------------ 3. scenario ranges
IND = {"low": 0.90, "high": 1.40, "source": "industry library default"}


def test_a_case_range_is_the_own_range_widened_and_cut_by_the_industry_range() -> None:
    h = hist({"FY2023": 1.20, "FY2024": 1.15, "FY2025": 1.12})
    rng = cal.case_range(h, "margin", IND, label="Net revenue retention")
    assert rng is not None and (rng.low, rng.high) == pytest.approx((1.07, 1.25))
    assert "its own reported range 112.0% to 120.0%" in rng.why and "industry library default" in rng.why
    # the industry floor cuts an own range that would go below it
    low = cal.case_range(hist({"FY2023": 0.99, "FY2024": 0.95, "FY2025": 0.92}), "margin", IND)
    assert low is not None and low.low == pytest.approx(0.90)
    # a company already outside the industry range is not pulled into it
    out = cal.case_range(hist({"FY2023": 0.88, "FY2024": 0.86, "FY2025": 0.85}), "margin", IND)
    assert out is not None and out.low == pytest.approx(0.83)


def test_two_reported_years_are_not_a_range_of_their_own() -> None:
    two = hist({"FY2024": 1.27, "FY2025": 1.25})
    rng = cal.case_range(two, "margin", IND)
    assert rng is not None and (rng.low, rng.high) == (0.90, 1.40) and "own reported range" not in rng.why
    # neither a history nor an industry range: nothing to hold to, and nothing is invented
    assert cal.case_range(two, "margin", None) is None
    assert cal.case_range(None, "margin", None) is None


def test_hold_brings_a_case_back_to_the_edge_and_never_across_the_base() -> None:
    rng = cal.Range(1.05, 1.25, "its own range")
    case, held = cal.hold([1.02, 1.04, 1.10], [1.12, 1.10, 1.08], rng)
    assert case == [1.05, 1.05, 1.10] and held == [0, 1]
    assert cal.held_note(P5, held, rng) == "; FY2026E-FY2027E held inside its own range"
    # an upside above the top
    assert cal.hold([1.30], [1.20], rng)[0] == [1.25]
    # the base itself is below the range (a fade with its own reason): the case keeps its distance, or
    # with strict equals the base, and is never moved to the other side of it
    assert cal.hold([1.00], [1.03], rng) == ([1.00], [])
    assert cal.hold([1.00], [1.03], rng, strict=True) == ([1.03], [0])
    assert cal.hold([1.00], [1.03], None) == ([1.00], [])
    assert cal.held_note(P5, [], rng) == ""


# ------------------------------------------------------------------ the jump flag (erw.engine.sanity)
def _with_row(driver: str, values: list[float], by_year: dict[str, float]) -> dict[str, Any]:
    f = sanity_tests.forecast(rates={driver: sanity_tests.rate(by_year)})
    periods = f["schedules"]["base"]["periods"]
    f["assumptions"].append(
        {"driver": driver, "case": "base", "values": dict(zip(periods, values, strict=True))}
    )
    return f


def test_a_jump_in_any_driver_is_flagged_with_the_numbers_and_never_blocks() -> None:
    f = _with_row(
        "capex_pct", [0.12, 0.04, 0.04], {"FY2022": 0.04, "FY2023": 0.045, "FY2024": 0.04, "FY2025": 0.04}
    )
    result = sanity.Result()
    sanity.jump_checks(result, f)
    flag = next(x for x in result.flags if x.id == "history.jump.capex_pct")
    assert "12.0%" in flag.text and "4.0%" in flag.text and "1.5x" in flag.text
    assert flag.group == sanity.HISTORY and flag.stage == 4
    # a steady path raises nothing
    calm = _with_row(
        "capex_pct", [0.042, 0.041, 0.04], {"FY2022": 0.04, "FY2023": 0.045, "FY2024": 0.04, "FY2025": 0.04}
    )
    result = sanity.Result()
    sanity.jump_checks(result, calm)
    assert not result.flags


def test_a_driver_with_two_reported_years_is_checked_against_its_own_path_and_says_so() -> None:
    two = {"FY2024": 0.04, "FY2025": 0.04}
    result = sanity.Result()
    sanity.jump_checks(result, _with_row("capex_pct", [0.05, 0.045, 0.04], two))
    assert not result.flags
    assert any(u["id"] == "history.jump" and "Capex" in u["reason"] for u in result.unavailable)
    # an unmistakable cliff is still listed, and the text says history could not be used
    result = sanity.Result()
    f = _with_row("capex_pct", [0.20, 0.04, 0.04], two)
    f["assumptions"][-1]["method"] = "Current year from reported quarters (FY2026E)"
    sanity.jump_checks(result, f)
    flag = next(x for x in result.flags if x.id == "history.jump.capex_pct")
    assert "fewer than three reported years" in flag.text


# ------------------------------------------------------------------ general template
def test_general_template_later_years_glide_from_the_calibrated_current_year() -> None:
    facts = annual() + q3m("revenue", REV_Q)
    payload, trees = propose(facts)
    out = accept_all(payload, trees)
    off = copy.deepcopy(out)
    off["schedules"]["current_year"]["apply"] = False
    off = fc.recalc(off)

    def growth(p: dict[str, Any], case: str = "base") -> list[float]:
        row = next(a for a in p["assumptions"] if a["case"] == case and a["driver"] == "revenue_growth")
        return list(row["values"].values())

    on, plain = growth(out), growth(off)
    delta = on[0] - plain[0]
    assert delta > 0.02  # three quarters up 9% on last year's against a default of about 4%
    n = len(on)
    for i in range(1, n):
        assert on[i] - plain[i] == pytest.approx(delta * (n - 1 - i) / (n - 1), abs=2e-4), i
    assert on[-1] == pytest.approx(plain[-1], abs=1e-6)
    # the cases keep their distance from the base after the current year
    up, up_plain = growth(out, "upside"), growth(off, "upside")
    assert up[2] - up_plain[2] == pytest.approx(on[2] - plain[2], abs=2e-4)
    # no cliff is left to flag, and recalculating does not glide a second time
    result = sanity.Result()
    sanity.jump_checks(result, out)
    assert "history.jump.revenue_growth" not in {f.id for f in result.flags}
    assert fc.recalc(copy.deepcopy(out))["assumptions"] == out["assumptions"]
    assert REV[2025] == 1000.0


# ------------------------------------------------------------------ SaaS template
def _row(p: dict[str, Any], driver: str, case: str = "base") -> dict[str, Any]:
    return next(a for a in p["assumptions"] if a["case"] == case and a["driver"] == driver)


def _snow_with_quarters(models: dict[str, Any], lift: float = 1.08) -> tuple[dict[str, Any], dict[str, Any]]:
    """Snowflake's retention build with three reported quarters that run ``lift`` above what the annual
    defaults give for the year."""
    out = copy.deepcopy(models["snow"])
    rev = out["statements"]["base"]["income_statement"]["revenue"]
    prior = {f"Q{i} FY2026": rev[0] * w for i, w in zip((1, 2, 3, 4), (0.23, 0.24, 0.26, 0.27), strict=True)}
    g = rev[1] / rev[0] * lift
    period = out["schedules"]["base"]["periods"][0]
    out["schedules"]["current_year"] = {
        "fy": period.rstrip("E"),
        "period": period,
        "line": "revenue",
        "apply": True,
        "quarters": {f"Q{i} {period.rstrip('E')}": prior[f"Q{i} FY2026"] * g for i in (1, 2, 3)},
        "prior": prior,
    }
    return models["snow"], fc.recalc(out)


def test_saas_current_year_is_shared_between_retention_and_new_business_and_glides(
    models: dict[str, Any],
) -> None:
    before, after = _snow_with_quarters(models)
    assert before["schedules"]["base"]["saas"]["revenue_mode"] == "retention"
    periods = before["schedules"]["base"]["periods"]
    moved = {}
    for d in ("rev_nrr", "new_customer_pct"):
        b, a = list(_row(before, d)["values"].values()), list(_row(after, d)["values"].values())
        moved[d] = a[0] - b[0]
        assert a[0] > b[0], d  # both drivers carry the stronger year, not one of them
        # later years glide: the change fades in a straight line to nothing by the last year
        n = len(periods)
        for i in range(1, n):
            assert a[i] - b[i] == pytest.approx(moved[d] * (n - 1 - i) / (n - 1), abs=2e-4), (d, i)
        assert _row(after, d)["method"].startswith("Current year from reported quarters")
    # in the build's own proportions: each part of growth is scaled by the same factor
    b_nrr, b_new = (next(iter(_row(before, d)["values"].values())) for d in ("rev_nrr", "new_customer_pct"))
    assert moved["rev_nrr"] / (b_nrr - 1) == pytest.approx(moved["new_customer_pct"] / b_new, rel=0.02)
    # the year is the reported quarters plus the estimate, and no cliff is left to flag
    cy = after["schedules"]["current_year"]
    ytd = sum(cy["quarters"].values())
    assert after["statements"]["base"]["income_statement"]["revenue"][1] > ytd
    result = sanity.Result()
    sanity.jump_checks(result, after)
    assert not {f.id for f in result.flags} & {"history.jump.rev_nrr", "history.jump.new_customer_pct"}


def test_saas_recalculating_never_glides_twice_and_keeps_an_analysts_later_years(
    models: dict[str, Any],
) -> None:
    _, after = _snow_with_quarters(models)
    again = fc.recalc(copy.deepcopy(after))
    assert again["assumptions"] == after["assumptions"]
    # the analyst sets a later year: the next recalculation leaves it alone
    edited = copy.deepcopy(after)
    row = _row(edited, "new_customer_pct")
    last = list(row["values"])[-1]
    row["values"][last] = 0.011
    assert _row(fc.recalc(edited), "new_customer_pct")["values"][last] == 0.011


def test_saas_one_calibrated_driver_left_as_a_cliff_is_flagged(models: dict[str, Any]) -> None:
    # the stored shape before this rule: the whole gap on new customers in the first year only
    out = copy.deepcopy(models["snow"])
    row = _row(out, "new_customer_pct")
    first = next(iter(row["values"]))
    rates = out["schedules"]["base_rates"].setdefault("new_customer_pct", None)
    if not rates or cal.largest_step(rates.get("by_year")) is None:
        out["schedules"]["base_rates"]["new_customer_pct"] = hist(
            {"FY2024": 0.06, "FY2025": 0.05, "FY2026": 0.04}
        )
    row["values"][first] = 0.157
    result = sanity.Result()
    sanity.jump_checks(result, out)
    assert "history.jump.new_customer_pct" in {f.id for f in result.flags}


def test_saas_cases_keep_retention_inside_the_range_and_say_why(models: dict[str, Any]) -> None:
    ranges = industry_library.driver_ranges("software_saas")
    assert ranges["arr_nrr"]["low"] == 0.90 and ranges["arr_grr"]["high"] == 1.0
    for tk in ("crwd", "snow"):
        out = models[tk]
        for d in ("arr_nrr", "rev_nrr"):
            rows = [a for a in out["assumptions"] if a["driver"] == d]
            if not rows:
                continue
            base = list(next(a for a in rows if a["case"] == "base")["values"].values())
            rng = cal.case_range(out["schedules"]["base_rates"].get(d), "margin", ranges.get(d))
            assert rng is not None
            for a in rows:
                for v, b in zip(a["values"].values(), base, strict=True):
                    # inside the range, or where the base's own fade is below it, never below the base
                    assert v >= min(rng.low, b) - 1e-6, (tk, d, a["case"])
                    assert v <= max(rng.high, b) + 1e-6, (tk, d, a["case"])
    # a scenario's growth shift is not lost when retention is held: new business takes the rest
    rev = {c: models["snow"]["statements"][c]["income_statement"]["revenue"][-1] for c in fc.CASES}
    assert rev["upside"] > rev["base"] > rev["downside"]


@pytest.fixture(scope="module")
def models() -> dict[str, dict[str, Any]]:
    return {tk: saas_tests._model(tk) for tk in ("crwd", "snow")}


# ------------------------------------------------------------------ bank template
def _bank_rows(rates_over: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[tuple[str, str], Any]]:
    facts = bank_facts(companyfacts("jpm_bank"))
    t = history_table(facts)
    base = base_year(t)
    assert base is not None
    base["template"], base["bank"], base["template_from"] = "bank", bm.bank_base(t, []), "banks"
    rates = {**base_rates(t), **bm.bank_rates(t), **rates_over}
    rows = fc.default_cases(base, rates, {"value": 300.0, "date": "2026-11-24"}, None)
    return rates, {(a["case"], a["driver"]): a for a in rows}


def test_bank_cases_stay_inside_the_banks_own_range_and_the_industry_range() -> None:
    ranges = industry_library.driver_ranges("banks")
    assert ranges["efficiency_ratio"]["high"] == 0.85
    # a bank whose efficiency ratio swung widely: the downside would go past 85%
    wild = {"FY2021": 0.55, "FY2022": 0.82, "FY2023": 0.58, "FY2024": 0.60, "FY2025": 0.84}
    vals = list(wild.values())
    over = {**hist(wild), "avg3": sum(vals[-3:]) / 3, "years": list(wild)[-3:]}
    rates, rows = _bank_rows({"efficiency_ratio": over})
    down = rows[("downside", "efficiency_ratio")]
    assert max(down["values"].values()) == pytest.approx(0.85)
    assert "held inside" in down["method"] and "industry range" in down["method"]
    base = next(iter(rows[("base", "efficiency_ratio")]["values"].values()))
    up = next(iter(rows[("upside", "efficiency_ratio")]["values"].values()))
    assert up < base <= 0.85
    # the fixture's own history: cases are inside the range and nothing needs holding
    rates, rows = _bank_rows({})
    for d in ("efficiency_ratio", "nim", "loan_yield", "deposit_cost", "nco_rate", "credit_cost"):
        for case in ("upside", "downside"):
            a = rows.get((case, d))
            if a is None:
                continue
            rng = cal.case_range(rates.get(d), "rate", ranges.get(d))
            if rng is not None:
                assert all(rng.low - 1e-6 <= v <= rng.high + 1e-6 for v in a["values"].values()), (d, case)


def test_no_range_for_a_driver_means_no_hold_and_nothing_invented() -> None:
    assert industry_library.driver_ranges(None) == {}
    assert industry_library.driver_ranges("no_such_module") == {}
    # the general fallback has no industry range: only the company's own history can hold a case
    assert cal.case_range(hist({"FY2024": 0.6, "FY2025": 0.6}), "margin", None) is None


def test_general_template_never_applies_a_block_left_from_last_year() -> None:
    # the first forecast year moved on while the block still holds last year's quarters (a 10-K closed the
    # year, an earnings update rolled the model): applied, it set the new year to last year's estimate
    from erw.engine import quarters as qt

    facts = annual() + q3m("revenue", REV_Q)
    payload, trees = propose(facts)
    out = accept_all(payload, trees)
    first = out["schedules"]["base"]["periods"][0]
    last = f"FY{int(first[2:6]) - 1}"

    def rev(p: dict[str, Any]) -> list[float]:
        return list(p["statements"]["base"]["income_statement"]["revenue"])

    block = copy.deepcopy(out["schedules"]["current_year"])
    block["quarters"] = {k: v * 1.5 for k, v in block["quarters"].items()}  # so applying it would show
    plain = copy.deepcopy(out)
    del plain["schedules"]["current_year"]
    plain = fc.recalc(plain)
    live = copy.deepcopy(out)
    live["schedules"]["current_year"] = block
    live = fc.recalc(live)
    assert rev(live)[1] > rev(plain)[1] * 1.1  # the test has teeth: for its own year the block moves it
    stale = copy.deepcopy(out)
    stale["schedules"]["current_year"] = {**block, "fy": last, "period": f"{last}E"}
    got = fc.recalc(stale)
    assert "current_year" not in got["schedules"] and "quarters" not in got["schedules"]
    note = got["schedules"][qt.RETIRED]
    assert note["fy"] == last and note["first"] == first and "Run the Stage 4 agents again" in note["reason"]
    assert rev(got) == pytest.approx(rev(plain))
    assert [a["values"] for a in got["assumptions"]] == [a["values"] for a in plain["assumptions"]]
