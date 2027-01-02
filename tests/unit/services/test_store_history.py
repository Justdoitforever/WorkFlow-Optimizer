"""A retailer's store figures as of a date (erw.services.store_history), with a stub for SEC EDGAR."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from erw.ingest.sec import SecError
from erw.services import store_history as sh
from tests.unit.ingest.test_store_data import COMPS, NAMED, page

ENDS = ["2022-01-29", "2023-01-28", "2024-02-03", "2025-02-01"]
LATER = "Fiscal 2023 ended February 3, 2024."


class Client:
    """Two annual reports; ``fail`` names what cannot be read."""

    def __init__(self, folder: Path, fail: str = "") -> None:
        self.cache_dir = folder
        self.fail = fail

    def submissions(self, cik: str) -> dict[str, Any]:
        if self.fail == "list":
            raise SecError("403 Forbidden")
        return {
            "sic": "5331",
            "filings": {
                "recent": {
                    "form": ["10-K", "10-K"],
                    "filingDate": ["2025-03-20", "2024-03-20"],
                    "reportDate": ["2025-02-01", "2024-02-03"],
                    "accessionNumber": ["0000000001-25-000001", "0000000001-24-000001"],
                    "primaryDocument": ["new.htm", "old.htm"],
                    "items": ["", ""],
                }
            },
        }


@pytest.fixture
def pages(monkeypatch: pytest.MonkeyPatch) -> None:
    old = COMPS.replace("<td>2024</td><td>2023</td><td>2022</td>", "<td>2023</td><td>2022</td><td>2021</td>")
    text = {"new.htm": page(NAMED, COMPS), "old.htm": page(LATER, old.replace("1.5%", "(3.7)%", 1))}

    def get(client: Client, cik: str, acc: str, name: str) -> str:
        if client.fail == name:
            raise SecError("503 Service Unavailable")
        return text[name]

    monkeypatch.setattr(sh.er, "_get", get)


def test_nothing_filed_after_the_date_is_read(tmp_path: Path, pages: None) -> None:
    now = sh.read(Client(tmp_path), "1", "retail", ENDS, "Acme")  # type: ignore[arg-type]
    then = sh.read(Client(tmp_path), "1", "retail", ENDS, "Acme", "2024-12-31")  # type: ignore[arg-type]
    assert max(r["end"] for r in now.rows) == "2025-02-01"
    assert {d["filed"] for d in then.documents} == {"2024-03-20"}
    assert then.rows and max(r["end"] for r in then.rows) == "2024-02-03"


def test_an_unreadable_filing_list_gives_no_figure_and_says_so(tmp_path: Path, pages: None) -> None:
    got = sh.read(Client(tmp_path, "list"), "1", "retail", ENDS, "Acme")  # type: ignore[arg-type]
    assert got.rows == [] and "could not be read" in got.problems[0] and "403" in got.problems[0]


def test_an_unreadable_report_is_named_and_nothing_stands_in_for_it(tmp_path: Path, pages: None) -> None:
    got = sh.read(Client(tmp_path, "new.htm"), "1", "retail", ENDS, "Acme")  # type: ignore[arg-type]
    assert "2025-02-01" not in {r["end"] for r in got.rows}
    assert "10-K filed 2025-03-20 could not be read" in got.problems[0]


def test_lease_figures_are_the_last_year_ends_or_absent() -> None:
    def fact(end: str, val: float, start: str = "") -> dict[str, Any]:
        return {
            "end": end,
            "val": val,
            "form": "10-K",
            "filed": "2025-03-20",
            **({"start": start} if start else {}),
        }

    cf = {
        "facts": {
            "us-gaap": {
                "OperatingLeaseLiability": {
                    "units": {"USD": [fact("2025-02-01", 3e9), fact("2024-02-03", 2e9)]}
                },
                "OperatingLeaseCost": {
                    "units": {
                        "USD": [fact("2025-02-01", 1e8, "2024-11-03"), fact("2025-02-01", 4e8, "2024-02-04")]
                    }
                },
            }
        }
    }
    assert sh.leases(cf, ENDS) == {
        "end": "2025-02-01",
        "operating_liability": 3000.0,
        "operating_cost": 400.0,
    }
    assert sh.leases(cf, [*ENDS, "2026-01-31"]) == {}
