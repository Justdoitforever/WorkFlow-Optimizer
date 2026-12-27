"""The five-year earnings-call competitor scan: who management names, how it is scored, the timeline, the
gaps it states, and how it feeds Stage 2. Short synthetic snippets and a fake EDGAR: no real transcript,
nothing downloaded.
"""

from __future__ import annotations

import json
from datetime import date

import pytest

from erw.agents import stage2_peers as pm
from erw.ingest import call_history as ch
from erw.ingest import earnings_release as er
from erw.ingest.sec import SecClient, SecError
from erw.services import competitor_scan as cs

TODAY = date(2026, 12, 1)
CIK = "0000777001"
ROWS = [
    {"cik_str": 777001, "ticker": "NWD", "title": "Northwind Design Inc"},
    {"cik_str": 777002, "ticker": "CTSO", "title": "Contoso Systems Corp"},
    {"cik_str": 777003, "ticker": "TSPN", "title": "Tailspin Toys Inc"},
    {"cik_str": 777004, "ticker": "LITW", "title": "Litware Holdings Inc"},
    {"cik_str": 777005, "ticker": "WWI", "title": "Wide World Importers Inc"},
]
BOOK = pm.TickerBook(ROWS)


def call(when: str, body: str) -> er.Material:
    text = (
        "Operator\nGood afternoon and welcome to the Northwind Design earnings call.\n"
        "Jane Rivera -- Chief Executive Officer\n" + body
    )
    return er.Material(
        kind=er.TRANSCRIPT,
        call_date=when,
        source=f"Northwind Design earnings call transcript, {when} (uploaded: call.txt)",
        parts=[er.Part("Call transcript", er.TRANSCRIPT, text)],
        origin="upload",
        doc_id=f"doc_{when}",
    )


QA = (
    "Question-and-Answer Session\nOperator\nOur first question comes from Sam Lee with Example Bank.\n"
    "Sam Lee -- Analyst\nAre you seeing more pressure from Wide World Importers in the mid-market?\n"
    "Jane Rivera -- Chief Executive Officer\nWe see them occasionally, and the pipeline is healthy.\n"
)


def scan(mats, **kw):
    return cs.scan(
        mats,
        BOOK,
        ticker="NWD",
        company="Northwind Design Inc",
        cik=CIK,
        first_year=2022,
        last_year=2026,
        **kw,
    )


def by_name(result):
    return {c["name"]: c for c in result["competitors"]}


def test_management_names_competitors_after_cues_and_analysts_count_less():
    mats = [
        call(
            "2026-09-10",
            "Our win rates against Contoso Systems improved again this quarter in large deals.\n"
            "We also keep displacing Fabrikam and Contoso Systems at design studios across the country.\n"
            + QA,
        ),
        call("2025-09-11", "We compete with Contoso Systems in every enterprise deal we see.\n" + QA),
    ]
    res = scan(mats)
    named = by_name(res)
    assert list(named)[:2] == ["Contoso Systems Corp", "Fabrikam"]
    contoso = named["Contoso Systems Corp"]
    assert contoso["ticker"] == "CTSO" and contoso["management_calls"] == 2 and contoso["explicit"]
    assert contoso["quotes"][0]["speaker"] == "Jane Rivera" and contoso["quotes"][0]["date"] == "2026-09-10"
    fab = named["Fabrikam"]
    assert not fab["listed"] and fab["ticker"] == ""  # private: shown as such, no multiples
    wwi = named["Wide World Importers Inc"]
    assert wwi["management_calls"] == 0 and wwi["analyst_calls"] == 2
    assert wwi["score"] < contoso["score"]
    assert res["competitors"].index(wwi) > res["competitors"].index(fab)  # management-named first


def test_self_partners_suppliers_and_ordinary_words_are_not_competitors():
    mats = [
        call(
            "2026-09-10",
            "Northwind Design Studio competes with no one at this price, versus last year it grew 20%.\n"
            "We compete for talent, and we partner with Litware Holdings to resell our tools.\n"
            "Versus Prior Year, revenue grew faster than the market.\n"
            "Thank you, and welcome everyone to the call.\n",
        )
    ]
    res = scan(mats)
    assert res["competitors"] == []
    assert "names no competitor" in " ".join(res["notes"])


def test_recent_mentions_weigh_more_and_the_timeline_shows_new_and_dropped_names():
    mats = [
        call("2026-06-01", "We are taking share from Tailspin Toys, a newer rival, in every region.\n"),
        call("2025-06-01", "Win rates against Tailspin Toys were strong.\n"),
        call("2022-06-01", "We compete with Wide World Importers on price in small accounts.\n"),
        call("2023-06-01", "Our main rivals are Wide World Importers and other smaller vendors.\n"),
        call("2024-06-01", "Bookings were strong across the board and the product roadmap is on track.\n"),
    ]
    res = scan(mats)
    named = by_name(res)
    tail, wwi = named["Tailspin Toys Inc"], named["Wide World Importers Inc"]
    assert tail["trend"] == "new" and tail["by_year"] == {"2025": 1, "2026": 1}
    assert wwi["trend"] == "dropped" and wwi["last_seen"] == "2023-06-01"
    assert tail["score"] > wwi["score"]  # the same number of calls, but recent ones weigh more
    assert res["coverage"]["call_years"] == [2022, 2023, 2024, 2025, 2026]


def test_table_rows_and_boilerplate_are_not_read_as_mentions():
    mats = [
        call(
            "2026-09-10",
            "Contoso Systems 12.1x 14.0x 9% 11% 22% 31% competitors\n"
            "This call contains forward-looking statements about competition from Contoso Systems.\n",
        )
    ]
    assert scan(mats)["competitors"] == []


def test_gaps_are_stated_never_filled():
    mats = [
        call("2026-03-01", "We compete with Contoso Systems.\n"),
        call("2024-03-01", "We compete with Contoso Systems.\n"),
    ]
    release = er.Material(
        kind=er.RELEASE,
        call_date="2023-02-01",
        source="release",
        parts=[er.Part("Press release", er.RELEASE, "Revenue grew. " * 30)],
    )
    cov = scan([*mats, release])["coverage"]
    assert cov["call_years"] == [2024, 2026]
    text = cov["summary"]
    assert "Call transcripts found for 2024 and 2026" in text
    assert "Earnings press releases only (not the call) for 2023" in text
    assert "Nothing found for 2022 and 2025: not available" in text


def test_no_name_book_means_no_competitor_and_says_why():
    res = cs.scan(
        [call("2026-03-01", "We compete with Contoso Systems.\n")],
        None,
        ticker="NWD",
        company="Northwind Design",
        first_year=2022,
        last_year=2026,
    )
    assert res["competitors"] == []
    assert "could not be checked" in " ".join(res["notes"])


# ------------------------------------------------------------------ EDGAR, five years back
def submissions(old_page: bool = True):
    recent = {
        "form": ["8-K", "424B2", "8-K", "8-K"],
        "filingDate": ["2026-10-20", "2026-08-01", "2026-07-20", "2026-04-20"],
        "accessionNumber": ["0007-26-000004", "0007-26-000003", "0007-26-000002", "0007-26-000001"],
        "items": ["2.02,9.01", "", "7.01,9.01", "2.02,9.01"],
        "primaryDocument": ["a.htm", "b.htm", "c.htm", "d.htm"],
    }
    files = [
        {"name": "CIK0000777001-submissions-001.json", "filingFrom": "2020-01-01", "filingTo": "2026-03-31"}
    ]
    return {
        "name": "NORTHWIND DESIGN INC",
        "tickers": ["NWD"],
        "filings": {"recent": recent, "files": files if old_page else []},
    }


OLD_PAGE = {
    "form": ["8-K", "8-K"],
    "filingDate": ["2023-04-20", "2019-04-20"],
    "accessionNumber": ["0007-23-000001", "0007-19-000001"],
    "items": ["2.02", "2.02"],
    "primaryDocument": ["e.htm", "f.htm"],
}

TRANSCRIPT_HTML = """<html><body><p>Northwind Design Investor Day transcript</p><p>Operator</p>
<p>Welcome. We will open for the question-and-answer session after the remarks.</p>
<p>Jane Rivera -- Chief Executive Officer</p>
<p>Our win rates against Contoso Systems reached a record this year, and we keep displacing Fabrikam in large
studios, which is where the market is moving fastest for design software buyers today.</p>
<p>We expect the next three years to bring more customers, more seats per customer and better margins too,
and our investment plans reflect that opportunity in every region where we sell our products.</p>
</body></html>"""
RELEASE_HTML = """<html><body><p>Northwind Design Reports Second Quarter Fiscal 2026 Results</p>
<p>Revenue grew 12% to a record $400 million in the quarter, and subscription revenue grew 15% with strong
renewals across every region and every customer segment the company serves today.</p>
<p>Operating margin expanded by two points as the company kept hiring discipline and lowered hosting costs,
and free cash flow reached a record for a second quarter, which funded the share repurchase programme.</p>
</body></html>"""


def index(name: str, desc: str) -> str:
    return (
        f'<html><table><tr><td>2</td><td>{desc}</td><td><a href="/x/{name}">{name}</a></td>'
        "<td>EX-99.1</td><td>5000</td></tr></table></html>"
    )


def fake(tmp_path, refuse_old=False, refuse_all=False):
    calls = []

    def fetch(url, headers):
        calls.append(url)
        if refuse_all:
            raise SecError("SEC returned HTTP 403")
        if "company_tickers" in url:
            return json.dumps({str(i): r for i, r in enumerate(ROWS)}).encode()
        if "submissions-001" in url:
            if refuse_old:
                raise SecError("SEC returned HTTP 403")
            return json.dumps(OLD_PAGE).encode()
        if "submissions" in url:
            return json.dumps(submissions()).encode()
        if url.endswith("-index.htm"):
            return index(
                "ex99.htm", "TRANSCRIPT" if "000002" in url.replace("-", "") else "PRESS RELEASE"
            ).encode()
        if "ex99.htm" in url:
            return (TRANSCRIPT_HTML if "000726000002" in url else RELEASE_HTML).encode()
        raise SecError(f"404 {url}")

    client = SecClient("tester test@example.com", tmp_path / "cache", min_interval=0, fetch=fetch)
    client.calls = calls  # type: ignore[attr-defined]
    return client


def test_edgar_listing_reads_older_pages_back_five_years(tmp_path):
    client = fake(tmp_path)
    lst = ch.listing(client, submissions(), ch.since_date(5, TODAY))
    assert [r.filed for r in lst.refs] == ["2026-10-20", "2026-07-20", "2026-04-20", "2023-04-20"]
    assert [r.why for r in lst.refs] == ["results", "reg_fd", "results", "results"]
    assert lst.complete


def test_edgar_old_page_refused_is_stated_not_read_as_none(tmp_path):
    lst = ch.listing(fake(tmp_path, refuse_old=True), submissions(), ch.since_date(5, TODAY))
    assert not lst.complete and [r.filed for r in lst.refs][-1] == "2026-04-20"
    assert "not the same as there being none" in lst.notes[0]


def test_reg_fd_transcript_is_read_with_its_speakers_and_cached(tmp_path):
    client = fake(tmp_path)
    res = cs.run(
        "NWD", cik=CIK, company="Northwind Design", client=client, cache_base=tmp_path / "scan", today=TODAY
    )
    kinds = {m["date"]: m["kind"] for m in res["materials"]}
    assert kinds["2026-07-20"] == er.TRANSCRIPT and kinds["2026-10-20"] == er.RELEASE
    named = by_name(res)
    assert named["Contoso Systems Corp"]["quotes"][0]["speaker"] == "Jane Rivera"
    assert "Fabrikam" in named
    assert cs.cached("NWD", tmp_path / "scan")["competitors"][0]["ticker"] == "CTSO"
    n = len(client.calls)
    cs.run(
        "NWD", cik=CIK, company="Northwind Design", client=client, cache_base=tmp_path / "scan", today=TODAY
    )
    fetched = [u for u in client.calls[n:] if "Archives" in u]
    assert fetched == []  # filings are read from the cache the second time


def test_edgar_unreachable_names_nobody_and_says_so(tmp_path):
    res = cs.run(
        "NWD",
        cik=CIK,
        company="Northwind Design",
        client=fake(tmp_path, refuse_all=True),
        cache_base=tmp_path / "scan",
        today=TODAY,
    )
    assert res["competitors"] == [] and res["materials"] == []
    text = " ".join(res["notes"])
    assert "SEC EDGAR could not be read" in text and "not the same as the company filing none" in text


@pytest.mark.parametrize(
    "years,expected",
    [([2021, 2022, 2023, 2025], "2021 to 2023 and 2025"), ([2024], "2024"), ([2022, 2023], "2022, 2023")],
)
def test_span_words_years(years, expected):
    assert cs.span(years) == expected


# ------------------------------------------------------------------ Stage 2
def test_stage2_ranks_competitors_named_on_calls_first_with_quote_date_and_speaker(tmp_path):
    from erw.agents.stage2_research import suggest_peers
    from tests.unit.stage2.test_peer_priority import PACK, _client, _corpus
    from tests.unit.stage2.test_peer_priority import ROWS as PEER_ROWS

    mats = [
        call(
            "2026-09-10",
            "Our win rates against Echo Software keep rising, and we keep displacing Zulu Studio.\n",
        ),
        call("2025-09-10", "We compete with Echo Software in most enterprise deals.\n" + QA),
    ]
    book = pm.TickerBook(PEER_ROWS)
    result = cs.scan(
        mats,
        book,
        ticker="NWT",
        company="Northwind Tools Inc",
        cik="0000000009",
        first_year=2022,
        last_year=2026,
    )
    notes: list[str] = []
    props = suggest_peers(
        _client(tmp_path), _corpus(business="", risk=""), PACK, set(), notes=notes, call_scan=result
    )
    peers = [p.proposed_value for p in props if p.target_path == "peers[]"]
    first = peers[0]
    assert first["ticker"] == "ECHO" and first["tier"] == "management"
    assert (
        "Named on 2 call documents (management on 2), 2025 to 2026, most recently 2026-09-10"
        in first["reason"]
    )
    src = first["sources"][0]
    assert src["published"] == "2026-09-10" and "Jane Rivera" in src["locator"]
    assert src["source_type"] == "earnings_call" and "win rates against Echo Software" in src["quote"]
    zulu = next(p for p in peers if p["name"] == "Zulu Studio")
    assert zulu["ticker"] == "" and zulu["listed"] is False  # private: no multiples
    assert peers.index(zulu) < next(i for i, p in enumerate(peers) if p["tier"] == "pack")
    assert any(n.startswith("Earnings-call scan 2022 to 2026: 3 competitor(s) named") for n in notes)


def test_people_and_the_companys_own_products_are_not_competitors():
    rows = [
        *ROWS,
        {"cik_str": 777009, "ticker": "GRGE", "title": "George Holdings Inc"},
        {"cik_str": 777010, "ticker": "FLX", "title": "Flex Ltd"},
    ]
    book = pm.TickerBook(rows)
    body = (
        "George Lin -- Chief Financial Officer\n"
        "Our Flex bundle doubled this year, and Flex customers expanded faster than any cohort.\n"
        "We priced Flex for large accounts, and Flex renewals were strong.\n"
        "With Flex, we displace existing products and win against multiple competitors.\n"
        "We see George Lin's plan to beat competitors working in every region.\n"
    )
    res = cs.scan(
        [call("2026-09-10", body)],
        book,
        ticker="NWD",
        company="Northwind Design",
        first_year=2022,
        last_year=2026,
    )
    assert res["competitors"] == []


def test_a_cue_word_inside_a_title_is_not_a_cue():
    body = "Our tools now ship in over 100 games, including Space Rivals and Contoso Systems Quest.\n"
    assert scan([call("2026-09-10", body)])["competitors"] == []


# ------------------------------------------------------------------ Stage 6
def test_stage6_tells_10k_named_from_call_named_competitors():
    from erw.services.report_draft.sections import _management_named

    tenk = {"source_type": "10-K", "quote": "Our competitors include Contoso Systems."}
    old = {
        "source_type": "earnings_call",
        "quote": "We compete with Fabrikam.",
        "published": "2024-03-01",
        "locator": "Jane Rivera, CEO · Q&A · named as a competitor",
    }
    new = {**old, "quote": "Win rates against Fabrikam rose.", "published": "2026-03-01"}
    question = {
        **old,
        "published": "2026-06-01",
        "locator": "Analyst question (Sam Lee) · named as a competitor",
    }
    peers = [
        {"name": "Contoso Systems", "ticker": "CTSO", "tier": "management", "sources": [tenk]},
        {"name": "Fabrikam", "ticker": "", "tier": "management", "sources": [old, new, question]},
        {"name": "Tailspin", "ticker": "TSPN", "tier": "analyst", "sources": [old]},
    ]
    in_10k, on_calls = _management_named(peers)
    assert [p["name"] for p in in_10k] == ["Contoso Systems"]
    assert [(p["name"], q["published"]) for p, q in on_calls] == [("Fabrikam", "2026-03-01")]


def test_stage2_card_shows_coverage_timeline_private_badge_and_quote():
    from app.components import competitor_scan_view as view

    res = scan(
        [
            call("2026-06-01", "We keep displacing Fabrikam and Contoso Systems.\n"),
            call("2024-06-01", "Bookings were strong across the board this quarter.\n"),
        ]
    )
    text = str(view.card({"result": res, "state": {"status": "done"}}))
    assert "Call transcripts found for 2024 and 2026" in text
    assert "Private or not SEC-listed: no multiples" in text and "Fabrikam" in text
    assert "2026-06-01" in text and "Jane Rivera" in text
    assert view.card(None) == ""
