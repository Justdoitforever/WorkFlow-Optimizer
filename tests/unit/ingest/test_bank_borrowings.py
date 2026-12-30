"""Short-term borrowings are current debt only on a balance sheet split into current and noncurrent: a bank
funds itself with them, and they are never the whole of its debt. Made-up companies."""

from __future__ import annotations

from typing import Any

from erw.ingest import sec_bridge, xbrl

END = "2025-12-31"


def _company(**balances: float) -> dict[str, Any]:
    base = {"form": "10-K", "fp": "FY", "fy": 2025, "end": END, "filed": "2026-02-10", "accn": "0-26-1"}
    gaap: dict[str, Any] = {
        "Revenues": {"units": {"USD": [{**base, "start": "2025-01-01", "val": 1000e6}]}},
        "StockholdersEquity": {"units": {"USD": [{**base, "val": 400e6}]}},
        "Assets": {"units": {"USD": [{**base, "val": 5000e6}]}},
    }
    for tag, v in balances.items():
        gaap[tag] = {"units": {"USD": [{**base, "val": v * 1e6}]}}
    return {"cik": 1, "facts": {"us-gaap": gaap}}


def _current_debt(cf: dict[str, Any]) -> list[float]:
    return [f.value for f in xbrl.extract(cf) if f.key == "current_debt"]


def test_a_bank_has_no_current_debt_and_no_debt_total_from_its_funding() -> None:
    bank = _company(ShortTermBorrowings=700.0, Deposits=3000.0)
    assert _current_debt(bank) == []
    assert "debt" not in sec_bridge.latest_balances(bank)


def test_a_company_with_current_liabilities_keeps_them_as_current_debt() -> None:
    maker = _company(ShortTermBorrowings=70.0, LongTermDebtNoncurrent=300.0, LiabilitiesCurrent=500.0)
    assert _current_debt(maker) == [70e6]
    assert sec_bridge.latest_balances(maker)["debt"]["value"] == 370.0
