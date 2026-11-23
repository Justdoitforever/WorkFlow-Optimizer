"""Generic stage workspace (blueprint 2.2 B, "same frame for all six stages").

    +------------------------------------------------------------------------------+
    | Stage title, summary, chips          [Agent · N pending v]      STATUS  vN    |
    |   (collapsible) AGENT PANEL: run agent, proposals + evidence, decisions      |
    +------------------------------------------------------------------------------+
    | WORK AREA (full width): stage form/page, or the stage output as JSON         |
    | table editor · version history                                               |
    +------------------------------------------------------------------------------+
    | ADD INPUTS: chat, documents, URLs, manual data  |  inputs added so far       |
    +------------------------------------------------------------------------------+
    | WHAT THIS STAGE BUILDS ON (collapsed): approved earlier stages + overrides     |
    +------------------------------------------------------------------------------+
    | NEXT STEP (stays in view): state | the one next step | Approve stage          |
    |   approval checklist (opens) · more actions: note, send back, edit approved  |
    +------------------------------------------------------------------------------+

The agent panel's contents come from ``agent_panel_body(stage)``; ``panel()`` only decides where it sits
(a collapse attached to the stage header, opened by the Agent button; open/closed is kept per stage in
``pid("agent-open")``, see app/components/agent_dropdown.py).

Stage work can swap in a richer work area for its stage later; component ids and service calls stay
the same.
"""

from __future__ import annotations

from typing import Any

import dash_bootstrap_components as dbc
from dash import dcc, html

from app.components.stage_info import info_pills
from erw.domain.models import ClaimType, StageId, StageOutput, Status
from erw.domain.stages import STAGES

STATUS_LABEL = {
    "not_started": "Not started",
    Status.DRAFT: "Draft",
    Status.IN_REVIEW: "In review",
    Status.SENT_BACK: "Sent back",
    Status.APPROVED: "Approved",
    Status.STALE: "Stale",
    Status.SUPERSEDED: "Superseded",
}
CLAIM_LABEL = {
    ClaimType.REPORTED_FACT: "Fact",
    ClaimType.GUIDANCE: "Guidance",
    ClaimType.CONSENSUS: "Consensus",
    ClaimType.ANALYST_ASSUMPTION: "Assumption",
    ClaimType.ANALYST_JUDGMENT: "Judgment",
    ClaimType.AI_GENERATED: "AI draft",
}
ACTIONS = [
    "new-draft",
    "save",
    "add-input",
    "run-agent",
    "accept-all",
    "decide",
    "submit",
    "approve",
    "send-back",
    "edit-approved",
    "reapprove",
    "approve-up",  # approve the earlier stage this one is waiting for, from here
]


def pid(kind: str, stage: Any) -> dict[str, Any]:
    return {"type": f"stage-{kind}", "stage": stage if not isinstance(stage, StageId) else int(stage)}


def _btn(kind: str, stage: StageId, label: str, icon: str, color: str = "outline-secondary") -> dbc.Button:
    return dbc.Button(
        [html.I(className=f"bi {icon}"), label],
        id=pid(kind, stage),
        n_clicks=0,
        color=color,
        size="sm",
        className=f"erw-act-{kind}",  # the next-step bar shows or hides its buttons by this name
    )


def _card(title: str, icon: str, children: list[Any], count: Any = None) -> html.Div:
    head: list[Any] = [html.I(className=f"bi {icon}"), title]
    if count is not None:
        head.append(html.Span(count, className="erw-count"))
    return html.Div([html.Div(head, className="erw-card-title"), *children], className="erw-card")


def agent_panel_body(stage: StageId) -> list[Any]:
    """Contents of the agent panel (run agent, proposals with evidence, decisions). ``panel()`` places
    it in the collapsible under the stage header; the contents live in app/components/agent_panel.py."""
    from app.components import agent_panel  # late: agent_panel imports this module

    return agent_panel.body(stage)


def agent_dropdown(stage: StageId) -> tuple[Any, Any]:
    """(toggle button for the stage header, collapsible agent panel shown under the header)."""
    toggle = dbc.Button(
        [
            html.I(className="bi bi-stars"),
            "Agent",
            html.Span("0 pending", id=pid("agent-count", stage), className="erw-agent-count"),
            html.I(className="bi bi-chevron-down erw-agent-chevron"),
        ],
        id=pid("agent-toggle", stage),
        n_clicks=0,
        color="outline-secondary",
        size="sm",
        className="erw-agent-toggle",
        title="Show or hide the agent panel: run the agent and decide on its proposals",
    )
    body = dbc.Collapse(
        html.Div(
            [
                html.Div(
                    [
                        html.I(className="bi bi-stars"),
                        "Agent panel",
                        html.Span(
                            "Accept or edit a suggestion to add it to the draft. That does not approve "
                            "the stage: when the draft is right, press Approve stage in the bar below.",
                            className="erw-count",
                        ),
                    ],
                    className="erw-card-title",
                ),
                *agent_panel_body(stage),
            ],
            className="erw-agent-panel",
        ),
        id=pid("agent-collapse", stage),
        is_open=False,
    )
    return toggle, body


INPUTS_PLACEHOLDER = "Your own sources for this stage: a note, an article or report URL, pasted text or data"


def inputs_card(
    stage: StageId,
    title: str = "Add inputs",
    kinds: tuple[tuple[str, str], ...] = (
        ("chat", "Chat"),
        ("document", "Document"),
        ("url", "Url"),
        ("manual", "Manual"),
    ),
    placeholder: str = INPUTS_PLACEHOLDER,
    extra: list[Any] | None = None,
    hint: str = "",
    doc_drop: bool = True,
) -> html.Div:
    """The "Add inputs" card: kind, text and the list of inputs added so far. ``panel()`` shows it under
    the work area; a stage can place it inside its own work area instead (``inputs_in_work_area``).
    ``extra`` goes above the text box (e.g. a file drop). Every card also shows the run's research
    documents (``doc_drop=False``: the list only, when the stage has its own file drop)."""
    from app.components.doc_store import doc_box  # late: doc_store imports pid from here

    return _card(
        title,
        "bi-plus-circle",
        [
            *([html.Small(hint, className="erw-hint d-block mb-2")] if hint else []),
            doc_box(stage, drop=doc_drop),
            html.Div(
                [
                    html.Div(
                        [
                            html.Div(
                                [
                                    dbc.Select(
                                        id=pid("uin-kind", stage),
                                        value=kinds[0][0],
                                        size="sm",
                                        options=[{"label": label, "value": v} for v, label in kinds],
                                    ),
                                    _btn("add-input", stage, "Add", "bi-plus-lg", "primary"),
                                ],
                                className="d-flex gap-2 mb-2",
                            ),
                            *(extra or []),
                            dcc.Textarea(
                                id=pid("uin-text", stage),
                                placeholder=placeholder,
                                style={"height": "72px", "fontFamily": "var(--erw-font)"},
                            ),
                        ],
                        className="erw-inputs-form",
                    ),
                    html.Div(
                        [
                            html.Span("Added so far", className="erw-label"),
                            html.Ul(id=pid("uin-list", stage), className="erw-list"),
                        ],
                        className="erw-inputs-list",
                    ),
                ],
                className="erw-inputs-grid",
            ),
        ],
    )


def panel(stage: StageId, work_area: Any = None, inputs_in_work_area: bool = False) -> html.Div:
    """``work_area``: optional stage-specific form shown in the center card. The raw payload JSON then
    moves into a collapsed "Advanced" section; it stays the value the review gate saves.
    ``inputs_in_work_area``: the work area places ``inputs_card(stage)`` itself (Stage 2: under the peer
    set), so the panel leaves it out."""
    from app.components import inherited_view, table_editor, version_diff  # late: they import pid from here

    spec = STAGES[stage]
    toggle, agent_body = agent_dropdown(stage)
    head_children: list[Any] = [
        html.Div(
            [
                html.Div(
                    [
                        html.H2(spec.title, className="erw-stage-title"),
                        html.Div(spec.summary, className="erw-muted"),
                        info_pills(spec),  # Inputs (popover) and the approval checklist's summary
                    ]
                ),
                html.Div(
                    [toggle, html.Div(id=pid("status", stage), className="erw-status")],
                    className="erw-stage-actions",
                ),
            ],
            className="erw-stage-head",
        ),
        agent_body,
        dcc.Store(id=pid("agent-open", stage), data=False, storage_type="session"),
        # The run this panel was last drawn for (app/pages/research.py): its buttons act on that run only.
        dcc.Store(id=pid("shown-run", stage), data=None),
        # Signature of the proposal list the browser shows, so a decision sends only what changed in it
        # (app/components/delta.py). Every callback that writes pid("proposals") writes this too.
        dcc.Store(id=pid("sent", stage), data=None),
    ]
    head = html.Div(head_children, className="erw-card erw-stage-card")

    inputs = None if inputs_in_work_area else inputs_card(stage)

    raw = dcc.Textarea(id=pid("payload", stage), style={"height": "460px" if work_area is None else "300px"})
    center = _card(
        "Work area · stage output",
        "bi-journal-text",
        [
            *(
                [raw]
                if work_area is None
                else [
                    work_area,
                    html.Details(
                        [html.Summary("Advanced: stage output as JSON"), raw], className="erw-history"
                    ),
                ]
            ),
            table_editor.section(stage),
            html.Details(
                [
                    html.Summary("Version history and comparison"),
                    html.Ul(id=pid("history", stage), className="erw-list"),
                    version_diff.section(stage),
                ],
                className="erw-history",
            ),
        ],
    )

    wf_solo = _solo()
    gate = html.Div(
        [
            html.Div(
                [
                    # state, next step and checklist: next_step.view, written by every gate_view() caller
                    html.Div(id=pid("gate", stage), className="erw-gate-summary"),
                    html.Span(className="erw-spacer"),
                    _btn("new-draft", stage, "New draft on current inputs", "bi-arrow-repeat"),
                    _btn("save", stage, "Save draft", "bi-save"),
                    _btn("submit", stage, "Submit for review", "bi-send", "primary"),
                    _btn("approve", stage, "Approve stage", "bi-patch-check", "success"),
                    _btn("approve-up", stage, "Approve the earlier stage", "bi-patch-check", "success"),
                    html.Button(
                        ["More actions", html.I(className="bi bi-chevron-down")],
                        type="button",
                        className="erw-gate-more-toggle",
                        title="Send back, edit an approved stage, re-approve unchanged",
                        **{"data-erw-more": "1"},
                    ),
                ],
                className="erw-gate-row",
            ),
            html.Div(
                [
                    dbc.Input(
                        id=pid("note", stage),
                        placeholder="Note: send-back reason, edit reason or re-approval note",
                        size="sm",
                        className="erw-gate-note",
                    ),
                    _btn("send-back", stage, "Send back", "bi-arrow-return-left", "outline-danger"),
                    _btn("edit-approved", stage, "Save as edit of approved", "bi-pencil-square"),
                    _btn("reapprove", stage, "Re-approve unchanged", "bi-check2-all", "outline-dark"),
                ],
                className="erw-gate-row erw-gate-more",
            ),
        ],
        className="erw-gate " + ("erw-gate-solo" if wf_solo else "erw-gate-two-step"),
    )

    return html.Div(
        [
            head,
            html.Div(id=pid("plan", stage), className="erw-plan"),  # key questions (app/components/plan_view)
            html.Div(id=pid("msg", stage), className="erw-msg"),
            html.Div([c for c in (center, inputs) if c is not None], className="erw-workspace"),
            inherited_view.section(stage),
            gate,
        ],
        className="erw-stage-panel",
        **{"data-stage": str(int(stage))},
    )


def _solo() -> bool:
    """Whether the analyst approves their own stages (no separate reviewer configured)."""
    from erw.config import settings

    cfg = settings()
    return not cfg.reviewer or cfg.reviewer == cfg.analyst


def status_view(status: str, current: StageOutput | None) -> list[Any]:
    children: list[Any] = [
        html.Span(STATUS_LABEL.get(status, str(status)), className=f"erw-badge erw-badge-{status}")
    ]
    if current is not None:
        children.append(html.Span(f"v{current.version}", className="erw-version"))
    if status == Status.STALE and current is not None:
        children.append(
            dbc.Alert(
                [
                    html.B("Upstream changed. "),
                    current.note.removeprefix("STALE: "),
                    " Start a new draft on the new inputs, or re-approve unchanged with a note.",
                ],
                color="dark",
            )
        )
    if status == Status.SENT_BACK and current is not None:
        children.append(dbc.Alert(f"Sent back: {current.note}", color="danger"))
    return children


def gate_view(
    stage: StageId,
    current: StageOutput | None,
    payload: dict[str, Any],
    run_id: str | None = None,
    wf: Any = None,
) -> list[Any]:
    """The next-step bar's contents: the stage's state, the one next step and the approval checklist
    (app/components/next_step.py). ``current``: the stage's latest version; ``payload``: the draft as
    just saved. ``run_id`` and ``wf`` (a StageWorkflow) are needed only while the stage has no version
    yet, to say which earlier stage it is waiting for."""
    from app.components import next_step
    from erw.config import settings
    from erw.services.readiness import readiness

    run_id = current.run_id if current is not None else run_id
    if not run_id:
        return []
    state = readiness(wf, run_id, stage, current, payload if current is not None else None, look_up=False)
    advisory = _quality_line(current, payload) if stage == StageId.VIEW and current is not None else None
    if stage == StageId.BUSINESS and current is not None:
        from erw.domain.stages.stage2_business import peer_note

        advisory = peer_note(payload)  # few public peers: said, never a blocker
    return next_step.view(state, _solo(), settings().reviewer, advisory)


def _quality_line(current: StageOutput, payload: dict[str, Any]) -> str | None:
    """Stage 6 only: the report quality score as one information line for the approval checklist
    (erw.services.report_quality). Advisory; never an approval issue. None when there is no report."""
    try:
        from app.components.exhibit_view import report_data
        from erw.services import report_doc as rd
        from erw.services import report_quality as rq

        inherited = current.input.inherited or {}
        if not payload or not (payload.get("sections") or payload.get("report_doc")):
            return None
        # the same data the Quality tab scores with (Street, prices), memoised per run
        data = report_data(inherited, rd.ensure_sections(payload), current.run_id) if inherited else None
        line = rq.summary_line(payload, inherited, current.run_id, data=data)
        return f"{line}. See the Quality tab." if line else None
    except Exception:  # noqa: BLE001 - an information line must never break the gate
        return None


def _evidence_cell(evidence: list[Any]) -> Any:
    """Evidence as short labels; a filing URL (kept in ``page``) becomes a link."""
    if not evidence:
        return html.Span("none", className="text-danger")
    items: list[Any] = []
    for e in evidence[:4]:
        label = f"{e.source_type} {e.ref}".strip()
        link = e.page if (e.page or "").startswith("http") else ""
        items.append(html.Div(html.A(label, href=link, target="_blank") if link else label, title=e.locator))
    if len(evidence) > 4:
        items.append(html.Div(f"+{len(evidence) - 4} more", className="erw-muted"))
    return items


def proposals_view(current: StageOutput | None, panel_open: Any = True) -> Any:
    """Proposal cards with Accept / Edit / Reject (app/components/agent_panel.py), pending first view.

    For a callback that writes the whole list into ``pid("proposals")``: pass it the stage's
    ``pid("agent-open")`` as ``panel_open``, since the cards are not drawn while the agent panel is closed.
    Such a callback must also write ``None`` to the list's signature, ``pid("sent")``: the next decision is
    then not sent as a difference from an older list, and the counts that follow the signature refresh."""
    from app.components import agent_panel  # late: agent_panel imports this module
    from erw.services.agent_runs import Filters

    stage = current.stage if current is not None else StageId.BRIEF
    if not panel_open:
        return [agent_panel.closed_list()]
    return agent_panel.proposal_cards(stage, current, Filters())
