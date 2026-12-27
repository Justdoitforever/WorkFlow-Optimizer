"""Research tab: pick or start a run, then work Stages 1-6 in sub-tabs."""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import MATCH, Input, Output, State, ctx, dcc, html, no_update
from dash.exceptions import PreventUpdate

from app.components import (
    agent_panel,
    call_auto_view,
    delta,
    next_step,
    run_all_panel,
    run_box,
    update_notice,
)
from app.components.stage_panel import (
    ACTIONS,
    STATUS_LABEL,
    gate_view,
    panel,
    pid,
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
from erw.agents.stage1_brief import AUTOFILL_NOTE, BriefAgent, brief_from_profile, tidy_name
from erw.domain.models import Decision, ReasonCode, StageId, UserInput
from erw.domain.stages import STAGES
from erw.ingest.company import lookup
from erw.ingest.sec import SecError, default_client
from erw.services import WorkflowError, agent_runs
from erw.services.readiness import readiness

# Stage-specific work areas (docs/stage-contract.md section 6); other stages use the raw JSON editor.
WORK_AREAS = {
    StageId.BRIEF: stage1_brief.work_area,
    StageId.BUSINESS: stage2_business.work_area,
    StageId.HISTORY: stage3_history.work_area,
    StageId.FORECAST: stage4_forecast.work_area,
    StageId.VALUATION: stage5_valuation.work_area,
    StageId.VIEW: stage6_view.work_area,
}
# Stages whose work area places the "Add inputs" card itself (Stage 2: under the peer set).
INPUTS_IN_WORK_AREA = {StageId.BUSINESS}
# Stage-callback button actions: the panel's own, with the agent panel's bulk actions replacing the old
# id-typing decision form and blanket accept-all (app/components/agent_panel.py).
STAGE_ACTIONS = [a for a in ACTIONS if a not in agent_panel.REPLACED] + agent_panel.ACTIONS

# Stage tools shown under a stage's workspace (they feed the agent panel as proposals).
TOOLS = {StageId.BUSINESS: stage2_sentiment.card, StageId.HISTORY: stage2_sentiment.earnings_card}


# Stages whose work area lists pending suggestions (Accept / Reject on each row): it is redrawn from the
# payload box, so a rejection, which leaves the payload as it was, must still reach it.
SHOWS_PENDING = {StageId.BUSINESS}
# What a decision on proposals can change, and what it cannot. A decision is made on the open draft: it
# writes the proposal, the payload (accept, edit) and the feedback log. It never adds a version, changes
# what the stage inherits, adds an input or runs the agent, so those five parts of the panel are left as
# they are instead of being rebuilt and resent, which set off the inherited view, the key questions and
# the version comparison again on every click.
DECISIONS = ("accept", "reject", "edit", "accept-verified", "bulk-accept", "bulk-reject")
UNTOUCHED_BY_DECISION = (2, 4, 6, 8, 10)  # inherited, inputs added, versions, agent's last run, field filter
PAYLOAD, PROPOSALS = 3, 5  # positions in ``_render``'s result

STALE_PANEL = (
    "This stage was still showing another run. It is refreshed now: check it, then repeat the action."
)


def refresh_needed(kind: str | None, stage: StageId, tab: Any, tick: Any) -> bool:
    """Whether the stage callback should redraw this stage's panel.

    Only the stage on screen is redrawn when a run is opened, the stage tab changes or the page loads; a
    stage that is not on screen is redrawn the moment its tab is selected, which always reads the
    database afresh. Redrawing all six panels on every tab change made each change take tens of seconds
    in the browser (docs/perf/README.md). Something that happens inside a stage (one of its buttons, a
    decision on one of its proposals) always redraws it.
    """
    if str(int(stage)) == str(tab):
        return True
    return kind in STAGE_ACTIONS or (kind == "agent-tick" and bool(tick))


def _find_options(query: str | None = None) -> list[dict[str, Any]]:
    """Run-box options: every run with where it stands, plus "Start a new run" choices for the query."""
    wf, run_list = workflow(), runs().list()
    wheres = {r.run_id: run_box.progress(run_box.run_statuses(wf, r.run_id)) for r in run_list}
    return run_box.options(run_list, wheres, query)


def layout() -> html.Div:
    run_list = runs().list()
    first = run_list[0].run_id if run_list else None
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
                            dcc.Dropdown(
                                id="research-find",
                                options=_find_options(),
                                value=first,
                                clearable=False,
                                search_order="original",
                                maxHeight=380,
                                placeholder="Open or start a run: type a company or ticker",
                                labels={
                                    "search": "Type a ticker, company or question…",
                                    "no_options_found": "Nothing matches.",
                                },
                                className="erw-runbox",
                            ),
                            html.Span("Ctrl K", className="erw-kbd", title="Press Ctrl+K to open this box"),
                        ],
                        className="erw-runbox-wrap",
                    ),
                    # The open run's id, read by every stage callback. The run box above sets it, so typed
                    # "new run" choices never reach the stage callbacks as a run id.
                    dcc.Input(id="research-run", type="hidden", value=first),
                    dbc.Collapse(
                        html.Div(
                            [
                                html.Div(
                                    [
                                        html.Span("Company or ticker", className="erw-label"),
                                        dbc.Input(id="research-ticker", placeholder="e.g. Costco or COST"),
                                    ],
                                    className="erw-runbox-company",
                                ),
                                html.Div(
                                    [
                                        html.Span("Question (optional)", className="erw-label"),
                                        dbc.Input(
                                            id="research-title",
                                            placeholder="e.g. Is membership-fee growth priced in?",
                                        ),
                                    ],
                                    className="erw-runbox-question",
                                ),
                                dbc.Button(
                                    [html.I(className="bi bi-plus-lg"), "Start run"],
                                    id="research-start",
                                    n_clicks=0,
                                    color="primary",
                                ),
                                dbc.Button("Cancel", id="research-new-cancel", n_clicks=0, color="link"),
                            ],
                            className="erw-runbox-form",
                        ),
                        id="research-new",
                        is_open=False,
                    ),
                    html.Div(id="research-start-msg", className="erw-msg"),
                    call_auto_view.status_bar(),
                    html.Small(
                        "Type to find a run, or to start a new one: the company is looked up on SEC EDGAR "
                        "and its brief pre-filled as a draft for you to review.",
                        className="erw-hint",
                    ),
                ],
                className="erw-card",
            ),
            run_all_panel.card(),
            dcc.Tabs(
                id="research-stage-tabs",
                value="1",
                className="erw-steps",
                mobile_breakpoint=0,
                children=[
                    dcc.Tab(
                        label=STAGES[s].title,
                        id=pid("step", s),
                        value=str(int(s)),
                        className="erw-step",
                        selected_className="erw-step--selected",
                        children=[
                            panel(
                                s,
                                WORK_AREAS[s]() if s in WORK_AREAS else None,
                                inputs_in_work_area=s in INPUTS_IN_WORK_AREA,
                            ),
                            *([call_auto_view.strip(s)] if s in call_auto_view.STAGES_SHOWN else []),
                            *([TOOLS[s]()] if s in TOOLS else []),
                        ],
                    )
                    for s in StageId
                ],
            ),
        ]
    )


def run_box_action(
    trigger: str | None,  # the triggering "component-id.property"
    search: str | None,
    chosen: str | None,
    current: str | None,
    company: str | None,
    question: str | None,
) -> tuple[Any, ...]:
    """The run box callback: returns (box options, box value, open run id, question form open, company,
    question, message). Typing refreshes the options; picking a run opens it; "New run on X" starts a
    run at once; "...with a question" opens the small form, and its Start button starts the run."""
    keep = no_update
    if trigger == "research-find.search_value":
        return _find_options(search), keep, keep, keep, keep, keep, keep
    if trigger == "research-new-cancel.n_clicks":
        return keep, keep, keep, False, keep, keep, keep
    if trigger in ("research-start.n_clicks", "research-title.n_submit"):
        if not (company or "").strip() and not (question or "").strip():
            warn = dbc.Alert("Type a company name or ticker.", color="warning")
            return keep, keep, keep, keep, keep, keep, warn
        return _started(company or "", question or "")
    kind, text = run_box.parse(chosen)
    if kind == "open":
        if chosen == current:
            return _find_options(), keep, keep, keep, keep, keep, keep
        return _find_options(), keep, chosen, False, keep, keep, None
    if kind == "new":
        return _started(text, "")
    if kind == "ask":
        return _find_options(), current, keep, True, text, "", None
    return _find_options(), current, keep, keep, keep, keep, keep


def _started(company: str, question: str) -> tuple[Any, ...]:
    run, message, found = start_run(company, question)
    alert = dbc.Alert(message, color="success" if found else "warning", duration=12000, dismissable=True)
    return _find_options(), run.run_id, run.run_id, False, "", "", alert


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
    framing = runs().last_framing()  # the framing the analyst chose last (sell-side at first)
    run = runs().start(title, profile.ticker, framing=framing)
    payload = brief_from_profile(profile)
    payload["question"] = question.strip()
    payload["framing"] = framing.value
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


def decided_only(kind: str | None, tick: Any, failed: bool = False) -> str | None:
    """The decision ("accept", "reject", ...) when all that happened is a recorded decision on proposals,
    else None (anything else, or a decision that failed, redraws the whole panel)."""
    if failed:
        return None
    if kind in ("bulk-accept", "bulk-reject"):
        return kind
    if kind == "agent-tick" and tick and tick.get("ok") and tick.get("act") in DECISIONS:
        return str(tick["act"])
    return None


def lean(stage: StageId, result: tuple[Any, ...], decision: str | None) -> tuple[Any, ...]:
    """``_render``'s result with the parts a decision cannot change left as they are in the browser."""
    if decision is None:
        return result
    out = list(result)
    for i in UNTOUCHED_BY_DECISION:
        out[i] = no_update
    if decision in ("reject", "bulk-reject") and stage not in SHOWS_PENDING:
        out[PAYLOAD] = no_update  # a rejection leaves the payload alone: the stage's form is not re-synced
    return tuple(out)


def _render(
    stage: StageId,
    run_id: str | None,
    msg: Any = "",
    filters: agent_runs.Filters | None = None,
    decision: str | None = None,
    listed: bool = False,
) -> tuple[Any, ...]:
    """Everything the stage panel shows. ``decision``: only a decision on proposals was recorded
    (``decided_only``), so the parts it cannot change are not rebuilt (``lean``). ``listed``: the proposal
    list was already sent for that decision, so the cards are not built again either."""
    filters = filters or agent_runs.Filters()
    if not run_id:
        return (
            html.Span("No run selected", className="erw-badge erw-badge-not_started"),
            msg or dbc.Alert("Start or select a run above to begin.", color="light"),
            "",
            "",
            [],
            agent_panel.proposal_cards(stage, None, filters),
            [],
            [],
            "",
            None,
            agent_panel.field_options(None),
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
            # what is missing and a button to go to it, not only the rule that was broken
            blocked = next_step.blocked_alert(readiness(wf, run_id, stage, None, look_up=False), wf.solo)
            msg = msg or blocked or dbc.Alert(str(exc), color="secondary")
        payload = STAGES[stage].empty_payload()
    if decision is not None and current is not None:
        skip: Any = no_update
        return lean(
            stage,
            (
                status_view(current.status.value, current),
                msg,
                skip,
                json.dumps(payload, indent=2, default=str),
                skip,
                skip if listed else agent_panel.proposal_cards(stage, current, filters, wf),
                skip,
                gate_view(stage, current, payload, run_id, wf),
                skip,
                agent_panel.learn_view(wf, stage),
                skip,
            ),
            decision,
        )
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
        for v in wf.history(run_id, stage, proposals=False)  # the list shows no proposals
    ]
    return (
        status_view(wf.status(run_id, stage), current),
        msg,
        inherited,
        json.dumps(payload, indent=2, default=str),
        uins,
        agent_panel.proposal_cards(stage, current, filters, wf),
        history,
        gate_view(stage, current, payload, run_id, wf),
        agent_panel.history_view(wf, run_id, stage),
        agent_panel.learn_view(wf, stage),
        agent_panel.field_options(current),
    )


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    stage1_brief.register_callbacks(app)
    stage3_history.register_callbacks(app)
    stage4_forecast.register_callbacks(app)
    stage5_valuation.register_callbacks(app)
    stage6_view.register_callbacks(app)
    stage2_business.register_callbacks(app)
    stage2_sentiment.register_callbacks(app)
    call_auto_view.register_callbacks(app)
    run_all_panel.register_callbacks(app)
    update_notice.register_callbacks(app, _find_options)

    @app.callback(
        Output("research-find", "options"),
        Output("research-find", "value"),
        Output("research-run", "value"),
        Output("research-new", "is_open"),
        Output("research-ticker", "value"),
        Output("research-title", "value"),
        Output("research-start-msg", "children"),
        Input("research-find", "search_value"),
        Input("research-find", "value"),
        Input("research-start", "n_clicks"),
        Input("research-title", "n_submit"),
        Input("research-new-cancel", "n_clicks"),
        State("research-run", "value"),
        State("research-ticker", "value"),
        State("research-title", "value"),
        prevent_initial_call=True,
    )
    def _run_box(search, chosen, _start, _submit, _cancel, current, company, question):  # type: ignore[no-untyped-def]
        props = list(ctx.triggered_prop_ids)
        # Picking an option also clears the search: handle the pick, which refreshes the options too.
        prop = "research-find.value" if "research-find.value" in props else next(iter(props), None)
        return run_box_action(prop, search, chosen, current, company, question)

    agent_panel.register_callbacks(app)

    @app.callback(
        Output(pid("status", MATCH), "children"),
        Output(pid("msg", MATCH), "children"),
        Output(pid("inherited", MATCH), "children"),
        Output(pid("payload", MATCH), "value"),
        Output(pid("uin-list", MATCH), "children"),
        Output(pid("proposals", MATCH), "children"),
        Output(pid("history", MATCH), "children"),
        Output(pid("gate", MATCH), "children"),
        Output(pid("agent-history", MATCH), "children"),
        Output(pid("agent-learn", MATCH), "children"),
        Output(pid("flt-field", MATCH), "options"),
        Output(pid("shown-run", MATCH), "data"),
        Output(pid("sent", MATCH), "data"),
        *[Input(pid(a, MATCH), "n_clicks") for a in STAGE_ACTIONS],
        Input("research-run", "value"),
        Input("research-stage-tabs", "value"),
        Input(pid("agent-tick", MATCH), "data"),
        Input(pid("flt-type", MATCH), "value"),
        Input(pid("flt-field", MATCH), "value"),
        Input(pid("flt-status", MATCH), "value"),
        Input(pid("flt-missing", MATCH), "value"),
        State(pid("payload", MATCH), "value"),
        State(pid("overrides", MATCH), "value"),
        State(pid("note", MATCH), "value"),
        State(pid("uin-kind", MATCH), "value"),
        State(pid("uin-text", MATCH), "value"),
        State(pid("bulk-reason", MATCH), "value"),
        State(pid("bulk-confirm", MATCH), "value"),
        State(pid("payload", MATCH), "id"),
        State(pid("shown-run", MATCH), "data"),
        State(pid("sent", MATCH), "data"),
        State(pid("agent-open", MATCH), "data"),
    )
    def _stage(*args):  # type: ignore[no-untyped-def]
        *args, shown_run, sent, panel_open = args

        def send(result: tuple[Any, ...], listed: bool = False) -> tuple[Any, ...]:
            # The proposal list goes out as the difference from what the browser shows, and is not drawn
            # at all while the agent panel is closed (agent_panel.list_for, app/components/delta.py).
            # ``listed``: the row callback's answer already carried the list for this decision.
            out = list(result)
            if listed:
                out[PROPOSALS] = no_update
                return *out, drawn, no_update
            cards = out[PROPOSALS] if panel_open else agent_panel.closed_list()
            out[PROPOSALS], sig = delta.changes(sent, cards if isinstance(cards, list) else [cards])
            return *out, drawn, sig

        n = len(STAGE_ACTIONS)
        run_id, _tab, tick, f_type, f_field, f_status, f_missing = args[n : n + 7]
        (
            payload_text,
            overrides_text,
            note,
            uin_kind,
            uin_text,
            bulk_reason,
            bulk_confirm,
            panel_id,
        ) = args[n + 7 :]
        stage = StageId(panel_id["stage"])
        filters = agent_panel.filters_from(f_type, f_field, f_status, f_missing)
        trig = ctx.triggered_id
        kind = trig["type"].removeprefix("stage-") if isinstance(trig, dict) else None
        if not refresh_needed(kind, stage, _tab, tick):
            raise PreventUpdate
        # Setting ``shown-run`` also tells the stage's document list to re-read the store
        # (app/components/doc_store.py). Something that happened inside an already drawn panel leaves it.
        drawn = run_id if kind is None or shown_run != run_id else no_update
        if kind == "agent-tick" and tick:
            alert = dbc.Alert(
                tick.get("msg", ""),
                color="success" if tick.get("ok") else "danger",
                duration=6000 if tick.get("ok") else None,
            )
            decision = decided_only(kind, tick)
            if tick.get("act") != "run-all":
                run_all_panel.bump()  # the Run all card's lists follow the decision
            listed = decision is not None and bool(tick.get("listed"))
            return send(_render(stage, run_id, alert, filters, decision, listed), listed)
        action = kind if kind in STAGE_ACTIONS else None
        if not run_id or action is None:
            return send(_render(stage, run_id, filters=filters))
        if shown_run != run_id:
            # The panel was still drawn for another run (clicked in the instant before it refreshed):
            # never apply its buttons or its output text to this run.
            return send(_render(stage, run_id, dbc.Alert(STALE_PANEL, color="warning"), filters))
        wf = workflow()
        failed = False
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
                filters,
                bulk_reason,
                "ok" in (bulk_confirm or []),
            )
            alert = dbc.Alert(msg, color="success", duration=6000)
        except WorkflowError as exc:
            alert, failed = dbc.Alert(str(exc), color="danger"), True
        run_all_panel.bump()  # the Run all card's lists follow what was done here
        return send(_render(stage, run_id, alert, filters, decided_only(action, None, failed)))


def approved_message(stage: StageId) -> str:
    later = [s for s in StageId if int(s) > int(stage)]
    if not later:
        return f"Stage {int(stage)} approved. The run is complete."
    return (
        f"Stage {int(stage)} approved: Stage {int(later[0])} can use it now. Any later stage built on an "
        "earlier version is marked out of date."
    )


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
    filters,
    bulk_reason,
    bulk_confirmed,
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
        msg, _info = agent_runs.run_agent(wf, run_id, stage)
        return msg
    if action in ("bulk-accept", "bulk-reject"):
        cur = wf.current(run_id, stage)
        shown = agent_runs.filter_proposals(cur.proposals if cur else [], filters)
        decision = Decision.ACCEPTED if action == "bulk-accept" else Decision.REJECTED
        reason = ReasonCode(bulk_reason or "other") if decision == Decision.REJECTED else None
        msg = agent_runs.bulk_decide(wf, run_id, stage, shown, decision, reason, confirmed=bulk_confirmed)
        return msg + (
            " They are in the draft now; the stage itself is not approved until you press Approve stage."
            if decision == Decision.ACCEPTED
            else ""
        )
    if action == "submit":
        wf.submit(run_id, stage)
        return f"Submitted for review. {wf.reviewer} approves it or sends it back."
    if action == "approve":
        # One analyst: one click submits and approves, both recorded (StageWorkflow.approve_stage).
        # With a separate reviewer the draft was submitted first and this is the reviewer's approval.
        (wf.approve_stage if wf.solo else wf.approve)(run_id, stage, note=note)
        return approved_message(stage)
    if action == "approve-up":
        # This stage is waiting for an earlier one that is ready: approve that one from here. The same
        # checks run as on its own page; nothing is approved that could not be approved there.
        missing, _ids = wf.upstream_gap(run_id, stage)
        if missing is None:
            raise WorkflowError("Every earlier stage is already approved.")
        if not wf.solo:
            raise WorkflowError(f"Stage {int(missing)} is approved by {wf.reviewer}, on its own page.")
        wf.approve_stage(run_id, missing, note=note)
        return approved_message(missing) + f" Stage {int(stage)} can start."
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
