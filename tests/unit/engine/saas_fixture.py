"""SaaS Stage 3 facts from fixtures, the way the Stage 3 agent and the analyst file them.

* ``companyfacts_<t>_saas.json``: SEC companyfacts trimmed to the concepts the standard extract and the SaaS
  template read (the standard lines: revenue, costs, balance sheet, cash flow, shares).
* ``company_lines_<t>.json``: the company's own lines from its latest 10-K (``erw.ingest.company_lines``,
  read from EDGAR once): revenue and cost of revenue by type (subscription / services members), S&M,
  G&A, deferred revenue current and non-current, RPO, capitalised software.
* ``KPIS``: the operating measures each 10-K states in its MD&A, entered as the analyst enters them in the
  Segments & KPIs tab (ARR, net revenue retention, current RPO, customers), with the 10-K as the source.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from erw.agents.stage3_history import _fact_row
from erw.ingest.xbrl import extract

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "sec"

# (line, label, unit, style, {date: value}, source): $ millions for money, fractions for rates
KPIS: dict[str, list[tuple[str, str, str, str, dict[str, float], str]]] = {
    "crwd": [
        (
            "kpi.annual_recurring_revenue",
            "Annual recurring revenue",
            "USD",
            "item",
            {
                "2022-01-31": 1731.342,
                "2023-01-31": 2559.694,
                "2024-01-31": 3435.150,
                "2025-01-31": 4241.838,
                "2026-01-31": 5252.751,
            },
            "CrowdStrike 10-K FY2026-FY2023, MD&A Key Metrics: Annual recurring revenue ($000)",
        ),
        (
            "kpi.dollar_based_net_retention_rate",
            "Dollar-based net retention rate",
            "pure",
            "ratio",
            {"2026-01-31": 1.15},
            "CrowdStrike 10-K FY2026, Business: 115% dollar-based net retention rate as of January 31, 2026",
        ),
    ],
    "snow": [
        (
            "kpi.net_revenue_retention_rate",
            "Net revenue retention rate",
            "pure",
            "ratio",
            {"2023-01-31": 1.58, "2024-01-31": 1.31, "2025-01-31": 1.26, "2026-01-31": 1.25},
            "Snowflake 10-K FY2026-FY2024, Key Business Metrics: net revenue retention rate",
        ),
        (
            "kpi.total_customers",
            "Total customers",
            "count",
            "item",
            {"2025-01-31": 10996, "2026-01-31": 13328},
            "Snowflake 10-K FY2026, Overview: 13,328 total customers, from 10,996 as of January 31, 2025",
        ),
        (
            "kpi.customers_over_1m",
            "Customers with trailing 12-month product revenue greater than $1 million",
            "count",
            "item",
            {"2025-01-31": 576, "2026-01-31": 733},
            "Snowflake 10-K FY2026, Overview",
        ),
    ],
    "crm": [
        (
            "kpi.current_remaining_performance_obligation",
            "Current remaining performance obligation",
            "USD",
            "item",
            {"2024-01-31": 27600.0, "2025-01-31": 30200.0, "2026-01-31": 35100.0},
            "Salesforce 10-K FY2026-FY2024, Overview: current remaining performance obligation",
        ),
    ],
    "adbe": [
        (
            "kpi.total_adobe_arr",
            "Total Adobe ARR",
            "USD",
            "item",
            {"2025-11-28": 25200.0},
            "Adobe 10-K FY2025, MD&A: Total Adobe ARR grew to $25.20 billion exiting fiscal 2025",
        ),
    ],
}


def companyfacts(ticker: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        (FIXTURES / f"companyfacts_{ticker}_saas.json").read_text(encoding="utf-8")
    )
    return data


def company_lines(ticker: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads(
        (FIXTURES / f"company_lines_{ticker}.json").read_text(encoding="utf-8")
    )
    return rows


def kpi_facts(ticker: str) -> list[dict[str, Any]]:
    out = []
    for line, label, unit, style, values, source in KPIS.get(ticker, []):
        for date, v in values.items():
            money = unit == "USD"
            out.append(
                {
                    "line_item": line,
                    "line_label": label,
                    "statement": "segments",
                    "period": f"at {date}",
                    "value": v,
                    "unit": unit,
                    "scale": 1_000_000 if money else 1,
                    "style": style,
                    "source": source,
                    "status": "approved",
                }
            )
    return out


def saas_facts(ticker: str, kpis: bool = True, years: int = 5) -> list[dict[str, Any]]:
    """Stage 3 facts: the standard extract, the 10-K's company lines and (optionally) the KPI lines."""
    facts = [_fact_row(f) for f in extract(companyfacts(ticker), years=years, quarters=4)]
    facts += company_lines(ticker)
    if kpis:
        facts += kpi_facts(ticker)
    return facts
