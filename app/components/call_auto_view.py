"""The latest earnings call, found and scored automatically (erw.services.call_auto), on the stage pages.

* ``status_bar()``: one line under the run box that says what the background job is doing. A single
  callback starts the job when a run is opened (it returns at once) and polls every three seconds only
  while the job is working.
* ``strip(stage)``: a compact card under Stages 2, 3, 4 and 6, each showing the slice that stage needs:
  tone by the run's drivers and KPIs (2), the results commentary and the change from earlier calls (3),
  guidance tone by driver (4), and a short evidence summary (6). Drawn only for the stage on screen
  (docs/perf/README.md): it listens to the stage's ``shown-run``, like the document list.

Everything shown is AI-generated and read from the cache; nothing here writes to a stage. "Send to
Stage 2 as proposal" adds a proposal the analyst accepts, edits or rejects.
"""

from __future__ import annotations

import os
from typing import Any

import dash_bootstrap_components as dbc
from dash import MATCH, Input, Output, State, callback_context, dcc, html, no_update
from dash.exceptions import PreventUpdate

from app.components import competitor_scan_view
from app.components import sentiment_view as sv
from app.components.stage_panel import gate_view, pid, proposals_view
from app.services import session_factory, workflow
from erw.domain.models import StageId
from erw.services import WorkflowError, call_auto, competitor_scan

STAGES_SHOWN = (StageId.BUSINESS, StageId.HISTORY, StageId.FORECAST, StageId.VIEW)
POLL_MS = 3000
TITLES = {
    StageId.BUSINESS: "Latest earnings call · tone by your drivers, KPIs and factors",
    StageId.HISTORY: "Latest earnings call · results commentary and change in tone",
    StageId.FORECAST: "Latest earnings call · tone on guidance, by driver",
    StageId.VIEW: "Latest earnings call · evidence for the report",
}


def enabled() -> bool:
    """``ERW_CALL_AUTO=0`` turns the automatic job off (the manual reader in Stage 2 still works)."""
    return os.environ.get("ERW_CALL_AUTO", "1").strip() != "0"


# ------------------------------------------------------------------ layout
def status_bar() -> html.Div:
    return html.Div(
        [
            dcc.Store(id="call-auto-state"),
            dcc.ConfirmDialog(id=competitor_scan_view.AV_CONFIRM_ID),
            dcc.Interval(id="call-auto-poll", interval=POLL_MS, disabled=True),
            html.Div(id="call-auto-status", className="erw-hint erw-call-status"),
        ]
    )


def strip(stage: StageId) -> html.Div:
    """The card for one stage: empty (and hidden by CSS) until a call has been read for the open run."""
    extra: list[Any] = []
    if stage == StageId.BUSINESS:
        extra = [
            html.Div(
                [
                    dbc.Button(
                        [html.I(className="bi bi-send-plus"), "Send to Stage 2 as proposal"],
                        id="call-auto-send",
                        n_clicks=0,
                        color="outline-secondary",
                        size="sm",
                    ),
                    html.Div(id="call-auto-send-msg", className="erw-msg"),
                ],
                className="erw-call-send d-flex flex-wrap gap-2 align-items-center mt-2",
            )
        ]
    return html.Div(
        [html.Div(id=pid("call-tone", stage), className="erw-call-body"), *extra],
        className="erw-card erw-call-auto",
    )


# ------------------------------------------------------------------ rendering (pure)
def _badge(summary: dict[str, Any]) -> html.Span:
    if summary.get("complete"):
        return html.Span("Full call transcript", className="erw-badge erw-badge-approved")
    label = (
        "Press release and prepared remarks" if summary.get("kind") == "prepared_remarks" else "Press release"
    )
    return html.Span(f"{label}, not the full call", className="erw-badge erw-badge-draft")


def _head(stage: StageId, summary: dict[str, Any]) -> list[Any]:
    source: Any = summary.get("source") or "Latest call"
    if summary.get("url"):
        source = html.A(source, href=summary["url"], target="_blank", rel="noopener")
    return [
        html.Div(
            [
                html.I(className="bi bi-soundwave"),
                TITLES.get(stage, "Latest earnings call"),
                html.Span("AI-generated · FinBERT · read automatically", className="erw-count"),
            ],
            className="erw-card-title",
        ),
        html.Div(
            [_badge(summary), html.Span(" "), source, f" · {summary.get('sentences', 0):,} sentences scored"],
            className="erw-muted mb-2",
        ),
    ]


def _tiles(summary: dict[str, Any], change: dict[str, Any] | None) -> html.Div:
    tone = float(summary.get("tone") or 0.0)
    tiles = [sv.tile("Net tone", sv.fmt_tone(tone), f"{sv.lean(tone)} · scale −1 to +1")]
    groups = {g["name"]: g for g in summary.get("by_group") or []}
    if {"Management", "Analysts"} <= groups.keys():
        gap = groups["Analysts"]["tone"] - groups["Management"]["tone"]
        tiles.append(
            sv.tile(
                "Analysts minus management",
                sv.fmt_tone(gap),
                "Below zero: questions cooler than answers",
                gap,
            )
        )
    sections = summary.get("by_section") or {}
    if {"Q&A", "Prepared remarks"} <= sections.keys():
        gap = sections["Q&A"] - sections["Prepared remarks"]
        tiles.append(
            sv.tile("Q&A minus prepared", sv.fmt_tone(gap), "Below zero: Q&A cooler than the script", gap)
        )
    outlook = summary.get("outlook") or {}
    tiles.append(
        sv.tile(
            "Guidance and outlook language",
            sv.fmt_tone(summary.get("outlook_tone")),
            f"{outlook.get('sentences', 0)} sentences" if outlook else "No guidance wording found",
        )
    )
    if change:
        delta = next((m["change"] for m in change["metrics"] if m["metric"] == "Net tone"), None)
        when = change.get("call_date") or "previous"
        note = f"vs {when}" + ("" if change.get("like_for_like") else " (different kind of document)")
        tiles.append(sv.tile("Change in net tone", sv.fmt_tone(delta), note, delta))
    return html.Div(tiles, className="erw-tiles")


def _topic_rows(topics: list[dict[str, Any]], key: str = "tone") -> html.Div:
    rows = [
        {
            "name": t["name"],
            "role": t.get("origin", "") + (f" · also {', '.join(t['also'][:2])}" if t.get("also") else ""),
            "sentences": t.get("outlook_sentences" if key == "outlook_tone" else "sentences", ""),
            "tone": t.get(key) or 0.0,
            "shares": t.get("shares") if key == "tone" else None,
        }
        for t in topics
    ]
    scale = max([abs(float(r["tone"])) for r in rows] + [0.25])
    return sv.tone_rows(rows, scale)


def _silent(summary: dict[str, Any]) -> Any:
    names = [t["name"] for t in summary.get("topics_not_discussed") or []]
    if not names:
        return None
    return html.Small(
        "Not mentioned in this document (left out): "
        + ", ".join(names[:14])
        + ("…" if len(names) > 14 else ""),
        className="erw-hint d-block mt-1",
    )


def _trend(points: list[dict[str, Any]]) -> Any:
    if len(points) < 2:
        return None
    body = [
        html.Tr(
            [
                html.Td(p.get("call_date", "")),
                html.Td(p.get("period", "")),
                html.Td(p.get("kind_label", "")),
                html.Td(sv.fmt_tone(p.get("tone"))),
                html.Td(sv.fmt_tone(p.get("outlook_tone"))),
                html.Td(f"{p.get('sentences', 0):,}"),
            ]
        )
        for p in points
    ]
    head = ("Date", "Period", "Document", "Net tone", "Guidance tone", "Sentences")
    return html.Div(
        [
            html.Div("Tone over recent calls", className="erw-label mt-3"),
            dbc.Table([html.Thead(html.Tr([html.Th(h) for h in head])), html.Tbody(body)], size="sm"),
        ]
    )


def _topic_moves(change: dict[str, Any] | None) -> Any:
    moves = (change or {}).get("topics") or []
    if not moves:
        return None
    items = [
        html.Li(
            [
                html.Span(
                    sv.fmt_tone(m["change"]),
                    className="erw-quote-tone erw-text-" + ("positive" if m["change"] > 0 else "negative"),
                ),
                html.Span(f"{m['name']}: {sv.fmt_tone(m['previous'])} → {sv.fmt_tone(m['current'])}"),
            ]
        )
        for m in moves[:5]
    ]
    return html.Div(
        [
            html.Div("Topics whose tone moved most since the previous call", className="erw-label mt-3"),
            html.Ul(items, className="erw-quotes"),
        ]
    )


def _notes(shown: dict[str, Any], summary: dict[str, Any] | None) -> list[Any]:
    notes = list(shown.get("notes") or [])
    out: list[Any] = []
    for i, note in enumerate(notes):
        if i == 0 and summary and not summary.get("complete"):
            # the one thing the analyst must know: this is not the call
            out.append(dbc.Alert(note, color="warning", className="py-2 mt-2 mb-0"))
        else:  # side notes (EDGAR not reached, an older transcript): a line, not an alert on every stage
            out.append(html.Small(note, className="erw-hint d-block mt-2"))
    if summary:
        out.append(html.Small(summary.get("limits", ""), className="erw-hint d-block mt-2"))
    return out


def strip_view(stage: StageId, shown: dict[str, Any] | None) -> Any:
    """The card's content for one stage; "" when nothing has been read for the run yet."""
    if not shown:
        return ""
    summary = shown.get("summary")
    if not summary:
        why = shown.get("error") or " ".join(shown.get("notes") or []) or "No earnings call found."
        return [
            html.Div(
                [html.I(className="bi bi-soundwave"), "Latest earnings call"], className="erw-card-title"
            ),
            html.Div(
                f"{why} Upload the call transcript (Add inputs, any stage) to have it scored.",
                className="erw-muted",
            ),
        ]
    change = shown.get("change")
    topics = summary.get("by_topic") or []
    body: list[Any] = [*_head(stage, summary), _tiles(summary, change)]
    if stage == StageId.BUSINESS:
        body += [
            html.Div(
                "Tone by topic: your Stage 2 drivers, KPIs, factors and segments, then the industry template",
                className="erw-label mt-3",
            ),
            _topic_rows(topics) if topics else html.Div("No topic is mentioned.", className="erw-muted"),
            _silent(summary),
        ]
    elif stage == StageId.HISTORY:
        body += [
            dbc.Row(
                [
                    dbc.Col(
                        sv.quotes("Most negative passages", (summary.get("most_negative") or [])[:3]), lg=6
                    ),
                    dbc.Col(
                        sv.quotes("Most positive passages", (summary.get("most_positive") or [])[:3]), lg=6
                    ),
                ],
                className="g-4 mt-1",
            ),
            sv.quotes("Most negative analyst questions", summary["analyst_questions"])
            if summary.get("analyst_questions")
            else None,
            _trend(shown.get("trend") or []),
            _topic_moves(change),
        ]
    elif stage == StageId.FORECAST:
        ahead = [t for t in topics if t.get("outlook_tone") is not None]
        quotes = shown.get("outlook_quotes") or {}
        body += [
            html.Div(
                "Tone of guidance sentences that mention each driver or KPI", className="erw-label mt-3"
            ),
            _topic_rows(ahead, "outlook_tone")
            if ahead
            else html.Div(
                "No guidance sentence mentions a driver or KPI of this run.", className="erw-muted"
            ),
            dbc.Row(
                [
                    dbc.Col(sv.quotes("Most cautious guidance", quotes.get("negative") or []), lg=6),
                    dbc.Col(sv.quotes("Most confident guidance", quotes.get("positive") or []), lg=6),
                ],
                className="g-4 mt-1",
            ),
            html.Small(
                "Read next to the forecast drivers above: cautious wording on a driver is a prompt to check "
                "its assumption, not a number.",
                className="erw-hint d-block mt-1",
            ),
        ]
    else:  # the report: a short, citable summary
        top = ", ".join(f"{t['name']} {sv.fmt_tone(t['tone'])}" for t in topics[:4])
        body += [
            html.Div(
                f"Net tone {sv.fmt_tone(summary.get('tone'))} over {summary.get('sentences', 0):,} sentences"
                + (f"; by topic: {top}" if top else "")
                + ".",
                className="mt-3",
            ),
            dbc.Row(
                [
                    dbc.Col(
                        sv.quotes("Most negative passage", (summary.get("most_negative") or [])[:1]), lg=6
                    ),
                    dbc.Col(
                        sv.quotes("Most positive passage", (summary.get("most_positive") or [])[:1]), lg=6
                    ),
                ],
                className="g-4 mt-1",
            ),
            html.Small(
                "Once the Stage 2 proposal is accepted, the exhibit “Earnings-call tone by topic” can be "
                "added to the report, and the source is in the run's documents for the report agent to cite.",
                className="erw-hint d-block mt-1",
            ),
        ]
    return [*body, *_notes(shown, summary)]


def status_text(st: dict[str, Any]) -> Any:
    if st.get("status") == "working":
        return [dbc.Spinner(size="sm", spinner_class_name="me-2"), st.get("msg", "")]
    if st.get("status") == "failed":
        return html.Span(st.get("msg", ""), className="erw-text-negative")
    return st.get("msg", "")


def _av_left() -> int | None:
    """Alpha Vantage requests left today, or None when no key is set (the button is not shown then)."""
    from erw.ingest import alpha_vantage

    client = alpha_vantage.default_client()
    return client.left_today() if client is not None else None


# ------------------------------------------------------------------ callbacks
def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output("call-auto-status", "children"),
        Output("call-auto-poll", "disabled"),
        Output("call-auto-state", "data"),
        Input("research-run", "value"),
        Input("call-auto-poll", "n_intervals"),
        State("call-auto-state", "data"),
    )
    def _watch(run_id, _n, sent):  # type: ignore[no-untyped-def]
        if not enabled() or not run_id:
            return "", True, no_update
        try:
            st = call_auto.ensure(run_id, session_factory())
        except Exception as exc:  # noqa: BLE001 - the page works without it
            return f"Earnings call analysis could not start: {exc}", True, no_update
        try:  # the five-year competitor scan runs beside it (EDGAR and uploads only, no model)
            sc = competitor_scan.ensure(run_id, session_factory())
        except Exception:  # noqa: BLE001 - the page works without it
            sc = {"status": "none", "version": 0}
        scanning = sc.get("status") == "working"
        working = st.get("status") == "working"
        mark = {"run": run_id, "version": st.get("version", 0), "scan": sc.get("version", 0)}
        # the cards are redrawn only when a job has finished (or another run is opened), not on every poll
        data = mark if not (working or scanning) and mark != sent else no_update
        text = status_text(st)
        if scanning:
            text = [html.Div(text), html.Div(status_text(sc), className="small")]
        return text, not (working or scanning), data

    @app.callback(
        Output(pid("call-tone", MATCH), "children"),
        Input(pid("shown-run", MATCH), "data"),
        Input("call-auto-state", "data"),
        State("research-run", "value"),
        State("research-stage-tabs", "value"),
        State(pid("call-tone", MATCH), "id"),
    )
    def _strip(shown_run, _state, run_id, tab, cid):  # type: ignore[no-untyped-def]
        stage = StageId(int(cid["stage"]))
        if callback_context.triggered_id == "call-auto-state" and str(int(stage)) != str(tab):
            raise PreventUpdate  # a stage that is not on screen is drawn when its tab is opened
        if shown_run != run_id or not enabled():
            raise PreventUpdate
        try:
            tone = strip_view(stage, call_auto.view(session_factory(), run_id))
            if stage != StageId.BUSINESS:
                return tone
            rivals = competitor_scan_view.card(
                competitor_scan.view_for_run(run_id, session_factory()), av_left=_av_left()
            )
            return [*(tone if isinstance(tone, list) else [tone]), rivals]
        except Exception as exc:  # noqa: BLE001 - never break the stage page
            return html.Div(f"Earnings call tone could not be shown: {exc}", className="erw-muted")

    @app.callback(
        Output(competitor_scan_view.AV_CONFIRM_ID, "displayed"),
        Output(competitor_scan_view.AV_CONFIRM_ID, "message"),
        Input(competitor_scan_view.AV_FETCH_ID, "n_clicks"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _av_ask(n, run_id):  # type: ignore[no-untyped-def]
        if not n or not run_id:
            raise PreventUpdate
        shown = competitor_scan.view_for_run(run_id, session_factory()) or {}
        pending = list(((shown.get("result") or {}).get("alpha_vantage") or {}).get("pending") or [])
        left = _av_left()
        if not pending:
            raise PreventUpdate
        use = len(pending) if left is None else min(len(pending), left)
        quarters = ", ".join(pending[:6]) + (" …" if len(pending) > 6 else "")
        return True, (
            f"Fetch earnings-call transcripts from Alpha Vantage for {len(pending)} quarter(s) "
            f"({quarters})?\n\n"
            f"This uses up to {use} of the {left if left is not None else 25} free requests left today "
            "(25 a day). Newest quarters first; anything left over can be fetched tomorrow."
        )

    @app.callback(
        Output("call-auto-status", "children", allow_duplicate=True),
        Output("call-auto-poll", "disabled", allow_duplicate=True),
        Input(competitor_scan_view.AV_CONFIRM_ID, "submit_n_clicks"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _av_fetch(n, run_id):  # type: ignore[no-untyped-def]
        if not n or not run_id:
            raise PreventUpdate
        try:
            st = competitor_scan.ensure(run_id, session_factory(), av_requests=True)
        except Exception as exc:  # noqa: BLE001 - said on the page
            return f"Alpha Vantage fetch could not start: {exc}", True
        return status_text(st), False

    @app.callback(
        Output("call-auto-send-msg", "children"),
        Output(pid("proposals", StageId.BUSINESS), "children", allow_duplicate=True),
        Output(pid("gate", StageId.BUSINESS), "children", allow_duplicate=True),
        Input("call-auto-send", "n_clicks"),
        State("research-run", "value"),
        State(pid("agent-open", StageId.BUSINESS), "data"),
        prevent_initial_call=True,
    )
    def _send(n, run_id, panel_open):  # type: ignore[no-untyped-def]
        if not n or not run_id:
            return no_update, no_update, no_update
        shown = call_auto.view(session_factory(), run_id)
        summary = (shown or {}).get("summary")
        if not summary:
            return dbc.Alert("No scored call for this run yet.", color="warning"), no_update, no_update
        wf = workflow()
        current = wf.current(run_id, StageId.BUSINESS)
        if call_auto.already_offered(current, summary["call_key"]):
            msg = "This call is already in Stage 2 (accepted, or as a proposal in the agent panel)."
            return dbc.Alert(msg, color="info", duration=8000), no_update, no_update
        try:
            existing = list((current.payload if current else {}).get(call_auto.TARGET) or [])
            prop = call_auto.proposal(summary, existing, shown.get("change"))
            out = wf.add_proposals(run_id, StageId.BUSINESS, [prop])
        except WorkflowError as exc:
            return dbc.Alert(str(exc), color="danger"), no_update, no_update
        msg = dbc.Alert(
            f"Added to the Stage 2 agent panel as proposal {prop.proposal_id}. "
            "Accept, edit or reject it there.",
            color="success",
            duration=8000,
        )
        return msg, proposals_view(out, panel_open), gate_view(StageId.BUSINESS, out, out.payload)
