"""Broker targets tab: each uploaded sell-side report's price target, reverse-engineered.

Pick a company; every broker report stored for it (in a research run, or uploaded here with no run) is
listed side by side, and one report at a time is shown as a one-page summary:

1. what the report states (target, rating, method), each with its page and quote;
2. the analyst's arithmetic rebuilt from the report's own figures and checked against the printed target;
3. what the target needs the business to deliver, in the value drivers and forecast period of
   *Expectations Investing*, beside the same reading of today's share price, the filed history and, where a
   research run exists, the user's own model;
4. flags (observations with their evidence; no buy or sell call);
5. what could not be read, with a box to type it (marked as the user's).

All the work is in :mod:`erw.services.target_decoder`; the workbook in :mod:`erw.export.target_xlsx`.
Reports are opened from here, from any stage's document list ("Decode target") and from Stage 5.
"""

from __future__ import annotations

import base64
import time
from typing import Any

import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

from erw.engine import expectations as ex
from erw.services import target_decoder as td
from erw.services.target_decoder.labels import IMPLIED, ORIGIN_LABEL, ORIGIN_SHORT, STATED, YOURS, show

P = "tgt"
TAB_ID = "targets"
_CO_TTL = 900.0  # seconds a company's filings, rates and price are kept between clicks
_CO: dict[tuple[str, str], tuple[float, td.CompanyData]] = {}
STATUS_LABEL = {"decoded": "Decoded", "partial": "Partly decoded", "not_decoded": "Not decoded"}
STATUS_CLASS = {"decoded": "bg-success", "partial": "bg-warning text-dark", "not_decoded": "bg-secondary"}
PERIOD_WORDS = {
    ex.BELOW_NO_GROWTH: "below the value with no growth",
    ex.BEYOND_MAX: "not reached in 30 years",
    ex.NO_SOLUTION: "no period reproduces it",
    ex.NOT_COMPUTABLE: "not computable",
}


def open_button(run_id: str, doc_id: str, label: str = "Decode target", cls: str = "") -> html.Button:
    """A button, usable on any page, that opens this tab on one report."""
    return html.Button(
        label,
        id={"type": f"{P}-open", "run": run_id, "doc": doc_id},
        n_clicks=0,
        className=cls or "btn btn-link btn-sm py-0",
        title="Reverse-engineer this report's price target (Broker targets tab)",
    )


def layout() -> html.Div:
    return html.Div(
        [
            dcc.Store(id=f"{P}-selected", data=None),
            dcc.Store(id=f"{P}-tick", data=0),
            dcc.Download(id=f"{P}-download"),
            html.Div(
                [
                    html.H1("Broker targets", className="erw-page-title"),
                    html.P(
                        "Each broker report's price target taken apart: the arithmetic that produced it, "
                        "and what the company must deliver to justify it. Flags, not a recommendation.",
                        className="erw-page-sub",
                    ),
                ],
                className="erw-page-head",
            ),
            html.Div(
                [
                    html.Div(
                        [html.I(className="bi bi-file-earmark-text"), "Reports"], className="erw-card-title"
                    ),
                    dbc.Row(
                        [
                            dbc.Col(
                                [
                                    html.Label("Company", className="erw-label", htmlFor=f"{P}-ticker"),
                                    dcc.Dropdown(
                                        id=f"{P}-ticker",
                                        options=_ticker_options(),
                                        placeholder="Choose a company with broker reports",
                                        clearable=False,
                                    ),
                                ],
                                md=5,
                            ),
                            dbc.Col(
                                [
                                    html.Label(
                                        "Add a report without a research run",
                                        className="erw-label",
                                        htmlFor=f"{P}-up-ticker",
                                    ),
                                    html.Div(
                                        [
                                            dbc.Input(
                                                id=f"{P}-up-ticker",
                                                placeholder="Ticker",
                                                maxLength=8,
                                                style={"maxWidth": "110px"},
                                            ),
                                            dcc.Upload(
                                                html.Span(
                                                    [
                                                        html.I(className="bi bi-upload me-1"),
                                                        "Choose a report (PDF)",
                                                    ]
                                                ),
                                                id=f"{P}-upload",
                                                multiple=True,
                                                className="btn btn-outline-secondary btn-sm",
                                            ),
                                        ],
                                        className="d-flex gap-2 align-items-center",
                                    ),
                                ],
                                md=7,
                            ),
                        ],
                        className="g-3",
                    ),
                    dcc.Loading(html.Div(id=f"{P}-up-msg", className="erw-hint mt-2"), type="dot"),
                ],
                className="erw-card",
            ),
            dcc.Loading(html.Div(id=f"{P}-body", children=_empty()), type="default"),
        ]
    )


# ------------------------------------------------------------------------------------------ data
def _ticker_options() -> list[dict[str, str]]:
    try:
        reps = td.reports()
    except Exception:  # noqa: BLE001 - an unreadable store shows as no reports
        return []
    out = []
    for ticker, rows in reps.items():
        name = next((r["company"] for r in rows if r["company"]), "")
        n = len(rows)
        out.append(
            {
                "label": f"{ticker}  {name}  ({n} report{'s' if n != 1 else ''})".replace("    ", "  "),
                "value": ticker,
            }
        )
    return out


def _company(ticker: str, run_id: str) -> td.CompanyData:
    """The company side, kept for a few minutes so opening the next report does not read SEC again."""
    from app.services import session_factory

    key = (ticker, run_id)
    now = time.monotonic()
    hit = _CO.get(key)
    if hit and now - hit[0] < _CO_TTL:
        return hit[1]
    co = td.load(ticker, run_id, td.Fetchers(session_factory=session_factory()))
    for k in [k for k, (t, _c) in _CO.items() if now - t >= _CO_TTL]:
        _CO.pop(k, None)
    while len(_CO) >= 4:
        _CO.pop(next(iter(_CO)))
    _CO[key] = (now, co)
    return co


def _run_of(rows: list[dict[str, Any]]) -> str:
    """The research run whose approved work the company side uses: the one of the newest report in a run
    that still exists."""
    try:
        from app.services import runs

        for r in rows:
            if r["has_run"]:
                try:
                    runs().get(r["run_id"])
                    return str(r["run_id"])
                except Exception:  # noqa: BLE001 - a deleted run: its documents remain, its work does not
                    continue
    except Exception:  # noqa: BLE001
        pass
    return ""


def decodes(ticker: str) -> tuple[list[dict[str, Any]], td.CompanyData | None, str]:
    """(every report on the ticker decoded, the company side, the run used)."""
    rows = td.reports().get(ticker) or []
    if not rows:
        return [], None, ""
    run_id = _run_of(rows)
    co = _company(ticker, run_id)
    out = []
    for r in rows:
        doc = td.document(r["run_id"], r["doc_id"])
        if doc is None:
            continue
        out.append(td.decode(doc, co, td.load_overrides(r["run_id"], r["doc_id"])))
    return out, co, run_id


# ------------------------------------------------------------------------------------------ pieces
def _empty(text: str = "") -> html.Div:
    return html.Div(
        html.Div(
            [
                html.I(className="bi bi-bullseye"),
                html.H5("No report chosen"),
                html.Div(
                    text
                    or "Choose a company above, or add a broker report. Reports uploaded in a research run "
                    "are listed here too."
                ),
            ],
            className="erw-empty",
        ),
        className="erw-card",
    )


def _badge(origin: str) -> html.Span:
    cls = {
        STATED: "bg-primary",
        IMPLIED: "bg-warning text-dark",
        YOURS: "bg-info text-dark",
    }.get(origin, "bg-light text-dark border")
    return html.Span(
        ORIGIN_SHORT.get(origin, origin), className=f"badge {cls}", title=ORIGIN_LABEL.get(origin, origin)
    )


def _valued(f: dict[str, Any], unit: str) -> list[Any]:
    """A value with its origin badge; a figure that was not read carries no badge (it has no origin)."""
    if f.get("value") is None:
        return [html.Span("not read", className="text-danger")]
    return [show(f["value"], unit), " ", _badge(f["origin"])]


def _where(f: dict[str, Any]) -> list[Any]:
    out: list[Any] = []
    if f.get("page"):
        out.append(html.Span(f"p. {f['page']} ", className="erw-muted"))
    if f.get("quote"):
        out.append(html.Span(f"“{f['quote']}”", className="fst-italic"))
    if f.get("source"):
        out.append(html.Span((" · " if out else "") + str(f["source"]), className="erw-muted"))
    return out


def _fig_table(figs: list[dict[str, Any]], head: str = "Figure") -> dbc.Table:
    return dbc.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th(head),
                        html.Th("Value", className="erw-num"),
                        html.Th(""),
                        html.Th("Where it came from"),
                    ]
                )
            ),
            html.Tbody(
                [
                    html.Tr(
                        [
                            html.Td(f["label"]),
                            html.Td(show(f["value"], f["unit"]), className="erw-num"),
                            html.Td(_badge(f["origin"]) if f.get("value") is not None else ""),
                            html.Td(_where(f), className="small"),
                        ]
                    )
                    for f in figs
                ]
            ),
        ],
        size="sm",
        className="erw-table align-middle",
    )


def _section(title: str, icon: str, children: list[Any], hint: str = "") -> html.Div:
    return html.Div(
        [
            html.Div([html.I(className=f"bi {icon}"), title], className="erw-card-title"),
            html.P(hint, className="erw-hint") if hint else None,
            *children,
        ],
        className="erw-card",
    )


def _stat(label: str, value: str, sub: str = "") -> html.Div:
    return html.Div(
        [
            html.Div(label, className="erw-stat-sub"),
            html.Div(value, className="erw-stat-value"),
            html.Div(sub, className="erw-stat-sub"),
        ],
        className="erw-stat",
    )


def _period(side: dict[str, Any] | None) -> str:
    if not side:
        return "–"
    p = side.get("period") or {}
    if p.get("years") is not None:
        return f"{p['years']:.1f} years"
    return PERIOD_WORDS.get(str(p.get("status")), "–")


def _solved(side: dict[str, Any] | None, key: str) -> str:
    if not side:
        return "–"
    s = side.get(key) or {}
    return f"{s['value']:.1%}" if s.get("value") is not None else "no rate in range gives it"


def _pct(v: Any) -> str:
    return f"{v:.1%}" if isinstance(v, (int, float)) else "–"


# ------------------------------------------------------------------------------------------ the summary
def side_table(rows: list[dict[str, Any]], selected: str) -> dbc.Table:
    fixed = next((r["fixed_years"] for r in rows if r.get("fixed_years")), 10)
    body = []
    for r in rows:
        est = r.get("implied_estimate")
        rebuilt = (
            f"${r['rebuilt']:,.2f} ({r['diff_pct']:+.1%})"
            if r["rebuilt"] is not None and r["diff_pct"] is not None
            else (
                f"needs {r['implied_multiple']:.1f}x"
                if r.get("implied_multiple") is not None
                else (f"needs {show(est['value'], est['unit'])}" if est else "not rebuilt")
            )
        )
        pt = r["period_target"]
        pp = r["period_price"]
        body.append(
            html.Tr(
                [
                    html.Td(html.Strong(r["broker"])),
                    html.Td(r["report_date"] or "–"),
                    html.Td(r["rating"] or "–"),
                    html.Td(f"${r['target']:,.2f}" if r["target"] else "not read", className="erw-num"),
                    html.Td(_pct(r["upside"]), className="erw-num"),
                    html.Td(r["method"]),
                    html.Td(rebuilt, className="erw-num"),
                    html.Td(
                        f"{pt:.1f}"
                        if pt is not None
                        else PERIOD_WORDS.get(str(r["period_target_status"]), "–"),
                        className="erw-num",
                    ),
                    html.Td(
                        f"{pp:.1f}"
                        if pp is not None
                        else PERIOD_WORDS.get(str(r["period_price_status"]), "–"),
                        className="erw-num",
                    ),
                    html.Td(_pct(r["growth_target"]), className="erw-num"),
                    html.Td(
                        html.Span(STATUS_LABEL[r["status"]], className=f"badge {STATUS_CLASS[r['status']]}")
                    ),
                    html.Td(
                        html.Button(
                            "Shown" if r["doc_id"] == selected else "Open",
                            id={"type": f"{P}-pick", "run": r["run_id"], "doc": r["doc_id"]},
                            n_clicks=0,
                            disabled=r["doc_id"] == selected,
                            className="btn btn-sm btn-outline-primary py-0",
                        )
                    ),
                ],
                className="table-active" if r["doc_id"] == selected else "",
            )
        )
    return dbc.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th("Broker"),
                        html.Th("Report"),
                        html.Th("Rating"),
                        html.Th("Target", className="erw-num"),
                        html.Th("vs price", className="erw-num"),
                        html.Th("Stated method"),
                        html.Th("Rebuilt (vs printed)", className="erw-num"),
                        html.Th("Years in the target", className="erw-num"),
                        html.Th("Years in the price", className="erw-num"),
                        html.Th(f"Growth the target needs, {fixed} yrs", className="erw-num"),
                        html.Th("Status"),
                        html.Th(""),
                    ]
                )
            ),
            html.Tbody(body),
        ],
        size="sm",
        hover=True,
        responsive=True,
        className="erw-table align-middle",
    )


def _arithmetic_view(d: dict[str, Any]) -> list[Any]:
    a = d["arithmetic"]
    out: list[Any] = [html.P([html.Strong(a["kind_label"] + ". "), a["verdict"]])]
    comps = a["components"]
    if comps and comps[0]["method"] == "SOTP":
        out.append(_fig_table([c["estimate"] for c in comps], "Part (value per share)"))
    elif comps:
        rows = []
        for c in comps:
            m, e = c["multiple"], c["estimate"]
            rows.append(
                html.Tr(
                    [
                        html.Td([html.Strong(c["method"]), f" on {c['period']}" if c.get("period") else ""]),
                        html.Td(_valued(m, "x"), className="erw-num"),
                        html.Td(_valued(e, e["unit"]), className="erw-num"),
                        html.Td(
                            _pct(c["weight"]) if len(comps) > 1 or a.get("dcf") else "–", className="erw-num"
                        ),
                        html.Td(
                            f"${c['per_share']:,.2f}" if c["per_share"] is not None else "not rebuilt",
                            className="erw-num",
                        ),
                        html.Td(
                            [
                                html.Div(c.get("sum") or "", className="small"),
                                html.Div(_where(m), className="small"),
                                html.Div(
                                    [html.Span("Estimate: ", className="erw-muted"), *_where(e)],
                                    className="small",
                                )
                                if e.get("value") is not None
                                else None,
                                *[html.Div(n, className="erw-hint") for n in c.get("notes") or []],
                            ]
                        ),
                    ]
                )
            )
        out.append(
            dbc.Table(
                [
                    html.Thead(
                        html.Tr(
                            [
                                html.Th("Method"),
                                html.Th("Multiple", className="erw-num"),
                                html.Th("On the estimate", className="erw-num"),
                                html.Th("Weight", className="erw-num"),
                                html.Th("Value per share", className="erw-num"),
                                html.Th("The sum, and where each piece is printed"),
                            ]
                        )
                    ),
                    html.Tbody(rows),
                ],
                size="sm",
                responsive=True,
                className="erw-table align-middle",
            )
        )
    dcf = a.get("dcf")
    if dcf:
        out.append(html.H6("Discounted cash flow", className="mt-3"))
        out.append(_fig_table(dcf["figures"], "DCF input"))
        if dcf.get("rows"):
            out.append(
                dbc.Table(
                    [
                        html.Thead(
                            html.Tr(
                                [
                                    html.Th("Year"),
                                    html.Th("Free cash flow, $M", className="erw-num"),
                                    html.Th("Years from the report", className="erw-num"),
                                    html.Th("Present value, $M", className="erw-num"),
                                    html.Th(""),
                                ]
                            )
                        ),
                        html.Tbody(
                            [
                                html.Tr(
                                    [
                                        html.Td(r["year"]),
                                        html.Td(f"{r['fcf']:,.0f}", className="erw-num"),
                                        html.Td(f"{r['years_out']:.2f}", className="erw-num"),
                                        html.Td(f"{r['pv']:,.0f}", className="erw-num"),
                                        html.Td(
                                            [
                                                _badge(r["origin"]),
                                                html.Span(f" p. {r['page']}", className="erw-muted")
                                                if r.get("page")
                                                else "",
                                            ]
                                        ),
                                    ]
                                )
                                for r in dcf["rows"]
                            ]
                        ),
                    ],
                    size="sm",
                    className="erw-table",
                )
            )
        if dcf.get("value") is not None:
            out.append(
                html.P(
                    f"DCF value per share: ${dcf['value']:,.2f}"
                    + (f" (weight {dcf['weight']:.0%})" if comps else "")
                )
            )
        if dcf.get("implied_growth"):
            out.append(_fig_table([dcf["implied_growth"]], "What the DCF needs"))
        out += [html.P(n, className="erw-hint") for n in dcf.get("notes") or []]
    if a.get("cash_per_share"):
        out.append(_fig_table([a["cash_per_share"]], "Added to the value"))
    bal = a["balance"]
    if any(c["method"] not in td.tm.PER_SHARE_METHODS and c["method"] != "SOTP" for c in comps):
        out.append(_fig_table([bal["shares"], bal["net_cash"]], "From enterprise value to value per share"))
    if a["value"] is not None and a["target"]["value"] is not None:
        out.append(
            html.Div(
                [
                    _stat("Rebuilt from the stated method", f"${a['value']:,.2f}"),
                    _stat("Printed target", f"${a['target']['value']:,.2f}"),
                    _stat(
                        "Difference",
                        f"{a['diff_pct']:+.1%}",
                        "reproduced (within 3%: targets are rounded)"
                        if a["reproduced"]
                        else "not reproduced",
                    ),
                ],
                className="erw-stats mb-2",
            )
        )
    if a["implied"]:
        out.append(
            html.P(
                "Solved from the printed target. These are implied figures, not the analyst's:",
                className="erw-hint mb-1",
            )
        )
        out.append(_fig_table(a["implied"][:10], "What the target needs"))
    out += [html.P(n, className="erw-hint mb-1") for n in a["notes"]]
    return out


def _value_chart(e: dict[str, Any]) -> dcc.Graph | None:
    sched = e.get("schedule") or []
    if not sched or sched[0].get("per_share") is None:
        return None
    ap, at = e.get("at_price") or {}, e.get("at_target") or {}
    v0 = (ap or at).get("no_growth_per_share")
    xs = [0, *[r["year"] for r in sched]]
    ys = [v0, *[r["per_share"] for r in sched]]
    fig = go.Figure(
        go.Scatter(
            x=xs,
            y=ys,
            mode="lines",
            name="Value per share",
            line={"width": 2, "color": "#1f4e79"},
            hovertemplate="Forecast period %{x} years: $%{y:,.2f}<extra></extra>",
        )
    )
    for side, name, color in ((ap, "Share price", "#6c757d"), (at, "Target, in today's money", "#b35c00")):
        if side:
            fig.add_hline(
                y=side["per_share"],
                line={"color": color, "dash": "dash", "width": 1.5},
                annotation_text=f"{name} ${side['per_share']:,.2f}",
                annotation_position="top left",
                annotation_font={"color": color, "size": 12},
            )
            yrs = (side.get("period") or {}).get("years")
            if yrs is not None:
                fig.add_trace(
                    go.Scatter(
                        x=[yrs],
                        y=[side["per_share"]],
                        mode="markers",
                        marker={"size": 10, "color": color},
                        name=f"{name}: {yrs:.1f} years",
                        hovertemplate=f"{name}: {yrs:.1f} years<extra></extra>",
                    )
                )
    fig.update_layout(
        height=300,
        margin={"l": 50, "r": 20, "t": 20, "b": 40},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        legend={"orientation": "h", "y": -0.25},
        xaxis={"title": "Years the drivers are held before value creation stops", "gridcolor": "#e9ecef"},
        yaxis={"title": "Value per share ($)", "gridcolor": "#e9ecef", "tickprefix": "$"},
    )
    return dcc.Graph(figure=fig, config={"displayModeBar": False})


def _expectations_view(d: dict[str, Any]) -> list[Any]:
    e = d["expectations"]
    if not e.get("applies"):
        out: list[Any] = [
            dbc.Alert(e.get("reason") or "The expectations could not be worked out.", color="secondary")
        ]
        if e.get("figures"):
            out.append(_fig_table(e["figures"], "What was read"))
        return out
    ap, at = e.get("at_price"), e.get("at_target")
    fixed = e["fixed_years"]
    h = e.get("history") or {}
    model = e.get("model") or {}

    def hist(kind: str) -> str:
        lo, hi = h.get(f"{kind}_min"), h.get(f"{kind}_max")
        if not lo or not hi:
            return "–"
        return f"{lo[1]:.1%} ({lo[0]}) to {hi[1]:.1%} ({hi[0]})"

    model_growth = (
        f"{model['cagr']:.1%} a year, {model['periods'][0]} to {model['periods'][-1]}"
        if model.get("cagr") is not None
        else "–"
    )
    mm = [m for m in model.get("margin") or [] if isinstance(m, (int, float))]
    model_margin = f"{min(mm):.1%} to {max(mm):.1%}" if mm else "–"
    head = [html.Th(""), html.Th("Today's share price"), html.Th("The broker's target")]
    head += [html.Th("The company's filed history")]
    if model:
        head.append(html.Th("Your model (Stage 4)"))

    def row(label: str, a: str, b: str, c: str, m: str, hint: str = "") -> html.Tr:
        cells = [
            html.Td([html.Div(label), html.Div(hint, className="erw-hint") if hint else None]),
            html.Td(a, className="erw-num"),
            html.Td(html.Strong(b), className="erw-num"),
            html.Td(c, className="erw-num"),
        ]
        if model:
            cells.append(html.Td(m, className="erw-num"))
        return html.Tr(cells)

    tt = e.get("target_today")
    body = [
        row(
            "Value per share read",
            f"${ap['per_share']:,.2f}" if ap else "no price read",
            f"${at['per_share']:,.2f}" if at else "no target read",
            "",
            f"${model['target']:,.2f}" if isinstance(model.get("target"), (int, float)) else "–",
            (tt or {}).get("source", ""),
        ),
        row(
            "Forecast period implied",
            _period(ap),
            _period(at),
            "",
            "",
            "Years the drivers below must hold before the company stops earning more than its cost of "
            "capital on new investment. Most US stocks sit between 5 and 15.",
        ),
        row(
            f"Sales growth needed every year for {fixed} years",
            _solved(ap, "growth"),
            _solved(at, "growth"),
            (f"{h['cagr_3']:.1%} a year over 3 years; " if h.get("cagr_3") is not None else "")
            + f"yearly {hist('growth')}",
            model_growth,
            "Margin, tax, investment and cost of capital held.",
        ),
        row(
            f"Operating margin needed every year for {fixed} years",
            _solved(ap, "margin"),
            _solved(at, "margin"),
            hist("margin"),
            model_margin,
            "Growth, tax, investment and cost of capital held. Before amortisation of acquired intangibles.",
        ),
    ]
    out = [
        html.P(
            [
                _badge(IMPLIED),
                " Everything in this section is solved from the price or the target with the drivers "
                "below. It is what the number needs, not what the analyst says.",
            ],
            className="erw-hint",
        ),
        dbc.Table(
            [html.Thead(html.Tr(head)), html.Tbody(body)],
            size="sm",
            responsive=True,
            className="erw-table align-middle",
        ),
    ]
    chart = _value_chart(e)
    if chart is not None:
        out.append(chart)
    if e.get("threshold_margin") is not None:
        out.append(
            html.P(
                f"Threshold margin: {e['threshold_margin']:.1%}. Above it, added sales add value; below it, "
                "growth destroys value however fast it is.",
                className="small",
            )
        )
    out.append(html.H6("The value drivers held, and where each came from", className="mt-3"))
    out.append(html.P(e.get("held", ""), className="erw-hint"))
    out.append(_fig_table(e["figures"], "Driver"))
    for key, label in (("sensitivity_target", "the target"), ("sensitivity_price", "today's price")):
        rows = e.get(key)
        if not rows:
            continue
        out.append(html.H6(f"Cost of capital one point either side, at {label}", className="mt-3"))
        out.append(
            dbc.Table(
                [
                    html.Thead(
                        html.Tr(
                            [
                                html.Th("Cost of capital", className="erw-num"),
                                html.Th("Forecast period implied", className="erw-num"),
                                html.Th(f"Growth needed, {fixed} years", className="erw-num"),
                            ]
                        )
                    ),
                    html.Tbody(
                        [
                            html.Tr(
                                [
                                    html.Td(
                                        f"{s['cost_of_capital']:.2%}"
                                        + (" (used)" if abs(s["step"]) < 1e-9 else ""),
                                        className="erw-num",
                                    ),
                                    html.Td(
                                        f"{s['period']:.1f} years"
                                        if s["period"] is not None
                                        else PERIOD_WORDS.get(str(s["period_status"]), "–"),
                                        className="erw-num",
                                    ),
                                    html.Td(
                                        _pct(s["growth"]) if s["growth"] is not None else "no rate in range",
                                        className="erw-num",
                                    ),
                                ]
                            )
                            for s in rows
                        ]
                    ),
                ],
                size="sm",
                className="erw-table",
                style={"maxWidth": "640px"},
            )
        )
    trig = e.get("triggers") or []
    if trig:
        out.append(html.H6("Which driver moves the value most", className="mt-3"))
        out.append(
            html.P(
                f"Each driver set to its low and high for {e.get('trigger_years')} years "
                f"({e.get('trigger_basis')}), the others held. The widest row is the one to research first.",
                className="erw-hint",
            )
        )
        out.append(
            dbc.Table(
                [
                    html.Thead(
                        html.Tr(
                            [
                                html.Th("Driver"),
                                html.Th("Low", className="erw-num"),
                                html.Th("High", className="erw-num"),
                                html.Th("Value per share, low", className="erw-num"),
                                html.Th("Value per share, high", className="erw-num"),
                                html.Th("Spread", className="erw-num"),
                            ]
                        )
                    ),
                    html.Tbody(
                        [
                            html.Tr(
                                [
                                    html.Td(t["label"]),
                                    html.Td(f"{t['low']:.1%}", className="erw-num"),
                                    html.Td(f"{t['high']:.1%}", className="erw-num"),
                                    html.Td(f"${t['low_per_share']:,.2f}", className="erw-num"),
                                    html.Td(f"${t['high_per_share']:,.2f}", className="erw-num"),
                                    html.Td(f"${abs(t['spread_per_share']):,.2f}", className="erw-num"),
                                ]
                            )
                            for t in trig
                        ]
                    ),
                ],
                size="sm",
                className="erw-table",
            )
        )
    out += [html.P(n, className="erw-hint mb-1") for n in e.get("notes") or []]
    return out


def _typed_view(d: dict[str, Any]) -> list[Any]:
    """What could not be read, and the boxes to type an input (stored for this report, marked as yours)."""
    ov = d["overrides"]
    missing = {m["key"]: m for m in d["missing"] if m.get("key")}
    keys: list[tuple[str, str, str]] = []
    for c in d["arithmetic"]["components"]:
        if c["method"] == "SOTP":
            continue
        keys.append((f"multiple.{c['method']}", f"{c['method']} multiple", "x"))
        keys.append((f"estimate.{c['method']}", c["estimate"]["label"].split(":")[0], c["estimate"]["unit"]))
    has_dcf = bool(d["arithmetic"].get("dcf"))
    keys += [
        (k, label, unit)
        for k, (label, unit) in td.OVERRIDE_KEYS.items()
        if has_dcf or not k.startswith("dcf.")
    ]
    rows = []
    for key, label, unit in keys:
        v = ov.get(key)
        shown = v * 100 if unit == "pct" and isinstance(v, (int, float)) else v
        need = missing.get(key)
        rows.append(
            dbc.Col(
                [
                    html.Label(
                        [
                            label,
                            " (%)" if unit == "pct" else "",
                            html.Span(" needed", className="text-danger") if need else "",
                        ],
                        className="erw-label",
                    ),
                    dbc.Input(
                        id={"type": f"{P}-ov", "key": key},
                        type="number",
                        value=shown,
                        size="sm",
                        placeholder="as read" if not need else "not read",
                    ),
                ],
                md=3,
                sm=6,
                className="mb-2",
            )
        )
    whys = [m["why"] for m in d["missing"] if not any(m["label"] in u for u in d["unread"])]
    not_read = list(dict.fromkeys([*d["unread"], *whys, *d["company"]["problems"]]))
    out: list[Any] = []
    if not_read:
        out.append(html.Ul([html.Li(t) for t in not_read], className="mb-3"))
    else:
        out.append(html.P("Everything the decode needs was read.", className="erw-hint"))
    out.append(
        html.Details(
            [
                html.Summary("Type an input" + (f" ({len(ov)} typed by you)" if ov else "")),
                html.P(
                    "A typed value replaces what was read, for this report only, and is marked “Yours” "
                    "wherever it is used. Empty a box to go back to what was read.",
                    className="erw-hint mt-2",
                ),
                dbc.Row(rows, className="g-2"),
                html.Button(
                    "Save and decode again",
                    id=f"{P}-ov-save",
                    n_clicks=0,
                    className="btn btn-primary btn-sm me-2",
                ),
                html.Span(id=f"{P}-ov-msg", className="erw-hint"),
            ],
            open=bool(missing) or bool(ov),
        )
    )
    return out


def summary(d: dict[str, Any]) -> html.Div:
    """The one-page summary of one decoded report."""
    doc, a, e = d["doc"], d["arithmetic"], d["expectations"]
    who = d["company"]["name"] or d["company"]["ticker"]
    target = a["target"]["value"]
    price = (e.get("price_fig") or {}).get("value")
    ap, at = e.get("at_price"), e.get("at_target")
    stats = [
        _stat("Price target", f"${target:,.2f}" if target else "not read", a.get("target_date_how") or ""),
        _stat(
            "Share price",
            f"${price:,.2f}" if price else "not read",
            f"target {target / price - 1:+.0%}" if target and price else "",
        ),
        _stat(
            "Stated method rebuilt",
            f"${a['value']:,.2f}" if a["value"] is not None else "not rebuilt",
            f"{a['diff_pct']:+.1%} against the printed target" if a["diff_pct"] is not None else "",
        ),
        _stat("Years of value creation in the target", _period(at), f"in today's price: {_period(ap)}"),
        _stat(
            f"Sales growth the target needs, {e.get('fixed_years', 10)} years",
            _solved(at, "growth"),
            f"today's price needs {_solved(ap, 'growth')}",
        ),
    ]
    flags = [
        html.Li([html.Span(f["text"]), html.Div(f["evidence"], className="erw-hint")], className="mb-1")
        for f in d["flags"]
    ]
    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        [
                            html.Div(
                                [
                                    html.H4(
                                        [
                                            f"{doc['broker']} on {who}",
                                            html.Span(
                                                STATUS_LABEL[d["status"]],
                                                className=f"badge ms-2 {STATUS_CLASS[d['status']]}",
                                                style={"fontSize": "12px", "verticalAlign": "middle"},
                                            ),
                                        ],
                                        className="mb-1",
                                    ),
                                    html.Div(
                                        " · ".join(
                                            x
                                            for x in (
                                                doc["report_date"] and f"Report dated {doc['report_date']}",
                                                doc["rating"] and f"Rating: {doc['rating']}",
                                                doc["title"],
                                                f"{doc['pages']} pages",
                                                "sector note" if doc["scope"] == "sector" else "",
                                            )
                                            if x
                                        ),
                                        className="erw-muted small",
                                    ),
                                ]
                            ),
                            html.Button(
                                [html.I(className="bi bi-file-earmark-excel me-1"), "Excel, with formulas"],
                                id=f"{P}-xlsx",
                                n_clicks=0,
                                className="btn btn-outline-secondary btn-sm ms-auto align-self-start",
                            ),
                        ],
                        className="d-flex gap-3",
                    ),
                    html.P(html.Strong(d["headline"]), className="mt-3 mb-3"),
                    html.Div(stats, className="erw-stats"),
                    html.Div(
                        [
                            _badge(STATED),
                            " printed in the report, with page and quote  ",
                            _badge("filings"),
                            " SEC filings  ",
                            _badge("market"),
                            " market data  ",
                            _badge(IMPLIED),
                            " solved here, never the analyst's view  ",
                            _badge(YOURS),
                            " typed by you",
                        ],
                        className="erw-hint mt-3",
                    ),
                ],
                className="erw-card",
            ),
            _section(
                "1. What the report states",
                "bi-quote",
                [_fig_table(d["read"])]
                + (
                    [
                        html.Details(
                            [
                                html.Summary("The sentences that set the target"),
                                html.Ul(
                                    [
                                        html.Li(
                                            [
                                                html.Span(f"p. {s['page']}: ", className="erw-muted"),
                                                s["quote"],
                                            ]
                                        )
                                        for s in d["sentences"][:6]
                                    ],
                                    className="small mt-2",
                                ),
                            ]
                        )
                    ]
                    if d["sentences"]
                    else []
                )
                + [html.P(n, className="erw-hint mb-1") for n in d["reader_notes"]],
            ),
            _section(
                "2. The analyst's arithmetic, rebuilt",
                "bi-calculator",
                _arithmetic_view(d),
                "The stated method applied to the report's own figures, then checked against the printed "
                "target.",
            ),
            _section(
                "3. What the target needs the business to deliver",
                "bi-bullseye",
                _expectations_view(d),
                "The shareholder-value arithmetic of Expectations Investing read backwards: the drivers are "
                "held and the forecast period (or the growth) is solved.",
            ),
            _section(
                "4. Flags",
                "bi-flag",
                [html.Ul(flags, className="mb-0") if flags else html.P("None.", className="erw-hint mb-0")],
                "Observations with their evidence. Not a recommendation to buy or sell.",
            ),
            _section("5. What could not be read", "bi-question-circle", _typed_view(d)),
        ]
    )


def body(ticker: str | None, selected: dict[str, Any] | None) -> Any:
    if not ticker:
        return _empty()
    try:
        ds, co, run_id = decodes(ticker)
    except Exception as exc:  # noqa: BLE001 - shown, never a blank page
        return dbc.Alert(
            f"The reports for {ticker} could not be decoded ({type(exc).__name__}: {exc}).", color="danger"
        )
    if not ds or co is None:
        return _empty(f"No broker report is stored for {ticker}.")
    sel = (selected or {}).get("doc") if (selected or {}).get("ticker") == ticker else None
    chosen = next((d for d in ds if d["doc"]["doc_id"] == sel), None)
    if chosen is None:
        chosen = next((d for d in ds if d["status"] != "not_decoded"), ds[0])
    rows = td.side_by_side(ds)
    source = (
        "Company figures: the approved work of this company's research run (Stage 3 history, Stage 5 cost "
        "of capital, balance sheet and share price)."
        if run_id
        else "Company figures: SEC filings and market data (no research run for this company)."
    )
    return html.Div(
        [
            _section(
                f"{co.name or ticker}: {len(ds)} report{'s' if len(ds) != 1 else ''}, side by side",
                "bi-layout-three-columns",
                [
                    side_table(rows, chosen["doc"]["doc_id"]),
                    html.P(source, className="erw-hint mb-1"),
                    *[dbc.Alert(p, color="warning", className="py-2 mb-1") for p in co.problems],
                    dbc.Alert(co.enterprise_reason, color="secondary", className="py-2 mb-0")
                    if not co.enterprise_ok
                    else None,
                ],
                "Years in the target: how long the report's own estimates must hold for the value to reach "
                "the target. Implied figures, solved here.",
            ),
            dcc.Store(
                id=f"{P}-shown",
                data={"ticker": ticker, "run": chosen["doc"]["run_id"], "doc": chosen["doc"]["doc_id"]},
            ),
            summary(chosen),
        ]
    )


# ------------------------------------------------------------------------------------------ uploads
def add_report(ticker: str, name: str, data: bytes) -> str:
    """Store one report uploaded here, with no research run. The company's name comes from SEC EDGAR (or
    from a report already stored for the ticker); when neither can be read the report is not stored."""
    from erw.services import research_docs as docs

    ticker = ticker.strip().upper()
    company = next((r["company"] for r in td.reports().get(ticker) or [] if r["company"]), "")
    if not company:
        try:
            from erw.ingest.sec import default_client

            m = default_client().resolve(ticker)
        except Exception as exc:  # noqa: BLE001 - reported; the report is not read against a guessed company
            return (
                f"{name}: not stored. SEC EDGAR could not be read to confirm the ticker {ticker} "
                f"({type(exc).__name__}: {exc})."
            )
        if m is None or (m.ticker or "").upper() != ticker:
            return f"{name}: not stored. SEC EDGAR lists no company under the ticker {ticker}."
        company = m.name
    try:
        rec = docs.add_document(td.store_id(ticker), name, data, company=company, ticker=ticker)
    except Exception as exc:  # noqa: BLE001 - shown to the analyst
        return f"{name}: could not read it ({exc})."
    if rec.get("duplicate"):
        return f"{name}: already stored for {ticker}."
    if rec.get("doc_type") != "broker_report":
        return (
            f"{name}: stored, but it does not read as a broker report ({docs.summary(rec)}), so it is not "
            "listed."
        )
    return f"{name}: {docs.summary(rec)}."


# ------------------------------------------------------------------------------------------ callbacks
def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    from app.registry import TABS

    @app.callback(
        Output(f"{P}-ticker", "options"),
        Input("app-tabs", "value"),
        Input(f"{P}-tick", "data"),
    )
    def _options(tab, _tick):  # type: ignore[no-untyped-def]
        if tab != TAB_ID and ctx.triggered_id == "app-tabs":
            return no_update
        return _ticker_options()

    @app.callback(
        Output(f"{P}-body", "children"),
        Input(f"{P}-ticker", "value"),
        Input(f"{P}-selected", "data"),
        Input(f"{P}-tick", "data"),
    )
    def _body(ticker, selected, _tick):  # type: ignore[no-untyped-def]
        return body(ticker, selected)

    @app.callback(
        Output(f"{P}-selected", "data"),
        Input({"type": f"{P}-pick", "run": ALL, "doc": ALL}, "n_clicks"),
        State(f"{P}-ticker", "value"),
        prevent_initial_call=True,
    )
    def _pick(clicks, ticker):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not any(clicks or []):
            return no_update
        return {"ticker": ticker, "run": trig["run"], "doc": trig["doc"]}

    # "Decode target" on another page: the document lists of every stage, and Stage 5's broker table
    @app.callback(
        Output("app-tabs", "value", allow_duplicate=True),
        *[Output(f"nav-{t.id}", "className", allow_duplicate=True) for t in TABS],
        Output(f"{P}-ticker", "value"),
        Output(f"{P}-selected", "data", allow_duplicate=True),
        Input({"type": f"{P}-open", "run": ALL, "doc": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def _open(clicks):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        keep = [no_update] * len(TABS)
        if not isinstance(trig, dict) or not any(clicks or []):
            return (no_update, *keep, no_update, no_update)
        run, doc = str(trig.get("run") or ""), str(trig.get("doc") or "")
        ticker = ""
        for tk, rows in td.reports().items():
            hit = next((r for r in rows if r["doc_id"] == doc and (not run or r["run_id"] == run)), None)
            hit = hit or next((r for r in rows if r["doc_id"] == doc), None)  # stored once, under a newer run
            if hit:
                ticker, run = tk, hit["run_id"]
                break
        if not ticker:
            return (no_update, *keep, no_update, no_update)
        nav = ["erw-nav-link active" if t.id == TAB_ID else "erw-nav-link" for t in TABS]
        return (TAB_ID, *nav, ticker, {"ticker": ticker, "run": run, "doc": doc})

    @app.callback(
        Output(f"{P}-tick", "data"),
        Output(f"{P}-ov-msg", "children"),
        Input(f"{P}-ov-save", "n_clicks"),
        State({"type": f"{P}-ov", "key": ALL}, "value"),
        State({"type": f"{P}-ov", "key": ALL}, "id"),
        State(f"{P}-shown", "data"),
        State(f"{P}-tick", "data"),
        prevent_initial_call=True,
    )
    def _save(n, values, ids, shown, tick):  # type: ignore[no-untyped-def]
        if not n or not shown:
            return no_update, no_update
        typed: dict[str, Any] = {}
        for v, i in zip(values or [], ids or [], strict=False):
            key = str(i.get("key"))
            unit = td.OVERRIDE_KEYS.get(key, ("", "number"))[1]
            if v in (None, ""):
                typed[key] = None
            else:
                try:
                    typed[key] = float(v) / 100 if unit == "pct" else float(v)
                except (TypeError, ValueError):
                    continue
        td.save_overrides(shown["run"], shown["doc"], typed)
        return (tick or 0) + 1, "Saved."

    @app.callback(
        Output(f"{P}-download", "data"),
        Input(f"{P}-xlsx", "n_clicks"),
        State(f"{P}-shown", "data"),
        prevent_initial_call=True,
    )
    def _xlsx(n, shown):  # type: ignore[no-untyped-def]
        if not n or not shown:
            return no_update
        from erw.export.target_xlsx import workbook

        ds, _co, _run = decodes(shown["ticker"])
        d = next((x for x in ds if x["doc"]["doc_id"] == shown["doc"]), None)
        if d is None:
            return no_update
        broker = "".join(ch for ch in d["doc"]["broker"] if ch.isalnum()) or "broker"
        name = f"{shown['ticker']}_{broker}_{d['doc']['report_date'] or 'undated'}_target_decoded.xlsx"
        return dcc.send_bytes(workbook(d, td.side_by_side(ds)), name)

    @app.callback(
        Output(f"{P}-up-msg", "children"),
        Output(f"{P}-tick", "data", allow_duplicate=True),
        Output(f"{P}-ticker", "value", allow_duplicate=True),
        Output(f"{P}-upload", "contents"),
        Input(f"{P}-upload", "contents"),
        State(f"{P}-upload", "filename"),
        State(f"{P}-up-ticker", "value"),
        State(f"{P}-tick", "data"),
        prevent_initial_call=True,
    )
    def _upload(contents, names, ticker, tick):  # type: ignore[no-untyped-def]
        if not contents:
            return no_update, no_update, no_update, no_update
        ticker = (ticker or "").strip().upper()
        if not ticker:
            return "Type the company's ticker first, then choose the report.", no_update, no_update, None
        lines = []
        for content, name in zip(contents, names or [], strict=False):
            try:
                data = base64.b64decode(content.split(",", 1)[1])
            except Exception as exc:  # noqa: BLE001
                lines.append(f"{name}: could not read it ({exc}).")
                continue
            lines.append(add_report(ticker, name, data))
        stored = ticker in td.reports()
        return " ".join(lines), (tick or 0) + 1, ticker if stored else no_update, None
