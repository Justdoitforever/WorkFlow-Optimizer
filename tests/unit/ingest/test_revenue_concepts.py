"""Revenue under every standard US GAAP revenue concept, including the ASC 606 "including assessed tax"
variant some filers use (a freight carrier or auto-auction operator would otherwise get no revenue, or a
history that stops when it switched concepts)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from erw.ingest.xbrl import extract

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "companyfacts_nvda.json"
REVENUE = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet")
INCLUDING = "RevenueFromContractWithCustomerIncludingAssessedTax"


def _revenue(facts: dict) -> dict[str, float]:
    return {f.period: f.value for f in extract(facts) if f.key == "revenue"}


def test_revenue_tagged_only_including_assessed_tax_is_read():
    original = json.loads(FIX.read_text(encoding="utf-8"))
    expected = _revenue(original)
    assert expected
    moved = copy.deepcopy(original)
    gaap = moved["facts"]["us-gaap"]
    gaap[INCLUDING] = gaap.pop("Revenues")  # the filer's only revenue concept
    for c in REVENUE[1:]:
        gaap.pop(c, None)
    got = {f.period: f for f in extract(moved) if f.key == "revenue"}
    assert {p: f.value for p, f in got.items()} == expected
    assert {f.concept for f in got.values()} == {f"us-gaap:{INCLUDING}"}


def test_a_switch_to_the_including_concept_keeps_the_history_continuous():
    original = json.loads(FIX.read_text(encoding="utf-8"))
    expected = _revenue(original)
    moved = copy.deepcopy(original)
    gaap = moved["facts"]["us-gaap"]
    rows = gaap.pop("Revenues")["units"]["USD"]
    for c in REVENUE[1:]:
        gaap.pop(c, None)
    latest = max(r["end"] for r in rows)
    cut = f"{int(latest[:4]) - 2}{latest[4:]}"
    # older periods under SalesRevenueNet, recent ones under the including-tax concept
    gaap["SalesRevenueNet"] = {"units": {"USD": [r for r in rows if r["end"] < cut]}}
    gaap[INCLUDING] = {"units": {"USD": [r for r in rows if r["end"] >= cut]}}
    assert _revenue(moved) == expected
