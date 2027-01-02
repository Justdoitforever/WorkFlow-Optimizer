"""Orders, backlog and operating leverage, for a company whose industry is built from them.

Which industries: those whose model guide names the order-book build (``industry_model_guides.json``,
``build.patterns`` holds ``order_book``); nothing here names an industry or a company. The block is part of
the Stage 4 base year (``schedules.base.industrial``) and is what the exhibits, the Excel sheet and the
report read:

    {label, source, revenue {FY: $M}, backlog {FY}, orders {FY}, book_to_bill {FY}, conversion {FY}, cover,
     due_share, due_months, due_end, incremental_margin {FY}, restructuring {FY}, not_reported [str]}

Orders are the year's revenue plus the change in backlog (``driver_tree.order_book_history``) unless the
company's own are in Stage 3. Nothing is estimated for a figure Stage 3 does not hold: it is listed in
``not_reported`` with where it is normally found.
"""

from __future__ import annotations

from typing import Any

from erw.engine import driver_tree as dt
from erw.engine.history import HistoryTable, fy_label, tagged_value

MIN_MOVE = 0.02  # an incremental margin needs revenue to move by this share: under it the ratio is noise
ORDERS = r"^(?:total |net |new )?(?:orders|bookings)(?: received)?$"


def applies(guide: dict[str, Any] | None) -> bool:
    """True when the industry's model guide names the order-book build."""
    return "order_book" in [str(p) for p in ((guide or {}).get("build") or {}).get("patterns") or []]


def _annual(t: HistoryTable, values: dict[str, float]) -> dict[str, float]:
    return {fy_label(e): float(values[e]) for e in t.fy_ends if values.get(e) is not None}


def _kpi_line(t: HistoryTable, kind: str, end: str) -> tuple[str, str, dict[str, float]] | None:
    """(line id, label, {FY: value}) of the company line of this KPI kind with a value at ``end``; the one
    with the most years when several qualify. Filing segment lines are not KPIs."""
    best: tuple[str, str, dict[str, float]] | None = None
    for key, ln in t.lines.items():
        if key.startswith("co.segments.") and not key.startswith("co.segments.filed."):
            continue
        label = str(ln.get("label") or key)
        if dt.classify_kpi(label) != kind:
            continue
        vals = t.stocks.get(key) or t.flows.get(key) or {}
        if vals.get(end) is None:
            continue
        annual = _annual(t, vals)
        if best is None or len(annual) > len(best[2]):
            best = (key, label, annual)
    return best


def _reported_orders(t: HistoryTable) -> tuple[str, dict[str, float]] | None:
    import re

    for key, ln in t.lines.items():
        label = str(ln.get("label") or "")
        if re.match(ORDERS, label.strip().lower()) and t.flows.get(key):
            return label, _annual(t, t.flows[key])
    return None


def incremental_margins(
    revenue: dict[str, float], profit: dict[str, float], addback: dict[str, float] | None = None
) -> dict[str, float]:
    """Change in operating profit / change in revenue, per year, for years where revenue moved by at least
    ``MIN_MOVE``. ``addback``: restructuring charges, taken out of both years' costs where tagged."""
    add = addback or {}
    ys = sorted(y for y in revenue if y in profit)
    out: dict[str, float] = {}
    for a, b in zip(ys, ys[1:], strict=False):
        if int(b[2:]) != int(a[2:]) + 1 or not revenue[a]:
            continue
        d_rev = revenue[b] - revenue[a]
        if abs(d_rev) / abs(revenue[a]) < MIN_MOVE:
            continue
        d_profit = (profit[b] + add.get(b, 0.0)) - (profit[a] + add.get(a, 0.0))
        out[b] = round(d_profit / d_rev, 4)
    return out


def block(t: HistoryTable, base: dict[str, Any]) -> dict[str, Any]:
    """The orders-and-backlog block for the base year (see the module docstring)."""
    end = str(base.get("fy_end") or "")
    fy0 = fy_label(end) if end else ""
    revenue = _annual(t, t.flows.get("revenue") or {})
    profit = _annual(t, t.flows.get("operating_income") or {})
    restructuring = _annual(t, t.flows.get("restructuring") or {})
    out: dict[str, Any] = {
        "incremental_margin": incremental_margins(revenue, profit, restructuring),
        "restructuring": restructuring,
        "not_reported": [],
    }
    if not restructuring:
        out["not_reported"].append(
            "Restructuring charges: no tagged line in Stage 3, so margins are as reported"
        )
    line = _kpi_line(t, "backlog", end)
    if line is None:
        out["not_reported"].append(
            "Backlog: no line with a base-year figure in Stage 3 (the 10-K revenue note tags the remaining "
            "performance obligation; a company's own order backlog is in the MD&A or the earnings release)"
        )
        return out
    key, label, backlog = line
    hist = dt.order_book_history(revenue, backlog)
    own = _reported_orders(t)
    orders = dict(hist["orders"])
    if own:  # the company's own orders win over the implied ones, year by year
        orders.update({y: v for y, v in own[1].items() if y in revenue})
    else:
        out["not_reported"].append(
            "Orders: not a Stage 3 line, so they are implied (revenue plus the change in backlog)"
        )
    out.update(
        label=label,
        source=t.sources.get(f"{key}@{end}", ""),
        orders_source=own[0] if own else "implied",
        revenue={y: revenue[y] for y in backlog if y in revenue},
        backlog=backlog,
        orders=orders,
        book_to_bill={y: round(orders[y] / revenue[y], 6) for y in orders if revenue.get(y)},
        conversion=hist["conversion"],
    )
    if revenue.get(fy0):
        out["cover"] = round(backlog[fy0] / revenue[fy0], 4)
    share, months = tagged_value(t, "rpo_due_share", end), tagged_value(t, "rpo_due_months", end)
    if share is not None and months:
        out.update(due_share=share, due_months=int(months), due_end=end)
    else:
        out["not_reported"].append(
            "Backlog due within twelve months: the annual report read gives no single share with one period"
        )
    return out


def forward(ob: dict[str, Any], periods: list[str], revenue: list[float | None]) -> dict[str, Any]:
    """What the revenue forecast implies for the order book, holding the share delivered each year at the
    base year's: ending backlog, orders and book-to-bill per forecast year ({} when the block has no
    conversion for its last year). ``periods`` / ``revenue``: the statement's, base year first."""
    conv = ob.get("conversion") or {}
    backlog = ob.get("backlog") or {}
    if not conv or not backlog or len(periods) < 2:
        return {}
    base = periods[0][:6]
    k = conv.get(base)
    prev = backlog.get(base)
    if not k or prev is None or not 0 < k < 1:
        return {}
    out: dict[str, dict[str, float]] = {"backlog": {}, "orders": {}, "book_to_bill": {}}
    for p, r in zip(periods[1:], revenue[1:], strict=False):
        if r is None or r <= 0:
            break
        b = r * (1 - k) / k  # revenue = (opening backlog + orders) x k
        o = r + b - prev
        out["backlog"][p] = round(b, 2)
        out["orders"][p] = round(o, 2)
        out["book_to_bill"][p] = round(o / r, 4)
        prev = b
    return out


def cover_of_next_year(ob: dict[str, Any], periods: list[str], revenue: list[float | None]) -> dict[str, Any]:
    """The backlog the annual report says is due within its stated months, against the first forecast
    year's revenue: {amount, months, share_of_revenue, period}; {} when the share is not on file or the
    period is not twelve months (a longer window says nothing about one year)."""
    share, months = ob.get("due_share"), ob.get("due_months")
    base = periods[0][:6] if periods else ""
    b0 = (ob.get("backlog") or {}).get(base)
    if share is None or months != 12 or b0 is None or len(periods) < 2 or not revenue[1]:
        return {}
    amount = float(share) * float(b0)
    return {
        "amount": round(amount, 2),
        "months": 12,
        "share_of_revenue": round(amount / float(revenue[1]), 4),
        "period": periods[1],
    }


__all__ = ["applies", "block", "cover_of_next_year", "forward", "incremental_margins"]
