"""Stage 6 drafting for a company built from orders and backlog (Stage 4's ``schedules.base.industrial``,
erw.engine.industrial) and for a company with a finance arm valued apart (Stage 5's ``price_target.captive``):
the estimates text states backlog, book-to-bill, what the revenue forecast implies for them and how growth
was set; the valuation text states how the finance arm was treated. Each sentence is written only when the
run holds the figure; what the filings do not give is named once.
"""

from __future__ import annotations

from typing import Any

from erw.engine import industrial as ind
from erw.exhibits import industrial as ix
from erw.services.report_draft.writer import ASSUMPTION, FACT, Writer, join_names, musd


def _statement(c: Any) -> tuple[list[str], list[float | None]]:
    st = ((c.d.forecast or {}).get("statements") or {}).get("base") or {}
    return list(st.get("periods") or []), list((st.get("income_statement") or {}).get("revenue") or [])


def estimates_lines(c: Any, w: Writer) -> None:
    """Orders and backlog, the cycle rule and operating leverage, each citing its exhibit."""
    ob = ix.block(c.d)
    base = ((c.d.forecast or {}).get("schedules") or {}).get("base") or {}
    rule = base.get("growth_rule") or {}
    if not ob and not rule:
        return
    w.lead("Orders, backlog and the cycle")
    orders = ob.get("orders") or {}
    if orders:
        last = sorted(orders)[-1]
        label = str(ob.get("label") or "Backlog")
        btb = (ob.get("book_to_bill") or {}).get(last)
        text = f"{label} stood at {musd((ob.get('backlog') or {}).get(last))} at the end of {last}"
        if btb is not None:
            text += f", with a book-to-bill of {btb:.2f}x"
            text += " (orders ahead of deliveries)" if btb > 1.02 else ""
            text += " (deliveries ahead of orders)" if btb < 0.98 else ""
        w.say(text, FACT, c.r(3)).cite("orders_backlog")
        periods, revenue = _statement(c)
        due = ind.cover_of_next_year(ob, periods, revenue)
        if due:
            w.say(
                f"The annual report puts {musd(due['amount'])} of that backlog inside twelve months, a "
                f"floor under our {due['period']} estimate",
                ASSUMPTION,
                c.r(4),
            )
        fwd = ind.forward(ob, periods, revenue)
        nxt = next(iter(fwd.get("book_to_bill") or {}), None)
        if nxt:
            w.say(
                f"Our estimates imply a book-to-bill of {fwd['book_to_bill'][nxt]:.2f}x in {nxt} if the "
                "company keeps delivering the same part of its order book each year",
                ASSUMPTION,
                c.r(4),
            ).cite("orders_backlog")
    if rule.get("kind") == "through_cycle":
        w.say(
            "Demand here follows the investment cycle, so beyond the year in progress our growth starts "
            "from the through-cycle rate of the reported years and not from last year's",
            ASSUMPTION,
            c.r(4),
        )
    inc = ob.get("incremental_margin") or {}
    if len(inc) >= 2:
        y = sorted(inc)[-1]
        w.say(
            f"In {y} the incremental margin was {inc[y]:.0%} (the part of each extra dollar kept as profit)"
            if inc[y] >= 0
            else f"In {y} profit and the top line moved in opposite directions",
            FACT,
            c.r(3),
        ).cite("incremental_margin")
    missing = [str(x).split(":", 1)[0] for x in ob.get("not_reported") or []]
    left = [name for name, _why in ix.left_out(c.d)]
    if missing:
        w.say(
            "Not in the filings read, and so not in these estimates: "
            + join_names(sorted(set(missing))).lower(),
            FACT,
            c.r(3),
        )
    if left:
        w.say("Not shown for lack of data: " + join_names(left).lower(), FACT, c.r(3))


def valuation_lines(c: Any, w: Writer) -> None:
    """How a finance arm was treated in the target (Stage 5's own sentence, so the two cannot differ)."""
    cap = ((c.d.valuation or {}).get("price_target") or {}).get("captive") or {}
    text = str(cap.get("text") or "").strip()
    if not text:
        return
    w.lead("Finance arm")
    w.say(text.rstrip("."), ASSUMPTION, c.r(5))
