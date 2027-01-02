"""The store-figure reader (erw.ingest.store_data): whole fiscal years only, each figure in its own unit,
and nothing when two places disagree. Invented companies."""

from __future__ import annotations

import pytest

from erw.ingest import store_data as sd

ENDS = ("2023-01-28", "2024-02-03", "2025-02-01")
DOC = sd.Doc("2025-02-01", ENDS, frozenset({"acme", "stores"}))


def table(*rows: list[str]) -> str:
    cells = ("".join(f"<td>{c}</td>" for c in r) for r in rows)
    return "<table>" + "".join(f"<tr>{c}</tr>" for c in cells) + "</table>"


def page(*parts: str) -> str:
    return (
        "<html><body>" + "".join(p if p.startswith("<") else f"<p>{p}</p>" for p in parts) + "</body></html>"
    )


def got(html: str, doc: sd.Doc = DOC) -> dict[tuple[str, str, str], float]:
    return {(f.key, f.scope, f.end[:4]): f.value for f in sd.read(html, "retail", doc).figures}


COMPS = table(
    ["", "2024", "2023", "2022"],
    ["Comparable sales change", "1.5%", "(3.7)%", "2.2%"],
    ["Number of transactions", "2.0%", "(4.0)%", "2.1%"],
    ["Average transaction amount", "(0.5)%", "0.3%", "0.1%"],
)
NAMED = "Fiscal 2024 ended February 1, 2025."


def test_a_comparable_sales_table_gives_whole_years() -> None:
    r = got(page(NAMED, COMPS))
    assert [r.get(("comp", "", y)) for y in ("2025", "2024", "2023")] == [0.015, -0.037, 0.022]


def test_a_dollar_amount_is_never_read_as_a_percentage() -> None:
    """An average ticket of $58.96 is not 58.96% growth."""
    r = got(page(NAMED, table(["", "2024", "2023"], ["Average ticket", "$58.96", "$60.35"])))
    assert not any(k[0] == "ticket" for k in r)


def test_a_sentence_about_the_year_before_is_dated_from_it() -> None:
    r = got(page(NAMED, "Same-store sales decreased 2.8% compared to fiscal year 2023, on lower traffic."))
    assert r == {("comp", "", "2025"): -0.028}


def test_quarters_outlooks_and_stacked_growth_are_not_the_years_figure() -> None:
    html = page(
        NAMED,
        "Same-store sales increased 4.1% compared to fiscal year 2023 in the fourth quarter.",
        "We expect same-store sales increased 3.0% compared to fiscal year 2023.",
        "Same-store sales increased 11.3% compared to fiscal year 2023 on a two-year stack basis.",
        "Open-only comp store sales for fiscal 2024 increased 14%.",
    )
    assert got(html) == {}


def test_two_different_figures_for_one_year_use_neither() -> None:
    other = table(["", "2024", "2023"], ["Comparable sales change", "9.9%", "(3.7)%"])
    read = sd.read(page(NAMED, COMPS, other), "retail", DOC)
    ends = {f.end for f in read.figures if f.key == "comp"}
    assert "2025-02-01" not in ends and "2024-02-03" in ends
    assert any("different figures" in x for x in read.left_out)


def test_an_industry_without_store_tables_reads_nothing() -> None:
    assert sd.read(page(NAMED, COMPS), "saas", DOC).figures == []


def test_counts_space_traffic_and_ticket_given_in_sentences() -> None:
    figures = got(
        page(
            NAMED,
            "Acme operated 939, 914, and 890 warehouses worldwide at February 1, 2025, February 3, 2024, "
            "and January 28, 2023.",
            "At the end of 2024, we operated 292 warehouses outside of the U.S. (31% of all locations).",
            "At the end of 2024, our warehouses contained approximately 138.7 million square feet of "
            "operating floor space: 96.6 million in the U.S. and 42.1 million elsewhere.",
            "Comparable sales were positively impacted by increases of 5% in average ticket and about 3% "
            "in shopping frequency.",
        )
    )
    end = "2025"
    assert figures[("stores", "", end)] == 939  # not the 292 abroad
    assert figures[("sqft", "", end)] == 138.7
    assert figures[("ticket", "", end)] == 0.05 and figures[("traffic", "", end)] == 0.03


@pytest.mark.parametrize(
    "text",
    [
        "Comparable sales increased 5% and were positively impacted by an increase in shopping "
        "frequency, partially offset by a slight decrease in average ticket.",
        "Comparable sales for the quarter reflected increases of 5% in average ticket and 3% in traffic.",
        "We operated 292 warehouses outside of the U.S.",
        "Square feet of distribution facilities were 33.6 million.",
    ],
)
def test_words_without_a_whole_company_figure_give_nothing(text: str) -> None:
    figures = got(page(NAMED, text))
    assert not {k[0] for k in figures} & {"traffic", "ticket", "stores", "sqft"}


def test_a_warehouse_clubs_own_wording_is_read_and_its_partial_figures_are_not() -> None:
    figures = got(
        page(
            NAMED,
            table(
                ["", "Fiscal Year Ended February 1, 2025", "Fiscal Year Ended February 3, 2024"],
                ["Total clubs at end of period", "250", "243"],
                ["Comparable club sales (b)", "2.5%", "(1.0)%"],
                ["Merchandise comparable club sales (b)", "2.8%", "1.7%"],
                ["Gasoline comparable sales", "(1.6)%", "0.4%"],
            ),
        )
    )
    assert figures[("comp", "", "2025")] == 0.025 and figures[("comp", "", "2024")] == -0.01
    assert figures[("stores", "", "2025")] == 250
    assert not set(figures.values()) & {0.028, 0.017, -0.016, 0.004}


@pytest.mark.parametrize(
    ("head", "printed", "want"),
    [
        ("(Amounts in thousands)", "2,646", 2.646),
        ("(dollars in millions)", "248,278", 248.278),
        ("(dollars in millions)", "241", 241.0),
        ("", "2,646", None),  # thousands or millions? not said, and too large for millions: left out
    ],
)
def test_square_feet_take_the_stated_unit(head: str, printed: str, want: float | None) -> None:
    row = ["Warehouse club sales floor square feet at period end", printed, printed]
    figures = got(page(NAMED, table([head, "2024", "2023"], row)))
    assert figures.get(("sqft", "", "2025")) == want
