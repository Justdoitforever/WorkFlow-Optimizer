"""A company that became a new SEC registrant keeps its history (erw.ingest.successor). Made-up companies."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from erw.ingest import sec, successor
from erw.ingest.filing import latest_filings
from erw.ingest.sec import SecClient, SecError, filing_url
from erw.ingest.xbrl import extract

NEW, OLD, OTHER = "0000000200", "0000000100", "0000000300"
JOINT = "0000000100-26-000009"
DAY = "2026-07-01"


def _sub(name: str, filings: list[tuple[str, str, str]], **extra: Any) -> dict[str, Any]:
    recent = {
        "accessionNumber": [f[0] for f in filings],
        "form": [f[1] for f in filings],
        "filingDate": [f[2] for f in filings],
        "primaryDocument": ["doc.htm" for _ in filings],
    }
    return {"name": name, "tickers": [], "filings": {"recent": recent}, **extra}


def _facts(values: dict[int, float], filed_offset: int = 1, accn: str = "o", factor: float = 1.0) -> dict:
    """Twelve balance-sheet and income concepts per year, so there is enough to compare."""
    gaap: dict[str, Any] = {}
    for k in range(6):
        for year, v in values.items():
            row = {
                "end": f"{year}-12-31",
                "val": v * (k + 1) * factor,
                "form": "10-K",
                "accn": f"{accn}-{year}",
                "filed": f"{year + filed_offset}-02-15",
            }
            gaap.setdefault("Assets" if k == 0 else f"Balance{k}", {}).setdefault("units", {}).setdefault(
                "USD", []
            ).append(row)
            flow = {**row, "start": f"{year}-01-01"}
            gaap.setdefault("Revenues" if k == 0 else f"Flow{k}", {}).setdefault("units", {}).setdefault(
                "USD", []
            ).append(flow)
    return {"cik": 0, "facts": {"us-gaap": gaap}}


def _client(tmp_path: Path, *, old_factor: float = 1.0, down: str = "", index: str = "") -> SecClient:
    new_facts = _facts({2025: 500.0}, accn="n")
    for body in new_facts["facts"]["us-gaap"].values():
        for r in body["units"]["USD"]:
            r.update(form="10-Q", filed="2026-08-03", accn=JOINT)
    pages: dict[str, Any] = {
        f"submissions/CIK{NEW}": _sub(
            "Acme Holdings Corp", [(JOINT, "10-Q", "2026-08-03"), ("0000000001-26-000001", "8-K12B", DAY)]
        ),
        f"submissions/CIK{OLD}": _sub(
            "Acme Corp",
            [
                ("0000000100-26-000010", "10-Q", "2026-11-01"),  # after the succession: not the company's
                (JOINT, "10-Q", "2026-08-03"),
                ("0000000100-26-000002", "10-K", "2026-02-15"),
                ("0000000100-25-000002", "10-K", "2025-02-15"),
            ],
        ),
        f"companyfacts/CIK{NEW}": new_facts,
        f"companyfacts/CIK{OLD}": _facts({2023: 300.0, 2024: 400.0, 2025: 500.0}, factor=old_factor),
        "-index.htm": index or f'<a href="/cgi-bin/browse-edgar?CIK={OLD}">x</a> <a href="?CIK={NEW}">y</a>',
        "doc.htm": "<p>Acme Holdings is the successor issuer.</p>",
    }

    def fetch(url: str, headers: dict[str, str]) -> bytes:
        if down and down in url:
            raise SecError("SEC returned HTTP 503")
        for key, body in pages.items():
            if key in url:
                return (body if isinstance(body, str) else json.dumps(body)).encode()
        raise SecError(f"SEC returned HTTP 404 for {url}")

    return SecClient("Test test@example.com", tmp_path, fetch=fetch, sleep=lambda s: None)


@pytest.fixture(autouse=True)
def _clean_owners(monkeypatch):
    monkeypatch.setattr(sec, "_FILED_BY", {})


def test_the_predecessors_years_and_filings_come_with_the_new_registrant(tmp_path):
    c = _client(tmp_path)
    facts = c.companyfacts(NEW)
    revenue = [f for f in extract(facts, years=5) if f.key == "revenue" and f.period_type == "FY"]
    assert [f.end[:4] for f in revenue] == ["2023", "2024", "2025"]
    sub = c.submissions(NEW)
    assert sub["predecessor"]["cik"] == OLD and "12 of 12" in sub["predecessor"]["evidence"]
    assert [a for a, _ in latest_filings(sub, ("10-K",), 5)] == [
        "0000000100-26-000002",
        "0000000100-25-000002",
    ]
    # what the old registrant files after the succession is not this company's report, a joint one is once
    assert "0000000100-26-000010" not in sub["filings"]["recent"]["accessionNumber"]
    assert sub["filings"]["recent"]["accessionNumber"].count(JOINT) == 1
    assert "Acme Corp" in [n["name"] for n in sub["formerNames"]]
    # EDGAR serves a filing's documents only under the CIK that filed it
    assert "/data/100/" in filing_url(NEW, "0000000100-25-000002", "doc.htm")
    assert "/data/200/" in filing_url(NEW, JOINT, "doc.htm")


def test_a_joint_filer_whose_figures_differ_is_not_the_predecessor(tmp_path):
    c = _client(tmp_path, old_factor=1.1)
    facts = c.companyfacts(NEW)
    assert "predecessor" not in facts and "history is incomplete" in facts["registrant_note"]
    assert facts["facts"] == c.own_companyfacts(NEW)["facts"]


def test_an_unreadable_filing_page_is_said_and_nothing_is_merged(tmp_path):
    c = _client(tmp_path, down="-index.htm")
    facts = c.companyfacts(NEW)
    assert "could not be read" in facts["registrant_note"] and "predecessor" not in facts
    assert "0000000100-26-000002" not in c.submissions(NEW)["filings"]["recent"]["accessionNumber"]


def test_figures_still_come_when_the_filing_list_cannot_be_read(tmp_path):
    c = _client(tmp_path, down="submissions/")
    facts = c.companyfacts(NEW)
    assert facts["facts"] == c.own_companyfacts(NEW)["facts"]
    assert "was not checked" in facts["registrant_note"] and "incomplete" not in facts["registrant_note"]


def test_a_company_that_never_changed_is_left_alone(tmp_path):
    c = _client(tmp_path)
    assert c.submissions(OLD) == c.own_submissions(OLD)
    assert c.companyfacts(OLD) == c.own_companyfacts(OLD)
    assert successor.find(c, OLD, c.own_submissions(OLD)) == (None, "")
