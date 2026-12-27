"""The run page's "Run all" card: one button, progress stage by stage, and what is left for the analyst.

* **Run all** starts :func:`erw.services.run_all.start` in the background and returns at once. The card
  polls the job's state (``dcc.Interval``, on only while a job is working), which is read from the
  database: a page reload shows the same job, and Cancel stops it after the step in progress.
* **Needs your attention**: :func:`erw.services.attention.build`, one ordered list across the stages.
  Each line's link only moves around the page (plain script, ``app/assets/run_all.js``: no callback per
  line, docs/perf/README.md).
* **Accepted for you**: every suggestion Run all accepted (:mod:`erw.services.auto_accept`), with the
  reason, and Undo for the ticked ones or all of them. The rule is written out on the card, next to the
  per-run switch that turns it off.

One callback draws the card. While a job is working a poll only rewrites the progress line; the lists
are rebuilt when the job ends, when a stage action is taken (the stage callback bumps ``runall-tick``)
and when another run is opened.
"""

from __future__ import annotations

import time
from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, ctx, dcc, html, no_update, set_props

from app.components import update_notice
from app.components.stage_panel import pid
from app.services import workflow
from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.services import WorkflowError, attention, auto_accept, run_all

POLL_MS = 1500
ICON = {
    attention.APPROVE: "bi-check2-circle",
    attention.DECIDE: "bi-person-check",
    attention.CHECK: "bi-search",
    attention.REVIEW: "bi-eye",
    attention.FIX: "bi-wrench",
    attention.INPUT: "bi-upload",
    attention.FLAG: "bi-exclamation-triangle",
    attention.STATE: "bi-signpost-split",
    attention.WAIT: "bi-hourglass-split",
}
HIDDEN, SHOWN = {"display": "none"}, {}


def card() -> html.Div:
    """The card, empty: the callback fills it for the open run."""
    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        [
                            dbc.Button(
                                [html.I(className="bi bi-fast-forward-fill"), "Run all"],
                                id="runall-go",
                                n_clicks=0,
                                color="primary",
                                title="Run every stage's agents in order, as far as the approvals allow",
                            ),
                            dbc.Button(
                                [html.I(className="bi bi-stop-circle"), "Cancel"],
                                id="runall-cancel",
                                n_clicks=0,
                                color="outline-secondary",
                                style=HIDDEN,
                            ),
                            html.Div(id="runall-status", className="erw-runall-status"),
                        ],
                        className="erw-runall-bar",
                    ),
                    dbc.Switch(
                        id="runall-auto",
                        value=True,
                        label="Accept figures that match SEC for me",
                        className="erw-runall-switch",
                    ),
                ],
                className="erw-runall-head",
            ),
            html.Details(
                [
                    html.Summary("What Run all does, and what it accepts for you"),
                    html.P(
                        "It runs each stage's agents in order and stops at the first stage that needs "
                        "you. A later stage builds on the approved output of the one before, so after "
                        "you approve a stage, press Run all again to carry on."
                    ),
                    html.P("A suggestion is accepted for you only when all three hold:"),
                    html.Ol([html.Li(point) for point in auto_accept.RULE_POINTS]),
                    html.P(auto_accept.NEVER),
                    html.P(
                        "Everything accepted for you is listed below with its reason and can be undone. "
                        "Turn the switch off and Run all only proposes: every suggestion waits for you."
                    ),
                ],
                className="erw-runall-rule",
            ),
            html.Div(id="runall-steps", className="erw-runall-steps"),
            html.Div(id="runall-attention", className="erw-runall-attention"),
            html.Details(
                [
                    html.Summary(id="runall-log-title"),
                    dcc.Checklist(id="runall-log-pick", options=[], value=[], className="erw-runall-log"),
                    html.Div(
                        [
                            dbc.Button(
                                "Undo ticked", id="runall-undo", n_clicks=0, size="sm", color="secondary"
                            ),
                            dbc.Button(
                                "Undo all",
                                id="runall-undo-all",
                                n_clicks=0,
                                size="sm",
                                color="outline-secondary",
                            ),
                            html.Small(
                                "Undo makes the suggestion pending again and takes its figures out of the "
                                "draft. It works while the stage is still a draft.",
                                className="erw-hint",
                            ),
                        ],
                        className="erw-runall-undo",
                    ),
                ],
                id="runall-log",
                className="erw-runall-logbox",
                style=HIDDEN,
            ),
            html.Div(
                [
                    html.Div(id="runall-update", className="erw-runall-update"),
                    dbc.Button(
                        [html.I(className="bi bi-arrow-repeat"), "Check for updates"],
                        id="runall-check",
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                        style=HIDDEN,
                        title="Look on SEC EDGAR for a new 10-Q, 10-K or earnings release since this run",
                    ),
                ],
                className="erw-runall-updates",
            ),
            html.Div(id="upd-msg", className="erw-msg"),
            dcc.Store(id="upd-done", data=None),
            html.Div(id="runall-msg", className="erw-msg"),
            dcc.Interval(id="runall-poll", interval=POLL_MS, disabled=True),
            # bumped by the stage callback after an action, so the lists follow what the analyst does
            dcc.Store(id="runall-tick", data=None),
        ],
        className="erw-card erw-runall",
        id="runall-card",
    )


def bump() -> None:
    """Called inside the stage callback after an action: the card's lists are rebuilt."""
    set_props("runall-tick", {"data": time.time()})


# ------------------------------------------------------------------ drawing
def link(stage: int, label: str, to: str = "", proposal_id: str = "", primary: bool = False) -> html.Button:
    """A button that opens a stage and scrolls to the part named (app/assets/run_all.js)."""
    data = {"data-erw-open": str(int(stage))}
    if to:
        data["data-erw-at"] = to
    if proposal_id:
        data["data-erw-prop"] = proposal_id
    return html.Button(
        [label, html.I(className="bi bi-arrow-right-short")],
        type="button",
        className="btn btn-sm erw-runall-link " + ("btn-primary" if primary else "btn-outline-secondary"),
        **data,  # type: ignore[arg-type]
    )


def _seconds(value: Any) -> str:
    try:
        s = float(value)
    except (TypeError, ValueError):
        return ""
    return f"{s:.0f} s" if s < 90 else f"{s / 60:.1f} min"


def status_view(job: dict[str, Any]) -> Any:
    status = job.get("status", run_all.IDLE)
    msg = str(job.get("msg") or "")
    if status in run_all.ACTIVE:
        took = _seconds(job.get("seconds"))
        return [dbc.Spinner(size="sm", spinner_class_name="me-2"), msg, f" ({took})" if took else ""]
    if status == run_all.IDLE:
        return html.Span("Runs every stage's agents in order and stops where you are needed.")
    cls = {run_all.FAILED: "erw-text-negative", run_all.INTERRUPTED: "erw-text-negative"}.get(status, "")
    return html.Span(msg, className=cls)


def steps_view(job: dict[str, Any]) -> Any:
    """What the last job did, stage by stage."""
    steps = [s for s in job.get("steps") or [] if isinstance(s, dict)]
    if not steps:
        return ""
    rows = []
    for s in steps:
        n = int(s.get("stage", 0))
        title = STAGES[StageId(n)].title if n in range(1, 7) else ""
        if s.get("action") == run_all.RAN:
            parts = [f"{int(s.get('proposals', 0))} new suggestions"]
            if job.get("auto_accept", True):
                parts.append(
                    f"{int(s.get('accepted', 0))} accepted for you "
                    f"({int(s.get('accepted_figures', 0))} figures)"
                )
            parts.append(f"{int(s.get('left', 0))} left for you")
            took = _seconds(s.get("seconds"))
            text = ", ".join(parts) + (f" · {took}" if took else "")
            icon = "bi-play-circle"
        elif s.get("action") == run_all.SKIPPED:
            text, icon = "already approved, left as it is", "bi-check-circle"
        else:
            text, icon = str(s.get("message") or ""), "bi-pause-circle"
        rows.append(
            html.Li(
                [html.I(className=f"bi {icon} me-2"), html.Strong(f"Stage {n} {title}: "), text],
                className=f"erw-runall-step erw-runall-step-{s.get('action', '')}",
            )
        )
    took = _seconds(job.get("seconds"))
    total = (
        f"Last Run all: {int(job.get('accepted', 0))} accepted for you, "
        f"{int(job.get('left', 0))} left for you"
        + (f", {took}" if took else "")
        + ("" if job.get("auto_accept", True) else " (accepting for you was switched off)")
    )
    return html.Details([html.Summary(total), html.Ul(rows, className="erw-runall-steplist")])


def attention_view(items: list[attention.Item]) -> Any:
    if not items:
        return html.Div(
            [html.I(className="bi bi-check2-all me-2"), "Nothing needs you: every stage is approved."],
            className="erw-runall-none",
        )
    need = sum(i.count for i in items if i.kind != attention.WAIT)
    rows = []
    for i in items:
        label = attention.KIND_LABEL.get(i.kind, i.kind)
        rows.append(
            html.Li(
                [
                    html.Span(f"Stage {i.stage}", className="erw-runall-stage"),
                    html.Span(
                        [html.I(className=f"bi {ICON.get(i.kind, 'bi-dot')} me-1"), label],
                        className=f"erw-runall-kind erw-runall-kind-{i.kind}",
                    ),
                    html.Div(
                        [
                            html.Div(i.what, className="erw-runall-what"),
                            html.Div(i.why, className="erw-runall-why") if i.why else None,
                            html.Div(
                                [html.I(className="bi bi-lightbulb me-1"), i.fix], className="erw-runall-fix"
                            )
                            if i.fix
                            else None,
                        ],
                        className="erw-runall-text",
                    ),
                    link(i.stage, "Open", i.to, i.proposal_id),
                ],
                className="erw-runall-item",
            )
        )
    title = f"Needs your attention ({need})" if need else "Needs your attention"
    return html.Details(
        [html.Summary(title, className="erw-runall-title"), html.Ol(rows, className="erw-runall-list")],
        open=True,
        className="erw-runall-need",
    )


def log_options(entries: list[auto_accept.Logged]) -> list[dict[str, Any]]:
    return [
        {
            "label": html.Span(
                [
                    html.Span(f"Stage {e.stage}", className="erw-runall-stage"),
                    html.Span(e.label, className="erw-runall-what"),
                    html.Span(f" · {e.reason} · {e.accepted_at:%Y-%m-%d %H:%M}", className="erw-runall-why"),
                ]
            ),
            "value": e.log_id,
        }
        for e in entries
    ]


def log_title(entries: list[auto_accept.Logged]) -> str:
    n, figures = len(entries), sum(e.figures for e in entries)
    things = f"{n} suggestion{'' if n == 1 else 's'} ({figures} figures)"
    return f"Accepted for you by Run all: {things}. Review or undo"


# ------------------------------------------------------------------ the callback
def refresh_stage(stage: int | None, shown_tab: Any, msg: str) -> Any:
    """After a job or an undo changed ``stage``: redraw it if it is on screen (through the stage's own
    tick store), else return the tab to open. Returns the value for the stage tabs."""
    if stage is None:
        return no_update
    if str(stage) == str(shown_tab):
        set_props(
            pid("agent-tick", stage), {"data": {"ok": True, "msg": msg, "act": "run-all", "t": time.time()}}
        )
        return no_update
    return str(stage)


def act(trigger: str | None, run_id: str | None, picks: list[str] | None, shown_tab: Any) -> tuple[Any, ...]:
    """The card for the open run after ``trigger`` (the id of what was pressed, or None): the tuple the
    callback returns. Kept apart from Dash so tests can call it."""
    keep: Any = no_update
    if not run_id:
        return (
            "Open or start a run to use Run all.",
            "",
            "",
            [],
            [],
            "",
            HIDDEN,
            True,
            True,
            HIDDEN,
            keep,
            "",
            keep,
            "",
            HIDDEN,
        )
    wf = workflow()
    factory = wf.Session
    msg: Any = ""
    tab: Any = keep
    if trigger == "runall-go":
        run_all.start(wf, run_id)
    elif trigger == "runall-check":
        said = update_notice.check_run(run_id)  # one fresh look on SEC EDGAR for this company
        msg = dbc.Alert(said, color="info", dismissable=True) if said else ""
    elif trigger == "runall-cancel":
        if run_all.cancel(run_id):
            msg = dbc.Alert("Stopping after the step in progress. What is saved is kept.", color="info")
    elif trigger in ("runall-undo", "runall-undo-all"):
        entries = auto_accept.log(factory, run_id)
        ids = [e.log_id for e in entries] if trigger == "runall-undo-all" else list(picks or [])
        stages = sorted({e.stage for e in entries if e.log_id in ids})
        if not ids:
            msg = dbc.Alert("Tick what to undo first.", color="warning", duration=6000)
        else:
            try:
                n = auto_accept.undo(wf, run_id, ids)
                text = f"{n} automatic acceptance{'' if n == 1 else 's'} undone: pending again in the stage."
                msg = dbc.Alert(text, color="success", duration=8000)
                if str(shown_tab) in {str(s) for s in stages}:
                    refresh_stage(int(shown_tab), shown_tab, text)
            except WorkflowError as exc:
                msg = dbc.Alert(f"Not undone: {exc}", color="danger")
    job = run_all.state(factory, run_id)
    active = job.get("status") in run_all.ACTIVE
    if active and trigger in ("runall-poll", "runall-tick"):
        # a poll while working: only the progress line moves
        return (status_view(job), *[keep] * 6, False, True, SHOWN, keep, keep, keep, keep, keep)
    if trigger == "runall-poll" and not active:
        # the job has just ended: show the stage it stopped at
        stop = job.get("stop") or {}
        tab = refresh_stage(stop.get("stage"), shown_tab, str(job.get("msg") or "Run all finished."))
    entries = auto_accept.log(factory, run_id)
    items = [] if active else attention.build(wf, run_id, job)
    return (
        status_view(job),
        steps_view(job),
        "" if active else attention_view(items),
        log_options(entries),
        [],
        log_title(entries),
        SHOWN if entries else HIDDEN,
        not active,
        active,
        SHOWN if active else HIDDEN,
        auto_accept.enabled(factory, run_id),
        msg,
        tab,
        update_notice.run_notice(run_id),
        SHOWN if str(wf.status(run_id, StageId.VIEW)) == "approved" else HIDDEN,
    )


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output("runall-status", "children"),
        Output("runall-steps", "children"),
        Output("runall-attention", "children"),
        Output("runall-log-pick", "options"),
        Output("runall-log-pick", "value"),
        Output("runall-log-title", "children"),
        Output("runall-log", "style"),
        Output("runall-poll", "disabled"),
        Output("runall-go", "disabled"),
        Output("runall-cancel", "style"),
        Output("runall-auto", "value"),
        Output("runall-msg", "children"),
        Output("research-stage-tabs", "value", allow_duplicate=True),
        Output("runall-update", "children"),
        Output("runall-check", "style"),
        Input("research-run", "value"),
        Input("runall-go", "n_clicks"),
        Input("runall-cancel", "n_clicks"),
        Input("runall-poll", "n_intervals"),
        Input("runall-undo", "n_clicks"),
        Input("runall-undo-all", "n_clicks"),
        Input("runall-tick", "data"),
        Input("runall-check", "n_clicks"),
        Input("upd-done", "data"),
        State("runall-log-pick", "value"),
        State("research-stage-tabs", "value"),
        prevent_initial_call="initial_duplicate",
    )
    def _card(run_id, _go, _cancel, _poll, _undo, _undo_all, _tick, _check, _done, picks, shown_tab):  # type: ignore[no-untyped-def]
        trigger = ctx.triggered_id if isinstance(ctx.triggered_id, str) else None
        return act(trigger if trigger != "research-run" else None, run_id, picks, shown_tab)

    @app.callback(
        Output("runall-msg", "children", allow_duplicate=True),
        Input("runall-auto", "value"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _switch(on, run_id):  # type: ignore[no-untyped-def]
        """The per-run switch: saved as soon as it is flipped."""
        if run_id and auto_accept.enabled(workflow().Session, run_id) != bool(on):
            auto_accept.set_enabled(workflow().Session, run_id, bool(on))
        return no_update
