"""An invented retailer: seven fiscal years ending on the Saturday nearest the end of January, one of them
of 53 weeks, with store figures in the shape Stage 3 stores them (``history.store_data``)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from erw.engine import forecast as fc
from erw.engine import retail_model as rm
from erw.engine.history import base_rates, base_year, history_table

ENDS = ["2020-02-01", "2021-01-30", "2022-01-29", "2023-01-28", "2024-02-03", "2025-02-01", "2026-01-31"]
LONG = "2024-02-03"  # 53 weeks
COMPS = [0.02, 0.06, 0.05, 0.01, -0.02, 0.01, 0.03]
STORES = [100.0, 104.0, 108.0, 112.0, 116.0, 120.0, 124.0]
WEEK = 1 / 52


def sales(split: bool = False) -> dict[str, dict[str, float]]:
    """Net sales per year end, in total and for two segments: comparable sales plus 3 points of new stores,
    and a 53rd week in the long year only."""
    out: dict[str, dict[str, float]] = {"": {}, "North": {}, "South": {}}
    north, south = 4000.0, 1000.0
    for i, e in enumerate(ENDS):
        if i:
            north *= 1 + COMPS[i] + 0.03
            south *= 1 + COMPS[i] + 0.03
        w = 1 + (WEEK if e == LONG else 0.0)
        out["North"][e], out["South"][e] = north * w, south * w
        out[""][e] = (north + south) * w
    return out


def facts(other: bool = True) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def put(item: str, period: str, value: float) -> None:
        rows.append(
            {
                "line_item": item,
                "period": period,
                "value": round(value, 4),
                "scale": 1_000_000,
                "unit": "USD",
                "status": "approved",
                "source": f"10-K; us-gaap:{item}",
            }
        )

    start = "2019-02-03"
    for e, s in sales()[""].items():
        fees = 0.02 * s if other else 0.0
        rev = s + fees
        cogs = 0.75 * s
        sga = 0.20 * rev
        oi = rev - cogs - sga
        pre = oi - 10.0
        fy = f"FY {start}..{e}"
        for k, v in {
            "revenue": rev,
            "cogs": cogs,
            "gross_profit": rev - cogs,
            "sga": sga,
            "operating_income": oi,
            "interest_expense": 10.0,
            "pretax_income": pre,
            "income_tax": 0.25 * pre,
            "net_income": 0.75 * pre,
            "diluted_shares": 100.0,
            "eps_diluted": 0.0075 * pre,
            "da": 0.02 * rev,
            "capex": 0.03 * rev,
            "cash_from_operations": 0.75 * pre + 0.02 * rev,
            "dividends": 0.2 * pre,
            "buybacks": 0.2 * pre,
        }.items():
            put(k, fy, v)
        for k, v in {
            "cash": 300.0,
            "receivables": 0.01 * rev,
            "inventory": 0.12 * cogs,
            "ppe": 0.25 * rev,
            "payables": 0.10 * cogs,
            "long_term_debt": 250.0,
            "total_assets": 0.60 * rev,
            "total_current_assets": 300.0 + 0.01 * rev + 0.13 * cogs,
            "total_current_liabilities": 0.10 * cogs + 0.05 * rev,
            "equity": 0.30 * rev,
        }.items():
            put(k, f"at {e}", v)
        start = (date.fromisoformat(e) + timedelta(days=1)).isoformat()
    return rows


def store_data(mode: str = "stores", other: bool = True, **over: Any) -> dict[str, Any]:
    """``mode``: what the company discloses: "stores" (comps and a growing store count), "segments" (sales
    and comps of both segments), "comp" (comps alone)."""
    rows: list[dict[str, Any]] = []

    def put(key: str, e: str, v: float, unit: str, scope: str = "") -> None:
        rows.append(
            {"key": key, "scope": scope, "end": e, "value": v, "unit": unit, "quote": key, "source": "10-K"}
        )

    by = sales()
    for i, e in enumerate(ENDS):
        if mode == "segments":
            for seg in ("North", "South"):
                put("seg_sales", e, by[seg][e], "usd_m", seg)
                put("comp", e, COMPS[i], "pct", seg)
        else:
            put("comp", e, COMPS[i], "pct")
        if mode == "stores":
            put("stores", e, STORES[i], "count")
            put("sqft", e, STORES[i] * 0.1, "sqft_m")
        if other:
            put("membership", e, 0.02 * by[""][e], "usd_m")
    return {
        "rows": rows,
        "fy_ends": ENDS,
        "documents": [],
        "left_out": [],
        "problems": [],
        "sic": "5331",
        "leases": {"end": ENDS[-1], "operating_liability": 400.0, "operating_cost": 60.0},
        "use_template": True,
        **over,
    }


def model(mode: str = "stores", other: bool = True, **over: Any) -> dict[str, Any]:
    """The Stage 4 payload of the company on the retail template, recalculated."""
    t = history_table(facts(other))
    base = base_year(t)
    assert base is not None
    rates = base_rates(t)
    block, why = rm.retail_base(t, store_data(mode, other, **over), base, "retail")
    assert block is not None, why
    base["template"], base["template_from"], base["retail"] = rm.TEMPLATE, "retail", block
    rates.update(rm.retail_rates(block, rates))
    return fc.recalc(
        {
            "schedules": {"base": base, "base_rates": rates},
            "assumptions": fc.default_cases(base, rates, {"value": 40.0, "date": "2026-12-01"}),
            "case_weights": {"base": 0.5, "upside": 0.25, "downside": 0.25},
        }
    )
