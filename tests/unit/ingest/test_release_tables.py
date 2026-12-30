"""The earnings-release statement reader (erw.ingest.release_tables): a release row becomes a fact only
when a comparative column equals a figure the company has filed. Synthetic release, no network."""

from __future__ import annotations

from typing import Any

from erw.agents.stage3_history import _fact_row
from erw.ingest import release_tables as rt
from erw.ingest.xbrl import calendar, extract

from . import release_fixture as fx


def setup(cf: dict[str, Any] | None = None) -> tuple[rt.Filed, rt.Calendar]:
    cf = cf or fx.companyfacts()
    rows = [_fact_row(f) for f in extract(cf, years=5, quarters=8)]
    fy, q = calendar(cf, years=5, quarters=8)
    return rt.filed(rows, cf), rt.Calendar(tuple(fy), tuple(q))


def read(html: str, known: rt.Filed, cal: rt.Calendar) -> tuple[dict[tuple[str, str], float], rt.TieResult]:
    period, _closes = rt.report_period(html, cal)
    res = rt.tie(rt.fin_tables(html, cal), known, period.end if period else "")
    rows = rt.fact_rows(res, known, "8-K x filed 2026-01-28", "https://example.test/ex991.htm")
    assert all(rt.MARK in r["source"] and r["status"] == "approved" for r in rows)
    return {
        (r["line_item"], r["period"].split(" ")[0] + " " + r["period"][-10:]): r["value"] for r in rows
    }, res


def test_the_release_names_its_period_and_that_it_closes_the_year():
    known, cal = setup()
    period, closes = rt.report_period(fx.release(), cal)
    assert period is not None and (period.kind, period.end, closes) == ("Q", "2025-12-31", True)


def test_rows_tied_to_filed_figures_become_facts_for_the_new_periods_only():
    known, cal = setup()
    got, _res = read(fx.release(), known, cal)
    assert got[("revenue", "3M 2025-12-31")] == 280.0
    assert got[("revenue", "FY 2025-12-31")] == 1030.0
    assert got[("net_income", "FY 2025-12-31")] == 125.0
    assert got[("total_assets", "at 2025-12-31")] == 1250.0
    assert got[("cash", "at 2025-12-31")] == 230.0
    # the comparison columns (2024) are what the filings already say: never proposed again
    assert not [k for k in got if k[1].endswith("2024-12-31")]


def test_the_new_quarter_starts_the_day_after_the_filed_one():
    known, cal = setup()
    period, _ = rt.report_period(fx.release(), cal)
    res = rt.tie(rt.fin_tables(fx.release(), cal), known, period.end)
    rows = rt.fact_rows(res, known, "8-K x", "")
    q4 = next(r for r in rows if r["line_item"] == "revenue" and r["period"].startswith("3M"))
    fy = next(r for r in rows if r["line_item"] == "revenue" and r["period"].startswith("FY"))
    assert q4["period"] == "3M 2025-10-01..2025-12-31" and fy["period"] == "FY 2025-01-01..2025-12-31"
    assert q4["unit"] == "USD" and q4["scale"] == 1_000_000


def test_a_row_the_release_recast_is_left_out_and_said():
    """The filings say cost of revenue was 400 in 2024; the release prints 395. Which line the row is
    cannot be proved by its figures, so nothing is read from it."""
    known, cal = setup()
    got, res = read(fx.release(), known, cal)
    assert not [k for k in got if k[0] == "cogs"]
    assert any("Cost of revenue" in x and "as filed" in x for x in res.left_out)


def test_a_figure_that_equals_two_filed_lines_is_left_out():
    cf = fx.companyfacts(
        OperatingIncomeLoss=fx.flow("Operating income", 80, 100, (22, 24, 26), (28, 30, 32)),
    )  # the same figures as net income in every period
    known, cal = setup(cf)
    income = fx.table(
        [
            ["", ("Three Months Ended", 2), ("Twelve Months Ended", 2)],
            ["", "December 31, 2025", "December 31, 2024", "December 31, 2025", "December 31, 2024"],
            ["Result for the period", "35", "28", "125", "100"],
        ]
    )
    got, res = read(fx.release(income=income), known, cal)
    assert not [k for k in got if k[0] in ("net_income", "operating_income")]
    assert any("Result for the period" in x and "2 filed lines" in x for x in res.left_out)


def test_nothing_is_new_once_the_filing_covers_the_period():
    cf = fx.companyfacts()
    cf["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(
        {
            "start": "2025-01-01",
            "end": "2025-12-31",
            "val": 1030e6,
            "form": "10-K",
            "accn": "a",
            "filed": "2026-02-20",
        }
    )
    known, cal = setup(cf)
    got, _res = read(fx.release(), known, cal)
    assert got == {}


def test_rows_with_one_label_are_added_up_when_the_filed_line_is_their_sum():
    cf = fx.companyfacts(LongTermDebt=fx.stock("Debt", 500, 600, 600))
    known, cal = setup(cf)
    balance = fx.table(
        [
            ["", "December 31, 2025", "December 31, 2024"],
            ["Debt", "150", "100"],  # current portion
            ["Total assets", "1,250", "1,100"],
            ["Debt", "440", "500"],  # long-term
        ]
    )
    html = fx.release().replace(fx.BALANCE, balance)
    got, _res = read(html, known, cal)
    assert got[("debt", "at 2025-12-31")] == 590.0


def test_a_release_without_statements_gives_no_fact():
    known, cal = setup()
    html = "<html><body><p>Acme announces results for the quarter ended December 31, 2025.</p></body></html>"
    res = rt.tie(rt.fin_tables(html, cal), known, "2025-12-31")
    assert rt.fact_rows(res, known, "8-K x", "") == [] and res.left_out == []


def test_quarter_columns_under_a_year_are_dated():
    """Operating statistics by quarter: a year over "1st Qtr | 2nd Qtr | 3rd Qtr | 4th Qtr | Year"."""
    _known, cal = setup()
    html = fx.table(
        [
            ["Volumes"],
            ["", ("2024", 5)],
            ["", "1st Qtr", "2nd Qtr", "3rd Qtr", "4th Qtr", "Year"],
            ["Total", "10", "11", "12", "13", "46"],
        ]
    )
    (t,) = [rt.fin_table(b, "", cal) for b in rt.blocks(html) if b.kind != "text"]
    assert t is not None
    assert [(p.kind, p.end) for p in t.columns if p] == [
        ("Q", "2024-03-31"),
        ("Q", "2024-06-30"),
        ("Q", "2024-09-30"),
        ("Q", "2024-12-31"),
        ("FY", "2024-12-31"),
    ]
