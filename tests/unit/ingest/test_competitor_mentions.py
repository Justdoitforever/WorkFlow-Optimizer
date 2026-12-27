"""Other companies' 10-Ks that name the company as a competitor: only a sentence read in the filing
counts. The search answer has EDGAR's layout; the documents are short pages with sentences from real
10-K filings (Frontier, BJ's, DocuSign, 2026). No network."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from erw.ingest import competitor_mentions as cm
from erw.ingest.sec import SecClient, SecError

TODAY = date(2026, 12, 26)
DAL = "0000027904"


def hit(cik: str, name: str, file: str, sic: str = "4512", form: str = "10-K", ftype: str = "10-K") -> dict:
    return {
        "_id": f"{cik}-26-000001:{file}",
        "_source": {
            "ciks": [cik],
            "display_names": [f"{name}  (TICK)  (CIK {cik})"],
            "sics": [sic],
            "form": form,
            "file_type": ftype,
            "file_date": "2026-02-18",
        },
    }


PAGES = {
    "frontier.htm": "<p>Competition</p><p>Our principal competitors on domestic routes are American "
    "Airlines, Delta Air Lines, United Airlines and Southwest Airlines. We also compete with others.</p>",
    "sun.htm": "<p>Our key competitors on domestic routes include Alaska Airlines, Delta&nbsp;Air Lines "
    "and JetBlue Airways.</p>",
    # the company named as a customer: not a competitor
    "regional.htm": "<p>We operate flights for our partners, including Delta Air Lines, under capacity "
    "purchase agreements, and compete with other regional carriers for those agreements.</p>",
    # the name and the competition wording in different sentences: not confirmed
    "lounge.htm": "<p>We serve travellers of Delta Air Lines. The market is highly competitive.</p>",
    "own.htm": "<p>Delta Air Lines competes with other airlines.</p>",
    "exhibit.htm": "<p>Competitors include Delta Air Lines.</p>",
}
HITS = [
    hit("0001670076", "Frontier Group Holdings, Inc.", "frontier.htm"),
    hit("0001743907", "Sun Country Airlines Holdings, Inc.", "sun.htm"),
    hit("0000793733", "SKYWEST INC", "regional.htm"),
    hit("0001856314", "Clear Secure, Inc.", "lounge.htm", sic="7372"),
    hit(DAL, "DELTA AIR LINES, INC.", "own.htm"),  # the company's own 10-K
    hit("0000000077", "Lessor Corp", "exhibit.htm", ftype="EX-10.3"),  # an exhibit, not the report
    hit("0000000088", "Proxy Co", "exhibit.htm", form="DEF 14A", ftype="DEF 14A"),
]


class Web:
    def __init__(self, hits: Any = None, pages: dict[str, Any] | None = None) -> None:
        self.hits, self.pages, self.calls = HITS if hits is None else hits, pages or PAGES, []

    def __call__(self, url: str, headers: dict[str, str]) -> bytes:
        import json

        self.calls.append(url)
        if "efts.sec.gov" in url:
            if isinstance(self.hits, Exception):
                raise self.hits
            return json.dumps(
                self.hits if isinstance(self.hits, dict) else {"hits": {"hits": self.hits}}
            ).encode()
        page = self.pages.get(url.rsplit("/", 1)[1])
        if page is None or isinstance(page, Exception):
            raise page or SecError(f"SEC returned HTTP 404 for {url}")
        return page.encode()


def client(tmp: Path, web: Web) -> SecClient:
    return SecClient(user_agent="test", cache_dir=tmp, fetch=web, min_interval=0, sleep=lambda s: None)


def test_only_filers_with_a_competition_sentence_are_competitors(tmp_path: Path) -> None:
    web = Web()
    r = cm.named_as_competitor("DELTA AIR LINES, INC.", DAL, client(tmp_path, web), TODAY)
    assert r.names == ["delta air lines"] and r.hits == 4  # own 10-K, exhibit and proxy left out
    assert [m.company for m in r.competitors] == [
        "Frontier Group Holdings, Inc.",
        "Sun Country Airlines Holdings, Inc.",
    ]
    front = r.competitors[0]
    assert front.quotes == [
        "Our principal competitors on domestic routes are American Airlines, Delta Air Lines, United "
        "Airlines and Southwest Airlines."
    ]
    assert front.cik == "0001670076" and front.sic == "4512" and front.filed == "2026-02-18"
    assert front.url == "https://www.sec.gov/Archives/edgar/data/1670076/000167007626000001/frontier.htm"
    assert [m.company for m in r.other_role] == ["SKYWEST INC"] and "partners" in r.other_role[0].quotes[0]
    assert [x["company"] for x in r.not_confirmed] == ["Clear Secure, Inc."]
    assert r.not_read == [] and "%22delta%20air%20lines%22%20compet%2A" in r.search_urls[0]
    assert not any("own.htm" in u or "exhibit.htm" in u for u in web.calls)
    n = len(web.calls)
    cm.named_as_competitor("DELTA AIR LINES, INC.", DAL, client(tmp_path, web), TODAY)
    assert len(web.calls) == n  # search kept for a week, each filing's result for good


def test_search_failure_raises_and_proposes_nothing(tmp_path: Path) -> None:
    with pytest.raises(SecError, match="403"):
        cm.named_as_competitor(
            "Delta Air Lines", DAL, client(tmp_path / "a", Web(SecError("HTTP 403"))), TODAY
        )
    with pytest.raises(SecError, match="unexpected answer"):
        cm.named_as_competitor("Delta Air Lines", DAL, client(tmp_path / "b", Web({"error": "busy"})), TODAY)
    # the unusable answer is not kept: the next call asks again
    r = cm.named_as_competitor("Delta Air Lines", DAL, client(tmp_path / "b", Web()), TODAY)
    assert len(r.competitors) == 2


def test_unreadable_filing_is_listed_as_not_read_not_as_a_competitor(tmp_path: Path) -> None:
    pages = {**PAGES, "frontier.htm": SecError("SEC returned HTTP 503")}
    r = cm.named_as_competitor("Delta Air Lines", DAL, client(tmp_path, Web(pages=pages)), TODAY)
    assert [m.company for m in r.competitors] == ["Sun Country Airlines Holdings, Inc."]
    assert r.not_read[0]["company"] == "Frontier Group Holdings, Inc." and "503" in r.not_read[0]["reason"]


def test_limit_reads_the_same_industry_first_and_lists_the_rest(tmp_path: Path) -> None:
    hits = [HITS[3], HITS[0], HITS[1]]  # the software company first in the search's order
    r = cm.named_as_competitor(
        "Delta Air Lines", DAL, client(tmp_path, Web(hits)), TODAY, max_filings=2, sic="4512"
    )
    assert len(r.competitors) == 2 and r.not_confirmed == []
    assert r.not_read == [
        {"company": "Clear Secure, Inc.", "url": r.not_read[0]["url"], "reason": "only 2 filings read"}
    ]


def test_no_hits_is_an_empty_result(tmp_path: Path) -> None:
    r = cm.named_as_competitor("Delta Air Lines", DAL, client(tmp_path, Web([])), TODAY)
    assert (r.hits, r.competitors, r.other_role, r.not_confirmed) == (0, [], [], [])


def test_name_must_be_written_as_a_name() -> None:
    text = (
        "Demand is sensitive to a change in delta air lines of force and competitors.\nWe compete with Adobe."
    )
    assert cm.sentences_naming(text, "delta air lines") == []
    assert cm.sentences_naming(text, "adobe") == [("competitor", "We compete with Adobe.")]
    # a one-word name at the start of a sentence is capitalised whatever it is
    assert cm.sentences_naming("Target markets are competitive.", "target") == []
    assert cm.sentences_naming("We compete with Adobeware.", "adobe") == []
    docusign = (
        "Our primary global competitor for eSignature is currently Adobe, which offers Adobe Acrobat Sign."
    )
    assert cm.sentences_naming(docusign, "adobe")[0][0] == "competitor"


def test_names_and_short_names(tmp_path: Path) -> None:
    assert cm.search_name("COSTCO WHOLESALE CORP /NEW") == "costco wholesale"
    assert cm.search_name("JPMORGAN CHASE & CO") == "jpmorgan chase"
    with pytest.raises(ValueError, match="four letters"):
        cm.named_as_competitor("3M Co", "66740", client(tmp_path, Web()), TODAY)
    web = Web()
    r = cm.named_as_competitor(
        "Delta Air Lines", DAL, client(tmp_path, web), TODAY, names=["Delta Air  Lines", "Delta"]
    )
    assert r.names == ["delta air lines", "Delta"] and len(r.search_urls) == 2
