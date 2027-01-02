"""Which years have 53 weeks, from the reported year ends alone (erw.engine.fiscal_calendar)."""

from __future__ import annotations

import pytest

from erw.engine import fiscal_calendar as fc

NEAREST_SAT = ["2021-01-30", "2022-01-29", "2023-01-28", "2024-02-03", "2025-02-01", "2026-01-31"]
NEAREST_SUN_AUG = ["2022-08-28", "2023-09-03", "2024-09-01", "2025-08-31"]


@pytest.mark.parametrize(
    ("ends", "text", "long_ahead"),
    [
        (NEAREST_SAT, "the Saturday nearest the end of January", "2029-02-03"),
        (NEAREST_SUN_AUG, "the Sunday nearest the end of August", "2028-09-03"),
    ],
)
def test_the_rule_and_the_next_long_year(ends: list[str], text: str, long_ahead: str) -> None:
    cal = fc.build(ends, 5)
    assert cal.rule.text == text
    assert [e for e, w in cal.ahead if w == 53] == [long_ahead]


def test_a_calendar_year_end_has_no_long_year() -> None:
    cal = fc.build([f"{y}-01-31" for y in range(2020, 2026)], 5)
    assert cal.rule.kind == "calendar" and cal.ahead == () and 53 not in cal.weeks.values()


@pytest.mark.parametrize(
    "ends", [NEAREST_SAT[:2], ["2022-01-29", "2023-01-27", "2024-02-03", "2025-02-02"], []]
)
def test_no_rule_means_no_long_year_ahead_and_a_reason(ends: list[str]) -> None:
    cal = fc.build(ends, 5)
    assert cal.ahead == () and cal.rule.text == "" and cal.rule.why


def test_the_extra_week_is_the_companys_figure_when_it_is_plausible() -> None:
    cal = fc.build(NEAREST_SAT)
    share, how = fc.week_share(cal, "2024-02-03", 107_000.0, 1_700.0)
    assert share == pytest.approx(1_700 / 105_300) and "company's figure" in how
    # a figure that cannot be one week (a quarter's sales) is not used
    assert fc.week_share(cal, "2024-02-03", 107_000.0, 30_000.0)[0] == pytest.approx(1 / 52)
    assert fc.week_share(cal, "2025-02-01", 107_000.0, 1_700.0) == (0.0, "")
