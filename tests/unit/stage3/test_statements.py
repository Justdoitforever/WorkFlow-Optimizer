"""Stage 3 statements: assembly from both fact shapes, derived rows, Q4/LTM, chart transforms."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from erw.engine import statements as S

SRC = "10-K 0001045810-26-000021 filed 2026-02-25; us-gaap:Revenues; https://www.sec.gov/Archives/x/"


def fact(item, period, value, status="approved", unit="USD", scale=1_000_000, source=SRC):
    return {
        "line_item": item,
        "period": period,
        "value": value,
        "unit": unit,
        "scale": scale,
        "source": source,
        "status": status,
    }


FY = {2024: "FY 2023-01-30..2024-01-28", 2025: "FY 2024-01-29..2025-01-26", 2026: "FY 2025-01-27..2026-01-25"}
AT = {2025: "at 2025-01-26", 2026: "at 2026-01-25"}


def agent_facts():
    out = []
    for y, rev, gp, oi, ni, cfo, capex in [
        (2024, 100.0, 60.0, 30.0, 25.0, 40.0, 5.0),
        (2025, 150.0, 99.0, 60.0, 50.0, 70.0, 8.0),
        (2026, 240.0, 168.0, 120.0, 96.0, 110.0, 12.0),
    ]:
        out += [
            fact("revenue", FY[y], rev),
            fact("gross_profit", FY[y], gp),
            fact("operating_income", FY[y], oi),
            fact("net_income", FY[y], ni),
            fact("cfo", FY[y], cfo),
            fact("capex", FY[y], capex),
        ]
    for y, ta, tl, eq, cash, debt in [
        (2025, 300.0, 100.0, 200.0, 50.0, 10.0),
        (2026, 400.0, 120.0, 280.0, 80.0, 30.0),
    ]:
        out += [
            fact("total_assets", AT[y], ta),
            fact("total_liabilities", AT[y], tl),
            fact("equity", AT[y], eq),
            fact("cash", AT[y], cash),
            fact("debt", AT[y], debt),
        ]
    out.append(fact("eps_diluted", FY[2026], 3.95, unit="USD/shares", scale=1))
    return out


def test_annual_columns_order_and_rows():
    st = S.build(agent_facts())
    inc = st["income"]
    assert [c.label for c in inc.columns] == ["FY2024", "FY2025", "FY2026"]
    assert inc.columns[-1].end == "2026-01-25" and inc.columns[-1].sub == "25 Jan 2026"
    keys = [r.key for r in inc.rows]
    # standard order kept, rows without data left out
    assert keys.index("revenue") < keys.index("gross_profit") < keys.index("operating_income")
    assert keys.index("operating_income") < keys.index("net_income")
    assert "rd" not in keys and "eps_diluted" in keys
    assert inc.row("eps_diluted").value(inc.columns[-1]) == pytest.approx(3.95)  # per share: not scaled


def test_derived_rows_are_marked():
    st = S.build(agent_facts())
    inc, cf, bs = st["income"], st["cash_flow"], st["balance"]
    fy26 = inc.columns[-1]
    cogs = inc.row("cogs").cells[fy26.key]
    assert cogs.derived and cogs.value == pytest.approx(72.0)
    assert inc.row("gross_margin").value(fy26) == pytest.approx(0.7)
    assert inc.row("revenue").cells[fy26.key].derived is False
    assert cf.row("fcf").value(fy26) == pytest.approx(98.0) and cf.row("fcf").cells[fy26.key].derived
    assert bs.row("net_cash").value(fy26) == pytest.approx(50.0)
    assert S.balance_ties(bs) == {"FY2025": True, "FY2026": True}


def test_missing_balance_year_shows_as_gap():
    bs = S.build(agent_facts())["balance"]
    assert bs.row("total_assets").value(bs.columns[0]) is None  # FY2024 has no balance sheet


def test_rejected_hidden_and_proposed_optional():
    facts = agent_facts() + [
        fact("rd", FY[2026], 20.0, status="proposed"),
        fact("sga", FY[2026], 9.0, status="rejected"),
    ]
    assert S.build(facts)["income"].row("rd") is None
    with_prop = S.build(facts, include_proposed=True)["income"]
    assert with_prop.row("rd").cells[with_prop.columns[-1].key].status == "proposed"
    assert with_prop.row("sga").cells[with_prop.columns[-1].key].status == "rejected"  # shown, shaded
    # a rejected fact never feeds a derived line
    rej = agent_facts() + [fact("cogs", FY[2026], 999.0, status="rejected")]
    inc = S.build(
        [f for f in rej if not (f["line_item"] == "gross_profit" and f["period"] == FY[2026])],
        include_proposed=True,
    )["income"]
    assert inc.row("gross_profit").value(inc.columns[-1]) is None


def test_hand_entered_labels_and_periods():
    end = "FY26 end (2026-01-25)"
    facts = [
        fact("Revenue", "FY25", 130497.0),
        fact("Revenue", "FY26", 215938.0),
        fact("Gross profit", "FY26", 153463.0),
        fact("Revenue", "Q1 FY27", 81615.0),
        fact("Total assets", end, 206803.0),
        fact("Total liabilities", end, 49510.0),
        fact("Shareholders' equity", end, 157293.0),
        fact("Equity securities, fair value", end, 12886.0),
        fact("Equity securities, no readily determinable FV", end, 22251.0),
    ]
    st = S.build(facts)
    inc, bs = st["income"], st["balance"]
    assert [c.label for c in inc.columns] == ["FY2025", "FY2026"]
    assert bs.columns[-1].end == "2026-01-25"
    assert bs.row("equity_investments").value(bs.columns[-1]) == pytest.approx(35137.0)  # summed
    assert S.balance_ties(bs)["FY2026"]
    q = S.build(facts, "quarterly")["income"]
    assert [c.label for c in q.columns] == ["Q1 FY2027"]


def test_period_parsing_and_source_links():
    assert S.parse_period("3M 2026-04-27..2026-07-26").kind == "Q"
    assert S.parse_period("9M 2026-01-26..2026-10-25").months == 9
    assert S.parse_period("Q3 FY27") == S.Parsed("Q", fy=2027, q=3)
    assert S.parse_period("nonsense") is None
    assert S.source_url(SRC) == "https://www.sec.gov/Archives/x/"
    assert S.source_url("accn 1 (data.sec.gov/api/xbrl/companyfacts/CIK1.json)").startswith(
        "https://data.sec.gov/"
    )


def nvda_fixture_facts():
    from erw.agents.stage3_history import _fact_row
    from erw.ingest.xbrl import extract

    cf = json.loads(Path("tests/fixtures/sec/companyfacts_nvda.json").read_text())
    return [_fact_row(f) for f in extract(cf, years=5, quarters=8)]


def test_real_filing_quarters_q4_and_ltm():
    facts = nvda_fixture_facts()
    q = S.build(facts, "quarterly")["income"]
    labels = [c.label for c in q.columns]
    assert "Q4 FY2026" in labels and labels[-1] == "Q2 FY2027"
    q4 = q.row("revenue").cells[("Q", 2026, 4)]
    assert q4.derived and q4.value == pytest.approx(68127.0)  # FY26 215,938 - Q1-Q3
    ltm = S.build(facts, "ltm")["income"]
    assert ltm.columns[-1].label == "LTM" and ltm.columns[-1].end == "2026-07-26"
    assert ltm.row("revenue").value(ltm.columns[-1]) == pytest.approx(57006 + 68127 + 81615 + 96221, rel=1e-6)
    assert all(S.balance_ties(S.build(facts)["balance"]).values())
    cf_q = S.build(facts, "quarterly")["cash_flow"]
    assert any(c.ytd for c in cf_q.row("cfo").cells.values())  # 10-Q cash flows are year to date


def test_transforms():
    st = S.build(agent_facts())
    labels, yoy = S.transform(st, "revenue", "yoy")
    assert labels == ["FY2024", "FY2025", "FY2026"] and yoy[0] is None and yoy[1] == pytest.approx(50.0)
    assert S.transform(st, "revenue", "change")[1][2] == pytest.approx(90.0)
    assert S.transform(st, "gross_profit", "pct_revenue")[1][2] == pytest.approx(70.0)
    assert S.transform(st, "revenue", "indexed")[1] == pytest.approx([100.0, 150.0, 240.0])
    assert S.transform(st, "capex", "absolute")[1][2] == pytest.approx(-12.0)  # outflow shown negative
    assert S.transform(st, "cash", "pct_assets")[1][2] == pytest.approx(20.0)
    s = S.summary(st, "revenue")
    assert s["cagr"] == pytest.approx((240 / 100) ** 0.5 - 1) and s["change"] == pytest.approx(140.0)
    assert S.cagr(-1.0, 5.0, 2) is None


def test_quarterly_yoy_uses_four_quarters_back():
    q = S.build(nvda_fixture_facts(), "quarterly")
    labels, yoy = S.transform(q, "revenue", "yoy", "quarterly")
    rev = dict(zip(*S.transform(q, "revenue", "absolute", "quarterly"), strict=True))
    i = labels.index("Q2 FY2027")
    assert yoy[i] == pytest.approx((rev["Q2 FY2027"] / rev["Q2 FY2026"] - 1) * 100)
    assert S.transform(q, "revenue", "pop", "quarterly")[1][i] != yoy[i]


def test_already_present_matches_cells_across_wordings():
    current = [
        fact("Total assets", "FY26 end (2026-01-25)", 206_803),
        fact("Revenue", "FY26", 215_938),
        fact("Inventory", "FY25 end (2025-01-26)", 10_080, status="rejected"),
    ]
    candidates = [
        fact("total_assets", "at 2026-01-25", 206_803),
        fact("total_assets", "at 2025-01-26", 111_601),
        fact("revenue", FY[2026], 215_938),
        fact("revenue", FY[2025], 130_497),
        fact("inventory", "at 2025-01-26", 10_080),
    ]
    assert S.already_present(current, candidates) == [True, False, True, False, False]
