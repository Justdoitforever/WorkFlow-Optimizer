"""The method's track record (erw.engine.track_record) and its reasonableness flag: an internal check.

The record comes from the back-test; it is shown beside the run's cases and flags cases narrower than the
method has typically missed by. It never changes a number, never reaches the report, and says nothing
when there is no record or too few forecasts behind a figure.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from erw.engine import sanity
from erw.engine import track_record as tr


def _result(industry: str, misses: list[tuple[float, float]], ticker: str = "T") -> dict[str, Any]:
    """A back-test result: per year ahead (revenue miss, margin miss in points) against a forecast of
    100 revenue at a 20% margin."""
    rows = []
    for h, (rev, pts) in enumerate(misses, start=1):
        rows.append(
            {
                "horizon": h,
                "revenue": {"forecast": 100.0, "actual": 100.0 * (1 + rev)},
                "operating_margin": {"forecast": 0.20, "actual": 0.20 + pts},
            }
        )
    return {"ticker": ticker, "cutoff": "2020-12-31", "industry": industry, "scored": rows}


def _record(n_retail: int = 25, n_other: int = 5) -> dict[str, Any]:
    results = [_result("retail", [(0.04, 0.01), (0.10, 0.03)], f"R{i}") for i in range(n_retail)]
    results += [_result("utilities", [(-0.02, -0.02), (-0.30, -0.06)], f"U{i}") for i in range(n_other)]
    return tr.build(results, "2027-01-02")


def _forecast(down: float, up: float, margin_gap: float = 0.05) -> dict[str, Any]:
    """Statements with revenue 100 in each of two forecast years and cases ``down`` / ``up`` from base."""

    def st(rev: float, margin: float) -> dict[str, Any]:
        return {
            "periods": ["FY2026A", "FY2027E", "FY2028E"],
            "income_statement": {
                "revenue": [100.0, rev, rev],
                "operating_income": [20.0, rev * margin, rev * margin],
            },
        }

    return {
        "statements": {
            "base": st(100.0, 0.20),
            "downside": st(100.0 * (1 + down), 0.20 - margin_gap),
            "upside": st(100.0 * (1 + up), 0.20 + margin_gap),
        }
    }


def test_build_keeps_the_median_and_upper_quartile_miss_by_years_ahead() -> None:
    rec = _record()
    assert rec["forecasts"] == 30 and rec["companies"] == 30 and rec["cutoffs"] == ["2020-12-31"]
    assert rec["groups"]["retail"]["revenue"]["2"] == {"n": 25, "median": 0.1, "p75": 0.1, "above": 1.0}
    everyone = rec["groups"]["all"]["revenue"]["2"]
    assert everyone["n"] == 30 and everyone["median"] == 0.1 and everyone["p75"] == 0.1
    assert rec["groups"]["utilities"]["operating_margin"]["1"]["median"] == 0.02


def test_the_miss_is_measured_from_the_forecast_like_a_case_from_base() -> None:
    assert round(tr.miss("revenue", 100.0, 110.0) or 0, 6) == 0.1
    assert round(tr.miss("operating_margin", 0.20, 0.17) or 0, 6) == -0.03
    assert tr.miss("revenue", 0.0, 10.0) is None and tr.miss("revenue", None, 10.0) is None
    assert tr.miss("net_income", -5.0, 10.0) is None  # a share of a loss says nothing


def test_an_industry_with_too_few_forecasts_uses_all_industries_and_says_so() -> None:
    rec = _record()
    own, src = tr.cell(rec, "retail", "revenue", 2)
    assert own and src == "retail" and own["n"] == 25
    pooled, src = tr.cell(rec, "utilities", "revenue", 2)
    assert pooled and src == tr.ALL and pooled["n"] == 30
    assert tr.cell(rec, "retail", "revenue", 4) == (None, "")  # no forecast that far ahead: nothing


def test_too_few_forecasts_in_all_gives_no_figure_at_all() -> None:
    rec = _record(n_retail=10, n_other=5)
    assert tr.cell(rec, "retail", "revenue", 1) == (None, "")
    got = tr.compare(_forecast(-0.01, 0.01), rec, "retail")
    assert got["rows"] == []
    result = sanity.review(_forecast(-0.01, 0.01), track_group="retail", track=rec)
    assert not [f for f in result.flags if f.group == sanity.TRACK]


def test_compare_sets_the_cases_beside_the_record() -> None:
    got = tr.compare(_forecast(-0.08, 0.04), _record(), "retail")
    rev = next(r for r in got["rows"] if r["metric"] == "revenue")
    y2 = rev["years"][1]
    assert y2["period"] == "FY2028E" and y2["horizon"] == 2 and y2["median"] == 0.1 and y2["from"] == "retail"
    assert round(y2["down"], 4) == -0.08 and round(y2["up"], 4) == 0.04 and round(y2["half"], 4) == 0.06
    margin = next(r for r in got["rows"] if r["metric"] == "operating_margin")
    assert round(margin["years"][0]["half"], 4) == 0.05 and margin["unit"] == "pts"
    assert "25 forecasts" not in got["sample"] and "30 forecasts of 30 companies" in got["sample"]


def test_cases_narrower_than_the_typical_miss_are_flagged_once_per_measure() -> None:
    result = sanity.review(_forecast(-0.03, 0.03, margin_gap=0.05), track_group="retail", track=_record())
    flags = [f for f in result.flags if f.group == sanity.TRACK]
    assert [f.id for f in flags] == ["track.revenue"]  # the margin cases (5 points) are wide enough
    f = flags[0]
    assert f.period == "FY2028E" and f.stage == 4  # year 2 falls shortest: 3% against a 10% typical miss
    assert "3% either side of base" in f.text and "typically missed by 10% 2 years ahead" in f.text
    assert "25 forecasts, this industry" in f.benchmark and "not used in the report" in f.source


def test_cases_as_wide_as_the_typical_miss_are_not_flagged() -> None:
    result = sanity.review(_forecast(-0.12, 0.10), track_group="retail", track=_record())
    assert not [f for f in result.flags if f.group == sanity.TRACK]
    assert result.track and result.track["rows"]  # the table is still there to read


def test_no_record_flags_nothing_and_says_why() -> None:
    result = sanity.review(_forecast(-0.01, 0.01), track_group="retail", track=None)
    assert not [f for f in result.flags if f.group == sanity.TRACK] and result.track is None
    assert any(u["group"] == sanity.TRACK for u in result.unavailable)


def test_a_record_that_cannot_be_read_is_reported_not_guessed(tmp_path: Path) -> None:
    assert tr.read(tmp_path / "none.json") == (None, "no back-test has been saved as a track record yet")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    rec, why = tr.read(bad)
    assert rec is None and "could not be read" in why
    old = tmp_path / "old.json"
    old.write_text(json.dumps({"version": 0, "groups": {}}), encoding="utf-8")
    rec, why = tr.read(old)
    assert rec is None and "format" in why


def test_a_missing_case_leaves_its_cell_empty_and_is_not_flagged() -> None:
    fc = _forecast(-0.01, 0.01)
    del fc["statements"]["upside"]
    got = tr.compare(fc, _record(), "retail")
    y = got["rows"][0]["years"][0]
    assert y["up"] is None and y["half"] is None and y["down"] is not None
    result = sanity.review(fc, track_group="retail", track=_record())
    assert not [f for f in result.flags if f.group == sanity.TRACK]


def test_the_flag_and_its_note_never_become_report_text() -> None:
    fc = _forecast(-0.03, 0.03)
    fc = sanity.with_note(fc, "track.revenue", "Regulated returns: steadier than the sample")
    result = sanity.review(fc, track_group="retail", track=_record())
    flag = result.flag("track.revenue")
    assert flag and flag.justified  # the reason is kept with the run
    assert sanity.support_sentence(flag) == ""


def test_the_shipped_record_reads_and_names_its_sample() -> None:
    rec, why = tr.read(tr.PATH)
    assert rec is not None, why
    assert rec["forecasts"] >= 100 and rec["companies"] >= 20 and rec["run"]
    c, src = tr.cell(rec, "", "revenue", 1)
    assert c and src == tr.ALL and 0 < c["median"] < c["p75"]
