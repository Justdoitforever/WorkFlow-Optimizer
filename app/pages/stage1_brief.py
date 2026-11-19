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
from dash import Input, Output, ctx, html, no_update

from app.components.stage_panel import pid
from erw.domain.models import Framing, RunType, StageId
from erw.domain.stages import STAGES

STAGE = StageId.BRIEF
P = "brief"
N_CRITERIA = 5

RUN_TYPES = {
    RunType.NEW_IDEA: ("New stock idea", "bi-lightbulb"),
    RunType.EARNINGS_UPDATE: ("Earnings update", "bi-calendar-check"),
    RunType.PORTFOLIO_DECISION: ("Portfolio decision", "bi-pie-chart"),
    RunType.EVENT: ("Event (M&A, guidance, price move)", "bi-lightning"),
}
FRAMINGS = {
    Framing.BUY_SIDE: "Buy-side memo (own, size, exit)",
    Framing.SELL_SIDE: "Sell-side report (rating, price target)",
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
    return [
        data.get("run_type") or RunType.NEW_IDEA.value,
        data.get("framing") or Framing.BUY_SIDE.value,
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
        framing=v["framing"] or Framing.BUY_SIDE.value,
        run_type=v["run-type"] or RunType.NEW_IDEA.value,
        deliverables=[d for d in DELIVERABLES if d in (v["deliverables"] or [])] + other,
        decision_criteria=criteria,
        deadline=v["deadline"] or "",
    )
    return json.dumps(data, indent=2, default=str)


def checklist(payload_text: str | None) -> list[Any]:
    """Approval-rule checklist for the brief, one line per requirement."""
    issues = set(STAGES[STAGE].approval_issues(_load(payload_text)))
    checks = [
        ("Question", "question is empty"),
        ("Company ticker or CIK", "company needs a ticker or CIK"),
        ("As-of date", "as_of_date is empty"),
        ("Horizon", "horizon is empty"),
        ("Deadline", "deadline is empty"),
        ("At least one deliverable", "deliverables is empty"),
        ("At least 2 decision criteria", "need at least 2 decision criteria"),
    ]
    return [
        html.Li(
            [
                html.I(className="bi bi-x-circle" if issue in issues else "bi bi-check-circle-fill"),
                label,
            ],
            className="erw-check-bad" if issue in issues else "erw-check-ok",
        )
        for label, issue in checks
    ]


# ------------------------------------------------------------------ layout
def _field(label: str, component: Any, hint: str = "", required: bool = True) -> html.Div:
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
    """The Stage 1 center card body: brief form plus the approval checklist."""
    return html.Div(
        [
            _section(
                "What is the research for?",
                1,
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
                        "Framing",
                        dbc.RadioItems(
                            id=fid("framing"),
                            options=[{"label": label, "value": f.value} for f, label in FRAMINGS.items()],
                            value=Framing.BUY_SIDE.value,
                            className="erw-segmented",
                            inputClassName="btn-check",
                            labelClassName="btn btn-outline-secondary btn-sm",
                            labelCheckedClassName="active",
                        ),
                        "Changes the Stage 6 template and decision criteria, not the model.",
                    ),
                    _field(
                        "Research question",
                        dbc.Textarea(
                            id=fid("question"),
                            placeholder="One clear question, e.g. Is Costco's membership model worth a "
                            "premium multiple after the fee increase?",
                            rows=2,
                        ),
                        "Specific enough that the answer changes a decision.",
                    ),
                ],
            ),
            _section(
                "Company",
                2,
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
                "Timing",
                3,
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
            _section(
                "Expected deliverables",
                4,
                [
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
                "Decision criteria",
                5,
                [
                    html.Small(
                        "What would make you act? Make each one measurable. At least two are required.",
                        className="erw-hint d-block mb-2",
                    ),
                    *[
                        dbc.InputGroup(
                            [
                                dbc.InputGroupText(str(i + 1)),
                                dbc.Input(
                                    id=fid(f"criterion-{i}"), placeholder=CRITERIA_EXAMPLES[i] or "Optional"
                                ),
                            ],
                            size="sm",
                            className="mb-2",
                        )
                        for i in range(N_CRITERIA)
                    ],
                ],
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
        *[Output(fid(name), prop) for name, prop in FIELDS],
        Input(payload, "value"),
        *[Input(fid(name), prop) for name, prop in FIELDS],
        prevent_initial_call=True,
    )
    def _sync(payload_text, *values):  # type: ignore[no-untyped-def]
        if ctx.triggered_id == payload:
            return no_update, checklist(payload_text), *fields_from_payload(payload_text)
        new_payload = payload_from_fields(payload_text, list(values))
        return new_payload, checklist(new_payload), *[no_update] * len(FIELDS)
