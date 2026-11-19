""" "What this stage builds on": the inherited inputs of a stage, made readable (docs/stage-contract.md §2).

Every stage works from the APPROVED outputs of the stages before it (``StageInput.inherited``, keyed
brief / business / history / forecast / valuation / view). This section shows them as one small card
per upstream stage (version, approval date, the few fields that matter, a button to open that stage)
instead of raw JSON, and lets the analyst override a single inherited value for this stage only, with
a reason. Overrides never change the upstream record; to change that, edit it at its own stage, which
marks this stage STALE.

Component ids kept from the generic panel: ``pid("inherited", stage)`` (raw JSON, now under
"Advanced") is still filled by the Research tab's render callback; the cards are built from it here.
``pid("overrides", stage)`` is still the value Save draft stores.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, MATCH, Input, Output, State, ctx, dcc, html, no_update

from app.components.stage_panel import pid
from erw.domain.models import StageId
from erw.domain.stages import STAGES

KEY_TO_STAGE = {s.key: s for s in StageId}
REASONS = "_override_reasons"


# ------------------------------------------------------------------ pure helpers (tested)
def load(text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(text) if text and text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _money(v: Any) -> str:
    return f"${v:,.2f}" if isinstance(v, (int, float)) and not isinstance(v, bool) else "-"


def _pct(v: Any) -> str:
    return f"{v:.0%}" if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)


def _count_drivers(drivers: list[Any]) -> int:
    n = 0
    for d in drivers or []:
        if isinstance(d, dict):
            n += 1 + _count_drivers(d.get("children") or [])
    return n


def _names(items: list[Any], key: str, limit: int = 5) -> str:
    names = [str(i.get(key, "")) for i in items or [] if isinstance(i, dict) and i.get(key)]
    more = f" +{len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more if names else "none"


def summary_rows(key: str, p: dict[str, Any]) -> list[tuple[str, str]]:
    """The few fields that matter for each upstream stage, as (label, value) rows."""
    if key == "brief":
        co = p.get("company") or {}
        crit = [c for c in p.get("decision_criteria") or [] if str(c).strip()]
        return [
            ("Question", p.get("question") or "-"),
            ("Company", f"{co.get('name') or '-'} ({co.get('ticker') or co.get('cik') or '-'})"),
            ("As-of / horizon", f"{p.get('as_of_date') or '-'} · {p.get('horizon') or '-'}"),
            ("Framing", str(p.get("framing") or "-").replace("_", " ")),
            ("Decision criteria", "; ".join(crit) if crit else "none"),
        ]
    if key == "business":
        return [
            ("Industry pack", p.get("industry_pack_id") or "-"),
            ("Peers", f"{len(p.get('peers') or [])}: {_names(p.get('peers') or [], 'ticker')}"),
            ("Drivers", f"{_count_drivers(p.get('driver_tree') or [])} in the driver tree"),
            ("KPIs", f"{len(p.get('kpis') or [])}: {_names(p.get('kpis') or [], 'name', 4)}"),
            ("External factors", f"{len(p.get('external_factors') or [])}"),
        ]
    if key == "history":
        facts = p.get("facts") or []
        approved = sum(1 for f in facts if isinstance(f, dict) and f.get("status") == "approved")
        flags = [f for f in p.get("flags") or [] if isinstance(f, dict)]
        open_flags = [f for f in flags if f.get("status") == "open"]
        periods = sorted({str(f.get("period")) for f in facts if isinstance(f, dict) and f.get("period")})
        return [
            ("Facts", f"{approved} approved of {len(facts)}"),
            ("Periods", ", ".join(periods[-4:]) if periods else "-"),
            ("Flags", f"{len(flags)} raised, {len(open_flags)} open"),
            ("Statements tie", "yes" if p.get("statements_tie") else "no"),
        ]
    if key == "forecast":
        weights = p.get("case_weights") or {}
        checks = p.get("model_checks") or {}
        cases = list(weights) or list((p.get("statements") or {}).keys())
        return [
            ("Cases", ", ".join(f"{c} {_pct(weights[c])}" if c in weights else c for c in cases) or "-"),
            ("Assumptions", f"{len(p.get('assumptions') or [])} driver rows"),
            ("Model checks", f"{sum(1 for ok in checks.values() if ok)} of {len(checks)} pass"),
        ]
    if key == "valuation":
        ff = [f for f in p.get("football_field") or [] if isinstance(f, dict)]
        per_case = [f for f in ff if f.get("case") not in ("probability-weighted", "current price")]
        weighted = next((f.get("blended") for f in ff if f.get("case") == "probability-weighted"), None)
        wacc = (p.get("wacc_build") or {}).get("wacc")
        methods = sorted({str(m.get("method")) for m in p.get("methods") or [] if isinstance(m, dict)})
        return [
            (
                "Value per case",
                ", ".join(f"{f.get('case')} {_money(f.get('blended'))}" for f in per_case) or "-",
            ),
            ("Weighted value", _money(weighted)),
            ("Methods", ", ".join(methods) or "-"),
            ("WACC", _pct(wacc) if wacc is not None else "-"),
        ]
    if key == "view":
        rng = p.get("fair_value_range") or []
        return [
            ("View", p.get("rating_or_conviction") or "-"),
            ("Price target / value", _money(p.get("price_target"))),
            ("Fair value range", " – ".join(_money(x) for x in rng) or "-"),
        ]
    return [(k.replace("_", " "), "set") for k, v in p.items() if v][:6]


def field_options(inherited: dict[str, Any]) -> list[dict[str, str]]:
    """Fields the analyst can override for this stage: top-level fields of each inherited payload."""
    out = []
    for key, payload in inherited.items():
        if not isinstance(payload, dict):
            continue
        title = STAGES[KEY_TO_STAGE[key]].title if key in KEY_TO_STAGE else key
        for field in payload:
            if field.startswith("_"):
                continue
            out.append({"label": f"{title} → {field.replace('_', ' ')}", "value": f"{key}.{field}"})
    return out


def apply_override(
    overrides_text: str | None, inherited: dict[str, Any], target: str, value_text: str, reason: str
) -> dict[str, Any]:
    """Override one inherited field for this stage only. ``StageInput.effective()`` replaces a whole
    stage key, so the override carries the full inherited payload with the one field changed, plus the
    reason under ``_override_reasons``. Values are parsed as JSON when they can be (numbers, lists)."""
    key, field = target.split(".", 1)
    overrides = load(overrides_text)
    base = dict(overrides.get(key) or inherited.get(key) or {})
    try:
        value: Any = json.loads(value_text)
    except (json.JSONDecodeError, TypeError):
        value = value_text
    base[field] = value
    reasons = dict(base.get(REASONS) or {})
    reasons[field] = reason.strip()
    base[REASONS] = reasons
    overrides[key] = base
    return overrides


def override_rows(
    overrides: dict[str, Any], inherited: dict[str, Any]
) -> list[tuple[str, str, Any, Any, str]]:
    """(stage key, field, inherited value, override value, reason) for each field that differs."""
    rows = []
    for key, payload in overrides.items():
        if not isinstance(payload, dict):
            continue
        base = inherited.get(key) or {}
        reasons = payload.get(REASONS) or {}
        for field, value in payload.items():
            if field == REASONS or base.get(field) == value:
                continue
            rows.append((key, field, base.get(field), value, str(reasons.get(field, ""))))
    return rows


# ------------------------------------------------------------------ layout
def _short(v: Any, n: int = 80) -> str:
    s = v if isinstance(v, str) else json.dumps(v, default=str)
    return s if len(s) <= n else s[: n - 1] + "…"


def section(stage: StageId) -> html.Details:
    """Collapsed, full-width section shown above the review gate."""
    first = stage == StageId.BRIEF
    body: list[Any] = [
        html.P(
            "This stage starts from the approved outputs of the stages before it. They are copied in when "
            "you create a draft, so you can see exactly which version this work rests on. If an earlier "
            "stage is edited and re-approved, this stage turns STALE until you re-run or re-approve it.",
            className="erw-muted mb-3",
        ),
        html.Div(id=pid("inh-cards", stage), className="erw-inh-cards"),
    ]
    if first:
        body = [
            html.P(
                "Stage 1 is the start of the run: nothing is inherited. Your inputs go under Add inputs.",
                className="erw-muted mb-0",
            ),
            html.Div(id=pid("inh-cards", stage), style={"display": "none"}),
        ]
    override_form = html.Div(
        [
            html.Div(
                [html.I(className="bi bi-sliders"), "Override a value for this stage only"],
                className="erw-form-title",
            ),
            html.Small(
                "Use when this stage needs a different input than the approved one (for example a newer "
                "share count). The earlier stage is not changed. Press Save draft to keep it.",
                className="erw-hint d-block mb-2",
            ),
            dbc.Row(
                [
                    dbc.Col(
                        dbc.Select(id=pid("ovr-field", stage), placeholder="Field to override…", size="sm"),
                        md=4,
                    ),
                    dbc.Col(
                        dbc.Input(
                            id=pid("ovr-value", stage),
                            placeholder="New value (text, number or JSON)",
                            size="sm",
                        ),
                        md=3,
                    ),
                    dbc.Col(
                        dbc.Input(id=pid("ovr-reason", stage), placeholder="Reason (required)", size="sm"),
                        md=3,
                    ),
                    dbc.Col(
                        dbc.Button(
                            [html.I(className="bi bi-plus-lg"), "Add override"],
                            id=pid("ovr-apply", stage),
                            n_clicks=0,
                            size="sm",
                            color="outline-secondary",
                            className="w-100",
                        ),
                        md=2,
                    ),
                ],
                className="g-2",
            ),
            html.Div(id=pid("ovr-msg", stage), className="mt-2"),
            html.Div(id=pid("ovr-list", stage), className="mt-2"),
        ],
        className="erw-report-block mt-3",
        style={"display": "none"} if first else None,
    )
    advanced = html.Details(
        [
            html.Summary("Advanced: inherited data and overrides as JSON"),
            html.Pre(id=pid("inherited", stage), className="erw-col-scroll mt-2"),
            html.Small('Overrides, JSON keyed by stage (e.g. {"business": {...}}).', className="erw-help"),
            dcc.Textarea(id=pid("overrides", stage), value="{}", style={"height": "90px"}),
        ],
        className="erw-history",
    )
    return html.Details(
        [
            html.Summary(
                [
                    html.I(className="bi bi-box-arrow-in-down-right"),
                    html.Span("What this stage builds on", className="erw-inh-title"),
                    html.Span(id=pid("inh-count", stage), className="erw-count"),
                ],
                className="erw-inh-summary",
            ),
            html.Div([*body, override_form, advanced], className="erw-inh-body"),
        ],
        className="erw-card erw-inh",
    )


def _card(
    key: str, payload: dict[str, Any], meta: dict[str, Any], overridden: set[str], here: StageId
) -> html.Div:
    stage = KEY_TO_STAGE.get(key)
    title = STAGES[stage].title if stage else key
    rows = summary_rows(key, payload)
    sub = (
        f"v{meta['version']} · approved {meta['approved_at']:%d %b %Y}"
        + (f" by {meta['by']}" if meta.get("by") else "")
        if meta.get("approved_at")
        else "approved"
    )
    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        [
                            html.Div(title, className="erw-inh-card-title"),
                            html.Div(sub, className="erw-muted"),
                        ]
                    ),
                    dbc.Button(
                        ["Open", html.I(className="bi bi-arrow-right ms-1")],
                        id={"type": "inh-goto", "from": int(here), "to": int(stage) if stage else 0},
                        n_clicks=0,
                        size="sm",
                        color="link",
                        className="p-0",
                    )
                    if stage
                    else None,
                ],
                className="erw-inh-card-head",
            ),
            html.Dl(
                [x for label, value in rows for x in (html.Dt(label), html.Dd(value))],
                className="erw-inh-dl",
            ),
            html.Div(
                [html.Span("Overridden here: ", className="fw-semibold"), ", ".join(sorted(overridden))],
                className="erw-inh-override",
            )
            if overridden
            else None,
        ],
        className="erw-inh-card",
    )


def _override_list(overrides: dict[str, Any], inherited: dict[str, Any]) -> Any:
    rows = override_rows(overrides, inherited)
    if not rows:
        return html.Small(
            "No overrides: this stage uses the approved values as they are.", className="erw-muted"
        )
    return html.Table(
        [
            html.Thead(html.Tr([html.Th(h) for h in ("Field", "Approved value", "Used here", "Reason")])),
            html.Tbody(
                [
                    html.Tr(
                        [
                            html.Td(f"{key} → {field.replace('_', ' ')}"),
                            html.Td(_short(old) if old is not None else "-"),
                            html.Td(_short(new), className="fw-semibold"),
                            html.Td(reason or html.Span("no reason", className="text-danger")),
                        ]
                    )
                    for key, field, old, new, reason in rows
                ]
            ),
        ],
        className="table table-sm mb-0",
    )


# ------------------------------------------------------------------ callbacks
def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    from app.services import workflow  # late import: keeps this module importable without a database

    @app.callback(
        Output(pid("inh-cards", MATCH), "children"),
        Output(pid("inh-count", MATCH), "children"),
        Output(pid("ovr-field", MATCH), "options"),
        Output(pid("overrides", MATCH), "value", allow_duplicate=True),
        Output(pid("ovr-list", MATCH), "children"),
        Input(pid("inherited", MATCH), "children"),
        State("research-run", "value"),
        State(pid("inherited", MATCH), "id"),
        prevent_initial_call=True,
    )
    def _cards(inherited_text, run_id, comp_id):  # type: ignore[no-untyped-def]
        stage = StageId(comp_id["stage"])
        inherited = load(inherited_text)
        overrides: dict[str, Any] = {}
        meta: dict[str, dict[str, Any]] = {}
        if run_id:
            wf = workflow()
            current = wf.current(run_id, stage)
            if current is not None:
                overrides = dict(current.input.overrides)
            for up in stage.upstream:
                out = wf.approved(run_id, up)
                if out is not None:
                    meta[up.key] = {
                        "version": out.version,
                        "approved_at": out.approved_at,
                        "by": out.approved_by,
                    }
        if not inherited:
            msg = (
                "Nothing inherited yet."
                if stage == StageId.BRIEF
                else "Earlier stages are not all approved yet; approve them first, then create a draft here."
            )
            cards: Any = html.Small(msg, className="erw-muted")
        else:
            cards = [
                _card(
                    k,
                    v,
                    meta.get(k, {}),
                    {f for _, f, *_ in override_rows({k: overrides.get(k)}, inherited)}
                    if isinstance(overrides.get(k), dict)
                    else set(),
                    stage,
                )
                for k, v in inherited.items()
                if isinstance(v, dict)
            ]
        n = len(inherited)
        count = f"{n} earlier stage{'s' if n != 1 else ''}" if n else ""
        if overrides:
            count += f" · {len(override_rows(overrides, inherited))} override(s)"
        return (
            cards,
            count,
            field_options(inherited),
            json.dumps(overrides, indent=2, default=str),
            _override_list(overrides, inherited),
        )

    @app.callback(
        Output(pid("overrides", MATCH), "value", allow_duplicate=True),
        Output(pid("ovr-list", MATCH), "children", allow_duplicate=True),
        Output(pid("ovr-msg", MATCH), "children"),
        Input(pid("ovr-apply", MATCH), "n_clicks"),
        State(pid("ovr-field", MATCH), "value"),
        State(pid("ovr-value", MATCH), "value"),
        State(pid("ovr-reason", MATCH), "value"),
        State(pid("overrides", MATCH), "value"),
        State(pid("inherited", MATCH), "children"),
        prevent_initial_call=True,
    )
    def _apply(n, target, value, reason, overrides_text, inherited_text):  # type: ignore[no-untyped-def]
        if not n:
            return no_update, no_update, no_update
        if not target or value in (None, "") or not (reason or "").strip():
            return (
                no_update,
                no_update,
                dbc.Alert(
                    "Pick a field, enter a value and give a reason.", color="warning", className="py-1 mb-0"
                ),
            )
        inherited = load(inherited_text)
        overrides = apply_override(overrides_text, inherited, target, str(value), reason)
        return (
            json.dumps(overrides, indent=2, default=str),
            _override_list(overrides, inherited),
            dbc.Alert(
                "Override added. Press Save draft on the review-gate bar to keep it.",
                color="info",
                className="py-1 mb-0",
                duration=6000,
            ),
        )

    @app.callback(
        Output("research-stage-tabs", "value", allow_duplicate=True),
        Input({"type": "inh-goto", "from": ALL, "to": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def _goto(_clicks):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered[0].get("value"):
            return no_update
        return str(trig["to"])
