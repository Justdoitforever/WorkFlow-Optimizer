"""Reasonableness check panel for Stage 4 (forecast) and Stage 5 (valuation).

Lists the flags of erw.engine.sanity for the draft on screen: the number, the benchmark it was compared
with and the benchmark's source. The analyst answers a flag in one of two ways: change the number (the
flag says where), or write why it is right. "Save justifications" writes the notes into the stage output
(``sanity_notes``); Save draft keeps them, and the Stage 6 draft uses them as assumption support.

Flags are warnings: they never block approval. What could not be checked is listed with the reason.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, dcc, html

from erw.domain.models import StageId
from erw.engine import sanity as eng

NOTE = "sanity-note"


def _id(stage: StageId, part: str) -> str:
    return f"sanity-{int(stage)}-{part}"


def layout(stage: StageId) -> html.Details:
    what = "forecast" if stage == StageId.FORECAST else "valuation"
    return html.Details(
        [
            html.Summary(
                [
                    html.I(className="bi bi-shield-check me-1"),
                    "Reasonableness check",
                    html.Span("", id=_id(stage, "count"), className="erw-count"),
                ]
            ),
            html.Small(
                f"Is the {what} believable? Each flag shows the number, what it was compared with and "
                "where that comes from. Change the number, or write why it is right: the note goes into "
                "the report as support for the assumption. Flags never block approval.",
                className="erw-hint d-block mb-2",
            ),
            html.Div(
                [
                    dbc.Button(
                        [html.I(className="bi bi-cloud-download"), "Load industry ranges"],
                        id=_id(stage, "load"),
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                        title="Medians and ranges for the company's SEC industry code, from SEC EDGAR "
                        "(free; up to a minute the first time, then kept for a week).",
                    ),
                    html.Small("", id=_id(stage, "industry"), className="erw-hint ms-2"),
                ],
                className="d-flex align-items-center mb-2",
                style=None if stage == StageId.FORECAST else {"display": "none"},
            ),
            dcc.Loading(html.Div(id=_id(stage, "out")), type="dot"),
            html.Div(
                [
                    dbc.Button(
                        [html.I(className="bi bi-pencil-square"), "Save justifications"],
                        id=_id(stage, "save"),
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                    ),
                    html.Small("", id=_id(stage, "msg"), className="erw-hint ms-2"),
                ],
                className="d-flex align-items-center mt-2",
            ),
        ],
        className="erw-history erw-sanity",
        open=False,
    )


def _flag_card(stage: StageId, f: eng.Flag) -> html.Div:
    changed = (
        f.justified
        and f.note_value is not None
        and f.value is not None
        and abs(f.note_value - f.value) > 1e-9
    )
    return html.Div(
        [
            html.Div(
                [
                    html.B(f.label),
                    html.Span(
                        "Justified" if f.justified else "Open",
                        className="erw-badge " + ("erw-badge-approved" if f.justified else "erw-badge-stale"),
                    ),
                    html.Span(eng.GROUPS[f.group], className="erw-count"),
                ],
                className="d-flex align-items-center gap-2",
            ),
            html.Div(f.text),
            html.Small(["Benchmark source: ", f.source or "not stated"], className="erw-hint d-block"),
            html.Small(["Change the number: ", f.where], className="erw-hint d-block") if f.where else None,
            dcc.Textarea(
                id={"type": NOTE, "stage": int(stage), "flag": f.id},
                value=f.note,
                placeholder="Or say why the cases are right for this company (kept with the run, not in the "
                "report)"
                if f.group == eng.TRACK
                else "Or justify it: why is this number right? (goes in the report)",
                style={"width": "100%", "height": "52px", "fontFamily": "var(--erw-font)"},
                className="mt-1",
            ),
            html.Small(
                f"This note was written when the figure was {eng.fmt(f.note_value, f.unit)}; it is now "
                f"{f.shown}. Check that it still holds.",
                className="erw-hint d-block",
            )
            if changed
            else None,
        ],
        className="erw-sanity-flag mb-3",
        **{"data-flag": f.id},
    )


def view(result: eng.Result, stage: StageId) -> list[Any]:
    """The panel's contents for one stage: its flags, then what could not be checked or does not apply."""
    flags = result.of_stage(int(stage))
    other = [f for f in result.flags if f.stage != int(stage)]
    out: list[Any] = []
    if not flags:
        out.append(html.P("No flags: nothing checked here is outside its benchmark.", className="erw-muted"))
    out += [_flag_card(stage, f) for f in flags]
    if other:
        n_open = sum(1 for f in other if not f.justified)
        where = "Stage 5 (valuation)" if stage == StageId.FORECAST else "Stage 4 (forecast)"
        out.append(
            html.Small(
                f"{len(other)} more flag{'' if len(other) == 1 else 's'} on {where}, {n_open} open: "
                "see the same panel there.",
                className="erw-hint d-block mb-2",
            )
        )
    if stage == StageId.FORECAST and result.track and result.track["rows"]:
        out.append(track_view(result.track))
    mine = (
        (eng.HISTORY, eng.INDUSTRY, eng.STREET, eng.TEMPLATE, eng.CASES, eng.TRACK)
        if stage == StageId.FORECAST
        else (eng.VALUATION, eng.CASES)
    )
    missing = [u for u in result.unavailable if u["group"] in mine]
    if missing:
        out.append(
            html.Details(
                [
                    html.Summary(f"Could not be checked ({len(missing)}): nothing is flagged on a guess"),
                    html.Ul(
                        [
                            html.Li(
                                [
                                    html.B(f"{u['label']}: "),
                                    u["reason"],
                                    f" (source: {u['source']})" if u.get("source") else "",
                                ]
                            )
                            for u in missing
                        ],
                        className="small",
                    ),
                ],
                className="erw-history",
            )
        )
    if result.excluded:
        out.append(
            html.Details(
                [
                    html.Summary(f"Does not apply to this company ({len(result.excluded)})"),
                    html.Ul(
                        [html.Li([html.B(f"{e['label']}: "), e["why"]]) for e in result.excluded],
                        className="small",
                    ),
                ],
                className="erw-history",
            )
        )
    return out


def track_view(track: dict[str, Any]) -> html.Details:
    """The method's track record beside the run's cases: how far past forecasts built this way were from
    what was reported, by years ahead. A check for the analyst; none of it goes into the report."""
    from erw.engine import track_record as tr

    periods = [y["period"] for y in track["rows"][0]["years"]]
    head = html.Tr([html.Th(""), *[html.Th(p, className="text-end") for p in periods]])
    body: list[Any] = []
    for row in track["rows"]:
        unit, years = row["unit"], row["years"]

        def line(label: str, cells: list[str], cls: str = "") -> html.Tr:
            return html.Tr(
                [html.Td(label, className="ps-3"), *[html.Td(c, className="text-end") for c in cells]],
                className=cls,
            )

        body.append(html.Tr([html.Td(html.B(row["label"]), colSpan=len(periods) + 1)]))
        body.append(line("Typical miss (half were further off)", [tr.fmt(y["median"], unit) for y in years]))
        body.append(line("1 in 4 missed by more than", [tr.fmt(y["p75"], unit) for y in years]))
        body.append(
            line(
                "Your downside / upside from base",
                [
                    "–"
                    if y["down"] is None and y["up"] is None
                    else f"{tr.fmt(y['down'], unit, True)} / {tr.fmt(y['up'], unit, True)}"
                    for y in years
                ],
                "erw-muted",
            )
        )
    own = [g for g in track.get("used") or [] if g != tr.ALL]
    scope = (
        "Figures are this industry's own where it has enough forecasts, otherwise all industries together."
        if own
        else "Figures are for all industries together: this industry has too few forecasts of its own."
    )
    return html.Details(
        [
            html.Summary("Track record of this method (internal check, not in the report)"),
            html.Small(
                f"{track['sample']} {scope} It shows how wrong a forecast built this way has been, so you "
                "can judge whether your cases are wide enough. It changes no number.",
                className="erw-hint d-block mb-1",
            ),
            html.Table([html.Thead(head), html.Tbody(body)], className="table table-sm erw-table small"),
        ],
        className="erw-history erw-track-record",
    )


def count_text(result: eng.Result, stage: StageId) -> str:
    flags = result.of_stage(int(stage))
    if not flags:
        return "no flags"
    open_n = sum(1 for f in flags if not f.justified)
    return f"{open_n} open · {len(flags) - open_n} justified"


def compute(
    stage: StageId, payload: dict[str, Any], inherited: dict[str, Any], run_id: str | None
) -> eng.Result:
    """The review for the draft on screen: this stage's payload from the page, the other stage and the
    rating as the run holds them."""
    from erw.services import sanity

    forecast: dict[str, Any] | None
    valuation: dict[str, Any] | None
    view_payload: dict[str, Any] | None = None
    if stage == StageId.FORECAST:
        forecast, valuation = payload, None
    else:
        forecast, valuation = inherited.get(StageId.FORECAST.key) or {}, payload
    if run_id:
        try:
            from app.services import workflow

            wf = workflow()
            if stage == StageId.FORECAST:
                valuation = sanity._latest(wf, run_id, StageId.VALUATION)  # noqa: SLF001
            view_payload = sanity._latest(wf, run_id, StageId.VIEW)  # noqa: SLF001
        except Exception:  # noqa: BLE001 - the other stages are context; this stage is still checked
            pass
    return sanity.review(inherited, forecast, valuation or {}, run_id=run_id, view=view_payload)


def apply_notes(
    stage: StageId, payload: dict[str, Any], result: eng.Result, notes: dict[str, str]
) -> tuple[dict[str, Any], int]:
    """The payload with the typed notes stored. Returns (payload, how many notes changed)."""
    from erw.services import sanity

    changed = 0
    for flag_id, text in notes.items():
        flag = result.flag(flag_id)
        if flag is None or flag.stage != int(stage):
            continue
        stored = str(eng.notes_of(payload).get(flag_id, {}).get("note") or "")
        if (text or "").strip() == stored.strip():
            continue
        payload = sanity.justify(payload, flag, text or "")
        changed += 1
    return payload, changed


def register_callbacks(app, stage: StageId, payload_id: Any, inherited_id: Any) -> None:  # type: ignore[no-untyped-def]
    from app.components.plan_view import load

    @app.callback(
        Output(_id(stage, "out"), "children"),
        Output(_id(stage, "count"), "children"),
        Output(_id(stage, "industry"), "children"),
        Input(payload_id, "value"),
        Input(_id(stage, "load"), "n_clicks"),
        State(inherited_id, "children"),
        State("research-run", "value"),
    )
    def _show(payload_text, n_load, inherited_text, run_id):  # type: ignore[no-untyped-def]
        from dash import ctx

        from erw.services import sanity

        payload = load(payload_text)
        inherited = load(inherited_text)
        business = inherited.get(StageId.BUSINESS.key) or {}
        loaded = ""
        if n_load and ctx.triggered_id == _id(stage, "load"):  # the one place this downloads
            loaded = sanity.load_industry(business)["text"] + " "
        status = loaded + sanity.industry_status(business)["text"]
        if not payload:
            return html.P("No draft yet.", className="erw-muted"), "", status
        try:
            result = compute(stage, payload, inherited, run_id)
        except Exception as exc:  # noqa: BLE001 - said in the panel; the stage page keeps working
            return (
                dbc.Alert(
                    f"The reasonableness check could not run ({type(exc).__name__}: {exc}). "
                    "Nothing was flagged.",
                    color="warning",
                ),
                "not run",
                status,
            )
        return view(result, stage), count_text(result, stage), status

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Output(_id(stage, "msg"), "children"),
        Input(_id(stage, "save"), "n_clicks"),
        State({"type": NOTE, "stage": int(stage), "flag": ALL}, "value"),
        State({"type": NOTE, "stage": int(stage), "flag": ALL}, "id"),
        State(payload_id, "value"),
        State(inherited_id, "children"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _save(n, values, ids, payload_text, inherited_text, run_id):  # type: ignore[no-untyped-def]
        from dash import no_update

        payload = load(payload_text)
        if not n or not payload:
            return no_update, no_update
        result = compute(stage, payload, load(inherited_text), run_id)
        notes = {i["flag"]: v or "" for i, v in zip(ids or [], values or [], strict=False)}
        payload, changed = apply_notes(stage, payload, result, notes)
        if not changed:
            return no_update, "No change to save."
        return (
            json.dumps(payload, indent=2, default=str),
            f"{changed} justification{'' if changed == 1 else 's'} written to the draft. "
            "Press Save draft to keep.",
        )
