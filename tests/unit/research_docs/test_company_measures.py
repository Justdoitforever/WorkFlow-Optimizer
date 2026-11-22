"""The company's own measure set: what "the company reports it" means (made-up companies only)."""

from __future__ import annotations

from erw.ingest import company_identity as ci
from erw.services import company_measures as cm
from erw.services import research_docs as docs
from erw.services.company_context import identity_from_payloads


def fact(item: str, label: str, period: str = "FY2025", statement: str = "", unit: str = "USD") -> dict:
    return {"line_item": item, "line_label": label, "period": period, "statement": statement, "unit": unit}


FACTS = [
    # the company's XBRL segments: two businesses, a total, and a segment's profit line
    fact("co.segments.segment.revenues.acme.storesmember", "Stores", statement="segments"),
    fact("co.segments.segment.revenues.acme.cloudservicesmember", "Cloud Services", statement="segments"),
    fact("co.segments.segment.revenues.acme.totalmember", "Total", statement="segments"),
    fact("co.segments.segment.operatingincomeloss.acme.storesmember", "Stores", statement="segments"),
    fact("co.segments.segment.revenues", "Revenue", statement="segments"),  # a heading
    # its own statements: a company-specific concept, a standard one, and a standard line
    fact("co.income.acme.vehicledeliveries", "Vehicle deliveries", statement="income", unit="count"),
    fact("co.balance.us-gaap.accountsreceivablenetcurrent", "Accounts receivable", statement="balance"),
    fact("revenue", "Revenue", statement="income"),
    # a KPI line the analyst accepted from an upload
    fact("doc.segments.net_interest_margin", "Net interest margin", statement="segments", unit="pure"),
]


def test_measures_from_the_companys_filings():
    got = cm.from_facts(FACTS)
    assert set(got) == {
        "seg.store",  # named like the document reader names segments
        "seg.cloud_service",
        "kpi.vehicle_deliveries",
        "fin.accounts_receivable",
        "kpi.net_interest_margin",
    }
    assert got["seg.store"].segment == "Stores"
    assert [s.source for s in got["seg.store"].sightings] == ["filing_segment"]  # not its profit line
    assert got["kpi.vehicle_deliveries"].sightings[0].source == "filing_extension"
    assert got["fin.accounts_receivable"].sightings[0].source == "filing_line"
    assert got["kpi.net_interest_margin"].sightings[0].source == "stage3"
    assert all(m.status == "reported" for m in cm.build(FACTS))


def _doc(doc_type: str, name: str, *statements: tuple[str, str, str]) -> dict:
    return {
        "doc_id": name,
        "filename": name,
        "doc_type": doc_type,
        "statements": [
            {
                "kind": "reported",
                "metric": m,
                "label": lab,
                "period": p,
                "unit": "pct",
                "page": 2,
                "quote": lab,
            }
            for m, lab, p in statements
        ],
    }


def test_measures_the_company_states_and_when_they_count():
    recs = [
        _doc(
            "earnings_call",
            "q3 call",
            (
                "kpi.comparable_sales_growth",
                "Comparable sales",
                "Q3 FY2026",
            ),  # a known measure: once is enough
            ("kpi.widget_attach_rate", "Widget attach rate", "Q3 FY2026"),  # unknown: one remark
            ("kpi.pallet_turns", "Pallet turns", "Q3 FY2026"),
            ("revenue", "Revenue", "Q3 FY2026"),  # a standard line is not part of the list
        ),
        _doc("earnings_call", "q2 call", ("kpi.pallet_turns", "Pallet turns", "Q2 FY2026")),
        # a broker's table is never the company's word
        _doc("broker_report", "xyz note", ("kpi.arr", "ARR", "FY2026")),
    ]
    got = {m.key: m for m in cm.build([], recs)}
    assert set(got) == {"kpi.comparable_sales", "kpi.widget_attach_rate", "kpi.pallet_turns"}
    assert got["kpi.comparable_sales"].status == "reported"
    assert got["kpi.widget_attach_rate"].status == "mentioned"
    assert got["kpi.pallet_turns"].status == "reported"  # stated in two calls
    assert got["kpi.pallet_turns"].why() == "earnings call (2 periods)"
    assert cm.reported_keys(list(got.values())) == {"kpi.comparable_sales", "kpi.pallet_turns"}


BROKER_NOTE = "\n".join(
    [
        "XYZ Securities Equity Research",
        "Acme Corp (ACME)  12 September 2026",
        "Rating: Buy",
        "PT $80.",
        "",
        "Key Metrics (FYE Dec)  $ in millions",
        "                         FY25A     FY26E     FY27E",
        "Revenue                  1,000     1,100     1,210",
        "Net interest margin       3.0%      3.1%      3.2%",
        "Comparable sales growth   3.0%      3.5%      4.0%",
        "",
        "Analyst Certification",
    ]
)


def test_document_filter_uses_the_measure_set(tmp_path, monkeypatch):
    """Industry unknown: a bank or retail measure only a broker prints is left out, unless the company's
    own filings give it. The measure set decides, not the industry code."""
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    docs.add_document("r", "xyz.txt", BROKER_NOTE.encode(), company="Acme Corp", ticker="ACME")

    def kept(reported: set[str]) -> set[str]:
        lines = docs.forecast_lines("r", industry="", reported=reported)
        return {line["metric"] for line in lines if line["metric"].startswith("kpi.")}

    assert kept(set()) == set()
    filed = cm.reported_keys(
        cm.build([fact("doc.segments.nim", "Net interest margin", statement="segments")])
    )
    assert kept(filed) == {"kpi.net_interest_margin"}
    why = {m["metric"]: m["reason"] for m in docs.excluded_measures("r", "", reported=filed)}
    assert "kpi.net_interest_margin" not in why and "Retail" in why["kpi.comparable_sales"]

    # the company's own call states comparable sales: now it applies, with where it was seen
    call = (
        "Acme Corp Q3 2026 Earnings Call\nCompany Participants\nOperator: Welcome.\n"
        "Comparable sales grew 4.2% in the quarter. Acme Corp is pleased."
    )
    docs.add_document("r", "call.txt", call.encode(), company="Acme Corp", ticker="ACME")
    assert "kpi.comparable_sales_growth" in kept(set())
    rel = docs.relevance("r", "", reported=set())
    assert rel["kpi.comparable_sales"].reason == "the company reports it: earnings call (1 period)"
    listed = {m["key"]: m["status"] for m in docs.company_measures("r", base=tmp_path)}
    assert listed == {"kpi.comparable_sales": "reported"}


def test_identity_carries_the_measures():
    parts = {
        "run": {"title": "Acme Corp", "ticker": "ACME"},
        "history": {"facts": FACTS},
    }
    ident = identity_from_payloads(parts, sec=False)
    assert "kpi.vehicle_deliveries" in ident.measures and "seg.store" in ident.measures
    assert ident.members[:2] == ("Stores", "Cloud Services")  # naming is still driven by members
    again = ci.CompanyIdentity.from_dict(ident.to_dict())
    assert again.measures == ident.measures
    assert ident.with_members(["Stores"]).measures == ident.measures
    assert ci.merge(ident, ci.from_names("Acme Corp", "ACME")).measures == ident.measures


def test_a_reported_measure_brings_its_family(tmp_path, monkeypatch):
    """The company files "Vehicle deliveries"; a broker's "Deliveries" row is the same family."""
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    note = BROKER_NOTE.replace(
        "Net interest margin       3.0%      3.1%      3.2%",
        "Deliveries                 400       450       500",
    )
    docs.add_document("r", "xyz.txt", note.encode(), company="Acme Corp", ticker="ACME")
    filed = cm.reported_keys(cm.build(FACTS))
    assert docs.relevance("r", "", reported=set())["kpi.deliveries"].applies is False
    d = docs.relevance("r", "", reported=filed)["kpi.deliveries"]
    assert d.applies and "the company reports it" in d.reason


def test_the_filter_takes_every_segments_module(tmp_path, monkeypatch):
    """A retailer with a bank segment: both a retail and a bank measure in a broker's table apply."""
    from erw.ingest import kpi_vocab as kv

    business = {
        "industry_pack_id": "retail",
        "industry_fit": {
            "modules": [
                {"segment": "Retail Stores", "module_id": "retail", "revenue_share": 0.4},
                {"segment": "Consumer Banking", "module_id": "banks", "revenue_share": 0.6},
                {"segment": "Other", "module_id": "", "revenue_share": 0.0},
            ]
        },
    }
    industry = kv.industry_of(business)
    assert industry == "banks+retail"  # largest segment first
    assert kv.industry_of({"industry_pack_id": "retail"}) == "retail"  # no fit accepted: as before
    assert kv.applies("kpi.net_interest_margin", industry, brokers=1).reason == "a Banks measure"
    assert kv.applies("kpi.comparable_sales", industry, brokers=1).applies
    no = kv.applies("kpi.arr", industry, brokers=1)
    assert not no.applies and "the company is in Banks and Retail" in no.reason

    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    docs.add_document("r", "xyz.txt", BROKER_NOTE.encode(), company="Acme Corp", ticker="ACME")
    kept = {ln["metric"] for ln in docs.forecast_lines("r", industry=industry, reported=set())}
    assert {"kpi.net_interest_margin", "kpi.comparable_sales_growth"} <= kept
    only_retail = {ln["metric"] for ln in docs.forecast_lines("r", industry="retail", reported=set())}
    assert "kpi.net_interest_margin" not in only_retail
