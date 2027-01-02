"""The margin the model is built on starts at the latest reported level and moves to the normal level
(forecast.margin_path): no jump back to an average in the first year after the one in progress."""

from __future__ import annotations

from typing import Any

from erw.engine import forecast as fc


def _hist(*values: float) -> dict[str, Any]:
    years = [f"FY{2026 - len(values) + i}" for i in range(len(values))]
    last3 = values[-3:]
    return {
        "years": years,
        "by_year": dict(zip(years, values, strict=True)),
        "avg3": sum(last3) / len(last3),
        "last": values[-1],
        "min": min(values),
        "max": max(values),
    }


def test_the_margin_moves_from_the_latest_level_to_the_average_in_equal_steps() -> None:
    vals, how = fc.margin_path("gross_margin", {}, {"gross_margin": _hist(0.40, 0.42, 0.47)}, 5)
    assert vals == [0.47, 0.46, 0.45, 0.44, 0.43]
    assert how.startswith("Last year (FY2025)") and "3-yr average" in how


def test_a_margin_below_its_average_recovers_the_same_way() -> None:
    vals, _ = fc.margin_path("ebit_margin", {}, {"ebit_margin": _hist(0.20, 0.20, 0.08)}, 4)
    assert vals == [0.08, 0.1067, 0.1333, 0.16]


def test_a_steady_margin_or_one_without_history_stays_flat_and_says_how() -> None:
    vals, how = fc.margin_path("gross_margin", {}, {"gross_margin": _hist(0.45, 0.45, 0.45)}, 5)
    assert vals == [0.45] * 5 and how.startswith("3-yr average")
    vals, how = fc.margin_path("gross_margin", {}, {}, 3)
    assert vals == [fc.DEFAULTS["gross_margin"][0]] * 3  # nothing reported: the labelled default, flat


def test_the_path_stays_inside_the_limits_of_the_driver() -> None:
    vals, _ = fc.margin_path("ebit_margin", {}, {"ebit_margin": _hist(0.10, 0.10, -0.90)}, 3)
    assert vals[0] == fc.DEFAULTS["ebit_margin"][1]  # a loss beyond the floor starts at the floor


def test_the_proposed_cases_keep_their_margin_distance_along_the_path() -> None:
    base = {"periods": ["FY2026E", "FY2027E", "FY2028E"], "gross_profit": 47.0}
    rates = {"gross_margin": _hist(0.30, 0.42, 0.47), "revenue_growth": _hist(0.05, 0.05, 0.05)}
    rows = {
        a["case"]: list(a["values"].values())
        for a in fc.default_cases(base, rates)
        if a["driver"] == "gross_margin"
    }
    assert rows["base"][0] > rows["base"][1] > rows["base"][2]  # 47% moving to the 39.7% average
    assert all(u >= b >= d for u, b, d in zip(rows["upside"], rows["base"], rows["downside"], strict=True))
