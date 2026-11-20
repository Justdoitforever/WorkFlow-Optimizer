"""A filing's own statement structure from its XBRL linkbases (erw.ingest.filing). No network."""

from __future__ import annotations

from pathlib import Path

import pytest

from erw.ingest.filing import (
    concept_of_href,
    filing_instance,
    latest_filings,
    statement_kind,
    structure,
)
from erw.ingest.sec import SecClient, SecError

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "filing"
ACCN = "0000000001-26-000001"


class FakeArchive:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, url: str, headers: dict[str, str]) -> bytes:
        self.urls.append(url)
        assert headers["User-Agent"]
        name = url.rsplit("/", 1)[-1]
        path = FIX / name
        if not path.is_file():
            raise SecError(f"SEC returned HTTP 404 for {url}")
        return path.read_bytes()


@pytest.fixture
def fake() -> FakeArchive:
    return FakeArchive()


@pytest.fixture
def client(tmp_path, fake) -> SecClient:
    return SecClient("Test test@example.com", tmp_path, fetch=fake, sleep=lambda s: None)


def test_concept_of_href():
    assert concept_of_href("https://xbrl.fasb.org/us-gaap-2025.xsd#us-gaap_Assets") == "us-gaap:Assets"
    assert concept_of_href("nvda-20260125.xsd#nvda_MarketableSecurities") == "nvda:MarketableSecurities"


@pytest.mark.parametrize(
    ("title", "kind"),
    [
        ("Consolidated Balance Sheets", "balance"),
        ("CONSOLIDATED BALANCE SHEETS (Parenthetical)", "other"),
        ("Consolidated Statements of Financial Condition", "balance"),
        ("Consolidated Statements of Income", "income"),
        ("Consolidated Statements Of Operations", "income"),
        ("Consolidated Statements of Comprehensive Income", "comprehensive"),
        ("Consolidated Statements of Cash Flows", "cash_flow"),
        ("Consolidated Statements of Shareholders' Equity", "equity"),
    ],
)
def test_statement_kind(title, kind):
    assert statement_kind(title) == kind


def test_structure_follows_the_filing(client, fake):
    fs = structure(client, 1, ACCN, "10-K")
    assert [s.kind for s in fs.statements] == ["balance", "income"]  # parenthetical has no lines
    bs = fs.statement("balance")
    assert bs is not None and bs.report == "R2.htm" and bs.title == "Consolidated Balance Sheets"
    lines = [(ln.label, ln.depth, ln.concept) for ln in bs.lines]
    # the statement's root heading is dropped; order attributes win over file order; company labels
    assert lines[:4] == [
        ("Assets", 0, "us-gaap:AssetsAbstract"),
        ("Cash and cash equivalents", 1, "us-gaap:CashAndCashEquivalentsAtCarryingValue"),
        ("Widget inventory", 1, "acme:WidgetInventory"),
        ("Total assets", 1, "us-gaap:Assets"),
    ]
    widgets = bs.line("acme:WidgetInventory")
    assert widgets and widgets.extension and widgets.parent == "us-gaap:AssetsAbstract"
    assert widgets.calc_parent == "us-gaap:Assets" and widgets.weight == 1.0
    total = bs.line("us-gaap:Assets")
    assert total and total.total and not total.extension
    assert bs.line("us-gaap:AssetsAbstract").abstract  # type: ignore[union-attr]
    # no label in the label file: words from the concept name
    assert bs.line("us-gaap:Liabilities").label == "Liabilities"  # type: ignore[union-attr]
    # dimensional plumbing (table, axis, members, line items) is not shown
    inc = fs.statement("income")
    assert inc is not None
    assert [ln.concept for ln in inc.lines] == ["us-gaap:Revenues", "us-gaap:NetIncomeLoss"]
    assert [ln.depth for ln in inc.lines] == [0, 0]
    # accession folders never change: a second read comes from the cache
    n = len(fake.urls)
    structure(client, 1, ACCN, "10-K")
    assert len(fake.urls) == n


def test_instance_facts_keep_extensions_and_dimensions(client):
    facts = filing_instance(client, 1, ACCN)
    by = {(f.concept, f.dims): f for f in facts}
    w = by[("acme:WidgetInventory", ())]
    assert w.value == 50_000_000 and w.start == "" and w.end == "2025-12-31" and w.unit == "USD"
    seg = by[("us-gaap:Revenues", (("srt:ProductOrServiceAxis", "acme:GadgetsMember"),))]
    assert seg.value == 300_000_000 and seg.start == "2025-01-01"


def test_no_presentation_linkbase(tmp_path):
    def fetch(url: str, headers: dict[str, str]) -> bytes:
        return b'{"directory": {"item": [{"name": "doc.htm"}]}}'

    client = SecClient("Test test@example.com", tmp_path, fetch=fetch, sleep=lambda s: None)
    with pytest.raises(SecError, match="no XBRL presentation"):
        structure(client, 1, ACCN)


def test_latest_filings():
    sub = {
        "filings": {
            "recent": {
                "accessionNumber": ["a4", "a3", "a2", "a1"],
                "form": ["10-Q", "8-K", "10-K", "10-K"],
            }
        }
    }
    assert latest_filings(sub, ("10-K",)) == [("a2", "10-K")]
    assert latest_filings(sub, ("10-K", "10-Q"), n=3) == [("a4", "10-Q"), ("a2", "10-K"), ("a1", "10-K")]


def test_duplicate_facts_keep_the_most_precise():
    """NVDA FY2026 10-K: deferred tax assets at 2025-01-26 tagged on the balance sheet (10,979m, decimals -6)
    and in a tax-note footnote ("$11.0 billion", decimals -8). The exact balance-sheet figure must win."""
    from erw.ingest.filing import instance_facts, precision

    xml = b"""<?xml version="1.0"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:us-gaap="http://fasb.org/us-gaap/2025"
      xmlns:iso4217="http://www.xbrl.org/2003/iso4217" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
  <context id="c1"><entity/><period><instant>2025-01-26</instant></period></context>
  <context id="c2"><entity/><period><instant>2026-01-25</instant></period></context>
  <unit id="usd"><measure>iso4217:USD</measure></unit>
  <us-gaap:DeferredIncomeTaxAssetsNet contextRef="c1" unitRef="usd" decimals="-6">10979000000</us-gaap:DeferredIncomeTaxAssetsNet>
  <us-gaap:DeferredIncomeTaxAssetsNet contextRef="c2" unitRef="usd" decimals="-6">13258000000</us-gaap:DeferredIncomeTaxAssetsNet>
  <us-gaap:DeferredIncomeTaxAssetsNet contextRef="c2" unitRef="usd" decimals="-8">13300000000</us-gaap:DeferredIncomeTaxAssetsNet>
  <us-gaap:DeferredIncomeTaxAssetsNet contextRef="c1" unitRef="usd" decimals="-8">11000000000</us-gaap:DeferredIncomeTaxAssetsNet>
  <us-gaap:Goodwill contextRef="c1" unitRef="usd" decimals="-8">5200000000</us-gaap:Goodwill>
  <us-gaap:Goodwill contextRef="c1" unitRef="usd" decimals="INF">5188000000</us-gaap:Goodwill>
  <us-gaap:Cash contextRef="c1" unitRef="usd" decimals="-6">1</us-gaap:Cash>
  <us-gaap:Cash contextRef="c1" unitRef="usd" decimals="-6">2</us-gaap:Cash>
</xbrl>"""  # noqa: E501
    facts = instance_facts(xml)
    got = [(f.concept.split(":")[1], f.end, f.value) for f in facts]
    assert got == [
        ("DeferredIncomeTaxAssetsNet", "2025-01-26", 10979000000.0),
        ("DeferredIncomeTaxAssetsNet", "2026-01-25", 13258000000.0),
        ("Goodwill", "2025-01-26", 5188000000.0),
        ("Cash", "2025-01-26", 1.0),  # same precision: the first in document order
    ]
    assert precision("INF") > precision("2") > precision("-6") > precision("-8") > precision("")
