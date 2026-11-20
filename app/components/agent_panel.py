"""Agent panel contents (blueprint 3): run the stage agent, review its proposals row by row.

``body(stage)`` is what ``stage_panel.agent_panel_body`` shows. Per proposal (``proposal_cards``):

* claim-type chip, field, status, confidence, the proposed value, the agent's rationale;
* evidence: filing / URL links open the source; ``stageN:...`` references jump to that stage's tab;
  a proposal without evidence is flagged;
* Accept, Reject (one-click reason codes, optional note) and Edit (current vs proposed, with plain inputs
  for numbers / text, a small table for lists of records, one line per item for plain lists, JSON only as
  a fallback). No proposal ids to type.

Above the list: filters (claim type, field, status, missing evidence) and bulk accept / reject on the
filtered set (accepting assumptions / judgments / AI drafts in bulk needs the "I have reviewed them"
tick), the agent's last run (when, inputs used, "Re-run suggested" when upstream changed), what you have
overridden before ("learn from overrides"), and the disabled "Ask the agent" box (needs an AI provider).

Row decisions write ``pid("agent-tick", stage)``; the stage callback in app/pages/research.py listens to
it and re-renders the stage, so payload, gate and proposals stay in step. Decisions go through
``StageWorkflow.decide_proposal`` (feedback log and review events unchanged).
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, MATCH, Input, Output, State, ctx, dcc, html, no_update

from app.components.stage_panel import CLAIM_LABEL, pid
from erw.agents.llm import DisabledProvider, provider
from erw.domain.models import ClaimType, Decision, Proposal, ReasonCode, StageId, StageOutput
from erw.services import agent_runs as ar
from erw.services.stale import WorkflowError

# stage-callback actions this panel adds, and the old ones it replaces (see app/pages/research.py)
ACTIONS = ["bulk-accept", "bulk-reject"]
REPLACED = ("decide", "accept-all")
REASONS = [(r.value, ar.REASON_LABELS[r.value]) for r in ReasonCode]
TYPE_FILTERS = [
    ("all", "All claim types"),
    ("facts", "Facts (reported, guidance, consensus)"),
    ("judgments", "Assumptions, judgments, AI drafts"),
    *[(c.value, CLAIM_LABEL.get(c, c.value)) for c in ClaimType],
]
STATUS_FILTERS = [("pending", "Pending"), ("decided", "Decided"), ("all", "All")]


def _act(stage: Any, proposal_id: str, act: str, arg: str = "") -> dict[str, Any]:
    return {"type": "prop-act", "stage": int(stage), "pid": proposal_id, "act": act, "arg": arg}


def _edit_id(stage: Any, proposal_id: str, key: str) -> dict[str, Any]:
    return {"type": "prop-edit", "stage": int(stage), "pid": proposal_id, "k": key}


# ------------------------------------------------------------------ pure helpers (tested)
def get_path(payload: dict[str, Any], path: str) -> Any:
    """Current value at a proposal's target path (``facts[]`` -> the whole ``facts`` list)."""
    node: Any = payload
    for key in path.replace("[]", "").split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def _scalar(v: Any) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def editor_kind(value: Any) -> str:
    """scalar | record (dict of plain values) | records (list of such dicts) | lines (list of plain) | json"""
    if _scalar(value):
        return "scalar"
    if isinstance(value, dict) and all(_scalar(v) for v in value.values()):
        return "record"
    if (
        isinstance(value, list)
        and value
        and all(isinstance(r, dict) and all(_scalar(v) for v in r.values()) for r in value)
    ):
        return "records"
    if isinstance(value, list) and all(_scalar(v) for v in value):
        return "lines"
    return "json"


def _coerce(text: Any, like: Any) -> Any:
    """Typed value from an input, typed like the proposed value it replaces."""
    if isinstance(like, bool):
        return str(text).strip().lower() in ("1", "true", "yes", "y")
    if isinstance(like, (int, float)) and not isinstance(like, bool):
        if text is None or str(text).strip() == "":
            return None
        try:
            f = float(str(text).replace(",", "").replace("$", "").replace("%", ""))
        except ValueError as exc:
            raise WorkflowError(f"'{text}' is not a number.") from exc
        return int(f) if isinstance(like, int) and f.is_integer() else f
    if like is None and isinstance(text, str):
        try:
            return json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return text
    return "" if text is None else text


def edited_value(proposed: Any, fields: dict[str, Any]) -> Any:
    """Rebuild a value from the inline editor's fields (keys as written by ``editor``)."""
    kind = editor_kind(proposed)
    if kind == "scalar":
        return _coerce(fields.get("value"), proposed)
    if kind == "record":
        return {k: _coerce(fields.get(k, v), v) for k, v in proposed.items()}
    if kind == "records":
        cols = list(dict.fromkeys(c for r in proposed for c in r))
        out = []
        for i, row in enumerate(proposed):
            new = {c: _coerce(fields.get(f"{i}:{c}", row.get(c)), row.get(c)) for c in cols}
            if any(v not in (None, "") for v in new.values()):
                out.append(new)
        return out
    if kind == "lines":
        like = proposed[0] if proposed else ""
        return [_coerce(x.strip(), like) for x in str(fields.get("lines", "")).splitlines() if x.strip()]
    try:
        return json.loads(fields.get("json") or "null")
    except json.JSONDecodeError as exc:
        raise WorkflowError(f"Edited value is not valid JSON: {exc}") from exc


def stage_refs(p: Proposal) -> list[int]:
    """Stages a proposal cites (``stageN:...`` in its value's object_refs or its evidence refs)."""
    texts: list[str] = [e.ref for e in p.evidence]
    v = p.proposed_value
    if isinstance(v, dict):
        texts += [str(x) for x in v.get("object_refs") or []]
    out = []
    for t in texts:
        if t.startswith("stage") and ":" in t and t[5:6].isdigit():
            n = int(t[5:6])
            if n not in out:
                out.append(n)
    return out


def short(value: Any, n: int = 220) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= n else text[: n - 1] + "…"


def _label(key: str) -> str:
    """``source_type`` -> ``Source type``: field names as words."""
    text = key.replace("_", " ").strip()
    return text[:1].upper() + text[1:]


SHORT_TEXT = 160  # longer text opens with "more" instead of being cut off


def _hidden(key: str) -> bool:
    """Bookkeeping keys (item_id, source_id, ref, ...) the app needs but a reviewer doesn't read.
    They stay in the stored value, the hover tooltip and the Edit box."""
    return key in ("id", "ref") or key.endswith("_id")


def _shown(value: dict[str, Any]) -> list[tuple[str, Any]]:
    return [(k, v) for k, v in value.items() if not _hidden(k) and v not in (None, "", [], {})]


def _inline(value: Any) -> str:
    """One value as plain text: lists joined with commas, records as ``Key: value · ...``."""
    if isinstance(value, dict):
        return " · ".join(f"{_label(k)}: {_inline(v)}" for k, v in _shown(value))
    if isinstance(value, list):
        return ", ".join(_inline(v) for v in value)
    return str(value)


def _text(text: str) -> Any:
    """Short text as is; long text shows its start and expands to the whole thing on click."""
    if len(text) <= SHORT_TEXT:
        return text
    cut = text[:SHORT_TEXT].rsplit(" ", 1)[0]
    return html.Details(
        [html.Summary([cut, "… ", html.Span("more", className="erw-ap-more")]), html.Div(text)],
        className="erw-ap-long",
    )


def value_view(value: Any) -> html.Div:
    """A proposed value as readable fields instead of raw JSON: a record becomes label/value rows,
    a list of records (such as ``sources``) folds into a dropdown, long text expands on click."""
    if not isinstance(value, dict):
        return html.Div(short(value), className="erw-ap-value", title=short(value, 3000))
    rows: list[Any] = []
    for key, v in _shown(value):
        if isinstance(v, list) and any(isinstance(x, dict) for x in v):
            noun = key.replace("_", " ") if len(v) != 1 else key.replace("_", " ").rstrip("s")
            shown: Any = html.Details(
                [
                    html.Summary(f"Show {len(v)} {noun}"),
                    html.Ol([html.Li(_inline(x)) for x in v], className="erw-ap-fields-list"),
                ],
                className="erw-ap-sources",
            )
        else:
            shown = _text(_inline(v))
        rows += [html.Dt(_label(key)), html.Dd(shown)]
    return html.Dl(rows, className="erw-ap-fields", title=short(value, 3000))


# ------------------------------------------------------------------ layout
def _btn(kind: str, stage: StageId, label: str, icon: str, color: str = "outline-secondary") -> dbc.Button:
    return dbc.Button(
        [html.I(className=f"bi {icon}"), label], id=pid(kind, stage), n_clicks=0, color=color, size="sm"
    )


def body(stage: StageId) -> list[Any]:
    llm = provider()
    reason = DisabledProvider.reason() if not llm.available else ""
    return [
        dcc.Store(id=pid("agent-tick", stage), data=None),
        html.Div(
            [
                _btn("run-agent", stage, "Run agent", "bi-play-fill", "primary"),
                html.Div(id=pid("agent-history", stage), className="erw-ap-history"),
            ],
            className="erw-ap-top",
        ),
        html.Div(id=pid("agent-learn", stage), className="erw-ap-learn"),
        html.Div(
            [
                dbc.Select(
                    id=pid("flt-type", stage),
                    options=[{"label": lbl, "value": v} for v, lbl in TYPE_FILTERS],
                    value="all",
                    size="sm",
                ),
                dbc.Select(
                    id=pid("flt-field", stage),
                    options=[{"label": "All fields", "value": "all"}],
                    value="all",
                    size="sm",
                ),
                dbc.Select(
                    id=pid("flt-status", stage),
                    options=[{"label": lbl, "value": v} for v, lbl in STATUS_FILTERS],
                    value="pending",
                    size="sm",
                ),
                dbc.Checklist(
                    id=pid("flt-missing", stage),
                    options=[{"label": "Missing evidence only", "value": "missing"}],
                    value=[],
                    switch=True,
                    className="erw-ap-switch",
                ),
            ],
            className="erw-ap-filters",
        ),
        html.Div(
            [
                html.Span("On the filtered list:", className="erw-muted"),
                _btn("bulk-accept", stage, "Accept all shown", "bi-check2-all", "outline-success"),
                _btn("bulk-reject", stage, "Reject all shown", "bi-x-lg", "outline-danger"),
                dbc.Select(
                    id=pid("bulk-reason", stage),
                    options=[{"label": f"Reason: {lbl}", "value": v} for v, lbl in REASONS],
                    value="other",
                    size="sm",
                    className="erw-ap-reason",
                ),
                dbc.Checklist(
                    id=pid("bulk-confirm", stage),
                    options=[{"label": "I have reviewed the assumptions / judgments", "value": "ok"}],
                    value=[],
                    className="erw-ap-confirm",
                ),
            ],
            className="erw-ap-bulk",
        ),
        html.Div(id=pid("proposals", stage), className="erw-ap-list"),
        html.Details(
            [
                html.Summary([html.I(className="bi bi-chat-dots me-1"), "Ask the agent"]),
                dbc.Textarea(
                    placeholder="e.g. Why this peer? Re-propose margins using management guidance.",
                    disabled=not llm.available,
                    rows=2,
                    className="mt-2",
                ),
                dbc.Button("Ask", size="sm", color="secondary", disabled=True, className="mt-2"),
                html.Small(reason, className="erw-hint d-block mt-1"),
            ],
            className="erw-ap-ask",
        ),
    ]


def _evidence(p: Proposal, stage: StageId) -> list[Any]:
    items: list[Any] = []
    for e in p.evidence[:5]:
        label = f"{e.source_type} {e.ref}".strip() or "source"
        link = e.page if (e.page or "").startswith("http") else (e.ref if e.ref.startswith("http") else "")
        title = " · ".join(x for x in (e.locator, e.quote[:200]) if x)
        items.append(
            html.A(
                [html.I(className="bi bi-box-arrow-up-right me-1"), label],
                href=link,
                target="_blank",
                title=title,
                className="erw-ap-ev",
            )
            if link
            else html.Span(label, title=title, className="erw-ap-ev")
        )
    if len(p.evidence) > 5:
        items.append(html.Span(f"+{len(p.evidence) - 5} more", className="erw-muted"))
    for n in stage_refs(p):
        items.append(
            html.Button(
                [html.I(className="bi bi-crosshair me-1"), f"Open Stage {n}"],
                id={"type": "prop-goto", "stage": int(stage), "pid": p.proposal_id, "to": n},
                n_clicks=0,
                className="erw-ap-goto",
            )
        )
    if not p.evidence and not stage_refs(p):
        items.append(
            html.Span(
                [html.I(className="bi bi-exclamation-triangle me-1"), "No evidence"], className="erw-ap-noev"
            )
        )
    return items


def editor(stage: StageId, p: Proposal, current: Any) -> html.Details:
    v = p.proposed_value
    kind = editor_kind(v)
    sid = p.proposal_id
    if kind == "scalar":
        fields: Any = dbc.Input(
            id=_edit_id(stage, sid, "value"), value="" if v is None else str(v), size="sm"
        )
    elif kind == "record":
        fields = html.Div(
            [
                html.Div(
                    [
                        html.Label(k, className="erw-label"),
                        dbc.Input(id=_edit_id(stage, sid, k), value="" if x is None else str(x), size="sm"),
                    ],
                    className="erw-ap-field",
                )
                for k, x in v.items()
            ],
            className="erw-ap-record",
        )
    elif kind == "records":
        cols = list(dict.fromkeys(c for r in v for c in r))
        fields = html.Div(
            html.Table(
                [
                    html.Thead(html.Tr([html.Th(c) for c in cols])),
                    html.Tbody(
                        [
                            html.Tr(
                                [
                                    html.Td(
                                        dbc.Input(
                                            id=_edit_id(stage, sid, f"{i}:{c}"),
                                            value="" if r.get(c) is None else str(r.get(c)),
                                            size="sm",
                                        )
                                    )
                                    for c in cols
                                ]
                            )
                            for i, r in enumerate(v[:40])
                        ]
                    ),
                ],
                className="table table-sm erw-ap-table",
            ),
            className="table-responsive",
        )
    elif kind == "lines":
        fields = dbc.Textarea(
            id=_edit_id(stage, sid, "lines"),
            value="\n".join("" if x is None else str(x) for x in v),
            rows=min(8, max(2, len(v))),
        )
    else:
        fields = dbc.Textarea(
            id=_edit_id(stage, sid, "json"),
            value=json.dumps(v, indent=2, default=str),
            rows=8,
            className="erw-code",
        )
    return html.Details(
        [
            html.Summary(
                [html.I(className="bi bi-pencil me-1"), "Edit"], className="btn btn-sm btn-outline-secondary"
            ),
            html.Div(
                [
                    html.Div(
                        [
                            html.Span("Current", className="erw-label"),
                            html.Div(
                                short(current, 300) if current not in (None, "", [], {}) else "(empty)",
                                className="erw-ap-current",
                            ),
                        ],
                        className="erw-ap-cur",
                    ),
                    html.Div([html.Span("Your value", className="erw-label"), fields]),
                    dbc.Button(
                        [html.I(className="bi bi-check2"), "Save edit"],
                        id=_act(stage, sid, "edit"),
                        n_clicks=0,
                        size="sm",
                        color="primary",
                        className="mt-2",
                    ),
                ],
                className="erw-ap-editor",
            ),
        ],
        className="erw-ap-edit",
    )


def card(stage: StageId, p: Proposal, payload: dict[str, Any]) -> html.Div:
    ct = p.claim_type
    status = p.decision.value if p.decision else "pending"
    head = html.Div(
        [
            html.Span(CLAIM_LABEL.get(ct, ct.value), className=f"erw-claim erw-claim-{ct.value}"),
            html.Code(p.target_path, className="erw-ap-field-name"),
            html.Span(status, className=f"erw-ap-status erw-ap-{status}"),
            html.Span(f"confidence {p.confidence:.0%}", className="erw-muted")
            if p.confidence is not None
            else None,
            html.Span(p.agent_id, className="erw-muted erw-ap-agent"),
        ],
        className="erw-ap-head",
    )
    value = value_view(
        p.proposed_value
        if p.decision is None
        else (p.final_value if p.final_value is not None else p.proposed_value)
    )
    rationale = html.Div(p.rationale, className="erw-ap-why") if p.rationale else None
    actions = None
    if p.decision is None:
        actions = html.Div(
            [
                dbc.Button(
                    [html.I(className="bi bi-check2"), "Accept"],
                    id=_act(stage, p.proposal_id, "accept"),
                    n_clicks=0,
                    size="sm",
                    color="success",
                ),
                dbc.DropdownMenu(
                    label="Reject",
                    color="outline-danger",
                    size="sm",
                    children=[dbc.DropdownMenuItem("Why reject?", header=True)]
                    + [
                        dbc.DropdownMenuItem(label, id=_act(stage, p.proposal_id, "reject", code), n_clicks=0)
                        for code, label in REASONS
                    ],
                ),
                editor(stage, p, get_path(payload, p.target_path)),
                dbc.Input(
                    id={"type": "prop-note", "stage": int(stage), "pid": p.proposal_id},
                    placeholder="Note (optional)",
                    size="sm",
                    className="erw-ap-note",
                ),
            ],
            className="erw-ap-actions",
        )
    return html.Div(
        [head, value, rationale, html.Div(_evidence(p, stage), className="erw-ap-evs"), actions],
        className="erw-ap-card" + ("" if p.evidence or stage_refs(p) else " erw-ap-card-noev"),
        id=f"prop-{p.proposal_id}",
    )


def filters_from(flt_type: Any, flt_field: Any, flt_status: Any, flt_missing: Any) -> ar.Filters:
    return ar.Filters(
        claim_type=flt_type or "all",
        field=flt_field or "all",
        status=flt_status or "pending",
        missing_evidence="missing" in (flt_missing or []),
    )


def proposal_cards(stage: StageId, current: StageOutput | None, f: ar.Filters) -> Any:
    if current is None or not current.proposals:
        return html.Div(
            [html.I(className="bi bi-inbox"), html.Div("No proposals yet. Press Run agent.")],
            className="erw-empty",
            style={"padding": "20px 8px"},
        )
    shown = ar.filter_proposals(current.proposals, f)
    pending = sum(1 for p in current.proposals if p.decision is None)
    summary = html.Div(
        f"Showing {len(shown)} of {len(current.proposals)} proposals · {pending} pending",
        className="erw-muted erw-ap-count",
    )
    if not shown:
        return [summary, html.Div("No proposals match these filters.", className="erw-muted mt-2")]
    return [summary, *[card(stage, p, current.payload) for p in shown]]


def field_options(current: StageOutput | None) -> list[dict[str, str]]:
    fields = sorted({ar.field_of(p.target_path) for p in (current.proposals if current else [])})
    return [{"label": "All fields", "value": "all"}, *[{"label": f, "value": f} for f in fields]]


def history_view(wf: Any, run_id: str, stage: StageId) -> Any:
    info = ar.last_run(wf, run_id, stage)
    if info is None:
        return html.Span("Not run yet for this stage.", className="erw-muted")
    parts: list[Any] = [
        html.Span(
            f"Last run {info.ran_at:%Y-%m-%d %H:%M} UTC · {info.agent_id} · {info.proposals} "
            f"proposal{'s' if info.proposals != 1 else ''}",
            className="erw-muted",
        ),
        html.Span(
            f" · built on {len(info.upstream_output_ids)} approved earlier "
            f"stage{'s' if len(info.upstream_output_ids) != 1 else ''}",
            className="erw-muted",
            title=", ".join(info.upstream_output_ids),
        ),
    ]
    if info.suppressed:
        parts.append(
            html.Span(
                f" · {len(info.suppressed)} skipped (rejected before)",
                className="erw-muted",
                title=short(info.suppressed, 600),
            )
        )
    if ar.rerun_suggested(wf, run_id, stage, info):
        parts.append(
            html.Span(
                [html.I(className="bi bi-arrow-repeat me-1"), "Re-run suggested: an earlier stage changed"],
                className="erw-ap-rerun",
            )
        )
    notes = [html.Li(n) for n in info.notes]
    return html.Div([html.Div(parts), html.Ul(notes, className="erw-ap-notes") if notes else None])


def learn_view(wf: Any, stage: StageId) -> Any:
    stats = [s for s in ar.override_stats(wf, stage) if s.overridden][:3]
    if not stats:
        return None
    return html.Div(
        [
            html.I(className="bi bi-mortarboard me-1"),
            "From your past decisions: ",
            *[html.Span(s.sentence() + ". ", className="erw-ap-learn-item") for s in stats],
        ],
        title="Values you rejected before for this company are skipped on the next run.",
    )


# ------------------------------------------------------------------ callbacks
def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    from app.services import workflow  # late: opens the database

    @app.callback(
        Output(pid("agent-tick", MATCH), "data"),
        Input({"type": "prop-act", "stage": MATCH, "pid": ALL, "act": ALL, "arg": ALL}, "n_clicks"),
        State({"type": "prop-edit", "stage": MATCH, "pid": ALL, "k": ALL}, "value"),
        State({"type": "prop-note", "stage": MATCH, "pid": ALL}, "value"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _row(_clicks, _edits, _notes, run_id):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered or not ctx.triggered[0].get("value") or not run_id:
            return no_update
        stage, sid, act, arg = StageId(trig["stage"]), trig["pid"], trig["act"], trig["arg"]
        edit_fields = {s["id"]["k"]: s.get("value") for s in ctx.states_list[0] if s["id"]["pid"] == sid}
        note = next((s.get("value") or "" for s in ctx.states_list[1] if s["id"]["pid"] == sid), "")
        wf = workflow()
        try:
            cur = wf.current(run_id, stage)
            prop = next((p for p in (cur.proposals if cur else []) if p.proposal_id == sid), None)
            if prop is None:
                raise WorkflowError("That proposal is no longer on the draft.")
            if act == "accept":
                wf.decide_proposal(run_id, stage, sid, Decision.ACCEPTED, note=note)
                msg = f"Accepted {prop.target_path}."
            elif act == "reject":
                wf.decide_proposal(
                    run_id, stage, sid, Decision.REJECTED, reason_code=ReasonCode(arg or "other"), note=note
                )
                msg = f"Rejected {prop.target_path} ({ar.REASON_LABELS.get(arg, arg)})."
            else:
                value = edited_value(prop.proposed_value, edit_fields)
                wf.decide_proposal(
                    run_id,
                    stage,
                    sid,
                    Decision.EDITED,
                    edited_value=value,
                    reason_code=ReasonCode.OTHER,
                    note=note,
                )
                msg = f"Saved your edit of {prop.target_path}."
            return {"ok": True, "msg": msg, "n": ctx.triggered[0]["value"], "pid": sid, "act": act}
        except (WorkflowError, ValueError) as exc:
            return {"ok": False, "msg": str(exc), "pid": sid, "act": act}

    @app.callback(
        Output("research-stage-tabs", "value", allow_duplicate=True),
        Input({"type": "prop-goto", "stage": ALL, "pid": ALL, "to": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def _goto(_clicks):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered or not ctx.triggered[0].get("value"):
            return no_update
        return str(trig["to"])
