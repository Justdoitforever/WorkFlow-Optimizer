"""Stage 3 work area: the three financial statements and a trend chart (blueprint 2.2 B, 3.2).

Built from the Stage 3 payload facts by ``erw.engine.statements``:

* summary tiles (facts approved of total, flags with high ones open, statements tie, periods) and
  revenue ($ billions) and margin charts, kept as two charts (one axis each);
* three tabs (Income statement, Balance sheet, Cash flow statement) on an Annual, Quarterly or
  Annual + LTM basis. Every reported number links to its filing; hover shows line item, period, review
  status and source. Cells are shaded by review status (approved / awaiting review / rejected, the last
  two on request); derived subtotals and ratios are marked;
* flags as cards (severity, status, source links) and, collapsed, trend notes, adjustments, derived
  values and checks, ratios and every source URL;
* a trend box: pick line items and a view (reported value, YoY growth, change vs prior period, growth vs
  prior period, % of revenue, % of total assets, indexed to 100), line or bar, log scale, value labels,
  with a CAGR / change summary table.

The payload JSON stays under "Advanced" and is what the review gate saves.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

from app.components import retail_view, share_basis_notice, trace_panel
from app.components.charts import GRAPH_CONFIG, SERIES, style
from app.components.stage_panel import gate_view, pid, proposals_view
from erw.domain.models import StageId
from erw.engine import statements as S
from erw.services import line_edits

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


def rowdef(statements: dict[str, S.Statement] | None, key: str) -> S.RowDef:
    """Label and style of a line: the statements' own row (company lines, renames) or the template."""
    for st in (statements or {}).values():
        r = st.row(key)
        if r is not None:
            return S.RowDef(r.key, r.label, r.style, r.sign)
    return S.ROWS.get(key) or S.RowDef(key, key)


def unit_of(key: str, statements: dict[str, S.Statement] | None = None) -> str:
    r = rowdef(statements, key) if statements else S.ROWS.get(key)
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
STATUS_TEXT = {"approved": "approved", "proposed": "awaiting review", "rejected": "rejected"}


def _cell(row: S.Row, col: S.Column) -> html.Td:
    c = row.cells.get(col.key)
    if c is None:
        return html.Td("–", className="erw-num erw-na")
    text = fmt(row, c.value)
    status = STATUS_TEXT.get(c.status, c.status)
    lines = [f"{row.label} · {col.label}{' (' + col.sub + ')' if col.sub else ''}"]
    lines.append(f"Derived · {status}" if c.derived else status.capitalize())
    if c.ytd:
        lines.append(f"Year to date ({c.ytd} months), as filed in the 10-Q")
    lines.append(f"Source: {c.source or 'none'}")
    tip = "\n".join(lines)
    classes = ["erw-num", f"erw-fact-{c.status}"]
    if c.derived:
        classes.append("erw-derived")
    body: list[Any] = [
        html.A(text, href=c.url, target="_blank", title=tip) if c.url else html.Span(text, title=tip)
    ]
    if c.ytd:
        body.append(html.Sup(f" {c.ytd}M YTD", className="erw-ytd"))
    return html.Td(body, className=" ".join(classes))


def _label_style(r: S.Row) -> dict[str, str] | None:
    """Indent under the parent line; headings (no numbers) in bold, as on the filed statement."""
    style: dict[str, str] = {}
    if r.depth:
        style["paddingLeft"] = f"{0.5 + 1.1 * r.depth:.1f}rem"
    if r.style == "heading":
        style["fontWeight"] = "600"
    return style or None


def statement_table(st: S.Statement) -> Any:
    if not st.rows:
        return html.Div(
            [
                html.I(className="bi bi-table"),
                html.H5(f"No {st.title.lower()} data yet"),
                html.Div(
                    "Run the agent and accept its proposals, import a spreadsheet (e.g. a Bloomberg export) "
                    "below, or add facts under Advanced."
                ),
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
                [
                    html.Td(
                        r.label,
                        className="erw-fin-label" + (" erw-fin-custom" if r.custom else ""),
                        style=_label_style(r),
                        title="Company line (imported or from the filing)" if r.custom else None,
                    )
                ]
                + (
                    [html.Td("", className="erw-num") for _ in st.columns]
                    if r.style == "heading"
                    else [_cell(r, c) for c in st.columns]
                ),
                className=f"erw-fin-{r.style}",
            )
            for r in st.rows
        ]
    )
    return html.Div(html.Table([head, body], className="erw-fin-table"), className="erw-fin-wrap")


def _tile(label: str, value: Any, sub: str = "", tone: str = "") -> html.Div:
    return html.Div(
        [
            html.Div(label, className="erw-label"),
            html.Div(value, className=f"erw-stat-value {tone}".strip()),
            html.Div(sub, className="erw-stat-sub") if sub else None,
        ],
        className="erw-stat",
    )


def summary_tiles(
    payload: dict[str, Any], annual: dict[str, S.Statement], quarterly: dict[str, S.Statement]
) -> html.Div:
    """Facts approved of total, flags (high still open), statements tie, periods with data."""
    facts = [f for f in payload.get("facts") or [] if isinstance(f, dict)]
    approved = sum(1 for f in facts if f.get("status", "approved") == "approved")
    pending = sum(1 for f in facts if f.get("status") == "proposed")
    rejected = sum(1 for f in facts if f.get("status") == "rejected")
    flags = [f for f in payload.get("flags") or [] if isinstance(f, dict)]
    open_flags = [f for f in flags if f.get("status") == "open"]
    open_high = [f for f in open_flags if f.get("severity") == "high"]
    ties = S.balance_ties(annual["balance"])
    # every subtotal of the company's own statements, per year (calculation linkbase)
    checks = S.subtotal_checks(annual, payload.get("lines") or [])
    failing = [c for c in checks if not c.ok]
    tie_ok = (all(ties.values()) if ties else bool(payload.get("statements_tie"))) and not failing
    review = ", ".join(
        x
        for x in (f"{pending} awaiting review" if pending else "", f"{rejected} rejected" if rejected else "")
        if x
    )
    if open_high:
        flag_sub = f"{len(open_high)} high still open"
    elif open_flags:
        flag_sub = f"{len(open_flags)} open, none high"
    else:
        flag_sub = "none open"
    broken = ", ".join(k for k, ok in ties.items() if not ok)
    tie_sub = "assets = liabilities + equity" + (f": not in {broken}" if broken else "")
    if checks:
        tie_sub += f"; {len(checks) - len(failing)} of {len(checks)} subtotal checks add up"
        if failing:
            tie_sub += " (not: " + ", ".join(f"{c.label} {c.column}" for c in failing[:3])
            tie_sub += " ..." if len(failing) > 3 else ""
            tie_sub += ")"
    return html.Div(
        [
            _tile(
                "Facts approved",
                f"{approved} of {len(facts)}",
                review or "all reviewed",
                "erw-good" if facts and not pending else "",
            ),
            _tile("Flags", f"{len(flags)}", flag_sub, "erw-bad" if open_high else ""),
            _tile(
                "Statements tie",
                "Yes" if tie_ok else ("No" if ties or failing else "–"),
                tie_sub,
                "erw-good" if tie_ok else ("erw-bad" if ties or failing else ""),
            ),
            _tile(
                "Periods",
                f"{len(annual['income'].columns)} yr · {len(quarterly['income'].columns)} qtr",
                "fiscal years and quarters with data",
            ),
        ],
        className="erw-stats",
    )


def _flag_card(f: dict[str, Any]) -> html.Div:
    sev = str(f.get("severity") or "medium")
    status = str(f.get("status") or "open")
    src = str(f.get("source") or "")
    links = [S.source_url(u) for u in S.URL_RE.findall(src)]
    text = S.URL_RE.sub("", src).strip(" ;,()")
    badge = "in_review" if status == "open" else "approved"
    return html.Div(
        [
            html.Div(
                [
                    html.Span(sev, className=f"erw-sev erw-sev-{sev}"),
                    html.Span(status, className=f"erw-badge erw-badge-{badge}"),
                ],
                className="d-flex gap-2 mb-1",
            ),
            html.Div(f.get("title", ""), className="erw-flag-title"),
            html.Div(
                [text, *[html.A(" source", href=u, target="_blank") for u in links[:2]]],
                className="erw-muted erw-flag-src",
            )
            if src
            else None,
        ],
        className=f"erw-flag-card erw-flag-{status}",
    )


def share_basis_section(payload: dict[str, Any]) -> html.Div | None:
    """The stock splits applied to the figures (erw.ingest.share_splits), what was left as filed and what
    the restatement does not cover. Nothing when the filings confirm no split."""
    from erw.ingest import share_splits as ss

    basis = payload.get("share_basis") if isinstance(payload.get("share_basis"), dict) else {}
    text = ss.note(basis)
    if not text:
        return None
    lines: list[Any] = [html.Div([html.I(className="bi bi-scissors me-1"), html.B("Share basis. "), text])]
    restated = basis.get("restated")
    if isinstance(restated, int):
        lines.append(
            html.Div(
                f"{restated} share and per-share figure(s) restated; each keeps its filed value and the "
                "reason (shown as an adjusted value)."
            )
        )
    for s in ss.splits_of(basis):
        lines.append(html.Div("Evidence: " + "; ".join(s.evidence) + ".", className="small"))
    undated = [str(u) for u in basis.get("undated") or []]
    if undated:
        lines.append(
            html.Div(
                f"Left as entered ({len(undated)}): share or per-share figures from an import or typed in "
                "carry no filing date, so their share basis cannot be told. Check: "
                + "; ".join(undated[:8])
                + (" ..." if len(undated) > 8 else "")
                + ".",
                className="small",
            )
        )
    lines.append(html.Div(str(basis.get("limits") or ss.limits()), className="small text-muted"))
    return html.Div(lines, className="alert alert-info mt-3 mb-0", id=f"{P}-share-basis")


def flags_section(payload: dict[str, Any]) -> html.Div | None:
    """Flags as cards: open first, then by severity."""
    flags = [f for f in payload.get("flags") or [] if isinstance(f, dict)]
    if not flags:
        return None
    status_rank = {"open": 0, "accepted": 1, "resolved": 2}
    sev_rank = {"high": 0, "medium": 1, "low": 2}
    flags.sort(
        key=lambda f: (status_rank.get(str(f.get("status")), 3), sev_rank.get(str(f.get("severity")), 3))
    )
    return html.Div(
        [
            html.Div([html.I(className="bi bi-flag"), f"Flags ({len(flags)})"], className="erw-form-title"),
            html.Div([_flag_card(f) for f in flags], className="erw-flag-cards"),
        ],
        className="mt-3",
    )


def _plain(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        return f"{v:,.2f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def _dict_table(rows: list[Any]) -> html.Table:
    dicts = [r for r in rows if isinstance(r, dict)]
    keys = list(dict.fromkeys(k for r in dicts for k in r))
    return html.Table(
        [
            html.Thead(html.Tr([html.Th(k.replace("_", " ")) for k in keys])),
            html.Tbody([html.Tr([html.Td(_plain(r.get(k))) for k in keys]) for r in dicts]),
        ],
        className="table table-sm mb-0",
    )


def ratio_text(key: str, v: Any) -> str:
    if isinstance(v, float) and abs(v) < 5 and "days" not in key:
        return f"{v:.2f}x" if "conversion" in key else f"{v:.1%}"
    return _plain(v)


def _ratios(ratios: dict[str, Any]) -> html.Table:
    rows = []
    for k, v in ratios.items():
        val = (
            ", ".join(f"{kk} {ratio_text(k, vv)}" for kk, vv in v.items())
            if isinstance(v, dict)
            else ratio_text(k, v)
        )
        rows.append(html.Tr([html.Td(k.replace("_", " ")), html.Td(val)]))
    return html.Table(html.Tbody(rows), className="table table-sm mb-0")


def _details(title: str, body: Any) -> html.Details:
    return html.Details([html.Summary(title), body], className="erw-history")


def extras_section(payload: dict[str, Any]) -> html.Div | None:
    """Collapsed: trend notes, adjustments, derived values and checks, ratios and every source URL."""
    parts: list[Any] = []
    notes = payload.get("trend_notes") or []
    if notes:
        parts.append(
            _details(
                f"Trend notes ({len(notes)})",
                html.Ul([html.Li(n) for n in notes], className="erw-report-list"),
            )
        )
    if payload.get("adjustments"):
        parts.append(
            _details(f"Adjustments ({len(payload['adjustments'])})", _dict_table(payload["adjustments"]))
        )
    if payload.get("derived"):
        parts.append(
            _details(
                f"Derived values and checks ({len(payload['derived'])})", _dict_table(payload["derived"])
            )
        )
    stores = retail_view.store_table(payload.get("store_data") or {})
    if stores is not None:
        parts.append(_details("Store figures (comparable sales, stores, other income)", stores))
    if payload.get("ratios"):
        parts.append(_details("Ratios", _ratios(payload["ratios"])))
    sources = sorted(
        {
            S.source_url(u)
            for f in payload.get("facts") or []
            if isinstance(f, dict)
            for u in S.URL_RE.findall(str(f.get("source") or ""))
        }
    )
    if sources:
        parts.append(
            _details(
                f"Sources ({len(sources)})",
                html.Ul(
                    [html.Li(html.A(u, href=u, target="_blank")) for u in sources],
                    className="erw-report-list",
                ),
            )
        )
    return html.Div(parts, className="erw-st3-extras") if parts else None


def snapshot_charts(annual: dict[str, S.Statement]) -> html.Div | None:
    """Revenue ($ billions, bars) and margins (%) as two charts: never one dual-axis chart."""
    labels, rev = S.transform(annual, "revenue", "absolute")
    if sum(v is not None for v in rev) < 2:
        return None
    bars = go.Figure(
        go.Bar(
            x=labels,
            y=[v / 1000 if v is not None else None for v in rev],
            marker={"color": SERIES[0]},
            hovertemplate="%{x}: $%{y:,.1f}B<extra>Revenue</extra>",
        )
    )
    style(bars, "Revenue ($ billions)", height=240, barcornerradius=4)
    bars.update_yaxes(tickprefix="$", ticksuffix="B")
    bars.update_xaxes(type="category")
    lines = go.Figure()
    for slot, key in ((1, "gross_margin"), (2, "operating_margin"), (4, "net_margin")):
        _, vals = S.transform(annual, key, "absolute")
        if any(v is not None for v in vals):
            name = S.ROWS[key].label
            lines.add_scatter(
                x=labels,
                y=vals,
                name=name,
                mode="lines+markers",
                line={"color": SERIES[slot], "width": 2},
                marker={"size": 8, "color": SERIES[slot]},
                hovertemplate="%{y:.1%}<extra>" + name + "</extra>",
            )
    style(lines, "Margins", height=240, hovermode="x unified")
    lines.update_yaxes(tickformat=".0%")
    lines.update_xaxes(type="category")
    return html.Div(
        [
            dcc.Graph(figure=bars, config=GRAPH_CONFIG, className="erw-chart"),
            dcc.Graph(figure=lines, config=GRAPH_CONFIG, className="erw-chart") if lines.data else None,
        ],
        className="erw-chart-row mb-3",
    )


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
    known = {r.key for st in statements.values() for r in st.rows} | set(S.ROWS)
    items = [k for k in items if k in known][:MAX_SERIES]

    def rd(k: str) -> S.RowDef:
        return rowdef(statements, k)

    if mode == "absolute" and items:
        base_unit = unit_of(items[0], statements)
        dropped = [k for k in items if unit_of(k, statements) != base_unit]
        if dropped:
            notes.append(
                "One axis per chart: "
                + ", ".join(rd(k).label for k in dropped)
                + f" use a different unit than {base_unit}; pick them on their own."
            )
        items = [k for k in items if unit_of(k, statements) == base_unit]
        y_title = base_unit
    else:
        if mode in ("pct_revenue", "pct_assets", "indexed", "yoy", "pop"):
            ratios = [k for k in items if rd(k).style == "ratio"]
            if ratios and mode != "change":
                notes.append(
                    ", ".join(rd(k).label for k in ratios) + " are already ratios; shown as reported."
                )
        y_title = MODE_UNITS.get(mode, unit_of(items[0], statements) if items else "")
        if mode == "change":
            y_title = f"Change vs prior period ({unit_of(items[0], statements) if items else '$ millions'})"
    fig = go.Figure()
    log = "log" in options and mode in ("absolute", "indexed")
    for key in items:
        if rd(key).style == "ratio" and mode not in ("absolute", "change"):
            labels, vals = S.transform(statements, key, "absolute", basis)
            vals = [v * 100 if v is not None else None for v in vals]
        else:
            labels, vals = S.transform(statements, key, mode, basis)
            if rd(key).style == "ratio":
                vals = [v * 100 if v is not None else None for v in vals]
        if log and any(v is not None and v <= 0 for v in vals):
            notes.append(f"{rd(key).label} has zero or negative values; log scale skipped.")
            log = False
        color = color_of(key, items)
        text = [_short(v, mode, rd(key).style) for v in vals] if "values" in options else None
        name = rd(key).label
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


def _short(v: float | None, mode: str, style: str) -> str:
    if v is None:
        return ""
    if mode in ("yoy", "pop", "pct_revenue", "pct_assets") or style == "ratio":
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
        d = rowdef(statements, key)
        r = S.Row(d.key, d.label, d.style, d.sign)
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
                options=[{"label": "Show facts awaiting review and rejected", "value": "yes"}],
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
    status_legend = html.Div(
        [
            html.Span("Cell shading:", className="erw-muted"),
            html.Span("approved", className="erw-legend-chip erw-fact-approved"),
            html.Span("awaiting review", className="erw-legend-chip erw-fact-proposed"),
            html.Span("rejected", className="erw-legend-chip erw-fact-rejected"),
            html.Span("derived", className="erw-legend-chip erw-derived"),
        ],
        className="erw-status-legend",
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
        [
            share_basis_notice.layout(STAGE),
            html.Div(id=f"{P}-summarybar", className="mb-3"),
            html.Div(id=f"{P}-snapshot"),
            controls,
            tabs,
            status_legend,
            legend,
            line_editor(),
            import_card(),
            html.Div(id=f"{P}-flags"),
            html.Div(id=f"{P}-extras", className="mt-3"),
            trend,
            trace_panel.layout(STAGE),
        ],
        className="erw-fin",
    )


def import_card() -> html.Div:
    """Bring in figures the filings don't have: segment revenue, KPIs, adjusted lines (e.g. a Bloomberg
    FA export). Every line becomes a proposal in the agent panel."""
    return html.Div(
        [
            html.Div(
                [html.I(className="bi bi-file-earmark-spreadsheet"), "Import financials"],
                className="erw-card-title",
            ),
            dcc.Upload(
                id=f"{P}-import",
                children=html.Div(
                    [
                        html.I(className="bi bi-file-earmark-arrow-up"),
                        html.Span(
                            " Drop an .xlsx or .csv export (Bloomberg, FactSet, CapIQ or your own) or a "
                            "research PDF (broker report, call transcript), or click to choose"
                        ),
                    ]
                ),
                accept=".xlsx,.xlsm,.csv,.pdf",
                className="erw-drop",
            ),
            dbc.Button(
                [html.I(className="bi bi-journal-text me-1"), "Use the run's research documents"],
                id=f"{P}-import-docs",
                size="sm",
                color="secondary",
                outline=True,
                className="mt-2",
            ),
            html.Div(id=f"{P}-import-msg", className="erw-hint mt-2"),
            html.Small(
                'Spreadsheets: one table per sheet, periods across the top (FY 2024, Q1 2025, dates or a "12 '
                'Months Ending" row), line items down the first column; a Bloomberg model sheet is read '
                "section by section with its segment breakdowns. PDFs: the reported (actual) figures in the "
                "report's tables and the KPIs stated on a call; estimates go to the Street consensus "
                "instead, and the PDF is kept with the run's research documents. Everything is reconciled "
                "with the filings first: figures that agree are skipped, figures that differ are proposed "
                "with the filed value kept, and lines the filing already has are filled rather than copied. "
                "Nothing changes until you accept the proposals.",
                className="erw-hint d-block mt-1",
            ),
        ],
        className="erw-card mt-3",
    )


# ------------------------------------------------------------------ line editor
LE = f"{P}-le"
ACTIONS = {
    "rename": "Rename",
    "move": "Move",
    "hide": "Hide",
    "show": "Show",
    "adjust": "Adjust value",
    "add": "Add line",
}
# which fields each action uses
FIELDS = {
    "rename": {"line", "text"},
    "move": {"line", "statement", "parent"},
    "hide": {"line"},
    "show": {"line"},
    "adjust": {"line", "period", "value", "reason"},
    "add": {"text", "statement", "parent"},
}
FIELD_IDS = ("line", "text", "statement", "parent", "period", "value", "reason")


def _field(name: str, label: str, control: Any) -> html.Div:
    return html.Div(
        [html.Span(label, className="erw-label"), control], id=f"{LE}-w-{name}", className="erw-le-field"
    )


def line_editor() -> html.Div:
    """Rename, move, hide or add statement lines and adjust a value with a reason; every edit is listed
    with an Undo, and the filing's figures stay on record."""
    statements = [{"label": v, "value": k} for k, v in line_edits.STATEMENT_NAMES.items()]
    return html.Div(
        [
            html.Div([html.I(className="bi bi-pencil-square"), "Edit lines"], className="erw-card-title"),
            dbc.RadioItems(
                id=f"{LE}-action",
                options=[{"label": v, "value": k} for k, v in ACTIONS.items()],
                value="rename",
                inline=True,
                className="erw-segmented mb-2",
                inputClassName="btn-check",
                labelClassName="btn btn-outline-secondary btn-sm",
                labelCheckedClassName="active",
            ),
            html.Div(
                [
                    _field("line", "Line", dcc.Dropdown(id=f"{LE}-line", placeholder="Pick a line")),
                    _field("text", "Name", dbc.Input(id=f"{LE}-text", size="sm", placeholder="Line name")),
                    _field(
                        "statement",
                        "Statement",
                        dbc.Select(id=f"{LE}-statement", size="sm", options=statements, value="income"),
                    ),
                    _field(
                        "parent",
                        "Under (optional)",
                        dcc.Dropdown(id=f"{LE}-parent", placeholder="Top level"),
                    ),
                    _field("period", "Period", dbc.Select(id=f"{LE}-period", size="sm")),
                    _field(
                        "value",
                        "New value ($m; % for ratios)",
                        dbc.Input(id=f"{LE}-value", type="number", size="sm"),
                    ),
                    _field(
                        "reason",
                        "Reason (kept with the figure)",
                        dbc.Input(id=f"{LE}-reason", size="sm", placeholder="e.g. exclude one-off licence"),
                    ),
                    dbc.Button(
                        "Apply", id=f"{LE}-apply", size="sm", color="primary", className="erw-le-apply"
                    ),
                ],
                className="erw-le-grid",
                style={
                    "display": "grid",
                    "gridTemplateColumns": "repeat(auto-fill, minmax(190px, 1fr))",
                    "gap": "0.5rem",
                    "alignItems": "end",
                },
            ),
            html.Div(id=f"{LE}-msg", className="erw-hint mt-2"),
            html.Div(id=f"{LE}-list", className="mt-2"),
            html.Small(
                "Edits change this draft only and are listed below with an Undo. Values you adjust keep the "
                "filed figure as the reported value; approval needs a reason for each. Renames and moves "
                "sit on top of the company's own layout from its filing.",
                className="erw-hint d-block mt-1",
            ),
        ],
        className="erw-card mt-3",
    )


def _with_parent_labels(rows: list[S.Row]) -> list[tuple[S.Row, str]]:
    """Each row with the label of the line it sits under when its own label is used more than once on
    the statement ("Digital Media" under revenue, cost and gross profit by segment), else ""."""
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.label] = counts.get(r.label, 0) + 1
    out: list[tuple[S.Row, str]] = []
    above: list[S.Row] = []  # the nearest row at each smaller depth
    for r in rows:
        while above and above[-1].depth >= r.depth:
            above.pop()
        out.append((r, above[-1].label.rstrip(" :") if counts[r.label] > 1 and above else ""))
        above.append(r)
    return out


def editor_options(
    data: dict[str, Any], statement: str | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """(line options, parent options for ``statement``, period options) for the editor (pure; tested)."""
    facts, lines = data.get("facts") or [], data.get("lines") or []
    annual = S.build(facts, "annual", include_proposed=True, lines=lines)
    quarterly = S.build(facts, "quarterly", include_proposed=True, lines=lines)
    line_opts: list[dict[str, Any]] = []
    listed: set[str] = set()
    # a line with quarter figures only (a KPI from an earnings call) is in the quarterly statements only
    for sts in (annual, quarterly):
        for key, st in sts.items():
            for r, under in _with_parent_labels(st.rows):
                if (r.style in ("ratio",) and not r.custom) or r.key in listed:
                    continue  # derived ratios are not edited
                listed.add(r.key)
                shown = f"{r.label} ({under})" if under else r.label
                line_opts.append(
                    {"label": f"{shown} \u00b7 {line_edits.STATEMENT_NAMES[key]}", "value": r.key}
                )
    lay = S.layout(facts, lines, include_proposed=True)
    for key in sorted(lay.hidden):
        d = lay.defs.get(key)
        line_opts.append({"label": f"{d.label if d else key} (hidden)", "value": key})
    empty = S.Statement("", "", [], [])
    parents: list[dict[str, Any]] = []
    for sts in (annual, quarterly):
        for r in sts.get(statement or "income", empty).rows:
            if r.style != "ratio" and r.key not in {p["value"] for p in parents}:
                parents.append({"label": ("\u2003" * r.depth) + r.label, "value": r.key})
    cols = [c.label for c in next(iter(annual.values())).columns if c.kind != "LTM"] if annual else []
    cols += [c.label for c in next(iter(quarterly.values())).columns] if quarterly else []
    periods = [{"label": c, "value": c} for c in reversed(cols)]
    return line_opts, parents, periods


def edits_list(data: dict[str, Any]) -> Any:
    listed = line_edits.edits(data)
    if not listed:
        return None
    return html.Div(
        [
            html.Div("Your edits", className="erw-label"),
            html.Ul(
                [
                    html.Li(
                        [
                            html.Span(e["text"]),
                            html.Span(f" \u00b7 {e['by']} {e['at']}", className="erw-muted"),
                            dbc.Button(
                                "Undo",
                                id={"type": f"{LE}-undo", "kind": e["kind"], "index": e["index"]},
                                size="sm",
                                color="link",
                                className="ms-2 p-0 align-baseline",
                            ),
                        ]
                    )
                    for e in listed
                ],
                className="mb-0",
            ),
        ]
    )


def apply_edit(
    data: dict[str, Any],
    action: str,
    line: str | None,
    text: str | None,
    statement: str | None,
    parent: str | None,
    period: str | None,
    value: float | None,
    reason: str | None,
    analyst: str = "analyst",
) -> tuple[dict[str, Any], str]:
    """The payload after one editor action, and what to tell the analyst (pure; tested)."""
    E = line_edits
    if action == "rename":
        return E.rename(data, line or "", text or "", analyst), f"Renamed to \u201c{text}\u201d."
    if action == "move":
        return E.move(data, line or "", statement or "", parent or "", analyst), "Moved."
    if action in ("hide", "show"):
        return E.hide(
            data, line or "", action == "hide", analyst
        ), "Hidden." if action == "hide" else "Shown."
    if action == "adjust":
        out = E.adjust(data, line or "", period or "", value, reason or "", analyst)
        old = out["facts"][-1].get("reported_value")
        was = f" (was {old:,.2f})" if isinstance(old, (int, float)) else ""
        return out, f"{period} set to {value:,.2f}{was}."
    if action == "add":
        out, line_id = E.add_line(data, text or "", statement or "", parent or "", analyst=analyst)
        return out, f"Added \u201c{text}\u201d. Use Adjust value to give it figures ({line_id})."
    raise E.EditError("Pick what to do.")


def import_upload(
    contents: str,
    filename: str,
    facts: list[dict[str, Any]],
    lines: list[dict[str, Any]] | None = None,
    run_id: str | None = None,
) -> tuple[list[Any], list[str]]:
    """Decode an upload and turn it into proposals (pure apart from parsing and, for a PDF with a run,
    keeping it with the run's research documents; tested)."""
    from erw.ingest import pdf_history
    from erw.ingest.user_import import read_file

    data = base64.b64decode(contents.split(",", 1)[1])
    pdf = filename.lower().endswith(".pdf") or data[:5] == b"%PDF-"
    if pdf and run_id:
        from erw.services.research_docs import add_document

        tables = pdf_history.from_documents([add_document(run_id, filename, data, stage=3)])
    else:
        tables = read_file(data, filename)
        if run_id:  # listed with the run's documents too, so every stage sees it was added
            try:
                from erw.services.research_docs import add_document

                add_document(run_id, filename, data, stage=3)
            except Exception:  # noqa: BLE001 - the import itself does not depend on the store
                pass
    if not tables:
        if pdf:
            return [], [
                f"No reported figures found in {filename}: only actual (A / reported) columns and KPIs "
                "stated on a call are used for history; its estimates are in the Street consensus."
            ]
        return [], [
            f"No table found in {filename}: put periods (FY 2024, Q1 2025 or dates) across one header row "
            "and line items down the first column."
        ]
    return import_tables(tables, filename, facts, lines)


def import_documents(
    run_id: str, facts: list[dict[str, Any]], lines: list[dict[str, Any]] | None = None
) -> tuple[list[Any], list[str]]:
    """Proposals from the reported figures in the run's stored research documents."""
    from erw.ingest import pdf_history
    from erw.services.doc_flow import sheet_tables
    from erw.services.research_docs import documents, used

    records = [r for r in documents(run_id, with_text=False) if used(r)]
    tables = pdf_history.from_documents([r for r in records if not r.get("sheets")])
    for rec in records:  # spreadsheets uploaded at any stage (broker models, your own exports)
        tables += sheet_tables(rec)
    if not tables:
        return [], [
            f"{len(records)} research document(s) on this run; none has reported (actual) figures to use."
        ]
    return import_tables(tables, f"{len(tables)} research document(s)", facts, lines)


def import_tables(
    tables: list[Any], filename: str, facts: list[dict[str, Any]], lines: list[dict[str, Any]] | None = None
) -> tuple[list[Any], list[str]]:
    from erw.ingest.user_import import import_proposals

    props, notes = import_proposals(tables, facts, filename, current_lines=lines)
    lines = sum(len(t.lines) for t in tables)
    head = (
        f"{filename}: {len(tables)} table(s), {lines} line(s) read; "
        f"{len(props)} proposal(s) added for review in the agent panel."
    )
    return props, [head, *notes]


# ------------------------------------------------------------------ callbacks
def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    payload = pid("payload", STAGE)
    trace_panel.register_callbacks(app, STAGE, payload, pid("inherited", STAGE))
    share_basis_notice.register_callbacks(app, STAGE, payload, pid("inherited", STAGE))

    @app.callback(
        Output(f"{P}-summarybar", "children"),
        Output(f"{P}-snapshot", "children"),
        Output(f"{P}-flags", "children"),
        Output(f"{P}-extras", "children"),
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
        lines = data.get("lines") or []
        include = bool(proposed)
        sts = S.build(facts, basis or "annual", include_proposed=include, lines=lines)
        approved_annual = S.build(facts, "annual", lines=lines)  # tiles and snapshot: approved facts only
        options = item_options(S.build(facts, "annual", include_proposed=True, lines=lines))
        return (
            summary_tiles(data, approved_annual, S.build(facts, "quarterly", lines=lines)),
            snapshot_charts(approved_annual),
            [share_basis_section(data), flags_section(data)],
            extras_section(data),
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
        data = parse(payload_text)
        sts = S.build(
            data.get("facts") or [],
            basis or "annual",
            include_proposed=bool(proposed),
            lines=data.get("lines") or [],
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

    @app.callback(
        Output(f"{P}-import-msg", "children"),
        Output(payload, "value", allow_duplicate=True),
        Output(pid("proposals", STAGE), "children", allow_duplicate=True),
        Output(pid("gate", STAGE), "children", allow_duplicate=True),
        Output(pid("sent", STAGE), "data", allow_duplicate=True),  # the list's signature: cleared
        Input(f"{P}-import", "contents"),
        Input(f"{P}-import-docs", "n_clicks"),
        State(f"{P}-import", "filename"),
        State("research-run", "value"),
        State(payload, "value"),
        State(pid("agent-open", STAGE), "data"),
        prevent_initial_call=True,
    )
    def _import(contents, docs_clicks, filename, run_id, payload_text, panel_open):  # type: ignore[no-untyped-def]
        from app.services import workflow
        from erw.services import WorkflowError

        from_docs = ctx.triggered_id == f"{P}-import-docs"
        if (from_docs and not docs_clicks) or (not from_docs and not contents):
            return no_update, no_update, no_update, no_update, no_update
        if not run_id:
            return "Start or select a run first.", no_update, no_update, no_update, no_update
        data = parse(payload_text)
        facts, lines = data.get("facts") or [], data.get("lines") or []
        try:
            if from_docs:
                props, notes = import_documents(run_id, facts, lines)
            else:
                props, notes = import_upload(contents, filename or "import.xlsx", facts, lines, run_id)
        except Exception as exc:  # noqa: BLE001 - a bad file is shown to the analyst
            return f"Could not read {filename}: {exc}", no_update, no_update, no_update, no_update
        msg = html.Div([html.Div(n) for n in notes])
        if not props:
            return msg, no_update, no_update, no_update, no_update
        wf = workflow()
        try:
            wf.update_draft(run_id, STAGE, data)  # keeps unsaved edits, opens a draft if needed
            wf.add_proposals(run_id, STAGE, props)
        except WorkflowError as exc:
            return f"Could not add the proposals: {exc}", no_update, no_update, no_update, no_update
        cur = wf.current(run_id, STAGE)
        new_payload = cur.payload if cur else data
        return (
            msg,
            json.dumps(new_payload, indent=2, default=str),
            proposals_view(cur, panel_open),
            gate_view(STAGE, cur, new_payload),
            None,
        )

    @app.callback(
        *[Output(f"{LE}-w-{f}", "style") for f in FIELD_IDS],
        Input(f"{LE}-action", "value"),
    )
    def _editor_fields(action):  # type: ignore[no-untyped-def]
        used = FIELDS.get(action or "rename", set())
        return [None if f in used else {"display": "none"} for f in FIELD_IDS]

    @app.callback(
        Output(f"{LE}-line", "options"),
        Output(f"{LE}-parent", "options"),
        Output(f"{LE}-period", "options"),
        Output(f"{LE}-list", "children"),
        Input(payload, "value"),
        Input(f"{LE}-statement", "value"),
    )
    def _editor_options(payload_text, statement):  # type: ignore[no-untyped-def]
        data = parse(payload_text)
        lines, parents, periods = editor_options(data, statement)
        return lines, parents, periods, edits_list(data)

    @app.callback(
        Output(f"{LE}-msg", "children"),
        Output(payload, "value", allow_duplicate=True),
        Output(pid("gate", STAGE), "children", allow_duplicate=True),
        Input(f"{LE}-apply", "n_clicks"),
        Input({"type": f"{LE}-undo", "kind": ALL, "index": ALL}, "n_clicks"),
        State(f"{LE}-action", "value"),
        State(f"{LE}-line", "value"),
        State(f"{LE}-text", "value"),
        State(f"{LE}-statement", "value"),
        State(f"{LE}-parent", "value"),
        State(f"{LE}-period", "value"),
        State(f"{LE}-value", "value"),
        State(f"{LE}-reason", "value"),
        State("research-run", "value"),
        State(payload, "value"),
        prevent_initial_call=True,
    )
    def _editor_apply(
        _n, _undo, action, line, text, statement, parent, period, value, reason, run_id, payload_text
    ):  # type: ignore[no-untyped-def]  # noqa: E501
        from app.services import workflow
        from erw.services import WorkflowError

        if not ctx.triggered or not ctx.triggered[0].get("value"):
            return no_update, no_update, no_update  # buttons being drawn, not a click
        if not run_id:
            return "Start or select a run first.", no_update, no_update
        data = parse(payload_text)
        wf = workflow()
        trig = ctx.triggered_id
        try:
            if isinstance(trig, dict):
                new = line_edits.remove_edit(data, trig["kind"], int(trig["index"]))
                msg = "Undone."
            else:
                new, msg = apply_edit(
                    data, action, line, text, statement, parent, period, value, reason, wf.analyst
                )
            wf.update_draft(run_id, STAGE, new)
        except (line_edits.EditError, WorkflowError) as exc:
            return html.Span(str(exc), className="text-danger"), no_update, no_update
        cur = wf.current(run_id, STAGE)
        saved = cur.payload if cur else new
        return msg, json.dumps(saved, indent=2, default=str), gate_view(STAGE, cur, saved)
