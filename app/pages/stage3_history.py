"""Stage 3 work area: the three financial statements and a trend chart (blueprint 2.2 B, 3.2).

Built from the Stage 3 payload facts by ``erw.engine.statements``:

* summary: approved / proposed facts, whether the balance sheet ties, open flags, trend notes;
* three tabs (Income statement, Balance sheet, Cash flow statement) on an Annual, Quarterly or
  Annual + LTM basis. Every reported number links to its filing (hover shows form, accession and XBRL
  concept); derived subtotals and ratios are marked;
* a trend box: pick line items and a view (reported value, YoY growth, change vs prior period, growth vs
  prior period, % of revenue, % of total assets, indexed to 100), line or bar, log scale, value labels,
  with a CAGR / change summary table.

The payload JSON stays under "Advanced" and is what the review gate saves.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import Input, Output, State, dcc, html

from app.components.charts import GRAPH_CONFIG, SERIES, style
from app.components.stage_panel import pid
from erw.domain.models import StageId
from erw.engine import statements as S

STAGE = StageId.HISTORY
P = "st3"
BASES = {"annual": "Annual", "quarterly": "Quarterly", "ltm": "Annual + LTM"}
DEFAULT_ITEMS = ["revenue", "gross_profit", "operating_income", "net_income", "fcf"]
MAX_SERIES = 6
# fixed colour per line item, so a filter never repaints the survivors (dataviz: colour follows entity)
COLOR_KEYS = [
    "revenue",
    "gross_profit",
    "operating_income",
    "net_income",
    "fcf",
    "cfo",
    "total_opex",
    "capex",
]
MODE_UNITS = {
    "yoy": "%",
    "pop": "%",
    "pct_revenue": "% of revenue",
    "pct_assets": "% of total assets",
    "indexed": "Index (first period = 100)",
}


def parse(payload_text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(payload_text) if payload_text and payload_text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


# ------------------------------------------------------------------ formatting (pure, tested)
def fmt(row: S.Row, value: float | None) -> str:
    if value is None:
        return "–"
    if row.style == "ratio":
        return f"{value * 100:.1f}%"
    if row.style == "per_share":
        return f"({abs(value):.2f})" if value < 0 else f"{value:.2f}"
    shown = S.display_value(row, value)
    assert shown is not None
    text = f"{abs(shown):,.0f}"
    return f"({text})" if shown < 0 else text


def unit_of(key: str) -> str:
    r = S.ROWS.get(key)
    if r is None:
        return "$ millions"
    return {"ratio": "%", "per_share": "$ per share", "shares": "millions of shares"}.get(
        r.style, "$ millions"
    )


def color_of(key: str, selected: list[str]) -> str:
    if key in COLOR_KEYS:
        return SERIES[COLOR_KEYS.index(key)]
    used = {COLOR_KEYS.index(k) for k in selected if k in COLOR_KEYS}
    others = [k for k in selected if k not in COLOR_KEYS]
    free = [i for i in range(len(SERIES)) if i not in used]
    return SERIES[free[others.index(key) % len(free)]] if free else SERIES[-1]


# ------------------------------------------------------------------ statement tables
def _cell(row: S.Row, col: S.Column) -> html.Td:
    c = row.cells.get(col.key)
    if c is None:
        return html.Td("–", className="erw-num erw-na")
    text = fmt(row, c.value)
    tip = c.source or ""
    if c.ytd:
        tip = f"Year to date ({c.ytd} months, as filed in the 10-Q). {tip}"
    classes = ["erw-num"]
    if c.derived:
        classes.append("erw-derived")
    if c.status != "approved":
        classes.append("erw-proposed")
        tip = f"{c.status}: {tip}"
    body: list[Any] = [
        html.A(text, href=c.url, target="_blank", title=tip) if c.url else html.Span(text, title=tip)
    ]
    if c.ytd:
        body.append(html.Sup(f" {c.ytd}M YTD", className="erw-ytd"))
    return html.Td(body, className=" ".join(classes))


def statement_table(st: S.Statement) -> Any:
    if not st.rows:
        return html.Div(
            [
                html.I(className="bi bi-table"),
                html.H5(f"No {st.title.lower()} data yet"),
                html.Div("Run the agent and accept its proposals, or add facts under Advanced."),
            ],
            className="erw-empty",
        )
    head = html.Thead(
        html.Tr(
            [html.Th("$ millions", className="erw-fin-label")]
            + [
                html.Th([html.Div(c.label), html.Div(c.sub, className="erw-fin-sub")], className="erw-num")
                for c in st.columns
            ]
        )
    )
    body = html.Tbody(
        [
            html.Tr(
                [html.Td(r.label, className="erw-fin-label")] + [_cell(r, c) for c in st.columns],
                className=f"erw-fin-{r.style}",
            )
            for r in st.rows
        ]
    )
    return html.Div(html.Table([head, body], className="erw-fin-table"), className="erw-fin-wrap")


def summary_bar(payload: dict[str, Any], annual: dict[str, S.Statement]) -> html.Div:
    facts = payload.get("facts") or []
    approved = sum(1 for f in facts if f.get("status", "approved") == "approved")
    proposed = sum(1 for f in facts if f.get("status") == "proposed")
    ties = S.balance_ties(annual["balance"])
    flags = payload.get("flags") or []
    open_flags = [f for f in flags if f.get("status") == "open"]
    chips = [
        html.Span(f"{approved} approved facts", className="erw-pill erw-pill-ok" if approved else "erw-pill"),
        html.Span(f"{proposed} proposed", className="erw-pill erw-pill-wait") if proposed else None,
        html.Span(
            (
                "Balance sheet ties"
                if all(ties.values())
                else "Balance sheet does not tie: " + ", ".join(k for k, ok in ties.items() if not ok)
            ),
            className="erw-pill " + ("erw-pill-ok" if all(ties.values()) else "erw-pill-block"),
        )
        if ties
        else None,
        html.Span(
            f"{len(open_flags)} open flag{'s' if len(open_flags) != 1 else ''} of {len(flags)}",
            className="erw-pill "
            + (
                "erw-pill-block"
                if any(f.get("severity") == "high" for f in open_flags)
                else "erw-pill-wait"
                if open_flags
                else "erw-pill-ok"
            ),
        )
        if flags
        else None,
        html.Span(
            f"{len(payload.get('earnings_call_sentiment') or [])} earnings-call readings",
            className="erw-pill",
        )
        if payload.get("earnings_call_sentiment")
        else None,
    ]
    flag_list = (
        html.Details(
            [
                html.Summary(
                    f"Flags and trend notes ({len(flags)} flags, "
                    f"{len(payload.get('trend_notes') or [])} notes)"
                ),
                html.Ul(
                    [
                        html.Li(
                            [
                                html.Span(
                                    f.get("severity", ""),
                                    className=f"erw-sev erw-sev-{f.get('severity', '')}",
                                ),
                                f" {f.get('title', '')} ",
                                html.Span(f"({f.get('status', '')})", className="erw-muted"),
                            ]
                        )
                        for f in flags
                    ]
                    + [
                        html.Li([html.Span("note", className="erw-sev"), " ", n])
                        for n in payload.get("trend_notes") or []
                    ],
                    className="erw-flag-list",
                ),
            ],
            className="erw-history",
            open=bool(open_flags),
        )
        if flags or payload.get("trend_notes")
        else None
    )
    return html.Div([html.Div([c for c in chips if c is not None], className="erw-chips"), flag_list])


def item_options(statements: dict[str, S.Statement]) -> list[dict[str, Any]]:
    opts = []
    for st in statements.values():
        for r in st.rows:
            if r.key == "cf_net_income":
                continue
            opts.append({"label": f"{r.label} · {st.title.split()[0]}", "value": r.key})
    return opts


def keep_items(selected: list[str] | None, options: list[dict[str, Any]]) -> list[str]:
    """Keep the analyst's picks that this run has; fall back to the defaults it has (run switched)."""
    have = [o["value"] for o in options]
    kept = [k for k in selected or [] if k in have]
    return kept or [k for k in DEFAULT_ITEMS if k in have]


# ------------------------------------------------------------------ chart (pure, tested)
def chart(
    statements: dict[str, S.Statement],
    items: list[str],
    mode: str,
    basis: str,
    kind: str = "line",
    options: list[str] | None = None,
) -> tuple[go.Figure, list[str]]:
    """Figure plus notes (items left out and why)."""
    options = options or []
    notes: list[str] = []
    items = [k for k in items if k in S.ROWS][:MAX_SERIES]
    if mode == "absolute" and items:
        base_unit = unit_of(items[0])
        dropped = [k for k in items if unit_of(k) != base_unit]
        if dropped:
            notes.append(
                "One axis per chart: "
                + ", ".join(S.ROWS[k].label for k in dropped)
                + f" use a different unit than {base_unit}; pick them on their own."
            )
        items = [k for k in items if unit_of(k) == base_unit]
        y_title = base_unit
    else:
        if mode in ("pct_revenue", "pct_assets", "indexed", "yoy", "pop"):
            ratios = [k for k in items if S.ROWS[k].style == "ratio"]
            if ratios and mode != "change":
                notes.append(
                    ", ".join(S.ROWS[k].label for k in ratios) + " are already ratios; shown as reported."
                )
        y_title = MODE_UNITS.get(mode, unit_of(items[0]) if items else "")
        if mode == "change":
            y_title = f"Change vs prior period ({unit_of(items[0]) if items else '$ millions'})"
    fig = go.Figure()
    log = "log" in options and mode in ("absolute", "indexed")
    for key in items:
        if S.ROWS[key].style == "ratio" and mode not in ("absolute", "change"):
            labels, vals = S.transform(statements, key, "absolute", basis)
            vals = [v * 100 if v is not None else None for v in vals]
        else:
            labels, vals = S.transform(statements, key, mode, basis)
            if S.ROWS[key].style == "ratio":
                vals = [v * 100 if v is not None else None for v in vals]
        if log and any(v is not None and v <= 0 for v in vals):
            notes.append(f"{S.ROWS[key].label} has zero or negative values; log scale skipped.")
            log = False
        color = color_of(key, items)
        text = [_short(v, mode, key) for v in vals] if "values" in options else None
        name = S.ROWS[key].label
        if kind == "bar":
            fig.add_bar(
                x=labels,
                y=vals,
                name=name,
                marker={"color": color},
                text=text,
                textposition="outside",
                hovertemplate="%{y:,.1f}<extra>" + name + "</extra>",
            )
        else:
            fig.add_scatter(
                x=labels,
                y=vals,
                name=name,
                mode="lines+markers" + ("+text" if text else ""),
                line={"color": color, "width": 2},
                marker={"size": 8, "color": color},
                text=text,
                textposition="top center",
                connectgaps=False,
                hovertemplate="%{y:,.1f}<extra>" + name + "</extra>",
            )
    if mode in ("yoy", "pop", "change"):
        fig.add_hline(y=0, line={"color": "#b8b7b0", "width": 1})
    style(
        fig,
        height=360,
        hovermode="x unified",
        barmode="group",
        bargap=0.25,
        bargroupgap=0.08,
        barcornerradius=4,
        showlegend=len(items) >= 2,
    )
    fig.update_yaxes(
        title={"text": y_title, "font": {"size": 12}},
        type="log" if log else "linear",
        ticksuffix="%" if y_title.startswith("%") or y_title == "%" else "",
    )
    fig.update_xaxes(type="category")
    return fig, notes


def _short(v: float | None, mode: str, key: str) -> str:
    if v is None:
        return ""
    if mode in ("yoy", "pop", "pct_revenue", "pct_assets") or S.ROWS[key].style == "ratio":
        return f"{v:.0f}%"
    if mode == "indexed":
        return f"{v:.0f}"
    if abs(v) >= 1000:
        return f"{v / 1000:,.1f}k"
    return f"{v:,.0f}"


def summary_table(statements: dict[str, S.Statement], items: list[str], basis: str) -> Any:
    rows = []
    for key in items[:MAX_SERIES]:
        s = S.summary(statements, key, basis)
        if s.get("points", 0) < 2:
            rows.append(
                html.Tr(
                    [html.Td(s["label"]), html.Td("Not enough periods", colSpan=6, className="erw-muted")]
                )
            )
            continue
        r = S.ROWS[key]
        is_ratio = r.style == "ratio"

        def num(v: float | None, r: S.Row = r, is_ratio: bool = is_ratio) -> str:
            if v is None:
                return "–"
            return f"{v * 100:.1f}%" if is_ratio else fmt(r, v / r.sign if r.style == "item" else v)

        change = f"{s['change'] * 10000:+,.0f} bps" if is_ratio else num(s["change"])
        rows.append(
            html.Tr(
                [
                    html.Td(s["label"]),
                    html.Td(f"{s['from']} → {s['to']}"),
                    html.Td(num(s["first"]), className="erw-num"),
                    html.Td(num(s["last"]), className="erw-num"),
                    html.Td(change, className="erw-num"),
                    html.Td(
                        "–" if is_ratio or s["cagr"] is None else f"{s['cagr'] * 100:.1f}%",
                        className="erw-num",
                    ),
                    html.Td(
                        "–"
                        if is_ratio or s["latest_growth"] is None
                        else f"{s['latest_growth'] * 100:+.1f}%",
                        className="erw-num",
                    ),
                ]
            )
        )
    head = html.Thead(
        html.Tr(
            [
                html.Th(h)
                for h in ("Line item", "Span", "First", "Latest", "Change", "CAGR", "Latest vs prior")
            ]
        )
    )
    return html.Table([head, html.Tbody(rows)], className="table table-sm erw-trend-summary")


# ------------------------------------------------------------------ layout
def work_area() -> html.Div:
    controls = html.Div(
        [
            dbc.RadioItems(
                id=f"{P}-basis",
                options=[{"label": v, "value": k} for k, v in BASES.items()],
                value="annual",
                className="erw-segmented",
                inputClassName="btn-check",
                labelClassName="btn btn-outline-secondary btn-sm",
                labelCheckedClassName="active",
            ),
            dbc.Checklist(
                id=f"{P}-proposed",
                options=[{"label": "Show proposed facts", "value": "yes"}],
                value=[],
                switch=True,
                className="erw-switch",
            ),
        ],
        className="erw-fin-controls",
    )
    tabs = dbc.Tabs(
        [
            dbc.Tab(html.Div(id=f"{P}-tbl-{key}"), label=title, tab_id=key)
            for key, (title, _) in S.STATEMENTS.items()
        ],
        id=f"{P}-tabs",
        active_tab="income",
        className="erw-fin-tabs",
    )
    legend = html.Small(
        "$ millions except per-share data and ratios. (x) = negative or cash outflow. Italic = derived from "
        "reported lines. Click a number to open its filing; hover for the form, accession and XBRL concept. "
        "Quarterly cash-flow figures marked YTD are year-to-date as filed in the 10-Q; "
        "Q4 = fiscal year − Q1–Q3.",
        className="erw-hint d-block mt-2",
    )
    trend = html.Div(
        [
            html.Div([html.I(className="bi bi-graph-up"), "Trend analysis"], className="erw-card-title"),
            html.Div(
                [
                    html.Div(
                        [
                            html.Span("Line items", className="erw-label"),
                            dcc.Dropdown(
                                id=f"{P}-items",
                                multi=True,
                                value=DEFAULT_ITEMS,
                                placeholder=f"Pick up to {MAX_SERIES} line items",
                            ),
                        ],
                        className="erw-trend-items",
                    ),
                    html.Div(
                        [
                            html.Span("View", className="erw-label"),
                            dbc.Select(
                                id=f"{P}-mode",
                                value="absolute",
                                size="sm",
                                options=[{"label": v, "value": k} for k, v in S.MODES.items()],
                            ),
                        ],
                    ),
                    html.Div(
                        [
                            html.Span("Periods", className="erw-label"),
                            dbc.Select(
                                id=f"{P}-cbasis",
                                value="annual",
                                size="sm",
                                options=[
                                    {"label": "Annual", "value": "annual"},
                                    {"label": "Quarterly", "value": "quarterly"},
                                    {"label": "Annual + LTM", "value": "ltm"},
                                ],
                            ),
                        ],
                    ),
                    html.Div(
                        [
                            html.Span("Chart", className="erw-label"),
                            dbc.RadioItems(
                                id=f"{P}-kind",
                                value="line",
                                inline=True,
                                options=[
                                    {"label": "Line", "value": "line"},
                                    {"label": "Bar", "value": "bar"},
                                ],
                            ),
                        ],
                    ),
                    html.Div(
                        [
                            html.Span("Options", className="erw-label"),
                            dbc.Checklist(
                                id=f"{P}-opts",
                                value=[],
                                inline=True,
                                options=[
                                    {"label": "Log scale", "value": "log"},
                                    {"label": "Value labels", "value": "values"},
                                ],
                            ),
                        ],
                    ),
                ],
                className="erw-trend-controls",
            ),
            html.Div(id=f"{P}-notes"),
            dcc.Graph(id=f"{P}-graph", config=GRAPH_CONFIG, className="erw-chart"),
            html.Div(id=f"{P}-summary", className="table-responsive"),
            html.Small(
                "YoY growth compares with the same period a year earlier (four quarters back in quarterly "
                "view). CAGR uses the first and latest periods shown; growth is left blank when the base is "
                "negative.",
                className="erw-hint d-block",
            ),
        ],
        className="erw-card erw-trend",
    )
    return html.Div(
        [html.Div(id=f"{P}-summarybar", className="mb-3"), controls, tabs, legend, trend],
        className="erw-fin",
    )


# ------------------------------------------------------------------ callbacks
def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    payload = pid("payload", STAGE)

    @app.callback(
        Output(f"{P}-summarybar", "children"),
        *[Output(f"{P}-tbl-{key}", "children") for key in S.STATEMENTS],
        Output(f"{P}-items", "options"),
        Output(f"{P}-items", "value"),
        Input(payload, "value"),
        Input(f"{P}-basis", "value"),
        Input(f"{P}-proposed", "value"),
        State(f"{P}-items", "value"),
    )
    def _statements(payload_text, basis, proposed, items):  # type: ignore[no-untyped-def]
        data = parse(payload_text)
        facts = data.get("facts") or []
        include = bool(proposed)
        sts = S.build(facts, basis or "annual", include_proposed=include)
        annual = sts if basis == "annual" else S.build(facts, "annual", include_proposed=include)
        options = item_options(S.build(facts, "annual", include_proposed=True))
        return (
            summary_bar(data, annual),
            *[statement_table(sts[key]) for key in S.STATEMENTS],
            options,
            keep_items(items, options),
        )

    @app.callback(
        Output(f"{P}-graph", "figure"),
        Output(f"{P}-summary", "children"),
        Output(f"{P}-notes", "children"),
        Input(payload, "value"),
        Input(f"{P}-items", "value"),
        Input(f"{P}-mode", "value"),
        Input(f"{P}-cbasis", "value"),
        Input(f"{P}-kind", "value"),
        Input(f"{P}-opts", "value"),
        State(f"{P}-proposed", "value"),
    )
    def _chart(payload_text, items, mode, basis, kind, opts, proposed):  # type: ignore[no-untyped-def]
        sts = S.build(
            parse(payload_text).get("facts") or [], basis or "annual", include_proposed=bool(proposed)
        )
        items = list(items or [])
        notes: list[str] = []
        if len(items) > MAX_SERIES:
            notes.append(f"Showing the first {MAX_SERIES} line items; more than that stops being readable.")
        fig, more = chart(sts, items, mode or "absolute", basis or "annual", kind or "line", opts or [])
        notes += more
        note_div = (
            html.Div(
                [html.Div([html.I(className="bi bi-info-circle me-1"), n]) for n in notes],
                className="erw-hint",
            )
            if notes
            else None
        )
        return fig, summary_table(sts, items, basis or "annual"), note_div
