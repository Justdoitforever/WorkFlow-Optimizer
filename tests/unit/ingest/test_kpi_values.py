"""The KPI value reader (erw.ingest.kpi_values): what an industry's measures were, from a company's own
sentences and tables, with the wordings of the industry library. One reader for every industry: the same
tests run a software company, a bank, a retailer, an oil producer and an airline. No network."""

from __future__ import annotations

import pytest

from erw.ingest import kpi_values as kv
from erw.ingest import release_tables as rt
from erw.ingest.kpi_templates import template_by_id

from . import release_fixture as fx

CAL = rt.Calendar(("2023-12-31", "2024-12-31"), ("2025-03-31", "2025-06-30", "2025-09-30"))
QUARTER = kv.Doc(rt.Period("Q", "2025-09-30", ""), False, CAL, frozenset({"acme"}))
YEAR_END = kv.Doc(rt.Period("Q", "2025-12-31", ""), True, CAL, frozenset({"acme"}))


def one(sentence: str, industry: str, doc: kv.Doc = QUARTER) -> list[tuple[str, str, float]]:
    vals, _left = kv.read_sentence(sentence, template_by_id(industry), doc)
    return [(v.key, v.period, v.value) for v in vals]


def page(*parts: str) -> str:
    return "<html><body>" + "".join(parts) + "</body></html>"


# ------------------------------------------------------------------ sentences
def test_a_level_with_its_date_and_a_flow_in_the_same_sentence():
    s = (
        "Annual Recurring Revenue (ARR) grew 27% year-over-year to $6.26 billion as of September 30, 2025, "
        "of which $419.2 million was net new ARR added in the quarter."
    )
    assert one(s, "software_saas") == [
        ("kpi.arr", "at 2025-09-30", 6260.0),
        ("kpi.net_new_arr", "3M 2025-07-01..2025-09-30", 419.2),
    ]


def test_the_companys_own_name_is_read_past_and_the_abbreviation_in_brackets_belongs_to_the_name():
    s = "Total Acme Annualized Recurring Revenue (“ARR”) exiting the quarter was $28.10 billion."
    assert one(s, "software_saas") == [("kpi.arr", "at 2025-09-30", 28100.0)]


@pytest.mark.parametrize(
    "sentence",
    [
        "AI-first ARR was $250 million exiting the quarter.",  # a part of ARR
        "Digital Media ARR was $18.0 billion.",  # a segment's ARR
        "Falcon Guardian crossed $100 million in ARR in its first year.",  # a product's ARR
        "We expect ending ARR of $7.0 billion for fiscal 2026.",  # guidance, not a result
        "ARR is calculated as the annualized value of contracts of $1 million or more.",  # a definition
        "ARR growth was 27%.",  # the growth rate, not the level
        "ARR was $6.26.",  # no scale: not a dollar amount in millions
        "The arr of the fleet was $5 billion.",  # "arr" in running text is not the abbreviation
    ],
)
def test_sentences_that_do_not_state_the_measure_give_nothing(sentence):
    assert one(sentence, "software_saas") == []


def test_a_bank_ratio_and_a_segments_charge_offs():
    assert one("The CET1 ratio was 15.1% at September 30, 2025.", "banks") == [
        ("kpi.cet1_ratio", "at 2025-09-30", 0.151)
    ]
    assert one("Net charge-offs were $2.2 billion.", "banks") == [
        ("kpi.net_charge_offs", "3M 2025-07-01..2025-09-30", 2200.0)
    ]
    assert one("Card Services net charge-offs were $1.9 billion.", "banks") == []
    # an amount "of" the measure is a part of it that something happened to
    moved = "On January 1, 2025, $5.6 billion of loans were realigned from Corporate Banking to Markets."
    assert one(moved, "banks") == []


def test_a_figure_for_an_earlier_period_is_not_this_periods():
    s = "In the prior year, the provision was $3.4 billion and net charge-offs were $2.6 billion."
    vals, left = kv.read_sentence(s, template_by_id("banks"), QUARTER)
    assert vals == [] and any("earlier period" in x for x in left)


def test_a_measure_that_is_a_change_takes_the_change():
    assert one("Comparable sales increased 6.4% in the quarter.", "retail") == [
        ("kpi.comparable_sales", "3M 2025-07-01..2025-09-30", 0.064)
    ]
    assert one("Comparable sales decreased 1.5% in the quarter.", "retail") == [
        ("kpi.comparable_sales", "3M 2025-07-01..2025-09-30", -0.015)
    ]


def test_a_count_needs_a_verb_that_states_it_and_a_period():
    assert one("The company ended the quarter with 951 warehouses.", "retail") == [
        ("kpi.store_count", "at 2025-09-30", 951.0)
    ]
    assert one("More than 300 warehouses took part in the event.", "retail") == []
    # "currently" is the day of the release, not the period end: no period, no fact
    assert one("The company currently operates 951 warehouses.", "retail") == []


def test_a_flow_in_a_year_end_release_needs_to_say_quarter_or_year():
    vals, left = kv.read_sentence("Net new ARR was $900 million.", template_by_id("software_saas"), YEAR_END)
    assert vals == [] and any("quarter or the year" in x for x in left)
    assert one("Net new ARR was $900 million in fiscal 2025.", "software_saas", YEAR_END) == [
        ("kpi.net_new_arr", "FY 2025-01-01..2025-12-31", 900.0)
    ]
    assert one("Net new ARR was $300 million in the fourth quarter.", "software_saas", YEAR_END) == [
        ("kpi.net_new_arr", "3M 2025-10-01..2025-12-31", 300.0)
    ]


# ------------------------------------------------------------------ tables and whole documents
def test_two_different_figures_for_one_measure_and_period_leave_both_out():
    html = page("<p>ARR was $6.26 billion as of September 30, 2025.</p><p>ARR was $6.40 billion.</p>")
    got = kv.read(html, template_by_id("software_saas"), QUARTER)
    assert got.values == [] and any("different figures" in x for x in got.left_out)


def test_a_table_titled_with_the_measure_gives_its_total_row_and_skips_the_adjusted_one():
    html = page(
        "<p>Comparable sales for the third quarter were as follows:</p>",
        fx.table([["", "13 Weeks"], ["U.S.", "12.2%"], ["Canada", "5.9%"], ["Total Company", "11.0%"]]),
        "<p>Comparable sales excluding the impacts from changes in gasoline prices were as follows:</p>",
        fx.table([["", "13 Weeks"], ["U.S.", "8.3%"], ["Total Company", "7.7%"]]),
    )
    got = kv.read(html, template_by_id("retail"), QUARTER)
    assert [(v.key, v.period, v.value) for v in got.values] == [
        ("kpi.comparable_sales", "3M 2025-07-01..2025-09-30", 0.11)
    ]


def test_a_row_in_dollars_is_not_a_growth_rate():
    """An average ticket of $58.96 is not growth of 58.96%; the row that prints growth is still read."""
    for rows in (
        [["", "13 Weeks"], ["Average ticket", "$58.96"]],
        [["", "Three Months Ended"], ["", "September 30, 2025"], ["Average ticket", "$58.96"]],
    ):
        got = kv.read(page(fx.table(rows)), template_by_id("retail"), QUARTER)
        assert got.values == [] and any("in dollars" in x for x in got.left_out)
    rows = [["", "Three Months Ended"], ["", "September 30, 2025"], ["Average ticket", "2.0%"]]
    got = kv.read(page(fx.table(rows)), template_by_id("retail"), QUARTER)
    assert [v.value for v in got.values] == [0.02]


def test_a_total_under_a_heading_that_is_the_measure_with_its_unit():
    html = page(
        fx.table(
            [
                ["", "Three Months Ended"],
                ["", "September 30, 2025"],
                ["Crude Oil Equivalent Volumes (MBoed) (D)", ""],
                ["United States", "1,385.1"],
                ["Trinidad", "45.6"],
                ["Total", "1,433.1"],
            ]
        )
    )
    got = kv.read(html, template_by_id("oil_gas_ep"), QUARTER)
    assert [(v.key, v.value, v.unit) for v in got.values] == [("kpi.production", 1_433_100.0, "count")]


def test_airline_rows_with_their_units_and_no_plain_casm_for_casm_ex():
    html = page(
        fx.table(
            [
                ["", "Three Months Ended"],
                ["", "September 30, 2025"],
                ["Available seat miles (millions)", "79,288"],
                ["Passenger load factor", "86%"],
                ["Total revenue per available seat mile (cents)", "25.46"],
                ["CASM (cents)", "23.63"],
            ]
        )
    )
    got = {v.key: v.value for v in kv.read(html, template_by_id("airlines"), QUARTER).values}
    assert got == {"kpi.asm": 79_288e6, "kpi.load_factor": 0.86, "kpi.rasm": 0.2546}


def test_figures_under_a_segment_heading_are_not_the_companys():
    html = page(
        "<p>Net charge-offs were $2.2 billion.</p>",
        "<p>CONSUMER BANKING (CB)</p>",
        "<p>Net charge-offs were $1.9 billion.</p>",
        "<p>Results for CB</p>",
        fx.table([["", "3Q25"], ["Net charge-offs ($ millions)", "1,900"]]),
    )
    doc = kv.Doc(QUARTER.default, False, CAL, frozenset({"acme"}), ("Consumer Banking",))
    got = kv.read(html, template_by_id("banks"), doc)
    assert [(v.key, v.value) for v in got.values] == [("kpi.net_charge_offs", 2200.0)]
    # without the segment names the two figures cannot be told apart: neither is used
    blind = kv.read(html, template_by_id("banks"), QUARTER)
    assert not [v for v in blind.values if v.key == "kpi.net_charge_offs"]


def test_a_document_without_a_period_gives_no_flow():
    doc = kv.Doc(None, False, CAL, frozenset())
    vals, left = kv.read_sentence("Net charge-offs were $2.2 billion.", template_by_id("banks"), doc)
    assert vals == [] and any("period could not be read" in x for x in left)
