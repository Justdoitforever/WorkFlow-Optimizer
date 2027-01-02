"""How the approved Stage 4 model builds revenue, in a sentence the report can print.

The business section used to say "We model revenue from customers x ARPU, net revenue retention and new
bookings / RPO" for every software company: the Stage 2 industry pack's driver names, whatever the model
actually did (SaaS rehearsal gap 9: four reports, four different builds, one sentence). The sentence is now
read from the model itself, for any template:

* the SaaS template: its revenue mode (ARR bridge, net revenue retention plus new customers, current RPO
  coverage, customers x revenue per customer, subscription growth) with the base case's first-year drivers;
* the bank template: the spread build (balances x yields less funding costs) or average earning assets x
  the net interest margin, plus fee income;
* the general model: each active driver tree by its pattern (units x price, stores x sales per store,
  subscribers x ARPU ...), or growth by segment, or one growth rate.

Nothing here names a company or an industry: the words come from the model's own labels. When there is no
approved forecast the function returns None and the caller says what Stage 2 named, as Stage 2's.
"""

from __future__ import annotations

from typing import Any

from erw.services.report_draft.writer import join_names, pct, year_label


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _first(forecast: dict[str, Any], driver: str) -> tuple[str, float] | None:
    """(first forecast period, base-case value) of a driver, or None when the model has no such row."""
    periods = ((forecast.get("schedules") or {}).get("base") or {}).get("periods") or []
    for a in forecast.get("assumptions") or []:
        if isinstance(a, dict) and a.get("case") == "base" and a.get("driver") == driver:
            for p in periods:
                v = _f((a.get("values") or {}).get(p))
                if v is not None:
                    return str(p), v
    return None


def _yr(period: str) -> str:
    """ "FY2027E" -> "FY27E": the report's year style."""
    return year_label(period)


def _with(forecast: dict[str, Any], driver: str, text: str, *, as_ratio: bool = False) -> str:
    """``text`` with the driver's first-year base value in brackets, when the model has it."""
    got = _first(forecast, driver)
    if got is None:
        return text
    p, v = got
    shown = f"{v * 100:.0f}%" if as_ratio else pct(v, 1)
    return f"{text} ({shown} in {_yr(p)})"


def _saas(forecast: dict[str, Any], base: dict[str, Any]) -> str | None:
    s = base.get("saas") or {}
    mode = str(s.get("revenue_mode") or "")
    services = (
        _with(forecast, "services_growth", ", and services revenue on its own growth rate")
        if s.get("mix") and s.get("revenue_line") == "sub" and _first(forecast, "services_growth")
        else ""
    )
    if mode == "arr":
        if s.get("nrr"):
            parts = [_with(forecast, "arr_nrr", "net retention of opening ARR", as_ratio=True)]
            parts.append(_with(forecast, "new_logo_pct", "ARR from new customers as a share of opening ARR"))
            build = f"an ARR bridge ({' plus '.join(parts)})"
        else:
            build = _with(forecast, "arr_growth", "growth in annual recurring revenue (ARR)")
        conv = _first(forecast, "arr_conversion")
        how = f"{conv[1] * 100:.0f}% of average ARR in {_yr(conv[0])}" if conv else "its share of average ARR"
        return f"{build}, with revenue recognised at {how}{services}"
    if mode == "retention":
        nrr = _with(forecast, "rev_nrr", "net revenue retention on last year's revenue", as_ratio=True)
        new = _with(forecast, "new_customer_pct", "revenue from new customers as a share of last year's")
        return f"{nrr} plus {new}{services}"
    if mode == "crpo":
        growth = _with(forecast, "crpo_growth", "growth in current remaining performance obligations (cRPO)")
        cov = _with(forecast, "crpo_coverage", "the share of revenue that opening cRPO covers", as_ratio=True)
        return f"{growth} and {cov}{services}"
    if mode == "customers":
        cust = _with(forecast, "customer_growth", "growth in customers")
        arpu = _with(forecast, "arpu_growth", "growth in revenue per customer")
        return f"{cust} times {arpu}{services}"
    if mode == "subscription":
        return _with(forecast, "subscription_growth", "growth in subscription revenue") + services
    return None  # "total": the general build below


def _retail(forecast: dict[str, Any], base: dict[str, Any]) -> str:
    from erw.engine import retail_model as rm

    r = base["retail"]
    if r["mode"] == "segments":
        names = join_names([str(s["label"]) for s in r["segments"]][:5])
        build = f"comparable sales and other growth for each of {names}"
    else:
        build = _with(forecast, "comp_sales", "comparable sales growth")
        if r["mode"] == "stores":
            build += " plus net new stores at a share of an average store's sales"
        else:
            build += " plus growth from new stores and other sales"
    if r["streams"]:
        build += f", with {join_names([rm.STREAMS[k].lower() for k in r['streams']])} on its own growth rate"
    return build


def _bank(forecast: dict[str, Any], base: dict[str, Any]) -> str:
    from erw.engine import bank_model as bm

    if bm.spread_mode(base):
        assets = (
            f"{_with(forecast, 'loan_yield', 'loans at their yield')} and the other earning assets at theirs"
            if bm.loan_split(base)
            else _with(forecast, "asset_yield", "earning assets at their yield")
        )
        cost = next(
            (
                _with(forecast, d, t)
                for d, t in (
                    ("deposit_cost", "deposits and borrowings at their cost"),
                    ("cost_of_funds", "funding at its cost"),
                    ("funding_cost", "funding at its cost"),
                )
                if _first(forecast, d)
            ),
            "funding at its cost",
        )
        nii = f"net interest income built from the balance sheet ({assets}, less {cost})"
    else:
        nii = "net interest income as average earning assets times " + _with(
            forecast, "nim", "the net interest margin"
        )
    loans = _with(forecast, "loan_growth", "loan growth")
    return f"{nii}, with {loans} setting the balances, plus fee income"


def _trees(forecast: dict[str, Any]) -> str | None:
    from erw.engine import driver_tree as dt

    active = [t for t in dt.trees_of(forecast) if t.get("active", True)]
    if not active:
        return None
    by_pattern: dict[str, list[str]] = {}
    for t in active:
        pat = str(t.get("pattern") or "growth")
        label = str(t.get("label") or "").strip()
        by_pattern.setdefault(pat, [])
        if label and str(t.get("target")) != dt.TOTAL_TARGET:
            by_pattern[pat].append(label)
    parts: list[str] = []
    for pat, names in by_pattern.items():
        p = dt.PATTERNS.get(pat)
        how = "a growth rate" if pat == "growth" else (_lc(p.label) if p else pat)
        if pat == "growth" and names:
            parts.append(f"a growth rate for each of {join_names(names[:4])}")
        elif pat == "components" and names:
            parts.append(f"the sum of the revenue lines of {join_names(names[:4])}")
        elif names:
            parts.append(f"{how} for {join_names(names[:4])}")
        elif pat == "growth":
            parts.append("one growth rate for total revenue, from its reported history")
        else:
            parts.append(how)
    return join_names(parts) if parts else None


def _lc(s: str) -> str:
    return s if s[:2].isupper() else s[:1].lower() + s[1:]


def _segments(forecast: dict[str, Any], base: dict[str, Any]) -> str | None:
    names = [
        str(s.get("label") or "").strip()
        for s in base.get("segments") or []
        if isinstance(s, dict) and str(s.get("label") or "").strip()
    ]
    if len(names) >= 2:
        return f"a growth rate for each of {join_names(names[:4])}"
    return None


def revenue_build(forecast: dict[str, Any] | None) -> str | None:
    """How the approved model builds revenue ("net revenue retention on last year's revenue (123% in
    FY27E) plus ..."), or None without an approved forecast. Completes "We model revenue from ..."."""
    from erw.engine import bank_model, retail_model, saas_model

    forecast = forecast or {}
    base = (forecast.get("schedules") or {}).get("base") or {}
    if not base or not forecast.get("assumptions"):
        return None
    if bank_model.is_bank(base):
        return _bank(forecast, base)
    if retail_model.is_retail(base):
        return _retail(forecast, base)
    if saas_model.is_saas(base) and (got := _saas(forecast, base)):
        return got
    if got := _trees(forecast):
        return got
    if got := _segments(forecast, base):
        return got
    return _with(forecast, "revenue_growth", "one growth rate for total revenue, from its reported history")


__all__ = ["revenue_build"]
