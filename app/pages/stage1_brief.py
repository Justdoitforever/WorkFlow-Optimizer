"""Stage 1 work area: a structured Research Brief form (blueprint 1.1, 2.2 B, 2.4).

The form replaces the raw JSON box for Stage 1. It edits the same ``ResearchBrief`` payload: the
stage's payload textarea (``pid("payload", 1)``) stays the single source the review gate reads, and
one circular callback keeps the two in step:

* payload changes (run picked, draft created, saved, approved) -> fields are refilled
* any field changes -> the payload JSON is rebuilt; keys the form does not show are kept

Save, Submit and Approve stay on the review-gate bar, as for every other stage.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, ctx, html, no_update

from app.components.stage_panel import pid
from erw.domain.models import Framing, RunType, StageId
from erw.domain.stages import STAGES
from erw.domain.stages.stage1_brief import (
    SUGGESTED_QUESTIONS,
    SUGGESTED_RULES,
    apply_defaults,
    default_question,
)
from erw.services.scorecard import ACTIONS, METRICS, OPS, rule_label

STAGE = StageId.BRIEF
P = "brief"
N_CRITERIA = 5
N_QUESTIONS = 4
N_RULES = 4
STAGE_OPTIONS = [
    {"label": "2 · Business", "value": "2"},
    {"label": "3 · History", "value": "3"},
    {"label": "4 · Forecast", "value": "4"},
    {"label": "5 · Valuation", "value": "5"},
    {"label": "6 · View", "value": "6"},
]
OP_OPTIONS = [{"label": o, "value": o} for o in OPS]
METRIC_OPTIONS = [{"label": m.label, "value": m.id} for m in METRICS.values()]
ACTION_OPTIONS = [{"label": label, "value": a} for a, label in ACTIONS.items()]

RUN_TYPES = {
    RunType.NEW_IDEA: ("New stock idea", "bi-lightbulb"),
    RunType.EARNINGS_UPDATE: ("Earnings update", "bi-calendar-check"),
    RunType.PORTFOLIO_DECISION: ("Portfolio decision", "bi-pie-chart"),
    RunType.EVENT: ("Event (M&A, guidance, price move)", "bi-lightning"),
}
FRAMINGS = {
    Framing.SELL_SIDE: "Sell-side report (rating, price target)",
    Framing.BUY_SIDE: "Buy-side memo (own, size, exit)",
}
HORIZONS = ["3 months", "6 months", "12 months", "18 months", "24 months", "3 years", "5 years"]
DELIVERABLES = [
    "3-statement model",
    "Scenario analysis (base / upside / downside)",
    "DCF valuation",
    "Comparable-company multiples",
    "Sum-of-the-parts",
    "Reverse DCF (market-implied expectations)",
    "Investment memo",
    "Full research report",
    "Earnings update note",
]
CRITERIA_EXAMPLES = [
    "Buy if base-case 12-month return > 10%",
    "Avoid if membership renewal rate falls below 89%",
    "Trim if valuation exceeds 45x forward EPS",
    "",
    "",
]

# (field id suffix, component property) in callback order
FIELDS: list[tuple[str, str]] = [
    ("run-type", "value"),
    ("framing", "value"),
    ("question", "value"),
    ("company-name", "value"),
    ("ticker", "value"),
    ("cik", "value"),
    ("as-of", "value"),
    ("horizon", "value"),
    ("deadline", "value"),
    ("deliverables", "value"),
    ("deliverables-other", "value"),
    *[(f"criterion-{i}", "value") for i in range(N_CRITERIA)],
    *[(f"kq-{part}-{i}", "value") for i in range(N_QUESTIONS) for part in ("q", "stage", "why")],
    *[(f"rule-{part}-{i}", "value") for i in range(N_RULES) for part in ("metric", "op", "thr", "action")],
]


def fid(name: str) -> str:
    return f"{P}-{name}"


# ------------------------------------------------------------------ payload <-> fields (pure, tested)
def _load(payload_text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(payload_text) if payload_text and payload_text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def fields_from_payload(payload_text: str | None) -> list[Any]:
    """Field values, in FIELDS order, for a payload JSON string."""
    data = _load(payload_text)
    company = data.get("company") or {}
    deliverables = [str(d) for d in data.get("deliverables") or []]
    criteria = [str(c) for c in data.get("decision_criteria") or []]
    criteria += [""] * (N_CRITERIA - len(criteria))
    questions = [q for q in data.get("key_questions") or [] if isinstance(q, dict)][:N_QUESTIONS]
    questions += [{}] * (N_QUESTIONS - len(questions))
    rules = [r for r in data.get("decision_rules") or [] if isinstance(r, dict)][:N_RULES]
    rules += [{}] * (N_RULES - len(rules))
    kq_values: list[Any] = []
    for q in questions:
        stage = q.get("stage")
        kq_values += [q.get("question", ""), str(stage) if stage else None, q.get("why", "")]
    rule_values: list[Any] = []
    for r in rules:
        thr = r.get("threshold")
        pct = round(thr * 100, 4) if isinstance(thr, (int, float)) and not isinstance(thr, bool) else None
        rule_values += [r.get("metric") or None, r.get("op") or ">=", pct, r.get("action") or "own"]
    return [
        data.get("run_type") or RunType.NEW_IDEA.value,
        data.get("framing") or Framing.SELL_SIDE.value,
        data.get("question", ""),
        company.get("name", ""),
        company.get("ticker", ""),
        company.get("cik", ""),
        data.get("as_of_date") or None,
        data.get("horizon") or None,
        data.get("deadline") or None,
        [d for d in deliverables if d in DELIVERABLES],
        "\n".join(d for d in deliverables if d not in DELIVERABLES),
        *criteria[: N_CRITERIA - 1],
        # anything past the last row stays in the last row, one per line, so nothing is lost
        "\n".join(c for c in criteria[N_CRITERIA - 1 :] if c),
        *kq_values,
        *rule_values,
    ]


def payload_from_fields(payload_text: str | None, values: list[Any]) -> str:
    """Rebuild the payload JSON from field values, keeping keys the form does not cover."""
    v = dict(zip([name for name, _ in FIELDS], values, strict=True))
    data = _load(payload_text)
    company = dict(data.get("company") or {})
    company.update(
        name=(v["company-name"] or "").strip(),
        ticker=(v["ticker"] or "").strip().upper(),
        cik=(v["cik"] or "").strip(),
    )
    other = [line.strip() for line in (v["deliverables-other"] or "").splitlines() if line.strip()]
    criteria: list[str] = []
    for i in range(N_CRITERIA):
        text = v[f"criterion-{i}"] or ""
        lines = text.splitlines() if i == N_CRITERIA - 1 else [text]
        criteria += [c.strip() for c in lines if c.strip()]
    data.update(
        question=(v["question"] or "").strip(),
        company=company,
        as_of_date=v["as-of"] or "",
        horizon=v["horizon"] or "",
        framing=v["framing"] or Framing.SELL_SIDE.value,
        run_type=v["run-type"] or RunType.NEW_IDEA.value,
        deliverables=[d for d in DELIVERABLES if d in (v["deliverables"] or [])] + other,
        decision_criteria=criteria,
        deadline=v["deadline"] or "",
    )
    for key, rows in (
        ("key_questions", _questions_from(v, data.get("key_questions"))),
        ("decision_rules", _rules_from(v, data.get("decision_rules"))),
    ):
        if rows or key in data:  # don't add empty lists to briefs that never had them
            data[key] = rows
    return json.dumps(apply_defaults(data), indent=2, default=str)


def _questions_from(v: dict[str, Any], old: Any) -> list[dict[str, Any]]:
    out = []
    for i in range(N_QUESTIONS):
        text = (v[f"kq-q-{i}"] or "").strip()
        if not text:
            continue
        try:
            stage = int(v[f"kq-stage-{i}"] or 0)
        except (TypeError, ValueError):
            stage = 0
        out.append({"question": text, "stage": stage, "why": (v[f"kq-why-{i}"] or "").strip()})
    extra = [q for q in old or [] if isinstance(q, dict)][N_QUESTIONS:]  # rows past the form are kept
    return out + extra


def _rules_from(v: dict[str, Any], old: Any) -> list[dict[str, Any]]:
    out = []
    for i in range(N_RULES):
        metric = v[f"rule-metric-{i}"] or ""
        thr = v[f"rule-thr-{i}"]
        if not metric and thr in (None, ""):
            continue
        try:
            threshold = round(float(thr) / 100, 6) if thr not in (None, "") else None
        except (TypeError, ValueError):
            threshold = None
        out.append(
            {
                "metric": metric,
                "op": v[f"rule-op-{i}"] or ">=",
                "threshold": threshold,
                "action": v[f"rule-action-{i}"] or "own",
                "label": "",
            }
        )
    extra = [r for r in old or [] if isinstance(r, dict)][N_RULES:]
    return out + extra


def suggest(payload_text: str | None) -> str:
    """Fill empty key-question rows (and the rules, if there are none) with the research type's
    suggestions. Existing questions and rules are kept."""
    data = _load(payload_text)
    run_type = data.get("run_type") or RunType.NEW_IDEA.value
    questions = [q for q in data.get("key_questions") or [] if isinstance(q, dict) and q.get("question")]
    have = {str(q.get("question", "")).strip().lower() for q in questions}
    for text, stage, why in SUGGESTED_QUESTIONS.get(run_type, SUGGESTED_QUESTIONS[RunType.NEW_IDEA.value]):
        if len(questions) >= N_QUESTIONS:
            break
        if text.lower() not in have:
            questions.append({"question": text, "stage": stage, "why": why})
    data["key_questions"] = questions
    if not [r for r in data.get("decision_rules") or [] if isinstance(r, dict) and r.get("metric")]:
        data["decision_rules"] = [dict(r, label="") for r in SUGGESTED_RULES]
    return json.dumps(data, indent=2, default=str)


def checklist(payload_text: str | None) -> list[Any]:
    """Approval-rule checklist for the brief, one line per requirement."""
    issues = STAGES[STAGE].approval_issues(_load(payload_text))
    used = set(_load(payload_text).get("defaults_used") or [])
    checks = [
        ("Question", "question is empty"),
        ("Company ticker or CIK", "company needs a ticker or CIK"),
        ("As-of date", "as_of_date is empty"),
        ("Horizon", "horizon is empty"),
        ("Deadline", "deadline is empty"),
        ("At least one deliverable", "deliverables is empty"),
        ("At least 2 key questions", "need at least 2 key questions"),
        ("Each key question has a stage", "key question "),
        ("Decision rules complete", "decision rule "),
        ("At least 2 decision criteria", "need at least 2 decision criteria"),
    ]

    def bad(match: str) -> bool:
        # a trailing space means "any issue starting with this", e.g. "key question 2 needs a stage"
        return any(i == match or (match.endswith(" ") and i.startswith(match)) for i in issues)

    default_of = {
        "Question": "question",
        "As-of date": "as_of_date",
        "Horizon": "horizon",
        "Deadline": "deadline",
        "At least 2 key questions": "key_questions",
        "At least 2 decision criteria": "decision_rules",
    }
    return [
        html.Li(
            [
                html.I(className="bi bi-x-circle" if bad(issue) else "bi bi-check-circle-fill"),
                label,
                html.Span("default", className="erw-default-tag") if default_of.get(label) in used else None,
            ],
            className="erw-check-bad" if bad(issue) else "erw-check-ok",
        )
        for label, issue in checks
    ]


def defaults_note(payload_text: str | None) -> Any:
    """One line saying which defaults the brief is using (shown on the optional panel)."""
    data = _load(payload_text)
    used = set(data.get("defaults_used") or [])
    if not used:
        return html.Span("You've set every field yourself.", className="erw-muted")
    parts = []
    if "question" in used:
        parts.append(f"question “{data.get('question') or default_question(data.get('company'))}”")
    if "key_questions" in used:
        n = len(data.get("key_questions") or [])
        kind = RUN_TYPES.get(RunType(data.get("run_type") or RunType.NEW_IDEA.value), ("research",))[0]
        parts.append(f"{n} key questions for a {kind.lower()}")
    if "decision_rules" in used:
        parts.append("rules: " + "; ".join(rule_label(r) for r in data.get("decision_rules") or []))
    if used & {"horizon", "as_of_date", "deadline"}:
        parts.append(
            f"{data.get('horizon')} horizon, as of {data.get('as_of_date')}, due {data.get('deadline')}"
        )
    return html.Span(["Using defaults: ", "; ".join(parts), "."])


# ------------------------------------------------------------------ layout
def _field(label: str, component: Any, hint: str = "", required: bool = False) -> html.Div:
    children: list[Any] = [
        html.Label(
            [label, html.Span(" *", className="erw-req") if required else None], className="erw-label"
        ),
        component,
    ]
    if hint:
        children.append(html.Small(hint, className="erw-hint"))
    return html.Div(children, className="erw-field")


def _section(title: str, number: int, children: list[Any]) -> html.Div:
    return html.Div(
        [
            html.Div([html.Span(str(number), className="erw-step-num"), title], className="erw-form-title"),
            *children,
        ],
        className="erw-form-section",
    )


def work_area() -> html.Div:
    """The Stage 1 center card body: company and expected deliverables (required), an optional panel
    for direction, and the approval checklist."""
    return html.Div(
        [
            html.Div(
                [
                    html.I(className="bi bi-lightning-charge"),
                    "Name the company, tick the expected deliverables and choose who the research is "
                    "for: the rest of the brief has defaults, so you can approve this stage straight away. Open “Give the research more "
                    "direction” to set your own.",
                ],
                className="erw-plan-note mb-3",
            ),
            _section(
                "Company",
                1,
                [
                    dbc.Row(
                        [
                            dbc.Col(
                                _field(
                                    "Company name",
                                    dbc.Input(id=fid("company-name"), placeholder="Costco Wholesale"),
                                    required=False,
                                ),
                                md=6,
                            ),
                            dbc.Col(
                                _field(
                                    "Ticker",
                                    dbc.Input(id=fid("ticker"), placeholder="COST", className="erw-upper"),
                                    required=True,
                                ),
                                md=3,
                            ),
                            dbc.Col(
                                _field(
                                    "SEC CIK",
                                    dbc.Input(id=fid("cik"), placeholder="0000909832"),
                                    "Ticker or CIK",
                                    required=False,
                                ),
                                md=3,
                            ),
                        ],
                        className="g-3",
                    )
                ],
            ),
            _section(
                "Expected deliverables",
                2,
                [
                    html.Small(
                        [
                            html.Span("Required. ", className="erw-req"),
                            "Tick at least one; the standard set is pre-ticked when a run starts.",
                        ],
                        className="erw-hint d-block mb-2",
                    ),
                    dbc.Checklist(
                        id=fid("deliverables"),
                        options=[{"label": d, "value": d} for d in DELIVERABLES],
                        value=[],
                        className="erw-checkgrid",
                    ),
                    _field(
                        "Other deliverables",
                        dbc.Textarea(id=fid("deliverables-other"), placeholder="One per line", rows=2),
                        required=False,
                    ),
                ],
            ),
            _section(
                "Who the research is for",
                3,
                [
                    _field(
                        "Framing",
                        dbc.RadioItems(
                            id=fid("framing"),
                            options=[{"label": label, "value": f.value} for f, label in FRAMINGS.items()],
                            value=Framing.SELL_SIDE.value,
                            className="erw-segmented",
                            inputClassName="btn-check",
                            labelClassName="btn btn-outline-secondary btn-sm",
                            labelCheckedClassName="active",
                        ),
                        "Picks the Stage 6 report template (rating and price target, or own / size / exit) "
                        "and the decision criteria; the model is the same. A new run starts with the "
                        "framing you chose last.",
                        required=True,
                    ),
                ],
            ),
            html.Details(
                [
                    html.Summary(
                        [
                            html.Span(
                                [html.I(className="bi bi-sliders"), "Give the research more direction"],
                                className="erw-optional-title",
                            ),
                            html.Span("Optional · defaults used if left blank", className="erw-default-tag"),
                            html.Div(id=fid("defaults"), className="erw-optional-note"),
                        ]
                    ),
                    _section(
                        "What is the research for?",
                        4,
                        [
                            _field(
                                "Research type",
                                dbc.RadioItems(
                                    id=fid("run-type"),
                                    options=[
                                        {
                                            "label": html.Span([html.I(className=f"bi {icon}"), label]),
                                            "value": rt.value,
                                        }
                                        for rt, (label, icon) in RUN_TYPES.items()
                                    ],
                                    value=RunType.NEW_IDEA.value,
                                    className="erw-segmented",
                                    inputClassName="btn-check",
                                    labelClassName="btn btn-outline-secondary btn-sm",
                                    labelCheckedClassName="active",
                                ),
                            ),
                            _field(
                                "Research question",
                                dbc.Textarea(
                                    id=fid("question"),
                                    placeholder="One clear question, e.g. Is Costco's membership model worth "
                                    "a premium multiple after the fee increase?",
                                    rows=2,
                                ),
                                "Optional. Left blank, it becomes “Is <company> attractive to own over the "
                                "next <horizon>?”.",
                            ),
                        ],
                    ),
                    _section(
                        "Key questions",
                        5,
                        [
                            html.Div(
                                [
                                    html.Small(
                                        "Optional. Left blank, the research type's standard questions are "
                                        "used as guidance. Write your own (2-4, each with the stage that "
                                        "answers it) and Stage 6 needs an evidenced answer to each before "
                                        "approval.",
                                        className="erw-hint",
                                    ),
                                    dbc.Button(
                                        [html.I(className="bi bi-magic"), "Suggest from research type"],
                                        id=fid("kq-suggest"),
                                        n_clicks=0,
                                        size="sm",
                                        color="outline-secondary",
                                    ),
                                ],
                                className="erw-kq-head",
                            ),
                            *[
                                html.Div(
                                    [
                                        dbc.InputGroup(
                                            [
                                                dbc.InputGroupText(str(i + 1)),
                                                dbc.Input(
                                                    id=fid(f"kq-q-{i}"),
                                                    placeholder="Key question" if i < 2 else "Optional",
                                                ),
                                                dbc.Select(
                                                    id=fid(f"kq-stage-{i}"),
                                                    options=STAGE_OPTIONS,
                                                    placeholder="Answered in…",
                                                    className="erw-kq-stage",
                                                ),
                                            ],
                                            size="sm",
                                        ),
                                        dbc.Input(
                                            id=fid(f"kq-why-{i}"),
                                            placeholder="Why it matters for the decision (optional)",
                                            size="sm",
                                            className="erw-kq-why",
                                        ),
                                    ],
                                    className="erw-kq-row",
                                )
                                for i in range(N_QUESTIONS)
                            ],
                        ],
                    ),
                    _section(
                        "Decision criteria",
                        6,
                        [
                            html.Div("Checked rules (scorecard)", className="erw-label"),
                            html.Small(
                                "Rules the app checks against the approved valuation and shows as a "
                                "scorecard in Stage 6. Rules with the same action must all be met for that "
                                "action to trigger. Thresholds are in %.",
                                className="erw-hint d-block mb-2",
                            ),
                            *[
                                html.Div(
                                    [
                                        dbc.Select(
                                            id=fid(f"rule-action-{i}"),
                                            options=ACTION_OPTIONS,
                                            value="own",
                                            size="sm",
                                        ),
                                        html.Span("if", className="erw-muted"),
                                        dbc.Select(
                                            id=fid(f"rule-metric-{i}"),
                                            options=METRIC_OPTIONS,
                                            placeholder="Metric…",
                                            size="sm",
                                        ),
                                        dbc.Select(
                                            id=fid(f"rule-op-{i}"), options=OP_OPTIONS, value=">=", size="sm"
                                        ),
                                        dbc.InputGroup(
                                            [
                                                dbc.Input(
                                                    id=fid(f"rule-thr-{i}"),
                                                    type="number",
                                                    step="any",
                                                    placeholder="15" if i == 0 else "",
                                                ),
                                                dbc.InputGroupText("%"),
                                            ],
                                            size="sm",
                                        ),
                                    ],
                                    className="erw-rule-row",
                                )
                                for i in range(N_RULES)
                            ],
                            html.Div("Other criteria (free text)", className="erw-label mt-3"),
                            html.Small(
                                "Anything the scorecard can't compute, e.g. a KPI threshold. Rules and free "
                                "text together need at least two criteria.",
                                className="erw-hint d-block mb-2",
                            ),
                            *[
                                dbc.InputGroup(
                                    [
                                        dbc.InputGroupText(str(i + 1)),
                                        dbc.Input(
                                            id=fid(f"criterion-{i}"),
                                            placeholder=CRITERIA_EXAMPLES[i] or "Optional",
                                        ),
                                    ],
                                    size="sm",
                                    className="mb-2",
                                )
                                for i in range(N_CRITERIA)
                            ],
                        ],
                    ),
                    _section(
                        "Timing",
                        7,
                        [
                            dbc.Row(
                                [
                                    dbc.Col(
                                        _field(
                                            "As-of date",
                                            dbc.Input(id=fid("as-of"), type="date"),
                                            "Data and prices as of this date",
                                        ),
                                        md=4,
                                    ),
                                    dbc.Col(
                                        _field(
                                            "Investment horizon",
                                            dbc.Select(
                                                id=fid("horizon"),
                                                options=[{"label": h, "value": h} for h in HORIZONS],
                                                placeholder="Choose…",
                                            ),
                                        ),
                                        md=4,
                                    ),
                                    dbc.Col(
                                        _field(
                                            "Deadline",
                                            dbc.Input(id=fid("deadline"), type="date"),
                                            "When the view is due",
                                        ),
                                        md=4,
                                    ),
                                ],
                                className="g-3",
                            )
                        ],
                    ),
                ],
                className="erw-optional",
                open=False,
            ),
            html.Div(
                [
                    html.Div(
                        [html.I(className="bi bi-list-check"), "Brief checklist"], className="erw-form-title"
                    ),
                    html.Ul(id=fid("checklist"), className="erw-checklist"),
                    html.Small(
                        "Fields fill the stage output below. "
                        "Press Save draft on the review-gate bar to keep them.",
                        className="erw-hint",
                    ),
                ],
                className="erw-form-section erw-form-aside",
            ),
        ],
        className="erw-form",
    )


# ------------------------------------------------------------------ callbacks
def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    payload = pid("payload", STAGE)

    @app.callback(
        Output(payload, "value", allow_duplicate=True),
        Output(fid("checklist"), "children"),
        Output(fid("defaults"), "children"),
        *[Output(fid(name), prop) for name, prop in FIELDS],
        Input(payload, "value"),
        *[Input(fid(name), prop) for name, prop in FIELDS],
        prevent_initial_call=True,
    )
    def _sync(payload_text, *values):  # type: ignore[no-untyped-def]
        if ctx.triggered_id == payload:
            return (
                no_update,
                checklist(payload_text),
                defaults_note(payload_text),
                *fields_from_payload(payload_text),
            )
        new_payload = payload_from_fields(payload_text, list(values))
        # choices that change default questions refresh the form; typed fields are left alone
        refresh = ctx.triggered_id in {fid("run-type"), fid("framing"), fid("horizon")}
        fields = fields_from_payload(new_payload) if refresh else [no_update] * len(FIELDS)
        return new_payload, checklist(new_payload), defaults_note(new_payload), *fields

    @app.callback(
        Output(payload, "value", allow_duplicate=True),
        Input(fid("kq-suggest"), "n_clicks"),
        State(payload, "value"),
        prevent_initial_call=True,
    )
    def _suggest(n, payload_text):  # type: ignore[no-untyped-def]
        if not n:
            return no_update
        return suggest(payload_text)
