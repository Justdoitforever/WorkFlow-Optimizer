"""Run box on the Research page: one search box to open a run or start a new one.

At rest it shows the open run (ticker, question, where the run stands). Typing filters the runs and adds
"Start a new run on <what you typed>" choices below them. Option values:

* a run id (``run_...``) opens that run;
* ``new:<text>`` starts a run on that company or ticker straight away;
* ``ask:<text>`` opens the small form to add a question first.

Labels are components, so every option carries a ``search`` string for the dropdown's own filtering.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from dash import html

from app.components.stage_panel import STATUS_LABEL
from erw.domain.models import ResearchRun, StageId, Status
from erw.domain.stages import STAGES

NEW = "new:"
ASK = "ask:"
HEAD_OPEN = "head:open"
HEAD_NEW = "head:new"
DONE = "done"


def progress(statuses: dict[StageId, str]) -> tuple[StageId | None, str]:
    """Where a run stands: the first stage not yet approved and its status, or (None, "done")."""
    for stage in StageId:
        status = statuses.get(stage, "not_started")
        if status != Status.APPROVED:
            return stage, str(status)
    return None, DONE


def run_statuses(wf: Any, run_id: str) -> dict[StageId, str]:
    statuses: dict[StageId, str] = {}
    for stage in StageId:
        statuses[stage] = wf.status(run_id, stage)
        if statuses[stage] != Status.APPROVED:
            break  # later stages don't change where the run stands
    return statuses


def status_badge(stage: StageId | None, status: str) -> html.Span:
    if stage is None:
        return html.Span("All 6 stages approved", className="erw-badge erw-badge-approved")
    name = STAGES[stage].title.split(". ", 1)[-1]  # "3. Historical results" -> "Historical results"
    text = f"Stage {int(stage)} {name} · {STATUS_LABEL.get(status, status)}"
    return html.Span(text, className=f"erw-badge erw-badge-{status}")


def ticker_badge(ticker: str) -> html.Span:
    return html.Span(ticker or "—", className="erw-tick")


def run_option(run: ResearchRun, where: tuple[StageId | None, str]) -> dict[str, Any]:
    return {
        "label": html.Div(
            [
                ticker_badge(run.ticker),
                html.Span(run.title, className="erw-runbox-q", title=run.title),
                status_badge(*where),
            ],
            className="erw-runbox-opt",
        ),
        "value": run.run_id,
        "search": f"{run.ticker} {run.title}",
    }


def _header(value: str, text: str, query: str) -> dict[str, Any]:
    return {
        "label": html.Div(text, className="erw-runbox-head"),
        "value": value,
        "disabled": True,
        "search": query,  # matches the typed text, so the client filter keeps it
    }


def matches(run: ResearchRun, query: str) -> bool:
    hay = f"{run.ticker} {run.title}".lower()
    return all(word in hay for word in query.lower().split())


def options(
    runs: Iterable[ResearchRun], wheres: dict[str, tuple[StageId | None, str]], query: str | None = None
) -> list[dict[str, Any]]:
    """Every run (the dropdown filters them as you type, and must always hold the open run), and, when
    something is typed, the "Start a new run" choices for it."""
    run_list = list(runs)
    q = (query or "").strip()
    # The dropdown reuses rendered labels by position, and a label whose structure changes at a position
    # shows up empty, so the "Open a run" heading is always first and the runs always follow it. When no
    # run matches, the heading's search text is blank so the dropdown's filter hides it.
    any_match = not q or any(matches(r, q) for r in run_list)
    out: list[dict[str, Any]] = [_header(HEAD_OPEN, "Open a run", q if any_match else "")]
    out += [run_option(r, wheres.get(r.run_id, (StageId.BRIEF, "not_started"))) for r in run_list]
    if q:
        out.append(_header(HEAD_NEW, "Start a new run", q))
        out.append(
            {
                "label": html.Div(
                    [
                        html.I(className="bi bi-plus-lg"),
                        html.Span(["New run on ", html.B(q)], className="erw-runbox-q"),
                        html.Span("company looked up on SEC EDGAR", className="erw-runbox-note"),
                    ],
                    className="erw-runbox-opt erw-runbox-new",
                ),
                "value": NEW + q,
                "search": q,
            }
        )
        out.append(
            {
                "label": html.Div(
                    [
                        html.I(className="bi bi-chat-left-text"),
                        html.Span(["New run on ", html.B(q), " with a question…"], className="erw-runbox-q"),
                    ],
                    className="erw-runbox-opt erw-runbox-new",
                ),
                "value": ASK + q,
                "search": q,
            }
        )
    return out


def parse(value: str | None) -> tuple[str, str]:
    """("open", run_id), ("new", text), ("ask", text) or ("none", "")."""
    if not value or value.startswith("head:"):
        return "none", ""
    if value.startswith(NEW):
        return "new", value[len(NEW) :].strip()
    if value.startswith(ASK):
        return "ask", value[len(ASK) :].strip()
    return "open", value
