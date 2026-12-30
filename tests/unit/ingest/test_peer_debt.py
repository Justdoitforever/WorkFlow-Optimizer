"""A peer's debt for its enterprise value: read from the total, else from its parts, and never taken as zero
when the balance sheet has borrowings that none of the tags read. Made-up companies."""

from __future__ import annotations

from typing import Any

import pytest

from erw.ingest.peer_fundamentals import fundamentals

END = "2025-12-31"


def _facts(**debt: float) -> dict[str, Any]:
    base = {"form": "10-K", "fp": "FY", "end": END, "filed": "2026-02-10", "accn": "a"}
    gaap: dict[str, Any] = {
        "Revenues": {"units": {"USD": [{**base, "start": "2025-01-01", "val": 1000e6}]}},
        "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [{**base, "val": 100e6}]}},
    }
    for tag, v in debt.items():
        gaap[tag] = {"units": {"USD": [{**base, "val": v * 1e6}]}}
    return {"facts": {"us-gaap": gaap}}


@pytest.mark.parametrize(
    ("debt", "want"),
    [
        ({"LongTermDebt": 500.0, "LongTermDebtNoncurrent": 450.0}, 500.0),
        ({"DebtAndCapitalLeaseObligations": 700.0}, 700.0),
        ({"LongTermDebtNoncurrent": 450.0, "LongTermDebtCurrent": 50.0}, 500.0),
        ({"LongTermDebtAndCapitalLeaseObligations": 400.0, "DebtCurrent": 80.0}, 480.0),
        ({"DebtInstrumentCarryingAmount": 300.0}, 300.0),
    ],
)
def test_debt_is_the_filed_total_or_the_sum_of_its_parts(debt: dict[str, float], want: float) -> None:
    row = fundamentals(_facts(**debt))
    assert row and row["debt"] == want and row["net_debt"] == want - 100.0


def test_debt_that_cannot_be_totalled_is_not_read_as_no_debt() -> None:
    row = fundamentals(_facts(DebtCurrent=80.0, SecuredDebt=300.0))
    assert row and row["debt"] is None and row["net_debt"] is None


def test_a_company_with_no_borrowings_has_net_cash() -> None:
    row = fundamentals(_facts(AvailableForSaleSecuritiesDebtSecurities=900.0))  # an investment, not debt
    assert row and row["debt"] is None and row["net_debt"] == -100.0
