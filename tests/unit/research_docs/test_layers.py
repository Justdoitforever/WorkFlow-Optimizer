# ruff: noqa: E501
"""Recognising what applies, most specific first: the company's filing lines, its industry template (by
SIC code), then the generic reader with a list of unmatched rows."""

from __future__ import annotations

from erw.ingest import company_identity as ci
from erw.ingest import kpi_templates as kt
from erw.ingest import kpi_vocab as kv
from erw.ingest import line_match as lm
from erw.ingest import research_extract as rx
from erw.ingest.pdf_pages import read_text


def test_template_by_sic():
    assert kt.template_for_sic("6021").id == "banks"
    assert kt.template_for_sic("5331").id == "retail"
    assert kt.template_for_sic("7372").id == "software_saas"
    assert kt.template_for_sic("3674").id == "semis_accelerated_compute"
    assert kt.template_for_sic("2911").id == "oil_gas_ep"
    assert kt.template_for_sic("6798").id == "reits"
    assert kt.template_for_sic("6331").id == "insurance"
    assert kt.template_for_sic("2834") is None  # no template: generic reader
    for t in kt.templates():  # the data file is well formed
        for m in t.measures:
            assert m.unit in kt.UNITS and m.kind in kt.KINDS and m.wordings, (t.id, m.key)
            assert m.key.startswith(("kpi.", "fin.", "seg."))


def test_insurer_industry_and_fit():
    assert (
        kv.industry_of({"business_map": {"industry_sic": "6331 Fire, Marine & Casualty Insurance"}})
        == "insurance"
    )
    assert kv.applies("kpi.combined_ratio", "insurance").applies
    assert not kv.applies("kpi.combined_ratio", "software_saas").applies
    assert not kv.applies("kpi.paid_members", "banks").applies  # a retail measure for a bank


def ident(
    sic: str, name: str = "Example Co", ticker: str = "EXCO", members: tuple[str, ...] = ()
) -> ci.CompanyIdentity:
    return ci.CompanyIdentity(name=name, ticker=ticker, sic=sic, members=members)


def test_template_wordings_and_units():
    with rx.using(ident("5331")):
        assert rx.metric_of("Paid members (mn)")[0] == "kpi.paid_members"
        assert rx.metric_of("Warehouses")[0] == "kpi.store_count"
        assert rx.metric_of("Membership fees")[0] == "kpi.membership_fee_income"
    with rx.using(ident("6331")):
        assert rx.metric_of("Combined ratio")[0] == "kpi.combined_ratio"
        assert rx.metric_of("Net premiums written")[0] == "kpi.premiums_written"
    with rx.using(ident("6798")):
        assert rx.metric_of("AFFO/share")[0] in ("kpi.ffo_per_share", "kpi.affo")
        assert rx.metric_of("Same-store NOI growth")[0] == "kpi.same_property_noi_growth"
    # the same words mean nothing special to a company in another industry
    with rx.using(ident("7372")):
        assert rx.metric_of("Warehouses")[0] != "kpi.store_count"


def test_generic_reader_lists_unmatched_rows():
    text = "\n".join(
        [
            "Example Securities Equity Research",
            "Example Co (EXCO)  12 September 2026",
            "Rating: Buy. PT $50.",
            "Key metrics ($m)          FY25A    FY26E    FY27E",
            "Revenue                  1,000    1,100    1,210",
            "Widget utilisation (%)    81.0     83.0     84.0",
            "Gizmo units shipped (#)    450      500      560",
            "Share price               40.0     40.0     40.0",
            "Source: Example Securities",
        ]
    )
    ex = rx.extract(read_text(text).pages, "n.txt", identity=ident("2834"))  # pharma: no template
    got = {(v.metric, v.period): (v.value, v.unit, v.layer) for v in ex.values}
    assert got[("revenue", "FY2026")] == (1100, "usd_m", "standard")
    util = next(v for v in ex.values if v.label.startswith("Widget utilisation") and v.period == "FY2026")
    assert (util.unit, util.value) == ("pct", 0.83)
    units = next(v for v in ex.values if v.label.startswith("Gizmo units") and v.period == "FY2026")
    assert (units.unit, units.value, units.layer) == ("count", 500, "generic")
    assert [u["label"] for u in ex.unmatched] == ["Share price"]
    assert "market data" in ex.unmatched[0]["reason"]
    assert any("not used as lines" in n and "Share price" in n for n in ex.notes)


def test_breakdown_adds_up_or_says_its_share():
    text = "\n".join(
        [
            "Example Securities Equity Research",
            "Example Co (EXCO)  12 September 2026",
            "Rating: Buy. PT $50.",
            "Revenue by segment ($m)   FY25A    FY26E",
            "Alpha                      600      660",
            "Beta                       400      380",
            "Revenue                  1,000    1,100",
            "Source: Example Securities",
        ]
    )
    ex = rx.extract(read_text(text).pages, "n.txt", identity=ident("2834"))
    by = {c["period"]: c for c in ex.checks}
    assert by["FY2025"]["status"] == "adds_up"
    assert by["FY2026"]["status"] == "partial" and by["FY2026"]["share"] == round(1040 / 1100, 4)
    assert any("cover 95% of the total" in n for n in ex.notes)


def test_filing_lines_match_by_label_and_by_figures():
    facts = [
        {
            "line_item": "revenue",
            "period": "FY 2024-01-01..2024-12-31",
            "value": 1000,
            "unit": "USD",
            "scale": 1000000,
        },
        {
            "line_item": "co.segments.segment.revenues.alpha",
            "line_label": "Alpha: Revenue",
            "statement": "segments",
            "period": "FY 2024-01-01..2024-12-31",
            "value": 600,
            "unit": "USD",
            "scale": 1000000,
        },
        {
            "line_item": "co.income.othergains",
            "line_label": "Gains on sale of widgets",
            "statement": "income",
            "period": "FY 2024-01-01..2024-12-31",
            "value": 37,
            "unit": "USD",
            "scale": 1000000,
        },
    ]
    lines = lm.filing_lines(facts)
    assert {ln.key for ln in lines} >= {"revenue", "co.segments.segment.revenues.alpha"}
    values = [
        {
            "metric": "revenue",
            "label": "Revenue",
            "period": "FY2024",
            "role": "actual",
            "value": 1000.0,
            "unit": "usd_m",
        },
        {
            "metric": "seg.alpha",
            "label": "Example Co Alpha",
            "period": "FY2024",
            "role": "actual",
            "value": 610.0,
            "unit": "usd_m",
        },
        {
            "metric": "fin.disposal_gains",
            "label": "Disposal gains",
            "period": "FY2024",
            "role": "actual",
            "value": 37.0,
            "unit": "usd_m",
        },
        {
            "metric": "fin.other",
            "label": "Other items",
            "period": "FY2024",
            "role": "actual",
            "value": 99.0,
            "unit": "usd_m",
        },
    ]
    with rx.using(ident("2834")):
        got = {m.metric: m for m in lm.match(values, lines)}
    assert got["revenue"].how == "standard" and got["revenue"].reconciles is True
    assert got["seg.alpha"].how == "label" and got["seg.alpha"].reconciles is False  # 610 vs 600 filed
    assert got["seg.alpha"].compared["FY2024"]["filing"] == 600
    assert (
        got["fin.disposal_gains"].how == "figures"
        and got["fin.disposal_gains"].line_key == "co.income.othergains"
    )
    assert "fin.other" not in got
