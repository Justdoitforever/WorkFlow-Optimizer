"""A captive finance arm in the forecast and the valuation (the split itself: erw.ingest.captive_finance).

``base["captive"]`` (written by the Stage 4 agent from the approved Stage 3 rows) holds the split at the
base year: ``{available, label, end, finance: {debt, interest, revenue, profit, assets, liabilities,
equity, receivables}, product: {debt, interest, cash}, consolidated: {debt}, why, source}``.

Three treatments, in the order they are chosen:

* ``separate``: the product business is valued on its own EBITDA (consolidated EBITDA less the finance
  arm's profit) and its own net debt; the finance arm is added at book value, or at a multiple of its
  profit after tax where the filing gives no book value. Needs the arm's profit and one of the two values.
* ``funding``: the arm's debt is left out of net debt (it funds the receivables) and its profit, which is
  after its own interest, stays in EBITDA. Used when the split gives debt but no profit or value.
* ``consolidated``: nothing is separated. Used when the filing does not give the split (a visible flag),
  or when the analyst chooses it.

Enterprise-value multiples use the chosen treatment. The DCF and P/E always run on consolidated cash flow
and earnings, so they take the ``funding`` view of debt and never add the arm's value a second time.
"""

from __future__ import annotations

from typing import Any

from erw.ingest import industry_library

SEPARATE, FUNDING, CONSOLIDATED = "separate", "funding", "consolidated"
TREATMENTS = (SEPARATE, FUNDING, CONSOLIDATED)
KEYS = {
    "finance": ("debt", "interest", "revenue", "profit", "assets", "liabilities", "equity", "receivables"),
    "product": ("debt", "interest", "cash"),
    "consolidated": ("debt",),
}


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def block(base: dict[str, Any] | None) -> dict[str, Any]:
    """The split the forecast holds, or {} when the company has no finance arm on file."""
    c = (base or {}).get("captive")
    return c if isinstance(c, dict) else {}


def available(base: dict[str, Any] | None) -> bool:
    c = block(base)
    return bool(c.get("available")) and _f((c.get("finance") or {}).get("debt")) is not None


def from_history(t: Any, end: str, flags: list[str] | None = None) -> dict[str, Any]:
    """The split at ``end`` from the approved Stage 3 rows (model keys ``captive.<side>.<figure>``).

    {} when Stage 3 holds no finance-arm row. ``available`` is False (with ``why``) when rows exist but the
    arm's debt at the base year is not among them, or when Stage 3 flagged that the filing does not give
    the split (``flags``: the open flag titles)."""
    from erw.engine.history import tagged_value

    out: dict[str, Any] = {side: {} for side in KEYS}
    found = False
    for side, keys in KEYS.items():
        for k in keys:
            v = tagged_value(t, f"captive.{side}.{k}", end)
            if v is not None:
                out[side][k] = round(float(v), 3)
                found = True
    note = next((f for f in flags or [] if f.startswith("Finance arm at ") and "not separated" in f), "")
    if not found:
        if not note:
            return {}
        return {"available": False, "end": end, "why": note, **out}
    fin, prod = out["finance"], out["product"]
    ok = "debt" in fin and "debt" in prod
    why = "" if ok else "Stage 3 holds finance-arm figures but not its debt and the other debt at " + end
    # the filing's own name for the arm, from the source of its debt row ("... tagged to <name>; ...")
    source = next(
        (v for k, v in t.sources.items() if k.endswith(f"captive.finance.debt@{end}") and "tagged to " in v),
        "",
    )
    label = source.split("tagged to ", 1)[1].split(";")[0].strip() if source else ""
    return {
        "available": ok,
        "end": end,
        "label": label or "the finance arm",
        "why": why,
        "source": source,
        **out,
    }


def rules() -> dict[str, Any]:
    return dict(industry_library.captive_finance().get("valuation") or {})


def finance_value(c: dict[str, Any], tax_rate: float | None) -> dict[str, Any]:
    """The finance arm's value ($M) and how it was set: book equity x the library's book multiple, else
    profit after tax x the library's earnings multiple; {} when the filing gives neither."""
    fin, r = c.get("finance") or {}, rules()
    equity, profit = _f(fin.get("equity")), _f(fin.get("profit"))
    label = c.get("label") or "the finance arm"
    if equity is not None and equity > 0:
        m = float(r.get("book_multiple") or 1.0)
        return {
            "value": round(equity * m, 1),
            "basis": "book",
            "multiple": m,
            "text": f"{label} at {m:.1f}x its book equity of ${equity:,.0f}m (assets less liabilities, "
            f"as tagged at {c.get('end', '')})",
        }
    if profit is not None and profit > 0 and tax_rate is not None:
        m = float(r.get("earnings_multiple") or 10.0)
        after = profit * (1 - tax_rate)
        return {
            "value": round(after * m, 1),
            "basis": "earnings",
            "multiple": m,
            "text": f"{label} at {m:.0f}x its profit after tax of ${after:,.0f}m (profit ${profit:,.0f}m "
            f"less tax at {tax_rate:.0%}; the filing tags no book value for it)",
        }
    return {}


def treatment(base: dict[str, Any] | None, chosen: str = "", tax_rate: float | None = None) -> str:
    """The treatment in force: the analyst's choice when it can be carried out, else the best the split
    supports. Never ``separate`` without the arm's profit and a value for it."""
    if not available(base):
        return CONSOLIDATED
    c = block(base)
    can_separate = _f((c.get("finance") or {}).get("profit")) is not None and bool(finance_value(c, tax_rate))
    if chosen == CONSOLIDATED:
        return CONSOLIDATED
    if chosen == FUNDING or not can_separate:
        return FUNDING
    return SEPARATE


def debt_share(base: dict[str, Any] | None) -> float:
    """The finance arm's share of the company's debt at the base year (0 when not separated)."""
    if not available(base):
        return 0.0
    c = block(base)
    fin, prod = float(c["finance"]["debt"]), float((c.get("product") or {}).get("debt") or 0.0)
    return fin / (fin + prod) if fin + prod > 0 else 0.0


def product_interest_rate(base: dict[str, Any] | None) -> tuple[float, str] | None:
    """The rate on all debt that reproduces the interest charged below operating income: the product
    business's interest over consolidated debt (the finance arm's interest is an operating cost). None
    when the split or the product business's interest is not on file."""
    if not available(base):
        return None
    c = block(base)
    interest = _f((c.get("product") or {}).get("interest"))
    debt = _f((base or {}).get("debt"))
    if interest is None or not debt or debt <= 0:
        return None
    rate = interest / debt
    label = c.get("label") or "the finance arm"
    fin_i = _f((c.get("finance") or {}).get("interest"))
    return (
        round(rate, 4),
        f"Interest outside {label} ${interest:,.0f}m over the model's debt ${debt:,.0f}m"
        + (f"; {label}'s own ${fin_i:,.0f}m is already in operating costs" if fin_i is not None else ""),
    )


def tax_of(forecast: dict[str, Any] | None, case: str = "base") -> float | None:
    """The case's first-year tax rate (for the arm's profit after tax)."""
    for a in (forecast or {}).get("assumptions") or []:
        if a.get("driver") == "tax_rate" and a.get("case") == case:
            return _f(next(iter((a.get("values") or {}).values()), None))
    return None


def history_view(
    forecast: dict[str, Any] | None, chosen: str, rows: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], str]:
    """Reported years restated to the treatment in force, so the company's own historical multiple is on
    the same basis as the forecast it is applied to: debt without the arm's share and, for ``separate``,
    EBITDA and EBIT without the arm's profit. The base year's shares are applied to every year (only the
    latest annual reports are read for the split), and the note says so."""
    base = ((forecast or {}).get("schedules") or {}).get("base") or {}
    how = treatment(base, chosen, tax_of(forecast))
    if how == CONSOLIDATED:
        return rows, ""
    c, share = block(base), debt_share(base)
    rev0 = _f(base.get("revenue"))
    profit0 = _f((c.get("finance") or {}).get("profit")) if how == SEPARATE else None
    out = []
    for r in rows:
        row = dict(r)
        if _f(row.get("debt")) is not None:
            row["debt"] = row["debt"] * (1 - share)
        if profit0 is not None and rev0 and _f(row.get("revenue")) is not None:
            cut = profit0 * row["revenue"] / rev0
            for k in ("ebitda", "ebit"):
                if _f(row.get(k)) is not None:
                    row[k] = row[k] - cut
        out.append(row)
    label = c.get("label") or "the finance arm"
    note = (
        f"Historical multiples are restated without {label}: its debt ({share:.0%} of debt at "
        f"{c.get('end', 'the base year')})"
        + (" and its profit" if profit0 is not None else "")
        + " are taken out of every year at the base year's share."
    )
    return out, note


def adjust(
    base: dict[str, Any] | None,
    revenue: list[float | None],
    debt: list[float | None],
    chosen: str = "",
    tax_rate: float | None = None,
) -> dict[str, Any]:
    """Per forecast year (aligned with ``revenue``): the finance arm's debt to leave out of net debt and,
    for ``separate``, its profit to take out of EBITDA, with its value and the wording. {} when nothing is
    separated. The arm's debt keeps its base-year share of the model's debt; its profit keeps its
    base-year share of revenue (the arm is not forecast on its own)."""
    how = treatment(base, chosen, tax_rate)
    if how == CONSOLIDATED:
        return {}
    c = block(base)
    share = debt_share(base)
    fin_debt = [round(d * share, 3) if d is not None else None for d in debt]
    out: dict[str, Any] = {
        "treatment": how,
        "label": c.get("label") or "the finance arm",
        "finance_debt": fin_debt,
        "debt_share": round(share, 4),
        "value": 0.0,
        "profit": [0.0 if r is not None else None for r in revenue],
    }
    if how == SEPARATE:
        value = finance_value(c, tax_rate)
        profit0, rev0 = float(c["finance"]["profit"]), revenue[0]
        out["profit"] = [round(profit0 * r / rev0, 3) if r is not None and rev0 else None for r in revenue]
        out["value"] = value["value"]
        out["value_basis"] = value["basis"]
        out["text"] = (
            f"{value['text']}. The rest of the company is valued on EBITDA without that profit and on "
            f"net debt without the arm's debt ({share:.0%} of debt)."
        )
    else:
        out["text"] = (
            f"{out['label']}'s debt ({share:.0%} of debt) funds its receivables and is left out of net "
            "debt; its profit, which is after its own interest, stays in EBITDA."
        )
    return out


__all__ = [
    "CONSOLIDATED",
    "FUNDING",
    "SEPARATE",
    "TREATMENTS",
    "adjust",
    "available",
    "block",
    "debt_share",
    "finance_value",
    "from_history",
    "history_view",
    "product_interest_rate",
    "tax_of",
    "treatment",
]
