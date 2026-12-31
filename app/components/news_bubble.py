"""The news bubble: a badge in the header on every page, and the panel it opens.

* The badge counts unread *major* items (:func:`erw.services.news.unread_count`) and shows a warning mark
  when the last check failed or has never run. It is refreshed by one small query a minute.
* The panel lists headlines by company, newest first. A headline opens in place (a native
  ``<details>``, so opening one never redraws the list) to the extractive summary, the link to the source
  (new tab) and the suggested updates (:mod:`erw.services.news_suggest`). Opening marks the item read.
* Suggestions are buttons: they open the stage, the M&A tab or the run box, or create the earnings
  update. Nothing is applied to the model from here.
* The status line always says when the news was last checked; a failed check says so, and a company
  that could not be read never shows "no news".
* The watchlist and the daily / weekly choice are edited here. "Check now" runs the check in the
  background (:mod:`erw.services.news_schedule`); the page only reads the database.
"""

from __future__ import annotations

import time
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, MATCH, Input, Output, State, ctx, dcc, html, no_update

from app.services import session_factory
from erw.config import settings
from erw.ingest import news_events as ne
from erw.services import news, news_schedule, news_suggest
from erw.services import news_summary as ns

POLL_MS = 60_000
FAST_MS = 2_000
_SCHED: news_schedule.Scheduler | None = None


def scheduler() -> news_schedule.Scheduler:
    global _SCHED
    if _SCHED is None:
        _SCHED = news_schedule.Scheduler(session_factory)
    return _SCHED


def automatic() -> bool:
    return news_schedule.enabled(settings().port)


# ------------------------------------------------------------------ layout
def header_button() -> html.Button:
    return html.Button(
        [html.I(className="bi bi-bell"), html.Span("", id="news-badge", className="erw-news-badge")],
        id="news-open",
        n_clicks=0,
        className="erw-news-btn",
        title="News on the companies you cover or watch",
    )


def panel() -> html.Div:
    """The off-canvas panel and its timers. Drawn empty: the body is filled when it is opened."""
    factory = session_factory()
    auto = automatic()
    return html.Div(
        [
            dbc.Offcanvas(
                [
                    html.Div(
                        [
                            html.Div(id="news-status", className="erw-news-status"),
                            dbc.Button(
                                [html.I(className="bi bi-arrow-repeat"), "Check now"],
                                id="news-check",
                                n_clicks=0,
                                size="sm",
                                color="outline-primary",
                                title="Read SEC EDGAR and the investor-relations sites for every company now",
                            ),
                        ],
                        className="erw-news-top",
                    ),
                    html.Div(
                        [
                            html.Span("Automatic check", className="erw-label"),
                            dbc.RadioItems(
                                id="news-freq",
                                options=[
                                    {"label": "Daily", "value": news.DAILY},
                                    {"label": "Weekly", "value": news.WEEKLY},
                                ],
                                value=news.frequency(factory),
                                inline=True,
                                className="erw-news-freq",
                            ),
                            html.Small(
                                "Also runs when the app starts, covering the time since the last good check."
                                if auto
                                else "Off in this copy of the app (not the live site): use Check now.",
                                id="news-freq-note",
                                className="erw-hint",
                            ),
                        ],
                        className="erw-news-row",
                    ),
                    html.Div(
                        [
                            html.Span("Watchlist", className="erw-label"),
                            dbc.Input(
                                id="news-watch-input",
                                placeholder="Ticker, e.g. DAL",
                                size="sm",
                                maxLength=12,
                                className="erw-news-watch-input",
                            ),
                            dbc.Button("Add", id="news-watch-add", n_clicks=0, size="sm", color="primary"),
                            html.Div(id="news-watch-list", className="erw-news-watch-list"),
                        ],
                        className="erw-news-row",
                    ),
                    html.Div(id="news-watch-msg", className="erw-news-msg"),
                    html.Div(
                        [
                            dbc.Switch(
                                id="news-routine", value=False, label="Show notable and routine items"
                            ),
                            dbc.Switch(id="news-dismissed", value=False, label="Show dismissed"),
                            dbc.Button(
                                "Mark all read", id="news-readall", n_clicks=0, size="sm", color="link"
                            ),
                        ],
                        className="erw-news-row erw-news-filters",
                    ),
                    html.Div(id="news-go-msg", className="erw-news-msg"),
                    html.Div(id="news-body", className="erw-news-body"),
                    html.Small(
                        "Sources: SEC EDGAR and each company's own investor-relations site (only where its "
                        "robots.txt and terms of use allow automated reading). Summaries quote the documents "
                        "word for word; nothing is written by a model.",
                        className="erw-hint",
                    ),
                ],
                id="news-panel",
                title="News",
                placement="end",
                is_open=False,
                scrollable=True,
                className="erw-news-panel",
            ),
            dcc.Interval(id="news-poll", interval=POLL_MS),
            dcc.Interval(id="news-fast", interval=FAST_MS, disabled=True),
            dcc.Store(id="news-tick", data=0),  # a change to the list (dismissed, watchlist, check started)
            dcc.Store(id="news-read", data=0),  # an item was opened: the badge only
            dcc.Store(id="news-done", data=""),  # when the last check finished: the list is redrawn then
        ]
    )


# ------------------------------------------------------------------ drawing
def _tone_chip(marks: list[dict[str, Any]]) -> Any:
    overall = ns.overall_tone(marks)
    if not overall:
        return None
    return html.Span(
        f"Tone: {overall}",
        className=f"erw-news-tone erw-news-tone-{overall}",
        title="FinBERT's reading of the quoted sentences (a local model; it marks tone, it writes nothing)",
    )


def _summary_view(item: news.Item) -> list[Any]:
    sm = item.summary
    status = sm.get("status")
    if status == "ok" and sm.get("sentences"):
        marks = list(sm.get("tone") or [])
        rows = []
        for i, line in enumerate(sm["sentences"]):
            label = marks[i]["label"] if i < len(marks) else ""
            rows.append(
                html.Li(
                    line,
                    className=f"erw-news-quote erw-news-quote-{label}" if label else "erw-news-quote",
                    title=f"FinBERT: {label}" if label else None,
                )
            )
        return [
            html.Ul(rows, className="erw-news-quotes"),
            html.Small(f"Quoted from {sm.get('from') or 'the document'}.", className="erw-hint"),
        ]
    if status == "none":
        return [html.P(sm.get("why") or "", className="erw-news-nosum")]
    why = sm.get("why") or "the document has not been read yet"
    return [
        html.P(
            f"Summary not available: {why}. The headline and the link are from SEC EDGAR's filing list"
            if item.source == news.EDGAR
            else f"Summary not available: {why}. The headline and the link are from the company's site.",
            className="erw-news-nosum erw-news-problem",
        )
    ]


def _suggestion_view(item: news.Item, res: news_suggest.Research | None) -> html.Div:
    rows = []
    for n, sg in enumerate(news_suggest.suggest(item, res)):
        if sg.action == news_suggest.NONE:
            rows.append(html.Div([html.Strong(sg.label + ". "), html.Span(sg.why)], className="erw-news-sg"))
            continue
        rows.append(
            html.Div(
                [
                    dbc.Button(
                        sg.label,
                        id={"type": "news-go", "id": item.item_id, "n": n},
                        n_clicks=0,
                        size="sm",
                        color="outline-primary",
                    ),
                    html.Span(sg.why),
                ],
                className="erw-news-sg",
            )
        )
    return html.Div([html.Div("Suggested updates", className="erw-label"), *rows], className="erw-news-sgs")


def item_view(item: news.Item, res: news_suggest.Research | None) -> html.Details:
    unread = item.read_at is None
    marks = list(item.summary.get("tone") or [])
    links: list[Any] = [
        html.A(
            [html.I(className="bi bi-box-arrow-up-right"), "Open the source"],
            href=item.url,
            target="_blank",
            rel="noopener noreferrer",
        )
    ]
    for other in item.detail.get("also") or []:
        links.append(
            html.A(
                [html.I(className="bi bi-box-arrow-up-right"), "The company's press release"],
                href=other.get("url"),
                target="_blank",
                rel="noopener noreferrer",
                title=other.get("headline") or "",
            )
        )
    source = "SEC EDGAR" if item.source == news.EDGAR else "Investor-relations site"
    if item.detail.get("also"):
        source += " and investor-relations site"
    dismissed = item.dismissed_at is not None
    return html.Details(
        [
            html.Summary(
                [
                    html.Span(className="erw-news-dot"),
                    html.Span(item.event_date, className="erw-news-date"),
                    html.Span(
                        item.label,
                        className=f"erw-news-kind erw-news-imp-{item.importance}",
                        title=ne.IMPORTANCE_LABEL.get(item.importance, ""),
                    ),
                    html.Span(item.headline, className="erw-news-headline"),
                    _tone_chip(marks),
                ],
                id={"type": "news-head", "id": item.item_id},
                n_clicks=0,
            ),
            html.Div(
                [
                    *_summary_view(item),
                    html.Div(
                        [
                            *links,
                            html.Small(
                                f"{source}{' · ' + item.form if item.form else ''}", className="erw-hint"
                            ),
                        ],
                        className="erw-news-links",
                    ),
                    _suggestion_view(item, res),
                    dbc.Button(
                        "Restore" if dismissed else "Dismiss",
                        id={"type": "news-restore" if dismissed else "news-dismiss", "id": item.item_id},
                        n_clicks=0,
                        size="sm",
                        color="link",
                        className="erw-news-dismiss",
                    ),
                ],
                className="erw-news-detail",
            ),
        ],
        id={"type": "news-item", "id": item.item_id},
        className="erw-news-item" + (" unread" if unread else "") + (" dismissed" if dismissed else ""),
    )


def _company_view(
    st: news.CompanyStatus, found: list[news.Item], res: news_suggest.Research | None, routine: bool
) -> html.Div:
    unread = sum(1 for i in found if i.read_at is None and i.major and i.dismissed_at is None)
    body: list[Any] = [item_view(i, res) for i in found]
    if not found:
        if st.ok:
            what = "No items" if routine else "No major news"
            body = [html.Small(f"{what} since {st.since}.", className="erw-hint")]
        # not ok, or never checked: the status sentence below says so; "no news" is never shown
    notes = [n for n in st.notes if n]
    return html.Div(
        [
            html.Div(
                [
                    html.Span(st.ticker, className="erw-tick"),
                    html.Span(st.name, className="erw-news-co-name"),
                    html.Span(st.why, className="erw-news-why"),
                    html.Span(f"{unread} unread", className="erw-news-unread") if unread else None,
                ],
                className="erw-news-co-head",
            ),
            html.Div(
                [html.I(className="bi bi-exclamation-triangle"), st.sentence()]
                if st.ok is False
                else st.sentence(),
                className="erw-news-co-status" + (" erw-news-problem" if st.ok is False else ""),
            ),
            *body,
            html.Details(
                [html.Summary("About this check"), html.Ul([html.Li(n) for n in notes])],
                className="erw-news-notes",
            )
            if notes
            else None,
        ],
        className="erw-news-co",
    )


def body_view(routine: bool = False, dismissed: bool = False) -> list[Any]:
    """The panel's list, from the database only."""
    factory = session_factory()
    states = news.statuses(factory)
    if not states:
        return [
            html.P(
                "No company is followed yet. A company is followed once it has a research run; add others "
                "to the watchlist above.",
                className="erw-hint",
            )
        ]
    found = news.items(factory, routine=routine, dismissed=dismissed)
    res = news_suggest.research(factory)
    by: dict[str, list[news.Item]] = {}
    for it in found:
        by.setdefault(it.ticker, []).append(it)

    def order(st: news.CompanyStatus) -> tuple[Any, ...]:
        mine = by.get(st.ticker) or []
        unread = any(i.read_at is None and i.major for i in mine)
        newest = max((i.event_date for i in mine), default="")
        return (not unread, st.ok is not False, -int(newest.replace("-", "") or 0), st.ticker)

    return [
        _company_view(st, by.get(st.ticker) or [], res.get(st.ticker), routine)
        for st in sorted(states, key=order)
    ]


def watch_view() -> list[Any]:
    return [
        html.Span(
            [
                c.ticker,
                html.Button(
                    "×",
                    id={"type": "news-unwatch", "t": c.ticker},
                    n_clicks=0,
                    className="erw-news-unwatch",
                    title=f"Remove {c.ticker} from the watchlist",
                ),
            ],
            className="erw-news-chip",
            title=c.name,
        )
        for c in news.tracked(session_factory())
        if c.watch
    ]


def badge_view() -> tuple[str, str, str, str, str]:
    """(badge text, badge class, button title, status line, status class)."""
    factory = session_factory()
    n = news.unread_count(factory)
    line, problem = news.status_line(factory)
    err = scheduler().error
    if err:
        line, problem = f"The news check could not run: {err}. {line}", True
    cls = "erw-news-badge" + (" has" if n else "") + (" problem" if problem else "")
    text = str(n) if n else ("!" if problem else "")
    title = f"{n} unread major news item{'s' if n != 1 else ''}. {line}"
    return text, cls, title, line, "erw-news-status" + (" erw-news-problem" if problem else "")


# ------------------------------------------------------------------ actions
def go(item_id: str, n: int) -> dict[str, Any]:
    """What pressing a suggestion does: {tab, run, stage, ticker, msg}. Only "update" changes anything
    (it creates the earnings-update run, as the Coverage page's button does)."""
    factory = session_factory()
    item = news.get_item(factory, item_id)
    if item is None:
        return {"msg": "That item is no longer in the list."}
    options = news_suggest.suggest(item, news_suggest.research(factory).get(item.ticker))
    if not 0 <= n < len(options):
        return {
            "msg": "That suggestion no longer applies: the research has changed since the list was drawn."
        }
    sg = options[n]
    if sg.action == news_suggest.STAGE:
        return {"tab": "research", "run": sg.run_id, "stage": str(sg.stage)}
    if sg.action == news_suggest.OPEN_RUN:
        return {"tab": "research", "run": sg.run_id}
    if sg.action == news_suggest.MNA:
        return {"tab": "mna"}
    if sg.action == news_suggest.START:
        return {"tab": "research", "ticker": sg.ticker}
    if sg.action == news_suggest.UPDATE:
        from app.components import update_notice
        from erw.services import coverage
        from erw.services import new_filings as nf

        co = coverage.company(factory, item.ticker)
        if co is None or co.master.run.run_id != sg.run_id:
            return {"msg": "The approved run has changed since the list was drawn: open Coverage to update."}
        nf.check_company(factory, co, fresh=False)  # the update flow acts on its own check of EDGAR
        run_id, msg = update_notice.created(sg.run_id)
        return {"tab": "research", "run": run_id, "msg": msg} if run_id else {"msg": msg}
    return {}


def _clicked() -> Any:
    """The pattern id that was really clicked (a component being drawn also fires, with no clicks)."""
    trig = ctx.triggered_id
    if not isinstance(trig, dict) or not ctx.triggered or not ctx.triggered[0].get("value"):
        return None
    return trig


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    from app.registry import TABS  # here, not at import: the registry imports the pages

    @app.callback(
        Output("news-badge", "children"),
        Output("news-badge", "className"),
        Output("news-open", "title"),
        Output("news-status", "children"),
        Output("news-status", "className"),
        Output("news-check", "disabled"),
        Output("news-fast", "disabled"),
        Output("news-done", "data"),
        Input("news-poll", "n_intervals"),
        Input("news-fast", "n_intervals"),
        Input("news-tick", "data"),
        Input("news-read", "data"),
        State("news-done", "data"),
    )
    def _status(_poll, _fast, _tick, _read, done):  # type: ignore[no-untyped-def]
        text, cls, title, line, line_cls = badge_view()
        busy = scheduler().busy()
        finished = str(news.last_run(session_factory()).get("finished") or "")
        return text, cls, title, line, line_cls, busy, not busy, (finished if finished != done else no_update)

    @app.callback(
        Output("news-panel", "is_open"),
        Input("news-open", "n_clicks"),
        State("news-panel", "is_open"),
        prevent_initial_call=True,
    )
    def _toggle(n, is_open):  # type: ignore[no-untyped-def]
        return (not is_open) if n else no_update

    @app.callback(
        Output("news-body", "children"),
        Output("news-watch-list", "children"),
        Input("news-panel", "is_open"),
        Input("news-tick", "data"),
        Input("news-done", "data"),
        Input("news-routine", "value"),
        Input("news-dismissed", "value"),
    )
    def _render(is_open, _tick, _done, routine, dismissed):  # type: ignore[no-untyped-def]
        if not is_open:
            return no_update, no_update
        return body_view(bool(routine), bool(dismissed)), watch_view()

    @app.callback(
        Output("news-tick", "data"),
        Output("news-watch-msg", "children"),
        Output("news-watch-input", "value"),
        Input("news-check", "n_clicks"),
        Input("news-watch-add", "n_clicks"),
        Input("news-watch-input", "n_submit"),
        Input("news-readall", "n_clicks"),
        Input({"type": "news-unwatch", "t": ALL}, "n_clicks"),
        Input({"type": "news-dismiss", "id": ALL}, "n_clicks"),
        Input({"type": "news-restore", "id": ALL}, "n_clicks"),
        State("news-watch-input", "value"),
        prevent_initial_call=True,
    )
    def _act(_check, _add, _submit, _readall, _unwatch, _dismiss, _restore, typed):  # type: ignore[no-untyped-def]
        factory = session_factory()
        trig = ctx.triggered_id
        if trig == "news-check":
            started = scheduler().check_now()
            return time.time(), ("" if started else "A check is already running."), no_update
        if trig in ("news-watch-add", "news-watch-input"):
            added, msg = news.watch_add(factory, typed)
            if added:
                scheduler().check_now()  # read the new company's news straight away
                msg += " Reading it now."
            return time.time(), msg, ("" if added else no_update)
        if trig == "news-readall":
            news.mark_read(factory)
            return time.time(), no_update, no_update
        clicked = _clicked()
        if clicked is None:
            return no_update, no_update, no_update
        if clicked["type"] == "news-unwatch":
            news.watch_remove(factory, clicked["t"])
            return time.time(), f"{clicked['t']} removed from the watchlist.", no_update
        news.dismiss(factory, clicked["id"], undo=clicked["type"] == "news-restore")
        return time.time(), no_update, no_update

    @app.callback(
        Output("news-freq-note", "title"),
        Input("news-freq", "value"),
        prevent_initial_call=True,
    )
    def _freq(value):  # type: ignore[no-untyped-def]
        return f"Saved: {news.set_frequency(session_factory(), value)}"

    @app.callback(
        Output("news-read", "data"),
        Input({"type": "news-head", "id": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def _read(_clicks):  # type: ignore[no-untyped-def]
        clicked = _clicked()
        if clicked is None:
            return no_update
        return time.time() if news.mark_read(session_factory(), [clicked["id"]]) else no_update

    @app.callback(
        Output({"type": "news-item", "id": MATCH}, "className"),
        Input({"type": "news-head", "id": MATCH}, "n_clicks"),
        State({"type": "news-item", "id": MATCH}, "className"),
        prevent_initial_call=True,
    )
    def _seen(n, cls):  # type: ignore[no-untyped-def]
        return (cls or "").replace(" unread", "") if n else no_update

    @app.callback(
        Output("research-find", "options", allow_duplicate=True),
        Output("research-find", "value", allow_duplicate=True),
        Output("research-stage-tabs", "value", allow_duplicate=True),
        Output("research-new", "is_open", allow_duplicate=True),
        Output("research-ticker", "value", allow_duplicate=True),
        Output("app-tabs", "value", allow_duplicate=True),
        *[Output(f"nav-{t.id}", "className", allow_duplicate=True) for t in TABS],
        Output("news-panel", "is_open", allow_duplicate=True),
        Output("news-go-msg", "children"),
        Input({"type": "news-go", "id": ALL, "n": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def _go(_clicks):  # type: ignore[no-untyped-def]
        keep = [no_update] * len(TABS)
        clicked = _clicked()
        if clicked is None:
            return (no_update,) * 6 + (*keep, no_update, no_update)
        did = go(clicked["id"], int(clicked["n"]))
        tab = did.get("tab")
        msg = did.get("msg") or ""
        if not tab:
            return (no_update,) * 6 + (*keep, no_update, msg)
        from app.pages import research

        nav = ["erw-nav-link active" if t.id == tab else "erw-nav-link" for t in TABS]
        run = did.get("run")
        return (
            research._find_options() if run else no_update,
            run or no_update,
            did.get("stage") or no_update,
            True if did.get("ticker") else no_update,
            did.get("ticker") or no_update,
            tab,
            *nav,
            False,
            msg,
        )
