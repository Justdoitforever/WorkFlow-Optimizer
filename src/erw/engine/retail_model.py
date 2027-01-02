"""The retail forecast template: a company that sells through stores, forecast the way retail analysts do.

It is the general three-statement model (``erw.engine.model3``) driven by a retailer's own levers:

1. **Sales**, on 52-week years. Existing stores grow with comparable sales; stores opened, closed or not yet
   in the comparable base add the rest. Three builds, by what the company discloses:

   * ``segments``: each segment's comparable sales and its other growth (Walmart U.S., International...);
     a segment with no comparable sales has one growth rate;
   * ``stores``: net new stores and how much a new store sells against an average one;
   * ``comp``: comparable sales and a flat contribution from everything else (few openings, or no count).

   Sales placed online are inside comparable sales at every company that reports them that way, so they
   are shown as a share and never added.
2. **The 53rd week**: taken out of the base year, added in the forecast years that have one
   (``erw.engine.fiscal_calendar``). It is a line of its own in the sales bridge, never growth.
3. **Other income** (membership fees, credit-card income, advertising), where disclosed, grows on its own
   and carries no cost of sales, so merchandise margin is the margin on merchandise.
4. **Operating costs**: a share of revenue, moved by comparable sales. Part of a store's cost is fixed, so
   costs take a smaller share when comparable sales run above the leverage point and a larger one below.
5. Depreciation, working capital, tax, debt and payout are the general model's; buybacks are paid out of
   free cash flow.

What a company does not disclose is left out and listed in ``excluded`` with the reason. Every constant is
in the industry library (``store_model``), labelled there as an assumption.

``to_general`` turns one case into the general model's drivers, so statements, checks, valuation and the
workbook run on the same engine as every other company.
"""

from __future__ import annotations

import copy
import statistics
from typing import Any

from erw.engine import driver_tree, fiscal_calendar, latest, model3

TEMPLATE = "retail"
COMP = "comp:"  # comparable sales of a segment
OTHER = "nonc:"  # a segment's growth from everything else, or its whole growth without comparable sales
SPECS = model3.RETAIL_DRIVER_SPECS
COMPANY = ""
MODES = {
    "segments": "Segments: comparable sales, plus new stores and other growth",
    "stores": "Comparable sales, plus net new stores x new-store productivity",
    "comp": "Comparable sales, plus new stores and other growth",
}
STREAMS = {
    "other_income": "Membership and other income",
    "membership": "Membership fees",
    "credit": "Credit card income",
    "advertising": "Advertising",
}
CAPEX = {
    "capex_new": "New stores",
    "capex_remodel": "Remodels and existing stores",
    "capex_tech": "Supply chain, distribution and technology",
    "capex_other": "Other and international",
}
TIE = 0.01  # segments' sales must add up to net sales within this


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _r(v: float | None, n: int = 2) -> float | None:
    return None if v is None else round(v, n)


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _d(drivers: dict[str, dict[str, float]], key: str, p: str, default: float = 0.0) -> float:
    v = _f(drivers.get(key, {}).get(p))
    return default if v is None else v


def is_retail(base: dict[str, Any] | None) -> bool:
    return bool(base) and (base or {}).get("template") == TEMPLATE and bool((base or {}).get("retail"))


def settings(module_id: str | None) -> dict[str, Any]:
    """The library's ``store_model`` constants."""
    from erw.ingest import industry_library

    return industry_library.store_model(module_id)


def _fy(end: str) -> str:
    return f"FY{end[:4]}"


def slug(name: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in name.lower()).strip("_")


def store_format(
    cfg: dict[str, Any], membership: bool, sales: float, stores: float | None, sic: str = ""
) -> dict[str, Any]:
    """The library's store format the company's own figures describe: a membership fee, its SEC industry
    code, else sales per store ($ millions). {} when none of them settles it."""
    per = sales / stores if stores else None
    for f in cfg.get("formats") or []:
        if f.get("membership"):
            if membership:
                return {**f, "sales_per_store": _r(per, 1)}
            continue
        if f.get("sic"):
            if sic[:4] in f["sic"]:
                return {**f, "sales_per_store": _r(per, 1)}
            continue
        if per is None:
            continue
        if f.get("sales_per_store_min", 0.0) <= per < f.get("sales_per_store_max", float("inf")):
            return {**f, "sales_per_store": _r(per, 1)}
    return {}


# ------------------------------------------------------------------ the base year
def retail_base(
    t: Any, data: dict[str, Any], base: dict[str, Any], module_id: str
) -> tuple[dict[str, Any] | None, str]:
    """(``schedules.base.retail``, "") from the history table and the store figures of Stage 3
    (``history.store_data``: erw.services.store_history), or (None, why the template does not fit)."""
    cfg = settings(module_id)
    rows = list(data.get("rows") or [])
    ends = list(t.fy_ends)
    end = str(base["fy_end"])
    if end not in ends or not cfg:
        return None, "the industry library has no store model for this industry"
    get: dict[tuple[str, str], dict[str, float]] = {}
    sources: dict[str, str] = {}
    for r in rows:
        near = [e for e in ends if e[:7] == str(r["end"])[:7] or abs(_days(e, str(r["end"]))) <= 7]
        v = _f(r.get("value"))
        if near and v is not None and r.get("status", "approved") != "rejected":
            k = (str(r["key"]), str(r.get("scope") or ""))
            get.setdefault(k, {})[near[0]] = v
            sources.setdefault(f"{k[0]}|{k[1]}|{_fy(near[0])}", str(r.get("source") or ""))

    def series(key: str, scope: str = COMPANY) -> dict[str, float]:
        return dict(sorted(get.get((key, scope), {}).items()))

    revenue = {e: v for e in ends if (v := _f(t.flow("revenue", e)))}
    if end not in revenue:
        return None, "the base year has no revenue"
    excluded: list[dict[str, str]] = []

    # ---- income that is not merchandise sales
    streams: dict[str, dict[str, float]] = {}
    for key in STREAMS:
        s = {
            e: v
            for e, v in series(key).items()
            if e in revenue and 0 < v < cfg["other_income_max"] * revenue[e]
        }
        if end in s:
            streams[key] = s
    if "other_income" in streams:  # the income statement's own total holds the others
        streams = {"other_income": streams["other_income"]}
    if not streams:
        excluded.append(
            {"what": "Other income", "why": "no membership, credit or advertising income is disclosed"}
        )
    other = {
        e: sum(s[e] for s in streams.values())
        for e in ends
        if streams and all(e in s for s in streams.values())
    }
    sales = {e: v - other.get(e, 0.0) for e, v in revenue.items() if not streams or e in other}

    # ---- the calendar
    cal = fiscal_calendar.build(
        {*ends, *(e for e in data.get("fy_ends") or [] if e <= end)}, len(base["periods"])
    )
    extra = series("extra_week_sales")
    week = {e: fiscal_calendar.week_share(cal, e, sales.get(e), extra.get(e)) for e in ends}
    ahead = [w for _e, w in cal.ahead] or [52] * len(base["periods"])
    shares = [w for w, _why in week.values() if w]
    ahead_share = [(shares[-1] if shares else 1 / 52) if w == 53 else 0.0 for w in ahead]
    sales52 = {e: v / (1 + week[e][0]) for e, v in sales.items()}

    def growth52(s: dict[str, float]) -> dict[str, float]:
        out = {}
        for a, b in zip(ends, ends[1:], strict=False):
            if a in s and b in s and s[a] > 0:
                out[b] = (s[b] / (1 + week[b][0])) / (s[a] / (1 + week[a][0])) - 1
        return out

    g52 = growth52(sales)
    comp = series("comp")

    # ---- segments, when their sales add up to the company's and most of them report comparable sales
    segs: list[dict[str, Any]] = []
    for scope in sorted({s for k, s in get if s and k == "seg_sales"}):
        s_sales = series("seg_sales", scope)
        if end in s_sales:
            segs.append(
                {
                    "id": slug(scope),
                    "label": scope,
                    "sales": s_sales,
                    "comp": series("comp", scope),
                    "stores": series("stores", scope),
                    "sqft": series("sqft", scope),
                    "op_income": series("seg_op_income", scope),
                    "growth": growth52(s_sales),
                }
            )
    total = sum(s["sales"][end] for s in segs)
    with_comp = sum(s["sales"][end] for s in segs if end in s["comp"])
    use_segments = (
        len(segs) >= 2
        and abs(total - sales[end]) <= TIE * sales[end]
        and with_comp >= cfg["min_comp_share"] * total
    )
    if segs and not use_segments:
        excluded.append(
            {
                "what": "Segment build",
                "why": f"the segments read add up to ${total:,.0f}M of ${sales[end]:,.0f}M net "
                "sales, or too few "
                "of them report comparable sales",
            }
        )
    segs.sort(key=lambda s: -s["sales"][end])

    # ---- company comparable sales: disclosed, else weighted from the segments that report them
    comp_from = "disclosed"
    if use_segments and end not in comp:
        comp = {}
        for e in ends:
            have = [s for s in segs if e in s["comp"] and e in s["sales"]]
            whole = sum(s["sales"].get(e, 0.0) for s in segs)
            if have and sum(s["sales"][e] for s in have) >= cfg["min_comp_share"] * whole > 0:
                comp[e] = sum(s["comp"][e] * s["sales"][e] for s in have) / sum(s["sales"][e] for s in have)
        comp_from = "weighted by sales over the segments that report it"
    if end not in comp:
        return None, f"no comparable sales figure was found for the year ended {end}"

    # ---- stores
    stores = series("stores") or {e: v for e in ends if (v := _f(t.stock("stores", e)))}
    begin = series("stores_begin")
    for a, b in zip(ends, ends[1:], strict=False):
        if b in begin and a not in stores:
            stores[a] = begin[b]
    stores = dict(sorted(stores.items()))
    unit = {
        b: stores[b] / stores[a] - 1
        for a, b in zip(ends, ends[1:], strict=False)
        if a in stores and b in stores
    }
    # ---- the store format: where the back-test did not favour this template the general model is the
    # default, and the analyst can choose the template all the same
    count = stores.get(end) or sum(s["stores"].get(end, 0.0) for s in segs) or None
    fmt = store_format(
        cfg, any("member" in str(r["key"]) for r in rows), sales[end], count, str(data.get("sic") or "")
    )
    choice = data.get("use_template")
    if choice is None and not fmt.get("template"):
        if not fmt:
            return None, "its store format cannot be told (no store count or membership income was read)"
        size = f" (${fmt['sales_per_store']:,.1f}M sales a store)" if fmt.get("sales_per_store") else ""
        return None, f"its format is {fmt['label'].lower()}{size}, and {fmt['why']}"
    avg_unit: dict[str, float] = {}
    for a, b, c in zip(ends, ends[1:], ends[2:], strict=False):
        if all(x in stores for x in (a, b, c)):
            avg_unit[c] = (stores[c] + stores[b]) / (stores[b] + stores[a]) - 1
    noncomp = {e: g52[e] - comp[e] for e in g52 if e in comp}
    prod = {e: noncomp[e] / avg_unit[e] for e in noncomp if avg_unit.get(e, 0.0) >= cfg["min_unit_growth"]}
    recent = [avg_unit[e] for e in list(avg_unit)[-2:]]
    use_stores = (
        not use_segments
        and end in stores
        and end in avg_unit
        and bool(recent)
        and min(recent) >= cfg["min_unit_growth"]
    )
    if not use_segments and not use_stores:
        excluded.append(
            {
                "what": "New-store build",
                "why": "no store count is disclosed for the last three year ends"
                if end not in avg_unit
                else f"the store base grows less than {cfg['min_unit_growth']:.0%} a year, too "
                "little to measure "
                "what a new store sells",
            }
        )
    mode = "segments" if use_segments else "stores" if use_stores else "comp"

    def fy(s: dict[str, float], n: int = 4) -> dict[str, float]:
        return {_fy(e): round(v, n) for e, v in s.items()}

    memo = {
        k: fy(series(k))
        for k in ("traffic", "ticket", "comp_digital", "digital_share", "sales_per_sqft", "comp_us")
    }
    sqft = series("sqft") or series("sqft_gross")
    capex_rows = {k: fy(series(k)) for k in CAPEX if series(k)}
    found: tuple[tuple[str, Any], ...] = (
        ("Traffic and ticket", memo["traffic"] and memo["ticket"]),
        ("Capital spending by purpose", capex_rows),
        ("Selling space", sqft),
        ("Online share of sales", memo["digital_share"] or memo["comp_digital"]),
    )
    for what, seen in found:
        if not seen:
            excluded.append(
                {"what": what, "why": "not found in the annual reports and year-end releases read"}
            )
    block: dict[str, Any] = {
        "mode": mode,
        "fy_end": end,
        "module": module_id,
        "format": {k: fmt[k] for k in ("id", "label", "sales_per_store") if k in fmt},
        "sales": fy(sales),
        "sales52": fy(sales52),
        "growth52": fy(g52),
        "comp": fy(comp),
        "comp_from": comp_from,
        "noncomp": fy(noncomp),
        "streams": {k: fy(v) for k, v in streams.items()},
        "other_income": fy(other),
        "stores": fy(stores),
        "unit_growth": fy(unit),
        "avg_unit_growth": fy(avg_unit),
        "productivity": fy(prod),
        "opened": fy(series("opened")),
        "closed": fy(series("closed")),
        "sqft": fy(sqft),
        "sqft_kind": "selling" if series("sqft") else "gross" if sqft else "",
        "segments": [
            {**s, **{k: fy(s[k]) for k in ("sales", "comp", "stores", "sqft", "op_income", "growth")}}
            for s in segs
        ]
        if use_segments
        else [],
        "calendar": {
            "rule": cal.rule.text,
            "why": cal.rule.why,
            "weeks": {_fy(e): w for e, w in cal.weeks.items()},
            "extra": {_fy(e): round(w, 6) for e, (w, _y) in week.items() if w},
            "extra_from": {_fy(e): y for e, (_w, y) in week.items() if y},
            "ahead": ahead,
            "ahead_share": [round(x, 6) for x in ahead_share],
        },
        "capex_split": capex_rows,
        "cost": {k: cfg[k] for k in ("fixed_cost_share", "leverage_point")},
        "leases": lease_basis(data.get("leases") or {}, base),
        "excluded": excluded,
        "sources": sources,
        **{k: v for k, v in memo.items() if v},
    }
    return block, ""


def lease_basis(leases: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """How leases are treated, in words and figures. One basis everywhere: operating lease rent is an
    operating cost inside EBITDA, so the operating lease liability is not debt and is not in enterprise
    value. Counting it in one and not the other would misstate EV/EBITDA."""
    liability, cost = _f(leases.get("operating_liability")), _f(leases.get("operating_cost"))
    text = (
        "Lease basis: operating lease rent is an operating cost (inside EBITDA), so operating lease "
        "liabilities are not counted as debt, in enterprise value or in leverage. Compare only "
        "with multiples "
        "on the same basis"
    )
    out: dict[str, Any] = {"basis": "operating leases excluded"}
    if str(leases.get("end") or "") != str(base.get("fy_end") or "") or liability is None:
        return {**out, "text": text + ". No operating lease liability is tagged for the base year."}
    out["operating_liability"] = liability
    text += f". Operating lease liabilities at the base year end: ${liability:,.0f}M"
    ebit, da, debt = _f(base.get("operating_income")), _f(base.get("da")), _f(base.get("debt"))
    if cost and ebit is not None and da is not None and debt is not None and ebit + da > 0:
        out["operating_cost"] = cost
        out["leverage"] = round(debt / (ebit + da), 2)
        out["leverage_adjusted"] = round((debt + liability) / (ebit + da + cost), 2)
        text += (
            f"; debt is {out['leverage']:.1f}x EBITDA, and {out['leverage_adjusted']:.1f}x with "
            "leases added to "
            "debt and rent added back"
        )
    return {**out, "text": text + "."}


def _days(a: str, b: str) -> int:
    from datetime import date

    return (date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days


def retail_rates(block: dict[str, Any], rates: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """History of the template's drivers, for the defaults, the ranges and the page."""
    out: dict[str, dict[str, Any]] = {}

    def put(name: str, by_year: dict[str, float]) -> None:
        by_year = {k: v for k, v in sorted(by_year.items()) if v is not None}
        if not by_year:
            return
        vals = list(by_year.values())
        out[name] = {
            "by_year": {k: round(v, 4) for k, v in by_year.items()},
            "last": round(vals[-1], 4),
            "avg3": round(sum(vals[-3:]) / len(vals[-3:]), 4),
            "min": round(min(vals), 4),
            "max": round(max(vals), 4),
            "years": list(by_year)[-3:],
        }

    def label(k: str) -> str:  # base_rates names years as the history table does
        known = (rates.get("revenue_growth") or rates.get("gross_margin") or {}).get("by_year") or {}
        return k + "A" if any(str(x).endswith("A") for x in known) else k

    def named(s: dict[str, float]) -> dict[str, float]:
        return {label(k): v for k, v in s.items()}

    put("comp_sales", named(block["comp"]))
    put("noncomp_growth", named(block["noncomp"]))
    put("new_store_productivity", named(block["productivity"]))
    stores = block["stores"]
    years = list(stores)
    put("net_new_stores", named({b: stores[b] - stores[a] for a, b in zip(years, years[1:], strict=False)}))
    oi = block["other_income"]
    ys = list(oi)
    put(
        "other_income_growth",
        named({b: oi[b] / oi[a] - 1 for a, b in zip(ys, ys[1:], strict=False) if oi[a]}),
    )
    for s in block["segments"]:
        put(COMP + s["id"], named(s["comp"]))
        put(
            OTHER + s["id"],
            named(
                {
                    y: g - s["comp"].get(y, 0.0)
                    for y, g in s["growth"].items()
                    if not s["comp"] or y in s["comp"]
                }
            ),
        )
    if oi:
        gm = (rates.get("gross_margin") or {}).get("by_year") or {}
        merch = {}
        for y, sales in block["sales"].items():
            g = gm.get(label(y), gm.get(y))
            if g is not None and sales:
                rev = sales + oi.get(y, 0.0)
                merch[y] = 1 - rev * (1 - float(g)) / sales
        put("merch_margin", named(merch))
    return out


# ------------------------------------------------------------------ the driver list
def required_drivers(base: dict[str, Any], general: list[str] | None = None) -> list[str]:
    from erw.engine import forecast

    if general is None:
        general = forecast.required_drivers(general_base(base))
    b = base["retail"]
    out: list[str] = []
    if b["mode"] == "segments":
        for s in b["segments"]:
            out += [*([COMP + s["id"]] if s["comp"] else []), OTHER + s["id"]]
    elif b["mode"] == "stores":
        out += ["comp_sales", "net_new_stores", "new_store_productivity"]
    else:
        out += ["comp_sales", "noncomp_growth"]
    if b["streams"]:
        out.append("other_income_growth")
    for d in general:
        if d == "revenue_growth" or d.startswith(model3.SEG_PREFIX):
            continue
        if d == "buyback_pct":
            out.append("buyback_fcf_pct")
        else:
            out.append(d)
    if _leverages(base):
        out += ["fixed_cost_share", "leverage_point"]
    return out


def _leverages(base: dict[str, Any]) -> bool:
    return base.get("gross_profit") is not None and base.get("operating_income") is not None


def general_base(base: dict[str, Any]) -> dict[str, Any]:
    return {**base, "template": ""}


# ------------------------------------------------------------------ the build
def build(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> dict[str, Any]:
    """One case's sales build: rows aligned with the forecast periods, and the general drivers they give."""
    b = base["retail"]
    periods = list(base["periods"])
    cal = b["calendar"]
    fy0 = _fy(b["fy_end"])
    w0 = float(cal["extra"].get(fy0, 0.0))
    sales0 = float(b["sales"][fy0])
    other0 = float(b["other_income"].get(fy0, 0.0))
    under = sales0 / (1 + w0)
    segs = {s["id"]: float(s["sales"][fy0]) / (1 + w0) for s in b["segments"]}
    gap = under - sum(segs.values())  # rounding between the segments and net sales, held
    stores_hist = list(b["stores"].values())
    st1 = stores_hist[-1] if stores_hist else 0.0
    st2 = stores_hist[-2] if len(stores_hist) > 1 else st1
    rows: dict[str, list[Any]] = {
        k: []
        for k in (
            "opening",
            "comp_dollars",
            "new_dollars",
            "underlying",
            "week",
            "sales",
            "other_income",
            "revenue",
            "comp",
            "growth52",
            "stores",
            "leverage",
            "mix",
        )
    }
    seg_rows: dict[str, dict[str, list[float]]] = {
        i: {"sales": [], "comp": [], "other": [], "sales52": []} for i in segs
    }
    general: dict[str, dict[str, float]] = {k: {} for k in ("revenue_growth", "gross_margin", "opex_factor")}
    # with quarters of the first year reported, that year's margins are theirs: mix and cost leverage count
    # from the year after it
    start = 1 if b.get("first_year_reported") else 0
    share0 = other0 / (sales0 + other0) if sales0 + other0 else 0.0
    prev_rev = sales0 + other0
    other = other0
    lev = 1.0
    for i, p in enumerate(periods):
        opening = under
        if b["mode"] == "segments":
            comp_d = new_d = 0.0
            weight = comp_w = 0.0
            for s in b["segments"]:
                k = s["id"]
                v0 = segs[k]
                c, o = _d(drivers, COMP + k, p), _d(drivers, OTHER + k, p)
                segs[k] = v0 * (1 + c + o)
                comp_d += v0 * c
                new_d += v0 * o
                if s["comp"]:
                    weight += v0
                    comp_w += v0 * c
                seg_rows[k]["comp"].append(c)
                seg_rows[k]["other"].append(o)
                seg_rows[k]["sales52"].append(segs[k])
            comp = comp_w / weight if weight else 0.0
            under = sum(segs.values()) + gap
        else:
            comp = _d(drivers, "comp_sales", p)
            if b["mode"] == "stores":
                st0 = max(st1 + _d(drivers, "net_new_stores", p), 0.0)
                avg = (st0 + st1) / (st1 + st2) - 1 if st1 + st2 else 0.0
                add = avg * _d(drivers, "new_store_productivity", p)
                st2, st1 = st1, st0
            else:
                add = _d(drivers, "noncomp_growth", p)
            comp_d, new_d = opening * comp, opening * add
            under = opening * (1 + comp + add)
        w = float(cal["ahead_share"][i]) if i < len(cal["ahead_share"]) else 0.0
        sales = under * (1 + w)
        for k in segs:
            seg_rows[k]["sales"].append(segs[k] * (1 + w))
        other *= 1 + _d(drivers, "other_income_growth", p)
        rev = sales + other
        # part of a store's cost does not move with sales: below the leverage point it weighs more
        if i >= start:
            lev *= 1 + _d(drivers, "fixed_cost_share", p) * (_d(drivers, "leverage_point", p) - comp)
        general["revenue_growth"][p] = rev / prev_rev - 1 if prev_rev else 0.0
        # other income has no cost of goods: a larger share of it lifts gross margin at the same merchandise
        # margin (the driver is gross margin at the reference year's mix)
        share = other / rev if rev else 0.0
        if i < start:
            share0 = share
        mix = 0.0
        if "gross_margin" in drivers:
            gm = _d(drivers, "gross_margin", p)
            mix = (1 - gm) * (share - share0) / (1 - share0) if share0 < 1 else 0.0
            general["gross_margin"][p] = gm + mix
        general["opex_factor"][p] = lev
        prev_rev = rev
        for key, v in (
            ("opening", opening),
            ("comp_dollars", comp_d),
            ("new_dollars", new_d),
            ("underlying", under),
            ("week", sales - under),
            ("sales", sales),
            ("other_income", other),
            ("revenue", rev),
            ("comp", comp),
            ("growth52", under / opening - 1 if opening else 0.0),
            ("stores", st1 if b["mode"] == "stores" else None),
            ("leverage", lev),
            ("mix", mix),
        ):
            rows[key].append(v)
    return {"rows": rows, "segments": seg_rows, "general": general}


COST_DRIVERS = ("opex_pct", "sga_pct")


def to_general(
    base: dict[str, Any], drivers: dict[str, dict[str, float]]
) -> tuple[dict[str, dict[str, float]], dict[str, Any]]:
    """The general model's drivers for one retail case, and the build."""
    b = build(base, drivers)
    own = lambda k: k in SPECS or k.startswith((COMP, OTHER, model3.SEG_PREFIX))  # noqa: E731
    d = {k: dict(v) for k, v in drivers.items() if not own(k)}
    g = b["general"]
    d["revenue_growth"] = g["revenue_growth"]
    if g["gross_margin"]:
        d["gross_margin"] = g["gross_margin"]
    for key in COST_DRIVERS:
        if key in d:
            d[key] = {p: v * g["opex_factor"].get(p, 1.0) for p, v in d[key].items()}
    return d, b


def can_project(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> bool:
    need = [d for d in required_drivers(base) if d in SPECS or d.startswith((COMP, OTHER))]
    margin = any(k in drivers for k in ("gross_margin", "ebit_margin"))
    return margin and all(k in drivers for k in need if k not in ("fixed_cost_share", "leverage_point"))


def complete(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> bool:
    from erw.engine import forecast

    periods = base["periods"]
    own = [
        d
        for d in required_drivers(base)
        if d in SPECS or d.startswith((COMP, OTHER)) or d == "buyback_fcf_pct"
    ]
    if not all(all(p in drivers.get(k, {}) for p in periods) for k in own):
        return False
    general, _ = to_general(base, drivers)
    general.setdefault("buyback_pct", {p: 0.0 for p in periods})  # buybacks come from free cash flow
    return forecast.complete(general_base(base), general)


def project(
    base: dict[str, Any], drivers: dict[str, dict[str, float]], settings_: dict[str, Any] | None = None
) -> dict[str, Any]:
    general, b = to_general(base, drivers)
    st = model3.project(base, general, settings_)
    st["template"] = TEMPLATE
    _decorate(base, b, st)
    return st


def _decorate(base: dict[str, Any], b: dict[str, Any], st: dict[str, Any]) -> None:
    """The ``retail`` block of a projected case: rows aligned with ``st["periods"]`` (base year first)."""
    r = base["retail"]
    fy0 = _fy(r["fy_end"])
    w0 = float(r["calendar"]["extra"].get(fy0, 0.0))
    inc, bs, cf = st["income_statement"], st["balance_sheet"], st["cash_flow"]
    rows = b["rows"]

    def col(first: Any, rest: list[Any], n: int = 2) -> list[float | None]:
        return [_r(_f(first), n), *[_r(_f(v), n) for v in rest]]

    sales0 = float(r["sales"][fy0])
    sales = col(sales0, rows["sales"])
    other = col(
        r["other_income"].get(fy0) if r["streams"] else None,
        rows["other_income"] if r["streams"] else [None] * len(rows["sales"]),
    )
    cogs = [_f(v) for v in inc.get("cogs") or []]
    opex = [_f(v) for v in inc.get("operating_expenses") or []]
    rev = [_f(v) for v in inc["revenue"]]
    merch = [1 - c / s if c is not None and s else None for c, s in zip(cogs, sales, strict=False)]
    prior = list(r["growth52"].values())
    out: dict[str, Any] = {
        "sales": sales,
        "other_income": other,
        "comp": col(r["comp"].get(fy0), rows["comp"], 4),
        "growth52": col(prior[-1] if prior else None, rows["growth52"], 4),
        "bridge": {
            k: [None, *[_r(v) for v in rows[k]]]
            for k in ("opening", "comp_dollars", "new_dollars", "underlying", "week", "sales")
        },
        "mode": r["mode"],
        "week": col(sales0 - sales0 / (1 + w0), rows["week"]),
        "weeks": [r["calendar"]["weeks"].get(fy0), *r["calendar"]["ahead"][: len(rows["sales"])]],
        "merch_margin": [_r(v, 4) for v in merch],
        "opex_pct": [_r(o / v if o is not None and v else None, 4) for o, v in zip(opex, rev, strict=False)],
        "leverage": col(1.0, rows["leverage"], 5),
        "mix": col(None, rows["mix"], 5),
        "segments": {
            s["id"]: {
                "label": s["label"],
                "sales": col(s["sales"][fy0], b["segments"][s["id"]]["sales"]),
                "comp": col(s["comp"].get(fy0), b["segments"][s["id"]]["comp"], 4) if s["comp"] else None,
                "other": [None, *[_r(v, 4) for v in b["segments"][s["id"]]["other"]]],
            }
            for s in r["segments"]
        },
    }
    if r["mode"] == "stores":
        stores = col(r["stores"].get(fy0), rows["stores"], 0)
        out["stores"] = stores
        first = list(r["stores"].values())
        seq = [first[-2] if len(first) > 1 else None, *stores]
        out["sales_per_store"] = [
            _r(s / ((a + c) / 2)) if s is not None and a and c else None
            for s, a, c in zip(sales, seq, seq[1:], strict=False)
        ]
    sq = r["sqft"].get(fy0)
    if sq and r["mode"] == "stores" and out["stores"][0]:
        per = sq / out["stores"][0]
        out["sqft"] = [_r(s * per, 3) if s is not None else None for s in out["stores"]]
        out["sales_per_sqft"] = [
            _r(s / q, 1) if s is not None and q else None for s, q in zip(sales, out["sqft"], strict=False)
        ]
    split = {k: v[fy0] for k, v in r["capex_split"].items() if fy0 in v}
    capex = [_f(v) for v in cf.get("capex") or []]
    if split and sum(split.values()):
        tot = sum(split.values())
        out["capex"] = {
            k: [_r(abs(c) * v / tot) if c is not None else None for c in capex] for k, v in split.items()
        }
    inv = [_f(v) for v in bs.get("inventory") or []]
    out["inventory_turn"] = [
        _r(c / i, 2) if c is not None and i else None for c, i in zip(cogs, inv, strict=False)
    ]
    extra = ", ".join(k for k, w in r["calendar"]["weeks"].items() if w == 53)
    ahead = ", ".join(p for p, w in zip(base["periods"], r["calendar"]["ahead"], strict=False) if w == 53)
    out["notes"] = [
        f"{MODES[r['mode']]}. Comparable sales {r['comp_from']}. Online orders are inside "
        "comparable sales and "
        "are not added again.",
        (
            f"The fiscal year ends on {r['calendar']['rule']}: 53-week years {extra or 'none in the history'}"
            + (f", next {ahead}" if ahead else ", none in the forecast")
            + ". Growth is on 52-week years; the extra week is its own line."
            if r["calendar"]["rule"]
            else f"Fiscal calendar: {r['calendar']['why']}"
        ),
        *([r["leases"]["text"]] if (r.get("leases") or {}).get("text") else []),
        *(f"Left out: {x['what'].lower()}: {x['why']}." for x in r["excluded"]),
    ]
    st["retail"] = out


# ------------------------------------------------------------------ defaults
def _glide(v0: float, target: float, keep: float, n: int) -> list[float]:
    return [round(target + (v0 - target) * keep ** (i + 1), 4) for i in range(n)]


def _recent(hist: dict[str, Any] | None, n: int = 3) -> float | None:
    vals = [float(v) for v in ((hist or {}).get("by_year") or {}).values()]
    return statistics.median(vals[-n:]) if vals else None


def comp_drivers(base: dict[str, Any]) -> list[str]:
    """The comparable-sales drivers (the template's growth lever); a segment's whole growth where it
    reports none."""
    b = base["retail"]
    if b["mode"] != "segments":
        return ["comp_sales"]
    return [(COMP if s["comp"] else OTHER) + s["id"] for s in b["segments"]]


def default_cases(
    base: dict[str, Any],
    rates: dict[str, Any],
    price: dict[str, Any] | None,
    general_cases: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Base, upside and downside from the company's own record. Comparable sales close half the distance to
    their own five-year median each year; margins move to theirs; new
    stores keep the recent pace; the cases move comparable sales by
    their own past swings and the operating margin by its own."""
    cfg = settings(base["retail"]["module"])
    b = base["retail"]
    periods: list[str] = list(base["periods"])
    n = len(periods)
    keep = float(cfg["comp_persistence"])
    gen = {(a["case"], a["driver"]): a for a in general_cases}
    lever = set(comp_drivers(base))
    sp = driver_tree.spread_of(
        [
            ("comparable sales", dict((rates.get("comp_sales") or {}).get("by_year") or {}), True),
            ("revenue growth", dict((rates.get("revenue_growth") or {}).get("by_year") or {}), True),
        ]
    )
    m_sp = margin_spread(rates, cfg)
    paths: dict[str, tuple[list[float], str, str]] = {}
    for d in required_drivers(base):
        h = rates.get(d)
        if d == "comp_sales" or d.startswith(COMP):
            long_run, whose = long_run_comp(h, cfg)
            c0 = _clip(float(h["last"]), -0.15, 0.15) if h else long_run
            paths[d] = (
                _glide(c0, long_run, keep, n),
                f"Last year's {c0:.1%}, moving to {long_run:.1%} ({whose}), {1 - keep:.0%} of the "
                "distance each year",
                "Sales growth at stores open more than a year, online orders included where the company "
                "counts them. Strong and weak years fade fast at retailers. Replace with guidance or traffic "
                "and ticket.",
            )
        elif d.startswith(OTHER) and d in lever:  # a segment that reports no comparable sales
            g0 = _clip(_recent(h) or 0.0, -0.05, 0.10)
            paths[d] = (
                _glide(g0, 0.03, 0.8, n),
                f"Median of the last three years {g0:.1%}, moving slowly to 3%",
                "Whole growth of a segment that reports no comparable sales, currency included.",
            )
        elif d == "noncomp_growth" or d.startswith(OTHER):
            g0 = _clip(_recent(h) or 0.0, -0.03, 0.05)
            paths[d] = (
                _glide(g0, 0.0, 0.8, n),
                f"Median of the last three years {g0:+.1%}, fading",
                "Growth that is not comparable sales: stores opened less stores closed, and anything else.",
            )
        elif d == "net_new_stores":
            v = [float(x) for x in ((h or {}).get("by_year") or {}).values()][-2:]
            m = sum(v) / len(v) if v else 0.0
            paths[d] = (
                [round(m)] * n,
                "Average of the last two years, held",
                "Stores opened less stores closed.",
            )
        elif d == "new_store_productivity":
            q = _recent(h)
            v1 = _clip(q, 0.3, 1.3) if q is not None else float(cfg["productivity"])
            paths[d] = (
                [round(v1, 2)] * n,
                "Median of the last three years"
                if q is not None
                else "Library default: no history to measure it",
                "Sales a net new store adds in its first two years against an average store, after "
                "sales taken "
                "from nearby stores.",
            )
        elif d == "other_income_growth":
            g0 = _clip(_recent(h) or 0.03, -0.10, 0.12)
            paths[d] = (
                _glide(g0, 0.03, 0.8, n),
                f"Median of the last three years {g0:.1%}, moving slowly to 3%",
                f"{', '.join(STREAMS[k] for k in b['streams'])}: income with no cost of goods.",
            )
        elif d == "fixed_cost_share":
            paths[d] = (
                [float(cfg["fixed_cost_share"])] * n,
                "Library assumption: " + str(cfg.get("fixed_cost_why") or ""),
                "Share of operating cost that does not move with sales.",
            )
        elif d == "leverage_point":
            paths[d] = (
                [float(cfg["leverage_point"])] * n,
                "Library assumption: " + str(cfg.get("leverage_why") or ""),
                "Comparable sales at which operating cost keeps its share of revenue.",
            )
        elif d == "buyback_fcf_pct":
            share, how = _buyback(base, rates)
            paths[d] = ([share] * n, how, "Buybacks paid from free cash flow, after the dividend.")
    paths_all = set(required_drivers(base))
    out: list[dict[str, Any]] = []
    for case in driver_tree.CASES:
        sign = driver_tree.CASE_SIGN[case]
        for d in required_drivers(base):
            if d in paths:
                vals, method, why = paths[d]
                vals = list(vals)
                if d in lever:
                    vals = [
                        round(v + driver_tree.case_shift(case, i, n, float(sp["value"])), 4)
                        for i, v in enumerate(vals)
                    ]
            else:
                g = gen.get(("base", d)) or {}
                vals = [float((g.get("values") or {}).get(p, 0.0)) for p in periods]
                method, why = str(g.get("method") or ""), str(g.get("rationale") or "")
                if d == "buyback_price" and (case, d) in gen:
                    vals = [float(gen[(case, d)]["values"][p]) for p in periods]
                if d in MARGINS and rates.get(d):
                    vals, method = _margin_path(rates[d], float(cfg["margin_persistence"]), n)
            if d == ("gross_margin" if "gross_margin" in paths_all else "ebit_margin") and sign:
                vals = [round(v + sign * m_sp, 4) for v in vals]
                method += f"; {case} moves it {sign * m_sp:+.1%}, the spread of its own operating margin"
            out.append(
                {
                    "driver": d,
                    "case": case,
                    "values": dict(zip(periods, vals, strict=True)),
                    "rationale": why,
                    "method": method,
                    "evidence_ids": [],
                    "is_outlier": False,
                    "outlier_justification": "",
                }
            )
    return out


def long_run_comp(h: dict[str, Any] | None, cfg: dict[str, Any]) -> tuple[float, str]:
    """(the rate comparable sales settle at, whose rate it is): the company's own five-year median, inside
    the library's range, else the library's."""
    vals = [float(v) for v in ((h or {}).get("by_year") or {}).values()][-5:]
    if len(vals) < 3:
        return float(cfg["comp_long_run"]), "library assumption: too few years of its own"
    lo, hi = cfg["comp_long_run_range"]
    own = statistics.median(vals)
    used = _clip(own, float(lo), float(hi))
    return round(used, 4), f"median of its last {len(vals)} years" + (
        "" if used == own else ", held in range"
    )


MARGINS = ("gross_margin", "opex_pct", "sga_pct", "ebit_margin")


def _margin_path(h: dict[str, Any], keep: float, n: int) -> tuple[list[float], str]:
    """A margin or cost ratio from its latest level towards its own five-year median. Gross margin and costs
    follow the same rule, so the operating margin between them never mixes two periods."""
    v0, how = latest.level(h, "last")
    vals = [float(v) for v in (h.get("by_year") or {}).values()][-5:]
    if len(vals) < 3:
        return [round(v0, 4)] * n, how
    mid = statistics.median(vals)
    return (
        [round(mid + (v0 - mid) * keep ** (i + 1), 4) for i in range(n)],
        f"{how}, moving to its median of the last {len(vals)} years ({mid:.1%}), {1 - keep:.0%} of "
        "the distance "
        "each year",
    )


def margin_spread(rates: dict[str, Any], cfg: dict[str, Any]) -> float:
    """How far a case moves the margin: the standard deviation of the company's own operating margin over
    five years, inside the library's bounds (a few tenths of a point for a warehouse club, points for a
    department store)."""
    vals = [float(v) for v in ((rates.get("ebit_margin") or {}).get("by_year") or {}).values()][-5:]
    sd = statistics.stdev(vals) if len(vals) >= 3 else float(cfg["margin_spread_min"])
    return round(_clip(sd, float(cfg["margin_spread_min"]), float(cfg["margin_spread_max"])), 4)


def _buyback(base: dict[str, Any], rates: dict[str, Any]) -> tuple[float, str]:
    """Buybacks % free cash flow: the median of the last three years' share of net income, over cash flow
    per dollar of net income, and never more than is left after the dividend."""
    bb, fcf, div = (
        _recent(rates.get("buyback_pct")),
        _recent(rates.get("fcf_to_ni")),
        _recent(rates.get("dividend_pct")),
    )
    if bb is None or not fcf or fcf <= 0:
        return 0.0, "No buyback or free cash flow history: none assumed"
    want, room = bb / fcf, max(1 - (div or 0.0) / fcf, 0.0)
    v = _clip(min(want, room), 0.0, 1.0)
    how = f"Median of the last three years ({want:.0%} of free cash flow)"
    if want > room:
        how += f", held at the {room:.0%} left after the dividend"
    return round(v, 4), how


# ------------------------------------------------------------------ the year in progress
def apply_current_year(
    base: dict[str, Any], rows: list[dict[str, Any]], estimates: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Each case's first forecast year set so revenue equals the current year's estimate (reported quarters
    plus the guided or estimated rest). The whole gap goes to comparable sales, the part of the build that
    moves from year to year; later years close half the distance to their default each year."""
    if not estimates or not is_retail(base):
        return rows
    periods = list(base["periods"])
    keep = float(settings(base["retail"]["module"])["comp_persistence"])
    by: dict[str, dict[str, dict[str, float]]] = {}
    for r in rows:
        by.setdefault(r["case"], {})[r["driver"]] = dict(r.get("values") or {})
    lever = comp_drivers(base)
    out = [dict(r) for r in rows]
    for case, est in estimates.items():
        total = _f(est.get("total"))
        have = by.get(case) or {}
        if total is None or any(d not in have for d in lever):
            continue
        b = build(base, have)["rows"]
        scale = b["opening"][0] * (1 + float(base["retail"]["calendar"]["ahead_share"][0]))
        if not scale:
            continue
        gap = (total - b["revenue"][0]) / scale
        for r in out:
            if r["case"] != case or r["driver"] not in lever:
                continue
            first = not str(r.get("method") or "").startswith(driver_tree.CURRENT_METHOD)
            vals = dict(r["values"])
            for i, p in enumerate(periods if first else periods[:1]):
                vals[p] = round(float(vals[p]) + gap * keep**i, 6)
            how = str(est.get("method") or "")
            r["values"] = vals
            r["method"] = f"{driver_tree.CURRENT_METHOD}: {how}".strip()
            note = f"{periods[0]} is set by the quarters reported so far ({how})."
            why = str(r.get("outlier_justification") or "").strip()
            if note not in why:
                r["outlier_justification"] = f"{why} {note}".strip()
    return out


# ------------------------------------------------------------------ sliders
def is_retail_drivers(drivers: dict[str, Any]) -> bool:
    return "comp_sales" in drivers or any(d.startswith((COMP, OTHER)) for d in drivers)


def scale_growth(drivers: dict[str, dict[str, float]], k: float) -> dict[str, dict[str, float]]:
    d = copy.deepcopy(drivers)
    for key in d:
        if key in ("comp_sales", "noncomp_growth", "net_new_stores", "other_income_growth") or key.startswith(
            (COMP, OTHER)
        ):
            d[key] = {p: v * k for p, v in d[key].items()}
    return d


def shift_margin(drivers: dict[str, dict[str, float]], dm: float) -> dict[str, dict[str, float]]:
    d = copy.deepcopy(drivers)
    key, sign = next(
        ((k, s) for k, s in (("sga_pct", -1.0), ("opex_pct", -1.0), ("ebit_margin", 1.0)) if k in d),
        ("", 0.0),
    )
    if key:
        d[key] = {p: v + sign * dm for p, v in d[key].items()}
    return d


__all__ = [
    "CAPEX",
    "COMP",
    "MODES",
    "OTHER",
    "SPECS",
    "STREAMS",
    "TEMPLATE",
    "apply_current_year",
    "build",
    "can_project",
    "comp_drivers",
    "complete",
    "default_cases",
    "is_retail",
    "is_retail_drivers",
    "margin_spread",
    "project",
    "required_drivers",
    "retail_base",
    "retail_rates",
    "scale_growth",
    "settings",
    "shift_margin",
    "to_general",
]
