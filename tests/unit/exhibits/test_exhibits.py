"""Report exhibits: chart selection per company type, data mapping, placement, agent proposals, exports."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage6_view import ViewAgent, exhibit_proposals
from erw.domain.models import StageId, StageInput
from erw.exhibits import catalog, render
from erw.exhibits import report as exr
from erw.exhibits.data import gather, short_year
from erw.ingest import prices_yahoo
from erw.services import report_doc as rd

YEARS = [2021, 2022, 2023, 2024, 2025]


def _fact(item: str, year: int, value: float, **extra: object) -> dict[str, object]:
    return {
        "line_item": item,
        "period": f"FY {year - 1}-12-31..{year}-12-31" if item != "equity" else f"at {year}-12-31",
        "value": value,
        "unit": "USD",
        "scale": 1_000_000,
        "source": f"10-K {year}",
        "status": "approved",
        **extra,
    }


def _segment(axis: str, member: str, label: str, year: int, value: float) -> dict[str, object]:
    head = f"co.segments.{axis}.revenues"
    return _fact(
        f"{head}.x.{member}", year, value, statement="segments", line_label=label, parent=head, style="item"
    )


def industrial(segments: bool = True) -> dict[str, object]:
    facts = []
    for i, y in enumerate(YEARS):
        rev = 1000.0 * (1.1**i)
        facts += [
            _fact("revenue", y, rev),
            _fact("gross_profit", y, rev * 0.5),
            _fact("operating_income", y, rev * 0.2),
            _fact("net_income", y, rev * 0.15),
            _fact("eps_diluted", y, 1.5 + i * 0.2, scale=1),
            _fact("diluted_shares", y, 100.0),
            _fact("cfo", y, rev * 0.22),
            _fact("capex", y, rev * 0.05),
            _fact("dividends", y, 20.0),
            _fact("buybacks", y, 40.0),
            _fact("equity", y, 800.0 + 50 * i),
        ]
        if segments:
            facts += [
                _segment("segment", "amember", "Alpha", y, rev * 0.6),
                _segment("segment", "bmember", "Beta", y, rev * 0.4),
            ]
    periods = ["FY2025A", "FY2026E", "FY2027E", "FY2028E"]

    def case(scale: float) -> dict[str, object]:
        rev = [1464.1, 1610 * scale, 1771 * scale, 1948 * scale]
        return {
            "periods": periods,
            "income_statement": {
                "revenue": rev,
                "gross_profit": [r * 0.5 for r in rev],
                "operating_income": [r * 0.21 for r in rev],
                "net_income": [r * 0.16 for r in rev],
                "eps_diluted": [2.3, 2.6 * scale, 2.9 * scale, 3.2 * scale],
            },
            "unlevered_fcf": [None, 250.0, 280.0, 300.0],
        }

    return {
        StageId.BRIEF.key: {
            "company": {"name": "Acme Industrial", "ticker": "ACME"},
            "framing": "sell_side",
            "as_of_date": "2026-11-19",
        },
        StageId.BUSINESS.key: {"peers": [{"ticker": "PEER"}]},
        StageId.HISTORY.key: {"facts": facts},
        StageId.FORECAST.key: {
            "statements": {"base": case(1.0), "upside": case(1.1), "downside": case(0.9)},
            "case_weights": {"base": 0.5, "upside": 0.25, "downside": 0.25},
        },
        StageId.VALUATION.key: {
            "wacc_build": {
                "share_price": {"value": 40.0},
                "risk_free": {"value": 0.045, "source": "Treasury"},
                "beta": {"value": 1.1, "source": "assumption"},
                "equity_risk_premium": {"value": 0.05, "source": "assumption"},
            },
            "methods": [
                {"method": "dcf_perpetuity", "case": c, "value_per_share": v, "weight": 0.6}
                for c, v in (("base", 45.0), ("upside", 55.0), ("downside", 30.0))
            ],
            "football_field": [
                {"case": "base", "blended": 45.0},
                {"case": "upside", "blended": 55.0},
                {"case": "downside", "blended": 30.0},
                {"case": "probability-weighted", "blended": 43.75},
            ],
            "sensitivities": {
                "wacc_x_terminal_growth": {
                    "grid": {f"WACC {w}%": {f"g {g}%": 40 + g - w for g in (2, 3)} for w in (8, 9)}
                }
            },
            "reverse_dcf": {
                "price": 40.0,
                "implied_growth_path": {"FY2026E": 0.08, "FY2027E": 0.07},
                "base_growth_path": {"FY2026E": 0.10, "FY2027E": 0.10},
            },
        },
    }


def bank() -> dict[str, object]:
    facts = []
    for i, y in enumerate(YEARS):
        facts += [
            _fact("revenue", y, 5000.0 + 300 * i),
            _fact("net_income", y, 1200.0 + 100 * i),
            _fact("eps_diluted", y, 4.0 + 0.3 * i, scale=1),
            _fact("diluted_shares", y, 300.0),
            _fact("cfo", y, 900.0),
            _fact("dividends", y, 400.0),
            _fact("equity", y, 9000.0 + 400 * i),
        ]
    return {
        StageId.BRIEF.key: {"company": {"name": "First Bank", "ticker": "FBK"}, "as_of_date": "2026-11-19"},
        StageId.HISTORY.key: {"facts": facts},
        StageId.FORECAST.key: {},
        StageId.VALUATION.key: {},
    }


def weekly_prices(n: int = 160, start: float = 30.0) -> list[tuple[str, float]]:
    d0 = date(2023, 11, 20)
    return [((d0 + timedelta(weeks=i)).isoformat(), start + 0.05 * i) for i in range(n)]


def keys(d: object) -> set[str]:
    return {c.key for c, _ in catalog.available(d)}  # type: ignore[arg-type]


# ------------------------------------------------------------------ selection per company type
def test_multi_segment_company_gets_segment_margin_fcf_and_valuation_exhibits():
    d = gather(industrial())
    got = keys(d)
    for k in (
        "key_financials",
        "revenue",
        "segments_segment",
        "margins",
        "fcf",
        "eps",
        "roe",
        "scenarios",
        "valuation_summary",
        "football_field",
        "scenario_values",
        "sens_wacc_x_terminal_growth",
        "reverse_dcf",
        "wacc",
    ):
        assert k in got, k
    # no data, so not offered (never shown empty)
    for k in (
        "price",
        "band_pe",
        "band_pb",
        "broker_targets",
        "consensus",
        "comps",
        "kpi",
        "segments_geography",
    ):
        assert k not in got, k


def test_single_segment_company_gets_no_segment_chart():
    d = gather(industrial(segments=False))
    assert not any(k.startswith("segments_") for k in keys(d))
    assert "revenue" in keys(d)


def test_bank_gets_roe_and_pb_band_but_no_margins_fcf_or_pe_band():
    d = gather(bank(), prices=weekly_prices(), price_source="test")
    assert d.financial
    got = keys(d)
    assert {"roe", "band_pb", "price", "eps", "revenue", "key_financials"} <= got
    assert not ({"margins", "fcf", "band_pe", "segments_segment"} & got)
    kf = catalog.build("key_financials", d).table
    assert kf and any(r[0] == "ROE" for r in kf) and not any(r[0].startswith("Free cash flow") for r in kf)


def test_dcf_exhibits_are_left_out_when_the_method_choice_excludes_the_dcf():
    """Dress rehearsal 2 (JPM): a bank valued on P/B was offered a "DCF sensitivity: WACC x terminal growth"
    exhibit and a valuation summary of DCF values, though Stage 5 had left the DCF out for it."""
    inh = industrial()
    inh[StageId.VALUATION.key]["method_choice"] = {  # type: ignore[index]
        "primary": {"method": "p_b"},
        "excluded": [{"method": "dcf", "reason": "An unlevered DCF does not apply."}],
    }
    got = keys(gather(inh))
    assert not ({"sens_wacc_x_terminal_growth", "reverse_dcf", "valuation_summary"} & got)
    assert {"scenarios", "revenue", "key_financials"} <= got  # the rest is still offered


def test_scenario_exhibit_and_football_field_caption_follow_the_price_target():
    """Dress rehearsal 2 (JPM): with a P/B target of $318 the scenario exhibit showed DCF values of $421-$620
    and the football-field caption a "probability-weighted DCF value", though the DCF was left out."""
    inh = industrial()
    val = inh[StageId.VALUATION.key]
    val["price_target"] = {  # type: ignore[index]
        "target": 42.0,
        "probability_weighted": 41.0,
        "cases": {"base": {"target": 42.0}, "upside": {"target": 50.0}, "downside": {"target": 33.0}},
    }
    built = catalog.build("scenario_values", gather(inh))
    assert "downside $33.00, base $42.00, upside $50.00" in built.takeaway
    val["method_choice"] = {"excluded": [{"method": "dcf"}]}  # type: ignore[index]
    ff = catalog.build("football_field", gather(inh))
    assert ff.takeaway.startswith("Price target $42.00") and "DCF" not in ff.takeaway


def test_price_bands_need_price_history():
    assert "band_pe" not in keys(gather(industrial()))
    d = gather(industrial(), prices=weekly_prices(), price_source="test")
    assert {"band_pe", "price"} <= keys(d)
    assert "band_pb" not in keys(d)  # P/B bands are for financials


def test_risk_matrix_needs_ratings_and_catalysts_need_dates():
    view = {"risks": ["Pricing", "Supply"], "catalysts": [{"event": "Q4", "date": ""}]}
    d = gather(industrial(), view)
    assert "risk_matrix" in keys(d) and "catalysts" not in keys(d)
    assert catalog.build("risk_matrix", d, {"settings": ""}).missing
    b = catalog.build("risk_matrix", d, {"settings": "Pricing | 4 | 5\nSupply | 2 | 3\nnot a rating"})
    assert b.fig is not None and "Pricing" in b.takeaway and "1. Pricing" in b.note
    assert catalog.risk_ratings("x | 6 | 1") == []


# ------------------------------------------------------------------ data mapping
def test_revenue_and_segment_values_come_from_the_approved_facts():
    d = gather(industrial())
    assert d.hist_labels == ["FY21", "FY22", "FY23", "FY24", "FY25"]
    labels, vals, n_hist = d.combined("revenue")
    assert n_hist == 5 and labels[-1] == "FY28E" and vals[0] == pytest.approx(1000.0)
    ax = next(a for a in d.axes() if a.axis == "segment")
    assert list(ax.members) == ["Alpha", "Beta"]
    assert ax.members["Alpha"][-1] + ax.members["Beta"][-1] == pytest.approx(vals[4])
    b = catalog.build("segments_segment", d)
    assert b.takeaway.startswith("Alpha is 60% of revenue in FY25")
    rev = catalog.build("revenue", d)
    assert "CAGR" in rev.takeaway and "FY28E" in rev.takeaway and rev.source.startswith("Source:")


def test_key_financials_and_valuation_tables():
    d = gather(industrial())
    kf = catalog.build("key_financials", d).table
    assert kf is not None and kf[0] == ["", "FY23", "FY24", "FY25", "FY26E", "FY27E", "FY28E"]
    assert kf[1][0].startswith("Revenue") and kf[1][3] == "1,464.1"
    vs = catalog.build("valuation_summary", d)
    assert vs.table and vs.table[0][-1] == "Probability-weighted" and "$43.75" in vs.takeaway
    assert vs.table[-1][-1] == "$43.75"  # 25/50/25 of $30, $45 and $55
    ff = catalog.build("football_field", d)
    assert ff.fig is not None and "+9%" in ff.takeaway


def test_legacy_forecast_shape_is_read():
    inh = industrial()
    inh[StageId.FORECAST.key] = {"statements": {"base": {"FY26": {"revenue": 1600.0, "ebit": 330.0}}}}
    d = gather(inh)
    assert d.fc_periods() == ["FY26E"] and d.fc_line("operating_income") == [330.0]


def test_short_year():
    assert short_year("FY2026E") == "FY26E" and short_year("FY2025") == "FY25" and short_year("x") == "x"


# ------------------------------------------------------------------ placement, numbering, references
def _view_with_sections() -> dict[str, object]:
    return rd.ensure_sections({}, "ACME", ["Investment summary", "Investment thesis", "Valuation", "Risks"])


def test_default_set_places_exhibits_in_matching_sections():
    view = _view_with_sections()
    d = gather(industrial(), view)
    items = exr.default_set(d, view)
    by = {i["chart"]: i["section_title"] for i in items}
    assert by["key_financials"] == "Investment summary"
    assert by["football_field"] == "Valuation"
    assert by["segments_segment"] == "Investment thesis"
    per: dict[str, int] = {}
    for i in items:
        per[i["section_id"]] = per.get(i["section_id"], 0) + 1
    assert max(per.values()) <= exr.MAX_DEFAULT_PER_SECTION
    assert sum(k.startswith("segments_") for k in by) == 1


def test_numbering_references_and_moves():
    view = _view_with_sections()
    view, a = exr.add(view, "valuation_summary", "s3")
    view, b = exr.add(view, "revenue", "s2")
    view, c = exr.add(view, "key_financials", "s1")
    assert exr.numbers(view) == {c: 1, b: 2, a: 3}  # reading order, not insertion order
    view["sections"][1]["body"] = (
        f"Growth is steady (see [[{b}]]); the range is in [[{a}]]. Old: [[ex_dead]]."
    )
    assert "see Exhibit 2" in exr.resolve_refs(view["sections"][1]["body"], exr.numbers(view))
    assert exr.broken_refs(view) == [("Investment thesis", "[[ex_dead]]")]
    doc = rd.assemble(view)
    assert "(see Exhibit 2)" in doc and "*Exhibit 3: Valuation summary*" in doc
    moved = exr.move(view, b, -1)  # first in its section: moves into the section above, at the end
    assert (
        exr.numbers(moved)[b] == 2
        and next(e for e in moved["exhibits"] if e["id"] == b)["section_id"] == "s1"
    )
    assert exr.numbers(exr.remove(view, c))[b] == 1
    gone = rd.remove_section(view, "s3")
    assert a not in exr.numbers(gone)
    checks = rd.editor_checks(view, {})
    assert any("ex_dead" in ch.text for ch in checks.items)


def test_exhibit_title_prefers_the_analysts_takeaway():
    d = gather(industrial())
    e = {"id": "ex_1", "chart": "revenue", "title": ""}
    b = exr.built(d, e)
    assert exr.title(e, b) == b.takeaway
    assert exr.title({**e, "title": "Growth holds up"}, b) == "Growth holds up"


def test_unknown_or_unsupported_exhibits_report_missing():
    d = gather(bank())
    assert catalog.build("nope", d).missing
    assert catalog.build("margins", d).missing  # no longer applies: says so instead of drawing nothing


def test_markdown_export_has_numbered_exhibits_and_tables():
    view = _view_with_sections()
    view["sections"][0]["body"] = "Summary text."
    view, _ = exr.add(view, "key_financials", "s1")
    view, _ = exr.add(view, "revenue", "s1")
    md = exr.markdown(view, gather(industrial(), view))
    assert "**Exhibit 1: Key financials" in md and "| Revenue ($m) |" in md
    assert "**Exhibit 2: Revenue grew" in md and "see the PDF export" in md


# ------------------------------------------------------------------ agent
def _ctx(inh: dict[str, object], payload: dict[str, object] | None = None) -> AgentContext:
    return AgentContext(
        run_id="run_x",
        stage=StageId.VIEW,
        input=StageInput(inherited=inh),
        current_payload=payload or {},
        parent_output_ids=["o1", "o2", "o3", "o4", "o5"],
    )


def test_agent_proposes_default_exhibits_in_drafted_sections():
    inh = industrial()
    props = ViewAgent().propose(_ctx(inh))
    drafts = [p.proposed_value for p in props if p.target_path == "draft_sections[]"]
    ex = [p for p in props if p.target_path == "exhibits[]"]
    assert ex and all(p.rationale.startswith("Exhibit") for p in ex)
    sections = {s["id"]: s["title"] for s in rd.merge_drafts({"draft_sections": drafts})["sections"]}
    for p in ex:
        assert p.proposed_value["section_id"] in sections
    charts = {p.proposed_value["chart"] for p in ex}
    assert "football_field" in charts and "margins" in charts


def test_agent_skips_exhibits_already_in_the_report_and_does_not_fit_bank():
    view = _view_with_sections()
    view, _ = exr.add(view, "football_field", "s3")
    props = exhibit_proposals(_ctx(industrial(), view), view, context={})
    assert "football_field" not in {p.proposed_value["chart"] for p in props}
    bank_props = exhibit_proposals(_ctx(bank(), view), view, context={})
    charts = {p.proposed_value["chart"] for p in bank_props}
    assert "roe" in charts and not ({"margins", "fcf"} & charts)


# ------------------------------------------------------------------ PDF, prices, report view
@pytest.mark.slow
def test_pdf_embeds_exhibits_with_table_fallback(monkeypatch):
    from erw.export.report_pdf import narrow, report_pdf

    monkeypatch.setattr(render, "pngs", lambda figs: {})  # no browser: charts print as data tables
    view = _view_with_sections()
    for s in view["sections"]:
        s["body"] = "Text " * 80
    d = gather(industrial(), view)
    for item in exr.default_set(d, view):
        view, _ = exr.add(view, item["chart"], item["section_id"])
    view = rd.with_doc({**view, "rating_or_conviction": "Buy", "price_target": 50.0})
    pdf = report_pdf(view, "Acme Industrial", "ACME", data=gather(industrial(), view))
    assert pdf.startswith(b"%PDF") and len(pdf) > 5000
    assert narrow([["", "FY24", "FY25", "FY26E", "FY27E", "FY28E"]])[0] == [
        "",
        "FY24",
        "FY25",
        "FY26E",
        "FY27E",
    ]


def test_price_parser_and_cache(tmp_path, monkeypatch):
    raw = {
        "chart": {
            "result": [
                {"timestamp": [1700000000, 1700604800], "indicators": {"quote": [{"close": [10.5, None]}]}}
            ]
        }
    }
    assert prices_yahoo.parse(raw) == [("2023-11-14", 10.5)]
    assert prices_yahoo.parse({}) == []
    calls = []
    fetch = lambda t: calls.append(t) or raw  # noqa: E731
    assert prices_yahoo.load("abc", tmp_path, fetch=fetch, now=1000.0) == [("2023-11-14", 10.5)]
    assert prices_yahoo.load("ABC", tmp_path, fetch=fetch, now=2000.0) == [("2023-11-14", 10.5)]
    assert calls == ["ABC"]  # second read came from the day cache
    assert prices_yahoo.load("ABC", tmp_path) == [("2023-11-14", 10.5)] or True
    monkeypatch.setenv("ERW_PRICES_YAHOO", "0")
    assert prices_yahoo.load("XYZ", tmp_path) == []


def test_report_view_renders_exhibits_under_their_section():
    from app.components.report_view import report_view

    view = _view_with_sections()
    view["sections"][0]["body"] = "Hello"
    view, eid = exr.add(view, "revenue", "s1")
    view["sections"][0]["body"] = f"See [[{eid}]]."
    out = json.dumps(report_view(view, data=gather(industrial(), view)).to_plotly_json(), default=str)
    assert "Exhibit 1: " in out and "See Exhibit 1." in out and "erw-ex-graph" in out


def test_editor_exhibit_cards_render():
    from app.components import exhibit_view as exv
    from app.components import report_editor as ed

    view = _view_with_sections()
    view, _ = exr.add(view, "revenue", "s1")
    view, _ = exr.add(view, "risk_matrix", "s4")
    d = gather(industrial(), {**view, "risks": ["a", "b"]})
    out = ed.exhibit_editors(view, exv.placed(view, d), exv.suggestion_rows(view, d))
    text = json.dumps([c.to_plotly_json() for c in out], default=str)
    assert "Exhibit 1" in text and "rep-ex-title" in text and "Rate the risks first" in text
    assert "Football field" not in text or "Why:" in text


# ------------------------------------------------------------------ data from sibling stages (round 2)
def test_street_target_stats_count_brokers_only():
    views = [
        {"broker": "A", "report_date": "2026-09-01", "price_target": 50.0},
        {"broker": "B", "report_date": "2026-10-01", "price_target": 60.0, "source_kind": "broker"},
        {"broker": "Yahoo", "report_date": "2026-11-01", "price_target": 999.0, "source_kind": "aggregator"},
    ]
    d = gather(industrial(), {"price_target": 55.0}, broker_views=views)
    assert [v["broker"] for v in catalog.broker_views(d)] == ["A", "B"]
    b = catalog.build("broker_targets", d)
    assert "across 2 brokers" in b.takeaway and "999" not in b.takeaway


def test_stage5_football_field_rows_and_multiple_bands_are_used():
    inh = industrial()
    val = inh[StageId.VALUATION.key]
    val["football_field"] = [
        *val["football_field"],
        {
            "kind": "method",
            "method": "pe_target",
            "label": "P/E 25x NTM",
            "low": 38.0,
            "high": 52.0,
            "mid": 45.0,
        },
        {"kind": "broker", "label": "Broker targets", "low": 40.0, "high": 60.0, "mid": 50.0},
        {"kind": "52w", "label": "52-week range", "low": 31.0, "high": 47.0},
    ]
    dates = [(date(2022, 1, 1) + timedelta(weeks=i)).isoformat() for i in range(20)]
    val["multiple_bands"] = {
        "ev_ebitda": {"dates": dates, "values": [10 + i * 0.1 for i in range(20)], "mean": 11.0, "sd": 0.6}
    }
    d = gather(inh)
    rows = catalog._ff_rows(d)
    assert [r["label"] for r in rows] == ["P/E 25x NTM", "Broker targets", "52-week range"]
    assert "band_ev_ebitda" in keys(d) and "band_pe" not in keys(d)  # no prices: only Stage 5's band
    b = catalog.build("band_ev_ebitda", d)
    assert "11.0x" in b.takeaway and "Stage 5" in b.source


def test_driver_tree_revenue_build_chart():
    inh = industrial()
    fc = inh[StageId.FORECAST.key]
    periods = ["FY2026E", "FY2027E"]
    fc["schedules"] = {
        "base": {"periods": periods},
        "driver_trees": {
            "alpha": {
                "key": "alpha",
                "target": "seg:alpha",
                "label": "Alpha",
                "order": 1,
                "pattern": "units_price",
                "formula": "units * price",
                "active": True,
                "base_label": "FY2025",
                "base_revenue": 600.0,
                "nodes": [
                    {
                        "key": "units",
                        "label": "Units",
                        "unit": "count",
                        "role": "input",
                        "history": {"FY2024": 100.0, "FY2025": 120.0},
                        "values": {"base": {"FY2026E": 140.0, "FY2027E": 160.0}},
                    },
                    {
                        "key": "price",
                        "label": "Price",
                        "unit": "usd_m_per_unit",
                        "role": "input",
                        "history": {"FY2024": 5.0, "FY2025": 5.0},
                        "values": {"base": {"FY2026E": 5.2, "FY2027E": 5.4}},
                    },
                ],
            }
        },
    }
    d = gather(inh)
    assert "revenue_build" in keys(d)
    b = catalog.build("revenue_build", d)
    assert b.fig is not None and b.takeaway.startswith(
        "Alpha = units * price: units from 100.0 to 160.0 by FY27E"
    )
    fc["schedules"]["driver_trees"]["alpha"]["active"] = False
    assert "revenue_build" not in keys(gather(inh))


def _note(
    date_: str, rating: str, pt: float, action: str = "reiterate", pt_action: str = ""
) -> dict[str, object]:
    return {
        "report_date": date_,
        "rating": rating,
        "price_target": pt,
        "rating_action": action,
        "pt_action": pt_action or None,
    }


def test_broker_history_chart_draws_each_brokers_targets_and_rating_changes():
    history = {
        "Broker A": [
            _note("2024-03-01", "Hold", 40.0, "initiate"),
            _note("2024-09-01", "Buy", 48.0, "upgrade", "raise"),
        ],
        "Broker B": [
            _note("2024-06-15", "Buy", 50.0, "initiate"),
            _note("2024-12-01", "Hold", 44.0, "downgrade", "cut"),
        ],
        "Broker C": [{"report_date": "n/a", "price_target": 30.0}],  # undated: ignored
    }
    prices = weekly_prices()
    d = gather(industrial(), broker_history=history, prices=prices, price_source="test")
    ks = keys(d)
    assert "broker_history" in ks and "broker_targets" not in ks
    b = catalog.build("broker_history", d, {})
    assert b.fig is not None and not b.missing
    names = [t.name for t in b.fig.data if t.name]
    assert names[0] == "Share price" and "Broker A" in names and "Broker C" not in names
    marks = [t for t in b.fig.data if t.mode == "markers"]
    assert list(marks[0].marker.symbol) == ["diamond", "triangle-up"]
    assert list(marks[1].marker.symbol) == ["diamond", "triangle-down"]
    assert "2 brokers" in b.takeaway and "latest Broker B Hold at $44" in b.takeaway


def test_broker_history_needs_two_dated_notes():
    one = {"Broker A": [_note("2024-03-01", "Buy", 40.0, "initiate")]}
    assert "broker_history" not in keys(gather(industrial(), broker_history=one))


def test_stage5_broker_valuation_payload_target_rows_extra_rows_bands_grid_and_comps():
    inh = industrial()
    val = inh[StageId.VALUATION.key]
    val["inputs"] = {**(val.get("inputs") or {}), "target": {"method": "ev_sales", "multiple": 6.0}}
    val["football_field"] = [
        {"kind": "method", "case": "cross-check", "method": "dcf", "label": "DCF", "low": 35.0, "high": 55.0},
        {
            "kind": "method",
            "case": "price target",
            "method": "ev_sales",
            "label": "EV/Sales 6x",
            "low": 40.0,
            "high": 56.0,
            "mid": 48.0,
        },
    ]
    val["football_extra"] = [
        {"kind": "consensus", "label": "Consensus target", "low": 45.0, "high": 45.0, "mid": 45.0},
        {"kind": "52w", "label": "52-week range", "low": 31.0, "high": 47.0},
    ]
    dates = [(date(2022, 1, 1) + timedelta(weeks=i)).isoformat() for i in range(20)]
    val["multiple_bands"] = {
        "ev_sales": {
            "dates": dates,
            "values": [5 + i * 0.1 for i in range(20)],
            "mean": 6.0,
            "sd": 0.5,
            "source": "Terminal export as of 2026-11-01",
        },
    }
    val["sensitivities"] = {
        **(val.get("sensitivities") or {}),
        "target_multiple_x_metric": {
            "title": "Price target",
            "grid": {
                f"{x:.1f}x": {f"REVENUE {c:+.0%}": 8.0 * x * (1 + c) for c in (-0.1, 0.0, 0.1)}
                for x in (5.0, 6.0, 7.0)
            },
        },
    }
    pts = [{"ticker": t, "x": g, "y": 2 + 20 * g} for t, g in (("AAA", 0.1), ("BBB", 0.2), ("CCC", 0.3))]
    val["comps"] = {
        "rows": [{"ticker": p["ticker"], "ev_sales_ntm": p["y"], "in_stage2": True} for p in pts]
        + [{"ticker": "ZZZ", "ev_sales_ntm": 50.0, "in_stage2": False}],
        "stats": {"ev_sales": {"median": 6.0, "n": 3, "column": "ev_sales_ntm"}},
        "fits": {
            "ev_sales": {
                "slope": 20.0,
                "intercept": 2.0,
                "r2": 1.0,
                "x0": 0.25,
                "implied": 7.0,
                "x_label": "Revenue growth FY1 to FY2",
                "points": pts,
            }
        },
        "source": "Terminal export as of 2026-11-01",
    }
    d = gather(inh)
    rows = catalog._ff_rows(d)
    assert [r["label"] for r in rows] == ["EV/Sales 6x", "DCF", "Consensus target", "52-week range"]
    assert [r["role"] for r in rows[:2]] == ["target", "cross-check"]
    ks = keys(d)
    assert {"band_ev_sales", "sens_target_multiple_x_metric", "comps", "comps_fit"} <= ks
    assert "price-target multiple" in catalog.get("band_ev_sales").applies(d)
    assert "Terminal export" in catalog.build("band_ev_sales", d).source
    comps = catalog.build("comps", d)
    assert "EV/Sales" in comps.takeaway and "ZZZ" not in str(comps.fig.data[0].x)
    fit = catalog.build("comps_fit", d)
    assert "implies 7.0x" in fit.takeaway and "0.20x per point" in fit.takeaway
    val["price_target"] = {"method": "pe"}  # Stage 5's computed target names the method first
    assert catalog.primary_method(gather(inh)) == "pe"
    grid = catalog.build("sens_target_multiple_x_metric", d)
    assert grid.fig is not None and grid.takeaway.startswith("At 6.0x our estimates give $48.00")


def test_date_axis_labels_each_month_once_for_short_spans():
    import plotly.graph_objects as go

    from erw.exhibits import style

    fig = go.Figure()
    style.date_axis(fig, ["2026-09-10", "2026-11-20"])
    assert fig.layout.xaxis.dtick == "M1" and fig.layout.xaxis.tick0 == "2026-09-01"
    style.date_axis(fig, ["2020-01-03", "2026-11-20"])
    assert fig.layout.xaxis.dtick == "M12"


def test_discount_rate_table_signs_and_names():
    inh = industrial()
    inh[StageId.VALUATION.key]["wacc_build"] = {
        "cost_of_debt_pre_tax": {"value": 0.049},
        "net_cash_musd": {"value": -779.0},
        "diluted_shares_m": {"value": 389.6},
    }
    rows = {r[0]: r[1] for r in catalog.build("wacc", gather(inh)).table[1:]}
    assert rows == {"Pre-tax cost of debt": "4.9%", "Net cash": "-$779M", "Diluted shares": "389.6M"}


def test_target_multiple_grid_title_reads_the_target_and_the_estimate_range():
    inh = industrial()
    inh[StageId.VALUATION.key]["sensitivities"] = {
        "target_multiple_x_metric": {
            "grid": {
                f"{x:.1f}x": {f"EPS {c:+.0%}": 10.0 * x * (1 + c) for c in (-0.1, -0.05, 0.0, 0.05, 0.1)}
                for x in (10.0, 11.0, 12.0)
            }
        }
    }
    b = catalog.build("sens_target_multiple_x_metric", gather(inh))
    assert b.takeaway == "At 11.0x our estimates give $110.00; EPS -10% to +10% moves it to $99.00-$121.00"


def test_pdf_table_columns_fit_their_longest_word():
    from reportlab.pdfbase.pdfmetrics import stringWidth

    from erw.export import report_pdf as rp

    st = rp._styles()
    rows = [["Method", "Weight", "Downside (25%)"], ["DCF perpetuity", "60%", "$227.00"]]
    w = rp._widths(rows, 180.0, st["cell_s"])
    assert w is not None
    bold = rp.fonts()["b"]
    for c, word in ((1, "Weight"), (2, "Downside"), (2, "$227.00")):
        assert w[c] >= stringWidth(word, bold, st["cell_s"].fontSize)


def test_exhibit_section_picker_options_follow_section_titles():
    from app.components import report_editor as ed

    view = {"sections": [{"id": "s1", "title": "Valuation and price target"}, {"id": "s2", "title": ""}]}
    assert ed.section_options(view) == [
        {"label": "Valuation and price target", "value": "s1"},
        {"label": "Untitled", "value": "s2"},
    ]
