"""Ratio defaults start from the latest reported twelve months (SaaS rehearsal gap 8: G&A held at last
year's 6.6% of revenue against 7.4% reported since), in every template, and nothing is estimated when the
quarters are not all there. Synthetic facts for the rule; the SEC fixtures for the three templates."""

from __future__ import annotations

from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage4_forecast import ForecastAgent
from erw.domain.models import StageId, StageInput
from erw.engine import latest
from erw.engine.history import base_rates, history_table
from tests.unit.engine.bank_fixture import bank_facts, companyfacts
from tests.unit.engine.saas_fixture import saas_facts
from tests.unit.stage4.test_driver_tree import flow, stock

ENDS = {1: ("01-01", "03-31"), 2: ("04-01", "06-30"), 3: ("07-01", "09-30"), 4: ("10-01", "12-31")}
REV = {2023: 880.0, 2024: 960.0, 2025: 1000.0}
REV_Q = {(2025, 1): 240.0, (2025, 2): 245.0, (2025, 3): 250.0, (2025, 4): 265.0}
REV_Q |= {(2026, 1): 260.0, (2026, 2): 268.0, (2026, 3): 275.0}
# selling, general and administrative: 10% of revenue through 2025, 12% in the 2026 quarters
SGA_Q = {k: v * (0.12 if k[0] == 2026 else 0.10) for k, v in REV_Q.items()}


def q3m(item: str, values: dict[tuple[int, int], float], **extra: Any) -> list[dict[str, Any]]:
    return [
        {
            "line_item": item,
            "period": f"3M {y}-{ENDS[q][0]}..{y}-{ENDS[q][1]}",
            "value": v,
            "unit": "USD",
            "scale": 1_000_000,
            "status": "approved",
            "source": "10-Q",
            **extra,
        }
        for (y, q), v in values.items()
    ]


def ytd(item: str, year: int, months: int, value: float) -> dict[str, Any]:
    end = {6: "06-30", 9: "09-30"}[months]
    return {
        "line_item": item,
        "period": f"{months}M {year}-01-01..{year}-{end}",
        "value": value,
        "unit": "USD",
        "scale": 1_000_000,
        "status": "approved",
        "source": "10-Q",
    }


def annual() -> list[dict[str, Any]]:
    facts = flow("revenue", REV)
    facts += flow("gross_profit", {y: v * 0.6 for y, v in REV.items()})
    facts += flow("operating_income", {y: v * 0.2 for y, v in REV.items()})
    facts += flow("net_income", {y: v * 0.15 for y, v in REV.items()})
    facts += flow("sga", {y: v * 0.10 for y, v in REV.items()})
    facts += flow("capex", {y: v * 0.04 for y, v in REV.items()})
    facts += stock("cash", dict.fromkeys(REV, 100.0)) + stock("equity", dict.fromkeys(REV, 1000.0))
    return facts


def facts_with_quarters() -> list[dict[str, Any]]:
    return annual() + q3m("revenue", REV_Q) + q3m("sga", SGA_Q)


def ends(facts: list[dict[str, Any]]) -> list[str]:
    return list(history_table(facts).fy_ends)


# ------------------------------------------------------------------ the twelve months
def test_the_twelve_months_are_the_year_plus_this_years_quarters_less_last_years() -> None:
    facts = facts_with_quarters()
    got = latest.ttm_facts(facts, ends(facts))
    assert got is not None
    rolled, info = got
    assert info["end"] == "2026-09-30" and info["quarters"] == 3 and info["base"] == "FY2025"
    by_item = {f["line_item"]: f for f in rolled if f["period"] == "FY 2025-10-01..2026-09-30"}
    assert by_item["revenue"]["value"] == pytest.approx(1000 + 803 - 735)
    assert by_item["sga"]["value"] == pytest.approx(100 + 803 * 0.12 - 735 * 0.10)
    assert "derived: twelve months to 2026-09-30" in by_item["sga"]["source"]
    # the template's own history function computes the ratio, as for a reported year
    rates = base_rates(history_table(rolled))
    assert rates["sga_pct"]["by_year"][info["label"]] == pytest.approx(0.1151, abs=1e-4)
    # the reported fiscal year itself is untouched in the facts passed in
    assert not any("derived" in str(f.get("source")) for f in facts)


def test_a_line_without_all_its_quarters_is_not_rolled_forward() -> None:
    # gross profit, operating income and capex have no quarterly facts: no twelve months for them
    facts = facts_with_quarters()
    got = latest.ttm_facts(facts, ends(facts))
    assert got is not None
    items = {f["line_item"] for f in got[0] if f["period"].startswith("FY 2025-10-01")}
    assert items == {"revenue", "sga"}
    # one of last year's quarters missing for a line: that line keeps the fiscal year
    partial = (
        annual() + q3m("revenue", REV_Q) + q3m("sga", {k: v for k, v in SGA_Q.items() if k != (2025, 2)})
    )
    got = latest.ttm_facts(partial, ends(partial))
    assert got is not None
    assert {f["line_item"] for f in got[0] if f["period"].startswith("FY 2025-10-01")} == {"revenue"}


def test_cash_flow_lines_use_the_year_to_date_figures_a_10q_reports() -> None:
    facts = facts_with_quarters() + [ytd("capex", 2026, 9, 40.0), ytd("capex", 2025, 9, 28.0)]
    got = latest.ttm_facts(facts, ends(facts))
    assert got is not None
    capex = next(f for f in got[0] if f["line_item"] == "capex" and f["period"].startswith("FY 2025-10-01"))
    assert capex["value"] == pytest.approx(40 + 40 - 28)
    # six-month figures do not stand for nine months
    facts = facts_with_quarters() + [ytd("capex", 2026, 6, 25.0), ytd("capex", 2025, 6, 18.0)]
    got = latest.ttm_facts(facts, ends(facts))
    assert got is not None
    assert not any(f["line_item"] == "capex" and f["period"].startswith("FY 2025-10-01") for f in got[0])


@pytest.mark.parametrize(
    "quarters",
    [
        {k: v for k, v in REV_Q.items() if k[0] == 2025},  # nothing reported after the fiscal year
        {k: v for k, v in REV_Q.items() if k != (2026, 1)},  # Q2 and Q3 without Q1: not consecutive
        {k: v for k, v in REV_Q.items() if k != (2025, 2)},  # last year's second quarter is missing
    ],
)
def test_without_the_quarters_there_is_no_twelve_months_and_nothing_is_estimated(
    quarters: dict[tuple[int, int], float],
) -> None:
    facts = annual() + q3m("revenue", quarters) + q3m("sga", SGA_Q)
    assert latest.ttm_facts(facts, ends(facts)) is None
    assert latest.ttm_facts(facts, []) is None


def test_an_unapproved_quarter_is_not_used() -> None:
    this = {k: v for k, v in REV_Q.items() if k[0] == 2026}
    prior = {k: v for k, v in REV_Q.items() if k[0] == 2025}
    facts = annual() + q3m("revenue", prior) + q3m("revenue", this, status="proposed")
    assert latest.ttm_facts(facts, ends(facts)) is None


def test_share_counts_and_per_share_figures_are_never_added_over_quarters() -> None:
    facts = facts_with_quarters() + flow("eps_diluted", dict.fromkeys(REV, 2.0), unit="USD/shares", scale=1)
    facts += q3m("eps_diluted", dict.fromkeys(REV_Q, 0.5), unit="USD/shares", scale=1)
    got = latest.ttm_facts(facts, ends(facts))
    assert got is not None
    assert not any(f["line_item"] == "eps_diluted" and "derived" in str(f["source"]) for f in got[0])


# ------------------------------------------------------------------ the level a default starts from
def hist(by_year: dict[str, float]) -> dict[str, Any]:
    vals = list(by_year.values())
    return {
        "by_year": dict(by_year),
        "last": vals[-1],
        "avg3": sum(vals[-3:]) / len(vals[-3:]),
        "min": min(vals),
        "max": max(vals),
        "years": list(by_year)[-3:],
    }


def test_attach_writes_the_latest_value_only_for_the_drivers_asked_and_found() -> None:
    rates = {"sga_pct": hist({"FY2024": 0.10, "FY2025": 0.10}), "dso": hist({"FY2024": 40.0, "FY2025": 42.0})}
    ttm = {"sga_pct": hist({"FY2025": 0.10, "FY2026": 0.115}), "dso": hist({"FY2026": 55.0})}
    info = {"label": "FY2026", "period": "twelve months to 2026-09-30", "end": "2026-09-30", "quarters": 3}
    done = latest.attach(rates, ttm, info, {"sga_pct", "tax_rate"})
    assert done == ["sga_pct"]
    assert latest.value(rates["sga_pct"]) == pytest.approx(0.115) and rates["sga_pct"]["max"] == 0.115
    assert latest.value(rates["dso"]) is None  # a balance ratio keeps the fiscal year end
    assert latest.year_fraction(rates["sga_pct"]) == pytest.approx(0.25)
    assert latest.year_fraction(rates["dso"]) == 1.0


def test_level_starts_from_the_latest_twelve_months_and_says_so() -> None:
    h = hist({"FY2023": 0.09, "FY2024": 0.10, "FY2025": 0.066})
    assert latest.level(h, "last") == (0.066, "Last year (FY2025)")
    assert latest.level(h, "avg3")[1] == "3-yr average (FY2023-FY2025)"
    h["latest"] = {
        "value": 0.074,
        "period": "twelve months to 2026-08-28",
        "end": "2026-08-28",
        "quarters": 3,
    }
    v, how = latest.level(h, "last")
    assert v == pytest.approx(0.074) and how == "Latest twelve months to 2026-08-28 (FY2025: 6.6%)"
    v, how = latest.level(h, "avg3")
    assert v == pytest.approx((0.10 + 0.066 + 0.074) / 3)
    assert how == "Average of FY2024, FY2025 and the twelve months to 2026-08-28"


# ------------------------------------------------------------------ the three templates
def _ctx(pack: str, facts: list[dict[str, Any]], name: str = "") -> AgentContext:
    inp = StageInput(
        inherited={
            "brief": {"company": {"ticker": "", "name": name}},
            "business": {"industry_pack_id": pack},
            "history": {"facts": facts, "lines": []},
        }
    )
    return AgentContext(run_id="r", stage=StageId.FORECAST, input=inp)


def _run(pack: str, facts: list[dict[str, Any]], name: str = "") -> tuple[dict[str, Any], list[str]]:
    ctx = _ctx(pack, facts, name)
    props = ForecastAgent(price_fetch=lambda *a, **k: []).propose(ctx)
    rows = {
        (a["case"], a["driver"]): a
        for p in props
        if p.target_path == "assumptions[]"
        for a in p.proposed_value
    }
    return rows, ctx.notes


LATEST_NOTE = "Ratio defaults start from the twelve months to"


def test_general_template_cost_ratios_start_from_the_latest_twelve_months() -> None:
    # operating costs 40% of revenue through 2025, 42% in the 2026 quarters
    facts = facts_with_quarters() + q3m("gross_profit", {k: v * 0.6 for k, v in REV_Q.items()})
    facts += q3m("operating_income", {k: v * (0.18 if k[0] == 2026 else 0.20) for k, v in REV_Q.items()})
    rows, notes = _run("", facts)
    opex = rows[("base", "opex_pct")]
    assert opex["method"].startswith("Latest twelve months to 2026-09-30 (FY2025: 40.0%)")
    ttm_margin = (200 + 803 * 0.18 - 735 * 0.20) / 1068
    assert next(iter(opex["values"].values())) == pytest.approx(0.6 - ttm_margin, abs=1e-3)
    # capex has no quarters: it keeps the fiscal year, and its method says which
    assert "twelve months" not in rows[("base", "capex_pct")]["method"]
    assert any(n.startswith(LATEST_NOTE) for n in notes)


def test_general_template_without_quarters_keeps_the_fiscal_year_and_adds_no_note() -> None:
    rows, notes = _run("", annual())
    assert rows[("base", "opex_pct")]["method"] == "Last year (FY2025)"
    assert next(iter(rows[("base", "opex_pct")]["values"].values())) == pytest.approx(0.40, abs=1e-3)
    assert not any(n.startswith(LATEST_NOTE) for n in notes)


def with_quarters(facts: list[dict[str, Any]], bump: str, factor: float = 1.3) -> list[dict[str, Any]]:
    """The SEC fixture's annual facts plus three reported quarters after the last fiscal year and the same
    three a year earlier, for every dollar flow (a quarter of the year each; this year's 10% higher, and
    the lines whose id contains ``bump`` ``factor`` times higher). The fixture's own quarters are dropped:
    it holds them for a few lines only."""
    from datetime import date, timedelta

    out = [f for f in facts if not str(f.get("period", "")).startswith(("3M", "6M", "9M"))]
    end = date.fromisoformat(history_table(out).fy_ends[-1])
    for f in list(out):
        period = str(f.get("period", ""))
        if not (period.startswith("FY ") and period.endswith(end.isoformat()) and f.get("unit") == "USD"):
            continue
        for i in (1, 2, 3):
            q0, q1 = end + timedelta(days=1 + 91 * (i - 1)), end + timedelta(days=91 * i)
            up = factor if bump in str(f["line_item"]).lower() else 1.1
            for shift, k in ((0, up), (364, 1.0)):
                a, b = q0 - timedelta(days=shift), q1 - timedelta(days=shift)
                out.append(
                    {**f, "period": f"3M {a.isoformat()}..{b.isoformat()}", "value": f["value"] / 4 * k}
                )
    return out


def test_saas_template_cost_ratios_start_from_the_latest_twelve_months() -> None:
    facts = with_quarters(saas_facts("adbe"), "generalandadministrative")
    before, _ = _run("software_saas", saas_facts("adbe"), "Adobe Inc.")
    rows, notes = _run("software_saas", facts, "Adobe Inc.")
    ga = rows[("base", "ga_pct")]
    # above the mature level, so the path is operating leverage: it starts from the twelve months too
    assert "in the twelve months to " in ga["method"]
    fy = next(iter(before[("base", "ga_pct")]["values"].values()))
    # the year + 3/4 x 1.3 - 3/4 of G&A over the year + 3/4 x 1.1 - 3/4 of revenue, less a quarter of a step
    assert next(iter(ga["values"].values())) == pytest.approx(fy * 1.225 / 1.075, abs=0.003)
    assert next(iter(ga["values"].values())) > fy + 0.005
    assert any(n.startswith(LATEST_NOTE) for n in notes)
    # a ratio on a balance (deferred revenue) keeps the fiscal year end: quarter-end balances are seasonal
    assert rows[("base", "deferred_pct")]["method"] == before[("base", "deferred_pct")]["method"]
    assert "twelve months" not in rows[("base", "deferred_pct")]["method"]


def test_bank_template_efficiency_starts_from_the_latest_twelve_months_and_yields_keep_the_year() -> None:
    plain = bank_facts(companyfacts("jpm_bank"))
    before, _ = _run("banks", plain)
    rows, notes = _run("banks", with_quarters(plain, "noninterestexpense"))
    eff = rows[("base", "efficiency_ratio")]
    assert "twelve months to" in eff["method"]
    fy = next(iter(before[("base", "efficiency_ratio")]["values"].values()))
    assert next(iter(eff["values"].values())) > fy + 0.01
    assert any(n.startswith(LATEST_NOTE) for n in notes)
    # yields, funding costs and credit costs are on average balances: they keep the fiscal year
    for d in ("loan_yield", "deposit_cost", "nco_rate", "nim"):
        if ("base", d) in rows:
            assert rows[("base", d)]["method"] == before[("base", d)]["method"], d


def test_the_same_facts_without_their_quarters_give_the_fiscal_year_in_each_template() -> None:
    def no_quarters(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [f for f in facts if not str(f.get("period", "")).startswith(("3M", "6M", "9M"))]

    for pack, facts, name, driver in (
        ("software_saas", saas_facts("adbe"), "Adobe Inc.", "ga_pct"),
        ("banks", bank_facts(companyfacts("jpm_bank")), "", "efficiency_ratio"),
    ):
        rows, notes = _run(pack, no_quarters(facts), name)
        assert rows[("base", driver)]["method"] == "Last year (FY2025)", pack
        assert not any(n.startswith(LATEST_NOTE) for n in notes), pack
