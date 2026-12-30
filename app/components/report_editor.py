"""Stage 6 report editor pieces (blueprint 2.2 F): layout and renderers. Callbacks live in
``app/pages/stage6_view.py``; the logic (sections, claims, checks, insert helpers) in
``erw.services.report_doc``.

Layout: outline (left) · editor tabs (center: Write, View & fields, Key questions, Claims, Preview) ·
checks, insert helpers and export (right). Static ids are prefixed ``rep-``; repeated rows use
pattern-matching ids ``{"type": "rep-...", "i"|"sid": ...}``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import dash_bootstrap_components as dbc
from dash import dcc, html

from app.components import report_quality, trace_panel
from app.components.plan_view import key_questions
from app.components.stage_panel import CLAIM_LABEL
from erw.domain.models import ClaimType
from erw.domain.stages.stage6_templates import BUY_SIDE, SELL_SIDE
from erw.domain.stages.stage6_view import norm_question
from erw.services import report_doc as rd

CLAIM_OPTIONS = [{"label": CLAIM_LABEL.get(c, c.value), "value": c.value} for c in ClaimType]
# Rating choices come from the framing templates (erw.domain.stages.stage6_templates)
SELL_SIDE_RATINGS = list(SELL_SIDE.rating_options)
BUY_SIDE_VIEWS = list(BUY_SIDE.rating_options)
FIELDS = [  # static form fields: (id suffix, payload key)
    ("rating", "rating_or_conviction"),
    ("target", "price_target"),
    ("low", "fair_value_range_low"),
    ("high", "fair_value_range_high"),
    ("position", "position_size"),
    ("market", "market_view"),
    ("variant", "variant_view"),
    ("catalysts", "catalysts"),
    ("risks", "risks"),
    ("breaks", "thesis_breaks"),
    ("kpis", "kpis_to_monitor"),
    ("premortem", "premortem"),
    ("disclaimer", "disclaimer"),
    ("title", "report_title"),
    ("layout", "layout"),
    ("options", "optional_sections"),
]
LAYOUT_OPTIONS = [
    {"label": "The brief's framing (sell-side note or buy-side memo)", "value": ""},
    {"label": "CFA Research Challenge report (sell-side brief)", "value": "cfa_research_challenge"},
]
# optional sections a template offers (ReportTemplate.optional), by topic
OPTIONAL_SECTIONS = [{"label": " ESG and governance (a short section in the sell-side note)", "value": "esg"}]


def fid(name: str) -> str:
    return f"rep-f-{name}"


# ------------------------------------------------------------------ layout
def _field(label: Any, component: Any, hint: str = "") -> html.Div:
    return html.Div(
        [
            html.Label(label, className="erw-label"),
            component,
            html.Small(hint, className="erw-hint") if hint else None,
        ],
        className="erw-field",
    )


def _lines(name: str, placeholder: str, rows: int = 3) -> dbc.Textarea:
    return dbc.Textarea(id=fid(name), placeholder=placeholder, rows=rows, debounce=True)


def fields_tab() -> html.Div:
    return html.Div(
        [
            dbc.Row(
                [
                    dbc.Col(
                        _field(
                            "Report title",
                            dbc.Input(id=fid("title"), debounce=True, placeholder="e.g. ACME: own it at $40"),
                        ),
                        md=7,
                    ),
                    dbc.Col(
                        _field(
                            "Report layout",
                            dbc.Select(id=fid("layout"), options=LAYOUT_OPTIONS, value=""),
                            "Pick it before running the agent: the draft follows the layout's sections.",
                        ),
                        md=5,
                    ),
                    dbc.Col(
                        _field(
                            "Optional sections",
                            dbc.Checklist(
                                id=fid("options"), options=OPTIONAL_SECTIONS, value=[], switch=True
                            ),
                            "Add them before running the agent. The CFA layout has its own ESG section.",
                        ),
                        md=12,
                    ),
                ],
                className="g-3",
            ),
            dbc.Row(
                [
                    dbc.Col(
                        _field(
                            html.Span("View / rating", id="rep-l-rating"),
                            html.Div(
                                [
                                    dbc.Input(id=fid("rating"), list="rep-rating-list", debounce=True),
                                    html.Datalist(id="rep-rating-list"),
                                ]
                            ),
                        ),
                        md=6,
                    ),
                    dbc.Col(
                        _field(
                            html.Span("Position size", id="rep-l-position"),
                            dbc.Input(id=fid("position"), debounce=True),
                        ),
                        md=6,
                    ),
                ],
                className="g-3",
            ),
            dbc.Row(
                [
                    dbc.Col(
                        _field(
                            html.Span("Price target / value per share", id="rep-l-target"),
                            dbc.Input(id=fid("target"), type="number", debounce=True),
                        ),
                        md=4,
                    ),
                    dbc.Col(
                        _field("Fair value low", dbc.Input(id=fid("low"), type="number", debounce=True)), md=4
                    ),
                    dbc.Col(
                        _field("Fair value high", dbc.Input(id=fid("high"), type="number", debounce=True)),
                        md=4,
                    ),
                ],
                className="g-3",
            ),
            html.Div(
                [
                    dbc.Button(
                        [html.I(className="bi bi-arrow-down-circle"), "Use approved Stage 5 values"],
                        id="rep-f-fromval",
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                    ),
                    html.Small(id="rep-val-note", className="erw-hint ms-2"),
                ],
                className="d-flex align-items-center flex-wrap gap-2 mb-3",
            ),
            _field(
                "What the market prices in", _lines("market", "Consensus, or what the reverse DCF implies", 2)
            ),
            _field("Your variant view", _lines("variant", "Where you differ from the market, and why", 2)),
            _field("Catalysts", _lines("catalysts", "One per line: event | date (YYYY-MM-DD, optional)"), ""),
            dbc.Row(
                [
                    dbc.Col(_field("Risks", _lines("risks", "One per line", 4)), md=6),
                    dbc.Col(
                        _field(
                            "Thesis breaks", _lines("breaks", "One per line: what would prove you wrong", 4)
                        ),
                        md=6,
                    ),
                ],
                className="g-3",
            ),
            _field("KPIs to monitor", _lines("kpis", "One per line", 3)),
            _field("Pre-mortem", _lines("premortem", "If this call is wrong in 12 months, why?", 3)),
            _field("Disclaimer", _lines("disclaimer", "Required", 2)),
        ]
    )


def tagger() -> html.Div:
    return html.Div(
        [
            html.Div([html.I(className="bi bi-tag"), "Tag a claim"], className="erw-form-title"),
            html.Small(
                "Copy a sentence from a section, pick its type and evidence. Tagged text is coloured in the "
                "preview and checked before approval.",
                className="erw-hint d-block mb-2",
            ),
            dbc.Row(
                [
                    dbc.Col(dbc.Select(id="rep-tag-section", placeholder="Section", size="sm"), md=4),
                    dbc.Col(
                        dbc.Select(
                            id="rep-tag-type",
                            options=CLAIM_OPTIONS,
                            value=ClaimType.REPORTED_FACT.value,
                            size="sm",
                        ),
                        md=3,
                    ),
                    dbc.Col(
                        dcc.Dropdown(
                            id="rep-tag-refs", multi=True, placeholder="Evidence: approved outputs, sources"
                        ),
                        md=5,
                    ),
                ],
                className="g-2 mb-2",
            ),
            dbc.Textarea(id="rep-tag-text", placeholder="Paste the exact sentence from the section", rows=2),
            html.Div(
                [
                    dbc.Input(id="rep-tag-url", placeholder="…or paste a source URL", size="sm"),
                    dbc.Button(
                        [html.I(className="bi bi-tag-fill"), "Tag claim"],
                        id="rep-tag-btn",
                        n_clicks=0,
                        size="sm",
                        color="primary",
                    ),
                ],
                className="d-flex gap-2 mt-2",
            ),
            html.Div(id="rep-tag-msg", className="mt-2"),
        ],
        className="erw-report-block mt-3",
    )


def layout() -> html.Div:
    outline = html.Div(
        [
            html.Div([html.I(className="bi bi-list-nested"), "Outline"], className="erw-form-title"),
            html.Div(id="rep-outline"),
            html.Div(
                [
                    dbc.Input(id="rep-new-title", placeholder="New section", size="sm"),
                    dbc.Button(
                        html.I(className="bi bi-plus-lg"),
                        id="rep-add-sec",
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                        title="Add section",
                    ),
                ],
                className="d-flex gap-1 mt-2",
            ),
        ],
        className="erw-report-block erw-rep-outline",
    )
    tabs = dbc.Tabs(
        [
            dbc.Tab(html.Div([html.Div(id="rep-sections"), tagger()]), label="Write", tab_id="write"),
            dbc.Tab(fields_tab(), label="View & fields", tab_id="fields"),
            dbc.Tab(
                html.Div(
                    [
                        html.Div(
                            [
                                html.Small(
                                    "Every key question you wrote in the brief needs an answer "
                                    "with evidence.",
                                    className="erw-hint",
                                ),
                                dbc.Button(
                                    [html.I(className="bi bi-input-cursor-text"), "Add answer slots"],
                                    id="view-kq-stubs",
                                    n_clicks=0,
                                    size="sm",
                                    color="outline-secondary",
                                ),
                            ],
                            className="erw-kq-head mb-3",
                        ),
                        html.Div(id="rep-kq"),
                    ]
                ),
                label="Key questions",
                tab_id="kq",
            ),
            dbc.Tab(exhibits_tab(), label="Exhibits", tab_id="exhibits"),
            dbc.Tab(html.Div(id="rep-claims"), label="Claims", tab_id="claims"),
            dbc.Tab(consistency_tab(), label="Checks", tab_id="checks"),
            dbc.Tab(trace_panel.tab(), label="Trace", tab_id="trace"),
            dbc.Tab(html.Div(id="view-preview"), label="Preview", tab_id="preview"),
            dbc.Tab(report_quality.tab(), label="Quality", tab_id=report_quality.TAB),
        ],
        id="rep-tabs",
        active_tab="write",
        className="erw-rep-tabs",
    )
    side = html.Div(
        [
            html.Div(
                [
                    html.Div([html.I(className="bi bi-shield-check"), "Checks"], className="erw-form-title"),
                    html.Div(id="rep-checks"),
                ],
                className="erw-report-block",
            ),
            html.Div(
                [
                    html.Div(
                        [html.I(className="bi bi-box-arrow-in-down"), "Insert approved numbers"],
                        className="erw-form-title",
                    ),
                    html.Div(
                        [
                            dbc.Button(
                                "Valuation summary table",
                                id="rep-ins-val",
                                n_clicks=0,
                                size="sm",
                                color="outline-secondary",
                            ),
                            dbc.Button(
                                "Scenario table (Stage 4)",
                                id="rep-ins-scen",
                                n_clicks=0,
                                size="sm",
                                color="outline-secondary",
                            ),
                            dbc.Button(
                                "Key financials (Stage 3)",
                                id="rep-ins-fin",
                                n_clicks=0,
                                size="sm",
                                color="outline-secondary",
                            ),
                        ],
                        className="d-grid gap-2",
                    ),
                    html.Small(
                        "Inserted text comes only from approved stage outputs and arrives with its claims "
                        "tagged. Accepted Stage 6 agent proposals appear in the editor automatically.",
                        className="erw-hint d-block mt-2",
                    ),
                ],
                className="erw-report-block",
            ),
            html.Div(
                [
                    html.Div([html.I(className="bi bi-download"), "Export"], className="erw-form-title"),
                    html.Div(
                        [
                            dbc.Button(
                                "Markdown", id="rep-exp-md", n_clicks=0, size="sm", color="outline-secondary"
                            ),
                            dbc.Button(
                                "PDF", id="rep-exp-pdf", n_clicks=0, size="sm", color="outline-secondary"
                            ),
                        ],
                        className="d-flex gap-2",
                    ),
                    html.Div(id="rep-exp-msg", className="mt-2"),
                    dcc.Download(id="rep-download"),
                ],
                className="erw-report-block",
            ),
        ],
        className="erw-rep-side",
    )
    return html.Div(
        [
            dcc.Store(id="rep-origin"),
            html.Small(
                "Edit the report here; changes go into the stage output (JSON under “Advanced”). Press Save "
                "draft on the review-gate bar to keep them.",
                className="erw-hint d-block mb-3",
            ),
            html.Div([outline, html.Div(tabs, className="erw-rep-main"), side], className="erw-rep-grid"),
        ],
        className="erw-rep",
    )


# ------------------------------------------------------------------ renderers
def outline(view: dict[str, Any]) -> list[Any]:
    claims = view.get("claims") or []
    rows = []
    for s in view.get("sections") or []:
        sid = s.get("id")
        n = sum(c.get("section_id") == sid for c in claims)
        empty = not (s.get("body") or "").strip()
        rows.append(
            html.Div(
                [
                    html.A(
                        s.get("title") or "Untitled",
                        href=f"#rep-sec-{sid}",
                        className="erw-rep-ol-link" + (" erw-muted" if empty else ""),
                    ),
                    html.Span(str(n), className="erw-pill", title="tagged claims") if n else None,
                    html.Span(
                        [
                            html.Button(
                                html.I(className="bi bi-arrow-up"),
                                id={"type": "rep-sec-up", "sid": sid},
                                n_clicks=0,
                                className="erw-icon-btn",
                                title="Move up",
                            ),
                            html.Button(
                                html.I(className="bi bi-arrow-down"),
                                id={"type": "rep-sec-down", "sid": sid},
                                n_clicks=0,
                                className="erw-icon-btn",
                                title="Move down",
                            ),
                            html.Button(
                                html.I(className="bi bi-x-lg"),
                                id={"type": "rep-sec-del", "sid": sid},
                                n_clicks=0,
                                className="erw-icon-btn",
                                title="Remove section",
                            ),
                        ],
                        className="erw-rep-ol-actions",
                    ),
                ],
                className="erw-rep-ol-row",
            )
        )
    return rows or [html.Small("No sections.", className="erw-muted")]


def section_editors(
    view: dict[str, Any],
    guidance: Callable[[str], str] | None = None,
    exhibit_lines: dict[str, list[str]] | None = None,
) -> list[Any]:
    """One title + text box per section; ``guidance(title)`` (the framing template) fills the
    placeholder with what to write in that section. ``exhibit_lines``: section id -> "Exhibit N: title
    [[tag]]" lines, listed under the text box."""
    claims = view.get("claims") or []
    exhibit_lines = exhibit_lines or {}
    out = []
    for s in view.get("sections") or []:
        sid = s.get("id")
        n = sum(c.get("section_id") == sid for c in claims)
        out.append(
            html.Div(
                [
                    html.Div(
                        [
                            dbc.Input(
                                id={"type": "rep-sec-title", "sid": sid},
                                value=s.get("title", ""),
                                debounce=True,
                                className="erw-rep-sec-title",
                            ),
                            html.Span(f"{n} tagged" if n else "", className="erw-muted text-nowrap"),
                        ],
                        className="d-flex align-items-center gap-2 mb-1",
                    ),
                    dbc.Textarea(
                        id={"type": "rep-sec-body", "sid": sid},
                        value=s.get("body", ""),
                        debounce=True,
                        rows=max(3, min(14, (s.get("body") or "").count("\n") + 3)),
                        placeholder=(guidance(s.get("title", "")) if guidance else "")
                        or "Write in plain text or Markdown (tables, **bold**, lists)",
                    ),
                    html.Div(
                        [
                            html.Div([html.I(className="bi bi-bar-chart-line"), " ", x])
                            for x in exhibit_lines[sid]
                        ],
                        className="erw-ex-inline",
                    )
                    if exhibit_lines.get(sid)
                    else None,
                ],
                id=f"rep-sec-{sid}",
                className="erw-rep-sec",
            )
        )
    return out


def _refs_dropdown(kind: str, i: int, values: list[str], options: list[dict[str, str]]) -> dcc.Dropdown:
    known = {o["value"] for o in options}
    opts = options + [
        {"label": v if len(v) < 70 else v[:67] + "…", "value": v} for v in values if v not in known
    ]
    return dcc.Dropdown(
        id={"type": kind, "i": i},
        options=opts,
        value=values,
        multi=True,
        placeholder="Evidence",
        className="erw-rep-refs",
    )


def kq_rows(view: dict[str, Any], brief: dict[str, Any]) -> list[dict[str, Any]]:
    """Key questions shown in the editor, in a stable order: the brief's, then extra answers."""
    answers = [a for a in view.get("key_question_answers") or [] if isinstance(a, dict)]
    by_q = {norm_question(a.get("question", "")): a for a in answers}
    rows, seen = [], set()
    for q in key_questions(brief):
        n = norm_question(q["question"])
        seen.add(n)
        rows.append(
            by_q.get(n) or {"question": q["question"], "answer": "", "claim_type": "analyst_judgment"}
        )
    rows += [a for a in answers if norm_question(a.get("question", "")) not in seen]
    return rows


def kq_editors(view: dict[str, Any], brief: dict[str, Any], options: list[dict[str, str]]) -> list[Any]:
    rows = kq_rows(view, brief)
    if not rows:
        return [html.Small("The brief has no key questions.", className="erw-muted")]
    out = []
    for i, a in enumerate(rows):
        refs = [*(a.get("evidence_ids") or []), *(a.get("object_refs") or [])]
        out.append(
            html.Div(
                [
                    html.Div(a.get("question", ""), className="erw-rep-kq-q"),
                    dbc.Textarea(
                        id={"type": "rep-kq-ans", "i": i},
                        value=a.get("answer", ""),
                        debounce=True,
                        rows=2,
                        placeholder="Your answer",
                    ),
                    dbc.Row(
                        [
                            dbc.Col(
                                dbc.Select(
                                    id={"type": "rep-kq-type", "i": i},
                                    options=CLAIM_OPTIONS,
                                    value=a.get("claim_type") or "analyst_judgment",
                                    size="sm",
                                ),
                                md=4,
                            ),
                            dbc.Col(_refs_dropdown("rep-kq-refs", i, refs, options), md=8),
                        ],
                        className="g-2 mt-1",
                    ),
                ],
                className="erw-rep-kq",
            )
        )
    return out


def claim_editors(view: dict[str, Any], options: list[dict[str, str]]) -> list[Any]:
    claims = view.get("claims") or []
    if not claims:
        return [html.Small("No claims yet. Tag sentences on the Write tab.", className="erw-muted")]
    titles = {s.get("id"): s.get("title", "") for s in view.get("sections") or []}
    stale = set(rd.unanchored_claims(view))
    out = []
    for i, c in enumerate(claims):
        refs = [*(c.get("evidence_ids") or []), *(c.get("object_refs") or [])]
        ct = c.get("claim_type") or "ai_generated"
        out.append(
            html.Div(
                [
                    html.Div(
                        [
                            html.Span(
                                CLAIM_LABEL.get(ClaimType(ct), ct) if ct in rd.CLAIM_TYPES else ct,
                                className=f"erw-claim erw-claim-{ct}",
                            ),
                            html.Span(c.get("text", ""), className="erw-claim-text"),
                        ]
                    ),
                    html.Div(
                        [
                            html.Span(
                                f"in “{titles.get(c.get('section_id'), '')}”"
                                if c.get("section_id")
                                else "not tied to report text",
                                className="erw-muted",
                            ),
                            html.Span(" · text no longer in section", className="text-danger")
                            if i in stale
                            else None,
                        ],
                        className="small",
                    ),
                    dbc.Row(
                        [
                            dbc.Col(
                                dbc.Select(
                                    id={"type": "rep-cl-type", "i": i},
                                    options=CLAIM_OPTIONS,
                                    value=ct,
                                    size="sm",
                                ),
                                md=3,
                            ),
                            dbc.Col(_refs_dropdown("rep-cl-refs", i, refs, options), md=8),
                            dbc.Col(
                                html.Button(
                                    html.I(className="bi bi-trash"),
                                    id={"type": "rep-cl-del", "i": i},
                                    n_clicks=0,
                                    className="erw-icon-btn",
                                    title="Remove claim",
                                ),
                                md=1,
                            ),
                        ],
                        className="g-2 mt-1 align-items-center",
                    ),
                ],
                className="erw-rep-claim",
            )
        )
    return out


def checks_view(checks: rd.EditorChecks) -> list[Any]:
    icons = {
        "block": ("bi-x-octagon-fill", "erw-chk-block"),
        "warn": ("bi-exclamation-triangle-fill", "erw-chk-warn"),
        "ok": ("bi-check-circle-fill", "erw-chk-ok"),
        "info": ("bi-info-circle", "erw-chk-info"),
    }
    n = len(checks.blocking)
    head = html.Div(
        f"Approval blocked by {n} issue{'s' if n != 1 else ''}" if n else "Ready to approve",
        className="erw-chk-head " + ("erw-chk-block" if n else "erw-chk-ok"),
    )
    items = [
        html.Li([html.I(className=f"bi {icons[c.level][0]} me-1"), c.text], className=icons[c.level][1])
        for c in checks.items
    ]
    return [head, html.Ul(items, className="erw-chk-list")]


# ------------------------------------------------------------------ consistency checks
CHK_ICONS = {
    "error": ("bi-x-octagon-fill", "erw-chk-block", "Errors (block approval)"),
    "warning": ("bi-exclamation-triangle-fill", "erw-chk-warn", "Warnings"),
    "unverified": ("bi-question-circle", "erw-chk-info", "Unverified (could not be matched; not errors)"),
    "pass": ("bi-check-circle-fill", "erw-chk-ok", "Passed"),
}
# where a check's "Go to it" button leads: an editor tab (a section id opens Write)
CHK_TABS = {"fields": "fields", "claims": "claims", "exhibits": "exhibits", "questions": "kq"}


def consistency_tab() -> html.Div:
    """The Checks tab: the report against the approved model (erw.services.report_checks). Its content
    is computed when the tab is opened or "Run checks" is pressed, never while another tab is open."""
    return html.Div(
        [
            dcc.Store(id="rep-chk-fixes"),
            html.Div(
                [
                    html.Small(
                        "Numbers, price target, upside, claims, exhibits and freshness, checked against the "
                        "approved Stages 2-5, and the report's own statements, tables and exhibits against "
                        "each other. Errors block approval; warnings and unverified numbers do not.",
                        className="erw-hint",
                    ),
                    dbc.Button(
                        [html.I(className="bi bi-arrow-repeat me-1"), "Run checks"],
                        id="rep-chk-run",
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                    ),
                ],
                className="erw-kq-head mb-2",
            ),
            html.Div(id="rep-chk-msg"),
            dcc.Loading(html.Div(id="rep-chk-body"), type="dot"),
        ]
    )


def _chk_row(item: Any, fix_index: int | None, n: int) -> html.Li:
    icon, cls, _ = CHK_ICONS[item.level]
    parts: list[Any] = [
        html.I(className=f"bi {icon} me-1"),
        html.B(f"{item.where}: " if item.where else ""),
        item.text,
    ]
    if item.snippet and item.level != "pass":
        parts.append(html.Div(f"\u201c{item.snippet}\u201d", className="erw-chk-snippet"))
    actions: list[Any] = []
    if item.target and item.level != "pass":
        actions.append(
            dbc.Button(
                "Go to it",
                id={"type": "rep-chk-go", "t": item.target, "n": n},
                n_clicks=0,
                size="sm",
                color="link",
                className="p-0 me-3",
            )
        )
    if fix_index is not None:
        actions.append(
            dbc.Button(
                [html.I(className="bi bi-magic me-1"), item.fix_label or "Update to the model value"],
                id={"type": "rep-chk-fix", "i": fix_index},
                n_clicks=0,
                size="sm",
                color="outline-primary",
                className="py-0",
            )
        )
    if actions:
        parts.append(html.Div(actions, className="erw-chk-actions"))
    return html.Li(parts, className=cls)


def consistency_view(rep: Any, group_names: dict[str, str]) -> tuple[list[Any], list[dict[str, Any]]]:
    """(children, fixes) for the Checks tab: counts, then errors, warnings, unverified and passed items
    grouped by check. ``fixes`` are the one-click fixes, addressed by the buttons' index."""
    counts = rep.counts()
    fixes: list[dict[str, Any]] = []
    head = html.Div(
        [
            html.Span(f"{counts[level]} {label}", className=f"erw-pill {cls} me-2")
            for level, label, cls in (
                ("error", "errors", "erw-pill-block" if counts["error"] else "erw-pill-ok"),
                ("warning", "warnings", "erw-pill-wait" if counts["warning"] else "erw-pill-ok"),
                ("unverified", "unverified", "erw-pill-ok"),
                ("pass", "passed", "erw-pill-ok"),
            )
        ],
        className="mb-2",
    )
    blocks: list[Any] = [head]
    n = 0
    for level, (_, cls, title) in CHK_ICONS.items():
        items = rep.of(level)
        if not items:
            continue
        rows: list[Any] = []
        for group, name in group_names.items():
            mine = [i for i in items if i.group == group]
            if not mine:
                continue
            rows.append(html.Li(html.B(f"{name} ({len(mine)})"), className="erw-chk-group"))
            for item in mine:
                index = None
                if item.fix:
                    fixes.append(item.fix)
                    index = len(fixes) - 1
                n += 1
                rows.append(_chk_row(item, index, n))
        body = html.Ul(rows, className="erw-chk-list")
        if level in ("error", "warning"):
            blocks.append(
                html.Div([html.Div(f"{title} ({len(items)})", className=f"erw-chk-head {cls}"), body])
            )
        else:  # long lists stay folded
            blocks.append(html.Details([html.Summary(f"{title} ({len(items)})", className=cls), body]))
    if rep.skipped:
        blocks.append(html.Small(" ".join(rep.skipped), className="erw-hint d-block mt-2"))
    return blocks, fixes


def export_banner(errors: list[Any]) -> Any:
    """Warning shown under the export buttons when the exported report still has check errors."""
    if not errors:
        return ""
    first = "; ".join(f"{i.where}: {i.text}"[:140] for i in errors[:3])
    more = f" (+{len(errors) - 3} more)" if len(errors) > 3 else ""
    return dbc.Alert(
        [
            html.B(f"Exported with {len(errors)} check error{'s' if len(errors) != 1 else ''}. "),
            f"{first}{more}. Open the Checks tab in Stage 6 to fix them.",
        ],
        color="warning",
        className="small py-2 mb-0",
    )


# ------------------------------------------------------------------ exhibits
def exhibits_tab() -> html.Div:
    return html.Div(
        [
            html.Small(
                [
                    "Charts and tables built from the approved stages; they redraw when those change. "
                    "Each sits at the end of its section and is numbered in reading order. Refer to one "
                    "in the text with its tag, e.g. ",
                    html.Code("[[ex_1a2b]]"),
                    ", which prints as “Exhibit 4”.",
                ],
                className="erw-hint d-block mb-2",
            ),
            html.Div(
                [
                    dbc.Button(
                        [html.I(className="bi bi-magic"), " Add the suggested set"],
                        id="rep-ex-default",
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                    ),
                    html.Small(id="rep-ex-msg", className="erw-hint"),
                ],
                className="d-flex gap-2 align-items-center mb-3",
            ),
            html.Div(id="rep-exhibits"),
        ]
    )


def _ex_button(icon: str, kind: str, eid: str, title: str) -> html.Button:
    return html.Button(
        html.I(className=f"bi {icon}"),
        id={"type": kind, "eid": eid},
        n_clicks=0,
        className="erw-icon-btn",
        title=title,
    )


def section_options(view: dict[str, Any]) -> list[dict[str, Any]]:
    """Options for an exhibit's section picker: the report's sections in order, by their current title."""
    return [
        {"label": s.get("title") or "Untitled", "value": s.get("id")}
        for s in view.get("sections") or []
        if isinstance(s, dict)
    ]


def exhibit_editors(
    view: dict[str, Any],
    placed: list[dict[str, Any]],
    suggestions: list[dict[str, Any]],
) -> list[Any]:
    """The Exhibits tab body. ``placed``: per exhibit in reading order {n, e, name, takeaway, units, source,
    missing, preview (component or None), settings_help}; ``suggestions``: {key, name, reason, section_id,
    section_title, placed, kind}."""
    sec_opts = section_options(view)
    sec_ids = {o["value"] for o in sec_opts}
    cards: list[Any] = []
    for p in placed:
        e = p["e"]
        eid = e["id"]
        head = html.Div(
            [
                html.Span(f"Exhibit {p['n']}", className="erw-ex-num"),
                html.Span(p["name"], className="erw-ex-name"),
                html.Code(
                    f"[[{eid}]]", className="erw-ex-tag", title="Paste this tag into the text to refer to it"
                ),
                html.Span(
                    [
                        _ex_button("bi-arrow-up", "rep-ex-up", eid, "Move up"),
                        _ex_button("bi-arrow-down", "rep-ex-down", eid, "Move down"),
                        _ex_button("bi-x-lg", "rep-ex-del", eid, "Remove exhibit"),
                    ],
                    className="ms-auto d-flex gap-1",
                ),
            ],
            className="erw-ex-head",
        )
        form = html.Div(
            [
                dbc.Row(
                    [
                        dbc.Col(
                            dbc.Select(
                                id={"type": "rep-ex-sec", "eid": eid},
                                options=sec_opts,
                                value=e.get("section_id") if e.get("section_id") in sec_ids else None,
                                placeholder="Pick a section",
                                size="sm",
                            ),
                            md=4,
                        ),
                        dbc.Col(
                            dbc.Input(
                                id={"type": "rep-ex-title", "eid": eid},
                                value=e.get("title", ""),
                                placeholder=p["takeaway"] or "Takeaway title",
                                debounce=True,
                                size="sm",
                            ),
                            md=8,
                        ),
                    ],
                    className="g-2 mb-2",
                ),
                dbc.Input(
                    id={"type": "rep-ex-cap", "eid": eid},
                    value=e.get("caption", ""),
                    placeholder="Caption / note under the exhibit (optional)",
                    debounce=True,
                    size="sm",
                    className="mb-2",
                ),
                dbc.Textarea(
                    id={"type": "rep-ex-set", "eid": eid},
                    value=e.get("settings", ""),
                    placeholder=p["settings_help"],
                    debounce=True,
                    rows=3,
                    className="mb-2",
                    style={} if p["settings_help"] else {"display": "none"},
                ),
            ]
        )
        body = (
            html.Div(p["missing"], className="erw-ex-missing")
            if p["missing"]
            else html.Div(
                [
                    html.Div(p["units"], className="erw-ex-units") if p["units"] else None,
                    p["preview"],
                    html.Div(p["source"], className="erw-ex-source"),
                ],
                className="erw-ex-preview",
            )
        )
        cards.append(html.Div([head, form, body], className="erw-ex-card"))
    if not cards:
        cards = [
            html.Small(
                "No exhibits in the report yet: add from the suggestions below.", className="erw-muted"
            )
        ]

    rows = []
    for s in suggestions:
        rows.append(
            html.Div(
                [
                    html.Div(
                        [
                            html.Span(s["name"], className="erw-ex-name"),
                            html.Span(
                                "table" if s["kind"] == "table" else "chart", className="erw-pill ms-1"
                            ),
                            html.Span(f"in report ×{s['placed']}", className="erw-pill ms-1")
                            if s["placed"]
                            else None,
                            html.Div(
                                [
                                    html.Span("Why: ", className="erw-muted"),
                                    s["reason"],
                                    f" · goes in “{s['section_title']}”" if s["section_title"] else "",
                                ],
                                className="erw-ex-why",
                            ),
                        ]
                    ),
                    dbc.Button(
                        [html.I(className="bi bi-plus-lg"), " Add"],
                        id={"type": "rep-ex-add", "chart": s["key"]},
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                        className="ms-auto",
                    ),
                ],
                className="erw-ex-sugg",
            )
        )
    return [
        html.Div(
            [html.I(className="bi bi-images"), f"In the report ({len(placed)})"], className="erw-form-title"
        ),
        html.Div(cards, className="erw-ex-list"),
        html.Div(
            [html.I(className="bi bi-lightbulb"), f"Suggested for this company ({len(suggestions)})"],
            className="erw-form-title mt-3",
        ),
        html.Small(
            "Only exhibits whose data exists and applies to this company are listed (e.g. no segment "
            "chart for a one-segment company, no free-cash-flow or margin charts for a bank).",
            className="erw-hint d-block mb-2",
        ),
        html.Div(
            rows or [html.Small("Approve Stages 3-5 to get exhibit suggestions.", className="erw-muted")]
        ),
    ]
