"""Site Lab tab (blueprint 1.3, 1.4, 2.2 H): improvement backlog, feedback log, methodology notes,
agent metrics, and the buy-side vs sell-side explainer. UI only; rules live in
erw.services.site_lab."""

from __future__ import annotations

from typing import Any

from dash import Input, Output, State, callback_context, dash_table, dcc, html, no_update

from app.services import session_factory
from erw.config import settings
from erw.domain import site_lab as content
from erw.domain.site_lab import (
    BACKLOG_KINDS,
    BACKLOG_PRIORITIES,
    BACKLOG_STATUSES,
    EVAL_METRICS,
    OVERRIDE_ALERT_THRESHOLD,
    REASON_LABELS,
    STAGE_NAMES,
)
from erw.services.site_lab import BACKLOG_FIELDS, SiteLabService, slugify


def service() -> SiteLabService:
    return SiteLabService(session_factory(), analyst=settings().analyst)


P = "site_lab"  # id prefix, keeps component ids unique across the app

_STAGE_OPTIONS = [{"label": f"{n}. {name}", "value": n} for n, name in STAGE_NAMES.items()]
_REASON_OPTIONS = [{"label": label, "value": code} for code, label in REASON_LABELS.items()]


def _opts(values) -> list[dict]:
    return [{"label": v.replace("_", " "), "value": v} for v in values]


def _field(label: str, component) -> html.Div:
    return html.Div(
        [html.Label(label, className="site-lab-label"), component],
        style={"display": "inline-block", "marginRight": "12px", "verticalAlign": "top"},
    )


_TABLE_STYLE = dict(
    style_table={"overflowX": "auto"},
    style_cell={
        "textAlign": "left",
        "whiteSpace": "normal",
        "height": "auto",
        "fontFamily": "inherit",
        "fontSize": "14px",
        "padding": "6px",
    },
    style_header={"fontWeight": "600"},
    page_size=20,
)


# ------------------------------------------------------------------ layouts
def _backlog_tab() -> html.Div:
    return html.Div(
        [
            html.P(
                "Ideas, bugs and requests for improving the site. "
                "Link each to a GitHub Issue when it is picked up."
            ),
            html.Div(
                [
                    _field("Title", dcc.Input(id=f"{P}-bl-title", type="text", style={"width": "320px"})),
                    _field(
                        "Kind",
                        dcc.Dropdown(
                            id=f"{P}-bl-kind",
                            options=_opts(BACKLOG_KINDS),
                            value="idea",
                            clearable=False,
                            style={"width": "120px"},
                        ),
                    ),
                    _field(
                        "Priority",
                        dcc.Dropdown(
                            id=f"{P}-bl-priority",
                            options=_opts(BACKLOG_PRIORITIES),
                            value="P2",
                            clearable=False,
                            style={"width": "90px"},
                        ),
                    ),
                    _field(
                        "Stage",
                        dcc.Dropdown(id=f"{P}-bl-stage", options=_STAGE_OPTIONS, style={"width": "220px"}),
                    ),
                    _field(
                        "GitHub Issue", dcc.Input(id=f"{P}-bl-issue", type="text", placeholder="#12 or URL")
                    ),
                    html.Button("Add", id=f"{P}-bl-add", n_clicks=0, style={"marginTop": "22px"}),
                ]
            ),
            html.Div(id=f"{P}-bl-msg", style={"margin": "8px 0"}),
            dash_table.DataTable(
                id=f"{P}-bl-table",
                columns=[
                    {"name": "Title", "id": "title"},
                    {"name": "Kind", "id": "kind", "presentation": "dropdown"},
                    {"name": "Status", "id": "status", "presentation": "dropdown"},
                    {"name": "Priority", "id": "priority", "presentation": "dropdown"},
                    {"name": "Stage", "id": "stage", "type": "numeric"},
                    {"name": "GitHub Issue", "id": "github_issue"},
                    {"name": "Notes", "id": "notes"},
                    {"name": "Updated", "id": "updated_at", "editable": False},
                ],
                editable=True,
                dropdown={
                    "kind": {"options": _opts(BACKLOG_KINDS), "clearable": False},
                    "status": {"options": _opts(BACKLOG_STATUSES), "clearable": False},
                    "priority": {"options": _opts(BACKLOG_PRIORITIES), "clearable": False},
                },
                sort_action="native",
                filter_action="native",
                **_TABLE_STYLE,
            ),
        ]
    )


def _feedback_tab() -> html.Div:
    return html.Div(
        [
            html.P(
                "Every review-gate decision on an AI proposal is logged here automatically by the "
                "research workflow. Tag each override with a reason code and the minutes it cost you; "
                "those feed the agent metrics."
            ),
            html.Div(
                [
                    dcc.Checklist(
                        id=f"{P}-fb-overrides-only",
                        options=[{"label": " Overrides only", "value": "yes"}],
                        value=["yes"],
                        inline=True,
                        style={"display": "inline-block", "marginRight": "16px"},
                    ),
                    html.Button("Refresh", id=f"{P}-fb-refresh", n_clicks=0),
                ]
            ),
            html.Div(id=f"{P}-fb-msg", style={"margin": "8px 0"}),
            dash_table.DataTable(
                id=f"{P}-fb-table",
                columns=[
                    {"name": "When", "id": "decided_at", "editable": False},
                    {"name": "Stage", "id": "stage", "editable": False},
                    {"name": "Agent", "id": "agent_id", "editable": False},
                    {"name": "Decision", "id": "decision", "editable": False},
                    {"name": "Reason code", "id": "reason_code", "presentation": "dropdown"},
                    {"name": "Minutes", "id": "minutes_spent", "type": "numeric"},
                    {"name": "Note", "id": "note", "editable": False},
                    {"name": "Run", "id": "run_id", "editable": False},
                ],
                editable=True,
                dropdown={"reason_code": {"options": _REASON_OPTIONS}},
                sort_action="native",
                filter_action="native",
                style_data_conditional=[
                    {
                        "if": {"filter_query": "{decision} = rejected"},
                        "backgroundColor": "rgba(220, 53, 69, 0.08)",
                    },
                ],
                **_TABLE_STYLE,
            ),
        ]
    )


def _methodology_tab() -> html.Div:
    return html.Div(
        [
            html.P(
                "How the site computes things. Every save creates a new version; older versions are kept."
            ),
            html.Div(
                [
                    _field(
                        "Note",
                        dcc.Dropdown(
                            id=f"{P}-md-select", style={"width": "300px"}, placeholder="Choose a note"
                        ),
                    ),
                    html.Button("New note", id=f"{P}-md-new", n_clicks=0, style={"marginTop": "22px"}),
                ]
            ),
            html.Div(
                [
                    _field("Slug", dcc.Input(id=f"{P}-md-slug", type="text", placeholder="e.g. wacc")),
                    _field("Title", dcc.Input(id=f"{P}-md-title", type="text", style={"width": "320px"})),
                ],
                style={"marginTop": "8px"},
            ),
            dcc.Textarea(
                id=f"{P}-md-body",
                style={"width": "100%", "height": "260px", "marginTop": "8px", "fontFamily": "inherit"},
            ),
            html.Div(
                [
                    _field(
                        "What changed", dcc.Input(id=f"{P}-md-change", type="text", style={"width": "420px"})
                    ),
                    html.Button(
                        "Save new version", id=f"{P}-md-save", n_clicks=0, style={"marginTop": "22px"}
                    ),
                ]
            ),
            html.Div(id=f"{P}-md-msg", style={"margin": "8px 0"}),
            html.H4("Version history"),
            dash_table.DataTable(
                id=f"{P}-md-history",
                columns=[
                    {"name": n, "id": i}
                    for n, i in [
                        ("Version", "version"),
                        ("Title", "title"),
                        ("What changed", "change_note"),
                        ("Saved", "created_at"),
                    ]
                ],
                **_TABLE_STYLE,
            ),
        ]
    )


def _metrics_tab() -> html.Div:
    return html.Div(
        [
            html.P(
                f"Override rate = (edited + rejected + sent back) / all decided AI proposals. "
                f"Rows above {OVERRIDE_ALERT_THRESHOLD:.0%} are highlighted for investigation."
            ),
            html.Div(
                [
                    _field(
                        "Group by",
                        dcc.Checklist(
                            id=f"{P}-mx-groupby",
                            options=[
                                {"label": " Agent", "value": "agent"},
                                {"label": " Stage", "value": "stage"},
                                {"label": " Month", "value": "month"},
                            ],
                            value=["agent"],
                            inline=True,
                        ),
                    ),
                    html.Button("Refresh", id=f"{P}-mx-refresh", n_clicks=0, style={"marginTop": "22px"}),
                ]
            ),
            html.H4("Override rate"),
            dash_table.DataTable(
                id=f"{P}-mx-override",
                style_data_conditional=[
                    {"if": {"filter_query": "{alert} = yes"}, "backgroundColor": "rgba(255, 193, 7, 0.18)"}
                ],
                **_TABLE_STYLE,
            ),
            html.H4("Overrides by reason"),
            dash_table.DataTable(id=f"{P}-mx-reasons", **_TABLE_STYLE),
            html.H4("Evaluation scorecard (latest run vs MVP target)"),
            dash_table.DataTable(
                id=f"{P}-mx-eval",
                style_data_conditional=[
                    {
                        "if": {"filter_query": "{meets_target} = no"},
                        "backgroundColor": "rgba(220, 53, 69, 0.08)",
                    }
                ],
                **_TABLE_STYLE,
            ),
            html.Details(
                [
                    html.Summary("Log an evaluation result"),
                    html.Div(
                        [
                            _field(
                                "Agent",
                                dcc.Input(
                                    id=f"{P}-ev-agent", type="text", placeholder="e.g. filing_reviewer"
                                ),
                            ),
                            _field(
                                "Metric",
                                dcc.Dropdown(
                                    id=f"{P}-ev-metric",
                                    style={"width": "260px"},
                                    options=[
                                        {"label": m["label"], "value": k} for k, m in EVAL_METRICS.items()
                                    ],
                                ),
                            ),
                            _field(
                                "Value",
                                dcc.Input(id=f"{P}-ev-value", type="number", placeholder="0.97 = 97%"),
                            ),
                            _field(
                                "Sample size",
                                dcc.Input(id=f"{P}-ev-n", type="number", min=0, style={"width": "90px"}),
                            ),
                            _field(
                                "Prompt version",
                                dcc.Input(id=f"{P}-ev-prompt", type="text", placeholder="e.g. v3"),
                            ),
                            _field("Model", dcc.Input(id=f"{P}-ev-model", type="text")),
                            html.Button("Log", id=f"{P}-ev-add", n_clicks=0, style={"marginTop": "22px"}),
                        ],
                        style={"marginTop": "8px"},
                    ),
                    html.Div(id=f"{P}-ev-msg", style={"margin": "8px 0"}),
                ],
                style={"marginTop": "12px"},
            ),
            html.H4("Metric definitions"),
            html.Ul([html.Li([html.B(m["label"]), f": {m['definition']}"]) for m in EVAL_METRICS.values()]),
        ]
    )


def _explainer_tab() -> html.Div:
    def table(header, rows):
        return html.Table(
            [html.Thead(html.Tr([html.Th(h) for h in header]))]
            + [html.Tbody([html.Tr([html.Td(c) for c in row]) for row in rows])],
            className="table table-sm table-striped site-lab-explainer",
            style={"borderCollapse": "collapse", "width": "100%"},
        )

    return html.Div(
        [
            html.P(content.EXPLAINER_INTRO),
            html.H4("How the two sides differ"),
            table(["", "Sell-side", "Buy-side"], content.EXPLAINER_TABLE),
            html.H4("How each stage changes, and how this site supports it"),
            table(["Stage", "Sell-side framing", "Buy-side framing"], content.EXPLAINER_STAGES),
            html.P(content.PERSONAL_USE_NOTE, style={"marginTop": "12px", "fontStyle": "italic"}),
            html.H4("Sources"),
            html.Ul(
                [html.Li(html.A(name, href=url, target="_blank")) for name, url in content.EXPLAINER_SOURCES]
            ),
        ]
    )


def build_layout() -> html.Div:
    return html.Div(
        [
            html.H2("Site Lab"),
            html.P(
                "Improve the workbench: backlog, analyst feedback, methodology and agent quality.",
                className="erw-page-sub",
            ),
            dcc.Tabs(
                id=f"{P}-tabs",
                mobile_breakpoint=0,
                value="backlog",
                children=[
                    dcc.Tab(label="Backlog", value="backlog", children=_backlog_tab()),
                    dcc.Tab(label="Feedback log", value="feedback", children=_feedback_tab()),
                    dcc.Tab(label="Methodology", value="methodology", children=_methodology_tab()),
                    dcc.Tab(label="Agent metrics", value="metrics", children=_metrics_tab()),
                    dcc.Tab(label="Buy-side vs sell-side", value="explainer", children=_explainer_tab()),
                ],
            ),
        ],
        id=P,
    )


# ---------------------------------------------------------------- callbacks
def _triggered() -> str:
    ctx = callback_context
    return ctx.triggered[0]["prop_id"].split(".")[0] if ctx.triggered else ""


def _changed_rows(
    data: list[dict], previous: list[dict] | None, fields: tuple[str, ...]
) -> list[tuple[dict, dict]]:
    """Pairs of (row, changed fields) between two DataTable states, matched by id."""
    if not previous:
        return []
    before = {r["id"]: r for r in previous}
    out = []
    for row in data:
        old = before.get(row["id"])
        if old is None:
            continue
        diff = {f: row.get(f) for f in fields if row.get(f) != old.get(f)}
        if diff:
            out.append((row, diff))
    return out


def _columns(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [{"name": c.replace("_", " ").capitalize(), "id": c} for c in (rows[0] if rows else {})]


def layout() -> html.Div:
    return build_layout()


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    service().seed_if_empty()

    @app.callback(
        Output(f"{P}-bl-table", "data"),
        Output(f"{P}-bl-msg", "children"),
        Output(f"{P}-bl-title", "value"),
        Input(f"{P}-tabs", "value"),
        Input(f"{P}-bl-add", "n_clicks"),
        Input(f"{P}-bl-table", "data_timestamp"),
        State(f"{P}-bl-title", "value"),
        State(f"{P}-bl-kind", "value"),
        State(f"{P}-bl-priority", "value"),
        State(f"{P}-bl-stage", "value"),
        State(f"{P}-bl-issue", "value"),
        State(f"{P}-bl-table", "data"),
        State(f"{P}-bl-table", "data_previous"),
    )
    def backlog(_tab, _clicks, _ts, title, kind, priority, stage, issue, data, previous):  # type: ignore[no-untyped-def]
        svc = service()
        trigger = _triggered()
        msg, new_title = "", no_update
        try:
            if trigger == f"{P}-bl-add":
                svc.add_backlog_item(title or "", kind, priority, stage, issue or None)
                msg, new_title = "Added.", ""
            elif trigger == f"{P}-bl-table":
                for row, diff in _changed_rows(data or [], previous, BACKLOG_FIELDS):
                    svc.update_backlog_item(row["id"], **diff)
                    msg = f"Saved: {row['title']}"
        except ValueError as exc:
            msg = f"Not saved: {exc}"
        return svc.list_backlog(), msg, new_title

    @app.callback(
        Output(f"{P}-fb-table", "data"),
        Output(f"{P}-fb-msg", "children"),
        Input(f"{P}-tabs", "value"),
        Input(f"{P}-fb-refresh", "n_clicks"),
        Input(f"{P}-fb-overrides-only", "value"),
        Input(f"{P}-fb-table", "data_timestamp"),
        State(f"{P}-fb-table", "data"),
        State(f"{P}-fb-table", "data_previous"),
    )
    def feedback(_tab, _r, overrides_only, _ts, data, previous):  # type: ignore[no-untyped-def]
        svc = service()
        msg = ""
        if _triggered() == f"{P}-fb-table":
            try:
                for row, _diff in _changed_rows(data or [], previous, ("reason_code", "minutes_spent")):
                    svc.annotate_feedback(row["id"], row.get("reason_code"), row.get("minutes_spent"))
                    msg = "Saved."
            except (ValueError, TypeError) as exc:
                msg = f"Not saved: {exc}"
        return svc.list_feedback(overrides_only=bool(overrides_only)), msg

    @app.callback(
        Output(f"{P}-md-select", "options"),
        Output(f"{P}-md-select", "value"),
        Output(f"{P}-md-msg", "children"),
        Input(f"{P}-tabs", "value"),
        Input(f"{P}-md-save", "n_clicks"),
        Input(f"{P}-md-new", "n_clicks"),
        State(f"{P}-md-select", "value"),
        State(f"{P}-md-slug", "value"),
        State(f"{P}-md-title", "value"),
        State(f"{P}-md-body", "value"),
        State(f"{P}-md-change", "value"),
    )
    def methodology_save(_tab, _save, _new, selected, slug, title, body, change):  # type: ignore[no-untyped-def]
        svc = service()
        trigger = _triggered()
        msg, value = "", selected
        if trigger == f"{P}-md-new":
            value = None
        elif trigger == f"{P}-md-save":
            try:
                version = svc.save_methodology(slug or "", title or "", body or "", change or "")
                value = slugify(slug or "")
                msg = f"Saved as version {version}."
            except ValueError as exc:
                msg = f"Not saved: {exc}"
        options = [{"label": n["title"], "value": n["slug"]} for n in svc.list_methodology()]
        return options, value, msg

    @app.callback(
        Output(f"{P}-md-slug", "value"),
        Output(f"{P}-md-title", "value"),
        Output(f"{P}-md-body", "value"),
        Output(f"{P}-md-change", "value"),
        Output(f"{P}-md-history", "data"),
        Input(f"{P}-md-select", "value"),
        Input(f"{P}-md-msg", "children"),
    )
    def methodology_show(slug, _msg):  # type: ignore[no-untyped-def]
        if not slug:
            return "", "", "", "", []
        history = service().methodology_history(slug)
        if not history:
            return slug, "", "", "", []
        latest = history[0]
        return latest["slug"], latest["title"], latest["body"], "", history

    @app.callback(
        Output(f"{P}-mx-override", "data"),
        Output(f"{P}-mx-override", "columns"),
        Output(f"{P}-mx-reasons", "data"),
        Output(f"{P}-mx-reasons", "columns"),
        Output(f"{P}-mx-eval", "data"),
        Output(f"{P}-mx-eval", "columns"),
        Output(f"{P}-ev-msg", "children"),
        Input(f"{P}-tabs", "value"),
        Input(f"{P}-mx-refresh", "n_clicks"),
        Input(f"{P}-mx-groupby", "value"),
        Input(f"{P}-ev-add", "n_clicks"),
        State(f"{P}-ev-agent", "value"),
        State(f"{P}-ev-metric", "value"),
        State(f"{P}-ev-value", "value"),
        State(f"{P}-ev-n", "value"),
        State(f"{P}-ev-prompt", "value"),
        State(f"{P}-ev-model", "value"),
    )
    def agent_metrics(_tab, _r, groupby, _add, agent, metric, value, n, prompt, model):  # type: ignore[no-untyped-def]
        svc = service()
        msg = ""
        if _triggered() == f"{P}-ev-add":
            if not agent or not metric or value is None:
                msg = "Agent, metric and value are required."
            else:
                svc.record_eval(agent, metric, value, prompt or "", model or "", n)
                msg = "Logged."
        o = svc.override_table(groupby or ["agent"])
        r = svc.reason_table()
        e = svc.eval_table()
        return o, _columns(o), r, _columns(r), e, _columns(e), msg
