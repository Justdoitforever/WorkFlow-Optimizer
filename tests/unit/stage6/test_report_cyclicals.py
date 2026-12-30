"""Report text for companies outside software and banks (cyclicals rehearsal): figures keep their unit, the
reverse DCF is compared within one year, and our own wording is never tagged as a sourced fact."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from erw.domain.models import StageId
from erw.exhibits import catalog
from erw.exhibits import outlook as ol
from erw.ingest import name_check
from erw.services import scorecard as sc
from erw.services.report_draft import outlook, sections
from erw.services.report_draft.writer import third_person
from erw.services.report_quality import checks
from tests.unit.exhibits.test_exhibits import industrial
from tests.unit.stage6.test_report_draft import _draft

HELD = {
    "implied_growth_path": {"FY2026E": 0.178, "FY2027E": 0.031},
    "base_growth_path": {"FY2026E": 0.178, "FY2027E": 0.018},
    "held_periods": ["FY2026E"],
}


def _text(draft: Any) -> str:
    return "\n".join(str(x) for x in vars(draft).values())


def test_implied_growth_is_set_against_our_growth_in_the_same_year() -> None:
    assert sc.reverse_dcf_first_year({"reverse_dcf": HELD}) == ("FY2027E", 0.031, 0.018)
    inh = industrial()
    inh[StageId.VALUATION.key]["reverse_dcf"] = HELD  # type: ignore[index]
    text = _text(_draft(inh))
    assert "FY27E revenue growth of 3.1%, against 1.8% in our base case" in text
    assert "implies first-year" not in text


def test_a_path_without_years_or_a_path_that_was_not_found() -> None:
    assert sc.reverse_dcf_first_year({"reverse_dcf": {"implied_growth_path": [0.04]}}) == ("", 0.04, None)
    assert sc.reverse_dcf_first_year({"reverse_dcf": {"note": "outside the range"}}) is None


@pytest.mark.parametrize(
    ("row", "want"),
    [
        ({"value": 0.2, "low": 0.2, "high": 0.2, "unit": "pct"}, "revenue growth is 20.0%"),
        ({"value": 0.2, "low": 0.18, "high": 0.22, "unit": "pct"}, "revenue growth is 18.0% to 22.0%"),
        ({"value": 0.2}, "revenue growth is 20.0%"),
    ],
)
def test_guided_growth_is_a_percentage_not_dollars(row: dict[str, Any], want: str) -> None:
    got = sections._guidance_line(
        SimpleNamespace(),  # type: ignore[arg-type]
        [{"metric": "revenue_growth", "period": "Q4 FY2026", **row}],
    )
    assert got is not None and want in got[0] and "$" not in got[0]


def test_guided_revenue_in_dollars_still_reads_as_dollars() -> None:
    row = {"metric": "revenue", "period": "FY2026", "low": 1000.0, "high": 1100.0, "unit": "usd_m"}
    got = sections._guidance_line(SimpleNamespace(), [row])  # type: ignore[arg-type]
    assert got is not None and "FY26 revenue is $" in got[0]


def test_a_rate_filed_in_dollars_is_not_a_percentage() -> None:
    assert ol._unit({"kind": "ratio", "unit": "usd"}, []) == "usd"
    assert ol._unit({"kind": "ratio"}, []) == "pct"
    assert outlook.fmt(0.2074, "usd") == "$0.2074"
    assert outlook.fmt(12.5, "usd") == "$12.50"


def test_counts_filed_in_single_units_are_scaled() -> None:
    assert catalog._fmt_unit(246_145_000_000.0, "count") == "246.1bn"
    assert catalog._fmt_unit(2_500_000.0, "count") == "2.5m"
    assert catalog._fmt_unit(1234.0, "count") == "1,234.0"


@pytest.mark.parametrize("text", ["Ability of to insure against many", "Ability to insure against many"])
def test_a_title_with_words_missing_is_refused(text: str) -> None:
    assert name_check.problem(text, "title")


@pytest.mark.parametrize("text", ["Loss of key suppliers", "Failure to comply with regulation"])
def test_a_whole_title_is_kept(text: str) -> None:
    assert name_check.problem(text, "title") == ""


def test_cannot_is_not_conjugated() -> None:
    assert "cannot compete" in third_person("If we cannot compete, results suffer.", "Acme")


def test_own_history_counts_as_support_for_the_multiple() -> None:
    def target(kind: str) -> dict[str, Any]:
        return {"price_target": {"label": "EV/EBITDA", "multiple_source": {"kind": kind}}}

    assert checks._own_history_bands(target("own_history")) == ["EV/EBITDA"]
    assert checks._own_history_bands(target("dcf")) == []


def test_a_risk_no_document_names_is_a_judgment_not_a_sourced_fact(monkeypatch: Any) -> None:
    from erw.services.report_draft import risks as rk
    from erw.services.report_draft.writer import FACT, JUDGMENT

    said: list[tuple[str, str]] = []
    real = sections.Writer.say

    def say(self: Any, text: str, kind: str = FACT, *a: Any, **k: Any) -> Any:
        said.append((text, kind))
        return real(self, text, kind, *a, **k)

    monkeypatch.setattr(sections.Writer, "say", say)
    named = rk.Risk("Prices fall", "A filing says prices may fall", 3, 3, "", sources=["https://sec.gov/x"])
    ours = rk.Risk("Costs rise", "Costs per unit rise faster than prices", 3, 3, "")

    def built(*a: Any, **k: Any) -> Any:

        return [named, ours]

    monkeypatch.setattr(rk, "build", built)
    _draft(industrial())
    kinds = dict(said)
    assert kinds.get(ours.description) == JUDGMENT
    assert kinds.get(named.description) == FACT
