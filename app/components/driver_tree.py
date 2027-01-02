"""Stage 4 "Revenue build": the bottom-up driver tree per segment (``erw.engine.driver_tree``).

One card per tree: the pattern (switchable among those the data supports, plus growth % and a custom
formula), why it was proposed, alternatives, and a grid with each driver's history (implied where it is a
ratio, e.g. price = revenue / units), the default and how it was set, the forecast inputs (blue, editable
for the selected case), and Street values where uploaded broker reports forecast the same line. Driver
labels can be renamed in the grid; "Add driver" creates a new named input to use in a custom formula.

Every edit is written to ``schedules.driver_trees`` in the stage payload; the page's recalculation then
compiles the trees into the segment growth (and mix margin) drivers of the linked model.
"""

from __future__ import annotations

import json
import statistics
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, ctx, dash_table, dcc, html, no_update

from erw.engine import case_edits
from erw.engine import driver_tree as dt

P = "fc-dt"
SCALE = {"pct": 100.0}
UNIT_SHOWN = {"pct": "%", "usd_m": "$M", "count": "#", "usd_m_per_unit": "$M/unit", "x": "x"}
HISTORY_YEARS = 3


def _load(text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(text) if text and text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _fmt(v: Any, unit: str) -> str:
    x = dt._f(v)
    if x is None:
        return ""
    if unit == "pct":
        return f"{x * 100:.1f}%"
    if unit == "usd_m_per_unit":
        return f"{x:,.4g}"
    return f"{x:,.0f}" if abs(x) >= 100 else f"{x:,.2f}"


def _shown(v: Any, unit: str) -> float | None:
    """Display value: % with 2 decimals, $M and counts with 1 (2 when small), per-unit values to 4
    significant figures."""
    x = dt._f(v)
    if x is None:
        return None
    x *= SCALE.get(unit, 1.0)
    if unit == "usd_m_per_unit":
        return float(f"{x:.4g}")
    if unit == "pct":
        return round(x, 2)
    return round(x, 1) if abs(x) >= 100 else round(x, 2)


# ------------------------------------------------------------------ street values for tree nodes
def street_values(run_id: str | None) -> dict[str, dict[str, dict[str, Any]]]:
    """metric -> period ("FY2027") -> {median, n, brokers}: what uploaded broker reports forecast."""
    if not run_id:
        return {}
    try:
        from erw.services import research_docs as docs

        lines = docs.forecast_lines(run_id)
    except Exception:  # noqa: BLE001 - Street values are optional
        return {}
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for ln in lines:
        by_period: dict[str, dict[str, float]] = {}
        for broker, vals in (ln.get("brokers") or {}).items():
            for period, v in (vals or {}).items():
                if dt._f(v) is not None:
                    by_period.setdefault(dt.fy(period), {})[broker] = float(v)
        out[str(ln["metric"])] = {
            p: {"median": statistics.median(b.values()), "n": len(b), "brokers": b}
            for p, b in by_period.items()
        }
    return out


def street_keys(stored: str, label: str, segment: bool = False) -> list[str]:
    """Keys to look a driver up under in the uploaded-documents store, current key rules first. The key saved
    in the tree when it was proposed can go stale when research_docs refines its rules (it re-keys stored
    documents on read), so the key is also recomputed from the line's label."""
    keys: list[str] = []
    try:
        if segment:
            from erw.ingest.research_extract import segment_slug

            keys.append(f"seg.{segment_slug(label)}")
        elif stored.startswith(("kpi.", "fin.")):
            from erw.ingest.kpi_vocab import canonical

            keys.append(canonical(label))
    except Exception:  # noqa: BLE001 - Street values are optional
        pass
    keys.append(stored)
    return [k for k in dict.fromkeys(keys) if k]


# ------------------------------------------------------------------ grid rows (pure, tested)
def grid(
    tree: dict[str, Any],
    case: str,
    periods: list[str],
    street: dict[str, Any] | None = None,
    current_revenue: float | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(rows, columns) for one tree and case: inputs (editable), derived drivers, revenue, Street rows.
    ``current_revenue``: this tree's share of the current-year estimate (anchored trees)."""
    street = street or {}
    nodes = tree.get("nodes") or []
    hist_years = sorted(
        {y for n in nodes for y in (n.get("history") or {})}
        | set((tree.get("series") or {}).get("revenue", {}).get("values", {}))
    )[-HISTORY_YEARS:]
    result = dt.run(tree, case, periods, current_revenue)
    rows: list[dict[str, Any]] = []

    def add_street(keys: list[str], unit: str, label: str) -> None:
        metric = next((k for k in keys if street.get(k)), "")
        s = street.get(metric) or {}
        if not s:
            return
        row: dict[str, Any] = {
            "key": f"street:{metric}",
            "kind": "street",
            "label": f"  Street: {label}",
            "unit": UNIT_SHOWN.get(unit, unit),
            "method": f"Median of {max(v['n'] for v in s.values())} broker(s): "
            + ", ".join(sorted({b for v in s.values() for b in v["brokers"]})),
        }
        for y in hist_years:
            row[y] = None
        for p in periods:
            v = (s.get(dt.fy(p)) or {}).get("median")
            row[p] = _shown(v if unit != "pct" or v is None or abs(v) <= 1.5 else v / 100, unit)
        rows.append(row)

    for n in nodes:
        unit = n.get("unit") or "usd_m"
        row = {
            "key": n["key"],
            "kind": n.get("role", "input"),
            "label": n.get("label") or n["key"],
            "unit": UNIT_SHOWN.get(unit, unit),
            "method": n.get("method") or (f"= {n.get('formula')}" if n.get("formula") else ""),
        }
        for y in hist_years:
            row[y] = _shown((n.get("history") or {}).get(y), unit)
        for p in periods:
            v = (result.nodes.get(p) or {}).get(n["key"])
            row[p] = _shown(v, unit)
        rows.append(row)
        metric = str(n.get("street_metric") or "")
        rev_metric = str(((tree.get("series") or {}).get("revenue") or {}).get("street_metric") or "")
        if metric and metric == rev_metric:
            # trees proposed before the fix gave a growth node the revenue line's key ($M, not %)
            metric = "revenue_growth" if tree.get("target") == dt.TOTAL_TARGET and unit == "pct" else ""
        if metric:
            src = next(
                (x for x in (tree.get("series") or {}).values() if x.get("street_metric") == metric),
                {},
            )
            add_street(
                street_keys(metric, str(src.get("label") or n.get("label") or "")),
                unit,
                n.get("label") or n["key"],
            )
    rev_series = (tree.get("series") or {}).get("revenue") or {}
    anchor = tree.get("anchor") or {}
    rev_row: dict[str, Any] = {
        "key": "revenue",
        "kind": "output",
        "label": f"Revenue: {tree.get('label')}",
        "unit": "$M",
        "method": f"= {tree.get('formula') or ''}"
        + (f"; {anchor['period']}: year-to-date + remaining quarters" if anchor.get("period") else ""),
    }
    for y in hist_years:
        rev_row[y] = _shown((rev_series.get("values") or {}).get(y), "usd_m")
    for p in periods:
        rev_row[p] = _shown(result.revenue.get(p), "usd_m")
    rows.append(rev_row)
    if rev_series.get("street_metric"):
        segment = str(tree.get("target") or "").startswith(dt.SEG_PREFIX)
        add_street(
            street_keys(rev_series["street_metric"], str(tree.get("label") or ""), segment),
            "usd_m",
            str(tree.get("label")),
        )
    growth = dt.growth_path(result, tree.get("base_label") or "base", periods) if result.complete else None
    g_row: dict[str, Any] = {
        "key": "growth_out",
        "kind": "output",
        "label": "Revenue growth (to the model)",
        "unit": "%",
        "method": "Compiled into the linked model",
    }
    hist_g = dt._yoy(
        {k: float(v) for k, v in (rev_series.get("values") or {}).items() if dt._f(v) is not None}
    )
    for y in hist_years:
        g_row[y] = _shown(hist_g.get(y), "pct")
    for p in periods:
        g_row[p] = _shown((growth or {}).get(p), "pct")
    rows.append(g_row)
    # reported KPIs the chosen pattern does not use (e.g. quarters only, after the base year): for reference
    pat = dt.PATTERNS.get(str(tree.get("pattern") or ""), dt.PATTERNS["growth"])
    used = {s.series or s.key for s in pat.nodes}
    for name, s in (tree.get("series") or {}).items():
        if name not in dt.PATTERN_FOR_KIND or name in used:
            continue
        unit = str(s.get("unit") or "count")
        quarters = s.get("quarters") or {}
        shown_q = {q: _shown(v, unit) for q, v in quarters.items()}
        q_txt = "; ".join(
            f"{q} {x:,}"
            for q, x in sorted(shown_q.items(), key=lambda kv: (kv[0].split(" ")[-1], kv[0]))
            if x is not None
        )
        ref: dict[str, Any] = {
            "key": f"ref:{name}",
            "kind": "reference",
            "label": f"Reported: {s.get('label') or name}",
            "unit": UNIT_SHOWN.get(unit, unit),
            "method": "Not used by this build" + (f" (by quarter: {q_txt})" if q_txt else ""),
        }
        for y in hist_years:
            ref[y] = _shown((s.get("values") or {}).get(y), unit)
        for p in periods:
            ref[p] = None
        rows.append(ref)
        if s.get("street_metric"):
            add_street(
                street_keys(str(s["street_metric"]), str(s.get("label") or "")), unit, str(s.get("label"))
            )
    cols = [
        {"name": ["", "Driver"], "id": "label", "editable": True},
        {"name": ["", "Unit"], "id": "unit", "editable": False},
        *[{"name": ["History", y], "id": y, "type": "numeric", "editable": False} for y in hist_years],
        {"name": ["", "Default set by"], "id": "method", "editable": False},
        *[{"name": [f"Forecast ({case})", p], "id": p, "type": "numeric", "editable": True} for p in periods],
    ]
    return rows, cols


def apply_grid(
    tree: dict[str, Any], case: str, periods: list[str], rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """Tree with the grid's edits: input values (display units -> stored) and renamed drivers."""
    t = tree
    by_key = {n["key"]: n for n in tree.get("nodes") or []}
    result = dt.run(tree, case, periods)
    for r in rows:
        n = by_key.get(str(r.get("key")))
        if n is None:
            continue
        if (r.get("label") or "") != (n.get("label") or "") and str(r.get("label") or "").strip():
            t = dt.rename(t, n["key"], str(r["label"]))
        if n.get("role", "input") != "input":
            continue
        scale = SCALE.get(n.get("unit") or "", 1.0)
        for p in periods:
            shown = r.get(p)
            have = _shown((result.nodes.get(p) or {}).get(n["key"]), n.get("unit") or "")
            if shown is None and have is None:
                continue
            if isinstance(shown, (int, float)) and have is not None and abs(float(shown) - have) < 1e-9:
                continue
            if shown in (None, ""):
                t = dt.set_value(t, n["key"], case, p, None)
            elif isinstance(shown, (int, float)) or _num(shown) is not None:
                t = dt.set_value(t, n["key"], case, p, round(float(_num(shown)) / scale, 8))  # type: ignore[arg-type]
    return t


def _num(v: Any) -> float | None:
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ layout
def _id(kind: str, key: str) -> dict[str, str]:
    return {"type": f"{P}-{kind}", "key": key}


def _pattern_options(tree: dict[str, Any]) -> list[dict[str, Any]]:
    ok = set(dt.applicable(tree))
    opts = []
    for pid, p in dt.PATTERNS.items():
        label = p.label if pid in ok else f"{p.label} (needs data)"
        opts.append({"label": label, "value": pid, "disabled": pid not in ok})
    return opts


def card(
    tree: dict[str, Any],
    case: str,
    periods: list[str],
    base: dict[str, Any],
    street: dict[str, Any],
    payload: dict[str, Any] | None = None,
) -> Any:
    key = tree["key"]
    p = dt.PATTERNS.get(tree.get("pattern", ""), dt.PATTERNS["growth"])
    cur = tree_current(payload or {}, tree, case)
    rows, cols = grid(tree, case, periods, street, cur)
    result = dt.run(tree, case, periods, cur)
    usable = dt.usable(tree, base)
    targets = (
        [f"{dt.SEG_PREFIX}{m}" for m in dt.segments_of(tree)]
        if str(tree.get("target") or "").startswith(dt.GROUP_PREFIX)
        else [str(tree.get("target"))]
    )
    if not tree.get("active", True):
        status = html.Span(
            "Off: "
            + (
                "each segment's own build (or growth driver) is used"
                if len(targets) > 1
                else "the plain growth driver in the grid below is used"
            ),
            className="erw-pill",
        )
    elif not usable:
        status = html.Span("Not used: the base year has no such segment", className="erw-pill erw-pill-wait")
    elif payload is not None and any(dt.hand_edited(payload, case, t) for t in targets):
        status = html.Span(
            "Overridden in the assumptions grid: edit this build to make it drive the model again",
            className="erw-pill erw-pill-wait",
        )
    elif (group := covering_group(payload or {}, tree)) is not None:
        status = html.Span(
            f"Growth set by the company-wide build '{group.get('label')}'; this build's margin feeds the mix",
            className="erw-pill",
        )
    elif result.complete:
        status = html.Span(
            [html.I(className="bi bi-check2"), " Drives the model"], className="erw-pill erw-pill-ok"
        )
    else:
        status = html.Span(
            "Incomplete: " + "; ".join(result.missing[:3]) + (" ..." if len(result.missing) > 3 else ""),
            className="erw-pill erw-pill-wait",
        )
    alts = tree.get("alternatives") or []
    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        [
                            html.Span(tree.get("label") or key, className="erw-dt-title"),
                            html.Span(
                                f"{tree.get('base_label', '')} {_fmt(tree.get('base_revenue'), 'usd_m')} $M",
                                className="erw-in-scope ms-2",
                            ),
                        ]
                    ),
                    html.Div(
                        [
                            dcc.Dropdown(
                                id=_id("pattern", key),
                                options=_pattern_options(tree),
                                value=tree.get("pattern", "growth"),
                                clearable=False,
                                className="erw-dt-pattern",
                            ),
                            dbc.Switch(
                                id=_id("active", key),
                                value=bool(tree.get("active", True)),
                                label="Use",
                                className="ms-2 mb-0",
                            ),
                        ],
                        className="d-flex align-items-center",
                    ),
                ],
                className="erw-dt-head",
            ),
            html.Div(
                [html.Strong("revenue = "), html.Code(tree.get("formula") or p.formula), " ", status],
                className="erw-dt-formula",
            ),
            html.Div(tree.get("reason") or p.explain, className="erw-hint"),
            html.Ul([html.Li(a["reason"]) for a in alts], className="erw-dt-alts erw-hint") if alts else None,
            dash_table.DataTable(
                id=_id("grid", key),
                data=rows,
                columns=cols,
                editable=True,
                merge_duplicate_headers=True,
                style_table={"overflowX": "auto"},
                style_cell={
                    "fontFamily": "inherit",
                    "fontSize": "13px",
                    "padding": "5px",
                    "minWidth": "72px",
                },
                style_cell_conditional=[
                    {"if": {"column_id": "label"}, "textAlign": "left", "minWidth": "220px"},
                    {"if": {"column_id": "unit"}, "textAlign": "left", "minWidth": "50px"},
                    {
                        "if": {"column_id": "method"},
                        "textAlign": "left",
                        "minWidth": "180px",
                        "whiteSpace": "normal",
                    },
                ],
                style_data_conditional=[
                    *[
                        {"if": {"column_id": c}, "color": "#5d6874", "backgroundColor": "#f5f6f8"}
                        for c in (
                            "unit",
                            "method",
                            *[y for y in rows[0] if y.startswith("FY") and y not in periods],
                        )
                    ],
                    *[
                        {
                            "if": {"filter_query": '{kind} = "input"', "column_id": pp},
                            "color": "#1e4f8a",
                            "backgroundColor": "#edf2f8",
                        }
                        for pp in periods
                    ],
                    {"if": {"filter_query": '{kind} = "output"'}, "fontWeight": "600"},
                    {"if": {"filter_query": '{kind} = "street"'}, "fontStyle": "italic", "color": "#5d6874"},
                    {"if": {"filter_query": '{kind} = "reference"'}, "color": "#5d6874"},
                ],
                style_header={"fontWeight": "600"},
            ),
            html.Div(
                [
                    dbc.Input(
                        id=_id("formula", key),
                        placeholder="Custom formula, e.g. installed_base * attach_rate * price",
                        value=tree.get("formula") if tree.get("pattern") == "custom" else "",
                        debounce=True,
                        size="sm",
                        className="erw-dt-formula-in",
                    ),
                    dbc.Input(
                        id=_id("newname", key), placeholder="New driver name", size="sm", className="ms-2"
                    ),
                    dbc.Button(
                        "Add driver",
                        id=_id("add", key),
                        size="sm",
                        color="secondary",
                        outline=True,
                        className="ms-2",
                        n_clicks=0,
                    ),
                ],
                className="d-flex mt-2",
            ),
        ],
        className="erw-dt-card",
    )


def covering_group(payload: dict[str, Any], tree: dict[str, Any]) -> dict[str, Any] | None:
    """The active group build that sets this segment tree's growth, if any."""
    target = str(tree.get("target") or "")
    if not target.startswith(dt.SEG_PREFIX):
        return None
    sched = payload.get("schedules") or {}
    base = sched.get("base") or {}
    sid = target.removeprefix(dt.SEG_PREFIX)
    return next(
        (
            t
            for t in dt.trees_of(sched)
            if str(t.get("target") or "").startswith(dt.GROUP_PREFIX)
            and dt.usable(t, base)
            and sid in dt.segments_of(t)
        ),
        None,
    )


def tree_current(payload: dict[str, Any], tree: dict[str, Any], case: str) -> float | None:
    """The tree's share of the recalculated current-year estimate (anchored trees only), else None."""
    if not tree.get("anchor"):
        return None
    est = dt.current_estimates(payload, [case]).get(case)
    rev0 = dt._f(((payload.get("schedules") or {}).get("base") or {}).get("revenue"))
    if not est or not rev0:
        return None
    return float(est["total"]) * (dt._f(tree.get("base_revenue")) or 0.0) / rev0


def current_year_view(payload: dict[str, Any], case: str) -> Any:
    """How the first forecast year is set: year-to-date actual + remaining quarters (with the switch)."""
    block = (payload.get("schedules") or {}).get("current_year") or {}
    if not block.get("fy"):
        return None
    from erw.engine import quarters

    est = quarters.estimate(block, payload.get("guidance_track") or [], case) if block.get("apply") else None
    if est and dt._f(est.get("total")) is not None:
        text = [html.Strong(f"{float(est['total']):,.0f} $M. "), est["method"], "."]
    else:
        text = [
            (est or {}).get("reason")
            or block.get("reason")
            or f"Off: {block.get('period')} is set by the annual drivers."
        ]
    anchored = [
        str(t.get("label"))
        for t in dt.trees_of(payload.get("schedules") or {})
        if t.get("anchor") and t.get("active", True)
    ]
    if anchored:
        text.append(
            f" Builds anchored on the latest quarter ({', '.join(anchored)}) start from this year either way."
        )
    return html.Div(
        [
            html.Div(
                [
                    html.Span(f"Current year ({block['fy']})", className="erw-label me-2"),
                    dbc.Switch(
                        id=_id("cyapply", "current"),
                        value=bool(block.get("apply")),
                        label="Year-to-date + guidance sets it",
                        className="mb-0",
                        disabled=not block.get("quarters"),
                    ),
                ],
                className="d-flex align-items-center",
            ),
            html.Div(text, className="erw-hint"),
            *_profit_view(payload, block),
        ],
        className="erw-dt-card",
    )


def _profit_view(payload: dict[str, Any], block: dict[str, Any]) -> list[Any]:
    """The lines below revenue in the year in progress: reported so far, the rest, the basis, and what the
    forecast leaves for the quarters still to come beside what the company has done and guided."""
    from erw.engine import year_in_progress as yp
    from erw.engine.sanity import fmt

    profit = block.get("profit") or {}
    sched = payload.get("schedules") or {}
    if not profit:
        return []
    missing = profit.get("missing") or []
    out: list[Any] = []
    if profit.get("lines"):
        out.append(
            dbc.Switch(
                id=_id("cyprofit", "current"),
                value=bool(profit.get("apply")),
                label="Reported quarters also set margins, interest, tax and shares",
                className="mb-0 mt-2",
                disabled=not block.get("apply"),
            )
        )
    est = sched.get(yp.SUMMARY) or {}
    lines = est.get("lines") or {}

    def n(key: str, v: float) -> str:
        return f"{v:,.1f}" if key == yp.SHARES else f"{v:,.0f}"

    if lines:
        later = ", ".join(est.get("quarters") or [])
        out.append(
            dbc.Table(
                [
                    html.Thead(
                        html.Tr(
                            [
                                html.Th(x)
                                for x in ("Base case", "So far", later, "Year", "Rest of the year from")
                            ]
                        )
                    ),
                    html.Tbody(
                        [
                            html.Tr(
                                [
                                    html.Td(yp.LABELS[k]),
                                    html.Td(n(k, e["ytd"])),
                                    html.Td(" / ".join(n(k, v) for v in e["rest"].values())),
                                    html.Td(n(k, e["total"])),
                                    html.Td(e["how"]),
                                ]
                            )
                            for k, e in lines.items()
                        ]
                    ),
                ],
                size="sm",
                className="mt-2 mb-1",
                style={"fontSize": "13px"},
            )
        )
    left = sched.get("year_implied") or {}
    for r in left.get("rows") or []:
        u = r["unit"]
        g = r.get("guidance")
        basis = {"gaap": "GAAP", "non_gaap": "non-GAAP"}.get((g or {}).get("basis", ""), "basis not stated")
        outside = bool(g) and not g["low"] - 1e-9 <= r["value"] <= g["high"] + 1e-9
        out.append(
            html.Div(
                f"{r['label']} left for {', '.join(left['quarters'])}: {fmt(r['value'], u)}. "
                f"{r['latest'][0]}: {fmt(r['latest'][1], u)}; "
                f"reported range {fmt(r['low'], u)} to {fmt(r['high'], u)}."
                + (f" Company guidance {fmt(g['low'], u)} to {fmt(g['high'], u)} ({basis})." if g else "")
                + (f" {r['side'].capitalize()} the reported range: check it." if r["side"] else "")
                + (" Outside the company's guidance." if outside else ""),
                className="erw-hint" + (" text-danger" if r["side"] or outside else ""),
            )
        )
    notes = [*missing, *(est.get("not_set") or [])]
    if notes:
        out.append(html.Div("Left on the annual default: " + "; ".join(notes) + ".", className="erw-hint"))
    if est.get("released"):
        out.append(
            html.Div(
                "Set by you, so not changed: " + ", ".join(spec_label(d) for d in est["released"]) + ".",
                className="erw-hint",
            )
        )
    return out


def spec_label(driver: str) -> str:
    from erw.engine import model3

    return model3.spec(driver).label


def quarters_view(payload: dict[str, Any], case: str, street: dict[str, Any]) -> Any:
    """Next four quarters: our revenue, the accepted guidance and the brokers' consensus."""
    q = ((payload.get("schedules") or {}).get("quarters") or {}).get(case) or {}
    rows = q.get("rows") or []
    if not rows:
        return None
    cons = street.get("revenue") or {}
    data = []
    for r in rows:
        g = r.get("guidance") or {}
        c = cons.get(r["quarter"]) or {}
        ours = dt._f(r.get("revenue"))
        mid, med = dt._f(g.get("mid")), dt._f(c.get("median"))
        data.append(
            {
                "quarter": r["quarter"],
                "ours": None if ours is None else round(ours, 1),
                "guidance": (
                    f"{float(g['low']):,.0f}-{float(g['high']):,.0f}"
                    if dt._f(g.get("low")) is not None
                    and dt._f(g.get("high")) is not None
                    and abs(float(g["low"]) - float(g["high"])) > 1e-9
                    else (f"{mid:,.0f}" if mid is not None else "")
                ),
                "vs_guidance": f"{ours / mid - 1:+.1%}" if ours is not None and mid else "",
                "consensus": f"{med:,.0f} ({c.get('n')})" if med is not None else "",
                "vs_consensus": f"{ours / med - 1:+.1%}" if ours is not None and med else "",
                "method": r.get("method") or "",
            }
        )
    cols = [
        {"name": "Quarter", "id": "quarter"},
        {"name": "Our revenue ($M)", "id": "ours", "type": "numeric"},
        {"name": "Guidance", "id": "guidance"},
        {"name": "vs guidance", "id": "vs_guidance"},
        {"name": "Consensus (brokers)", "id": "consensus"},
        {"name": "vs consensus", "id": "vs_consensus"},
        {"name": "How", "id": "method"},
    ]
    return html.Div(
        [
            html.Div(f"Next {len(rows)} quarters ({case})", className="erw-dt-title"),
            html.Div(
                "Our quarters come from the model's annual revenue: the current year's remaining quarters "
                "take what is left after year-to-date, later years are split by "
                f"{q.get('seasonality') or 'the last full year'}. Guidance is what was accepted in this "
                "stage; consensus is the median of the uploaded broker reports.",
                className="erw-hint",
            ),
            dash_table.DataTable(
                data=data,
                columns=cols,
                style_cell={"fontFamily": "inherit", "fontSize": "13px", "padding": "5px"},
                style_cell_conditional=[
                    {"if": {"column_id": "method"}, "textAlign": "left", "whiteSpace": "normal"},
                    {"if": {"column_id": "quarter"}, "textAlign": "left"},
                ],
                style_header={"fontWeight": "600"},
            ),
        ],
        className="erw-dt-card",
    )


def kpis_view(payload: dict[str, Any]) -> Any:
    """Every KPI approved in Stage 3 and what the forecast does with it (schedules.kpis)."""
    rows = (payload.get("schedules") or {}).get("kpis") or []
    if not rows:
        return None

    def latest(r: dict[str, Any]) -> str:
        from erw.engine.quarters import qkey

        q = r.get("quarters") or {}
        if q:
            k = max(q, key=qkey)
            v = q[k]
        elif r.get("values"):
            k = max(r["values"])
            v = r["values"][k]
        else:
            return ""
        x = dt._f(v)
        if x is None:
            return ""
        return f"{k}: " + (f"{x:.1%}" if r.get("kind") == "ratio" and abs(x) <= 5 else f"{x:,.0f}")

    return html.Details(
        [
            html.Summary(f"KPIs from Stage 3 ({len(rows)}) and how the forecast uses them"),
            html.Table(
                [
                    html.Thead(html.Tr([html.Th("KPI"), html.Th("Latest"), html.Th("Used for")])),
                    html.Tbody(
                        [
                            html.Tr([html.Td(r.get("label")), html.Td(latest(r)), html.Td(r.get("used"))])
                            for r in rows
                        ]
                    ),
                ],
                className="erw-table erw-table-sm",
            ),
        ],
        className="erw-dt-card",
    )


def render(payload: dict[str, Any], case: str, street: dict[str, Any] | None = None) -> Any:
    sched = payload.get("schedules") or {}
    base = sched.get("base") or {}
    trees = dt.trees_of(sched)
    if not base:
        return None
    head = [
        x
        for x in (
            current_year_view(payload, case),
            quarters_view(payload, case, street or {}),
            kpis_view(payload),
        )
        if x is not None
    ]
    from app.components import bank_tree

    bank = bank_tree.view(payload, case)
    if bank is not None:  # a bank's tree is its forecast template: no segment revenue builds
        return [*head, bank]
    if not trees:
        return [
            *head,
            html.Div(
                "No revenue build yet. Run agent proposes one per segment (units x price, subscribers x "
                "ARPU, ARR, "
                "stores x sales per store, balances x yield, sum of revenue lines, or growth % when nothing "
                "else is reported). Until then the growth drivers below set revenue.",
                className="erw-hint",
            ),
        ]
    periods = list(base.get("periods") or [])
    return [*head, *[card(t, case, periods, base, street or {}, payload) for t in trees]]


TITLE = "Revenue build (driver trees)"
HINT = (
    "Revenue per segment built from its drivers. Blue cells are inputs for the selected case; history is "
    "reported or implied (e.g. price = revenue / units). An active, complete tree sets that segment's growth "
    "(and, when every segment has a margin, the margin from the mix) in the assumptions below."
)
BANK_TITLE = "Driver tree (bank: net interest income, fees, costs and credit)"


def section() -> html.Div:
    return html.Div(
        [
            html.Div(TITLE, id=f"{P}-title", className="erw-form-title mt-3"),
            html.Div(HINT, id=f"{P}-hint", className="erw-hint mb-1"),
            html.Div(id=f"{P}-msg", className="erw-hint"),
            html.Div(id=f"{P}-body"),
        ]
    )


# ------------------------------------------------------------------ callbacks
def _with_tree(payload: dict[str, Any], tree: dict[str, Any]) -> dict[str, Any]:
    """Payload with ``tree`` stored; the tree's rows (and the mix margin) are released from any hand edit
    in the grid, so the edited tree drives them again."""
    targets = [str(tree.get("target"))] + [f"{dt.SEG_PREFIX}{m}" for m in dt.segments_of(tree)]
    out = dt.release(payload, [*targets, "gross_margin", "ebit_margin"])
    out.setdefault("schedules", {}).setdefault("driver_trees", {})[tree["key"]] = tree
    return out


def set_current_year(payload: dict[str, Any], on: Any) -> dict[str, Any] | None:
    """Payload with the current-year estimate switched on or off; None when nothing changes."""
    block = (payload.get("schedules") or {}).get("current_year")
    if not block or bool(on) == bool(block.get("apply")) or (on and not block.get("quarters")):
        return None
    out = json.loads(json.dumps(payload))
    out["schedules"]["current_year"]["apply"] = bool(on)
    return out


def edit(
    payload: dict[str, Any],
    case: str,
    kind: str,
    key: str,
    value: Any,
    extra: Any = None,
    scope: str = "case",
) -> tuple[dict[str, Any] | None, str]:
    """Apply one UI action to the tree ``key``; (new payload or None, message). Grid edits reach the other
    cases per ``scope`` (erw.engine.case_edits). Pure, tested."""
    sched = payload.get("schedules") or {}
    base = sched.get("base") or {}
    periods = list(base.get("periods") or [])
    tree = next((t for t in dt.trees_of(sched) if t.get("key") == key), None)
    if tree is None or not periods:
        return None, ""
    if kind == "pattern":
        if not value or value == tree.get("pattern"):
            return None, ""
        if value == "custom":
            new = dt.build(tree, "custom", periods, formula=tree.get("formula") or "", keep_values=True)
        else:
            new = dt.build(tree, str(value), periods)
        return _with_tree(payload, new), f"{tree.get('label')}: switched to {dt.PATTERNS[str(value)].label}."
    if kind == "active":
        if bool(value) == bool(tree.get("active", True)):
            return None, ""
        new = {**tree, "active": bool(value)}
        return _with_tree(payload, new), ""
    if kind == "formula":
        text = str(value or "").strip()
        if not text or (tree.get("pattern") == "custom" and text == tree.get("formula")):
            return None, ""
        try:
            new = dt.set_formula(tree, text, periods)
        except dt.FormulaError as exc:
            return None, f"Formula not used: {exc}"
        return _with_tree(
            payload, new
        ), f"{tree.get('label')}: revenue = {text}. Enter values for new drivers."
    if kind == "add":
        name = str(extra or "").strip()
        if not name:
            return None, "Type a name for the new driver first."
        new, k = dt.add_driver(tree, name)
        return _with_tree(
            payload, new
        ), f"Added driver '{k}': use it in a custom formula and enter its values."
    if kind == "grid":
        new = case_edits.spread_tree(
            tree, apply_grid(tree, case, periods, value or []), case, scope or "case"
        )
        if json.dumps(new, sort_keys=True) == json.dumps(tree, sort_keys=True):
            return None, ""
        return _with_tree(payload, new), ""
    return None, ""


def register_callbacks(app, payload_id: Any, case_id: str, scope_id: str | None = None) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Input({"type": f"{P}-cyapply", "key": ALL}, "value"),
        State(payload_id, "value"),
        prevent_initial_call=True,
    )
    def _current_year(values, payload_text):  # type: ignore[no-untyped-def]
        if not values or not ctx.triggered or ctx.triggered[0].get("value") is None:
            return no_update
        new = set_current_year(_load(payload_text), values[0])
        return no_update if new is None else json.dumps(new, indent=2, default=str)

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Input({"type": f"{P}-cyprofit", "key": ALL}, "value"),
        State(payload_id, "value"),
        prevent_initial_call=True,
    )
    def _current_profit(values, payload_text):  # type: ignore[no-untyped-def]
        from erw.engine import year_in_progress

        if not values or not ctx.triggered or ctx.triggered[0].get("value") is None:
            return no_update
        new = year_in_progress.switch(_load(payload_text), bool(values[0]))
        return no_update if new is None else json.dumps(new, indent=2, default=str)

    @app.callback(
        Output(f"{P}-body", "children"),
        Input(payload_id, "value"),
        Input(case_id, "value"),
        State("research-run", "value"),
    )
    def _render(payload_text, case, run_id):  # type: ignore[no-untyped-def]
        payload = _load(payload_text)
        return render(
            payload,
            case or "base",
            street_values(run_id) if dt.trees_of(payload.get("schedules") or {}) else {},
        )

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Output(f"{P}-msg", "children"),
        Input({"type": f"{P}-pattern", "key": ALL}, "value"),
        Input({"type": f"{P}-active", "key": ALL}, "value"),
        Input({"type": f"{P}-formula", "key": ALL}, "value"),
        Input({"type": f"{P}-add", "key": ALL}, "n_clicks"),
        Input({"type": f"{P}-grid", "key": ALL}, "data_timestamp"),
        State({"type": f"{P}-grid", "key": ALL}, "data"),
        State({"type": f"{P}-newname", "key": ALL}, "value"),
        State(payload_id, "value"),
        State(case_id, "value"),
        *([State(scope_id, "value")] if scope_id else []),
        prevent_initial_call=True,
    )
    def _edit(_patterns, _active, _formulas, _adds, _ts, grids, names, payload_text, case, scope="case"):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered or ctx.triggered[0].get("value") is None:
            return no_update, no_update
        kind = str(trig["type"]).removeprefix(f"{P}-")
        key = trig["key"]

        def pick(group: list[Any], idx: int) -> Any:
            for item, spec in zip(
                group, ctx.inputs_list[idx] if idx < 5 else ctx.states_list[idx - 5], strict=False
            ):
                if spec["id"]["key"] == key:
                    return item
            return None

        payload = _load(payload_text)
        value = {
            "pattern": pick(_patterns, 0),
            "active": pick(_active, 1),
            "formula": pick(_formulas, 2),
            "add": pick(_adds, 3),
            "grid": pick(grids, 5),
        }.get(kind)
        extra = pick(names, 6) if kind == "add" else None
        new, msg = edit(payload, case or "base", kind, key, value, extra, scope or "case")
        if new is None:
            return no_update, msg or no_update
        return json.dumps(new, indent=2, default=str), msg
