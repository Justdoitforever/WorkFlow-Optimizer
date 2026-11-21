"""The run company's identity: SEC names, short names, tickers and segment members, and the rule that a
line gets the same key with or without the company's name in its label (any company)."""

from __future__ import annotations

import json

import pytest

from erw.ingest import company_identity as ci
from erw.ingest import research_extract as rx
from erw.ingest.pdf_pages import read_text
from erw.services import research_docs as docs

SUBMISSIONS = {
    "NVDA": {"cik": "1045810", "name": "NVIDIA CORP", "tickers": ["NVDA"], "sic": "3674"},
    "ADBE": {
        "cik": "796343",
        "name": "ADOBE INC.",
        "tickers": ["ADBE"],
        "sic": "7372",
        "formerNames": [{"name": "ADOBE SYSTEMS INC", "from": "1993-01-01", "to": "2018-10-09"}],
    },
    "COST": {"cik": "909832", "name": "COSTCO WHOLESALE CORP /NEW", "tickers": ["COST"], "sic": "5331"},
    "JPM": {"cik": "19617", "name": "JPMORGAN CHASE & CO", "tickers": ["JPM"], "sic": "6021"},
    "BAC": {"cik": "70858", "name": "BANK OF AMERICA CORP /DE/", "tickers": ["BAC"], "sic": "6021"},
    "XOM": {"cik": "34088", "name": "EXXON MOBIL CORP", "tickers": ["XOM"], "sic": "2911"},
}
MEMBERS = {
    "NVDA": ("Data Center", "Gaming", "Professional Visualization", "Automotive"),
    "ADBE": ("Digital Media", "Digital Experience", "Publishing and Advertising"),
    "COST": ("United States", "Canada", "Other International"),
    "JPM": ("Consumer & Community Banking", "Commercial & Investment Bank", "Asset & Wealth Management"),
}


def ident(t: str) -> ci.CompanyIdentity:
    return ci.from_submissions(SUBMISSIONS[t], MEMBERS.get(t, ()))


def test_names_from_sec():
    assert ci.clean_name("COSTCO WHOLESALE CORP /NEW") == "COSTCO WHOLESALE"
    assert ci.short_names("JPMORGAN CHASE & CO") == ["JPMORGAN CHASE", "JPMORGAN"]
    assert ci.short_names("BANK OF AMERICA CORP /DE/") == ["BANK OF AMERICA"]  # "Bank" alone is a word
    assert ci.short_names("NVIDIA CORP") == ["NVIDIA"]
    adbe = ident("ADBE")
    assert "ADOBE SYSTEMS" in adbe.names and "ADOBE" in adbe.names
    assert adbe.sic == "7372" and adbe.ticker == "ADBE"
    assert ident("COST").without_names("Costco's comparable sales") == "comparable sales"


def test_ticker_is_case_sensitive():
    cost = ident("COST")
    assert cost.without_names("Cost of sales") == "Cost of sales"
    assert cost.without_names("COST US comparable sales") == "US comparable sales"


def test_mention_pattern():
    jpm = ident("JPM")
    assert jpm.mention_pattern().search("We raise our PT on JPMorgan Chase.")
    assert jpm.mention_pattern().search("JPM: Reiterate Overweight")
    assert not jpm.mention_pattern().search("Citigroup reported")


@pytest.mark.parametrize(
    ("ticker", "with_name", "without"),
    [
        ("ADBE", "Total Adobe ARR", "Total ARR"),
        ("ADBE", "Adobe Systems Digital Media revenue", "Digital Media revenue"),  # a former name
        ("ADBE", "Adobe's subscription revenue", "subscription revenue"),
        ("NVDA", "NVIDIA Data Center revenue", "Data Center revenue"),
        ("NVDA", "NVDA Gaming revenue growth", "Gaming revenue growth"),
        ("COST", "Costco comparable sales", "comparable sales"),
        ("COST", "Costco Wholesale paid members", "paid members"),
        ("JPM", "JPMorgan net interest income", "net interest income"),
        ("JPM", "JPMorgan Chase CET1 ratio", "CET1 ratio"),
        ("BAC", "Bank of America deposits", "deposits"),
        ("XOM", "Exxon Mobil production", "production"),
    ],
)
def test_same_key_with_and_without_the_company_name(ticker, with_name, without):
    with rx.using(ident(ticker)):
        assert rx.metric_of(with_name) == rx.metric_of(without)
        assert rx.metric_of(without)[0]  # and the line is recognised
        assert rx.segment_slug(with_name) == rx.segment_slug(without)


def test_segment_names_ignore_filler_plurals_and_abbreviations():
    with rx.using(ident("ADBE")):
        assert rx.segment_slug("Adobe Digital Media segment revenue") == rx.segment_slug("Digital Media")
    assert rx.segment_slug("Creative & Marketing Pros") == rx.segment_slug(
        "creative and marketing professional"
    )
    assert rx.segment_slug("Total Intl. Segment") == rx.segment_slug("International")


def test_company_members_are_segments():
    with rx.using(ident("NVDA")):
        assert rx.metric_of("Data Center")[0] == "seg.data_center"
        assert rx.metric_of("Data Center revenue growth")[0] == "seg.data_center_growth"
    # without the company's members a bank's "deposits" stays a measure, not a segment
    with rx.using(ident("JPM")):
        assert rx.metric_of("Total deposits")[0] == "fin.deposits"


def test_transcript_strips_the_company_name():
    text = (
        "NVIDIA Q3 FY2026 Earnings Call\nCompany Participants\nOperator: Welcome to the call.\n"
        "Revenue for Data Center was $51.2 billion. "
        "NVIDIA's Gaming revenue was $4.3 billion."
    )
    ex = rx.extract(read_text(text).pages, "call.txt", identity=ident("NVDA"))
    got = {(s.metric, s.value) for s in ex.statements}
    assert ("seg.data_center", 51200) in got
    assert ("seg.gaming", 4300) in got


def test_stored_documents_get_their_segment_keys_renamed(tmp_path, monkeypatch):
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    rec = docs.add_document("r", "n.txt", b"Widget Corp note", company="Widget Corp", ticker="WDGT")
    path = tmp_path / "r" / f"{rec['doc_id']}.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored.pop("extract_version")
    stored["values"] = [
        {"metric": "seg.widget_professionals", "label": "Widget Pros", "role": "own", "period": "FY2026"},
        {"metric": "seg.widget_professionals_growth", "label": "Widget Pros growth", "role": "own"},
    ]
    path.write_text(json.dumps(stored), encoding="utf-8")
    vals = docs.documents("r")[0]["values"]
    assert [v["metric"] for v in vals] == ["seg.professional", "seg.professional_growth"]
    assert json.loads(path.read_text(encoding="utf-8"))["extract_version"] == rx.EXTRACT_VERSION


def test_identity_from_the_run_and_sec():
    from erw.services.company_context import identity_from_payloads

    class FakeSec:
        def submissions(self, cik: str) -> dict:
            assert cik == "796343"
            return SUBMISSIONS["ADBE"]

    parts = {
        "run": {"title": "Adobe - pricing power", "ticker": "ADBE"},
        "brief": {"company": {"name": "Adobe", "ticker": "ADBE", "cik": "796343"}},
        "business": {"business_map": {"industry_sic": "7372 Services-Prepackaged Software"}},
        "history": {
            "facts": [
                {
                    "line_item": "co.segments.segment.revenues.digitalmedia",
                    "line_label": "Digital Media: Revenue",
                },
                {"line_item": "co.segments.segment.revenues.dx", "line_label": "Digital Experience"},
            ]
        },
    }
    got = identity_from_payloads(parts, FakeSec())
    assert got.sic == "7372" and "ADOBE SYSTEMS" in got.names
    assert got.members == ("Digital Media", "Digital Experience")
    offline = identity_from_payloads(parts, sec=False)
    assert offline.name == "Adobe" and offline.sic == "7372"


def test_former_names_count_whole_and_totals_are_not_members():
    jpm = ci.from_submissions(
        {
            "name": "JPMORGAN CHASE & CO",
            "tickers": ["JPM"],
            "formerNames": [{"name": "CHEMICAL BANKING CORP"}, {"name": "JPMORGAN CHASE & CO"}],
        }
    )
    assert jpm.without_names("Chemical Banking net revenue") == "net revenue"
    assert jpm.without_names("Chemical revenue") == "Chemical revenue"  # one word of an old name
    assert jpm.without_names("JPMorgan NII") == "NII"
    facts = [
        {"line_item": "co.segments.a", "line_label": label}
        for label in ("United States", "Net sales", "Membership fees", "Total international", "Canada")
    ]
    assert ci.segment_members(facts) == ("United States", "Canada")


def test_kpi_lines_on_the_segments_tab_are_not_members():
    facts = [
        {
            "line_item": "co.segments.segment.revenues.a",
            "line_label": "Card Services: Revenue",
            "statement": "segments",
        },
        {
            "line_item": "doc.segments.net_interest_margin",
            "line_label": "Net interest margin",
            "statement": "segments",
        },
        {"line_item": "user.segments.revenue.wealth", "line_label": "Wealth", "statement": "segments"},
        {"line_item": "user.segments.kpi.branches", "line_label": "Branches", "statement": "segments"},
    ]
    assert ci.segment_members(facts) == ("Card Services", "Wealth")
