"""The profit of a year in progress from its reported quarters (erw.engine.year_in_progress), for any company
on the general model: a seasonal company, a one-off, lines that cannot be read, guidance, edits, the switch.
Invented companies."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from erw.agents.stage4_forecast import _current_year
from erw.engine import forecast as fc
from erw.engine import quarters, sanity
from erw.engine import year_in_progress as yp
from erw.engine.history import base_rates, base_year, history_table
from erw.engine.quarters import current_year_block

QS = [("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30")]
REVENUE = {
    2024: [200.0, 200.0, 200.0, 400.0],
    2025: [210.0, 210.0, 210.0, 420.0],
    2026: [220.0, 220.0, 220.0],
}
# a holiday quarter: 20% of sales against 5% in the others, every year
MARGIN = {2024: [0.05, 0.05, 0.05, 0.20], 2025: [0.05, 0.05, 0.05, 0.20], 2026: [0.06, 0.06, 0.06]}


def fact(item: str, period: str, value: float) -> dict[str, Any]:
    return {
        "line_item": item,
        "period": period,
        "value": value,
        "scale": 1_000_000,
        "unit": "USD",
        "status": "approved",
        "source": f"10-Q; us-gaap:{item}",
    }


def facts(margin: dict[int, list[float]] | None = None, this: int = 3) -> list[dict[str, Any]]:
    """Gross margin 30 points over the operating margin; $2m a quarter of interest; 25% tax; 100m shares,
    98m in the year in progress."""
    margin = margin or MARGIN
    out = []
    for y, revs in {2023: [190.0, 190.0, 190.0, 380.0], **REVENUE}.items():
        ms = margin.get(y, margin[2024])
        rows = []
        for r, m in zip(revs, ms, strict=True):
            op = r * m
            rows.append(
                {
                    "revenue": r,
                    "gross_profit": op + 0.3 * r,
                    "sga": 0.3 * r,
                    "operating_income": op,
                    "interest_expense": 2.0,
                    "pretax_income": op - 2,
                    "income_tax": (op - 2) * 0.25,
                    "net_income": (op - 2) * 0.75,
                }
            )
        if y < 2026:
            fy = f"FY {y}-01-01..{y}-12-31"
            out += [fact(k, fy, sum(r[k] for r in rows)) for k in rows[0]]
            out += [fact("diluted_shares", fy, 100.0), fact("capex", fy, 30), fact("da", fy, 25)]
            for k, v in (("cash", 100), ("equity", 500), ("total_assets", 900), ("long_term_debt", 160)):
                out.append(fact(k, f"at {y}-12-31", v))
        if y > 2023:
            for (a, b), r in list(zip(QS, rows[:3], strict=True))[: this if y == 2026 else 3]:
                p = f"3M {y}-{a}..{y}-{b}"
                out += [fact(k, p, v) for k, v in r.items()]
                out.append(fact("diluted_shares", p, 98.0 if y == 2026 else 100.0))
    return out


def payload(rows: list[dict[str, Any]], guidance: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    t = history_table(rows)
    base = base_year(t)
    assert base is not None
    rates = base_rates(t)
    return {
        "schedules": {
            "base": base,
            "base_rates": rates,
            "current_year": current_year_block(rows, base, t.fy_ends, guidance or []),
        },
        "guidance_track": guidance or [],
        "assumptions": fc.default_cases(base, rates),
    }


def first(out: dict[str, Any], line: str, case: str = "base", i: int = 1) -> float:
    return float(out["statements"][case]["income_statement"][line][i])


def margin(out: dict[str, Any], i: int = 1) -> float:
    return first(out, "operating_income", i=i) / first(out, "revenue", i=i)


def row(out: dict[str, Any], driver: str, case: str = "base") -> dict[str, Any]:
    return next(a for a in out["assumptions"] if (a["case"], a["driver"]) == (case, driver))


def off(p: dict[str, Any]) -> dict[str, Any]:
    got = yp.switch(p, False)
    assert got is not None
    return got


def test_a_holiday_quarter_is_not_a_run_rate() -> None:
    out = fc.recalc(payload(facts()))
    rest = out["schedules"][yp.SUMMARY]["lines"]["operating_income"]["rest"]["Q4 FY2026"]
    q4 = first(out, "revenue") - 660
    # the three quarters stand 6 points under their year and Q4 9 points over it, in both prior years
    assert 0.20 < rest / q4 < 0.22
    assert first(out, "operating_income") == pytest.approx(660 * 0.06 + rest, abs=0.05)
    assert out["schedules"]["year_implied"]["rows"][0]["side"] == ""


def test_the_model_gives_the_estimate_down_to_eps_and_still_balances() -> None:
    out = fc.recalc(payload(facts()))
    lines = out["schedules"][yp.SUMMARY]["lines"]
    for key in ("gross_profit", "operating_income", "interest_expense", "net_income"):
        assert first(out, key) == pytest.approx(lines[key]["total"], abs=0.05), key
    assert first(out, "diluted_shares") == pytest.approx(98, abs=0.01)
    assert first(out, "eps_diluted") == pytest.approx(lines["net_income"]["total"] / 98, abs=0.01)
    assert all(out["model_checks"].values())
    # later years: the annual defaults, and no other income
    before = fc.recalc(off(payload(facts())))
    assert margin(out, 2) == pytest.approx(margin(before, 2), abs=1e-4)
    assert first(out, "other_income", i=2) == 0


def test_running_it_twice_changes_nothing_and_the_switch_restores_every_row() -> None:
    plain = fc.recalc(off(payload(facts())))
    on = fc.recalc(payload(facts()))
    assert on["statements"] != plain["statements"]
    again = fc.recalc(copy.deepcopy(on))
    assert again["statements"] == on["statements"] and again["assumptions"] == on["assumptions"]
    back = fc.recalc(off(on))
    assert back["statements"] == plain["statements"]
    assert back["assumptions"] == plain["assumptions"]
    assert yp.SUMMARY not in back["schedules"]
    assert back["schedules"]["year_implied"]["rows"]  # the check of the rest of the year stays


def test_a_one_off_is_kept_in_the_year_named_and_not_repeated() -> None:
    hit = {**MARGIN, 2026: [0.06, -0.20, 0.06]}
    clean, out = fc.recalc(payload(facts())), fc.recalc(payload(facts(hit)))
    a, b = (o["schedules"][yp.SUMMARY]["lines"]["operating_income"] for o in (clean, out))
    assert b["ytd"] == pytest.approx(a["ytd"] - 0.26 * 220)
    assert b["rest"]["Q4 FY2026"] == pytest.approx(a["rest"]["Q4 FY2026"], rel=0.06)
    assert [o["quarter"] for o in b["apart"]] == ["Q2 FY2026"]
    flags = {f.id: f for f in sanity.review(out).flags}
    flag = flags["history.margin_apart.Q2_FY2026"]
    assert "do not say whether it was a one-off" in flag.text


def test_last_years_one_off_is_not_taken_for_a_season() -> None:
    flat = {y: [0.10] * 4 for y in (2024, 2025)} | {2026: [0.10] * 3}
    hit = {**flat, 2025: [0.10, 0.10, 0.10, -0.10]}
    out = fc.recalc(payload(facts(hit)))
    rest = out["schedules"][yp.SUMMARY]["lines"]["operating_income"]["rest"]["Q4 FY2026"]
    assert rest / (first(out, "revenue") - 660) == pytest.approx(0.10, abs=0.002)


def test_one_full_year_of_quarters_gives_half_its_season_and_says_so() -> None:
    rows = [f for f in facts() if not f["period"].startswith("3M 2024")]
    out = fc.recalc(payload(rows))
    line = out["schedules"][yp.SUMMARY]["lines"]["operating_income"]
    assert "only one full year" in line["how"]


@pytest.mark.parametrize("gone", ["operating_income", "pretax_income", "diluted_shares"])
def test_a_line_not_read_for_a_quarter_keeps_the_annual_default_and_is_named(gone: str) -> None:
    rows = [f for f in facts() if not (f["line_item"] == gone and f["period"].startswith("3M 2026-04"))]
    if gone == "pretax_income":  # and it cannot be rebuilt: net income and tax do not add up to it
        for f in rows:
            if f["line_item"] == "net_income":
                f["value"] *= 0.9
    p = payload(rows)
    assert any(yp.LABELS[gone] in m for m in p["schedules"]["current_year"]["profit"]["missing"])
    out, plain = (
        fc.recalc(p),
        fc.recalc(payload([f for f in rows if f["line_item"] != gone or "FY" in f["period"]])),
    )
    if gone == "operating_income":
        assert yp.SUMMARY not in out["schedules"] and out["statements"] == plain["statements"]
    elif gone == "pretax_income":
        assert not any(a["driver"] == yp.OTHER for a in out["assumptions"])
        assert any("Net income" in n for n in out["schedules"][yp.SUMMARY]["not_set"])
    else:
        assert "Year in progress" not in row(out, "dilution_pct")["method"]


def test_without_last_years_quarters_nothing_is_estimated() -> None:
    rows = [
        f
        for f in facts()
        if not (f["period"].startswith("3M 2025-07") and f["line_item"] == "operating_income")
    ]
    out = fc.recalc(payload(rows))
    assert yp.SUMMARY not in out["schedules"]
    assert not any(str(a["method"]).startswith(yp.METHOD) for a in out["assumptions"])


def test_no_quarter_reported_changes_nothing() -> None:
    p = payload(facts(this=0))
    assert "profit" not in (p["schedules"]["current_year"] or {})
    out = fc.recalc(p)
    assert not any(a["driver"] == yp.OTHER for a in out["assumptions"])
    assert "other_income" not in out["statements"]["base"]["income_statement"]


def test_an_analysts_edit_is_kept_and_not_cancelled_by_the_other_lines() -> None:
    on = fc.recalc(payload(facts()))
    a = row(on, "opex_pct")
    a["values"] = {**a["values"], "FY2026E": a["values"]["FY2026E"] + 0.01}
    a["method"] = "Analyst input"
    out = fc.recalc(on)
    assert row(out, "opex_pct")["values"] == a["values"]
    assert margin(out) == pytest.approx(margin(fc.recalc(payload(facts()))) - 0.01, abs=1e-4)
    assert out["schedules"][yp.SUMMARY]["released"] == ["opex_pct"]
    assert row(fc.recalc(out), "opex_pct")["values"] == a["values"]


def test_every_case_carries_what_is_reported_and_keeps_its_order() -> None:
    out = fc.recalc(payload(facts()))
    plain = fc.recalc(off(payload(facts())))
    down, mid, up = (first(out, "eps_diluted", c) for c in ("downside", "base", "upside"))
    assert down < mid < up
    width = first(plain, "operating_income", "upside") - first(plain, "operating_income", "downside")
    assert first(out, "operating_income", "upside") - first(out, "operating_income", "downside") < width


def guide(basis: str, metric: str = "operating_margin", period: str = "Q4 FY2026") -> dict[str, Any]:
    return {
        "metric": metric,
        "period": period,
        "low": 0.14,
        "high": 0.16,
        "value": None,
        "basis": basis,
        "unit": "pct",
        "report_date": "2026-10-20",
        "cited_by": "Earnings release",
    }


@pytest.mark.parametrize(("basis", "used"), [("gaap", True), ("", False), ("non_gaap", False)])
def test_only_guidance_on_the_reported_basis_sets_the_margin(basis: str, used: bool) -> None:
    out = fc.recalc(payload(facts(), [guide(basis)]))
    line = out["schedules"][yp.SUMMARY]["lines"]["operating_income"]
    share = line["rest"]["Q4 FY2026"] / (first(out, "revenue") - 660)
    assert ("guidance" in line["how"]) is used
    assert (share == pytest.approx(0.15, abs=1e-3)) is used
    implied = out["schedules"]["year_implied"]["rows"][0]
    assert implied["guidance"]["basis"] == basis  # shown beside ours either way
    flagged = [f for f in sanity.review(out).flags if f.id == "history.rest_of_year.margin"]
    assert bool(flagged) is not used
    if flagged:
        assert "may leave out items" in flagged[0].text


def test_an_implausible_rest_of_the_year_is_flagged_when_the_estimate_is_off() -> None:
    low = {y: [0.02] * 4 for y in (2024, 2025)} | {2026: [0.12] * 3}
    out = fc.recalc(off(payload(facts(low))))
    left = out["schedules"]["year_implied"]["rows"][0]
    assert left["side"] == "below"
    assert any(f.id == "history.rest_of_year.margin" for f in sanity.review(out).flags)


@pytest.mark.parametrize(
    ("eps", "full_year", "side"),
    [
        # two reported cases: an annual average margin over the year left these for the last quarter
        ([0.37, 3.27, 2.17, 1.85, -0.44, 2.44, 1.15], 7.08, "above"),  # $3.93 after $1.15
        ([4.20, 4.62, 4.88, 5.12, 5.47, 7.77, 7.13], 23.73, "below"),  # $3.36 after $7.13
        ([4.20, 4.62, 4.88, 5.12, 5.47, 7.77, 7.13], 27.01, ""),
    ],
)
def test_eps_left_for_the_last_quarter_is_held_against_the_companys_own_quarters(
    eps: list[float], full_year: float, side: str
) -> None:
    names = [f"Q{n} FY2025" for n in (1, 2, 3, 4)] + [f"Q{n} FY2026" for n in (1, 2, 3)]
    by = dict(zip(names, eps, strict=True))

    def line(v: dict[str, float]) -> dict[str, dict[str, float]]:
        return {
            "prior": {q: x for q, x in v.items() if q.endswith("2025")},
            "quarters": {q: x for q, x in v.items() if q.endswith("2026")},
        }

    ones = dict.fromkeys(names, 1.0)
    block = {
        "fy": "FY2026",
        "period": "FY2026E",
        "profit": {
            "lines": {
                "revenue": line(dict.fromkeys(names, 100.0)),
                "operating_income": line(dict.fromkeys(names, 10.0)),
                "net_income": line(by),
                "diluted_shares": line(ones),
            }
        },
    }
    inc = {
        "revenue": [None, 400.0],
        "operating_income": [None, 40.0],
        "net_income": [None, full_year],
        "diluted_shares": [None, 1.0],
        "eps_diluted": [None, full_year],
    }
    got = yp.implied({"current_year": block}, {"periods": ["FY2025A", "FY2026E"], "income_statement": inc})
    assert {r["key"]: r["side"] for r in got["rows"]}["eps"] == side


def test_the_agent_proposes_the_profit_once_and_keeps_the_analysts_switch() -> None:
    rows = facts()
    p = payload(rows)
    base, t, block = p["schedules"]["base"], history_table(rows), p["schedules"]["current_year"]
    old = {k: v for k, v in block.items() if k != "profit"}  # a run from before this module
    got = _current_year(t, rows, base, {"schedules": {"current_year": old}}, [], [])
    assert got and got[0].proposed_value["profit"]["apply"]
    assert not _current_year(t, rows, base, {"schedules": {"current_year": block}}, [], [])
    was = copy.deepcopy(block)
    was["profit"]["apply"] = False
    was["quarters"] = {"Q1 FY2026": 1.0}
    got = _current_year(t, rows, base, {"schedules": {"current_year": was}}, [], [])
    assert got[0].proposed_value["profit"]["apply"] is False


def test_the_other_income_input_is_shown_only_when_the_year_sets_it_and_can_be_negative() -> None:
    from erw.engine import discount, inputs_catalog

    on = fc.recalc(payload(facts()))
    assert yp.OTHER in inputs_catalog.shown(on)
    assert yp.OTHER not in inputs_catalog.shown(fc.recalc(off(on)))
    lo, hi, _ = discount.bounds(on, yp.OTHER, -500.0)
    assert lo <= -500 < 0 < hi


def test_a_template_with_its_own_year_is_left_alone() -> None:
    rows = facts()
    t = history_table(rows)
    base = base_year(t)
    assert base is not None
    block = current_year_block(rows, base, t.fy_ends)
    for name in ("bank", "saas"):
        assert yp.lines(rows, {**base, "template": name}, t.fy_ends, block) == {}


def test_a_block_left_from_last_year_is_not_applied() -> None:
    p = payload(facts())
    p["schedules"]["current_year"] = {**p["schedules"]["current_year"], "fy": "FY2025", "period": "FY2025E"}
    out = fc.recalc(p)
    assert not any(str(a["method"]).startswith(yp.METHOD) for a in out["assumptions"])


# ------------------------------------------------------------------ a tag changed during the year
def tagged(q4: float) -> list[dict[str, Any]]:
    def f(period: str, v: float, tag: str) -> dict[str, Any]:
        return {**fact("revenue", period, v), "source": f"10-Q; us-gaap:{tag}"}

    old, new = "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"
    out = [f("FY 2024-01-01..2024-12-31", 1000, old), f("FY 2025-01-01..2025-12-31", 750 + q4, new)]
    out += [f(f"3M {y}-{a}..{y}-{b}", 250, old) for y in (2024, 2025) for a, b in QS]
    return out


def test_a_fourth_quarter_across_a_tag_change_is_used_only_when_its_share_fits() -> None:
    ends = ["2024-12-31", "2025-12-31"]
    got = quarters.quarterly(tagged(255), "revenue", ends)
    assert got["Q4 FY2025"]["value"] == 255 and "tag changed" in got["Q4 FY2025"]["source"]
    assert "Q4 FY2025" not in quarters.quarterly(tagged(330), "revenue", ends)  # another measure
