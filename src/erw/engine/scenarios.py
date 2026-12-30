"""Bull / base / bear scenarios for Stage 5, each tied to the named drivers that make it (pure).

The cases and their probabilities are the Stage 4 forecast's (``assumptions`` per case, ``case_weights``);
this module only reads them. A scenario lists the drivers whose values differ most from the base case:
the forecast rows (revenue growth, margins, segment growth ...) and, where the driver-trees session built
them, the input nodes of active revenue trees (units, price, subscribers ...), via
``erw.engine.driver_tree.trees_of``. Each case carries its price target (primary method), DCF value and
probability; the probability-weighted target and the skew (bull upside over bear downside) follow.
"""

from __future__ import annotations

from typing import Any

from erw.engine import shocks

CASE_NAMES = {"upside": "Bull", "base": "Base", "downside": "Bear"}
LABELS = {
    "revenue_growth": "Revenue growth",
    "gross_margin": "Gross margin",
    "ebit_margin": "Operating margin",
    "opex_pct": "Operating expenses / revenue",
    "rd_pct": "R&D / revenue",
    "sga_pct": "SG&A / revenue",
    "other_opex_pct": "Other opex / revenue",
    "capex_pct": "Capex / revenue",
    "da_pct": "D&A / revenue",
    "nwc_pct": "Working capital / revenue",
    "tax_rate": "Tax rate",
    "payout_pct": "Payout ratio",
    "dividend_pct": "Dividends / net income",
    "buyback_pct": "Buybacks / net income",
    "sbc_pct": "SBC / revenue",
    "dso": "Receivable days",
    "dio": "Inventory days",
    "dpo": "Payable days",
    "debt_rate": "Interest rate on debt",
}
TOP = 5
# Stage 4 driver kind (erw.engine.model3.DriverSpec.kind) -> how the value is written
UNIT_OF_KIND = {"days": "days", "money": "usd_m", "price": "usd"}


def _unit(driver: str, base: dict[str, Any]) -> str:
    """pct for growth, margins, rates and payouts; days; usd_m for $M amounts; usd for a per-share price."""
    from erw.engine import model3

    return UNIT_OF_KIND.get(model3.spec(driver, base).kind, "pct")


def _avg(values: dict[str, Any] | None) -> float | None:
    v = [float(x) for x in (values or {}).values() if isinstance(x, int | float)]
    return sum(v) / len(v) if v else None


def _label(driver: str, base: dict[str, Any]) -> str:
    if driver.startswith("seg:"):
        lid = driver[4:]
        name = next((s.get("label") for s in base.get("segments") or [] if s.get("line_id") == lid), lid)
        return f"{name} growth"
    return LABELS.get(driver, driver.replace("_", " ").capitalize())


def named_drivers(forecast: dict[str, Any], case: str) -> list[dict[str, Any]]:
    """The drivers that set ``case`` apart from base, largest relative difference first."""
    base = (forecast.get("schedules") or {}).get("base") or {}
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for a in forecast.get("assumptions") or []:
        if a.get("case") in (case, "base"):
            rows[(str(a.get("case")), str(a.get("driver")))] = a.get("values") or {}
    out: list[dict[str, Any]] = []
    for (c, d), vals in rows.items():
        if c != case:
            continue
        mine, theirs = _avg(vals), _avg(rows.get(("base", d)))
        if mine is None or theirs is None or abs(mine - theirs) < 1e-9:
            continue
        unit = _unit(d, base)
        diff = mine - theirs
        out.append(
            {
                "key": d,
                "label": _label(d, base),
                "value": mine,
                "base": theirs,
                "diff": diff,
                "unit": unit,
                # 1pp of a ratio weighs like a 1% change of a level (days, $M, $ per share)
                "weight": abs(diff) / 0.05 if unit == "pct" else abs(diff) / (abs(theirs) or 1.0) / 0.05,
                "source": "Stage 4 forecast",
            }
        )
    try:
        from erw.engine import driver_tree as dt

        for tree in dt.trees_of(forecast):
            if not tree.get("active"):
                continue
            for n in tree.get("nodes") or []:
                if n.get("role") != "input":
                    continue
                vals = n.get("values") or {}
                mine, theirs = _avg(vals.get(case)), _avg(vals.get("base"))
                if mine is None or theirs is None or abs(mine - theirs) < 1e-9:
                    continue
                rel = abs(mine - theirs) / abs(theirs) if theirs else abs(mine - theirs)
                out.append(
                    {
                        "key": f"{tree.get('key')}.{n.get('key')}",
                        "label": f"{tree.get('label', '')}: {n.get('label', n.get('key'))}",
                        "value": mine,
                        "base": theirs,
                        "diff": mine - theirs,
                        "unit": n.get("unit", ""),
                        "weight": rel / 0.05,
                        "source": "Stage 4 driver tree",
                    }
                )
    except Exception:  # driver trees are optional
        pass
    out.sort(key=lambda r: -r["weight"])
    return out[:TOP]


def fmt_driver(d: dict[str, Any]) -> str:
    u = d.get("unit")
    if u == "pct":
        return f"{d['label']} {d['value']:.1%} ({d['diff'] * 100:+.1f}pp vs base)"
    if u == "days":
        return f"{d['label']} {d['value']:.0f} ({d['diff']:+.0f} days vs base)"
    rel = d["diff"] / d["base"] if d.get("base") else None
    tail = f" ({rel:+.0%} vs base)" if rel is not None else ""
    if u == "usd":
        return f"{d['label']} ${d['value']:,.2f}{tail}"
    if u == "usd_m":
        return f"{d['label']} ${d['value']:,.0f}M{tail}"
    return f"{d['label']} {d['value']:,.4g}{tail}"


def build(
    forecast: dict[str, Any],
    cases: dict[str, Any],
    case_weights: dict[str, float],
    price_target: dict[str, Any] | None,
    price: float | None,
    dcf_applies: bool = True,
) -> dict[str, Any]:
    """{cases: {case: {name, probability, target, dcf, drivers, summary}}, expected_target, expected_dcf,
    skew}. Empty without at least two cases. ``dcf`` is None for every case when the method choice excludes
    an unlevered DCF (a bank): the engine still computes one, but it values nothing the business has."""
    if len(cases) < 2:
        return {}
    pt_cases = (price_target or {}).get("cases") or {}
    out_cases: dict[str, Any] = {}
    for case in [c for c in ("upside", "base", "downside") if c in cases] + [
        c for c in cases if c not in CASE_NAMES
    ]:
        drivers = [] if case == "base" else named_drivers(forecast, case)
        target = (pt_cases.get(case) or {}).get("target")
        dcf = (cases.get(case) or {}).get("blended") if dcf_applies else None
        val = target if target is not None else dcf
        out_cases[case] = {
            "name": CASE_NAMES.get(case, case.capitalize()),
            "probability": case_weights.get(case, 0.0),
            "target": target,
            "dcf": dcf,
            "vs_price": (val / price - 1) if val is not None and price else None,
            "drivers": drivers,
            "risks": [
                {"label": s["label"], "effects": [e["text"] for e in s["effects"]]}
                for s in shocks.summary(forecast, case)
            ],
            "summary": "; ".join(fmt_driver(d) for d in drivers[:3])
            if drivers
            else ("The Stage 4 base case." if case == "base" else "Same drivers as base."),
        }
    tot = sum(c["probability"] for c in out_cases.values())

    def exp(k: str) -> float | None:
        vals = [(c[k], c["probability"]) for c in out_cases.values() if c[k] is not None]
        w = sum(p for _, p in vals)
        return sum(v * p for v, p in vals) / w if vals and w else None

    up = (out_cases.get("upside") or {}).get("target") or (out_cases.get("upside") or {}).get("dcf")
    mid = (out_cases.get("base") or {}).get("target") or (out_cases.get("base") or {}).get("dcf")
    dn = (out_cases.get("downside") or {}).get("target") or (out_cases.get("downside") or {}).get("dcf")
    skew = (up - mid) / (mid - dn) if None not in (up, mid, dn) and mid != dn else None  # type: ignore[operator]
    return {
        "cases": out_cases,
        "probabilities_sum": tot,
        "expected_target": exp("target"),
        "expected_dcf": exp("dcf"),
        "skew": skew,
        "source": "Cases and probabilities from the approved Stage 4 forecast",
    }
