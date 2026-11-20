"""Stage 3 work area: formatting, chart building, wiring."""

from __future__ import annotations

import json

from plotly.utils import PlotlyJSONEncoder

from app.pages import stage3_history as page
from erw.engine import statements as S
from tests.unit.stage3.test_statements import FY, agent_facts, fact


def fact_row(item: str, status: str):
    return fact(item, FY[2026], 10.0, status=status)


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


def _json(component) -> str:
    return json.dumps(component, cls=PlotlyJSONEncoder)


def test_summary_tiles_and_cell_shading():
    facts = agent_facts() + [fact_row("rd", "proposed"), fact_row("sga", "rejected")]
    payload = {"facts": facts, "flags": [{"title": "CEO left", "severity": "high", "status": "open"}]}
    tiles = _json(page.summary_tiles(payload, S.build(facts), S.build(facts, "quarterly")))
    assert f"{len(facts) - 2} of {len(facts)}" in tiles and "1 awaiting review, 1 rejected" in tiles
    assert "1 high still open" in tiles and "Yes" in tiles and "3 yr" in tiles
    inc = S.build(facts, include_proposed=True)["income"]
    grid = _json(page.statement_table(inc))
    assert "erw-fact-proposed" in grid and "erw-fact-rejected" in grid and "erw-fact-approved" in grid
    assert "Research and development" in grid and "Awaiting review" in grid


def test_flag_cards_extras_and_snapshot():
    payload = {
        "facts": agent_facts(),
        "flags": [
            {"title": "low resolved", "severity": "low", "status": "resolved"},
            {
                "title": "high open",
                "severity": "high",
                "status": "open",
                "source": "10-Q https://www.sec.gov/a/",
            },
        ],
        "adjustments": [{"item": "gain", "amount_musd": 25474}],
        "derived": [{"item": "tie", "ok": True}],
        "ratios": {"gross_margin": {"FY26": 0.711}, "fcf_conversion_fy26": 0.81},
        "trend_notes": ["Revenue up"],
    }
    flags = _json(page.flags_section(payload))
    assert flags.index("high open") < flags.index("low resolved") and "https://www.sec.gov/a/" in flags
    extras = _json(page.extras_section(payload))
    for text in (
        "Trend notes (1)",
        "Adjustments (1)",
        "Derived values and checks (1)",
        "Ratios",
        "Sources (1)",
    ):
        assert text in extras
    assert "71.1%" in extras and "0.81x" in extras
    assert page.flags_section({}) is None and page.extras_section({}) is None
    snap = page.snapshot_charts(S.build(agent_facts()))
    figs = [c.figure for c in snap.children if c is not None]
    assert len(figs) == 2  # revenue and margins: two charts, one axis each
    assert all("yaxis2" not in f.to_plotly_json()["layout"] for f in figs)
    assert figs[0].data[0].y[-1] == 0.24  # $240m shown as $0.24B
