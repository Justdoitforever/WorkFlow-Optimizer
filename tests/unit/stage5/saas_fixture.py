"""SaaS companies for the Stage 5 software-valuation tests: Stage 3 facts from trimmed companyfacts
fixtures (CRWD, CRM, SNOW, ADBE: SEC EDGAR, 10-K from FY2019 and 10-Q from 2024), the general Stage 4
model with its default cases, the current-year quarters, and synthetic peer sets as the Stage 5 page
stores them (``inputs.target.peer_points``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from erw.agents.stage3_history import _fact_row
from erw.engine import forecast as fc
from erw.engine import quarters
from erw.engine.history import HistoryTable, base_rates, base_year, history_table
from erw.ingest.xbrl import calendar, extract

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "sec"
SIC = {"crwd": "7372", "crm": "7372", "snow": "7372", "adbe": "7372"}
PRICE = {"crwd": 480.0, "crm": 260.0, "snow": 220.0, "adbe": 340.0}
VALUATION_DATE = "2026-12-09"


def companyfacts(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"companyfacts_{name}.json").read_text(encoding="utf-8"))
    return data


def history(name: str) -> HistoryTable:
    """The Stage 3 history table the report reads (annual reported figures)."""
    return history_table([_fact_row(f) for f in extract(companyfacts(name), years=5, quarters=4)])


def forecast(name: str) -> dict[str, Any]:
    """The approved Stage 4 forecast (general model, default cases) with the current year's quarters."""
    cf = companyfacts(name)
    facts = [_fact_row(f) for f in extract(cf, years=5, quarters=4)]
    t = history_table(facts)
    base = base_year(t)
    assert base is not None
    rates = base_rates(t)
    fy_ends, _q = calendar(cf, 5, 4)
    block = quarters.current_year_block(facts, base, fy_ends)
    payload = {
        "schedules": {"base": base, "base_rates": rates, "current_year": block},
        "assumptions": fc.default_cases(base, rates, {"value": PRICE[name], "date": VALUATION_DATE}),
        "case_weights": {"base": 0.5, "upside": 0.25, "downside": 0.25},
    }
    return fc.recalc(payload)


def business(name: str) -> dict[str, Any]:
    return {"business_map": {"industry_sic": f"{SIC[name]} Services-Prepackaged Software"}}


# synthetic peers: (ticker, EV/NTM revenue, NTM growth, NTM FCF margin before SBC, EV/NTM FCF, SBC margin)
GROWTH_PEERS = [
    ("AAA", 18.0, 0.32, 0.30, 55.0, 0.20),
    ("BBB", 14.5, 0.26, 0.25, 52.0, 0.18),
    ("CCC", 11.0, 0.21, 0.22, 48.0, 0.16),
    ("DDD", 8.5, 0.16, 0.18, 44.0, 0.14),
    ("EEE", 6.0, 0.11, 0.25, 24.0, 0.10),
    ("FFF", 5.0, 0.08, 0.30, 17.0, 0.08),
    ("GGG", 4.0, 0.06, 0.28, 14.0, 0.07),
]


def peer_points(
    rows: list[tuple[str, float, float, float, float, float]] | None = None,
) -> list[dict[str, Any]]:
    src, as_of = "Bloomberg peers export", "2026-12-08"
    return [
        {
            "ticker": t,
            "ev_sales": evs,
            "ev_sales_basis": "NTM",
            "ev_fcf": evf,
            "ev_fcf_basis": "NTM",
            "growth_ntm": g,
            "fcf_margin": m,
            "fcf_margin_basis": "NTM",
            "sbc_margin": s,
            "source": src,
            "as_of": as_of,
        }
        for t, evs, g, m, evf, s in (rows or GROWTH_PEERS)
    ]
