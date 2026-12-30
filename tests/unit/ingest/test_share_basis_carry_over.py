"""A stock split recorded in Stage 3 has to reach the Stage 4 base year, its per-share drivers and the
Stage 5 share price. Where it has not, the run says what to do, and an old forecast cannot be approved
again on the old basis. Forward and reverse splits; invented figures; no network."""

from __future__ import annotations

from typing import Any

import pytest

from app.components import share_basis_notice
from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.engine import valuation as val
from erw.ingest import share_splits as ss

SWITCH, LAST_OLD = "2026-08-20", "2026-05-20"


def basis(k: float) -> dict[str, Any]:
    return {"splits": [ss.Split(k, SWITCH, LAST_OLD, ["two counts refiled"]).as_dict()]}


def fact(period: str, millions: float, status: str = "approved") -> dict[str, Any]:
    return {
        "line_item": "diluted_shares",
        "period": period,
        "value": millions,
        "scale": 1_000_000,
        "unit": "shares",
        "status": status,
    }


def history(fy: float, quarter: float, k: float | None = None) -> dict[str, Any]:
    facts = [
        fact("FY 2024-01-01..2024-12-31", fy * 0.98),
        fact("FY 2025-01-01..2025-12-31", fy),
        fact("3M 2026-04-01..2026-06-30", quarter),
    ]
    return {"facts": facts, **({"share_basis": basis(k)} if k else {})}


def forecast(shares: float, k: float | None = None, assumptions: list[Any] | None = None) -> dict[str, Any]:
    base: dict[str, Any] = {"label": "FY2025A", "fy_end": "2025-12-31", "diluted_shares": shares}
    if k:
        base |= {"share_basis_note": ss.note(basis(k)), "share_basis": basis(k)}
    return {"schedules": {"base": base}, "assumptions": assumptions or []}


def valuation(bridge: float, day: str = "2026-12-01") -> dict[str, Any]:
    price = {"value": 50.0, "date": day, "source": "test"}
    return {"inputs": {"bridge": {"diluted_shares": bridge}, "share_price": price}}


SPLITS = pytest.mark.parametrize("k", [4.0, 0.1, 1.5], ids=["4-for-1", "1-for-10 reverse", "3-for-2"])


@SPLITS
def test_a_run_made_before_splits_were_recorded_is_told_all_three_steps(k: float) -> None:
    gap = ss.carry_over(history(100, 102 * k), forecast(100), valuation(102 * k))
    assert gap and gap["certain"] is False  # the counts alone do not prove a split
    assert [s.split(":")[0] for s in gap["steps"]] == ["Stage 3", "Stage 4", "Stage 5"]


@SPLITS
def test_a_split_accepted_in_stage_3_and_not_carried_blocks_stage_4(k: float) -> None:
    hist, old, new = history(100 * k, 102 * k, k), forecast(100), forecast(100 * k, k)
    gap = ss.carry_over(hist, old)
    assert gap and gap["certain"] and [s.split(":")[0] for s in gap["steps"]] == ["Stage 4", "Stage 5"]
    stage = STAGES[StageId.FORECAST]
    inherited = {StageId.HISTORY.key: hist}
    assert any("share basis" in i for i in stage.approval_issues(old, inherited))
    assert not any("share basis" in i for i in stage.approval_issues(new, inherited))
    assert ss.carry_over(hist, new, valuation(103 * k)) is None


@SPLITS
def test_a_bridge_or_a_price_from_before_the_split_is_named(k: float) -> None:
    hist, new = history(100 * k, 102 * k, k), forecast(100 * k, k)
    gap = ss.carry_over(hist, new, valuation(100))
    assert gap and "bridge" in gap["problem"] and len(gap["steps"]) == 1
    gap = ss.carry_over(hist, new, valuation(103 * k, "2026-04-01"))
    assert gap and "dated 2026-04-01" in gap["problem"]
    # inside the window between the two filings the basis of a price is not known: nothing is claimed
    assert ss.carry_over(hist, new, valuation(103 * k, "2026-07-01")) is None


def test_two_splits_the_forecast_can_miss_only_the_later_one() -> None:
    hist = history(600, 610, 2.0)
    hist["share_basis"]["splits"].append(ss.Split(3.0, "2026-11-01", SWITCH).as_dict())
    assert "share basis" in ss.base_mismatch(hist, forecast(200)["schedules"]["base"])
    assert "share basis" in ss.base_mismatch(hist, forecast(100)["schedules"]["base"])
    assert ss.base_mismatch(hist, forecast(600)["schedules"]["base"]) == ""


def test_an_analysts_own_share_count_and_real_issuance_are_left_alone() -> None:
    hist = history(400, 408, 4.0)
    assert ss.base_mismatch(hist, forecast(430, 4.0)["schedules"]["base"]) == ""
    assert ss.carry_over(history(100, 112), forecast(100), valuation(115)) is None
    # a merger: the agent checked the filings and found no split, the analyst accepted that
    merged = {**history(100, 160), "share_basis": {"splits": [], "checked": "SEC XBRL company facts"}}
    assert ss.carry_over(merged, forecast(100)) is None


def test_a_rejected_share_count_is_not_read() -> None:
    hist = history(100, 102)
    hist["facts"].append(fact("3M 2026-07-01..2026-09-30", 408, status="rejected"))
    assert ss.carry_over(hist, forecast(100)) is None


@SPLITS
def test_a_buyback_price_from_before_the_split_moves_with_it_once(k: float) -> None:
    def row(day: str) -> dict[str, Any]:
        return {
            "driver": "buyback_price",
            "case": "base",
            "values": {"FY2026E": 200.0},
            "method": f"Share price $190.00 ({day}, source) grown with the case's revenue",
        }

    typed = {"driver": "buyback_price", "case": "upside", "values": {"FY2026E": 9.0}, "method": "Analyst"}
    p = ss.restate_drivers(forecast(100 * k, k, [row("2026-03-02"), row("2026-12-01"), typed]))
    got = [a["values"]["FY2026E"] for a in p["assumptions"]]
    assert got == [pytest.approx(200 / k, abs=1e-4), 200.0, 9.0]
    assert ss.restate_drivers(p) == p


def test_a_split_read_as_issuance_does_not_stay_in_the_dilution_default() -> None:
    row = {
        "driver": "dilution_pct",
        "case": "base",
        "values": {"FY2026E": 0.05},
        "method": "3-yr net share change + 0.5%",
    }
    p = forecast(400, 4.0, [row, {**row, "case": "upside", "method": "Analyst input"}])
    p["schedules"]["base_rates"] = {"share_change": {"avg3": 0.01, "last": 0.01}}
    got = [a["values"]["FY2026E"] for a in ss.restate_drivers(p)["assumptions"]]
    assert got == [0.015, 0.05]


def test_stage_5_fails_a_share_price_from_before_the_split() -> None:
    assert ss.price_mismatch(ss.splits_of(basis(4.0)), {"value": 200.0, "date": "2026-03-02"})
    assert not ss.price_mismatch(ss.splits_of(basis(4.0)), {"value": 50.0, "date": "2026-12-01"})
    assert not ss.price_mismatch(ss.splits_of(basis(4.0)), {"value": 50.0})  # undated: nothing claimed
    tie = val.share_count_tie(valuation(400)["inputs"], forecast(100))
    assert tie and not tie[0] and "Stage 4" in tie[1]


def test_the_notice_shows_the_steps_and_goes_away() -> None:
    old = {StageId.HISTORY.key: history(100, 408), StageId.FORECAST.key: forecast(100)}
    shown = str(share_basis_notice.view(StageId.VALUATION, valuation(410), old))
    assert "What to do" in shown and "Stage 3" in shown
    now = {StageId.HISTORY.key: history(400, 408, 4.0), StageId.FORECAST.key: forecast(400, 4.0)}
    assert share_basis_notice.view(StageId.VALUATION, valuation(410), now) is None
    assert share_basis_notice.view(StageId.HISTORY, history(100, 408), {}) is not None
