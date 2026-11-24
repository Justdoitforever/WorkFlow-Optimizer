"""The "Street" chips: the consensus for one adjustable input, beside its slider, with a click-to-open popover
(same behaviour as the stage header info pills) saying where the Street is, why, and from which sources.

Ids (``prefix`` is the page's, e.g. ``fc`` or ``val``)::

    {"type": f"{prefix}-street", "key": key}       the chip button (children + className are updated)
    {"type": f"{prefix}-street-body", "key": key}  the popover body
"""

from __future__ import annotations

import base64
from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html

from erw.engine import basis as bs
from erw.engine import consensus as cons
from erw.services import street


def for_run(run_id: str | None) -> street.StreetData:
    """Street data for the run's company; empty (never an error) when anything is missing."""
    if not run_id:
        return street.StreetData()
    try:
        from app.services import runs

        ticker = runs().get(run_id).ticker
        return street.load(ticker, run_id)
    except Exception:  # Street views are optional: never block the input pages
        return street.StreetData()


KIND_NOTE = {
    "consensus": "Consensus of the uploaded broker reports (claim type: consensus).",
    "guidance": "Company guidance, not consensus (claim type: guidance).",
    "aggregator": "Unofficial aggregate (claim type: consensus); cached for a day. Upload broker reports "
    "for named estimates and their reasons.",
    "provider": "Data provider consensus from your terminal export (Capital IQ, Bloomberg or FactSet; "
    "claim type: consensus); it stays on this computer. Re-import to refresh it.",
}


def in_layout_order(keys: list[str], views: tuple[list[Any], list[str], list[Any]], out_ids: Any) -> Any:
    """Reorder (children, classes, bodies) from ``keys`` order to the order Dash lists the ALL outputs."""
    pos = {k: i for i, k in enumerate(keys)}
    order = [pos[o["id"]["key"]] for o in out_ids] if out_ids else list(range(len(keys)))
    return tuple([part[i] for i in order] for part in views)


def chip_id(prefix: str, key: str) -> dict[str, str]:
    return {"type": f"{prefix}-street", "key": key}


def body_id(prefix: str, key: str) -> dict[str, str]:
    return {"type": f"{prefix}-street-body", "key": key}


def chip(prefix: str, key: str) -> html.Span:
    """Placeholder chip + popover; a callback fills them."""
    return html.Span(
        [
            html.Button(
                [html.I(className="bi bi-people"), "Street -"],
                id=chip_id(prefix, key),
                n_clicks=0,
                type="button",
                className="erw-street-chip erw-street-none",
                title="Show the Street consensus for this input",
            ),
            dbc.Popover(
                [
                    dbc.PopoverHeader("Street consensus"),
                    dbc.PopoverBody(id=body_id(prefix, key), children="No consensus available."),
                ],
                target=chip_id(prefix, key),
                trigger="legacy",
                placement="bottom-end",
                className="erw-info-popover erw-street-popover",
            ),
        ],
        className="erw-street",
    )


def _src_line(s: dict[str, Any], scale: float, unit: str) -> html.Li:
    bits = [
        html.Strong(cons.short_name(s["broker"])),
        f" {cons.fmt(s['value'], scale, unit)}",
        f" {s['period']}" if s.get("period") else "",
        html.Span(" (guidance)", className="erw-muted") if s.get("kind") == "guidance" else "",
        html.Span(f" ({bs.label(s.get('basis'))})", className="erw-muted", title=s.get("basis_note") or None)
        if s.get("basis_sensitive")
        else "",
        " · ",
        s.get("date") or "no date",
        html.Span(f" ({s['age']})", className="erw-street-stale" if s.get("stale") else "erw-muted"),
    ]
    where = ", ".join(x for x in (s.get("doc") or "", f"p.{s['page']}" if s.get("page") else "") if x)
    if where:
        bits += [html.Br(), html.Span(where, className="erw-muted")]
    if s.get("derived"):
        bits += [html.Br(), html.Span(f"derived: {s['derived']}", className="erw-muted")]
    return html.Li(bits)


def render(
    c: cons.Consensus, user_shown: float | None, scale: float = 100.0, unit: str = "%"
) -> tuple[list[Any], str, list[Any]]:
    """(chip children, chip className, popover body) for one input."""
    off = cons.differs(c, user_shown, scale)
    cls = "erw-street-chip " + (
        "erw-street-none"
        if c.kind == "none" or c.median is None
        else "erw-street-off"
        if off
        else "erw-street-consensus"
        if c.provider
        else f"erw-street-{c.kind}"
    )
    icon = "bi bi-exclamation-triangle" if off else "bi bi-people"
    children: list[Any] = [html.I(className=icon), cons.headline(c, scale, unit)]
    if (c.kind == "none" or c.median is None) and c.basis and (c.other_basis is not None or c.unknown):
        cls = "erw-street-chip erw-street-none erw-street-basis"
        body: list[Any] = [html.P(cons.why(c, scale, unit), className="erw-street-why")]
        return children, cls, body
    if c.kind == "none" or c.median is None:
        body = [
            html.P("No consensus available — upload broker reports to see Street views.", className="mb-1"),
            html.Small(
                "Add sell-side reports in Stage 2 (kind: sell-side report); their estimates appear here.",
                className="erw-muted",
            ),
        ]
        return children, cls, body
    f = lambda v: cons.fmt(v, scale, unit)  # noqa: E731
    span = ("Range", f"{f(c.low)} to {f(c.high)}") if c.low != c.high else None
    pairs = (
        [("Consensus" if c.provider else "Average", f(c.median)), span, ("Analysts", str(c.n))]
        if c.kind == "aggregator"
        else [("Median", f(c.median)), ("Mean", f(c.mean)), span, ("Count", str(c.n))]
    )
    stats = [html.Span([html.Span(f"{p[0]} ", className="erw-muted"), p[1]]) for p in pairs if p]
    body = [html.Div(stats, className="erw-street-stats")]
    g = cons.gap(c, user_shown, scale)
    if g is not None:
        unit_txt = "pp" if unit == "%" else unit or ""
        body.append(
            html.Div(
                f"Your input {f(user_shown / scale if user_shown is not None else None)} is "
                f"{abs(g):.1f}{unit_txt} {'above' if g > 0 else 'below'} the Street"
                + (" — more than the flag threshold." if off else "."),
                className="erw-street-gap " + ("erw-street-gap-off" if off else ""),
            )
        )
    body.append(html.P(cons.why(c, scale, unit), className="erw-street-why"))
    body.append(html.Div("Sources", className="erw-label"))
    srcs = [{**s, "basis_sensitive": bool(c.basis)} for s in cons.sources(c)]
    body.append(html.Ul([_src_line(s, scale, unit) for s in srcs], className="erw-street-src"))
    body.append(
        html.Small(KIND_NOTE.get("provider" if c.provider else c.kind, ""), className="erw-muted d-block")
    )
    return children, cls, body


def _money(v: Any) -> str:
    return "-" if v is None else f"${v:,.0f}"


def _pt_stat(v: dict[str, Any]) -> str:
    """Whether an aggregate's price target is the analysts' median or their mean."""
    m, pt = v.get("median"), v.get("price_target")
    return "median" if m is not None and pt is not None and abs(float(m) - float(pt)) < 1e-9 else "mean"


def targets_panel(tv: cons.TargetsView, user_value: float | None, price: float | None) -> html.Div:
    """Stage 5: brokers' price targets, ratings and valuation methods next to the analyst's own value."""
    latest = tv.latest
    brokers = [v for v in latest if v.get("source_kind", "broker") != "aggregator"]
    agg = sorted(
        (v for v in latest if v.get("source_kind") == "aggregator"),
        key=lambda v: cons.agg_rank(str(v.get("broker"))),
    )
    title = html.Div([html.I(className="bi bi-people"), "Street price targets"], className="erw-form-title")
    if not latest:
        return html.Div(
            [
                title,
                html.P(
                    "No consensus available — upload broker reports to see Street views.",
                    className="erw-muted mb-0",
                ),
            ],
            className="erw-in-panel mb-3 erw-street-panel",
        )
    rows = []
    for v in [*brokers, *agg]:
        pt, prior = v.get("price_target"), v.get("prior_price_target")
        where = ", ".join(
            x for x in (v.get("doc_title") or "", f"p.{v['page']}" if v.get("page") else "") if x
        )
        age = v.get("age_days")
        rows.append(
            html.Tr(
                [
                    html.Td(
                        [
                            html.Strong(v.get("broker") or "?"),
                            html.Br(),
                            html.Small(where, className="erw-muted"),
                        ]
                    ),
                    html.Td(v.get("rating") or "-"),
                    html.Td(
                        [_money(pt), html.Small(f" (was {_money(prior)})", className="erw-muted")]
                        if prior
                        else _money(pt),
                        className="erw-num",
                    ),
                    html.Td(
                        (v.get("valuation_method") or "-")
                        if v.get("source_kind") != "aggregator"
                        else f"{_pt_stat(v)} of "
                        f"{v.get('n_analysts') or '?'} analysts; "
                        f"range {_money(v.get('low'))} to {_money(v.get('high'))}"
                    ),
                    html.Td(
                        [
                            v.get("report_date") or "-",
                            html.Small(
                                f" ({age}d)" if age is not None else "",
                                className="erw-street-stale"
                                if age is not None and age > cons.STALE_DAYS
                                else "erw-muted",
                            ),
                        ]
                    ),
                ]
            )
        )
    head = html.Thead(
        html.Tr(
            [
                html.Th("Broker"),
                html.Th("Rating"),
                html.Th("Price target", className="erw-num"),
                html.Th("Valuation method"),
                html.Th("Date"),
            ]
        )
    )
    s = cons.targets([v for v in latest if v.get("source_kind", "broker") != "aggregator"] or agg).summary()
    lo, hi = s["low"], s["high"]
    lead = ("Brokers' median target", f"{s['n']} uploaded report(s)")
    if agg and not brokers:
        lo, hi = agg[0].get("low") or lo, agg[0].get("high") or hi
        s["median"] = agg[0].get("median") or s["median"]
        stat = "median" if agg[0].get("median") is not None else _pt_stat(agg[0])
        lead = (
            f"Street {stat} target",
            f"{agg[0].get('n_analysts') or '?'} analysts, {agg[0].get('broker')}",
        )
    tiles = [
        (lead[0], _money(s["median"]), lead[1]),
        ("Range", f"{_money(lo)} – {_money(hi)}", ""),
        (
            "Your value",
            _money(user_value),
            cons.position(user_value, lo, hi, bool(brokers))
            + (f"; {user_value / s['median'] - 1:+.0%} vs median" if user_value and s["median"] else ""),
        ),
        (
            "Share price",
            _money(price),
            f"median target {s['median'] / price - 1:+.0%}" if price and s["median"] else "",
        ),
    ]
    ratings = ", ".join(f"{k} {n}" for k, n in s["ratings"].items()) if brokers else ""
    return html.Div(
        [
            title,
            html.Div(
                [
                    html.Div(
                        [
                            html.Div(t, className="erw-label"),
                            html.Div(v, className="erw-stat-value"),
                            html.Div(n, className="erw-stat-sub"),
                        ],
                        className="erw-stat",
                    )
                    for t, v, n in tiles
                ],
                className="erw-in-readout",
            ),
            html.Small(f"Ratings: {ratings}" if ratings else "", className="erw-muted d-block mb-1"),
            html.Div(
                dbc.Table([head, html.Tbody(rows)], size="sm", className="erw-fin"),
                className="table-responsive",
            ),
            html.Small(
                "Claim type: consensus. Each row cites its report and page; targets are the brokers' "
                "12-month views, not facts."
                + (" Yahoo Finance is an unofficial aggregate, cached for a day." if agg else ""),
                className="erw-muted",
            ),
        ],
        className="erw-in-panel mb-3 erw-street-panel",
    )


# ------------------------------------------------------------------ Capital IQ import (one per page)
def ciq_import(prefix: str) -> html.Div:
    """Upload button for a Capital IQ consensus export, its status line, and a version store that the
    page's chip callback listens to."""
    return html.Div(
        [
            dcc.Upload(
                html.Span(
                    [html.I(className="bi bi-upload"), "Import Capital IQ consensus"],
                    className="erw-street-chip",
                    title="Excel or CSV export of Capital IQ's consensus estimates (Mean, Median, High, Low, "
                    "# of Estimates by fiscal year). Only the numbers are kept, on this computer.",
                ),
                id=f"{prefix}-ciq-upload",
                accept=".xlsx,.xlsm,.csv",
                multiple=False,
            ),
            html.Small(id=f"{prefix}-ciq-status", className="erw-muted"),
            dcc.Store(id=f"{prefix}-street-ver", data=0),
        ],
        className="erw-street-import",
    )


def _run_ticker(run_id: str | None) -> str:
    if not run_id:
        return ""
    try:
        from app.services import runs

        return runs().get(run_id).ticker or ""
    except Exception:
        return ""


def ciq_status(snapshot: dict[str, Any] | None) -> str:
    if not snapshot:
        return "No Capital IQ export for this company yet."
    s = snapshot.get("summary") or {}
    periods = s.get("periods") or []
    span = f"{periods[0]}-{periods[-1]}" if len(periods) > 1 else "".join(periods)
    return (
        f"Capital IQ consensus as of {snapshot.get('as_of')} ({snapshot.get('filename')}): "
        f"{len(s.get('metrics') or [])} metrics, {span}"
        + (", price target" if s.get("price_target") else "")
        + "."
    )


def register_import(app, prefix: str) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(f"{prefix}-street-ver", "data"),
        Output(f"{prefix}-ciq-status", "children"),
        Input(f"{prefix}-ciq-upload", "contents"),
        Input("research-run", "value"),
        State(f"{prefix}-ciq-upload", "filename"),
        State(f"{prefix}-street-ver", "data"),
    )
    def _import(contents, run_id, filename, ver):  # type: ignore[no-untyped-def]
        from dash import ctx, no_update

        ticker = _run_ticker(run_id)
        if ctx.triggered_id != f"{prefix}-ciq-upload" or not contents:
            return no_update, ciq_status(street.load_ciq(ticker)) if ticker else ""
        try:
            data = base64.b64decode(contents.split(",", 1)[1])
            snap = street.import_ciq(ticker, data, filename or "export.xlsx")
        except Exception as e:  # a bad file is reported, never raised into the page
            return no_update, f"Could not import {filename}: {e}"
        return (ver or 0) + 1, ciq_status(snap)
