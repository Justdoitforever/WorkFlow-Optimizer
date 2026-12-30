"""Peers' share counts and EPS on today's share basis (erw.ingest.peer_fundamentals, erw.services.peer_data):
restated only when a filing confirms the split, and no price multiple when the basis is unclear. Synthetic
filings for an invented company; no network."""

from __future__ import annotations

import json
from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage5_valuation import peer_proposals
from erw.domain.models import StageId, StageInput
from erw.ingest import prices_tiingo
from erw.ingest.peer_fundamentals import fundamentals
from erw.ingest.sec import SecClient, SecError
from erw.services import peer_data
from tests.unit.ingest.test_share_splits import DIL, EPS, FY24, FY25, facts, row, split_company


def cover(cf: dict[str, Any], *rows: tuple[str, float, str]) -> dict[str, Any]:
    out = [{"end": e, "val": v, "filed": f, "form": "10-Q"} for e, v, f in rows]
    cf["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {"shares": out}}}
    return cf


def market(cf: dict[str, Any], monkeypatch, price: float = 30.0, splits: Any = None) -> dict[str, Any]:
    f = fundamentals(cf, "PEER", splits)
    assert f is not None
    monkeypatch.setattr(peer_data, "_price", lambda t: {"last": price, "last_date": "2026-06-01"})
    return {**f, "market": peer_data._market(f, "PEER")}


def unsplit(ratio: Any = None) -> dict[str, Any]:
    cf = facts(
        {DIL: [row(FY24, 100e6, "2025-02-20"), row(FY25, 102e6, "2026-02-20")]},
        {EPS: [row(FY24, 2.00, "2025-02-20"), row(FY25, 2.40, "2026-02-20")]},
        ratio,
    )
    return cover(cf, ("2026-02-10", 101e6, "2026-02-20"))


def test_a_split_after_the_last_annual_report_restates_every_year(monkeypatch) -> None:
    got = market(cover(split_company(), ("2026-04-28", 410e6, "2026-05-05")), monkeypatch)
    assert got["diluted_shares"] == pytest.approx(408) and got["eps"] == pytest.approx(0.60)
    assert [h["diluted_shares"] for h in got["history"]] == [400, 408]
    assert [h["eps"] for h in got["history"]] == pytest.approx([0.50, 0.60])
    assert got["shares"] == 410  # the cover page of the filing that restates is already on the new basis
    assert "4-for-1 stock split" in got["basis_note"] and "basis_unclear" not in got
    assert got["market"]["pe_ttm"] == pytest.approx(50)  # 30 / 0.60, not 30 / 2.40 = 12.5
    assert got["market"]["market_cap"] == pytest.approx(12_300)


def test_a_cover_page_filed_before_the_split_moves_too() -> None:
    f = fundamentals(cover(split_company(), ("2026-02-10", 101e6, "2026-02-20")))
    assert f is not None and f["shares"] == pytest.approx(404)


def test_no_split_changes_nothing(monkeypatch) -> None:
    got = market(unsplit(), monkeypatch)
    assert (got["diluted_shares"], got["eps"], got["shares"]) == (102, 2.40, 101)
    assert "basis_note" not in got and "basis_unclear" not in got
    assert got["market"]["pe_ttm"] == pytest.approx(12.5)


def test_a_split_only_the_price_source_lists_restates_nothing_and_stops_the_multiples(monkeypatch) -> None:
    got = market(unsplit(), monkeypatch, splits=[("2026-05-20", 4.0)])
    assert (got["diluted_shares"], got["eps"], got["shares"]) == (102, 2.40, 101)
    assert "2026-05-20" in got["market"]["note"] and "pe_ttm" not in got["market"]
    assert "market_cap" not in got["market"]
    # one older than the figures is in them already
    old = market(unsplit(), monkeypatch, splits=[("2021-05-20", 4.0)])
    assert old["market"]["pe_ttm"] == pytest.approx(12.5)


def test_a_split_tagged_but_not_restated_stops_the_multiples_unless_the_price_source_dates_it(
    monkeypatch,
) -> None:
    tag = [row("2026-02-20", 4.0, "2026-02-20")]
    got = market(unsplit(tag), monkeypatch)
    assert got["eps"] == 2.40 and "no filing confirms" in got["market"]["note"]
    both = market(unsplit(tag), monkeypatch, splits=[("2026-04-10", 4.0)])  # filing and price source agree
    assert both["eps"] == pytest.approx(0.60) and both["shares"] == pytest.approx(404)
    assert both["market"]["pe_ttm"] == pytest.approx(50)


def test_the_price_sources_splits_come_with_its_prices_and_a_failure_gives_none(
    monkeypatch, tmp_path
) -> None:
    from datetime import date, timedelta

    days = [(date.today() - timedelta(days=n)).isoformat() for n in (3, 2, 1)]
    body = [
        {"date": d, "close": c, "adjClose": c, "splitFactor": s}
        for d, c, s in zip(days, (100.0, 26.0, 27.0), (1.0, 4.0, 1.0), strict=True)
    ]
    monkeypatch.setenv(prices_tiingo.KEY_ENV, "test-key")
    monkeypatch.setattr(prices_tiingo, "_failed", {})
    got = prices_tiingo.splits("PEER", tmp_path, lambda url, key: json.dumps(body).encode())
    assert got == [(days[1], 4.0)]
    monkeypatch.setenv("ERW_PRICE_HISTORY", "1")

    def fail(ticker: str) -> Any:
        raise prices_tiingo.TiingoError("its request limit is reached", every=True)

    monkeypatch.setattr(prices_tiingo, "splits", fail)
    assert peer_data._price_splits("PEER") == []
    monkeypatch.setenv("ERW_PRICE_HISTORY", "0")
    monkeypatch.setattr(prices_tiingo, "splits", lambda t: [("2026-05-20", 4.0)])
    assert peer_data._price_splits("PEER") == []


def test_when_edgar_cannot_be_read_no_peer_row_is_made(tmp_path) -> None:
    class Down(SecClient):
        def __init__(self) -> None:
            self.cache_dir = tmp_path

        def companyfacts(self, cik: str) -> dict[str, Any]:  # type: ignore[override]
            raise SecError("timed out")

    with pytest.raises(SecError):
        peer_data.fetch("1", "PEER", Down())
    assert not (tmp_path / "peers").exists()


def test_a_run_with_the_old_peer_row_gets_the_restated_one() -> None:
    business = {"peers": [{"ticker": "PEER", "name": "Peer Co", "listed": True, "recognition": "data"}]}

    def ctx() -> AgentContext:
        return AgentContext("run_x", StageId.VALUATION, StageInput(inherited={"business": business}), {})

    old = {"ticker": "PEER", "fy_end": "2025-12-31", "priced": True, "eps": 2.4, "source": "SEC"}
    new = {
        **old,
        "eps": 0.6,
        "basis_checked": True,
        "basis_note": "shares and EPS restated for a 4-for-1 stock split",
    }
    asked = ctx()
    (p,) = peer_proposals(asked, {"peer_set": [old]}, lambda t: new)
    assert p.proposed_value[0]["eps"] == 0.6
    assert any("restated for a stock split: PEER" in n for n in asked.notes)
    assert peer_proposals(ctx(), {"peer_set": p.proposed_value}, lambda t: new) == []  # once
    assert peer_proposals(ctx(), {"peer_set": [old]}, lambda t: old) == []
    assert peer_proposals(ctx(), {"peer_set": [old]}, lambda t: None) == []  # not readable: kept
