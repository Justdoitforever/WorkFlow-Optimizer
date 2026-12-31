"""Summaries quote the document: sentences are picked, never written."""

# ruff: noqa: E501 - fixture text is kept as the documents write it

from __future__ import annotations

from erw.services import news_summary as ns

TEXT = """Acme Reports Third Quarter 2026 Results

SAN JOSE, Calif., Oct. 20, 2026 - Acme Corp. today reported third quarter revenue of $5.2 billion, up 11% from a year earlier.

Diluted earnings per share were $3.10 compared with $2.70 a year earlier.

This press release contains forward-looking statements within the meaning of the securities laws.

Mr. Smith joined Acme Inc. in 2019 after a career at Widget Co. and the U.S. Treasury.

The company expects fourth quarter revenue of $5.4 billion to $5.5 billion.

A conference call will be webcast at 5:00 p.m. Eastern time today.

revenue 5,200 4,700 4,100 3,900 3,500 3,200 3,000 2,800"""


def test_every_sentence_is_in_the_source_word_for_word():
    flat = " ".join(TEXT.split())
    got = ns.key_sentences(TEXT, "results")
    assert 3 <= len(got) <= ns.MAX_SENTENCES
    assert all(s in flat for s in got)


def test_boilerplate_tables_and_logistics_are_not_quoted():
    got = " ".join(ns.key_sentences(TEXT, "results", n=10))
    assert "forward-looking" not in got and "webcast" not in got and "5,200 4,700" not in got


def test_figures_and_the_events_words_are_preferred_and_order_is_kept():
    got = ns.key_sentences(TEXT, "results", n=3)
    assert "$5.2 billion" in got[0] and "$3.10" in got[1] and "$5.4 billion" in got[2]
    assert "Mr. Smith" not in " ".join(got)


def test_titles_and_abbreviations_do_not_end_a_sentence():
    s = ns.split_sentences(
        "Mr. Smith joined Acme Inc. in 2019 from the U.S. Treasury. He was named on Oct. 20, 2026."
    )
    assert s == [
        "Mr. Smith joined Acme Inc. in 2019 from the U.S. Treasury.",
        "He was named on Oct. 20, 2026.",
    ]


def test_fragments_and_slide_cells_are_dropped():
    text = "34% and Rovuma, Mozambique to 50%, where we are already the operator.\n\nscope and generally focus on significant planned maintenance.\n\n3Q26 Financial highlights ROTCE1 20% CET1 14.1% Std. RWA3 $2.2T Cash $1.5T Average loans $1.6T"
    assert ns.key_sentences(text, "results") == []


def test_a_long_sentence_is_cut_and_marked():
    long = (
        "Acme reported revenue of $5 billion "
        + "and growth in every one of its many regions " * 15
        + "this quarter."
    )
    (got,) = ns.key_sentences(long, "results")
    assert got.endswith(" …") and len(got) <= ns.MAX_CHARS + 2 and long.startswith(got[:-2])


def test_nothing_to_quote_gives_nothing():
    assert ns.key_sentences("", "results") == [] and ns.key_sentences("12 34 56\n\n78 90", "results") == []


def test_item_sections_of_an_8k():
    text = "Item 5.02 Departure of Directors or Certain Officers\nOn Nov. 17, Ann Lee was appointed Chief Financial Officer.\nItem 9.01 Financial Statements and Exhibits\n99.1 Press release\nSIGNATURES\nPursuant to..."
    assert ns.item_sections(text) == {"5.02": "On Nov. 17, Ann Lee was appointed Chief Financial Officer."}
    assert ns.item_sections("No items here.") == {}


def test_headline_of_a_release():
    assert (
        ns.headline_of("Exhibit 99.1\nNews Release\nAcme Reports Third Quarter 2026 Results\nSAN JOSE ...")
        == "Acme Reports Third Quarter 2026 Results"
    )
    assert ns.headline_of("") == ""


def test_tone_labels_and_the_overall_word():
    class Backend:
        def score(self, texts):
            return [
                {"positive": 0.9, "negative": 0.05},
                {"positive": 0.1, "negative": 0.8},
                {"positive": 0.4, "negative": 0.3},
            ]

    marks = ns.tone(["a", "b", "c"], Backend())
    assert [m["label"] for m in marks] == ["positive", "negative", "neutral"]
    assert ns.overall_tone(marks) == "mixed" and ns.overall_tone(marks[:1]) == "positive"
    assert ns.overall_tone(marks[2:]) == "" and ns.overall_tone([]) == ""  # all neutral: nothing is said
