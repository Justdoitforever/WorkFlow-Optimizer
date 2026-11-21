"""Stage 4 "Drivers of value": candidate drivers ranked on evidence, for the analyst to confirm.

"Rank drivers" scores every line the model can move (revenue growth, segments, KPIs a revenue build uses,
margins, capex, tax) on broker coverage, estimate revisions, thesis / risk mentions, share of revenue and
value sensitivity (+1 point in the Stage 4 model, valued with Stage 5's engine), via
:mod:`erw.services.driver_rank`. The ranking and the analyst's ticks are stored in the stage payload at
``schedules.driver_rank``; the revenue build below works on the confirmed drivers.
"""

from __future__ import annotations

import json
from typing import Any

from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

P = "fc-rank"


def _load(text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(text) if text and text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def section() -> html.Div:
    return html.Div(
        [
            html.Div("Drivers of value (ranked on evidence)", className="erw-form-title mt-3"),
            html.Div(
                "What moves this company's value: each candidate is scored on how many brokers model it, how "
                "much they revised it, whether their thesis or risks name it, its share of revenue, and how "
                "much value per share moves when it moves 1 point in this model. Tick the drivers you agree "
                "with; the reasons and quotes are under each one.",
                className="erw-hint mb-1",
            ),
            html.Button(
                "Rank drivers", id=f"{P}-run", n_clicks=0, className="btn btn-outline-primary btn-sm"
            ),
            dcc.Loading(html.Div(id=f"{P}-msg", className="erw-hint"), type="dot"),
            html.Div(id=f"{P}-body"),
        ]
    )


def _pct(v: Any) -> str:
    return f"{v:+.1%}" if isinstance(v, (int, float)) else "–"


def render(payload: dict[str, Any]) -> Any:
    r = (payload.get("schedules") or {}).get("driver_rank") or {}
    cands = r.get("candidates") or []
    if not cands:
        return html.Div("Not ranked yet: press Rank drivers.", className="erw-muted")
    confirmed = set(r.get("confirmed") or [])
    head = html.Tr(
        [html.Th(t) for t in ("", "#", "Driver", "Score", "Value / share for +1 pt", "Brokers", "Why")]
    )
    rows = []
    for n, c in enumerate(cands, 1):
        ev = c.get("evidence") or {}
        sens = ev.get("sensitivity") or {}
        quotes = [
            html.Li(f"{m.get('broker') or ''} p.{m.get('page') or '?'}: “{m.get('text')}”")
            for m in ev.get("mentions") or []
        ]
        detail = html.Details(
            [
                html.Summary(c.get("reason") or "", className="erw-hint"),
                html.Div(
                    "Missing: " + "; ".join(c.get("missing") or []) if c.get("missing") else "",
                    className="erw-muted",
                ),
                html.Div(f"Moved in the model through: {c.get('via')}" if c.get("via") else ""),
                html.Ul(quotes) if quotes else html.Span(),
            ]
        )
        rows.append(
            html.Tr(
                [
                    html.Td(
                        dcc.Checklist(
                            id={"type": f"{P}-ok", "key": c["key"]},
                            options=[{"label": "", "value": "ok"}],
                            value=["ok"] if c["key"] in confirmed else [],
                        )
                    ),
                    html.Td(str(n)),
                    html.Td(
                        [html.Strong(c.get("label") or c["key"]), html.Div(c["key"], className="erw-muted")]
                    ),
                    html.Td(f"{c.get('score', 0):.0f}"),
                    html.Td(
                        (
                            f"EV {_pct(sens.get('delta_pct'))}"
                            if sens.get("measure") == "enterprise_value"
                            else f"{sens['delta']:+.2f} ({_pct(sens.get('delta_pct'))})"
                        )
                        if "delta" in sens
                        else "–"
                    ),
                    html.Td(", ".join(ev.get("brokers") or []) or "–"),
                    html.Td(detail),
                ]
            )
        )
    excluded = r.get("excluded") or []
    foot = (
        html.Div(
            "Not drivers (outcomes of the model): " + ", ".join(sorted({e["metric"] for e in excluded})),
            className="erw-muted",
        )
        if excluded
        else html.Span()
    )
    when = html.Div(
        f"Ranked {r.get('ranked_at', '')} across {r.get('brokers', 0)} broker model(s).",
        className="erw-muted",
    )
    return [
        html.Table([html.Thead(head), html.Tbody(rows)], className="table table-sm erw-table"),
        foot,
        when,
    ]


def _rank(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    from app.services import session_factory
    from erw.ingest import kpi_vocab as kv
    from erw.services import driver_rank as svc
    from erw.services.company_context import run_payloads

    parts = run_payloads(session_factory(), run_id)
    inputs = (parts.get("valuation") or {}).get("inputs") or None
    industry = kv.industry_of(parts.get("business") or {}) or None
    return svc.store(payload, svc.rank(run_id, payload, inputs, industry))


def register_callbacks(app, payload_id: Any) -> None:  # type: ignore[no-untyped-def]
    @app.callback(Output(f"{P}-body", "children"), Input(payload_id, "value"))
    def _render(payload_text):  # type: ignore[no-untyped-def]
        return render(_load(payload_text))

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Output(f"{P}-msg", "children"),
        Input(f"{P}-run", "n_clicks"),
        State(payload_id, "value"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _run(n, payload_text, run_id):  # type: ignore[no-untyped-def]
        if not n:
            return no_update, no_update
        payload = _load(payload_text)
        if not run_id or not (payload.get("schedules") or {}).get("base"):
            return no_update, "Needs a research run with a Stage 4 base year."
        try:
            new = _rank(run_id, payload)
        except Exception as exc:  # noqa: BLE001 - shown to the analyst
            return no_update, f"Could not rank: {exc}"
        n_c = len(new["schedules"]["driver_rank"]["candidates"])
        return json.dumps(new, indent=2, default=str), f"Ranked {n_c} candidate drivers."

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Input({"type": f"{P}-ok", "key": ALL}, "value"),
        State(payload_id, "value"),
        prevent_initial_call=True,
    )
    def _confirm(values, payload_text):  # type: ignore[no-untyped-def]
        if not ctx.triggered or not isinstance(ctx.triggered_id, dict):
            return no_update
        from erw.services import driver_rank as svc

        keys = [spec["id"]["key"] for spec in ctx.inputs_list[0]]
        chosen = [k for k, v in zip(keys, values, strict=False) if v]
        payload = _load(payload_text)
        if sorted(chosen) == sorted(svc.confirmed(payload)):
            return no_update
        return json.dumps(svc.confirm(payload, chosen), indent=2, default=str)
