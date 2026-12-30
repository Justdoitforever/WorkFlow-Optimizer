"""A name in a filing is matched to the company it names, never to one that only shares its first word."""

from __future__ import annotations

import pytest

from erw.agents.stage2_peers import TickerBook, clean_name

ROWS = [
    ("BTI", "British American Tobacco p.l.c."),
    ("PPLI", "People Inc"),
    ("SSEC", "Spirit SPAC Europa Acquisition Corp"),
    ("UPS", "UNITED PARCEL SERVICE INC"),
    ("UAL", "United Airlines Holdings, Inc."),
    ("ALK", "ALASKA AIR GROUP, INC."),
    ("COST", "COSTCO WHOLESALE CORP /NEW"),
    ("HTHIY", "HITACHI LTD"),
    ("TGT", "TARGET CORP"),
]
BOOK = TickerBook({"ticker": t, "title": n, "cik_str": i + 1} for i, (t, n) in enumerate(ROWS))


@pytest.mark.parametrize(
    ("text", "ticker"),
    [
        ("Spirit Airlines", None),  # once matched to a blank-check company
        ("British Midland", None),
        ("United Airlines", "UAL"),
        ("Alaska Airlines", "ALK"),  # the alias table: the parent's name differs
        ("Costco Warehouse", "COST"),
        ("Hitachi Construction", "HTHIY"),
        ("Costco", "COST"),
    ],
)
def test_only_the_company_named(text: str, ticker: str | None) -> None:
    got = BOOK.find(text)
    assert (got.ticker if got else None) == ticker


def test_a_foreign_airline_is_not_a_tobacco_company() -> None:
    got = BOOK.find("British Airways")
    assert got is not None and got.ticker == "" and "Airlines" in got.name


def test_an_ordinary_word_counts_only_in_a_list_of_names() -> None:
    common = {"people", "target"}
    assert BOOK.find("People", common) is None  # "People and Culture ... competitive advantage"
    listed = BOOK.find("Target", common, ticker_ok=True)
    assert listed is not None and listed.ticker == "TGT"


def test_united_is_part_of_a_name_unless_a_country_follows() -> None:
    assert clean_name("United Airlines") == "United Airlines"
    assert clean_name("United States") == ""
