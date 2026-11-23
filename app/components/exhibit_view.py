"""Report exhibits in the app: data loading (memoised), and exhibits rendered as Plotly graphs or tables.

Used by the Stage 6 editor (Exhibits tab, Preview) and the Coverage report view; the PDF export draws the
same figures (erw.export.report_pdf).
"""

from __future__ import annotations

import time
from typing import Any

from dash import dcc, html

from erw.domain.models import StageId
from erw.exhibits import catalog
from erw.exhibits import data as exdata
from erw.exhibits import report as exr
from erw.exhibits.catalog import Built
from erw.exhibits.style import GRAPH_CONFIG
from erw.services.bounded import Bounded

_CTX: Bounded[tuple[str, str], tuple[float, dict[str, Any]]] = Bounded(4)  # the runs on screen
CTX_SECONDS = 120.0


def context(ticker: str, run_id: str | None) -> dict[str, Any]:
    """Optional sources (Street, uploaded KPIs, prices), memoised for two minutes per run."""
    key = (ticker.upper(), run_id or "")
    hit = _CTX.get(key)
    if hit and time.time() - hit[0] < CTX_SECONDS:
        return hit[1]
    ctx = exdata.load_context(ticker, run_id) if ticker else {}
    _CTX[key] = (time.time(), ctx)
    return ctx


def report_data(
    inherited: dict[str, Any], view: dict[str, Any], run_id: str | None = None
) -> exdata.ReportData:
    ticker = str(((inherited.get(StageId.BRIEF.key) or {}).get("company") or {}).get("ticker") or "")
    return exdata.gather(inherited, view, **context(ticker, run_id))


def table(rows: list[list[str]]) -> html.Table:
    head, *body = rows
    return html.Table(
        [
            html.Thead(html.Tr([html.Th(c) for c in head])),
            html.Tbody([html.Tr([html.Td(c) for c in r]) for r in body]),
        ],
        className="erw-ex-table",
    )


def figure(b: Built, height: int | None = None) -> Any:
    if b.table:
        return table(b.table)
    if b.fig is not None:
        fig = b.fig
        if height:
            fig = fig.to_dict()
            fig["layout"]["height"] = height
        return dcc.Graph(figure=fig, config=GRAPH_CONFIG, className="erw-ex-graph")
    return None


def exhibit_block(n: int, e: dict[str, Any], b: Built) -> html.Div:
    """One exhibit as the report shows it: number + takeaway title, units, chart / table, note, source."""
    if b.missing:
        body: list[Any] = [html.Div(b.missing, className="erw-ex-missing")]
    else:
        body = [figure(b)]
    return html.Div(
        [
            html.Div(
                [html.Span(f"Exhibit {n}: ", className="erw-ex-num"), exr.title(e, b)],
                className="erw-ex-title",
            ),
            html.Div(b.units, className="erw-ex-units") if b.units else None,
            *body,
            html.Div(b.note, className="erw-ex-note") if b.note else None,
            html.Div(b.source, className="erw-ex-source") if b.source else None,
            html.Div(e.get("caption"), className="erw-ex-caption")
            if (e.get("caption") or "").strip()
            else None,
        ],
        className="erw-ex",
        id=f"exhibit-{e['id']}",
    )


def placed(view: dict[str, Any], d: exdata.ReportData) -> list[dict[str, Any]]:
    """Rows for the editor's "In the report" list."""
    key = exr.data_key(d)
    out = []
    for n, e in exr.ordered(view):
        b = exr.built(d, e, key)
        c = catalog.get(str(e.get("chart")))
        out.append(
            {
                "n": n,
                "e": e,
                "name": c.name if c else str(e.get("chart")),
                "takeaway": b.takeaway,
                "units": b.units,
                "source": b.source,
                "missing": b.missing,
                "preview": None if b.missing else figure(b, height=260 if b.fig is not None else None),
                "settings_help": c.settings_help if c else "",
            }
        )
    return out


def suggestion_rows(view: dict[str, Any], d: exdata.ReportData) -> list[dict[str, Any]]:
    return [
        {
            "key": s.chart.key,
            "name": s.chart.name,
            "reason": s.reason,
            "section_id": s.section_id,
            "section_title": s.section_title,
            "placed": s.placed,
            "kind": s.chart.kind,
        }
        for s in exr.suggestions(d, view)
    ]


def section_lines(view: dict[str, Any], d: exdata.ReportData | None) -> dict[str, list[str]]:
    """Section id -> "Exhibit N: title  [[tag]]" lines for the Write tab."""
    key = exr.data_key(d) if d is not None else ""
    out: dict[str, list[str]] = {}
    for n, e in exr.ordered(view):
        t = (e.get("title") or "").strip()
        if not t and d is not None:
            t = exr.title(e, exr.built(d, e, key))
        out.setdefault(str(e.get("section_id")), []).append(
            f"Exhibit {n}: {t or exr.chart_name(e)}  [[{e['id']}]]"
        )
    return out
