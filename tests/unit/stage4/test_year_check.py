"""Stage 4: a warning when the year to date cannot be used and the annual forecast leaves quarters far from
the reported ones (dress rehearsal 2, gap 10: JPM's FY2026E implied a 40bn fourth quarter against about
52bn a quarter so far, with no warning)."""

from __future__ import annotations

from app.pages.stage4_forecast import warn_view
from erw.engine.quarters import year_check

BLOCK = {
    "fy": "FY2026",
    "period": "FY2026E",
    "quarters": {"Q1 FY2026": 51_000.0, "Q2 FY2026": 52_000.0, "Q3 FY2026": 54_000.0},
    "apply": False,
    "reason": "FY2026 year-to-date is not added to the annual figures: the quarters report "
    "RevenuesNetOfInterestExpense and the years Revenues. The year is set by the annual drivers.",
}


def test_year_check_warns_when_the_rest_of_the_year_is_far_from_the_reported_quarters():
    text = year_check(BLOCK, {"FY2026E": 197_400.0, "FY2027E": 205_000.0})
    assert "leaves 40,400 a quarter" in text and "52,333 a quarter so far" in text and "-23%" in text
    assert "rough check" in text and "FY2026E drivers" in text
    assert "(the quarters report RevenuesNetOfInterestExpense and the years Revenues)" in text
    payload = {"schedules": {"year_check": text}}
    assert "leaves 40,400" in str(warn_view(payload))


def test_no_warning_when_close_applied_or_unknown():
    assert year_check(BLOCK, {"FY2026E": 209_000.0}) == ""  # 52,000 left: in line
    assert year_check({**BLOCK, "apply": True}, {"FY2026E": 197_400.0}) == ""  # the year to date is used
    assert year_check(BLOCK, {}) == ""  # no annual forecast for the year
    assert year_check({**BLOCK, "quarters": {}}, {"FY2026E": 197_400.0}) == ""
