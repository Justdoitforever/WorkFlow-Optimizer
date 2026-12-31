"""A bank's year in progress from its reported quarters (erw.engine.bank_year): each line by its own rule,
the model gives those figures, and a line that cannot be read keeps the annual default. An invented bank."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from erw.agents.stage4_forecast import _current_year
from erw.engine import bank_model as bm
from erw.engine import bank_year, quarters, sanity
from erw.engine import forecast as fc
from erw.engine.history import base_rates, base_year, history_table
from erw.ingest import xbrl

QS = [("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30")]
# line -> (statement, model key, fiscal years 2023-2025, quarters of 2025, quarters of 2026)
FLOWS: dict[str, tuple[str, list[float], list[float], list[float]]] = {
    "ii": ("interest_income", [900, 1000, 1100], [260, 270, 280], [285, 290, 300]),
    "ie": ("interest_expense", [400, 450, 500], [120, 122, 126], [125, 126, 130]),
    "nii": ("net_interest_income", [500, 550, 600], [140, 148, 154], [160, 164, 170]),
    "fees": ("noninterest_income", [300, 310, 320], [75, 80, 80], [81, 120, 84]),
    "cost": ("noninterest_expense", [480, 500, 520], [128, 130, 131], [134, 136, 138]),
    "prov": ("provision_credit_losses", [30, 35, 40], [9, 10, 11], [6, 9, 12]),
}
STOCKS: dict[str, tuple[str, list[float], float]] = {
    "loans": ("loans", [7800, 8200, 8800], 9100),
    "allow": ("loan_allowance", [100, 110, 120], 126),
    "dep": ("deposits", [10000, 10400, 10900], 11200),
}


def fact(item: str, period: str, value: float, key: str = "", concept: str = "") -> dict[str, Any]:
    return {
        "line_item": item,
        "period": period,
        "value": value,
        "scale": 1_000_000,
        "unit": "USD",
        "status": "approved",
        "model_key": key,
        "source": f"10-Q; us-gaap:{concept or item}",
    }


def facts() -> list[dict[str, Any]]:
    out = []
    for name, (key, years, prior, this) in FLOWS.items():
        line = f"co.income.us-gaap.{name}"
        for y, v in zip((2023, 2024, 2025), years, strict=True):
            out.append(fact(line, f"FY {y}-01-01..{y}-12-31", v, key))
        for y, vals in ((2025, prior), (2026, this)):
            for (a, b), v in zip(QS, vals, strict=True):
                out.append(fact(line, f"3M {y}-{a}..{y}-{b}", v, key))
    for name, (key, years, now) in STOCKS.items():
        for y, v in zip((2023, 2024, 2025), years, strict=True):
            out.append(fact(f"co.balance.us-gaap.{name}", f"at {y}-12-31", v, key))
        out.append(fact(f"co.balance.us-gaap.{name}", "at 2026-09-30", now, key))
    for y, eq, ta in ((2023, 1300, 13000), (2024, 1400, 13600), (2025, 1500, 14300)):
        fy = f"FY {y}-01-01..{y}-12-31"
        out += [
            fact("equity", f"at {y}-12-31", eq),
            fact("total_assets", f"at {y}-12-31", ta),
            fact("cash", f"at {y}-12-31", 900),
            fact("net_income", fy, 280),
            fact("pretax_income", fy, 350),
            fact("income_tax", fy, 70),
        ]
    return out


def payload(rows: list[dict[str, Any]], guidance: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    t = history_table(rows)
    base = base_year(t)
    assert base is not None
    base["template"], base["bank"] = "bank", bm.bank_base(t, [])
    rates = {**base_rates(t), **bm.bank_rates(t)}
    return {
        "schedules": {
            "base": base,
            "base_rates": rates,
            "current_year": quarters.current_year_block(rows, base, t.fy_ends),
        },
        "guidance_track": guidance or [],
        "assumptions": fc.default_cases(base, rates),
    }


def first(out: dict[str, Any], line: str, block: str = "income_statement", case: str = "base") -> float:
    return float(out["statements"][case][block][line][1])


def values(out: dict[str, Any], driver: str, case: str = "base") -> list[float]:
    return next(
        list(a["values"].values()) for a in out["assumptions"] if (a["case"], a["driver"]) == (case, driver)
    )


def without(rows: list[dict[str, Any]], name: str, start: str) -> list[dict[str, Any]]:
    return [r for r in rows if not (r["line_item"].endswith(f".{name}") and r["period"].startswith(start))]


def test_the_model_gives_the_reported_quarters_plus_the_rest_by_each_lines_rule() -> None:
    out = fc.recalc(payload(facts()))
    # net interest income: the latest quarter again; interest the same way
    assert first(out, "net_interest_income") == pytest.approx(160 + 164 + 170 + 170, abs=0.05)
    assert first(out, "interest_expense") == pytest.approx(125 + 126 + 130 + 130, abs=0.05)
    # fees: last year's fourth quarter (320 - 235 = 85) at the median growth (8%, 50%, 5%), not the total's
    assert first(out, "fee_income") == pytest.approx(285 + 85 * 1.08, abs=0.05)
    # costs the same way (131 of 520), growth 4.7%, 4.6%, 5.3%
    assert first(out, "noninterest_expense") == pytest.approx(408 + 131 * 134 / 128, abs=0.05)
    assert first(out, "provision") == pytest.approx(27 + 9, abs=0.05)  # the average quarter
    assert first(out, "revenue") == pytest.approx(
        first(out, "net_interest_income") + first(out, "fee_income"), abs=0.05
    )
    # year-end balances: the September level, then a quarter of the default pace
    loans, deposits = first(out, "loans_gross", "balance_sheet"), first(out, "deposits", "balance_sheet")
    assert 9226 < loans < 9226 * 1.03 and 11200 < deposits < 11200 * 1.03
    assert all(out["model_checks"].values())
    assert "year_check" not in out["schedules"]


def test_every_case_carries_the_reported_quarters_and_the_order_holds() -> None:
    out = fc.recalc(payload(facts()))
    up, mid, down = (first(out, "revenue", case=c) for c in ("upside", "base", "downside"))
    assert down < mid < up
    assert up - mid == pytest.approx(0.02 * (170 + 85 * 1.08), abs=0.05)  # only what is left differs
    assert first(out, "noninterest_expense", case="upside") == pytest.approx(
        first(out, "noninterest_expense"), abs=0.05
    )
    assert values(out, "nco_rate", "downside")[1] > values(out, "nco_rate")[1]  # later years keep the cases


def test_later_years_follow_once_and_a_recalculation_changes_nothing() -> None:
    start = payload(facts())
    out = fc.recalc(start)
    y0, y1 = values(start, "asset_yield"), values(out, "asset_yield")
    assert y1[0] != y0[0] and y1[1:] == pytest.approx([y1[0]] * 4, abs=1e-6)  # the level so far is kept
    assert values(out, "loan_growth")[-1] == pytest.approx(0.03)  # growth ends on the default path
    # fees: later years move by the median growth, not by the quarter that stands apart
    assert values(out, "fee_growth")[1] < 0.09 < values(out, "fee_growth")[0]
    again = fc.recalc(out)
    assert [a["values"] for a in again["assumptions"]] == [a["values"] for a in out["assumptions"]]
    # a later year the analyst edits stays theirs
    edited = copy.deepcopy(out)
    row = next(a for a in edited["assumptions"] if (a["case"], a["driver"]) == ("base", "asset_yield"))
    row["values"]["FY2027E"] = 0.07
    assert values(fc.recalc(edited), "asset_yield")[1] == 0.07


def test_a_quarter_that_stands_apart_is_named_with_its_amount() -> None:
    out = fc.recalc(payload(facts()))
    r = sanity.Result()
    sanity.one_off_checks(r, out)
    assert [f.id for f in r.flags] == ["history.one_off.noninterest_income.Q2_FY2026"]
    assert "120m, +50.0%" in r.flags[0].text and "34m more" in r.flags[0].text  # 120 - 80 x 1.08


def test_a_line_not_reported_by_quarter_keeps_its_default_and_is_named() -> None:
    rows = without(without(facts(), "cost", "3M 2026-04"), "prov", "3M 2026")
    rows = [r for r in rows if not (r["line_item"].endswith(".dep") and "2026" in r["period"])]
    start = payload(rows)
    missing = "; ".join(start["schedules"]["current_year"]["bank"]["missing"])
    assert "Noninterest expense (FY2026 quarters reported out of sequence" in missing
    assert "Provision for credit losses (no quarter of FY2026" in missing
    assert "Deposits (no balance at the end of Q3 FY2026" in missing
    out = fc.recalc(start)
    for driver in ("efficiency_ratio", "nco_rate", "deposit_growth"):
        assert values(out, driver) == values(start, driver), driver
    assert first(out, "net_interest_income") == pytest.approx(664, abs=0.05)  # the rest is still set


@pytest.mark.parametrize("gone", ["nii", "fees"])
def test_half_of_a_banks_revenue_is_not_a_year(gone: str) -> None:
    start = payload(without(facts(), gone, "3M 2026"))
    block = start["schedules"]["current_year"]
    assert not block["apply"] and "parts" not in block
    out = fc.recalc(start)
    assert [a["values"] for a in out["assumptions"]] == [a["values"] for a in start["assumptions"]]


def test_facts_not_approved_are_not_read() -> None:
    rows = [{**r, "status": "rejected"} if r["period"].startswith("3M 2026-07") else r for r in facts()]
    block = payload(rows)["schedules"]["current_year"]
    assert list(block["parts"]["net_interest_income"]["quarters"]) == ["Q1 FY2026", "Q2 FY2026"]
    assert block["bank"]["balances"] == {}  # June balances are not in Stage 3, September's are not used


def test_interest_that_does_not_give_net_interest_income_is_not_used() -> None:
    rows = facts()
    for r in rows:
        if r["line_item"].endswith(".ie") and r["period"].startswith("3M 2026-07"):
            r["value"] = 200
    start = payload(rows)
    block = start["schedules"]["current_year"]
    assert "interest_expense" not in block["bank"]["lines"]
    assert any("Interest income and expense" in m for m in block["bank"]["missing"])
    out = fc.recalc(start)
    assert values(out, "cost_of_funds") == values(start, "cost_of_funds")
    assert first(out, "net_interest_income") == pytest.approx(664, abs=0.05)


def test_accepted_revenue_guidance_wins_over_the_rules() -> None:
    g = {"metric": "revenue", "period": "FY2026", "low": 1050, "high": 1070, "unit": "usd_m"}
    out = fc.recalc(payload(facts(), [g]))
    assert first(out, "revenue") == pytest.approx(1060, abs=0.05)
    assert first(out, "revenue", case="downside") == pytest.approx(1050, abs=0.05)


def test_a_release_larger_than_charge_offs_does_not_make_charge_offs_negative() -> None:
    rows = facts()
    for r in rows:
        if r["line_item"].endswith(".prov") and r["period"].startswith("3M 2026"):
            r["value"] = -20
    out = fc.recalc(payload(rows))
    assert first(out, "provision") == pytest.approx(-80, abs=0.05)
    assert values(out, "nco_rate")[0] == 0


def test_the_fee_lines_add_up_and_take_the_latest_quarters_mix() -> None:
    rows = facts()
    for name, years, this in (("cards", 200.0, [50, 55, 60]), ("other", 120.0, [31, 65, 24])):
        rows.append(fact(f"co.income.x.{name}", "FY 2025-01-01..2025-12-31", years))
        rows += [
            fact(f"co.income.x.{name}", f"3M 2026-{a}..2026-{b}", v)
            for (a, b), v in zip(QS, this, strict=True)
        ]
    start = payload(rows)
    base = start["schedules"]["base"]
    base["bank"]["fee_lines"] = [
        {"line_id": "co.income.x.cards", "label": "Cards", "value": 200.0},
        {"line_id": "co.income.x.other", "label": "Other", "value": 120.0},
    ]
    t = history_table(rows)
    start["schedules"]["current_year"] = quarters.current_year_block(rows, base, t.fy_ends)
    start["assumptions"] = fc.default_cases(base, start["schedules"]["base_rates"])
    out = fc.recalc(start)
    rest = 85 * 1.08
    lines = {f["label"]: f["values"][1] for f in out["statements"]["base"]["fees"]}
    assert lines["Cards"] == pytest.approx(165 + rest * 60 / 84, abs=0.05)
    assert sum(lines.values()) == pytest.approx(first(out, "fee_income"), abs=0.05)


def test_the_agent_replaces_a_block_the_app_left_off_and_keeps_the_analysts_switch() -> None:
    rows = facts()
    start = payload(rows)
    base, t = start["schedules"]["base"], history_table(rows)
    old = {
        "fy": "FY2026",
        "period": "FY2026E",
        "quarters": start["schedules"]["current_year"]["quarters"],
        "prior": start["schedules"]["current_year"]["prior"],
        "apply": False,
        "reason": "FY2026 year-to-date is not added to the annual figures",
    }
    got = _current_year(t, rows, base, {"schedules": {"current_year": old}}, [], [])
    assert got[0].proposed_value["apply"] and got[0].proposed_value["parts"]
    off = {**start["schedules"]["current_year"], "apply": False}
    assert not _current_year(t, rows, base, {"schedules": {"current_year": off}}, [], [])
    newer = {**off, "quarters": {"Q1 FY2026": 1.0}}
    got = _current_year(t, rows, base, {"schedules": {"current_year": newer}}, [], [])
    assert got[0].proposed_value["apply"] is False


# ------------------------------------------------------------------ banks that file no revenue total
def row(start: str, end: str, val: float, form: str = "10-K") -> dict[str, Any]:
    return {
        "start": start,
        "end": end,
        "val": val,
        "form": form,
        "accn": "1-26-1",
        "filed": f"{end[:4]}-12-31",
    }


def test_a_revenue_tag_the_company_stopped_using_does_not_set_the_fiscal_years() -> None:
    def years(a: int, b: int) -> list[dict[str, Any]]:
        return [row(f"{y}-01-01", f"{y}-12-31", 1.0) for y in range(a, b + 1)]

    ttm = [row("2025-10-01", "2026-09-30", 1.0, "10-Q")]
    gaap = {
        "Revenues": {"units": {"USD": years(2018, 2021)}},
        "NetIncomeLoss": {"units": {"USD": years(2018, 2025) + ttm}},
    }
    ends, _ = xbrl.calendar({"cik": 1, "facts": {"us-gaap": gaap}}, years=3, quarters=4)
    assert ends == ["2023-12-31", "2024-12-31", "2025-12-31"]
    gaap["Revenues"] = {"units": {"USD": years(2018, 2025)}}
    ends, _ = xbrl.calendar({"cik": 1, "facts": {"us-gaap": gaap}}, years=2, quarters=4)
    assert ends == ["2024-12-31", "2025-12-31"]


def test_a_banks_revenue_is_its_two_parts_when_no_total_is_filed() -> None:
    rows = facts()
    rows.append(fact("revenue", "FY 2025-01-01..2025-12-31", 104))  # fee revenue under ASC 606: a part
    rows.append(fact("revenue", "FY 2024-01-01..2024-12-31", 855))  # a total as filed is kept
    t = history_table(rows)
    assert t.fy_ends == ["2023-12-31", "2024-12-31", "2025-12-31"]
    assert [t.flow("revenue", e) for e in t.fy_ends] == [800, 855, 920]
    assert t.sources["revenue@2025-12-31"].startswith("derived: net interest income")
    # not a bank: nothing is derived from half of it
    assert (
        history_table([r for r in rows if not r["line_item"].endswith(".fees")]).flow("revenue", "2023-12-31")
        is None
    )
    assert bank_year.LINES["net_interest_income"][1] == quarters.RUN_RATE


def test_a_block_for_last_year_is_never_applied_to_the_banks_new_first_year() -> None:
    # the base year moved on (a 10-K, an earnings update) while the block still holds last year's quarters:
    # applied, it set the new first forecast year's interest, fees, costs and balances to last year's
    start = payload(facts())
    first_year = start["schedules"]["base"]["periods"][0]
    last = f"FY{int(first_year[2:6]) - 1}"
    plain = copy.deepcopy(start)
    del plain["schedules"]["current_year"]
    plain = fc.recalc(plain)
    live = fc.recalc(copy.deepcopy(start))
    # the test has teeth: this block, for its own year, does move the first forecast year
    assert first(live, "net_interest_income") != pytest.approx(first(plain, "net_interest_income"), rel=1e-3)
    stale = copy.deepcopy(start)
    stale["schedules"]["current_year"] = {
        **stale["schedules"]["current_year"],
        "fy": last,
        "period": f"{last}E",
    }
    out = fc.recalc(stale)
    assert "current_year" not in out["schedules"]
    note = out["schedules"][quarters.RETIRED]
    assert (
        note["fy"] == last
        and note["first"] == first_year
        and f"not applied to {first_year}" in note["reason"]
    )
    for line in ("net_interest_income", "fee_income", "noninterest_expense", "provision", "revenue"):
        assert first(out, line) == pytest.approx(first(plain, line)), line
    assert [a["values"] for a in out["assumptions"]] == [a["values"] for a in plain["assumptions"]]
    assert all(out["model_checks"].values())
