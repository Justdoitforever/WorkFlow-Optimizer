"""Stage 3 work area: formatting, chart building, wiring."""

from __future__ import annotations

import json

from plotly.utils import PlotlyJSONEncoder

from app.pages import stage3_history as page
from erw.engine import statements as S
from tests.unit.stage3.test_statements import agent_facts


def row(key: str) -> S.Row:
    d = S.ROWS[key]
    return S.Row(d.key, d.label, d.style, d.sign)


def test_formatting():
    assert page.fmt(row("capex"), 6042.0) == "(6,042)"
    assert page.fmt(row("gross_margin"), 0.7107) == "71.1%"
    assert page.fmt(row("eps_diluted"), 2.7) == "2.70"
    assert page.fmt(row("net_income"), -5.0) == "(5)"
    assert page.fmt(row("capex"), None) == "–"


def test_chart_modes_and_one_axis_rule():
    st = S.build(agent_facts())
    fig, notes = page.chart(st, ["revenue", "net_income", "gross_margin"], "absolute", "annual")
    assert [t.name for t in fig.data] == ["Revenue", "Net income"]  # margin (%) kept off a $ axis
    assert notes and "One axis" in notes[0]
    assert fig.layout.yaxis.title.text == "$ millions"
    fig, _ = page.chart(st, ["revenue"], "yoy", "annual", "bar", ["values"])
    assert fig.data[0].type == "bar" and fig.layout.yaxis.title.text == "%"
    assert not fig.layout.showlegend  # one series: no legend box
    fig, notes = page.chart(st, ["capex"], "absolute", "annual", options=["log"])
    assert fig.layout.yaxis.type == "linear" and any("log scale" in n for n in notes)  # negatives


def test_colours_follow_the_line_item():
    assert page.color_of("net_income", ["revenue", "net_income"]) == page.color_of(
        "net_income", ["net_income"]
    )


def test_tables_and_summary_render():
    st = S.build(agent_facts())
    text = json.dumps(page.statement_table(st["income"]), cls=PlotlyJSONEncoder)
    assert "https://www.sec.gov/Archives/x/" in text and "erw-derived" in text and "FY2026" in text
    empty = S.Statement("x", "Balance sheet", [], [])
    assert "No balance sheet data yet" in json.dumps(page.statement_table(empty), cls=PlotlyJSONEncoder)
    summary = json.dumps(page.summary_table(st, ["revenue", "gross_margin"], "annual"), cls=PlotlyJSONEncoder)
    assert "54.9%" in summary and "bps" in summary  # revenue CAGR; margin change in basis points


def test_app_wires_stage3(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    app = create_app()
    text = json.dumps(app.layout().to_plotly_json(), default=str)
    assert "st3-tbl-income" in text and "st3-graph" in text
    outputs = " ".join(app.callback_map)
    assert "st3-graph.figure" in outputs and "st3-tbl-balance.children" in outputs
    _factory.cache_clear()


def test_item_selection_survives_a_run_switch():
    opts = page.item_options(S.build(agent_facts()))
    assert page.keep_items([], opts) == ["revenue", "gross_profit", "operating_income", "net_income", "fcf"]
    assert page.keep_items(["cash", "rd"], opts) == ["cash"]  # rd not in this run
    assert page.keep_items(["revenue"], []) == []
