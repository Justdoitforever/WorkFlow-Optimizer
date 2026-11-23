"""Peer fundamentals from SEC XBRL company facts (free): last two fiscal years' revenue, operating income,
D&A, net income, equity, cash and debt, with growth, margins and ROE. Each peer keeps its filing
reference. Forward estimates and prices come from the terminal export, not from here."""

from __future__ import annotations

from typing import Any

ANNUAL = ("10-K", "10-K/A", "20-F", "40-F")
M = 1e6
FLOWS: dict[str, tuple[str, ...]] = {
    "revenue": (
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "SalesRevenueNet",
        "RevenuesNetOfInterestExpense",
    ),
    "operating_income": ("OperatingIncomeLoss",),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "da": (
        "DepreciationDepletionAndAmortization",
        "DepreciationAndAmortization",
        "DepreciationAmortizationAndAccretionNet",
    ),
    "eps": ("EarningsPerShareDiluted",),
}
STOCKS: dict[str, tuple[str, ...]] = {
    "equity": (
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    ),
    "cash": (
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    ),
    "debt": ("LongTermDebt", "LongTermDebtNoncurrent", "DebtInstrumentCarryingAmount"),
}


def _annual(cf: dict[str, Any], tags: tuple[str, ...], flow: bool) -> dict[str, tuple[float, dict[str, Any]]]:
    """fiscal year end -> (value, fact) for full-year flows (~1 year) or year-end stocks, first tag that has
    the year wins."""
    out: dict[str, tuple[float, dict[str, Any]]] = {}
    gaap = (cf.get("facts") or {}).get("us-gaap") or {}
    for tag in tags:
        units = (gaap.get(tag) or {}).get("units") or {}
        for unit, rows in units.items():
            if unit not in ("USD", "USD/shares"):
                continue
            for r in rows:
                if r.get("form") not in ANNUAL or r.get("fp") not in (None, "FY") or r.get("val") is None:
                    continue
                if flow:
                    s, e = r.get("start"), r.get("end")
                    if not s or not e or not (350 <= _days(s, e) <= 380):
                        continue
                elif "start" in r:
                    continue
                end = r["end"]
                if end not in out:
                    out[end] = (float(r["val"]), {**r, "_tag": tag})
    return out


def _days(a: str, b: str) -> int:
    from datetime import date

    return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days


def fundamentals(cf: dict[str, Any], ticker: str = "") -> dict[str, Any] | None:
    flows = {k: _annual(cf, t, True) for k, t in FLOWS.items()}
    rev = flows["revenue"]
    if not rev:
        return None
    ends = sorted(rev)
    end = ends[-1]
    prior = ends[-2] if len(ends) > 1 else None
    stocks = {k: _annual(cf, t, False) for k, t in STOCKS.items()}

    def f(k: str, e: str | None = end, scale: float = M) -> float | None:
        v = flows[k].get(e or "")
        return v[0] / scale if v else None

    def s(k: str, e: str | None = end) -> float | None:
        v = stocks[k].get(e or "")
        return v[0] / M if v else None

    r, oi, ni, da = f("revenue"), f("operating_income"), f("net_income"), f("da")
    r0 = f("revenue", prior) if prior else None
    eq, eq0 = s("equity"), s("equity", prior) if prior else None
    fact = rev[end][1]
    out = {
        "ticker": ticker.upper(),
        "name": str(cf.get("entityName") or ""),
        "fy_end": end,
        "revenue": r,
        "revenue_growth": (r / r0 - 1) if r and r0 else None,
        "operating_margin": oi / r if oi is not None and r else None,
        "ebitda_margin": (oi + (da or 0.0)) / r if oi is not None and r else None,
        "net_margin": ni / r if ni is not None and r else None,
        "roe": ni / ((eq + eq0) / 2 if eq0 else eq) if ni is not None and eq else None,
        "eps": f("eps", end, 1.0),
        "ebitda": oi + (da or 0.0) if oi is not None else None,
        "shares": _shares(cf),
        "equity": eq,
        "net_debt": (s("debt") or 0.0) - (s("cash") or 0.0) if s("cash") is not None else None,
        "source": f"SEC XBRL {fact.get('form')} filed {fact.get('filed')} (FY ending {end})",
        "accn": fact.get("accn", ""),
    }
    return out


def _shares(cf: dict[str, Any]) -> float | None:
    """Latest shares outstanding (millions) from the filing cover page."""
    facts = (cf.get("facts") or {}).get("dei") or {}
    rows = ((facts.get("EntityCommonStockSharesOutstanding") or {}).get("units") or {}).get("shares") or []
    rows = [r for r in rows if r.get("val") and r.get("end")]
    if not rows:
        return None
    r = max(rows, key=lambda x: (x.get("end", ""), x.get("filed", "")))
    return float(r["val"]) / M


def with_trailing_multiples(
    row: dict[str, Any], price: float | None, price_date: str = "", price_source: str = ""
) -> dict[str, Any]:
    """The peer row with trailing multiples at ``price``: P/E on last fiscal year's diluted EPS, EV/EBITDA
    and EV/Sales on market cap + net debt, P/B on year-end equity. ``priced`` records that a price was
    looked for, so the row is not fetched again when none is available."""
    out = {**row, "priced": bool(price)}
    sh, nd = row.get("shares"), row.get("net_debt")
    if not price:
        return out
    out.update(price=price, price_date=price_date, price_source=price_source)
    eps = row.get("eps")
    if eps and eps > 0:
        out["pe_ttm"] = price / eps
    if not sh:
        return out
    cap = price * sh
    out["market_cap"] = cap
    if row.get("equity") and row["equity"] > 0:
        out["p_b_ttm"] = cap / row["equity"]
    if nd is not None:
        ev = cap + nd
        out["ev"] = ev
        if row.get("ebitda") and row["ebitda"] > 0:
            out["ev_ebitda_ttm"] = ev / row["ebitda"]
        if row.get("revenue"):
            out["ev_sales_ttm"] = ev / row["revenue"]
    return out
