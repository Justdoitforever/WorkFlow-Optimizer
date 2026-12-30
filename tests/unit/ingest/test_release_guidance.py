"""The release guidance reader (erw.ingest.release_guidance): ranges, basis and period from the guidance
table and sentences of a release, in the shape of Stage 4's guidance_track. No network."""

from __future__ import annotations

from erw.ingest import release_guidance as rg
from erw.ingest import release_tables as rt
from erw.ingest.kpi_templates import template_by_id

from . import release_fixture as fx

CAL = rt.Calendar(("2023-12-31", "2024-12-31"), ("2025-03-31", "2025-06-30", "2025-09-30"))
Q3 = rt.Period("Q", "2025-09-30", "")


def rows(html: str, report: rt.Period | None = Q3, library=None) -> dict[tuple[str, str, str], tuple]:
    got = rg.read(html, CAL, report, library)
    return {(r["metric"], r["basis"], r["period"]): (r["low"], r["high"], r["unit"]) for r in got.rows}


def page(*parts: str) -> str:
    return "<html><body>" + "".join(parts) + "</body></html>"


def test_a_table_with_a_column_per_period():
    got = rows(fx.release())
    assert got[("revenue", "", "Q1 FY2026")] == (270.0, 276.0, "usd_m")
    assert got[("revenue", "", "FY2026")] == (1150.0, 1170.0, "usd_m")
    assert got[("eps", "non_gaap", "FY2026")] == (1.8, 1.9, "usd")
    assert got[("eps", "non_gaap", "Q1 FY2026")] == (0.4, 0.4, "usd")
    assert got[("operating_margin", "gaap", "FY2026")] == (0.22, 0.23, "pct")


def test_a_figure_without_its_scale_is_left_out_and_said():
    got = rg.read(fx.release(), CAL, Q3)
    assert not [r for r in got.rows if r["metric"] == "fcf"]
    assert any("Free cash flow" in x and "scale is not printed" in x for x in got.left_out)


def test_the_period_in_the_sentence_above_and_the_basis_inside_the_cell():
    html = page(
        "<p>The following table summarizes Acme’s first quarter FY2026 targets:</p>",
        fx.table(
            [
                ["Total revenue", "$7.30 billion to $7.35 billion"],
                ["Earnings per share1", "GAAP: $5.70 to $5.75", "Non-GAAP: $7.30 to $7.35"],
            ]
        ),
        "<p>1Targets assume non-GAAP operating margin of ~46.5% for first quarter FY2026.</p>",
    )
    got = rows(html)
    assert got == {
        ("revenue", "", "Q1 FY2026"): (7300.0, 7350.0, "usd_m"),
        ("eps", "gaap", "Q1 FY2026"): (5.7, 5.75, "usd"),
        ("eps", "non_gaap", "Q1 FY2026"): (7.3, 7.35, "usd"),
        ("operating_margin", "non_gaap", "Q1 FY2026"): (0.465, 0.465, "pct"),
    }


def test_a_label_and_its_figure_side_by_side_under_each_period():
    html = page(
        "<p>Financial Guidance1</p>",
        fx.table(
            [
                [("4Q25", 2), ("FY 2025", 2)],
                ["Total Revenue YoY (%)", "Approx. 20%", "Earnings Per Share", "$5.10 - $5.60"],
                ["Operating Margin", "7% - 9%", "Free Cash Flow ($B)", "Approx. $2.5"],
            ]
        ),
    )
    got = rows(html)
    assert got[("revenue_growth", "", "Q4 FY2025")] == (0.2, 0.2, "pct")
    assert got[("eps", "", "FY2025")] == (5.1, 5.6, "usd")
    assert got[("operating_margin", "", "Q4 FY2025")] == (0.07, 0.09, "pct")
    assert got[("fcf", "", "FY2025")] == (2500.0, 2500.0, "usd_m")


def test_a_guided_industry_measure_is_read_as_that_measure():
    html = page(
        "<p>Acme is providing the following guidance:</p>",
        fx.table(
            [["", "Full Year FY26 Guidance"], ["Annual recurring revenue", "$6,712.2 - $6,716.2 million"]]
        ),
    )
    got = rows(html, library=template_by_id("software_saas"))
    assert got == {("kpi.arr", "", "FY2026"): (6712.2, 6716.2, "usd_m")}
    assert rows(html) == {}  # without the industry's measures the label is not a line the model holds


def test_guidance_in_a_sentence_and_a_full_year_that_cannot_be_dated():
    s = "<p>Outlook for full-year EPS of $5.10 to $5.60 and free cash flow of approximately $2.5 billion.</p>"
    assert rows(page(s)) == {
        ("eps", "", "FY2025"): (5.1, 5.6, "usd"),
        ("fcf", "", "FY2025"): (2500.0, 2500.0, "usd_m"),
    }
    # a release that closes the year: "full-year" is this year or the next one, so it is not read
    assert rows(page(s), report=rt.Period("Q", "2025-12-31", "")) == {}


def test_a_table_whose_period_cannot_be_read_gives_nothing_and_says_so():
    html = page(
        "<p>Acme is providing the following guidance:</p>",
        fx.table([["Total revenue", "$270 - $276 million"]]),
    )
    got = rg.read(html, CAL, Q3)
    assert got.rows == [] and any("period could not be read" in x for x in got.left_out)


def test_results_tables_and_reconciliations_are_not_guidance():
    html = page(
        "<p>Condensed Consolidated Statements of Income</p>",
        fx.INCOME,
        "<p>Reconciliation of GAAP to Non-GAAP Financial Targets</p>",
        fx.table([["", "Fiscal Year 2026"], ["GAAP diluted net income per share", "$21.25"]]),
    )
    assert rg.read(html, CAL, Q3).rows == []
