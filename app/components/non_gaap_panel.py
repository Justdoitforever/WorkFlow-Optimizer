"""Stage 4 "Non-GAAP" tab: the company's own reconciliation in history, the non-GAAP layer on the selected
case, its forecast inputs (editable) and the Street's figures on each basis, compared like with like.

Ids (prefix ``fc``)::

    fc-ng-grid     forecast inputs per adjustment line (DataTable; edits write schedules.non_gaap)
    fc-ng-use      switch: build the non-GAAP layer
    fc-ng-tax      tax effect % of the pre-tax adjustments
    fc-ng-street   the Street comparison (filled from the run's Street data)
"""

from __future__ import annotations

import copy
import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, ctx, dash_table, html, no_update

from erw.engine import basis as bs
from erw.engine import non_gaap as ng
from erw.engine.consensus import fy_year

GRID, USE, TAX, STREET = "fc-ng-grid", "fc-ng-use", "fc-ng-tax", "fc-ng-street"
STATUS_TEXT = {
    "company": "From the company's own reconciliation",
    "reconstructed": "Reconstructed from the company's filings",
    "none": "The company reports GAAP earnings only",
}


def _cfg(payload: dict[str, Any]) -> dict[str, Any]:
    return dict(((payload.get("schedules") or {}).get("non_gaap")) or {})


def _n(v: Any, style: str = "m") -> str:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return ""
    if style == "pct":
        return f"{v:.1%}"
    if style == "eps":
        return f"({abs(v):.2f})" if v < 0 else f"{v:.2f}"
    if abs(v) < 0.005:
        return "-"
    return f"({abs(v):,.0f})" if v < 0 else f"{v:,.0f}"


def _table(
    head: list[str], rows: list[tuple[str, str, list[Any], str]], first_actual: bool = True
) -> html.Div:
    """rows: (label, style m | pct | eps, values, row class)."""
    thead = html.Thead(
        html.Tr(
            [
                html.Th(head[0], className="erw-fin-label"),
                *[
                    html.Th(p, className="erw-num" + (" erw-fc-actual" if first_actual and i == 0 else ""))
                    for i, p in enumerate(head[1:])
                ],
            ]
        )
    )
    body = [
        html.Tr(
            [
                html.Td(label, className="erw-fin-label"),
                *[
                    html.Td(
                        _n(v, style),
                        className="erw-num" + (" erw-fc-actual" if first_actual and i == 0 else ""),
                    )
                    for i, v in enumerate(vals)
                ],
            ],
            className=cls or None,
        )
        for label, style, vals, cls in rows
    ]
    return html.Div(
        html.Table([thead, html.Tbody(body)], className="erw-fin-table erw-fc-table"),
        className="erw-fin-wrap",
    )


def history_view(cfg: dict[str, Any]) -> html.Div | None:
    hist = cfg.get("history") or []
    if not hist:
        return None
    labels: dict[str, str] = {}
    for r in hist:
        for a in r.get("adjustments") or []:
            if a["line"] != "tax_effect":
                labels.setdefault(a["line"], ng.LABEL.get(a["line"], a["label"]))
    rows: list[tuple[str, str, list[Any], str]] = [
        ("GAAP operating income", "m", [r.get("gaap_operating_income") for r in hist], "erw-fin-subtotal")
    ]
    for line, label in labels.items():
        if ng.SECTION.get(line) == "operating":
            rows.append((f"  + {label}", "m", [ng.by_line(r).get(line) for r in hist], ""))
    rows.append(
        (
            "Non-GAAP operating income",
            "m",
            [r.get("non_gaap_operating_income") for r in hist],
            "erw-fin-subtotal",
        )
    )
    rows.append(("GAAP net income", "m", [r.get("gaap_net_income") for r in hist], ""))
    for line, label in labels.items():
        if ng.SECTION.get(line) != "operating":
            rows.append((f"  + {label}", "m", [ng.by_line(r).get(line) for r in hist], ""))
    rows.append(("  + Tax effect", "m", [ng.by_line(r).get("tax_effect") for r in hist], ""))
    rows.append(
        ("Non-GAAP net income", "m", [r.get("non_gaap_net_income") for r in hist], "erw-fin-subtotal")
    )
    rows.append(("GAAP diluted EPS ($)", "eps", [r.get("gaap_eps") for r in hist], ""))
    rows.append(
        ("Non-GAAP diluted EPS ($)", "eps", [r.get("non_gaap_eps") for r in hist], "erw-fin-subtotal")
    )
    srcs = []
    for r in hist:
        s = r.get("source") or {}
        if s.get("url"):
            srcs.append(
                html.Li(
                    [
                        f"{r['period']}: ",
                        html.A(
                            f"8-K filed {s.get('filed')}, {s.get('exhibit', '')}",
                            href=s["url"],
                            target="_blank",
                        ),
                    ]
                )
            )
    return html.Div(
        [
            html.H6("Reported: the company's own GAAP to non-GAAP reconciliation", className="mt-2"),
            _table(["$M", *[r["period"] for r in hist]], rows, first_actual=False),
            html.Small(
                "Sources (SEC EDGAR, each column matched to the GAAP figures in the 10-K):",
                className="erw-muted d-block",
            ),
            html.Ul(srcs, className="erw-street-src"),
        ]
    )


def layer_view(layer: dict[str, Any]) -> html.Div:
    rows: list[tuple[str, str, list[Any], str]] = [
        ("GAAP operating income", "m", layer["gaap_operating_income"], "erw-fin-subtotal")
    ]
    for ln in layer["lines"]:
        if ln["section"] == "operating":
            tag = "" if ln.get("include", True) else " (not excluded)"
            rows.append((f"  + {ln['label']}{tag}", "m", ln["values"], ""))
    rows += [
        ("Non-GAAP operating income", "m", layer["operating_income"], "erw-fin-subtotal"),
        ("Non-GAAP operating margin", "pct", layer["operating_margin"], "erw-fin-ratio"),
        ("GAAP net income", "m", layer["gaap_net_income"], ""),
    ]
    for ln in layer["lines"]:
        if ln["section"] != "operating":
            rows.append((f"  + {ln['label']}", "m", ln["values"], ""))
    rows += [
        ("  Pre-tax adjustments", "m", layer["pretax_adjustments"], "erw-fin-memo"),
        (f"  + Tax effect ({layer['tax_rate']:.1%} in forecast years)", "m", layer["tax_effect"], ""),
        ("Non-GAAP net income", "m", layer["net_income"], "erw-fin-subtotal"),
        ("Diluted shares (m)", "m", layer["diluted_shares"], "erw-fin-memo"),
        ("GAAP diluted EPS ($)", "eps", layer["gaap_eps"], ""),
        ("Non-GAAP diluted EPS ($)", "eps", layer["eps"], "erw-fin-subtotal"),
    ]
    return _table(["Non-GAAP reconciliation ($M)", *layer["periods"]], rows)


def grid(cfg: dict[str, Any], periods: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Editable forecast inputs, in display units: % of revenue as %, share of amortisation as %, $M."""
    cols: list[dict[str, Any]] = [
        {"name": "Adjustment", "id": "label", "editable": False},
        {"name": "Method", "id": "method", "editable": False},
        {"name": "Excluded", "id": "include", "presentation": "dropdown"},
        *[{"name": p, "id": p, "type": "numeric"} for p in periods],
    ]
    rows = []
    for c in cfg.get("lines") or []:
        m = c.get("method")
        unit = {
            "pct_revenue": "% revenue",
            "model_amortization": "% of model amortisation",
            "amount": "$M",
        }.get(m, "")
        row: dict[str, Any] = {
            "line": c["line"],
            "label": c.get("label"),
            "method": ng.METHODS.get(m, m) if m == "model_sbc" else unit,
            "include": "yes" if c.get("include", True) else "no",
        }
        for p in periods:
            v = (c.get("values") or {}).get(p)
            row[p] = (
                None
                if m == "model_sbc" or v is None
                else round(v * 100, 2)
                if m in ("pct_revenue", "model_amortization")
                else round(v, 1)
            )
        rows.append(row)
    return rows, cols


def apply_grid(payload: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    out = copy.deepcopy(payload)
    cfg = out.setdefault("schedules", {}).setdefault("non_gaap", {})
    by_line = {r.get("line"): r for r in rows or []}
    periods = list(((out.get("schedules") or {}).get("base") or {}).get("periods") or [])
    for c in cfg.get("lines") or []:
        r = by_line.get(c["line"])
        if not r:
            continue
        c["include"] = r.get("include") != "no"
        if c.get("method") == "model_sbc":
            continue
        scale = 100.0 if c.get("method") in ("pct_revenue", "model_amortization") else 1.0
        vals = dict(c.get("values") or {})
        for p in periods:
            v = r.get(p)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                vals[p] = float(v) / scale
            elif isinstance(v, str) and v.strip():
                try:
                    vals[p] = float(v.replace(",", "")) / scale
                except ValueError:
                    pass
        c["values"] = vals
    return out


def apply_settings(payload: dict[str, Any], use: Any, tax_pct: Any) -> dict[str, Any]:
    out = copy.deepcopy(payload)
    cfg = out.setdefault("schedules", {}).setdefault("non_gaap", {})
    if use is not None:
        cfg["use"] = bool(use)
    if isinstance(tax_pct, (int, float)) and not isinstance(tax_pct, bool) and 0 <= tax_pct <= 60:
        cfg["tax_rate"] = {"value": round(float(tax_pct) / 100, 4), "note": "Entered by the analyst."}
    return out


def view(payload: dict[str, Any], case: str) -> html.Div:
    """The tab's contents for one case."""
    cfg = _cfg(payload)
    if not cfg:
        return html.Div(
            [
                html.P(
                    "No non-GAAP reconciliation yet. Run the Stage 4 agent: it reads the company's own "
                    "GAAP to non-GAAP reconciliation from its results releases on SEC EDGAR.",
                    className="erw-muted",
                )
            ]
        )
    street = cfg.get("street") or {}
    head = [
        html.Div(
            [
                html.Span(
                    STATUS_TEXT.get(cfg.get("status", ""), cfg.get("status", "")), className="erw-label me-2"
                ),
                html.Span(cfg.get("note", ""), className="erw-muted"),
            ]
        ),
    ]
    if street.get("label"):
        head.append(
            html.Div(
                [
                    html.Span("Street basis: ", className="erw-label"),
                    f"{street['label']}. {street.get('why') or ''}",
                ]
            )
        )
    st = (payload.get("statements") or {}).get(case) or {}
    layer = st.get("non_gaap")
    base = (payload.get("schedules") or {}).get("base") or {}
    periods = list(base.get("periods") or [])
    rows, cols = grid(cfg, periods)
    tax = (cfg.get("tax_rate") or {}).get("value")
    controls = html.Div(
        [
            dbc.Switch(id=USE, label="Build the non-GAAP layer on the forecast", value=bool(cfg.get("use"))),
            html.Div(
                [
                    html.Span("Tax effect of adjustments (%)", className="erw-label me-2"),
                    dbc.Input(
                        id=TAX,
                        type="number",
                        value=None if tax is None else round(tax * 100, 2),
                        debounce=True,
                        style={"width": "7rem"},
                        size="sm",
                    ),
                    html.Small(f" {(cfg.get('tax_rate') or {}).get('note', '')}", className="erw-muted ms-2"),
                ],
                className="d-flex align-items-center mt-1",
            ),
        ],
        className="mt-2",
    )
    parts: list[Any] = [*head, controls]
    if layer:
        parts.append(html.H6(f"Forecast: {case} case", className="mt-3"))
        parts.append(layer_view(layer))
    elif cfg.get("use"):
        parts.append(html.P("No statements for this case yet.", className="erw-muted"))
    if cfg.get("lines"):
        parts += [
            html.H6("Forecast inputs per adjustment (all cases)", className="mt-3"),
            dash_table.DataTable(
                id=GRID,
                data=rows,
                columns=cols,
                editable=True,
                dropdown={
                    "include": {"options": [{"label": "yes", "value": "yes"}, {"label": "no", "value": "no"}]}
                },
                style_table={"overflowX": "auto"},
                style_cell={"fontSize": "0.85rem", "padding": "2px 6px"},
                style_header={"fontWeight": "600"},
            ),
            html.Small(
                "SBC follows the SBC % revenue driver; amortisation follows the intangibles schedule. "
                "Excluded = no adds the item back to nothing (the company keeps it in its non-GAAP figures).",
                className="erw-hint d-block",
            ),
        ]
    else:
        # a company with no adjustments (GAAP only) still gets the grid, hidden: the edit callback takes the
        # switch, the tax box and the grid together, and Dash raises when only some of them are on the page
        parts.append(html.Div(dash_table.DataTable(id=GRID, data=[], columns=[]), style={"display": "none"}))
    parts.append(html.Div(id=STREET, className="mt-3"))
    hv = history_view(cfg)
    if hv:
        parts.append(hv)
    return html.Div(parts)


# ------------------------------------------------------------------ Street comparison (like with like)
def street_view(payload: dict[str, Any], case: str, rows: list[dict[str, Any]]) -> Any:
    st = (payload.get("statements") or {}).get(case) or {}
    periods = list(st.get("periods") or [])[1:]
    years = [y for p in periods if (y := fy_year(p.rstrip("E"))) is not None]
    if not years or not rows:
        return html.Small(
            "No Street estimates for this company yet (upload broker reports or a consensus export).",
            className="erw-muted",
        )
    layer = st.get("non_gaap") or {}
    inc = st.get("income_statement") or {}
    rev = list(inc.get("revenue") or [])[1:]
    gaap_margin = [
        o / r if isinstance(o, (int, float)) and r else None
        for o, r in zip(list(inc.get("operating_income") or [])[1:], rev, strict=False)
    ]
    lines = [
        ("EPS ($)", "eps", bs.GAAP, list(inc.get("eps_diluted") or [])[1:], "eps"),
        ("Operating margin", "operating_margin", bs.GAAP, gaap_margin, "pct"),
    ]
    if layer:
        lines += [
            ("EPS ($)", "eps", bs.NON_GAAP, list(layer.get("eps") or [])[1:], "eps"),
            (
                "Operating margin",
                "operating_margin",
                bs.NON_GAAP,
                list(layer.get("operating_margin") or [])[1:],
                "pct",
            ),
        ]
    body = []
    for label, metric, basis, mine, style in lines:
        street = bs.by_year(rows, metric, basis, years)
        if not street:
            continue
        cells = []
        for i, y in enumerate(years):
            s = street.get(y)
            m = mine[i] if i < len(mine) else None
            if s is None:
                cells.append(html.Td(_n(m, style), className="erw-num"))
                continue
            gap = (
                (m / s["median"] - 1)
                if style == "eps" and isinstance(m, (int, float)) and s["median"]
                else (m - s["median"]) * 100
                if isinstance(m, (int, float))
                else None
            )
            gap_txt = "" if gap is None else (f" ({gap:+.1%})" if style == "eps" else f" ({gap:+.1f}pp)")
            who = ", ".join(f"{n} {_n(v, style)}" for n, v in s["sources"])
            cells.append(
                html.Td(
                    [
                        _n(m, style),
                        html.Br(),
                        html.Small(
                            f"Street {_n(s['median'], style)} (n={s['n']}){gap_txt}", className="erw-muted"
                        ),
                    ],
                    className="erw-num",
                    title=who,
                )
            )
        body.append(html.Tr([html.Td(f"{label}, {bs.label(basis)}", className="erw-fin-label"), *cells]))
    if not body:
        return html.Small(
            "The Street estimates in your sources give no EPS or operating margin with a stated basis.",
            className="erw-muted",
        )
    unknown = [
        r for r in bs.clean(rows) if r.get("metric") in ("eps", "operating_margin") and not r.get("basis")
    ]
    note = (
        f"{len(unknown)} Street figure(s) do not say whether they are GAAP or non-GAAP and are not compared."
        if unknown
        else ""
    )
    return html.Div(
        [
            html.H6("Model vs Street, like with like", className="mb-1"),
            html.Div(
                html.Table(
                    [
                        html.Thead(
                            html.Tr(
                                [
                                    html.Th("", className="erw-fin-label"),
                                    *[html.Th(p, className="erw-num") for p in periods],
                                ]
                            )
                        ),
                        html.Tbody(body),
                    ],
                    className="erw-fin-table erw-fc-table",
                ),
                className="erw-fin-wrap",
            ),
            html.Small(note, className="erw-muted") if note else None,
        ]
    )


def register_callbacks(app, payload_id: Any, case_id: str, street_rows: Any) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Input(GRID, "data_timestamp"),
        Input(USE, "value"),
        Input(TAX, "value"),
        State(GRID, "data"),
        State(payload_id, "value"),
        prevent_initial_call=True,
    )
    def _edit(_ts, use, tax, rows, payload_text):  # type: ignore[no-untyped-def]
        try:
            payload = json.loads(payload_text or "{}")
        except ValueError:
            return no_update
        if not _cfg(payload):
            return no_update
        trig = ctx.triggered_id
        if trig == GRID:
            new = apply_grid(payload, rows or [])
        elif trig == USE and bool(use) != bool(_cfg(payload).get("use")):
            new = apply_settings(payload, use, None)
        elif trig == TAX:
            new = apply_settings(payload, None, tax)
        else:
            return no_update
        if new == payload:
            return no_update
        return json.dumps(new, indent=2, default=str)

    @app.callback(
        Output(STREET, "children"),
        Input(payload_id, "value"),
        Input(case_id, "value"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _street(payload_text, case, run_id):  # type: ignore[no-untyped-def]
        try:
            payload = json.loads(payload_text or "{}")
        except ValueError:
            return no_update
        return street_view(payload, case or "base", street_rows(run_id))
