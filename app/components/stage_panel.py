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
    | REVIEW GATE: pending proposals | rule issues | actions | note, send back       |
    +------------------------------------------------------------------------------+

The agent panel's contents come from ``agent_panel_body(stage)``; ``panel()`` only decides where it sits
(a collapse attached to the stage header, opened by the Agent button; open/closed is kept per stage in
``pid("agent-open")``, see app/components/agent_dropdown.py).

Stage work can swap in a richer work area for its stage later; component ids and service calls stay
the same.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import dcc, html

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
]


def pid(kind: str, stage: Any) -> dict[str, Any]:
    return {"type": f"stage-{kind}", "stage": stage if not isinstance(stage, StageId) else int(stage)}


def _btn(kind: str, stage: StageId, label: str, icon: str, color: str = "outline-secondary") -> dbc.Button:
    return dbc.Button(
        [html.I(className=f"bi {icon}"), label], id=pid(kind, stage), n_clicks=0, color=color, size="sm"
    )


def _card(title: str, icon: str, children: list[Any], count: Any = None) -> html.Div:
    head: list[Any] = [html.I(className=f"bi {icon}"), title]
    if count is not None:
        head.append(html.Span(count, className="erw-count"))
    return html.Div([html.Div(head, className="erw-card-title"), *children], className="erw-card")


def _select(kind: str, stage: StageId, values: tuple[str, ...], value: str) -> dbc.Select:
    return dbc.Select(
        id=pid(kind, stage),
        value=value,
        size="sm",
        options=[{"label": v.replace("_", " ").capitalize(), "value": v} for v in values],
    )


def agent_panel_body(stage: StageId) -> list[Any]:
    """Contents of the agent panel (run agent, proposals with evidence, decisions). ``panel()`` places
    it in the collapsible under the stage header; change what is *in* the panel here."""
    return [
        html.Div(
            [
                _btn("run-agent", stage, "Run agent", "bi-play-fill", "primary"),
                _btn("accept-all", stage, "Accept all pending", "bi-check2-all", "outline-success"),
            ],
            className="d-flex flex-wrap gap-2",
        ),
        html.Div(id=pid("proposals", stage), className="mt-3"),
        html.Div(
            [
                html.Span("Decide on a proposal", className="erw-label erw-span"),
                dbc.Input(
                    id=pid("prop-id", stage), placeholder="Proposal id", size="sm", className="erw-span"
                ),
                _select("prop-decision", stage, ("accepted", "edited", "rejected"), "accepted"),
                _select(
                    "prop-reason",
                    stage,
                    ("wrong_number", "missing_source", "bad_judgment", "off_scope", "other"),
                    "other",
                ),
                dbc.Input(
                    id=pid("prop-value", stage),
                    placeholder="Edited value (JSON), only for Edited",
                    size="sm",
                    className="erw-span",
                ),
                dbc.Button(
                    [html.I(className="bi bi-check2-square"), "Record decision"],
                    id=pid("decide", stage),
                    n_clicks=0,
                    size="sm",
                    color="outline-secondary",
                    className="erw-span",
                ),
            ],
            className="erw-decide",
        ),
    ]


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
                            "Proposals enter the stage output only when you accept or edit them.",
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


def panel(stage: StageId, work_area: Any = None) -> html.Div:
    """``work_area``: optional stage-specific form shown in the center card. The raw payload JSON then
    moves into a collapsed "Advanced" section; it stays the value the review gate saves."""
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
                        html.Div(
                            [
                                html.Span([html.B("Inputs"), spec.fields_in], className="erw-chip"),
                                html.Span(
                                    [html.B("Approval rule"), spec.approval_rule], className="erw-chip"
                                ),
                            ],
                            className="erw-chips",
                        ),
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
    ]
    head = html.Div(head_children, className="erw-card erw-stage-card")

    inputs = _card(
        "Add inputs",
        "bi-plus-circle",
        [
            html.Div(
                [
                    html.Div(
                        [
                            html.Div(
                                [
                                    _select("uin-kind", stage, ("chat", "document", "url", "manual"), "chat"),
                                    _btn("add-input", stage, "Add", "bi-plus-lg", "primary"),
                                ],
                                className="d-flex gap-2 mb-2",
                            ),
                            dcc.Textarea(
                                id=pid("uin-text", stage),
                                placeholder="Your own sources for this stage: a note, an article or report "
                                "URL, pasted text or data",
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

    gate = html.Div(
        [
            html.Div(
                [
                    html.Span(
                        [html.I(className="bi bi-shield-check"), "Review gate"], className="erw-gate-title"
                    ),
                    html.Div(id=pid("gate", stage), className="erw-gate-summary"),
                    html.Span(className="erw-spacer"),
                    _btn("new-draft", stage, "New draft / re-run", "bi-arrow-repeat"),
                    _btn("save", stage, "Save draft", "bi-save"),
                    _btn("submit", stage, "Submit for review", "bi-send", "warning"),
                    _btn("approve", stage, "Approve", "bi-check2-circle", "success"),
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
                className="erw-gate-row",
            ),
        ],
        className="erw-gate",
    )

    return html.Div(
        [
            head,
            html.Div(id=pid("plan", stage), className="erw-plan"),  # key questions (app/components/plan_view)
            html.Div(id=pid("msg", stage), className="erw-msg"),
            html.Div([center, inputs], className="erw-workspace"),
            inherited_view.section(stage),
            gate,
        ]
    )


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
                    " Re-run on new inputs, or re-approve unchanged with a note.",
                ],
                color="dark",
            )
        )
    if status == Status.SENT_BACK and current is not None:
        children.append(dbc.Alert(f"Sent back: {current.note}", color="danger"))
    return children


def gate_view(stage: StageId, current: StageOutput | None, payload: dict[str, Any]) -> list[Any]:
    """Counts shown on the review-gate bar: pending proposals and approval-rule issues (blocking)."""
    pending = sum(1 for p in current.proposals if p.decision is None) if current else 0
    issues = STAGES[stage].approval_issues(payload, current.input.inherited if current else None)
    pills = [
        html.Span(
            f"{pending} proposal{'s' if pending != 1 else ''} pending",
            className="erw-pill " + ("erw-pill-wait" if pending else "erw-pill-ok"),
        ),
        html.Span(
            f"{len(issues)} rule issue{'s' if len(issues) != 1 else ''} (blocking)"
            if issues
            else "Approval rule met",
            title="\n".join(issues),
            className="erw-pill " + ("erw-pill-block" if issues else "erw-pill-ok"),
        ),
    ]
    return pills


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


def proposals_view(current: StageOutput | None) -> Any:
    if current is None or not current.proposals:
        return html.Div(
            [html.I(className="bi bi-inbox"), html.Div("No proposals yet.")],
            className="erw-empty",
            style={"padding": "24px 8px"},
        )
    header = html.Thead(html.Tr([html.Th(h) for h in ("Field", "Proposed", "Type", "Evidence", "Decision")]))
    rows = [
        html.Tr(
            [
                html.Td([html.Div(p.target_path), html.Code(p.proposal_id)]),
                html.Td(
                    p.rationale[:260] + ("…" if len(p.rationale) > 260 else "")
                    if p.rationale
                    else json.dumps(p.proposed_value, default=str)[:120],
                    title=json.dumps(p.proposed_value, default=str)[:2000],
                ),
                html.Td(
                    html.Span(
                        CLAIM_LABEL.get(p.claim_type, p.claim_type.value),
                        className=f"erw-claim erw-claim-{p.claim_type.value}",
                    )
                ),
                html.Td(_evidence_cell(p.evidence)),
                html.Td(p.decision.value if p.decision else html.Span("pending", className="erw-muted")),
            ]
        )
        for p in current.proposals
    ]
    return html.Div(
        dbc.Table([header, html.Tbody(rows)], size="sm", hover=True), className="table-responsive"
    )
