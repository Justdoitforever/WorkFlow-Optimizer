"""Approved Stage 3 facts -> annual history table, base year and base rates (blueprint 4.1-4.2).

Money is in $ millions throughout the engine; shares in millions. Facts from the EDGAR agent carry
``scale`` = 1,000,000 (value already in millions); a fact with scale 1 and a value above 10 million is
treated as raw dollars.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

FY_RE = re.compile(r"^FY\s+(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")
AT_RE = re.compile(r"^at\s+(\d{4}-\d{2}-\d{2})$")
SHARE_UNITS = {"shares"}


def _millions(fact: dict[str, Any]) -> float | None:
    value = fact.get("value")
    if not isinstance(value, (int, float)):
        return None
    scale = fact.get("scale") or 1
    if scale >= 1_000_000:
        return float(value) * scale / 1_000_000
    if fact.get("unit") in ("USD", *SHARE_UNITS) and abs(value) > 10_000_000:
        return float(value) / 1_000_000
    return float(value)


def fy_label(end: str) -> str:
    return f"FY{end[:4]}"


@dataclass
class HistoryTable:
    """Annual flows by fiscal year end and balances at those year ends, in $ millions."""

    fy_ends: list[str] = field(default_factory=list)
    flows: dict[str, dict[str, float]] = field(default_factory=dict)  # item -> fy_end -> value
    stocks: dict[str, dict[str, float]] = field(default_factory=dict)  # item -> date -> value
    sources: dict[str, str] = field(default_factory=dict)  # "item@end" -> filing source

    def flow(self, item: str, end: str) -> float | None:
        return self.flows.get(item, {}).get(end)

    def stock(self, item: str, end: str) -> float | None:
        return self.stocks.get(item, {}).get(end)


def history_table(facts: list[dict[str, Any]]) -> HistoryTable:
    """Only approved facts enter the model (blueprint 2.4, Stage 3 gate)."""
    t = HistoryTable()
    for f in facts:
        if f.get("status", "approved") != "approved":
            continue
        item, period, value = f.get("line_item", ""), str(f.get("period", "")), _millions(f)
        if value is None:
            continue
        if m := FY_RE.match(period):
            t.flows.setdefault(item, {})[m.group(2)] = value
            t.sources[f"{item}@{m.group(2)}"] = str(f.get("source", ""))
        elif m := AT_RE.match(period):
            t.stocks.setdefault(item, {})[m.group(1)] = value
            t.sources[f"{item}@{m.group(1)}"] = str(f.get("source", ""))
    t.fy_ends = sorted(t.flows.get("revenue", {}))
    return t


def _ratio(a: float | None, b: float | None) -> float | None:
    return a / b if a is not None and b not in (None, 0) else None


def base_rates(t: HistoryTable) -> dict[str, dict[str, Any]]:
    """Historical ratios the default assumptions are anchored on, per fiscal year."""
    rows: dict[str, dict[str, float]] = {}

    def put(name: str, end: str, v: float | None) -> None:
        if v is not None:
            rows.setdefault(name, {})[fy_label(end)] = round(v, 4)

    for i, end in enumerate(t.fy_ends):
        rev = t.flow("revenue", end)
        if i:
            prior = _ratio(rev, t.flow("revenue", t.fy_ends[i - 1]))
            put("revenue_growth", end, prior - 1 if prior is not None else None)
        gp, oi = t.flow("gross_profit", end), t.flow("operating_income", end)
        put("gross_margin", end, _ratio(gp, rev))
        put("opex_pct", end, _ratio(gp - oi, rev) if gp is not None and oi is not None else None)
        put("ebit_margin", end, _ratio(oi, rev))
        put("tax_rate", end, _ratio(t.flow("income_tax", end), t.flow("pretax_income", end)))
        put("da_pct", end, _ratio(t.flow("da", end), rev))
        put("capex_pct", end, _ratio(t.flow("capex", end), rev))
        payout = (t.flow("buybacks", end) or 0.0) + (t.flow("dividends", end) or 0.0)
        ni = t.flow("net_income", end)
        put("payout_pct", end, payout / ni if ni and ni > 0 and payout else None)
        nwc = _nwc(t, end)
        put("nwc_pct", end, _ratio(nwc, rev) if nwc is not None else None)
    out: dict[str, dict[str, Any]] = {}
    for name, by_year in rows.items():
        vals = list(by_year.values())
        recent = vals[-3:]
        out[name] = {
            "by_year": by_year,
            "last": vals[-1],
            "avg3": round(sum(recent) / len(recent), 4),
            "min": min(vals),
            "max": max(vals),
        }
    return out


def _nwc(t: HistoryTable, end: str) -> float | None:
    parts = [t.stock(k, end) for k in ("receivables", "inventory", "payables")]
    if all(p is None for p in parts):
        return None
    rec, inv, pay = (p or 0.0 for p in parts)
    return rec + inv - pay


def base_year(t: HistoryTable, years: int = 5) -> dict[str, Any] | None:
    """Latest fiscal year: income statement, opening balance sheet and forecast period labels."""
    if not t.fy_ends:
        return None
    end = t.fy_ends[-1]
    year = int(end[:4])
    cash, debt, equity = t.stock("cash", end), t.stock("debt", end), t.stock("equity", end)
    nwc = _nwc(t, end)
    base: dict[str, Any] = {
        "label": f"{fy_label(end)}A",
        "fy_end": end,
        "periods": [f"FY{year + i}E" for i in range(1, years + 1)],
        "revenue": t.flow("revenue", end),
        "gross_profit": t.flow("gross_profit", end),
        "operating_income": t.flow("operating_income", end),
        "net_income": t.flow("net_income", end),
        "da": t.flow("da", end),
        "capex": t.flow("capex", end),
        "cash": cash or 0.0,
        "debt": debt or 0.0,
        "equity": equity,
        "nwc": nwc or 0.0,
        "diluted_shares": t.flow("diluted_shares", end),
        "units": "$ millions; shares in millions",
        "sources": {
            k: t.sources.get(f"{k}@{end}", "")
            for k in ("revenue", "gross_profit", "operating_income", "cash", "debt", "equity", "receivables")
            if t.sources.get(f"{k}@{end}")
        },
    }
    if base["revenue"] is None or equity is None:
        return None
    base["other_net_assets"] = round(equity + base["debt"] - base["cash"] - base["nwc"], 4)
    return base
