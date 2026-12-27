"""New results on SEC EDGAR: the notices on Coverage and on a run, and the "Create update" button.

* The check (:mod:`erw.services.new_filings`) runs in a background thread when Coverage is opened (each
  company at most once every six hours) and when "Check for updates" is pressed (always a fresh look).
  There is no background daemon: nothing is checked while the app is not being used.
* A notice never says "nothing new" when EDGAR could not be read: it says the check failed, and why.
* "Create update" calls :func:`erw.services.update_run.create` (one click: a new run from the approved
  one, Stages 1 and 2 carried as approved, Stage 3 started on the approved history), starts Run all on it
  and opens it. With no new results the button is not shown and nothing is created.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, ctx, dcc, html, no_update

from app.services import runs, session_factory, workflow
from erw.services import new_filings as nf
from erw.services import run_all, update_run

POLL_MS = 1500
AUTO_EVERY_S = 600  # an opened page starts the background check at most this often

_LOCK = threading.Lock()
_STATE: dict[str, Any] = {"thread": None, "last": 0.0, "error": ""}


def checking() -> bool:
    with _LOCK:
        t = _STATE["thread"]
        return t is not None and t.is_alive()


def start_check(force: bool, clock: Callable[[], float] = time.monotonic) -> bool:
    """Check the covered companies in the background. ``force``: the analyst pressed the button (every
    company, a fresh look); else only companies that are due, and not more often than
    :data:`AUTO_EVERY_S`. Returns whether a check was started."""
    with _LOCK:
        t = _STATE["thread"]
        if t is not None and t.is_alive():
            return False
        if not force and _STATE["last"] and clock() - _STATE["last"] < AUTO_EVERY_S:
            return False
        _STATE["last"] = clock()
        _STATE["error"] = ""

        def work() -> None:
            try:
                nf.check_all(session_factory(), force=force)
            except Exception as exc:  # noqa: BLE001 - shown on the page; each company's own failure is stored
                _STATE["error"] = f"{type(exc).__name__}: {exc}"

        thread = threading.Thread(target=work, name="filing-check", daemon=True)
        _STATE["thread"] = thread
        thread.start()
        return True


# ------------------------------------------------------------------ drawing
def create_button(base_run_id: str, primary: bool = True) -> dbc.Button:
    return dbc.Button(
        [html.I(className="bi bi-plus-circle"), "Create update"],
        id={"type": "upd-create", "run": base_run_id},
        n_clicks=0,
        size="sm",
        color="primary" if primary else "outline-primary",
        title="A new run from the approved one: the new quarter in Stage 3, the model rolled forward, "
        "and a short update note in Stage 6",
    )


def open_button(run_id: str, label: str = "Open the update run") -> dbc.Button:
    return dbc.Button(
        [html.I(className="bi bi-box-arrow-in-right"), label],
        id={"type": "upd-open", "run": run_id},
        n_clicks=0,
        size="sm",
        color="outline-primary",
    )


def _when(check: nf.FilingCheck) -> str:
    return f"checked {check.checked_at:%Y-%m-%d %H:%M} UTC" if check.checked_at else ""


def notice_row(notice: nf.Notice, ticker: bool = True) -> html.Div:
    chk = notice.check
    buttons: list[Any] = []
    if chk.has_new and notice.update_run_id:
        buttons.append(open_button(notice.update_run_id))
    elif chk.has_new:
        buttons.append(create_button(notice.base_run_id))
    icon = "bi-bell-fill" if chk.has_new else "bi-exclamation-triangle" if not chk.ok else "bi-check2"
    return html.Div(
        [
            html.I(className=f"bi {icon}"),
            html.Strong(notice.ticker) if ticker else None,
            html.Span(notice.text),
            html.Small(_when(chk), className="erw-hint"),
            *buttons,
        ],
        className="erw-update-notice"
        + (" erw-update-problem" if not chk.ok else "")
        + ("" if chk.has_new or not chk.ok else " erw-update-quiet"),
    )


def coverage_bar() -> html.Div:
    """Coverage page: the button and the notices (filled by the callback)."""
    return html.Div(
        [
            html.Div(
                [
                    html.Strong("New results on SEC EDGAR"),
                    dbc.Button(
                        [html.I(className="bi bi-arrow-repeat"), "Check for updates"],
                        id="cov-check",
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                        title="Look on SEC EDGAR for a new 10-Q, 10-K or earnings release (8-K Item 2.02) "
                        "since each company's approved run",
                    ),
                    html.Span(id="cov-check-status", className="erw-hint"),
                ],
                className="erw-update-bar",
            ),
            html.Div(id="cov-updates", className="erw-update-list"),
            dcc.Interval(id="cov-check-poll", interval=POLL_MS, disabled=True),
        ],
        className="erw-card erw-update-card",
    )


def coverage_view() -> tuple[Any, str]:
    """(the notices, the status line) from the stored checks: no network."""
    working = checking()
    found = nf.notices(session_factory())
    order = sorted(found.values(), key=lambda n: (not n.check.has_new, n.check.ok, n.ticker))
    rows: list[Any] = [notice_row(n) for n in order]
    if not rows and not working:
        rows = [
            html.Small(
                "No company has been checked yet. A company is checked once it has a completed run.",
                className="erw-hint",
            )
        ]
    new = sum(1 for n in order if n.check.has_new)
    status = (
        "Checking SEC EDGAR…"
        if working
        else (f"{new} compan{'y has' if new == 1 else 'ies have'} new results." if new else "")
    )
    if _STATE["error"] and not working:
        status = f"The check could not run: {_STATE['error']}"
    return rows, status


def run_notice(run_id: str | None) -> Any:
    """What the run page shows about updates for the open run: that it is an update (and of what), or
    the stored notice for a completed run. Two small reads, no network."""
    if not run_id:
        return ""
    factory = session_factory()
    with factory() as s:
        row = update_run.link(s, run_id)
        mine = (row.base_run_id, list(row.filings or [])) if row is not None else None
    if mine is not None:
        base, filings = mine
        what = "; ".join(str(f.get("label") or f.get("form")) for f in filings[:2] if isinstance(f, dict))
        return html.Div(
            [
                html.I(className="bi bi-arrow-repeat"),
                html.Span(
                    f"Earnings update for: {what or 'new results'}. Stages 1 and 2 are carried over from the "
                    "approved run; Stage 3 adds the new period, Stage 4 rolls the model forward and Stage 6 "
                    "is the update note."
                ),
                open_button(base, "Open the approved run"),
            ],
            className="erw-update-notice",
        )
    notice = nf.notice_for_run(factory, run_id)
    return notice_row(notice, ticker=False) if notice is not None else ""


def check_run(run_id: str) -> str:
    """ "Check for updates" on a run: a fresh look for its company. Returns a message when the run is not
    the company's latest completed run (nothing is checked then)."""
    from erw.services import coverage

    factory = session_factory()
    ticker = runs().get(run_id).ticker
    co = coverage.company(factory, ticker) if ticker else None
    if co is None:
        return "Updates are checked for a company once it has a completed run (Stage 6 approved)."
    nf.check_company(factory, co, fresh=True)
    if co.master.run.run_id != run_id:
        return (
            f"Checked against {co.ticker}'s latest completed run, “{co.master.run.title}”: an update starts "
            "from that run (see Coverage)."
        )
    return ""


# ------------------------------------------------------------------ callbacks
def created(base_run_id: str) -> tuple[str | None, Any]:
    """Create the update run and start Run all on it: (new run id or None, message)."""
    wf = workflow()
    try:
        made = update_run.create(wf, runs(), base_run_id)
    except update_run.UpdateError as exc:
        return None, dbc.Alert(str(exc), color="warning", dismissable=True)
    run_all.start(wf, made.run_id)
    text = made.message.replace("Press Run all to add", "Run all has started, to add")
    return made.run_id, dbc.Alert(text, color="success", dismissable=True)


def register_callbacks(app, find_options: Callable[[], list[dict[str, Any]]]) -> None:  # type: ignore[no-untyped-def]
    from app.registry import TABS  # here, not at import: the registry imports the pages

    @app.callback(
        Output("cov-updates", "children"),
        Output("cov-check-status", "children"),
        Output("cov-check-poll", "disabled"),
        Input("app-tabs", "value"),
        Input("cov-check", "n_clicks"),
        Input("cov-check-poll", "n_intervals"),
        Input("upd-done", "data"),
    )
    def _coverage(tab, _n, _poll, _done):  # type: ignore[no-untyped-def]
        if tab != "coverage":
            return no_update, no_update, True
        trigger = ctx.triggered_id
        if trigger == "cov-check":
            start_check(force=True)
        elif trigger in ("app-tabs", None):
            start_check(force=False)
        rows, status = coverage_view()
        return rows, status, not checking()

    @app.callback(
        Output("research-find", "options", allow_duplicate=True),
        Output("research-find", "value", allow_duplicate=True),
        Output("app-tabs", "value", allow_duplicate=True),
        *[Output(f"nav-{t.id}", "className", allow_duplicate=True) for t in TABS],
        Output("upd-msg", "children"),
        Output("upd-done", "data"),
        Input({"type": "upd-create", "run": ALL}, "n_clicks"),
        Input({"type": "upd-open", "run": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def _go(_create, _open):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        keep = [no_update] * len(TABS)
        if not isinstance(trig, dict) or not ctx.triggered or not ctx.triggered[0].get("value"):
            return no_update, no_update, no_update, *keep, no_update, no_update  # drawn, not clicked
        msg: Any = ""
        run_id: str | None = trig["run"]
        if trig["type"] == "upd-create":
            run_id, msg = created(trig["run"])
            if run_id is None:
                return no_update, no_update, no_update, *keep, msg, time.time()
        nav = ["erw-nav-link active" if t.id == "research" else "erw-nav-link" for t in TABS]
        return find_options(), run_id, "research", *nav, msg, time.time()
