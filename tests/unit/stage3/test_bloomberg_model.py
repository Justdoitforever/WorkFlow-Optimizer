"""Bloomberg model exports ("Multiple Periods" sheet): sections, segments, checks and reconciliation with the
run (erw.ingest.bloomberg_model, erw.ingest.user_import). The grid is made up, laid out like a real one."""

from __future__ import annotations

import io
from datetime import datetime

from openpyxl import Workbook

from erw.engine import statements as S
from erw.ingest import bloomberg_model as B
from erw.ingest import user_import as U

SALES, COGS = "SALES_REV_TURN", "IS_COGS_TO_FE_AND_PP_AND_G"


def grid() -> list[list[object]]:
    def seg(label, code, sid, *v):
        return [label, code, "IS010", sid, *v]

    def line(label, code, *v):
        return [label, code, "X1", None, *v]

    return [
        ["Acme Inc (ACME US Equity)"],
        ["In Millions of USD", None, None, None, "2023 A (Rep)", "2024 A (Rep)", "2025 A (Fwd)"],
        [
            "12 Months Ending",
            "Field Expression",
            "Calcrt Field",
            "Segment Id",
            datetime(2023, 11, 30),
            datetime(2024, 11, 29),
            datetime(2025, 11, 28),
        ],
        ["  Highlights"],
        line("  Revenue", "IS_COMP_SALES", 100, 120, 140),
        line("    Revenue Growth (%)", "REVENUE_GROWTH", 10, 20, 17),
        ["  Business Breakdown"],
        ["  Subscription"],
        seg("    Revenue", SALES, "SEG1", 90, 108, 130),
        seg("      Pro Subscription", SALES, "SEG11", 60, 70, 80),
        seg("      Consumer Subscription", SALES, "SEG12", 30, 38, 50),
        seg("    Cost of Revenue", COGS, "SEG1", 9, 10, 11),
        seg("    Gross Margin (%)", "CB_IS_GROSS_MARGIN", "SEG1", 90, 91, 92),
        ["  Services"],
        seg("    Revenue", SALES, "SEG2", 10, 12, 10),
        seg("    Cost of Revenue", COGS, "SEG2", 6, 7, 8),
        ["  Prior Disclosure"],
        ["  Cloud A"],
        seg("    Revenue", SALES, "SEG5", 50, None, None),
        ["  Cloud B"],
        seg("    Revenue", SALES, "SEG6", 20, None, None),
        ["  Media"],
        seg("    Revenue", SALES, "SEG3", 70, 85, 99),
        ["  Experience"],
        seg("    Revenue", SALES, "SEG4", 30, 35, 41),
        ["  Regional Breakdown"],
        ["  Revenue"],
        seg("    Americas", SALES, "SEG7", 60, 70, 80),
        seg("    International", SALES, "SEG8", 40, 50, 60),
        ["  Income Statement"],
        line("  Total Revenue", "IS_COMP_SALES", 100, 120, 140),
        line("  Cost of Revenue", COGS, 15, 17, 20),
        line("  Gross Profit", "GROSS_PROFIT", 85, 103, 120),
        line("  Net Income", "IS_COMP_NET_INCOME_GAAP", 20, 25, 30),
        ["  Adjusted Results"],
        line("    Operating Income", "IS_COMPARABLE_EBIT", 30, 36, 40),
        ["  Condensed Balance Sheet"],
        ["  Assets"],
        line("    Cash & Cash Equivalents", "BS_CASH_NEAR_CASH_ITEM", 50, 60, 70),
        line("    Operating Lease Assets", "BS_OPER_LEA_RT_OF_USE_ASSETS", 5, 4, 3),
        line("    Common Stock", "BS_COMMON_STOCK", 0.06, 0.06, 0.06),
        line("    Total Assets", "BS_TOT_ASSET", 200, 220, 240),
        ["  Condensed Cash Flow Statement"],
        line("    Net Income", "IS_COMP_NET_INCOME_GAAP", 20, 25, 30),
        line("    Capital Expenditures", "HEADLINE_CAPEX", -5, -6, -7),
        ["Source: Bloomberg"],
    ]


def workbook() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Multiple Periods"
    for row in grid():
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def table() -> U.Table:
    tables = U.read_file(workbook(), "MODL_ACME_US.xlsx")
    assert len(tables) == 1 and tables[0].kind == "bloomberg_model"
    return tables[0]


def by_key(t: U.Table) -> dict[str, U.Line]:
    return {ln.key: ln for ln in t.lines}


def test_reads_sections_and_leaves_out_forecasts_and_ratios():
    assert B.is_model(grid()) and not B.is_model([["FY 2024", "FY 2025"]])
    t = table()
    assert [p.end for p in t.periods] == ["2023-11-30", "2024-11-29"]  # the (Fwd) column is left out
    assert any("forecast column" in n for n in t.notes) and any("ratio" in n for n in t.notes)
    lines = by_key(t)
    assert lines["revenue"].values == {0: 100, 1: 120}  # read once, though it is also in the highlights
    assert lines["cf_net_income"].statement == "cash_flow" and lines["net_income"].statement == "income"
    assert lines["capex"].standard and lines["cash"].parent == ""
    lease = lines["user.balance.operating_lease_assets"]
    assert lease.statement == "balance" and not lease.standard
    adj = next(ln for ln in t.lines if ln.label == "Adjusted Operating Income")
    assert adj.statement == "segments"  # non-GAAP figures sit with the KPIs, not on the GAAP statement
    assert not any("growth" in ln.label.lower() or "margin" in ln.label.lower() for ln in t.lines)


def test_segments_breakdowns_nesting_and_checks():
    t = table()
    headings = [s["label"] for s in t.layout if s.get("style") == "heading"]
    assert "Revenue by business breakdown" in headings
    assert "Cost of revenue by business breakdown" in headings
    assert "Revenue by prior disclosure" in headings and "Revenue by regional breakdown" in headings
    lines = by_key(t)
    sub = lines["user.segments.revenue.subscription"]
    assert sub.style == "subtotal" and sub.values == {0: 90, 1: 108}
    assert lines["user.segments.revenue.pro_subscription"].parent == sub.key
    media = lines["user.segments.revenue.media"]
    assert lines["user.segments.revenue.cloud_a"].parent == media.key  # 50 + 20 = 70
    assert lines["user.segments.cogs.services"].values == {0: 6, 1: 7}
    assert lines["user.segments.revenue.americas"].label == "Americas"
    checks = " | ".join(t.checks)
    assert (
        "Revenue by business breakdown: the 2 lines add up to the reported total in FY2023-FY2024" in checks
    )
    assert "Cost of revenue by business breakdown: the 2 lines add up" in checks
    assert "Media = Cloud A + Cloud B in FY2023" in checks
    assert "Subscription = Pro Subscription + Consumer Subscription in FY2023-FY2024" in checks
    # accepted as proposed, the Segments & KPIs tab shows the breakdowns
    props, _ = U.import_proposals([t], [], "MODL_ACME_US.xlsx")
    facts = [r for p in props if p.target_path == "facts[]" for r in p.proposed_value]
    layout = [r for p in props if p.target_path == "lines[]" for r in p.proposed_value]
    st = S.build(facts, lines=layout)["segments"]
    shown = [(r.label, r.depth) for r in st.rows]
    i = shown.index(("Revenue by business breakdown", 0))
    assert shown[i + 1 : i + 4] == [
        ("Subscription", 1),
        ("Pro Subscription", 2),
        ("Consumer Subscription", 2),
    ]
    assert st.row(sub.key).value(st.columns[-1]) == 108  # type: ignore[union-attr]


def sec(item, period, value, **kw):
    return {
        "line_item": item,
        "period": period,
        "value": value,
        "unit": "USD",
        "scale": 1_000_000,
        "source": "10-K 0000000001-24-000001 filed 2025-01-20; us-gaap:X; https://www.sec.gov/Archives/x/",
        "status": "approved",
        **kw,
    }


MEDIA = "co.segments.segment.revenues.acme.mediamember"
PREF = "co.balance.us-gaap.preferredstockvalue"


def run_facts():
    seg = {"line_label": "Media", "statement": "segments", "kind": "flow"}
    pref = {"line_label": "Preferred stock, none issued", "statement": "balance", "kind": "stock"}
    return [
        sec("revenue", "FY 2022-12-03..2023-12-01", 100),
        sec("revenue", "FY 2023-12-02..2024-11-29", 120),
        sec("cash", "at 2023-12-01", 50),
        sec("cash", "at 2024-11-29", 61),
        sec(MEDIA, "FY 2022-12-03..2023-12-01", 70, **seg),
        sec(MEDIA, "FY 2023-12-02..2024-11-29", 85, **seg),
        sec(PREF, "at 2023-12-01", 0, **pref),
        sec(PREF, "at 2024-11-29", 0, **pref),
    ]


def test_reconciles_with_the_filed_figures():
    lines = [{"line_id": MEDIA, "statement": "segments", "label": "Media", "order": 3, "depth": 1}]
    props, notes = U.import_proposals([table()], run_facts(), "MODL_ACME_US.xlsx", current_lines=lines)
    text = " | ".join(notes)
    assert "1 fiscal year end(s) moved onto the filed dates" in text  # 2023-11-30 -> 2023-12-01
    assert "Reconciled" in text and "Media" in text
    facts = [r for p in props if p.target_path == "facts[]" for r in p.proposed_value]
    # revenue and Media agree with the filing: not proposed again, and no copy of the Media line
    assert not [f for f in facts if f["line_item"] in ("revenue", MEDIA)]
    assert not [f for f in facts if f["line_item"] == "user.segments.revenue.media"]
    # Cloud A / B are parts of the filing's Media line and sit right under it
    cloud = next(f for f in facts if f["line_item"] == "user.segments.revenue.cloud_a")
    assert cloud["parent"] == MEDIA and cloud["period"] == "FY 2022-12-03..2023-12-01"
    layout = next(p.proposed_value for p in props if p.target_path == "lines[]")
    spec = next(s for s in layout if s["line_id"] == "user.segments.revenue.cloud_a")
    assert (spec["depth"], 3 < spec["order"] < 4) == (2, True)
    assert not [s for s in layout if s["line_id"] == "user.segments.revenue.media"]
    # a figure that differs from the filing gets its own proposal, keeping the filed value
    cash = next(p for p in props if any(r["line_item"] == "cash" for r in p.proposed_value))
    diff = next(r for r in cash.proposed_value if r.get("reported_value") is not None)
    assert (diff["reported_value"], diff["value"]) == (61, 60) and "differ" in cash.rationale
    # a fraction against a zero is not a match (Common Stock 0.06 vs preferred stock 0)
    assert any(f["line_item"] == "user.balance.common_stock" for f in facts)


def test_forecast_label_above_a_date_header_in_a_plain_table():
    rows = [
        ["In Millions of USD", "2024 A", "2025 A (Fwd)"],
        ["12 Months Ending", datetime(2024, 12, 31), datetime(2025, 12, 31)],
        ["Revenue", 10, 12],
    ]
    t = U.read_rows(rows, "plain.xlsx / Sheet1")
    assert t is not None and [p.end for p in t.periods] == ["2024-12-31"]


# ---------------------------------------------------------------- other industries (no company is special)
HEAD = [
    ["Co (CO US Equity)"],
    ["In Millions of USD", None, None, None, "2023 A (Rep)", "2024 A (Rep)", "2025 A (Fwd)"],
    [
        "12 Months Ending",
        "Field Expression",
        "Calcrt Field",
        "Segment Id",
        datetime(2023, 12, 31),
        datetime(2024, 12, 31),
        datetime(2025, 12, 31),
    ],
]


def L(label, code, *v):  # noqa: N802
    return [label, code, "X", None, *v]


def G(label, code, sid, *v):  # noqa: N802
    return [label, code, "X", sid, *v]


def test_a_bank_keeps_its_own_lines_in_its_own_order():
    grid = HEAD + [
        ["  Segment Breakdown"],
        ["  Consumer Banking"],
        G("    Revenue", SALES, "S1", 70_000, 72_000, 75_000),
        G("    Net Income", "NET_INCOME", "S1", 21_000, 22_000, 23_000),
        ["  Investment Bank"],
        G("    Revenue", SALES, "S2", 86_000, 91_600, 96_000),
        G("    Net Income", "NET_INCOME", "S2", 28_600, 36_500, 29_000),
        ["  Company Operating Metrics"],
        L("  Net Interest Margin (%)", "NET_INT_MARGIN", 2.7, 2.6, 2.5),
        ["  Income Statement"],
        L("  Total Revenue", SALES, 156_000, 163_600, 171_000),
        L("    Net Interest Income", "IS_NET_INTEREST_INCOME", 89_000, 92_600, 95_000),
        L("    Non-Interest Income", "IS_TOTAL_NON_INTEREST_INCOME", 67_000, 71_000, 76_000),
        L("  Provision for Credit Losses", "IS_PROV_FOR_LOAN_LOSS", 9_300, 10_700, 11_000),
        L("  Non-Interest Expense", "IS_TOTAL_NON_INTEREST_EXPENSE", 87_000, 91_800, 95_000),
        L("  Pre-Tax Income", "PRETAX_INC", 60_000, 61_100, 65_000),
        L("  Net Income", "NET_INCOME", 49_600, 58_500, 52_000),
        ["  Condensed Balance Sheet"],
        L("    Loans, Net", "BS_LOAN_MTG", 1_300_000, 1_320_000, 1_350_000),
        L("    Total Assets", "BS_TOT_ASSET", 3_875_000, 4_003_000, 4_100_000),
    ]
    t = B.read(grid, "MODL_BANK.xlsx / Multiple Periods")
    assert t is not None
    props, _ = U.import_proposals([t], [], "MODL_BANK.xlsx", current_lines=[])
    facts = [r for p in props if p.target_path == "facts[]" for r in p.proposed_value]
    layout = [r for p in props if p.target_path == "lines[]" for r in p.proposed_value]
    inc = S.build(facts, lines=layout)["income"]
    shown = [(r.label, r.depth) for r in inc.rows if r.style != "ratio"]
    assert shown[:7] == [
        ("Total Revenue", 0),
        ("Net Interest Income", 1),
        ("Non-Interest Income", 1),
        ("Provision for Credit Losses", 0),
        ("Non-Interest Expense", 0),
        ("Pre-Tax Income", 0),
        ("Net Income", 0),
    ]  # the file's order; no cost of revenue or gross profit is made up
    assert inc.row("revenue").style == "subtotal"  # type: ignore[union-attr]
    checks = " | ".join(t.checks)
    assert "Revenue by segment breakdown: the 2 lines add up to the reported total in FY2023-FY2024" in checks
    assert (
        "Net Income by segment breakdown: the 2 lines add up to the reported total in FY2023-FY2024" in checks
    )


def test_a_retailer_breakdown_of_net_sales_and_two_revenue_rows():
    grid = HEAD + [
        ["  Regional Breakdown"],
        ["  Net Sales"],
        G("    United States", SALES, "R1", 176_000, 186_000, 196_000),
        G("    International", SALES, "R2", 66_000, 68_400, 72_000),
        ["  Company Operating Metrics"],
        L("  Number of Warehouses", "STORE_COUNT", 871, 891, 914),
        ["  Income Statement"],
        L("  Total Revenue", SALES, 246_580, 259_228, 273_200),
        L("    Net Sales", "IS_NET_SALES", 242_000, 254_400, 268_000),
        L("    Membership Fees", "IS_MEMBERSHIP_FEES", 4_580, 4_828, 5_200),
        L("  Merchandise Costs", COGS, 216_000, 227_000, 239_000),
    ]
    t = B.read(grid, "MODL_SHOP.xlsx / Multiple Periods")
    assert t is not None
    lines = by_key(t)
    assert lines["revenue"].values == {0: 246_580, 1: 259_228}  # the coded total, not Net Sales
    assert lines["user.income.net_sales"].parent == "revenue"
    assert lines["user.segments.number_of_warehouses"].unit == "count"
    assert "Revenue by regional breakdown: the 2 lines add up to the reported Net Sales in FY2023-FY2024" in (
        t.checks
    )
    # with a filing layout for the income statement, the file's order is not proposed for it
    props, _ = U.import_proposals(
        [t], [], "MODL_SHOP.xlsx", current_lines=[{"line_id": "revenue", "statement": "income", "order": 0}]
    )
    layout = [r for p in props if p.target_path == "lines[]" for r in p.proposed_value]
    assert layout and not [s for s in layout if s["statement"] == "income"]
