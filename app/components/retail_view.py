"""The retail template on screen: Stage 4's retail schedules and Stage 3's store figures (read-only)."""

from __future__ import annotations

from typing import Any

from dash import html

from erw.engine import retail_model as rm

Block = tuple[str, list[tuple[str, str, list[Any]]]]


def blocks(st: dict[str, Any]) -> list[Block]:
    """(title, [(label, style, values)]) of the retail schedules; a row with no value in any year is left
    out (the notes say why)."""
    r = st.get("retail") or {}
    if not r:
        return []
    b = r["bridge"]
    sales: list[tuple[str, str, list[Any]]] = [
        ("Opening net sales, 52 weeks", "item", b["opening"]),
        ("+ Comparable sales", "item", b["comp_dollars"]),
        ("+ New stores and everything else", "item", b["new_dollars"]),
        ("Net sales, 52 weeks", "subtotal", b["underlying"]),
        ("+ 53rd week", "item", b["week"]),
        ("Net sales", "subtotal", r["sales"]),
        ("Membership, credit and other income", "item", r["other_income"]),
        ("Comparable sales growth", "ratio", r["comp"]),
        ("Net sales growth, 52 weeks on 52", "ratio", r["growth52"]),
    ]
    segs: list[tuple[str, str, list[Any]]] = []
    for s in r["segments"].values():
        segs.append((s["label"], "item", s["sales"]))
        if s["comp"]:
            segs.append((f"{s['label']}: comparable sales", "ratio", s["comp"]))
        name = "new stores and other" if s["comp"] else "growth"
        segs.append((f"{s['label']}: {name}", "ratio", s["other"]))
    out: list[Block] = [
        ("Sales build", sales),
        ("Segments", segs),
        (
            "Stores and productivity",
            [
                ("Stores, year end", "item", r.get("stores") or []),
                ("Sales per average store ($M)", "per_share", r.get("sales_per_store") or []),
                ("Square feet (millions)", "item", r.get("sqft") or []),
                ("Sales per square foot ($)", "item", r.get("sales_per_sqft") or []),
            ],
        ),
        (
            "Margins and inventory",
            [
                (
                    "Gross margin on merchandise (other income taken out)",
                    "ratio",
                    r["merch_margin"] if any(r["other_income"]) else [],
                ),
                ("Operating costs % revenue", "ratio", r["opex_pct"]),
                ("Cost factor from fixed costs (1.00 = last year)", "per_share", r["leverage"]),
                ("Inventory turns (cost of goods / year-end inventory)", "per_share", r["inventory_turn"]),
            ],
        ),
        (
            "Capital spending by purpose (last disclosed shares)",
            [(rm.CAPEX[k], "item", v) for k, v in (r.get("capex") or {}).items()],
        ),
    ]
    return [
        (t, kept)
        for t, rows in out
        if (kept := [x for x in rows if any(isinstance(v, (int, float)) and v for v in x[2])])
    ]


def view(st: dict[str, Any], table: Any) -> list[Any]:
    """The schedules with what the build rests on and what was left out; [] for another model."""
    if not st.get("retail"):
        return []
    periods = st["periods"]
    parts: list[Any] = [
        html.Div([html.H6(t, className="erw-fc-sched-title"), table(t, periods, rows)], className="mb-3")
        for t, rows in blocks(st)
    ]
    notes = st["retail"].get("notes") or []
    return [*parts, html.Ul([html.Li(n) for n in notes], className="erw-hint small mb-3")]


def _shown(unit: str, v: float) -> str:
    if unit == "pct":
        return f"{v:.1%}"
    return f"{v:,.0f}" if unit in ("count", "usd_m") else f"{v:,.1f}"


def store_table(data: dict[str, Any]) -> html.Div | None:
    """Stage 3: every store figure by fiscal year; the source and wording are on each number."""
    from erw.services.store_history import label

    rows = data.get("rows") or []
    if not rows:
        return None
    ends = sorted({str(r["end"]) for r in rows})[-7:]
    by: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for r in rows:
        by.setdefault((str(r.get("scope") or ""), str(r["key"])), {})[str(r["end"])] = r
    body = []
    for (scope, key), got in sorted(by.items()):
        cells = [
            html.Td(
                _shown(str(got[e]["unit"]), float(got[e]["value"])) if e in got else "-",
                className="erw-num",
                title=f"{got[e].get('source', '')}: {got[e].get('quote', '')}"[:400] if e in got else "",
            )
            for e in ends
        ]
        name = f"{scope}: {label(key).lower()}" if scope else label(key)
        body.append(html.Tr([html.Td(name, className="erw-fin-label"), *cells]))
    head = html.Thead(html.Tr([html.Th("Year ended"), *[html.Th(e, className="erw-num") for e in ends]]))
    left = [*(data.get("problems") or []), *(data.get("left_out") or [])]
    return html.Div(
        [
            html.Div(
                html.Table([head, html.Tbody(body)], className="erw-fin-table"), className="erw-fin-wrap"
            ),
            html.Small(
                "$ millions, counts and square feet in millions. Hover over a figure for its "
                "source and wording.",
                className="erw-hint d-block",
            ),
            html.Ul([html.Li(x) for x in left[:20]], className="erw-hint small") if left else None,
        ]
    )
