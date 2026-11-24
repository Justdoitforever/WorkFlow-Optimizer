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

Fast review (``erw.services.verify`` / ``erw.services.triage``): "Accept verified" accepts, after a
confirmation listing them, every pending ``reported_fact`` whose figures all equal SEC XBRL companyfacts
(see erw/services/verify.py for how matching works); each card shows its check (differences listed); the
pending list is grouped into "Needs your judgment", "Check numbers", "Low impact" and "Matches SEC XBRL",
most material first; keys j / k move, a accepts, r rejects (1-5 picks the reason), e edits
(app/assets/review_keys.js).

Row decisions go through ``StageWorkflow.decide_proposal`` (feedback log and review events unchanged).
The row callback sends the list back without the decided card and writes ``pid("agent-tick", stage)``;
the stage callback in app/pages/research.py listens to that and brings the payload, the gate and the
message in step.

Speed (docs/perf/README.md, "Accept, Reject and Remove"): the cards are on the page only while the panel
is open (``list_for``, ``_draw_list``), and the list is sent as the difference from what the browser
shows (app/components/delta.py; its signature is kept in ``pid("sent", stage)``). The clicked card shows
"saving" at once (app/assets/decide.js).
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, MATCH, Input, Output, State, ctx, dcc, html, no_update

from app.components import delta
from app.components.stage_panel import CLAIM_LABEL, pid
from erw.agents.llm import DisabledProvider, provider
from erw.domain.models import ClaimType, Decision, Proposal, ReasonCode, StageId, StageOutput
from erw.services import agent_runs as ar
from erw.services import triage as tr
from erw.services import verify as vf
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
# Stages whose form writes the output box as you type: a decision there keeps what you typed but had not
# saved (dress rehearsal 2: accepting a Stage 1 proposal redrew the form and lost the edits). Other stages'
# output boxes are edited as raw JSON and saved with Save draft.
KEEP_UNSAVED = {StageId.BRIEF}


def unsaved_payload(stage: StageId, payload_text: Any, saved: StageOutput | None) -> dict[str, Any] | None:
    """The stage's output as shown in the browser, when it differs from the saved draft and should be
    kept before a decision redraws the form; None otherwise (nothing typed, not a draft, unreadable)."""
    if stage not in KEEP_UNSAVED or saved is None or saved.status.value != "draft":
        return None
    try:
        shown = json.loads(payload_text) if isinstance(payload_text, str) and payload_text.strip() else None
    except json.JSONDecodeError:
        return None
    if not isinstance(shown, dict) or not shown or shown == (saved.payload or {}):
        return None
    return shown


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
    if isinstance(value, dict) and all(_scalar(v) for k, v in value.items() if not _hidden(k)):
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
    if kind == "record":  # bookkeeping keys (``_claims``, ids) are kept as proposed
        return {k: v if not _scalar(v) else _coerce(fields.get(k, v), v) for k, v in proposed.items()}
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
    return key in ("id", "ref") or key.endswith("_id") or key.startswith("_")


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
                dbc.Button(
                    [html.I(className="bi bi-patch-check"), "Accept verified"],
                    id=pid("verified-open", stage),
                    n_clicks=0,
                    color="success",
                    size="sm",
                    disabled=True,
                    title="Accept every pending reported fact whose figures all equal SEC XBRL companyfacts "
                    "(you confirm the list first)",
                ),
                html.Span(
                    "Keys: j / k move · a accept · r reject (1–5 reason) · e edit",
                    className="erw-muted erw-ap-keys",
                ),
            ],
            className="erw-ap-fast",
        ),
        dcc.Store(id=pid("verified-ids", stage), data=[]),
        dbc.Modal(
            [
                dbc.ModalHeader(dbc.ModalTitle("Accept figures that match SEC XBRL")),
                dbc.ModalBody(id=pid("verified-summary", stage)),
                dbc.ModalFooter(
                    [
                        dbc.Button("Cancel", id=pid("verified-cancel", stage), n_clicks=0, color="link"),
                        dbc.Button(
                            [html.I(className="bi bi-check2-all"), "Accept these"],
                            id=pid("verified-confirm", stage),
                            n_clicks=0,
                            color="success",
                        ),
                    ]
                ),
            ],
            id=pid("verified-modal", stage),
            is_open=False,
            size="lg",
            scrollable=True,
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


def editor(stage: StageId, p: Proposal, current: Any, is_open: bool = False) -> html.Details:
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
                        dbc.Textarea(id=_edit_id(stage, sid, k), value=str(x), rows=8)
                        if isinstance(x, str) and len(x) > 160
                        else dbc.Input(
                            id=_edit_id(stage, sid, k), value="" if x is None else str(x), size="sm"
                        ),
                    ],
                    className="erw-ap-field",
                )
                for k, x in v.items()
                if _scalar(x)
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
        open=is_open,
    )


def lazy_editor(stage: StageId, p: Proposal) -> html.Div:
    """An Edit button; the editor itself is built on the first click (``_open_editor``). Building every
    card's editor up front was most of the panel's weight (a 184-row fact list is ~2,400 inputs)."""
    key = {"stage": int(stage), "pid": p.proposal_id}
    return html.Div(
        [
            dbc.Button(
                [html.I(className="bi bi-pencil"), "Edit"],
                id={"type": "prop-edit-open", **key},
                n_clicks=0,
                size="sm",
                color="outline-secondary",
                className="erw-ap-edit-open",
            ),
            html.Div(id={"type": "prop-editor", **key}),
        ],
        className="erw-ap-edit-lazy",
    )


CHECK_ICON = {
    "verified": "bi-patch-check-fill",
    "differs": "bi-exclamation-diamond-fill",
    "partial": "bi-patch-question",
    "unchecked": "bi-dash-circle",
}


def check_view(chk: vf.ProposalCheck | None) -> Any:
    """The SEC XBRL check under a card: one line, plus the figures that differ or can't be checked."""
    if chk is None:
        return None
    line = html.Div(
        [html.I(className=f"bi {CHECK_ICON.get(chk.status, 'bi-dash-circle')} me-1"), chk.summary()],
        className="erw-ap-check-line",
    )
    problems = sorted(chk.problems, key=lambda f: f.status != "differs")
    items = [html.Li(f.sentence(), className=f"erw-ap-check-{f.status}") for f in problems[:8]]
    if len(problems) > 8:
        items.append(html.Li(f"+{len(problems) - 8} more", className="erw-muted"))
    detail = html.Ul(items, className="erw-ap-check-list") if items and chk.facts else None
    return html.Div([line, detail], className=f"erw-ap-check erw-ap-check-{chk.status}")


def card(
    stage: StageId,
    p: Proposal,
    payload: dict[str, Any],
    check: vf.ProposalCheck | None = None,
    why: list[str] | None = None,
) -> html.Div:
    ct = p.claim_type
    status = p.decision.value if p.decision else "pending"
    head = html.Div(
        [
            html.Span(CLAIM_LABEL.get(ct, ct.value), className=f"erw-claim erw-claim-{ct.value}"),
            html.Code(p.target_path, className="erw-ap-field-name"),
            html.Span(status, className=f"erw-ap-status erw-ap-{status}"),
            *[html.Span(w, className="erw-ap-why-chip") for w in (why or [])],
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
                lazy_editor(stage, p),
                dbc.Input(
                    id={"type": "prop-note", "stage": int(stage), "pid": p.proposal_id},
                    placeholder="Note (optional)",
                    size="sm",
                    className="erw-ap-note",
                ),
            ],
            # app/assets/decide.js marks this holder "saving" the moment a decision is clicked
            className="erw-ap-actions",
        )
    return html.Div(
        [
            head,
            value,
            rationale,
            check_view(check),
            html.Div(_evidence(p, stage), className="erw-ap-evs"),
            actions,
        ],
        className="erw-ap-card"
        + ("" if p.evidence or stage_refs(p) else " erw-ap-card-noev")
        + (f" erw-ap-card-{check.status}" if check is not None else "")
        + (" erw-ap-card-pending" if p.decision is None else ""),
        id=f"prop-{p.proposal_id}",
    )


def filters_from(flt_type: Any, flt_field: Any, flt_status: Any, flt_missing: Any) -> ar.Filters:
    return ar.Filters(
        claim_type=flt_type or "all",
        field=flt_field or "all",
        status=flt_status or "pending",
        missing_evidence="missing" in (flt_missing or []),
    )


def status_line(st: vf.ReviewStatus) -> Any:
    """ "X of Y done: V verified against SEC XBRL, R reviewed by you" with a two-part progress bar."""
    if not st.total:
        return None
    pct = lambda n: f"{100 * n / st.total:.1f}%"  # noqa: E731
    return html.Div(
        [
            html.Div(
                [
                    html.Div(className="erw-ap-prog-ver", style={"width": pct(st.verified)}),
                    html.Div(className="erw-ap-prog-rev", style={"width": pct(st.reviewed)}),
                ],
                className="erw-ap-prog",
                title=st.sentence(),
            ),
            html.Span(
                [
                    html.B(f"{st.done} of {st.total}"),
                    " done · ",
                    html.Span(f"{st.verified} verified against SEC XBRL", className="erw-ap-st-ver"),
                    " · ",
                    html.Span(f"{st.reviewed} reviewed by you", className="erw-ap-st-rev"),
                    f" · {st.pending} waiting",
                ]
            ),
        ],
        className="erw-ap-status-line",
    )


def _group(stage: StageId, key: str, items: list[tr.Triage], payload: dict[str, Any], is_open: bool) -> Any:
    _k, label, hint = next(g for g in tr.GROUPS if g[0] == key)
    return html.Details(
        [
            html.Summary(
                [
                    html.Span(label, className="erw-ap-group-title"),
                    html.Span(str(len(items)), className="erw-ap-group-n"),
                    html.Span(hint, className="erw-muted erw-ap-group-hint"),
                ]
            ),
            *[card(stage, t.proposal, payload, t.check, t.reasons) for t in items],
        ],
        open=is_open,
        className=f"erw-ap-group erw-ap-group-{key}",
    )


def proposal_cards(stage: StageId, current: StageOutput | None, f: ar.Filters, wf: Any = None) -> Any:
    if current is None or not current.proposals:
        return html.Div(
            [html.I(className="bi bi-inbox"), html.Div("No proposals yet. Press Run agent.")],
            className="erw-empty",
            style={"padding": "20px 8px"},
        )
    shown = ar.filter_proposals(current.proposals, f)
    pending = sum(1 for p in current.proposals if p.decision is None)
    checks = vf.check_all(current.proposals)
    st = vf.review_status(wf, current) if wf is not None else None
    ready = len(vf.verified_pending(current, checks))
    summary = html.Div(
        [
            status_line(st) if st is not None else None,
            html.Div(
                f"Showing {len(shown)} of {len(current.proposals)} proposals · {pending} pending"
                + (f" · {ready} match SEC XBRL and can be accepted with “Accept verified”" if ready else ""),
                className="erw-muted erw-ap-count",
            ),
        ]
    )
    if not shown:
        return [summary, html.Div("No proposals match these filters.", className="erw-muted mt-2")]
    groups = tr.triage_all(shown, current.payload, checks)
    pending_left = sum(len(v) for k, v in groups.items() if k != "verified")
    out: list[Any] = [summary]
    for key, _label, _hint in tr.GROUPS:
        if groups[key]:
            # open what needs a person; low impact opens when nothing else is waiting
            is_open = key in ("judgment", "check") or (
                key == "low" and not groups["judgment"] + groups["check"]
            )
            is_open = is_open or (key == "verified" and not pending_left)
            out.append(_group(stage, key, groups[key], current.payload, is_open))
    decided = [p for p in shown if p.decision is not None]
    if decided:
        out.append(html.Div("Decided", className="erw-ap-decided-title") if len(out) > 1 else None)
        out += [card(stage, p, current.payload, checks.get(p.proposal_id)) for p in decided]
    return out


def closed_list() -> Any:
    """What the proposal list holds while the agent panel is closed: nothing to draw. The cards are drawn
    when the panel opens (``_draw_list``). A closed panel's cards were about half of everything the page
    had on screen, and the browser re-checks every component on screen after every action."""
    return html.Div(className="erw-ap-closed")


def list_for(
    stage: StageId, current: StageOutput | None, f: ar.Filters, wf: Any, is_open: Any, sent: Any
) -> tuple[Any, str]:
    """(what to send for ``pid("proposals")``, the signature for ``pid("sent")``): the cards when the panel
    is open, as the difference from what the browser shows (app/components/delta.py); the empty holder
    when it is closed. Every callback that writes the list goes through here."""
    children = proposal_cards(stage, current, f, wf) if is_open else closed_list()
    return delta.changes(sent, children if isinstance(children, list) else [children])


def verified_summary(current: StageOutput, props: list[Proposal], checks: dict[str, vf.ProposalCheck]) -> Any:
    """What the confirmation lists: how many, how many figures, and one line per proposal."""
    figures = sum(len(checks[p.proposal_id].facts) for p in props)
    left = sum(1 for p in current.proposals if p.decision is None) - len(props)
    rows = [
        html.Tr(
            [
                html.Td(p.rationale.split(" from XBRL")[0].split(":")[0][:80] or p.target_path),
                html.Td(str(len(checks[p.proposal_id].facts)), className="text-end"),
            ]
        )
        for p in props
    ]
    return [
        html.P(
            [
                html.B(f"{len(props)} proposal{'s' if len(props) != 1 else ''}"),
                f" ({figures:,} figures) are reported facts whose every figure equals the value SEC "
                "companyfacts holds for the same concept, period and unit, within rounding. "
                f"{left} other pending proposal{'s' if left != 1 else ''} stay for you to review.",
            ]
        ),
        html.P(
            "Each is recorded as your decision, with the note “" + vf.VERIFIED_NOTE + "”.",
            className="erw-muted",
        ),
        html.Div(
            html.Table(
                [
                    html.Thead(html.Tr([html.Th("Proposal"), html.Th("Figures", className="text-end")])),
                    html.Tbody(rows),
                ],
                className="table table-sm",
            ),
            className="erw-ap-ver-table",
        ),
    ]


def field_options(current: StageOutput | None) -> list[dict[str, str]]:
    fields = sorted({ar.field_of(p.target_path) for p in (current.proposals if current else [])})
    return [{"label": "All fields", "value": "all"}, *[{"label": f, "value": f} for f in fields]]


def history_view(wf: Any, run_id: str, stage: StageId) -> Any:
    info = ar.last_run(wf, run_id, stage)
    if info is None:
        new_docs = docs_notice(wf, run_id, stage)  # an approved version made by hand, then new documents
        return html.Div(
            [
                html.Span("Not run yet for this stage.", className="erw-muted"),
                *(
                    [
                        html.Span(
                            [html.I(className="bi bi-file-earmark-plus me-1"), new_docs],
                            className="erw-ap-rerun",
                        )
                    ]
                    if new_docs
                    else []
                ),
            ]
        )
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
    new_docs = docs_notice(wf, run_id, stage)
    if new_docs:
        parts.append(
            html.Span([html.I(className="bi bi-file-earmark-plus me-1"), new_docs], className="erw-ap-rerun")
        )
    notes = [html.Li(n) for n in info.notes]
    return html.Div([html.Div(parts), html.Ul(notes, className="erw-ap-notes") if notes else None])


def docs_notice(wf: Any, run_id: str, stage: StageId) -> str:
    """'N new documents since this version ... re-run the agent' (erw.services.doc_flow), or ""."""
    try:
        from erw.services import doc_flow

        seen = doc_flow.last_seen(wf, run_id, stage)
        return doc_flow.notice(doc_flow.new_since(run_id, int(stage), seen)) if seen else ""
    except Exception:  # noqa: BLE001 - the notice is a hint; the panel works without it
        return ""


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

    filter_states = [State(pid(f"flt-{k}", MATCH), "value") for k in ("type", "field", "status", "missing")]

    @app.callback(
        Output(pid("agent-tick", MATCH), "data"),
        Output(pid("proposals", MATCH), "children", allow_duplicate=True),
        Output(pid("sent", MATCH), "data", allow_duplicate=True),
        Input({"type": "prop-act", "stage": MATCH, "pid": ALL, "act": ALL, "arg": ALL}, "n_clicks"),
        State({"type": "prop-edit", "stage": MATCH, "pid": ALL, "k": ALL}, "value"),
        State({"type": "prop-note", "stage": MATCH, "pid": ALL}, "value"),
        State("research-run", "value"),
        *filter_states,
        State(pid("agent-open", MATCH), "data"),
        State(pid("sent", MATCH), "data"),
        State(pid("payload", MATCH), "value"),
        State(pid("shown-run", MATCH), "data"),
        prevent_initial_call=True,
    )
    def _row(_clicks, _edits, _notes, run_id, *more):  # type: ignore[no-untyped-def]
        *flt, panel_open, sent, payload_text, shown_run = more
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered or not ctx.triggered[0].get("value") or not run_id:
            return no_update, no_update, no_update
        stage, sid, act, arg = StageId(trig["stage"]), trig["pid"], trig["act"], trig["arg"]
        edit_fields = {s["id"]["k"]: s.get("value") for s in ctx.states_list[0] if s["id"]["pid"] == sid}
        note = next((s.get("value") or "" for s in ctx.states_list[1] if s["id"]["pid"] == sid), "")
        wf = workflow()
        try:
            cur = wf.current(run_id, stage)
            prop = next((p for p in (cur.proposals if cur else []) if p.proposal_id == sid), None)
            if prop is None:
                raise WorkflowError("That proposal is no longer on the draft.")
            kept = ""
            typed = unsaved_payload(stage, payload_text, cur) if shown_run == run_id else None
            if typed is not None and act != "reject":
                wf.update_draft(run_id, stage, typed)  # what you typed first, the decision on top of it
                kept = " Your unsaved edits were saved first."
            if act == "accept":
                out = wf.decide_proposal(run_id, stage, sid, Decision.ACCEPTED, note=note)
                msg = f"Accepted {prop.target_path}."
            elif act == "reject":
                out = wf.decide_proposal(
                    run_id, stage, sid, Decision.REJECTED, reason_code=ReasonCode(arg or "other"), note=note
                )
                msg = f"Rejected {prop.target_path} ({ar.REASON_LABELS.get(arg, arg)})."
            else:
                value = edited_value(prop.proposed_value, edit_fields)
                out = wf.decide_proposal(
                    run_id,
                    stage,
                    sid,
                    Decision.EDITED,
                    edited_value=value,
                    reason_code=ReasonCode.OTHER,
                    note=note,
                )
                msg = f"Saved your edit of {prop.target_path}."
            # The list without the decided card goes back in this same answer, so the card leaves one
            # round trip after the click; the tick then has the stage callback bring the payload, the
            # gate and the message in step (app/pages/research.py), with nothing left to change here.
            cards, sig = list_for(stage, out, filters_from(*flt), wf, panel_open, sent)
            # "listed": this answer already carries the list, so the stage callback leaves it alone
            tick = {
                "ok": True,
                "msg": msg + kept,
                "n": ctx.triggered[0]["value"],
                "pid": sid,
                "act": act,
                "listed": True,
            }
            return tick, cards, sig
        except (WorkflowError, ValueError) as exc:
            return {"ok": False, "msg": str(exc), "pid": sid, "act": act}, no_update, no_update

    @app.callback(
        Output(pid("proposals", MATCH), "children", allow_duplicate=True),
        Output(pid("sent", MATCH), "data", allow_duplicate=True),
        Input(pid("agent-open", MATCH), "data"),
        State("research-run", "value"),
        *filter_states,
        State(pid("sent", MATCH), "data"),
        State(pid("proposals", MATCH), "id"),
        prevent_initial_call=True,
    )
    def _draw_list(is_open, run_id, *more):  # type: ignore[no-untyped-def]
        """The panel was opened or closed: draw its cards, or take them off the page."""
        *flt, sent, proposals_id = more
        stage = StageId(int(proposals_id["stage"]))
        wf = workflow()
        cur = wf.current(run_id, stage) if run_id and is_open else None
        return list_for(stage, cur, filters_from(*flt), wf, is_open, sent)

    @app.callback(
        Output({"type": "prop-editor", "stage": MATCH, "pid": MATCH}, "children"),
        Output({"type": "prop-edit-open", "stage": MATCH, "pid": MATCH}, "style"),
        Input({"type": "prop-edit-open", "stage": MATCH, "pid": MATCH}, "n_clicks"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _open_editor(n, run_id):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not n or not run_id or not isinstance(trig, dict):
            return no_update, no_update
        stage = StageId(int(trig["stage"]))
        cur = workflow().current(run_id, stage)
        prop = next((p for p in (cur.proposals if cur else []) if p.proposal_id == trig["pid"]), None)
        if cur is None or prop is None:
            return html.Span("That proposal is no longer on the draft.", className="erw-muted"), no_update
        return editor(stage, prop, get_path(cur.payload, prop.target_path), is_open=True), {"display": "none"}

    @app.callback(
        Output(pid("verified-open", MATCH), "children"),
        Output(pid("verified-open", MATCH), "disabled"),
        Input(pid("sent", MATCH), "data"),  # the list's signature, not the list (see agent_dropdown)
        State("research-run", "value"),
        State(pid("proposals", MATCH), "id"),
    )
    def _verified_count(_sent, run_id, proposals_id):  # type: ignore[no-untyped-def]
        n = 0
        if run_id and proposals_id:
            cur = workflow().current(run_id, StageId(int(proposals_id["stage"])))
            if cur is not None and any(p.decision is None for p in cur.proposals):
                n = len(vf.verified_pending(cur, vf.check_all(cur.proposals)))
        return [html.I(className="bi bi-patch-check"), f"Accept verified ({n})"], n == 0

    @app.callback(
        Output(pid("verified-modal", MATCH), "is_open"),
        Output(pid("verified-summary", MATCH), "children"),
        Output(pid("verified-ids", MATCH), "data"),
        Output(pid("agent-tick", MATCH), "data", allow_duplicate=True),
        Input(pid("verified-open", MATCH), "n_clicks"),
        Input(pid("verified-confirm", MATCH), "n_clicks"),
        Input(pid("verified-cancel", MATCH), "n_clicks"),
        State(pid("verified-ids", MATCH), "data"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _verified(_open, _confirm, _cancel, ids, run_id):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered or not ctx.triggered[0].get("value") or not run_id:
            return no_update, no_update, no_update, no_update
        stage, kind = StageId(int(trig["stage"])), trig["type"].removeprefix("stage-")
        if kind == "verified-cancel":
            return False, no_update, [], no_update
        wf = workflow()
        if kind == "verified-open":
            cur = wf.current(run_id, stage)
            checks = vf.check_all(cur.proposals) if cur else {}
            props = vf.verified_pending(cur, checks)
            if cur is None or not props:
                body = html.P("No pending proposal matches SEC XBRL in full. Nothing to accept in bulk.")
                return True, body, [], no_update
            return True, verified_summary(cur, props, checks), [p.proposal_id for p in props], no_update
        try:
            accepted, skipped = vf.accept_verified(wf, run_id, stage, list(ids or []))
            msg = f"Accepted {accepted} proposal(s) whose figures all match SEC XBRL."
            if skipped:
                msg += f" {len(skipped)} no longer matched or were already decided, and stay for you."
            tick = {
                "ok": True,
                "msg": msg,
                "n": ctx.triggered[0]["value"],
                "pid": "",
                "act": "accept-verified",
            }
        except (WorkflowError, ValueError) as exc:
            tick = {"ok": False, "msg": str(exc), "pid": "", "act": "accept-verified"}
        return False, no_update, [], tick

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
