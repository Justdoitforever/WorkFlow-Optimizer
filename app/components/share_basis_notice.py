"""A notice at the top of Stages 3, 4 and 5 when the run's share figures are on two bases (a stock split
one stage reflects and another does not), with what to do, in order (erw.ingest.share_splits.carry_over).
Nothing is shown when they agree."""

from __future__ import annotations

from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, html

from erw.domain.models import StageId
from erw.ingest import share_splits as ss


def _id(stage: StageId) -> str:
    return f"share-basis-notice-{int(stage)}"


def layout(stage: StageId) -> html.Div:
    return html.Div(id=_id(stage))


def view(stage: StageId, payload: dict[str, Any], inherited: dict[str, Any]) -> Any:
    """The notice for the draft on screen, or None."""
    history = payload if stage == StageId.HISTORY else inherited.get(StageId.HISTORY.key) or {}
    forecast = payload if stage == StageId.FORECAST else inherited.get(StageId.FORECAST.key) or {}
    valuation = payload if stage == StageId.VALUATION else {}
    gap = ss.carry_over(history, forecast, valuation)
    if gap is None:
        return None
    head = "Share counts are on two bases. " if gap["certain"] else "Share counts may be on two bases. "
    return dbc.Alert(
        [
            html.Div([html.I(className="bi bi-exclamation-triangle me-1"), html.B(head), gap["problem"]]),
            html.Div("What to do, in this order:", className="mt-2"),
            html.Ol([html.Li(s) for s in gap["steps"]], className="mb-0"),
        ],
        color="danger" if gap["certain"] else "warning",
        className="mb-3",
    )


def approved_now(run_id: str, stage: StageId) -> dict[str, Any]:
    """The approved Stage 3 and Stage 4 payloads this stage builds on, as they stand now."""
    from app.services import workflow

    wf, out = workflow(), {}
    for up in (StageId.HISTORY, StageId.FORECAST):
        if up < stage and (row := wf.approved(run_id, up)) is not None:
            out[up.key] = row.payload
    return out


def register_callbacks(app, stage: StageId, payload_id: Any, inherited_id: Any) -> None:  # type: ignore[no-untyped-def]
    from app.components.plan_view import load

    @app.callback(
        Output(_id(stage), "children"),
        Input(payload_id, "value"),
        Input(inherited_id, "children"),
        State("research-run", "value"),
    )
    def _show(payload_text, inherited_text, run_id):  # type: ignore[no-untyped-def]
        payload, inherited = load(payload_text), load(inherited_text)
        shown = view(stage, payload, inherited)
        if shown is None or not run_id:
            return shown
        # an out-of-date stage still shows the inputs it was made from: say what is left to do from the
        # earlier stages as they are approved now, so a step already done is not asked for again
        return view(stage, payload, {**inherited, **approved_now(run_id, stage)})
