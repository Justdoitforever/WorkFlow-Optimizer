"""The stage's status-and-action bar: what state the stage is in, the one next step, and the checklist.

Drawn into ``pid("gate", stage)`` by ``stage_panel.gate_view`` on every stage, from
``erw.services.readiness`` (the same checks ``StageWorkflow.approve`` enforces). Two words are kept apart
everywhere: you **accept** a suggestion (it goes into the draft), and you **approve** the stage (the
draft is signed off and the next stage may use it).

The bar's buttons are fixed parts of the page (``stage_panel.panel``); which of them show is decided in
CSS from the ``data-state`` this module writes (app/assets/approval.css), and the links that only move
around the page ("Go to Stage 2", "Review suggestions") are plain script (app/assets/approval.js). So the
bar adds no callbacks and nothing to the stage callback's outputs.
"""

from __future__ import annotations

from typing import Any

from dash import html

from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.services import readiness as rd
from erw.services.readiness import Readiness

ACCEPT_VS_APPROVE = (
    "Accepting a suggestion adds it to the draft. Approving the stage signs the draft off, and only "
    "then can the next stage use it."
)
ICON = {
    rd.BLOCKED: "bi-lock",
    rd.NOT_STARTED: "bi-circle",
    rd.DRAFT: "bi-pencil",
    rd.READY: "bi-check2-circle",
    rd.IN_REVIEW: "bi-hourglass-split",
    rd.SENT_BACK: "bi-arrow-return-left",
    rd.APPROVED: "bi-patch-check-fill",
    rd.STALE: "bi-arrow-repeat",
}


def _link(label: str, icon: str, primary: bool = False, **data: str) -> html.Button:
    """A button that only moves around the page; app/assets/approval.js acts on its data attribute."""
    return html.Button(
        [html.I(className=f"bi {icon}"), label],
        type="button",
        className="btn btn-sm " + ("btn-primary" if primary else "btn-outline-secondary") + " erw-next-link",
        **{f"data-erw-{k}": v for k, v in data.items()},
    )


def goto(stage: StageId | int, label: str = "", primary: bool = False) -> html.Button:
    """A button that opens another stage's tab."""
    return _link(label or f"Go to Stage {int(stage)}", "bi-arrow-right-circle", primary, goto=str(int(stage)))


def _things(n: int) -> str:
    return f"{n} thing{'' if n == 1 else 's'}"


def step(r: Readiness, solo: bool = True, reviewer: str = "") -> tuple[str, str, list[Any]]:
    """(the next step in one sentence, a line of explanation, page links) for a stage's state."""
    n = int(r.stage)
    last = n == max(int(s) for s in StageId)
    onward = "finish the run" if last else "continue"
    if r.state == rd.BLOCKED and r.blocked_by is not None:
        b = int(r.blocked_by)
        why = (
            f"Stage {b} has everything it needs: approve it here, or open it to look first."
            if r.blocked_by_ready and solo
            else f"Finish and approve Stage {b} first. Nothing from it is used here until it is approved."
        )
        return f"Stage {n} can't start yet: Stage {b} isn't approved.", why, [goto(b)]
    if r.state == rd.NOT_STARTED:
        return (
            "Run the agent or fill in the work area, then save the draft.",
            "Nothing here is used by later stages until you approve the stage.",
            [],
        )
    if r.state == rd.DRAFT:
        pending = r.pending_suggestions
        left = r.total - r.done
        if pending:
            more = f" ({_things(left - 1)} more on the checklist.)" if left > 1 else ""
            return (
                f"Review the remaining {pending} suggestion{'' if pending == 1 else 's'}.",
                ACCEPT_VS_APPROVE + more,
                [_link("Review suggestions", "bi-stars", fix=rd.FIX_SUGGESTIONS)],
            )
        return (
            f"{_things(left).capitalize()} left before you can approve.",
            "The checklist says what is missing and takes you to it.",
            [_link("Show what's left", "bi-list-check", fix="checklist")],
        )
    if r.state == rd.READY:
        if solo:
            use = "The run is complete once you do." if last else f"Stage {n + 1} can use it only after that."
            return (
                f"All checks done. Approve Stage {n} to {onward}.",
                "Approving signs the draft off. " + use,
                [],
            )
        return (
            f"All checks done. Submit Stage {n} for review.",
            f"{reviewer or 'The reviewer'} then approves it or sends it back.",
            [],
        )
    if r.state == rd.IN_REVIEW:
        if solo:
            return f"Submitted. Approve Stage {n} to {onward}.", "", []
        return (
            f"Waiting for {reviewer or 'the reviewer'} to approve it or send it back.",
            "A send-back needs a note saying what to rework.",
            [],
        )
    if r.state == rd.SENT_BACK:
        return f"Sent back: {r.note}", "Start a new draft to rework it.", []
    if r.state == rd.APPROVED:
        edit = (
            "To change it, use Save as edit of approved under More actions; later stages then go out of date."
        )
        if last:
            return "The run is complete.", edit, []
        return (
            f"Stage {n + 1} can use it now.",
            edit,
            [goto(n + 1, f"Continue to Stage {n + 1}", primary=True)],
        )
    return (
        r.note or "An earlier stage changed.",
        "Review it, then start a new draft on the new inputs, or re-approve it unchanged with a note.",
        [],
    )


def _item(item: rd.Item) -> html.Li:
    children: list[Any] = [
        html.I(className="bi " + ("bi-check-circle-fill" if item.done else "bi-x-circle-fill")),
        html.Span(item.label, className="erw-apv-label"),
    ]
    if not item.done and item.fix:
        text = {rd.FIX_SUGGESTIONS: "Review them", rd.FIX_WORK: "Go to it", rd.FIX_REDRAFT: "New draft"}
        children.append(
            html.Button(
                text.get(item.fix, "Go to it"),
                type="button",
                className="erw-apv-fix",
                **{"data-erw-fix": item.fix},
            )
        )
    if item.detail:
        shown = [html.Li(d) for d in item.detail[:6]]
        if len(item.detail) > 6:
            shown.append(html.Li(f"and {len(item.detail) - 6} more"))
        children.append(html.Ul(shown, className="erw-apv-detail"))
    return html.Li(children, className="erw-apv " + ("erw-apv-done" if item.done else "erw-apv-todo"))


def checklist_view(r: Readiness, advisory: str | None = None) -> html.Details:
    """The approval rule as a checklist: every requirement of this stage, done or not for this draft.
    ``advisory``: one information line shown under the rule (Stage 6: the report quality score). It is
    not a checklist item: it never counts toward "N of M done" or "ready to approve"."""
    spec = STAGES[r.stage]
    if r.items:
        head = f"Approval checklist: {r.done} of {r.total} done"
        body: list[Any] = [html.Ul([_item(i) for i in r.items], className="erw-apv-list")]
    else:
        head = "Approval checklist"
        note = {
            rd.APPROVED: "Every item was met when this version was approved.",
            rd.STALE: "The checklist runs again on the new draft or when you re-approve.",
            rd.SENT_BACK: "The checklist runs again on the new draft.",
        }.get(r.state, "The checklist fills in once the stage has a draft. To be approved it needs:")
        names = ["Every suggestion accepted, edited or rejected", *[c.label for c in spec.checks]]
        body = [
            html.Div(note, className="erw-muted"),
            html.Ul([html.Li(x) for x in names], className="erw-apv-list erw-apv-plain"),
        ]
    return html.Details(
        [
            html.Summary([html.I(className="bi bi-list-check"), head]),
            *body,
            html.Div(["The rule: ", spec.approval_rule], className="erw-apv-rule"),
            html.Div(
                [
                    html.I(className="bi bi-info-circle me-1"),
                    advisory,
                    " Advisory: it does not affect approval.",
                ],
                className="erw-apv-rule erw-apv-advisory",
            )
            if advisory
            else None,
        ],
        className="erw-apv-box",
    )


def view(r: Readiness, solo: bool = True, reviewer: str = "", advisory: str | None = None) -> list[Any]:
    """Children of ``pid("gate", stage)``: the state, the next step, and the checklist."""
    headline, hint, links = step(r, solo, reviewer)
    state = html.Div(
        [
            html.Span(
                [html.I(className=f"bi {ICON[r.state]}"), rd.STATE_LABEL[r.state]],
                className=f"erw-next-state erw-next-state-{r.state}",
            ),
            html.Div(
                [
                    html.Div(headline, className="erw-next-headline"),
                    *([html.Div(hint, className="erw-next-hint")] if hint else []),
                ],
                className="erw-next-text",
            ),
            *links,
        ],
        className="erw-next",
        **{
            "data-state": r.state,
            "data-summary": r.summary(),
            "data-up-ready": "1" if r.blocked_by_ready and solo else "0",
        },
    )
    return [state, checklist_view(r, advisory)]


def blocked_alert(r: Readiness, solo: bool = True) -> html.Div | None:
    """The message a stage shows in place of its content while an earlier stage is not approved."""
    if r.state != rd.BLOCKED or r.blocked_by is None:
        return None
    headline, hint, links = step(r, solo)
    return html.Div(
        [html.I(className="bi bi-lock"), html.Div([html.B(headline), " ", hint]), *links],
        className="erw-blocked",
    )
