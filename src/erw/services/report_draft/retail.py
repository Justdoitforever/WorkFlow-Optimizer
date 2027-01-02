"""Stage 6 drafting for a retailer: comparable sales, stores and the lease basis, from approved figures."""

from __future__ import annotations

from typing import Any

from erw.exhibits import retail as rx
from erw.exhibits.data import ReportData, short_year
from erw.services.report_draft.analysis import pct
from erw.services.report_draft.writer import ASSUMPTION, FACT

# (label, line in statements.base.retail, format) of the estimates table
TABLE = (
    ("Comparable sales growth", "comp", "%"),
    ("Net sales growth, 52 weeks on 52", "growth52", "%"),
    ("Stores", "stores", "m"),
    ("Sales per square foot ($)", "sales_per_sqft", "m"),
    ("Membership, credit and other income", "other_income", "m"),
)


def lines(st: dict[str, Any]) -> dict[str, list[float | None]]:
    """The retail template's lines, base year first; {} for another model."""
    r = st.get("retail") if st.get("template") == "retail" else None
    if not isinstance(r, dict):
        return {}
    out = {}
    for _label, key, _fmt in TABLE:
        vals = [rx._f(v) for v in r.get(key) or []]
        if any(vals):
            out[key] = vals
    return out


def metrics(c: Any, w: Any) -> None:
    """A retailer's operating record in words; each sentence only when its figure is disclosed."""
    d: ReportData = c.d
    x, y, n = rx.series(d, "comp")
    if n:
        verb = "rose" if y[n - 1] >= 0 else "fell"
        line = f"Comparable sales {verb} {pct(abs(y[n - 1]))} in {x[n - 1]}"
        traffic, ticket = rx.history(d, "traffic").get(x[n - 1]), rx.history(d, "ticket").get(x[n - 1])
        if traffic is not None and ticket is not None:
            line += (
                f", with traffic {pct(traffic, 1, sign=True)} and average ticket {pct(ticket, 1, sign=True)}"
            )
        w.say(line, FACT, c.r(3)).cite("retail_comp")
        if len(x) > n:
            w.say(
                f"We model comparable sales growth of {pct(y[n])} in {x[n]}, moving to {pct(y[-1])} "
                f"by {x[-1]}",
                ASSUMPTION,
                c.r(4),
            )
    x, y, n = rx.series(d, "stores")
    if n >= 2:
        w.say(
            f"The company had {y[n - 1]:,.0f} stores at the end of {x[n - 1]}, against {y[0]:,.0f} in {x[0]}",
            FACT,
            c.r(3),
        ).cite("retail_stores")


def _base(d: ReportData) -> dict[str, Any]:
    """``schedules.base.retail`` when the forecast is the retail template, else {}."""
    base = (d.forecast.get("schedules") or {}).get("base") or {}
    r = base.get("retail") if base.get("template") == "retail" else None
    return r if isinstance(r, dict) else {}


def reported(d: ReportData, item: str) -> dict[str, float]:
    """{short year: value} of a table line in the reported years before the forecast."""
    b = _base(d)
    vals = b.get(item) or {}
    if item == "sales_per_sqft":
        sales, sqft = b.get("sales") or {}, b.get("sqft") or {}
        vals = {y: sales[y] / q for y, q in sqft.items() if q and sales.get(y) is not None}
    return {short_year(str(y)): f for y, v in vals.items() if (f := rx._f(v)) is not None}


def calendar_note(d: ReportData, w: Any, years: int, refs: list[str]) -> None:
    """A 53-week year among the ``years`` forecast years discussed, or the years around them, said where
    growth is quoted: the extra week is not growth, and its absence the year after is not a decline."""
    st = d.statement("base")
    r = rx._block(d)
    weeks, growth = list(r.get("weeks") or []), list(r.get("growth52") or [])
    periods = [short_year(str(p)) for p in st.get("periods") or []]
    for i in range(1, min(years + 1, len(periods), len(weeks), len(growth))):
        if 53 not in (weeks[i], weeks[i - 1]) or weeks[i] == weeks[i - 1] or rx._f(growth[i]) is None:
            continue
        long = f"{periods[i]} has 53 weeks" if weeks[i] == 53 else f"{periods[i - 1]} had 53 weeks"
        w.say(
            f"{long}: on 52 weeks against 52, net sales grow {pct(growth[i])} in {periods[i]}",
            ASSUMPTION,
            refs,
        )


def lease_note(d: ReportData, w: Any) -> None:
    """The lease basis, next to the multiples it decides."""
    if text := (_base(d).get("leases") or {}).get("text"):
        w.note(str(text).rstrip("."))
