"""Stage 4 panel: the named risks behind the upside and downside cases (``schedules.case_shocks``).

Each risk can be switched off and each size changed, with a reason; the evidence for the proposed size
stays on screen next to it. The rows of a case the analyst edited by hand are theirs: they are listed,
and "Follow the risks again" gives the case back. Everything is written to the draft payload; the page's own
recalculation (erw.engine.forecast.recalc) then derives both cases again.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

from erw.engine import model3, shocks

ON, SIZE, WHY, BACK = "case-risk-on", "case-risk-size", "case-risk-why", "case-risk-back"


def layout() -> html.Details:
    return html.Details(
        [
            html.Summary("What could go wrong, and right: the risks behind the downside and upside"),
            html.Div(
                "Both cases are the base case with these risks put through its drivers. Sizes come from the "
                "evidence shown; change one, or switch a risk off, and press Apply.",
                className="erw-hint mb-2",
            ),
            html.Div(id="case-risks-out"),
            html.Div(
                [
                    dbc.Button(
                        "Apply", id="case-risks-apply", n_clicks=0, size="sm", color="outline-secondary"
                    ),
                    html.Small("", id="case-risks-msg", className="erw-hint ms-2"),
                ],
                className="d-flex align-items-center mt-2",
            ),
        ],
        className="erw-history",
        open=False,
    )


def _effect(case: str, s: dict[str, Any], e: dict[str, Any], periods: list[str], reported: float) -> html.Div:
    key = {"case": case, "shock": s["id"], "measure": e["measure"]}
    name = f"{shocks.NAMES[case]}, {s['label']}, {e['label']}"
    text = shocks.effect_text(e, case, periods, reported)
    return html.Div(
        [
            html.Div(f"{text[:1].upper()}{text[1:]}."),
            html.Div(
                [
                    html.Label(
                        [
                            f"Size (points of {str(e['label']).lower()})",
                            dcc.Input(
                                id={"type": SIZE, **key},
                                type="number",
                                value=round(float(e.get("size") or 0.0) * 100, 2),
                                min=0,
                                debounce=True,
                                style={"width": "90px"},
                                className="ms-2",
                            ),
                        ],
                        className="me-3",
                    ),
                    html.Label(
                        [
                            "Reason for a change",
                            dcc.Input(
                                id={"type": WHY, **key},
                                type="text",
                                value="",
                                debounce=True,
                                placeholder=f"Why this size for {name}?",
                                style={"width": "320px"},
                                className="ms-2",
                            ),
                        ]
                    ),
                ],
                className="d-flex flex-wrap align-items-center my-1",
            ),
            html.Small(
                [
                    html.B(f"From {shocks.BASIS_NAME.get(str(e.get('basis')), 'evidence')}: "),
                    str(e.get("source") or "").rstrip(".") + ".",
                    f" Acts on: {e.get('driver_label')}. " if e.get("driver_label") else " ",
                    str(e.get("note") or ""),
                ],
                className="erw-hint d-block",
            ),
            html.Details(
                [
                    html.Summary("All evidence looked at"),
                    html.Ul(
                        [html.Li(str(x.get("text"))) for x in e.get("evidence") or []], className="small"
                    ),
                ],
                className="erw-history",
            ),
        ],
        className="ms-4 mb-2",
    )


def view(payload: dict[str, Any]) -> list[Any]:
    blk = shocks.block(payload)
    if not blk:
        return [
            html.P(
                "These cases are not built from named risks yet: they are spreads around the base case. Run "
                "the Stage 4 agent to propose the risks.",
                className="erw-muted",
            )
        ]
    base = (payload.get("schedules") or {}).get("base") or {}
    periods = list(base.get("periods") or [])
    reported = float(blk.get("reported_share") or 0.0)
    out: list[Any] = []
    for case in shocks.CASES:
        rows: list[Any] = [html.H6(shocks.NAMES[case])]
        for s in (blk.get("cases") or {}).get(case) or []:
            rows.append(
                dbc.Checkbox(
                    id={"type": ON, "case": case, "shock": s["id"]},
                    label=f"{s['label']}: {s.get('risk') or ''}",
                    value=bool(s.get("on", True)),
                )
            )
            rows += [_effect(case, s, e, periods, reported) for e in s.get("effects") or []]
        if not shocks.active(blk, case):
            rows.append(html.P("No risk is switched on: this case keeps its last values.", className="small"))
        mine = (blk.get("released") or {}).get(case) or []
        if mine:
            names = ", ".join(model3.spec(d, base).label for d in mine[:6]) + (
                " ..." if len(mine) > 6 else ""
            )
            rows.append(
                html.Div(
                    [
                        html.Small(f"Edited rows, not moved by the risks: {names}. ", className="erw-hint"),
                        dbc.Button(
                            "Follow the risks again",
                            id={"type": BACK, "case": case},
                            n_clicks=0,
                            size="sm",
                            color="link",
                        ),
                    ]
                )
            )
        out.append(html.Div(rows, className="mb-3"))
    left = blk.get("skipped") or []
    if left:
        out.append(
            html.Details(
                [
                    html.Summary(f"Left out ({len(left)})"),
                    html.Ul(
                        [
                            html.Li(f"{shocks.NAMES[x['case']]}, {x['label']}: {x['why']}")
                            for x in left
                            if x.get("case") in shocks.NAMES
                        ],
                        className="small",
                    ),
                ],
                className="erw-history",
            )
        )
    return out


def apply_edits(
    payload: dict[str, Any],
    switches: dict[tuple[str, str], bool],
    sizes: dict[tuple[str, str, str], float | None],
    reasons: dict[tuple[str, str, str], str],
) -> tuple[dict[str, Any], str]:
    """(payload with the edited risks, message). A changed size needs a reason: it reaches the report."""
    blk = shocks.block(payload)
    changed = 0
    for case in shocks.CASES:
        for s in (blk.get("cases") or {}).get(case) or []:
            on = switches.get((case, s["id"]))
            if on is not None and bool(on) != bool(s.get("on", True)):
                blk, changed = shocks.edit(blk, case, s["id"], on=bool(on)), changed + 1
            for e in s.get("effects") or []:
                key = (case, s["id"], e["measure"])
                pts = sizes.get(key)
                if pts is None or abs(pts - round(float(e.get("size") or 0.0) * 100, 2)) < 1e-9:
                    continue
                why = (reasons.get(key) or "").strip()
                if not why:
                    return payload, f"Write a reason for the new size of “{s['label']}” ({e['label']})."
                blk = shocks.edit(blk, case, s["id"], measure=e["measure"], amount=pts / 100, reason=why)
                changed += 1
    if not changed:
        return payload, "Nothing changed."
    out = {**payload, "schedules": {**(payload.get("schedules") or {}), "case_shocks": blk}}
    return out, f"{changed} change{'s' if changed > 1 else ''} applied. Press Save draft to keep them."


def register_callbacks(app: Any, payload_id: Any) -> None:
    from app.components.plan_view import load

    @app.callback(Output("case-risks-out", "children"), Input(payload_id, "value"))
    def _show(text):  # type: ignore[no-untyped-def]
        return view(load(text))

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Output("case-risks-msg", "children"),
        Input("case-risks-apply", "n_clicks"),
        Input({"type": BACK, "case": ALL}, "n_clicks"),
        State({"type": ON, "case": ALL, "shock": ALL}, "value"),
        State({"type": ON, "case": ALL, "shock": ALL}, "id"),
        State({"type": SIZE, "case": ALL, "shock": ALL, "measure": ALL}, "value"),
        State({"type": SIZE, "case": ALL, "shock": ALL, "measure": ALL}, "id"),
        State({"type": WHY, "case": ALL, "shock": ALL, "measure": ALL}, "value"),
        State(payload_id, "value"),
        prevent_initial_call=True,
    )
    def _apply(_n, _back, on, on_ids, sizes, size_ids, whys, text):  # type: ignore[no-untyped-def]
        if not (ctx.triggered and ctx.triggered[0].get("value")):
            return no_update, no_update  # re-created buttons, not a click
        payload = load(text)
        trig = ctx.triggered_id
        if isinstance(trig, dict):
            new = shocks.take_back(payload, trig["case"])
            msg = f"The {trig['case']} case follows its risks again."
        else:
            k3 = [(i["case"], i["shock"], i["measure"]) for i in size_ids]
            new, msg = apply_edits(
                payload,
                {(i["case"], i["shock"]): v for i, v in zip(on_ids, on, strict=True)},
                dict(zip(k3, sizes, strict=True)),
                dict(zip(k3, whys, strict=True)),
            )
        return (no_update if new is payload else json.dumps(new, indent=2, default=str)), msg
