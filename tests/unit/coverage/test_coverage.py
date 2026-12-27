"""Coverage: companies by industry, master-model versions, report archive, Excel export, page wiring."""

from __future__ import annotations

import copy
import io

import openpyxl

from erw.domain.models import StageId
from erw.export.excel import master_model_xlsx, model_filename, report_filename, report_markdown
from erw.services import coverage as cov
from tests.fixtures_payloads import VALID


def complete_run(
    wf,
    runs,
    ticker="COST",
    title="COST new idea",
    pack="consumer_staples_retail",
    target=1000.0,
    view_extra=None,
):
    run = runs.start(title, ticker)
    for s in StageId:
        payload = copy.deepcopy(VALID[s])
        if s == StageId.BRIEF:
            payload["company"] = {**payload["company"], "ticker": ticker, "name": f"{ticker} Inc."}
        if s == StageId.BUSINESS:
            payload["industry_pack_id"] = pack
        if s == StageId.VALUATION:  # the report's target must agree with the approved valuation
            payload["methods"][0]["value_per_share"] = target
        if s == StageId.VIEW:
            payload["price_target"] = target
            payload["report_doc"] = f"# {ticker} report {target}\n\nBody."
            payload.update(view_extra or {})
        wf.create_draft(run.run_id, s, payload)
        wf.submit(run.run_id, s)
        wf.approve(run.run_id, s)
    return run


def test_incomplete_runs_are_not_covered(wf, runs, session_factory):
    run = runs.start("draft only", "COST")
    wf.create_draft(run.run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    assert cov.companies(session_factory) == []


def test_master_model_versions_and_report_archive(wf, runs, session_factory):
    first = complete_run(wf, runs, target=900.0)
    second = complete_run(wf, runs, title="COST Q3 update", target=1100.0)
    (co,) = cov.companies(session_factory)
    assert co.industry == "Consumer Staples Retail"
    assert [r.model_version for r in co.runs] == [1, 2]
    assert co.master.run.run_id == second.run_id  # latest completed run is the master model
    assert [r.run.run_id for r in co.reports] == [second.run_id, first.run_id]  # newest first
    assert all(r.approved_at is not None for r in co.reports)
    assert co.reports[1].view["price_target"] == 900.0  # earlier report kept unchanged


def test_grouped_by_industry(wf, runs, session_factory):
    complete_run(wf, runs, ticker="COST")
    complete_run(wf, runs, ticker="NVDA", title="NVDA", pack="semis_accelerated_compute")
    groups = cov.by_industry(session_factory)
    assert {k: [c.ticker for c in v] for k, v in groups.items()} == {
        "Consumer Staples Retail": ["COST"],
        "Semiconductors": ["NVDA"],
    }


def test_industry_falls_back_to_sic_then_unclassified():
    assert cov.industry_of({"business_map": {"industry_sic": "3674 SEMICONDUCTORS & RELATED DEVICES"}}) == (
        "Semiconductors & Related Devices"
    )
    assert cov.industry_of({"industry_pack_id": "my_custom_pack"}) == "My Custom Pack"
    # a pack in the industry library is named as the library names it ("Software Saas" before)
    assert cov.industry_of({"industry_pack_id": "software_saas"}) == "Software & SaaS"
    assert cov.industry_of({"industry_pack_id": "banks"}) == "Banks"
    assert cov.industry_of({}) == cov.UNCLASSIFIED


def test_excel_master_model(wf, runs, session_factory):
    complete_run(wf, runs)
    co = cov.company(session_factory, "cost")
    wb = openpyxl.load_workbook(io.BytesIO(master_model_xlsx(co)))
    assert wb.sheetnames == [
        "Cover",
        "Valuation",
        "Forecast",
        "Assumptions",
        "History",
        "Checks",
        "Report",
        "Sources",
    ]
    formulas = [c.value for row in wb["Valuation"].iter_rows() for c in row if isinstance(c.value, str)]
    assert any(f.startswith("=SUMPRODUCT(") for f in formulas)
    assert wb["Cover"]["B5"].value == "COST"
    run = co.master
    assert model_filename(co, run).startswith("COST_master_model_v1_")
    assert report_filename(co, run).endswith("_v1.md")
    md = report_markdown(co, run)
    assert "# COST report 1000.0" in md and "educational purposes" in md


def test_excel_master_model_drops_characters_xml_cannot_hold(wf, runs, session_factory):
    """A broker PDF's broken line-end hyphen reads as U+FFFE ("mid-single" U+FFFE " digits") and OCR can leave
    a control character: the workbook drops them instead of writing a file Excel reports as corrupt."""
    text = f"ARR growth trending towards mid-single{chr(0xFFFE)} digits{chr(0x0B)}."
    complete_run(wf, runs, view_extra={"report_doc": "# COST report 1000.0" + chr(10) * 2 + text})
    data = master_model_xlsx(cov.company(session_factory, "cost"))
    wb = openpyxl.load_workbook(io.BytesIO(data))  # parses: nothing XML refuses was written
    cells = [
        c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row if isinstance(c.value, str)
    ]
    assert any("mid-single digits." in v for v in cells)


def test_coverage_page_wires(db_url, monkeypatch, wf, runs):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.pages import coverage as page
    from app.services import _factory

    _factory.cache_clear()
    complete_run(wf, runs)
    app = create_app()
    assert app.layout() is not None
    body = page._company_view("COST")
    text = str(body.to_plotly_json())
    assert "Download Excel model" in text and "Research report" in text
    assert "cov-dl" in text and "cov-pick" in text and "Reports (1)" in text
    assert "COST report 1000.0" in text  # latest report rendered in the page
    _factory.cache_clear()


def test_report_dropdown_lists_every_report_with_dates(db_url, monkeypatch, wf, runs, session_factory):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.pages import coverage as page
    from app.services import _factory

    _factory.cache_clear()
    complete_run(wf, runs, target=900.0)
    complete_run(wf, runs, title="COST Q3 update", target=1100.0)
    co = cov.company(session_factory, "COST")
    card = str([c.to_plotly_json() for c in page._report_card(co, co.master)])
    assert "Reports (2)" in card and card.count("cov-pick") == 2
    assert card.count(f"{co.master.approved_at:%d %b %Y}") >= 2  # dates shown in the dropdown
    older = page._report_card(co, co.runs[0])
    assert "COST report 900.0" in str([c.to_plotly_json() for c in older])
    _factory.cache_clear()
