"""Generic stage panel: the four parts every stage shares (blueprint vision).

1. Inherited inputs (upstream approved outputs) + stage-local overrides
2. Additional user inputs (chat, document, URL, manual data)
3. AI proposals with evidence, each accepted / edited / rejected
4. Output and review gate: approve, edit, send back; STALE banner with its two exits

Stage work can swap in a richer panel for its stage later; the service calls stay the same.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import dcc, html

from erw.domain.models import StageId, StageOutput, Status
from erw.domain.stages import STAGES

STATUS_COLOR = {
    "not_started": "secondary",
    Status.DRAFT: "primary",
    Status.IN_REVIEW: "warning",
    Status.SENT_BACK: "danger",
    Status.APPROVED: "success",
    Status.STALE: "dark",
    Status.SUPERSEDED: "light",
}
MONO = {"fontFamily": "monospace", "fontSize": "12px", "width": "100%"}
ACTIONS = [
    "new-draft",
    "save",
    "add-input",
    "run-agent",
    "decide",
    "submit",
    "approve",
    "send-back",
    "edit-approved",
    "reapprove",
]


def pid(kind: str, stage: Any) -> dict[str, Any]:
    return {"type": f"stage-{kind}", "stage": stage if not isinstance(stage, StageId) else int(stage)}


def _btn(kind: str, stage: StageId, label: str, color: str = "secondary") -> dbc.Button:
    return dbc.Button(label, id=pid(kind, stage), n_clicks=0, color=color, size="sm", className="me-2 mb-2")


def panel(stage: StageId) -> html.Div:
    spec = STAGES[stage]
    return html.Div(
        [
            html.H5(spec.title),
            html.P(spec.summary, className="text-muted mb-1"),
            html.Small(
                f"Inputs: {spec.fields_in}. Approval rule: {spec.approval_rule}", className="text-muted"
            ),
            html.Div(id=pid("status", stage), className="my-2"),
            html.Div(id=pid("msg", stage)),
            dbc.Accordion(
                always_open=True,
                active_item=["inputs", "proposals", "gate"],
                children=[
                    dbc.AccordionItem(
                        title="1. Inherited inputs (approved upstream outputs)",
                        item_id="inherited",
                        children=[
                            html.Pre(
                                id=pid("inherited", stage),
                                style={**MONO, "maxHeight": "260px", "overflow": "auto"},
                            ),
                            html.Label(
                                'Stage-local overrides (JSON keyed by stage, e.g. {"business": {...}}). '
                                "They never change the upstream record."
                            ),
                            dcc.Textarea(
                                id=pid("overrides", stage), value="{}", style={**MONO, "height": "70px"}
                            ),
                        ],
                    ),
                    dbc.AccordionItem(
                        title="2. Additional inputs",
                        item_id="inputs",
                        children=[
                            dbc.Select(
                                id=pid("uin-kind", stage),
                                value="chat",
                                style={"width": "160px"},
                                options=[
                                    {"label": k, "value": k} for k in ("chat", "document", "url", "manual")
                                ],
                            ),
                            dcc.Textarea(id=pid("uin-text", stage), style={**MONO, "height": "60px"}),
                            _btn("add-input", stage, "Add input"),
                            html.Ul(id=pid("uin-list", stage)),
                        ],
                    ),
                    dbc.AccordionItem(
                        title="3. AI proposals with evidence",
                        item_id="proposals",
                        children=[
                            _btn("run-agent", stage, "Run agent"),
                            html.Div(id=pid("proposals", stage)),
                            dbc.InputGroup(
                                [
                                    dbc.Input(id=pid("prop-id", stage), placeholder="proposal id"),
                                    dbc.Select(
                                        id=pid("prop-decision", stage),
                                        value="accepted",
                                        options=[
                                            {"label": d, "value": d}
                                            for d in ("accepted", "edited", "rejected")
                                        ],
                                    ),
                                    dbc.Input(id=pid("prop-value", stage), placeholder="edited value (JSON)"),
                                    dbc.Select(
                                        id=pid("prop-reason", stage),
                                        value="other",
                                        options=[
                                            {"label": r, "value": r}
                                            for r in (
                                                "wrong_number",
                                                "missing_source",
                                                "bad_judgment",
                                                "off_scope",
                                                "other",
                                            )
                                        ],
                                    ),
                                    dbc.Button(
                                        "Record decision", id=pid("decide", stage), n_clicks=0, size="sm"
                                    ),
                                ],
                                size="sm",
                                className="mt-2",
                            ),
                        ],
                    ),
                    dbc.AccordionItem(
                        title="4. Output and review gate",
                        item_id="gate",
                        children=[
                            dcc.Textarea(id=pid("payload", stage), style={**MONO, "height": "280px"}),
                            html.Div(
                                [
                                    _btn("new-draft", stage, "New draft / re-run on new inputs"),
                                    _btn("save", stage, "Save draft"),
                                    _btn("submit", stage, "Submit for review", "warning"),
                                    _btn("approve", stage, "Approve", "success"),
                                    _btn("edit-approved", stage, "Save as edit of approved output", "info"),
                                ],
                                className="mt-2",
                            ),
                            dbc.InputGroup(
                                [
                                    dbc.Input(
                                        id=pid("note", stage),
                                        placeholder="note: send-back reason, edit reason or re-approval note",
                                    ),
                                    dbc.Button(
                                        "Send back",
                                        id=pid("send-back", stage),
                                        n_clicks=0,
                                        color="danger",
                                        size="sm",
                                    ),
                                    dbc.Button(
                                        "Re-approve unchanged",
                                        id=pid("reapprove", stage),
                                        n_clicks=0,
                                        color="dark",
                                        size="sm",
                                    ),
                                ],
                                size="sm",
                            ),
                        ],
                    ),
                    dbc.AccordionItem(
                        title="Version history", item_id="history", children=html.Ul(id=pid("history", stage))
                    ),
                ],
            ),
        ],
        className="p-3",
    )


def status_view(status: str, current: StageOutput | None) -> html.Div:
    children: list[Any] = [dbc.Badge(str(status).upper(), color=STATUS_COLOR.get(status, "secondary"))]
    if current is not None:
        children.append(html.Span(f" v{current.version}", className="text-muted"))
    if status == Status.STALE and current is not None:
        children.append(
            dbc.Alert(
                [
                    html.B("Upstream changed. "),
                    current.note.removeprefix("STALE: "),
                    " Choose: re-run on new inputs, or re-approve unchanged with a note.",
                ],
                color="dark",
                className="mt-2 mb-0",
            )
        )
    if status == Status.SENT_BACK and current is not None:
        children.append(dbc.Alert(f"Sent back: {current.note}", color="danger", className="mt-2 mb-0"))
    return html.Div(children)


def proposals_view(current: StageOutput | None) -> Any:
    if current is None or not current.proposals:
        return html.P("No proposals.", className="text-muted")
    header = html.Thead(
        html.Tr([html.Th(h) for h in ("id", "field", "proposed", "type", "evidence", "decision")])
    )
    rows = [
        html.Tr(
            [
                html.Td(html.Code(p.proposal_id)),
                html.Td(p.target_path),
                html.Td(json.dumps(p.proposed_value, default=str)[:120]),
                html.Td(p.claim_type.value),
                html.Td(
                    "; ".join(f"{e.source_type} {e.ref} {e.locator}".strip() for e in p.evidence) or "none"
                ),
                html.Td(p.decision.value if p.decision else "pending"),
            ]
        )
        for p in current.proposals
    ]
    return dbc.Table([header, html.Tbody(rows)], size="sm", bordered=True)
