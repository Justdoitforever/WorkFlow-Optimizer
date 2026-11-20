"""Reported figures from research PDFs into the Stage 3 statements (erw.ingest.pdf_history). The pages are
synthetic positioned words, as in the research-document extractor's own tests; no PDF or network."""

from __future__ import annotations

import base64

from erw.engine import statements as S
from erw.ingest import pdf_history as H
from erw.ingest import research_extract as rx
from erw.ingest import user_import as U
from erw.ingest.pdf_pages import Page, Row, Word


def W(x: float, text: str, y: float) -> Word:  # noqa: N802
    return Word(x, x + 6 * len(text), y, 10.0, text)


def page_of(lines: list[list[tuple[float, str]]], no: int = 4) -> Page:
    rows = [Row(i * 14.0, [W(x, t, i * 14.0) for x, t in ln]) for i, ln in enumerate(lines)]
    return Page(no, rows, False, 900.0)


def broker_page() -> Page:
    return page_of(
        [
            [(100, "Figure 5: Acme summary financials")],
            [(100, "In $mn except EPS")],
            [(400, "FY24A"), (500, "FY25A"), (600, "FY26E"), (700, "FY27E")],
            [(20, "Total Revenue"), (400, "21,505"), (500, "23,769"), (600, "26,600"), (700, "29,000")],
            [
                (20, "Widgets Pros subscription revenue"),
                (400, "14,750"),
                (500, "16,300"),
                (600, "17,600"),
                (700, "19,000"),
            ],
            [
                (20, "Gadgets Consumer subscription revenue"),
                (400, "5,660"),
                (500, "6,500"),
                (600, "7,500"),
                (700, "8,300"),
            ],
            [(20, "Gross Margin (%)"), (400, "89.0%"), (500, "90.4%"), (600, "90.5%"), (700, "90.6%")],
            [
                (20, "Non-GAAP Operating Income"),
                (400, "10,019"),
                (500, "10,986"),
                (600, "12,000"),
                (700, "13,100"),
            ],
            [(20, "GAAP Operating Income"), (400, "7,741"), (500, "8,706"), (600, "9,600"), (700, "10,500")],
            [(20, "Non-GAAP EPS"), (400, "18.42"), (500, "20.94"), (600, "23.30"), (700, "25.90")],
            [(20, "Free Cash Flow"), (400, "7,870"), (500, "9,852"), (600, "10,500"), (700, "11,300")],
        ]
    )


SOURCE = "acme_ubs.pdf (UBS, 2026-01-10)"


def test_reported_figures_only_on_the_right_lines():
    values = rx.read_tables(broker_page(), "UBS")
    t = H.table(H.reported(values), SOURCE)
    assert t is not None and t.kind == "research_pdf"
    assert [p.label for p in t.periods] == ["FY2024", "FY2025"]  # the estimate years are left out
    lines = {ln.key: ln for ln in t.lines}
    assert lines["revenue"].values == {0: 21505, 1: 23769} and lines["revenue"].cells[1] == "page 4"
    assert lines["operating_income"].values[1] == 8706  # the GAAP line is the standard row
    assert lines["fcf"].statement == "cash_flow"
    adjusted = lines["user.segments.non_gaap_operating_income"]
    assert adjusted.statement == "segments" and adjusted.values[1] == 10986
    assert lines["user.segments.non_gaap_eps"].unit == "USD/shares"
    assert not [k for k in lines if "margin" in k]  # ratios are derived, not imported
    assert "Revenue by segment (partial): the 2 lines are 95.9% of the reported total in FY2025" in t.checks
    heading = next(s for s in t.layout if s["style"] == "heading")
    assert heading["label"] == f"Reported in {SOURCE}"


def test_pages_that_disagree_keep_the_first_and_say_so():
    values = [
        {
            "metric": "revenue",
            "basis": "",
            "period": "FY2025",
            "role": "actual",
            "estimate": False,
            "value": 23769.0,
            "unit": "usd_m",
            "label": "Revenue",
            "page": 2,
        },
        {
            "metric": "revenue",
            "basis": "",
            "period": "FY2025",
            "role": "actual",
            "estimate": False,
            "value": 23700.0,
            "unit": "usd_m",
            "label": "Revenue",
            "page": 9,
        },
        {
            "metric": "revenue",
            "basis": "",
            "period": "FY2025",
            "role": "actual",
            "estimate": False,
            "value": 23769.0,
            "unit": "usd_m",
            "label": "Revenue",
            "page": 11,
        },
        {
            "metric": "kpi.total_arr",
            "basis": "",
            "period": "Q4 FY2025",
            "role": "actual",
            "estimate": False,
            "value": 25660.0,
            "unit": "usd_m",
            "label": "Total ARR",
            "page": 3,
        },
        {
            "metric": "revenue",
            "basis": "",
            "period": "CY2025",
            "role": "actual",
            "estimate": False,
            "value": 1.0,
            "unit": "usd_m",
            "label": "Revenue",
            "page": 3,
        },  # calendar year: left out
    ]
    t = H.table(H.reported(values), SOURCE)
    assert t is not None
    assert t.notes == ["Revenue FY2025: 23,769.00 on page 2 and 23,700.00 on page 9; page 2 is used"]
    assert [p.label for p in t.periods] == ["Q4 FY2025", "FY2025"]
    arr = next(ln for ln in t.lines if ln.key == "user.segments.total_arr")
    assert arr.values == {0: 25660.0}


def sec(item, period, value):
    return {
        "line_item": item,
        "period": period,
        "value": value,
        "unit": "USD",
        "scale": 1_000_000,
        "source": "10-K 0000000001-26-000001 filed 2026-01-15; us-gaap:X; https://www.sec.gov/Archives/x/",
        "status": "approved",
    }


def test_reconciles_with_the_filings_using_the_filed_years():
    facts = [
        sec("revenue", "FY 2023-12-02..2024-11-29", 21505),
        sec("revenue", "FY 2024-11-30..2025-11-28", 23769),
        sec("operating_income", "FY 2024-11-30..2025-11-28", 8700),
    ]
    t = H.table(H.reported(rx.read_tables(broker_page(), "UBS")), SOURCE)
    assert t is not None
    props, notes = U.import_proposals([t], facts, SOURCE)
    rows = [r for p in props if p.target_path == "facts[]" for r in p.proposed_value]
    assert not [r for r in rows if r["line_item"] == "revenue"]  # the report agrees with the 10-K
    diff = next(p for p in props if any(r["line_item"] == "operating_income" for r in p.proposed_value))
    changed = next(r for r in diff.proposed_value if r.get("reported_value") is not None)
    assert (changed["reported_value"], changed["value"]) == (8700, 8706)
    assert changed["period"] == "FY 2024-11-30..2025-11-28"  # the filed fiscal year, not "FY2025"
    assert "page 4" in changed["source"] and "cell" not in changed["source"]
    fcf = next(r for r in rows if r["line_item"] == "fcf" and r["period"].endswith("2025-11-28"))
    assert fcf["value"] == 9852
    st = S.build(
        facts + rows, lines=[r for p in props if p.target_path == "lines[]" for r in p.proposed_value]
    )
    assert st["segments"].row("user.segments.revenue.widgets_pros") is not None


def test_stored_documents_and_page_upload(monkeypatch):
    values = [{**v.__dict__} for v in rx.read_tables(broker_page(), "UBS")]
    rec = {
        "doc_id": "doc_1",
        "filename": "acme_ubs.pdf",
        "broker": "UBS",
        "report_date": "2026-01-10",
        "values": values,
        "statements": [],
    }
    empty = {"doc_id": "doc_2", "filename": "sector.pdf", "values": [], "statements": []}
    tables = H.from_documents([rec, empty])
    assert len(tables) == 1 and tables[0].source == SOURCE

    from app.pages import stage3_history as page
    from erw.services import research_docs

    stored = []

    def fake_add(run_id, filename, data, **kw):
        stored.append((run_id, filename, kw.get("stage")))
        return rec

    monkeypatch.setattr(research_docs, "add_document", fake_add)
    contents = "data:application/pdf;base64," + base64.b64encode(b"%PDF-1.7 test").decode()
    props, notes = page.import_upload(contents, "acme_ubs.pdf", [], [], run_id="run_1")
    assert stored == [("run_1", "acme_ubs.pdf", 3)]  # kept with the run's research documents
    assert props and "proposal(s) added" in notes[0]
    monkeypatch.setattr(research_docs, "add_document", lambda *a, **k: empty)
    props, notes = page.import_upload(contents, "sector.pdf", [], [], run_id="run_1")
    assert not props and "No reported figures" in notes[0]
