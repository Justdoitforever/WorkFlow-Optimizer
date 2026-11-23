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
    tree: dict[str, Any], case: str, periods: list[str], street: dict[str, Any] | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(rows, columns) for one tree and case: inputs (editable), derived drivers, revenue, Street rows."""
    street = street or {}
    nodes = tree.get("nodes") or []
    hist_years = sorted(
        {y for n in nodes for y in (n.get("history") or {})}
        | set((tree.get("series") or {}).get("revenue", {}).get("values", {}))
    )[-HISTORY_YEARS:]
    result = dt.run(tree, case, periods)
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
    rev_row: dict[str, Any] = {
        "key": "revenue",
        "kind": "output",
        "label": f"Revenue: {tree.get('label')}",
        "unit": "$M",
        "method": f"= {tree.get('formula') or ''}",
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
    rows, cols = grid(tree, case, periods, street)
    result = dt.run(tree, case, periods)
    usable = dt.usable(tree, base)
    if not tree.get("active", True):
        status = html.Span("Off: the plain growth driver in the grid below is used", className="erw-pill")
    elif not usable:
        status = html.Span("Not used: the base year has no such segment", className="erw-pill erw-pill-wait")
    elif payload is not None and dt.hand_edited(payload, case, str(tree.get("target"))):
        status = html.Span(
            "Overridden in the assumptions grid: edit this build to make it drive the model again",
            className="erw-pill erw-pill-wait",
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


def render(payload: dict[str, Any], case: str, street: dict[str, Any] | None = None) -> Any:
    sched = payload.get("schedules") or {}
    base = sched.get("base") or {}
    trees = dt.trees_of(sched)
    if not base:
        return None
    if not trees:
        return html.Div(
            "No revenue build yet. Run agent proposes one per segment (units x price, subscribers x ARPU, "
            "ARR, "
            "stores x sales per store, balances x yield, sum of revenue lines, or growth % when nothing "
            "else is reported). Until then the growth drivers below set revenue.",
            className="erw-hint",
        )
    periods = list(base.get("periods") or [])
    return [card(t, case, periods, base, street or {}, payload) for t in trees]


def section() -> html.Div:
    return html.Div(
        [
            html.Div("Revenue build (driver trees)", className="erw-form-title mt-3"),
            html.Div(
                "Revenue per segment built from its drivers. Blue cells are inputs for the selected case; "
                "history is reported or implied (e.g. price = revenue / units). An active, complete tree "
                "sets "
                "that segment's growth (and, when every segment has a margin, the margin from the mix) in "
                "the assumptions below.",
                className="erw-hint mb-1",
            ),
            html.Div(id=f"{P}-msg", className="erw-hint"),
            html.Div(id=f"{P}-body"),
        ]
    )


# ------------------------------------------------------------------ callbacks
def _with_tree(payload: dict[str, Any], tree: dict[str, Any]) -> dict[str, Any]:
    """Payload with ``tree`` stored; the tree's rows (and the mix margin) are released from any hand edit
    in the grid, so the edited tree drives them again."""
    out = dt.release(payload, [str(tree.get("target")), "gross_margin", "ebit_margin"])
    out.setdefault("schedules", {}).setdefault("driver_trees", {})[tree["key"]] = tree
    return out


def edit(
    payload: dict[str, Any], case: str, kind: str, key: str, value: Any, extra: Any = None
) -> tuple[dict[str, Any] | None, str]:
    """Apply one UI action to the tree ``key``; (new payload or None, message). Pure, tested."""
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
        new = apply_grid(tree, case, periods, value or [])
        if json.dumps(new, sort_keys=True) == json.dumps(tree, sort_keys=True):
            return None, ""
        return _with_tree(payload, new), ""
    return None, ""


def register_callbacks(app, payload_id: Any, case_id: str) -> None:  # type: ignore[no-untyped-def]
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
        prevent_initial_call=True,
    )
    def _edit(_patterns, _active, _formulas, _adds, _ts, grids, names, payload_text, case):  # type: ignore[no-untyped-def]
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
        new, msg = edit(payload, case or "base", kind, key, value, extra)
        if new is None:
            return no_update, msg or no_update
        return json.dumps(new, indent=2, default=str), msg
