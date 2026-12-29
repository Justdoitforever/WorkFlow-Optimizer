"""Competitors management names on five years of earnings calls (erw.services.competitor_scan), under
Stage 2: the years covered and the gaps, then each competitor with who named it, how often, when, and
the latest quote. Read from the cache: no network, no model. Nothing here writes to a stage: the names
reach the peer set as proposals when the analyst presses "Suggest from sources"."""

from __future__ import annotations

from typing import Any

import dash_bootstrap_components as dbc
from dash import html

MAX_ROWS = 12
TREND = {"new": ("New", "info"), "dropped": ("No longer named", "secondary")}


def _rivals(block: dict[str, Any]) -> list[Any]:
    """Other companies whose own 10-K names this one as a competitor, each with its sentence."""
    if not block:
        return []
    out: list[Any] = [html.Div("Named as a competitor by others", className="fw-semibold small mt-2")]
    rows = block.get("competitors") or []
    for r in rows[:MAX_ROWS]:
        who = f"{r.get('name')} ({r.get('ticker')})" if r.get("ticker") else str(r.get("name") or "")
        quote = str((r.get("quotes") or [""])[0])
        out.append(
            html.Div(
                [
                    html.A(who, href=r.get("url") or None, target="_blank"),
                    html.Span(f", 10-K filed {r.get('filed')}: ", className="erw-muted"),
                    html.Span(f"“{quote[:280]}{'…' if len(quote) > 280 else ''}”"),
                ],
                className="small",
            )
        )
    note = str(block.get("note") or "")
    if note:
        out.append(html.Div(note, className="erw-muted small"))
    return out


def _years(entry: dict[str, Any], first: int, last: int) -> html.Span:
    """Calls per year, oldest first: "·" for a year it was not named."""
    by = entry.get("by_year") or {}
    cells = []
    for y in range(first, last + 1):
        n = int(by.get(str(y)) or 0)
        cells.append(
            html.Span(str(n) if n else "·", title=f"{y}: named on {n} call document(s)", className="me-2")
        )
    return html.Span(cells, className="erw-mono")


def _row(entry: dict[str, Any], first: int, last: int) -> html.Tr:
    q = (entry.get("quotes") or [{}])[0]
    who = "management" if entry.get("management_calls") else "analysts only"
    trend = TREND.get(str(entry.get("trend") or ""))
    name: list[Any] = [html.Strong(entry.get("name") or "")]
    name.append(
        html.Span(f" {entry['ticker']}", className="erw-muted")
        if entry.get("ticker")
        else dbc.Badge(
            "Private or not SEC-listed: no multiples", color="light", text_color="dark", className="ms-1"
        )
    )
    if trend:
        name.append(dbc.Badge(trend[0], color=trend[1], className="ms-1"))
    speaker = q.get("speaker") or ""
    quote = html.Div(
        [
            html.Span(f"{q.get('date', '')} · {speaker + ' · ' if speaker else ''}", className="erw-muted"),
            f"“{q.get('quote', '')}”",
        ],
        className="small",
    )
    return html.Tr(
        [
            html.Td(name),
            html.Td(f"{entry.get('calls', 0)} ({who})"),
            html.Td(_years(entry, first, last)),
            html.Td(quote),
        ]
    )


AV_FETCH_ID = "cs-av-fetch"
AV_CONFIRM_ID = "cs-av-confirm"


def av_fetch(res: dict[str, Any], st: dict[str, Any], left_today: int | None) -> list[Any]:
    """The "Fetch from Alpha Vantage" button: shown only when quarters wait for the analyst's go-ahead.
    Pressing it opens a confirmation (the free key allows 25 requests a day); nothing is requested before."""
    from erw.ingest import alpha_vantage as avm

    info = res.get("alpha_vantage") or {}
    pending = list(info.get("pending") or [])
    if not info.get("configured") or not pending:
        return []
    working = st.get("status") == "working"
    used_up = left_today is not None and left_today <= 0
    n = len(pending) if left_today is None else min(len(pending), max(left_today, 0))
    label = f"{avm.FETCH_LABEL} ({len(pending)} quarter{'s' if len(pending) != 1 else ''})"
    hint = (
        "Today's free Alpha Vantage requests are used up: try again tomorrow."
        if used_up
        else f"Uses up to {n} of today's {avm.DAILY_LIMIT if left_today is None else left_today} remaining "
        "free requests. You are asked to confirm first."
    )
    return [
        html.Div(
            [
                dbc.Button(
                    [html.I(className="bi bi-cloud-download"), label],
                    id=AV_FETCH_ID,
                    n_clicks=0,
                    color="outline-primary",
                    size="sm",
                    disabled=working or used_up,
                ),
                html.Span(hint, className="erw-muted small"),
            ],
            className="d-flex flex-wrap gap-2 align-items-center mt-2",
        )
    ]


def card(shown: dict[str, Any] | None, av_left: int | None = None) -> Any:
    """The card; "" when the company has never been scanned and no scan is running. ``av_left``: the
    Alpha Vantage requests left today (None when unknown)."""
    if not shown:
        return ""
    res, st = shown.get("result"), shown.get("state") or {}
    title = html.Div(
        [html.I(className="bi bi-people"), "Competitors named on earnings calls, last five years"],
        className="erw-card-title mt-3",
    )
    if res is None:
        msg = st.get("msg") or "The scan has not run yet."
        return html.Div([title, html.Div(msg, className="erw-muted")])
    first, last = int(res.get("first_year") or 0), int(res.get("last_year") or 0)
    body: list[Any] = [
        title,
        html.Div((res.get("coverage") or {}).get("summary") or "", className="small"),
        *av_fetch(res, st, av_left),
    ]
    rows = (res.get("competitors") or [])[:MAX_ROWS]
    if rows:
        head = html.Thead(
            html.Tr(
                [
                    html.Th("Competitor"),
                    html.Th("Calls"),
                    html.Th(f"By year, {first} to {last}"),
                    html.Th("Strongest quote"),
                ]
            )
        )
        body.append(
            dbc.Table([head, html.Tbody([_row(e, first, last) for e in rows])], size="sm", className="mt-2")
        )
        body.append(
            html.Div(
                "Management's mentions rank first, then by how often and how recently each is named; "
                "an analyst's "
                "question counts for less. Press Suggest from sources (peer set) to propose them as peers.",
                className="erw-muted small",
            )
        )
    body += _rivals(res.get("named_by_rivals") or {})
    for note in res.get("notes") or []:
        body.append(html.Div(note, className="erw-muted small"))
    if st.get("status") == "working":
        body.append(
            html.Div(
                [dbc.Spinner(size="sm", spinner_class_name="me-2"), st.get("msg", "")], className="small"
            )
        )
    elif st.get("status") == "failed":
        body.append(html.Div(st.get("msg", ""), className="erw-text-negative small"))
    body.append(html.Div(f"Scanned {str(res.get('scanned_at') or '')[:10]}.", className="erw-muted small"))
    return html.Div(body)


__all__ = ["card"]
