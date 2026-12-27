"""Trace a number: chains from a figure to its filing, formula, drivers and the accepted proposal, and the
audit list of figures with no traceable source. No network, no database."""

from __future__ import annotations

import io
from typing import Any

import openpyxl

from app.components import trace_panel
from erw.domain.models import StageId
from erw.services import report_numbers as rn
from erw.services import trace

URL = "https://www.sec.gov/Archives/edgar/data/1/000000000125000001/"
TREASURY = "https://home.treasury.gov/rates"


def fact(item: str, year: int, value: float, tag: str = "", source: str | None = None) -> dict[str, Any]:
    src = f"10-K 0000000001-{year % 100 + 1}-000001 filed {year + 1}-02-01; us-gaap:{tag}; {URL}"
    return {
        "line_item": item,
        "period": f"FY {year - 1}-12-31..{year}-12-31",
        "value": value,
        "unit": "USD",
        "scale": 1_000_000,
        "source": src if source is None else source,
        "status": "approved",
    }


def inherited() -> dict[str, Any]:
    facts = [
        fact("revenue", 2024, 1000.0, "Revenues"),
        fact("revenue", 2025, 1100.0, "Revenues"),
        fact("operating_income", 2024, 150.0, "OperatingIncomeLoss"),
        fact("operating_income", 2025, 176.0, "OperatingIncomeLoss"),
        fact("net_income", 2025, 120.0, "NetIncomeLoss"),
        fact("sbc", 2025, 30.0, source=""),  # a fact with no source at all
    ]
    statements = {
        "base": {
            "periods": ["FY2025A", "FY2026E", "FY2027E"],
            "income_statement": {
                "revenue": [1100.0, 1210.0, 1306.8],
                "operating_income": [176.0, 205.7, 222.2],
                "net_income": [120.0, 150.0, 165.0],
                "ebitda": [200.0, 230.0, 250.0],
            },
        }
    }
    assumptions = [
        {
            "driver": "revenue_growth",
            "case": "base",
            "values": {"FY2026E": 0.10, "FY2027E": 0.08},
            "method": "Guidance midpoint",
            "rationale": "Management guides to 9% to 11% growth",
            "outlier_justification": "two new plants are contracted",
        },
        {
            "driver": "tax_rate",
            "case": "base",
            "values": {"FY2026E": 0.21, "FY2027E": 0.21},
            "method": "Statutory",
        },
        {"driver": "revenue_growth", "case": "upside", "values": {"FY2026E": 0.15}},
    ]
    rf = {"value": 0.045, "source": f"US Treasury 10-year par yield: {TREASURY}"}
    beta = {"value": 1.1, "source": "Bottom-up industry beta"}
    erp = {"value": 0.05, "source": ""}
    valuation = {
        "wacc_build": {
            "risk_free": rf,
            "beta": beta,
            "equity_risk_premium": erp,
            "cost_of_equity": 0.10,
            "wacc": 0.09,
        },
        "inputs": {
            "risk_free": rf,
            "beta": beta,
            "erp": erp,
            "share_price": {"value": 50.0, "source": "Close"},
        },
    }
    return {
        "brief": {"company": {"ticker": "TST", "name": "Test Co"}},
        "business": {},
        "history": {"facts": facts},
        "forecast": {"statements": statements, "assumptions": assumptions, "case_weights": {"base": 1.0}},
        "valuation": valuation,
    }


def decisions(inh: dict[str, Any]) -> trace.Decisions:
    at = "2026-12-20T09:30:00"
    return trace.Decisions(
        proposals={
            3: [
                {
                    "target_path": "facts[]",
                    "agent_id": "sec-xbrl-history",
                    "decision": "accepted",
                    "decided_at": at,
                    "proposed_value": [f for f in inh["history"]["facts"] if f["line_item"] == "revenue"],
                    "final_value": None,
                }
            ],
            4: [
                {
                    "target_path": "assumptions[]",
                    "agent_id": "engine-forecast-defaults",
                    "decision": "edited",
                    "decided_at": at,
                    "final_value": [a for a in inh["forecast"]["assumptions"] if a["case"] == "base"],
                },
                {  # a rejected proposal is not a decision that put the value there
                    "target_path": "assumptions[]",
                    "agent_id": "other",
                    "decision": "rejected",
                    "decided_at": at,
                    "final_value": inh["forecast"]["assumptions"],
                },
            ],
            5: [
                {
                    "target_path": "inputs.risk_free",
                    "agent_id": "valuation-inputs",
                    "decision": "accepted",
                    "decided_at": at,
                }
            ],
        },
        approvals={3: {"version": 2, "by": "analyst", "at": "2026-12-21T10:00:00"}},
    )


def kinds(chain: trace.Chain) -> list[str]:
    return [s.kind for s in chain.steps]


# ------------------------------------------------------------------------------------ Stage 3
def test_reported_figure_traces_to_its_filing_tag_link_and_the_accepted_proposal():
    inh = inherited()
    c = trace.history(inh, "revenue", 2025, decisions=decisions(inh))
    assert c.traced and c.shown == "$1,100m" and kinds(c) == ["history", "document", "decision"]
    doc = c.steps[1]
    assert doc.title == "10-K 0000000001-26-000001 filed 2026-02-01"
    assert doc.detail == "XBRL tag us-gaap:Revenues" and doc.url == URL
    assert c.steps[2].title == "Accepted by the analyst on 2026-12-20 09:30"
    assert "sec-xbrl-history" in c.steps[2].detail


def test_value_with_no_proposal_says_so_and_names_no_decision():
    inh = inherited()
    c = trace.history(inh, "net_income", 2025, decisions=decisions(inh))
    assert c.traced  # its filing is known
    last = c.steps[-1]
    assert last.title == "No accepted proposal holds this value"
    assert "version 2 was approved by analyst on 2026-12-21 10:00" in last.detail
    unloaded = trace.history(inh, "net_income", 2025)
    assert unloaded.steps[-1].title == "Decision record not loaded"


def test_figure_with_no_source_or_not_held_is_marked_untraced():
    inh = inherited()
    no_source = trace.history(inh, "sbc", 2025)
    assert not no_source.traced and "no source" in no_source.gap
    missing = trace.history(inh, "net_income", 2024)
    assert not missing.traced and not missing.steps and "no reported net income for FY2024" in missing.gap
    assert not trace.history(inh, "revenue", 2019).traced


# ------------------------------------------------------------------------------------ Stage 4
def test_forecast_figure_shows_formula_drivers_decision_and_the_base_year_filing():
    inh = inherited()
    c = trace.forecast(inh, "revenue", "base", 2026, decisions=decisions(inh))
    assert c.traced and c.shown == "$1,210m"
    assert kinds(c) == ["forecast", "driver", "decision", "note", "history", "document", "decision"]
    assert "prior-year revenue x (1 + revenue growth)" in c.steps[0].detail
    driver = c.steps[1]
    assert driver.title == "Revenue growth FY2026E = 10.0%"
    assert "Guidance midpoint" in driver.detail and "two new plants are contracted" in driver.detail
    assert c.steps[2].title.startswith("Edited and accepted by the analyst on 2026-12-20")
    assert c.steps[4].title == "Revenue FY2025 = $1,100m" and c.steps[5].url == URL


def test_forecast_line_with_no_formula_entry_still_reaches_no_source_without_a_base_year():
    inh = inherited()
    c = trace.forecast(inh, "ebitda", "base", 2026)  # no driver held, and Stage 3 has no EBITDA
    assert not c.traced and "neither a driver" in c.gap
    assert not trace.forecast(inh, "revenue", "downside", 2026).traced  # no such case
    base = trace.forecast(inh, "revenue", "base", 2025)  # the model's base year is the reported figure
    assert base.traced and kinds(base)[:2] == ["forecast", "history"]


# ------------------------------------------------------------------------------------ Stage 5
def test_valuation_figure_lists_inputs_with_their_own_sources():
    inh = inherited()
    c = trace.valuation(inh, "cost_of_equity", decisions=decisions(inh))
    assert c.traced and c.shown == "10.0%"
    assert "risk-free rate + beta x equity risk premium" in c.steps[0].detail
    by_title = {s.title: s for s in c.steps if s.kind == "input"}
    assert by_title["Risk-free rate = 0.045"].url == TREASURY
    assert by_title["Equity risk premium = 0.05"].detail == "Stage 5 holds no source for this input."
    titles = [s.title for s in c.steps if s.kind == "decision"]
    assert (
        titles[0].startswith("Accepted by the analyst")
        and titles[1] == "No accepted proposal holds this value"
    )
    assert not trace.valuation(inh, "terminal_growth").traced  # Stage 5 holds none


# ------------------------------------------------------------------------------------ report
def test_report_numbers_are_traced_and_the_rest_listed_for_audit():
    inh = inherited()
    view = {
        "sections": [
            {
                "id": "s1",
                "title": "Estimates",
                "body": "We forecast FY2026 revenue of $1,210m. Revenue was $1,100m in FY2025. "
                "The operating margin was 16.0% in FY2025. The plant employs 4,000 people and cost $75m.",
            }
        ],
        "claims": [{"text": "The plant employs 4,000 people and cost $75m.", "evidence_ids": [URL]}],
    }
    r = trace.report(
        inh,
        view,
        decisions=decisions(inh),
        tables=[("Exhibit 1 (table)", [["", "FY2025"], ["Revenue", "$1,100m"]])],
    )
    by_text = {e.text: e for e in r.entries}
    assert by_text["$1,210m"].traced and by_text["$1,210m"].chain.steps[0].kind == "forecast"
    margin = by_text["16.0%"]
    assert margin.traced and "operating income / revenue" in margin.chain.steps[0].title
    assert [s.kind for s in margin.chain.steps].count("document") == 2  # both lines reach their filing
    cost = by_text["$75m"]
    assert not cost.traced and cost in r.untraced and cost.cited == [URL]
    assert "has not been checked against" in cost.chain.gap
    assert any(e.where == "Exhibit 1 (table)" and e.traced for e in r.entries)
    assert len(r.traced) + len(r.untraced) == len(r.entries)


def test_a_number_that_contradicts_the_model_has_no_source():
    inh = inherited()
    view = {"sections": [{"id": "s1", "title": "Estimates", "body": "Revenue was $1,300m in FY2025."}]}
    (entry,) = trace.report(inh, view).entries
    assert entry.status == rn.MISMATCH and not entry.traced and "not $1,300m" in entry.chain.gap


# ------------------------------------------------------------------------------------ Excel and UI
def test_sources_rows_cover_history_forecast_and_valuation_and_mark_gaps():
    inh = inherited()
    rows = trace.source_rows(inh, decisions(inh))
    assert rows[0] == trace.SOURCE_HEAD
    hist = next(r for r in rows if r[:3] == ["History", "Revenue", "FY2025"])
    assert hist[3] == "$1,100m" and "us-gaap:Revenues" in hist[4] and hist[6] == URL
    assert hist[7].startswith("Accepted by the analyst")
    sbc = next(r for r in rows if r[0] == "History" and r[2] == "FY2025" and r[3] == "$30m")
    assert sbc[4] == "" and "no source" in sbc[5]
    fc = next(r for r in rows if r[:3] == ["Forecast (base)", "Revenue", "FY2026E"])
    assert "prior-year revenue" in fc[4] and "Revenue growth FY2026E = 10.0%" in fc[5]
    assert any(r[0] == "Valuation" and r[1] == "WACC" for r in rows)


def test_excel_model_has_a_sources_sheet_that_marks_untraced_figures():
    from types import SimpleNamespace

    from erw.export.excel import _sources  # noqa: PLC2701

    inh = inherited()
    run = SimpleNamespace(payloads={s: inh[s.key] for s in StageId if s.key in inh})
    wb = openpyxl.Workbook()
    _sources(wb.active, run, decisions(inh))
    out = io.BytesIO()
    wb.save(out)
    ws = openpyxl.load_workbook(io.BytesIO(out.getvalue())).active
    cells = [[c.value for c in row] for row in ws.iter_rows(min_row=4)]
    assert cells[0] == trace.SOURCE_HEAD
    assert any(r[4] == "NO TRACEABLE SOURCE" for r in cells)
    link = next(c for row in ws.iter_rows(min_row=5) for c in row if c.column == 7 and c.value == URL)
    assert link.hyperlink is not None and link.hyperlink.target == URL


def test_panel_offers_the_stage_lines_and_renders_a_chain():
    inh = inherited()
    lines, years = trace_panel.options(StageId.HISTORY, inh["history"], inh)
    assert {"label": "Revenue", "value": "revenue"} in lines and years == [2024, 2025]
    lines5, years5 = trace_panel.options(StageId.VALUATION, inh["valuation"], inh)
    assert "wacc" in [o["value"] for o in lines5] and years5 == []
    chain = trace_panel.one(StageId.FORECAST, inh["forecast"], inh, None, "revenue", "base", 2026)
    text = str(trace_panel.chain_view(chain))
    assert "Traced" in text and URL in text
    gap = trace_panel.chain_view(trace_panel.one(StageId.HISTORY, inh["history"], inh, None, "sbc", "", 2025))
    assert "No traceable source" in str(gap)
    shown = str(
        trace_panel.report_view(
            trace.report(inh, {"sections": [{"id": "s", "title": "T", "body": "It cost $75m."}]})
        )
    )
    assert "No traceable source (audit list)" in shown and "$75m" in shown


def test_app_has_the_trace_panels_and_tab():
    from app.main import create_app

    app = create_app()
    text = str(app.layout() if callable(app.layout) else app.layout)
    outputs = " ".join(app.callback_map)
    assert "rep-trace-body" in outputs
    for stage in (3, 4, 5):
        assert f"trace-{stage}-out" in outputs
    assert text  # the layout builds
