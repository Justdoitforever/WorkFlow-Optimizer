"""Synthetic broker reports and a synthetic company for the target decoder tests. Nothing here is taken
from a real report: the company ("Northwind Tools", NWT) and every sentence are invented."""

from __future__ import annotations

from datetime import date
from typing import Any

from erw.engine import valuation as val
from erw.services.target_decoder.company import CompanyData, YearRow

TODAY = date(2026, 6, 30)
RATES = {
    "cost_of_equity": 0.09,
    "wacc": 0.08,
    "after_tax_cost_of_debt": 0.04,
    "debt_weight": 0.2,
    "equity_weight": 0.8,
}


def company(**kw: Any) -> CompanyData:
    """A company with five filed years: sales growing 10% a year from 1,000, a 20% operating margin."""
    years = []
    sales = 1000.0
    for i, fy in enumerate(range(2021, 2026)):
        if i:
            sales *= 1.10
        years.append(
            YearRow(
                fy_end=f"{fy}-12-31",
                label=f"FY{fy}",
                revenue=sales,
                operating_income=sales * 0.20,
                da=sales * 0.04,
                capex=sales * 0.05,
                nwc=sales * 0.10,
                income_tax=sales * 0.04,
                pretax_income=sales * 0.19,
                taxes_paid=sales * 0.04,
            )
        )
    for prev, cur in zip(years, years[1:], strict=False):
        cur.growth = cur.revenue / prev.revenue - 1  # type: ignore[operator]
    co = CompanyData(
        ticker="NWT",
        name="Northwind Tools Inc.",
        sic="3540",
        sic_description="Metalworking machinery",
        years=years,
        fye_month=12,
        history_source="SEC EDGAR company facts (10-K)",
        rates=RATES,
        rates_ok=True,
        bridge={
            "cash": 300.0,
            "investments": 0.0,
            "debt": 200.0,
            "leases": 0.0,
            "minorities": 0.0,
            "other": 0.0,
        },
        shares=100.0,
        price=40.0,
        price_date="2026-06-29",
        price_source="test price",
    )
    for k, v in kw.items():
        setattr(co, k, v)
    return co


def value(metric: str, period: str, v: float, page: int = 2, role: str = "own", label: str = "", **kw: Any):
    return {
        "page": page,
        "table": 1,
        "label": label or metric.replace("_", " ").title(),
        "metric": metric,
        "basis": kw.pop("basis", ""),
        "period": period,
        "role": role,
        "value": v,
        "unit": kw.pop("unit", "usd_m"),
        "quote": f"{label or metric}: {period} {v:g}",
        **kw,
    }


ESTIMATES = [
    value("revenue", "FY2025", 1464.1, role="actual"),
    value("revenue", "FY2026", 1610.0),
    value("revenue", "FY2027", 1770.0),
    value("revenue", "FY2028", 1930.0),
    value("operating_income", "FY2025", 292.8, role="actual"),
    value("operating_income", "FY2026", 330.0),
    value("operating_income", "FY2027", 370.0),
    value("eps", "FY2026", 2.40, unit="usd"),
    value("eps", "FY2027", 2.75, unit="usd"),
    value("ebitda", "FY2026", 390.0),
    value("ebitda", "FY2027", 440.0),
    value("fcf", "FY2026", 250.0),
    value("fcf", "FY2027", 280.0),
    value("fcf", "FY2028", 310.0),
]


def report(
    text: str | list[str],
    target: float | None = 50.0,
    values: list[dict[str, Any]] | None = None,
    report_date: str = "2026-06-15",
    **view: Any,
) -> dict[str, Any]:
    pages = [text] if isinstance(text, str) else text
    v: dict[str, Any] = {"rating": "Buy", "price_target": target, "page": 1, **view}
    return {
        "doc_id": "doc_test",
        "run_id": "tgt_NWT",
        "filename": "note.pdf",
        "company": "Northwind Tools Inc.",
        "ticker": "NWT",
        "doc_type": "broker_report",
        "scope": "company",
        "broker": "Example Securities",
        "report_date": report_date,
        "title": "Northwind Tools: a synthetic note",
        "text": pages,
        "values": ESTIMATES if values is None else values,
        "view": v,
    }


__all__ = ["ESTIMATES", "TODAY", "company", "report", "val", "value"]
