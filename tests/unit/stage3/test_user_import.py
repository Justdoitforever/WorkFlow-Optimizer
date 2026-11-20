"""Analyst-imported financials (Bloomberg-style Excel / CSV) -> proposals -> the three statements."""

from __future__ import annotations

import io
from datetime import datetime

from openpyxl import Workbook

from erw.domain.models import ClaimType
from erw.engine import statements as S
from erw.ingest.user_import import import_proposals, parse_period, read_file, read_rows

SEC = "10-K 0001045810-26-000021 filed 2026-02-25; us-gaap:Revenues; https://www.sec.gov/Archives/x/"


def sec(item, period, value):
    return {
        "line_item": item,
        "period": period,
        "value": value,
        "unit": "USD",
        "scale": 1_000_000,
        "source": SEC,
        "status": "approved",
    }


def bloomberg_workbook() -> bytes:
    wb = Workbook()
    inc = wb.active
    inc.title = "Income - Adjusted"
    ends = [datetime(2024, 1, 28), datetime(2025, 1, 26), datetime(2026, 1, 25), datetime(2027, 1, 31)]
    for row in [
        ["NVIDIA Corp (NVDA US) - Adjusted"],
        ["In Millions of USD except Per Share", "FY 2024", "FY 2025", "FY 2026", "FY 2027 E"],
        ["12 Months Ending", *ends],
        ["Revenue", 60_922, 130_497, 215_938, 320_000],
        ["  + Data Center", 47_525, 115_186, 193_737, 290_000],
        ["  + Gaming", 10_447, 11_350, 16_000, 18_000],
        ["  - Cost of Revenue", 16_621, 32_639, 62_475, 90_000],
        ["Gross Profit", 44_301, 97_858, 153_463, 230_000],
        ["Operating Income", 32_972, 81_453, 130_387, 200_000],
        ["EBITDA", 34_480, 83_317, 133_000, 205_000],
        ["Diluted EPS", 1.19, 2.94, 4.90, 7.10],
    ]:
        inc.append(row)
    bs = wb.create_sheet("Bal Sheet - Standardized")
    for row in [
        ["In Millions of USD"],
        ["", "FY 2024", "FY 2025", "FY 2026"],
        ["12 Months Ending", *ends[:3]],
        ["Cash & Cash Equivalents", 7_280, 8_589, 10_605],
        ["Total Assets", 65_728, 111_601, 206_803],
        ["  Purchase Obligations", 16_100, 30_800, 50_300],
    ]:
        bs.append(row)
    kpi = wb.create_sheet("Segments & KPIs")
    for row in [
        ["", "FY 2024", "FY 2025", "FY 2026"],
        ["Number of Employees", 29_600, 36_000, 42_000],
        ["Gross Margin %", "72.7%", "75.0%", "71.1%"],
        ["Capital Expenditures", -1_069, -3_236, -6_000],
    ]:
        kpi.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_period_forms():
    assert parse_period("FY 2024").kind == "FY" and parse_period("FY 2024").fy == 2024
    assert parse_period("FY24").fy == 2024
    assert parse_period("FY 2027 E").estimate
    assert parse_period("2027 BEst").estimate
    q = parse_period("Q1 2025")
    assert (q.kind, q.fy, q.q) == ("Q", 2025, 1)
    assert (parse_period("1Q25").q, parse_period("1Q25").fy) == (1, 2025)
    assert parse_period("2025 Q3").q == 3
    assert parse_period("01/25/2026").end == "2026-01-25"
    assert parse_period("LTM") is None and parse_period("Revenue") is None and parse_period("12") is None


def test_reads_a_bloomberg_style_workbook():
    tables = read_file(bloomberg_workbook(), "nvda_fa.xlsx")
    assert [t.source.split(" / ")[1] for t in tables] == [
        "Income - Adjusted",
        "Bal Sheet - Standardized",
        "Segments & KPIs",
    ]
    inc = tables[0]
    assert inc.scale == 1_000_000 and inc.currency == "USD"
    assert [p.end for p in inc.periods] == ["2024-01-28", "2025-01-26", "2026-01-25"]  # estimate dropped
    assert any("estimate" in n for n in inc.notes)
    by = {ln.label: ln for ln in inc.lines}
    assert by["Revenue"].standard and by["Revenue"].key == "revenue"
    dc = by["Data Center"]
    assert not dc.standard and dc.key == "user.income.data_center" and dc.parent == "revenue"
    assert by["Cost of Revenue"].key == "cogs"
    assert by["EBITDA"].key == "user.income.ebitda" and by["EBITDA"].parent == ""
    assert by["Diluted EPS"].unit == "USD/shares"
    assert by["Data Center"].cells[2] == "Income - Adjusted!D5"
    kpi = {ln.label: ln for ln in tables[2].lines}
    assert kpi["Number of Employees"].unit == "count" and kpi["Number of Employees"].statement == "segments"
    assert kpi["Gross Margin %"].unit == "pure" and kpi["Gross Margin %"].values[0] == 0.727
    # a standard line on the KPI sheet still lands on its own statement
    assert kpi["Capital Expenditures"].key == "capex" and kpi["Capital Expenditures"].statement == "cash_flow"


def test_proposals_only_for_new_or_different_values():
    current = [
        sec("revenue", "FY 2025-01-27..2026-01-25", 215_938),  # same as the file: not proposed
        sec("revenue", "FY 2023-01-30..2024-01-28", 60_900),  # differs: proposed, old value kept
        sec("total_assets", "at 2026-01-25", 206_803),
    ]
    props, notes = import_proposals(read_file(bloomberg_workbook(), "nvda_fa.xlsx"), current, "nvda_fa.xlsx")
    by = {p.proposed_value[0]["line_item"]: p for p in props}
    assert all(p.claim_type == ClaimType.REPORTED_FACT and p.target_path == "facts[]" for p in props)
    rev = by["revenue"].proposed_value
    assert [r["period"][-10:] for r in rev] == ["2024-01-28", "2025-01-26"]
    assert rev[0]["value"] == 60_922 and rev[0]["reported_value"] == 60_900
    assert "replaces 60,900.00" in rev[0]["adjustment"]["reason"]
    assert "reported_value" not in rev[1]
    assert "1 value(s) differ" in by["revenue"].rationale
    assert by["revenue"].evidence[0].source_type == "user_upload"
    assert [r["period"] for r in by["total_assets"].proposed_value] == ["at 2024-01-28", "at 2025-01-26"]
    capex = by["capex"].proposed_value
    assert capex[0]["value"] == 1_069  # outflow shown negative in the file, stored positive
    assert any("same figure" in n for n in notes)


def test_accepted_import_updates_the_statements():
    current = [sec("revenue", "FY 2025-01-27..2026-01-25", 215_938)]
    props, _ = import_proposals(read_file(bloomberg_workbook(), "nvda_fa.xlsx"), current, "nvda_fa.xlsx")
    facts = current + [row for p in props for row in p.proposed_value]
    st = S.build(facts)
    inc = st["income"]
    keys = [r.key for r in inc.rows]
    # Data Center and Gaming sit under Revenue, indented; EBITDA is added at the end
    assert keys.index("user.income.data_center") == keys.index("revenue") + 1
    assert keys.index("user.income.gaming") == keys.index("revenue") + 2
    dc = inc.row("user.income.data_center")
    assert dc is not None and dc.depth == 1 and dc.custom and dc.label == "Data Center"
    assert dc.value(inc.columns[-1]) == 193_737
    assert inc.row("user.income.ebitda") is not None
    bs = st["balance"]
    po = bs.row("user.balance.purchase_obligations")
    assert po is not None and po.value(bs.columns[0]) == 16_100
    seg = st["segments"]
    emp = seg.row("user.segments.number_of_employees")
    assert emp is not None and emp.value(seg.columns[-1]) == 42_000
    gm = seg.row("user.segments.gross_margin")
    assert gm is not None and gm.style == "ratio" and abs(gm.value(seg.columns[0]) - 0.727) < 1e-9
    # rejected or not-yet-accepted company lines stay out of the approved statements
    pending = [{**r, "status": "proposed"} for r in facts if r["line_item"] == "user.income.ebitda"]
    others = [r for r in facts if r["line_item"] != "user.income.ebitda"]
    assert S.build(others + pending)["income"].row("user.income.ebitda") is None
    assert S.build(others + pending, include_proposed=True)["income"].row("user.income.ebitda")


def test_analyst_lines_rename_move_and_hide():
    current = [sec("revenue", "FY 2025-01-27..2026-01-25", 215_938)]
    props, _ = import_proposals(read_file(bloomberg_workbook(), "nvda_fa.xlsx"), current, "nvda_fa.xlsx")
    facts = current + [row for p in props for row in p.proposed_value]
    lines = [
        {"line_id": "user.income.data_center", "label": "Data Center (compute + networking)"},
        {"line_id": "user.income.gaming", "statement": "segments"},
        {"line_id": "user.income.ebitda", "hidden": True},
        {"line_id": "revenue", "label": "Total revenue"},
    ]
    st = S.build(facts, lines=lines)
    inc = st["income"]
    assert inc.row("user.income.data_center").label == "Data Center (compute + networking)"  # type: ignore[union-attr]
    assert inc.row("revenue").label == "Total revenue"  # type: ignore[union-attr]
    assert inc.row("user.income.gaming") is None and st["segments"].row("user.income.gaming") is not None
    assert inc.row("user.income.ebitda") is None


def test_csv_with_quarters_and_mnemonics():
    rows = [
        ["Ticker: COST US", "", "", "", ""],
        ["In Thousands of USD", "Field", "Q1 2026", "Q2 2026", "Q3 2026"],
        ["Revenue", "SALES_REV_TURN", "67,307,000", "69,595,000", "63,205,000"],
        ["Membership Fees", "", "1,329,000", "1,355,000", "1,240,000"],
        ["Warehouses", "", "914", "923", "927"],
    ]
    t = read_rows(rows, "cost.csv")
    assert t is not None and t.scale == 1_000
    rev = next(ln for ln in t.lines if ln.mnemonic == "SALES_REV_TURN")
    assert rev.key == "revenue"
    props, _ = import_proposals([t], [], "cost.csv")
    by = {p.proposed_value[0]["line_item"]: p.proposed_value for p in props}
    assert by["revenue"][0]["period"] == "Q1 FY2026" and by["revenue"][0]["value"] == 67_307
    assert by["user.income.membership_fees"][0]["value"] == 1_329
    st = S.build([r for v in by.values() for r in v], "quarterly")
    assert st["income"].row("user.income.membership_fees") is not None


def test_page_upload_and_indented_company_rows():
    import base64
    import json

    from app.pages import stage3_history as page

    contents = "data:application/vnd.ms-excel;base64," + base64.b64encode(bloomberg_workbook()).decode()
    props, notes = page.import_upload(contents, "nvda_fa.xlsx", [])
    assert props and "3 table(s)" in notes[0]
    facts = [row for p in props for row in p.proposed_value]
    table = json.dumps(page.statement_table(S.build(facts)["income"]).to_plotly_json(), default=str)
    assert "Data Center" in table and "erw-fin-custom" in table and "paddingLeft" in table
    empty = page.import_upload(
        "data:text/csv;base64," + base64.b64encode(b"just,words\nno,periods\n").decode(), "x.csv", []
    )
    assert empty[0] == [] and "No table found" in empty[1][0]
