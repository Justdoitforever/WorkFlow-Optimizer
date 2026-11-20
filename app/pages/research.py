"""Research tab: pick or start a run, then work Stages 1-6 in sub-tabs."""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import MATCH, Input, Output, State, ctx, dcc, html, no_update

from app.components.stage_panel import (
    ACTIONS,
    STATUS_LABEL,
    gate_view,
    panel,
    pid,
    proposals_view,
    status_view,
)
from app.pages import (
    stage1_brief,
    stage2_business,
    stage2_sentiment,
    stage3_history,
    stage4_forecast,
    stage5_valuation,
    stage6_view,
)
from app.services import runs, workflow
from erw.agents.base import AGENTS, AgentContext
from erw.agents.stage1_brief import AUTOFILL_NOTE, BriefAgent, brief_from_profile, tidy_name
from erw.domain.models import Decision, ReasonCode, StageId, UserInput
from erw.domain.stages import STAGES
from erw.ingest.company import lookup
from erw.ingest.sec import SecError, default_client
from erw.services import WorkflowError

# Stage-specific work areas (docs/stage-contract.md section 6); other stages use the raw JSON editor.
WORK_AREAS = {
    StageId.BRIEF: stage1_brief.work_area,
    StageId.BUSINESS: stage2_business.work_area,
    StageId.HISTORY: stage3_history.work_area,
    StageId.FORECAST: stage4_forecast.work_area,
    StageId.VALUATION: stage5_valuation.work_area,
    StageId.VIEW: stage6_view.work_area,
}
# Stage tools shown under a stage's workspace (they feed the agent panel as proposals).
TOOLS = {StageId.BUSINESS: stage2_sentiment.card, StageId.HISTORY: stage2_sentiment.earnings_card}


def _run_options() -> list[dict[str, str]]:
    return [{"label": f"{r.ticker or '-'}: {r.title}", "value": r.run_id} for r in runs().list()]


def layout() -> html.Div:
    opts = _run_options()
    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        [
                            html.H1("Research runs", className="erw-page-title"),
                            html.P(
                                "One run takes one company and question through six reviewed stages.",
                                className="erw-page-sub",
                            ),
                        ]
                    ),
                ],
                className="erw-page-head",
            ),
            html.Div(
                [
                    html.Div(
                        [
                            html.Div(
                                [
                                    html.Span("Current run", className="erw-label"),
                                    dcc.Dropdown(
                                        id="research-run",
                                        options=opts,
                                        value=opts[0]["value"] if opts else None,
                                        placeholder="Select a research run",
                                    ),
                                ],
                                className="erw-runbar-pick",
                            ),
                            html.Div(
                                [
                                    html.Div(
                                        [
                                            html.Span("Start a new run", className="erw-label"),
                                            dbc.Input(
                                                id="research-ticker",
                                                placeholder="Company or ticker, e.g. Costco or COST",
                                            ),
                                        ]
                                    ),
                                    dbc.Input(
                                        id="research-title",
                                        placeholder="Question (optional)",
                                        className="erw-question-input",
                                    ),
                                    dbc.Button(
                                        [html.I(className="bi bi-plus-lg"), "Start run"],
                                        id="research-start",
                                        n_clicks=0,
                                        color="primary",
                                    ),
                                ],
                                className="erw-runbar-new",
                            ),
                        ],
                        className="erw-runbar",
                    ),
                    html.Div(id="research-start-msg", className="erw-msg"),
                    html.Small(
                        "Public data from SEC EDGAR fills the brief; Run agent at Stages 1-3 proposes the "
                        "company profile and reported history. Add your own articles and documents under "
                        "Add inputs.",
                        className="erw-hint",
                    ),
                ],
                className="erw-card",
            ),
            dcc.Tabs(
                id="research-stage-tabs",
                value="1",
                className="erw-steps",
                mobile_breakpoint=0,
                children=[
                    dcc.Tab(
                        label=STAGES[s].title,
                        value=str(int(s)),
                        className="erw-step",
                        selected_className="erw-step--selected",
                        children=[
                            panel(s, WORK_AREAS[s]() if s in WORK_AREAS else None),
                            *([TOOLS[s]()] if s in TOOLS else []),
                        ],
                    )
                    for s in StageId
                ],
            ),
        ]
    )


def start_run(company: str, question: str = "") -> tuple[Any, str, bool]:
    """Create a run from a company name or ticker. Looks the company up on SEC EDGAR and pre-fills the
    Stage 1 brief as a draft (never approved). Returns (run, message, found)."""
    query = company.strip() or question.strip()
    error = ""
    try:
        profile = lookup(default_client(), query)
    except SecError as exc:
        profile, error = None, str(exc)
    if profile is None:
        error = error or f"No SEC registrant matches '{query}'."
        run = runs().start(question.strip() or query, query.upper() if len(query) <= 6 else "")
        return run, f"Run started without public data. {error} Fill in the brief by hand.", False
    name = tidy_name(profile.name)
    title = question.strip() or name  # the run list already shows the ticker
    run = runs().start(title, profile.ticker)
    payload = brief_from_profile(profile)
    payload["question"] = question.strip()
    workflow().create_draft(
        run.run_id, StageId.BRIEF, payload, author=BriefAgent.agent_id, note=AUTOFILL_NOTE
    )
    return (
        run,
        f"Found {name} (CIK {profile.cik}). The Stage 1 brief is pre-filled as a draft: review it.",
        True,
    )


def _parse(text: str | None, what: str) -> Any:
    try:
        return json.loads(text) if text and text.strip() else {}
    except json.JSONDecodeError as exc:
        raise WorkflowError(f"{what} is not valid JSON: {exc}") from exc


def _render(stage: StageId, run_id: str | None, msg: Any = "") -> tuple[Any, ...]:
    if not run_id:
        return (
            html.Span("No run selected", className="erw-badge erw-badge-not_started"),
            msg or dbc.Alert("Start or select a run above to begin.", color="light"),
            "",
            "",
            [],
            proposals_view(None),
            [],
            [],
        )
    wf = workflow()
    current = wf.current(run_id, stage)
    if current is not None:
        stage_input, payload = current.input, current.payload
    else:
        try:
            stage_input = wf.preview_input(run_id, stage)
        except WorkflowError as exc:
            stage_input = None
            msg = msg or dbc.Alert(str(exc), color="secondary")
        payload = STAGES[stage].empty_payload()
    inherited = json.dumps(stage_input.inherited, indent=2, default=str) if stage_input else ""
    uins = [
        html.Li([html.Span(u.kind, className="erw-claim erw-claim-ai_generated me-2"), str(u.content)[:200]])
        for u in (stage_input.user_inputs if stage_input else [])
    ]
    history = [
        html.Li(
            [
                html.Span(f"v{v.version}", className="erw-version me-2"),
                html.Span(
                    STATUS_LABEL.get(v.status, v.status.value),
                    className=f"erw-badge erw-badge-{v.status.value}",
                ),
                f" {v.author} · {v.created_at:%Y-%m-%d %H:%M} {v.note}",
            ]
        )
        for v in wf.history(run_id, stage)
    ]
    return (
        status_view(wf.status(run_id, stage), current),
        msg,
        inherited,
        json.dumps(payload, indent=2, default=str),
        uins,
        proposals_view(current),
        history,
        gate_view(stage, current, payload),
    )


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    stage1_brief.register_callbacks(app)
    stage3_history.register_callbacks(app)
    stage4_forecast.register_callbacks(app)
    stage5_valuation.register_callbacks(app)
    stage6_view.register_callbacks(app)
    stage2_business.register_callbacks(app)
    stage2_sentiment.register_callbacks(app)

    @app.callback(
        Output("research-run", "options"),
        Output("research-run", "value"),
        Output("research-start-msg", "children"),
        Input("research-start", "n_clicks"),
        State("research-title", "value"),
        State("research-ticker", "value"),
        prevent_initial_call=True,
    )
    def _start(_n, title, company):  # type: ignore[no-untyped-def]
        if not (company or "").strip() and not (title or "").strip():
            return no_update, no_update, dbc.Alert("Type a company name or ticker.", color="warning")
        run, message, found = start_run(company or "", title or "")
        alert = dbc.Alert(message, color="success" if found else "warning", duration=12000)
        return _run_options(), run.run_id, alert

    @app.callback(
        Output(pid("status", MATCH), "children"),
        Output(pid("msg", MATCH), "children"),
        Output(pid("inherited", MATCH), "children"),
        Output(pid("payload", MATCH), "value"),
        Output(pid("uin-list", MATCH), "children"),
        Output(pid("proposals", MATCH), "children"),
        Output(pid("history", MATCH), "children"),
        Output(pid("gate", MATCH), "children"),
        *[Input(pid(a, MATCH), "n_clicks") for a in ACTIONS],
        Input("research-run", "value"),
        Input("research-stage-tabs", "value"),
        State(pid("payload", MATCH), "value"),
        State(pid("overrides", MATCH), "value"),
        State(pid("note", MATCH), "value"),
        State(pid("uin-kind", MATCH), "value"),
        State(pid("uin-text", MATCH), "value"),
        State(pid("prop-id", MATCH), "value"),
        State(pid("prop-decision", MATCH), "value"),
        State(pid("prop-value", MATCH), "value"),
        State(pid("prop-reason", MATCH), "value"),
        State(pid("payload", MATCH), "id"),
    )
    def _stage(*args):  # type: ignore[no-untyped-def]
        n = len(ACTIONS)
        run_id = args[n]
        (
            payload_text,
            overrides_text,
            note,
            uin_kind,
            uin_text,
            prop_id,
            prop_decision,
            prop_value,
            prop_reason,
            panel_id,
        ) = args[n + 2 :]
        stage = StageId(panel_id["stage"])
        trig = ctx.triggered_id
        action = trig["type"].removeprefix("stage-") if isinstance(trig, dict) else None
        if not run_id or action is None:
            return _render(stage, run_id)
        wf = workflow()
        try:
            msg = _do(
                wf,
                action,
                run_id,
                stage,
                payload_text,
                overrides_text,
                note or "",
                uin_kind,
                uin_text,
                prop_id,
                prop_decision,
                prop_value,
                prop_reason,
            )
            alert = dbc.Alert(msg, color="success", duration=6000)
        except WorkflowError as exc:
            alert = dbc.Alert(str(exc), color="danger")
        return _render(stage, run_id, alert)


def _do(
    wf,
    action,
    run_id,
    stage,
    payload_text,
    overrides_text,
    note,
    uin_kind,
    uin_text,  # type: ignore[no-untyped-def]
    prop_id,
    prop_decision,
    prop_value,
    prop_reason,
) -> str:
    if action == "new-draft":
        wf.create_draft(run_id, stage, note="new draft on current inputs")
        return "New draft created on the current approved upstream outputs."
    if action == "save":
        wf.update_draft(
            run_id, stage, _parse(payload_text, "Output"), overrides=_parse(overrides_text, "Overrides")
        )
        return "Draft saved."
    if action == "add-input":
        if not uin_text:
            raise WorkflowError("Nothing to add.")
        wf.add_user_input(run_id, stage, UserInput(kind=uin_kind, content=uin_text))
        return "Input added."
    if action == "run-agent":
        agent = AGENTS.get(stage)
        if agent is None:
            raise WorkflowError(
                "No agent for this stage yet. Enter the output by hand, or add proposals in code."
            )
        cur = wf.current(run_id, stage) or wf.create_draft(run_id, stage)
        props = agent.propose(AgentContext(run_id, stage, cur.input, cur.payload, cur.note))
        wf.add_proposals(run_id, stage, props)
        return f"{len(props)} proposal(s) added."
    if action == "accept-all":
        cur = wf.current(run_id, stage)
        pending = [p for p in (cur.proposals if cur else []) if p.decision is None]
        if not pending:
            raise WorkflowError("No pending proposals.")
        for p in pending:
            wf.decide_proposal(run_id, stage, p.proposal_id, Decision.ACCEPTED, note="accept all")
        return f"Accepted {len(pending)} proposal(s). Review the output, then save and approve."
    if action == "decide":
        decision = Decision(prop_decision)
        value = _parse(prop_value, "Edited value") if decision == Decision.EDITED else None
        wf.decide_proposal(
            run_id,
            stage,
            (prop_id or "").strip(),
            decision,
            edited_value=value,
            reason_code=ReasonCode(prop_reason) if decision != Decision.ACCEPTED else None,
        )
        return "Decision recorded."
    if action == "submit":
        wf.submit(run_id, stage)
        return "Submitted for review."
    if action == "approve":
        wf.approve(run_id, stage, note=note)
        return "Approved. Any later stage built on an earlier version is now STALE."
    if action == "send-back":
        wf.send_back(run_id, stage, note)
        return "Sent back."
    if action == "edit-approved":
        wf.edit_approved(run_id, stage, _parse(payload_text, "Output"), note=note)
        return "Approved output edited. Later stages that used it are now STALE."
    if action == "reapprove":
        wf.reapprove_unchanged(run_id, stage, note=note)
        return "Re-approved unchanged against the new upstream."
    raise WorkflowError(f"Unknown action {action}")
