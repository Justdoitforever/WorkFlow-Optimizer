"""Stage 2 tool: earnings-call sentiment reader (FinBERT), shown under the Stage 2 workspace.

The analyst uploads or pastes a transcript; ``erw.nlp.finbert`` scores every sentence locally and
the card shows tone overall, by call section, for outlook/guidance language and by speaker, plus the
most positive and negative sentences. "Send to Stage 2 as proposal" adds the summary to the Stage 2
agent panel (target ``earnings_call_sentiment``, claim type ``ai_generated``); nothing enters the
stage output until the analyst accepts it.
"""

from __future__ import annotations

import base64
from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html, no_update

from app.components.stage_panel import gate_view, pid, proposals_view
from app.services import workflow
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.nlp import finbert
from erw.services import WorkflowError

STAGE = StageId.BUSINESS
P = "sent"
TARGET = "earnings_call_sentiment"


def sid(name: str) -> str:
    return f"{P}-{name}"


# ------------------------------------------------------------------ rendering (pure)
def _fmt_tone(t: float) -> str:
    return f"{t:+.2f}"


def _lean(t: float) -> str:
    if t >= 0.15:
        return "Positive"
    if t <= -0.15:
        return "Negative"
    return "Neutral"


def _tile(label: str, value: str, note: str = "") -> html.Div:
    return html.Div(
        [
            html.Div(label, className="erw-tile-label"),
            html.Div(value, className="erw-tile-value"),
            html.Div(note, className="erw-tile-note"),
        ],
        className="erw-tile",
    )


def _mix(pos: float, neu: float, neg: float) -> html.Div:
    parts = [("positive", pos, "Positive"), ("neutral", neu, "Neutral"), ("negative", neg, "Negative")]
    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        f"{share:.0%}" if share >= 0.08 else "",
                        className=f"erw-mix-part erw-tone-{key}",
                        style={"flexGrow": share},
                        title=f"{label}: {share:.0%} of sentences",
                    )
                    for key, share, label in parts
                    if share > 0
                ],
                className="erw-mix",
            ),
            html.Div(
                [
                    html.Span([html.Span(className=f"erw-swatch erw-tone-{key}"), f"{label} {share:.0%}"])
                    for key, share, label in parts
                ],
                className="erw-legend",
            ),
        ]
    )


def _tone_rows(groups: list[finbert.GroupTone], scale: float) -> html.Div:
    rows = []
    for g in groups:
        width = min(abs(g.tone) / scale, 1.0) * 50
        side = "erw-tone-positive" if g.tone >= 0 else "erw-tone-negative"
        style = (
            {"width": f"{width}%", "left": "50%"} if g.tone >= 0 else {"width": f"{width}%", "right": "50%"}
        )
        tip = (
            f"{g.name}: tone {_fmt_tone(g.tone)} over {g.sentences} sentences "
            f"({g.positive_share:.0%} positive, {g.neutral_share:.0%} neutral, "
            f"{g.negative_share:.0%} negative)"
        )
        rows.append(
            html.Div(
                [
                    html.Div(
                        [
                            html.Div(g.name, className="erw-tone-name"),
                            html.Div(g.role, className="erw-tone-role"),
                        ],
                        className="erw-tone-label",
                    ),
                    html.Div(
                        [
                            html.Div(className="erw-tone-axis"),
                            html.Div(className=f"erw-tone-bar {side}", style=style),
                        ],
                        className="erw-tone-track",
                    ),
                    html.Div(
                        [_fmt_tone(g.tone), html.Span(f" · {g.sentences}", className="erw-muted")],
                        className="erw-tone-value",
                    ),
                ],
                className="erw-tone-row",
                title=tip,
            )
        )
    return html.Div(rows, className="erw-tone-chart")


def _quotes(title: str, items: list[finbert.ScoredSentence]) -> html.Div:
    if not items:
        body: Any = html.Div("None found.", className="erw-muted")
    else:
        body = html.Ul(
            [
                html.Li(
                    [
                        html.Span(_fmt_tone(s.tone), className=f"erw-quote-tone erw-text-{s.label}"),
                        html.Div(
                            [
                                html.Div(f"“{s.text}”"),
                                html.Small(
                                    f"{s.speaker}{', ' + s.role if s.role else ''} · "
                                    f"{'Q&A' if s.section == 'qa' else 'Prepared remarks'}",
                                    className="erw-muted",
                                ),
                            ]
                        ),
                    ]
                )
                for s in items
            ],
            className="erw-quotes",
        )
    return html.Div([html.Div(title, className="erw-label"), body])


def results_view(res: finbert.TranscriptSentiment) -> html.Div:
    groups = [*res.by_section, *([res.outlook] if res.outlook else [])]
    scale = max([abs(g.tone) for g in [*groups, *res.by_speaker]] + [0.25])
    sections = {g.name: g.tone for g in res.by_section}
    qa_gap = (
        _fmt_tone(sections["Q&A"] - sections["Prepared remarks"])
        if {"Q&A", "Prepared remarks"} <= sections.keys()
        else "n/a"
    )
    table = html.Details(
        [
            html.Summary(f"All {res.sentences} scored sentences"),
            html.Div(
                dbc.Table(
                    [
                        html.Thead(
                            html.Tr(
                                [html.Th(h) for h in ("#", "Speaker", "Section", "Tone", "Label", "Sentence")]
                            )
                        ),
                        html.Tbody(
                            [
                                html.Tr(
                                    [
                                        html.Td(s.index + 1),
                                        html.Td(s.speaker),
                                        html.Td("Q&A" if s.section == "qa" else "Prepared"),
                                        html.Td(_fmt_tone(s.tone)),
                                        html.Td(s.label),
                                        html.Td(s.text),
                                    ]
                                )
                                for s in res.scored[:600]
                            ]
                        ),
                    ],
                    size="sm",
                    hover=True,
                ),
                className="erw-col-scroll table-responsive",
                style={"maxHeight": "360px"},
            ),
        ],
        className="erw-history",
    )
    return html.Div(
        [
            html.Div(
                [
                    _tile("Net tone", _fmt_tone(res.tone), f"{_lean(res.tone)} · scale −1 to +1"),
                    _tile("Q&A minus prepared", qa_gap, "Below zero: Q&A cooler than the script"),
                    _tile(
                        "Outlook language",
                        _fmt_tone(res.outlook.tone) if res.outlook else "n/a",
                        f"{res.outlook.sentences} guidance-type sentences"
                        if res.outlook
                        else "No guidance terms found",
                    ),
                    _tile("Sentences scored", f"{res.sentences:,}", res.model_id),
                ],
                className="erw-tiles",
            ),
            html.Div("Sentence mix", className="erw-label mt-3"),
            _mix(res.positive_share, res.neutral_share, res.negative_share),
            dbc.Row(
                [
                    dbc.Col(
                        [html.Div("Tone by section", className="erw-label"), _tone_rows(groups, scale)],
                        lg=6,
                    ),
                    dbc.Col(
                        [
                            html.Div("Tone by speaker (sentences)", className="erw-label"),
                            _tone_rows(res.by_speaker, scale),
                        ],
                        lg=6,
                    ),
                ],
                className="g-4 mt-1",
            ),
            dbc.Row(
                [
                    dbc.Col(_quotes("Most negative sentences", res.most_negative), lg=6),
                    dbc.Col(_quotes("Most positive sentences", res.most_positive), lg=6),
                ],
                className="g-4 mt-1",
            ),
            table,
        ]
    )


# ------------------------------------------------------------------ layout
def card() -> html.Div:
    ready = finbert.available()
    model = finbert.default_backend().model_id
    return html.Div(
        [
            html.Div(
                [
                    html.I(className="bi bi-soundwave"),
                    "Earnings call sentiment · FinBERT",
                    html.Span(
                        f"AI-generated · runs locally · {model}"
                        if ready
                        else "FinBERT not installed: run `uv sync`",
                        className="erw-count",
                    ),
                ],
                className="erw-card-title",
            ),
            html.P(
                "Upload or paste an earnings-call transcript. Each sentence is scored positive, neutral or "
                "negative; tone = P(positive) − P(negative). Use it to compare calls and spot where "
                "management "
                "or the Q&A turned cautious, not as a fact about the business.",
                className="erw-muted",
            ),
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dcc.Upload(
                                id=sid("upload"),
                                children=html.Div(
                                    [
                                        html.I(className="bi bi-file-earmark-arrow-up"),
                                        html.Span(" Drop a .txt or .pdf transcript, or click to choose"),
                                    ]
                                ),
                                accept=".txt,.pdf,.md",
                                className="erw-drop",
                            ),
                            html.Div(id=sid("file"), className="erw-hint"),
                        ],
                        lg=5,
                    ),
                    dbc.Col(
                        [
                            html.Label("Source", className="erw-label"),
                            dbc.Input(
                                id=sid("source"), placeholder="e.g. COST Q1 FY26 earnings call, 2025-12-11"
                            ),
                        ],
                        lg=7,
                    ),
                ],
                className="g-3 mb-2",
            ),
            dcc.Textarea(
                id=sid("text"),
                placeholder="…or paste the transcript text here "
                "(speaker lines like “Jane Doe -- Chief Financial Officer”).",
                className="erw-paste",
            ),
            html.Div(
                [
                    dbc.Button(
                        [html.I(className="bi bi-play-fill"), "Analyze sentiment"],
                        id=sid("run"),
                        n_clicks=0,
                        color="primary",
                        size="sm",
                        disabled=not ready,
                    ),
                    dbc.Button(
                        [html.I(className="bi bi-send-plus"), "Send to Stage 2 as proposal"],
                        id=sid("propose"),
                        n_clicks=0,
                        color="outline-secondary",
                        size="sm",
                        disabled=True,
                    ),
                    html.Small("First run downloads the model (about 440 MB).", className="erw-hint m-0"),
                ],
                className="d-flex flex-wrap gap-2 align-items-center mt-2",
            ),
            html.Div(id=sid("msg"), className="erw-msg"),
            dcc.Loading(html.Div(id=sid("results"), className="mt-3"), type="dot", color="#1d4ed8"),
            dcc.Store(id=sid("store")),
        ],
        className="erw-card erw-sentiment",
    )


# ------------------------------------------------------------------ callbacks
def _decode(contents: str, filename: str) -> str:
    data = base64.b64decode(contents.split(",", 1)[1])
    if filename.lower().endswith(".pdf"):
        return finbert.read_pdf_text(data)
    return data.decode("utf-8", errors="replace")


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(sid("text"), "value"),
        Output(sid("source"), "value"),
        Output(sid("file"), "children"),
        Input(sid("upload"), "contents"),
        State(sid("upload"), "filename"),
        State(sid("source"), "value"),
        prevent_initial_call=True,
    )
    def _upload(contents, filename, source):  # type: ignore[no-untyped-def]
        if not contents:
            return no_update, no_update, no_update
        try:
            text = _decode(contents, filename or "")
        except Exception as exc:  # noqa: BLE001 - shown to the analyst
            return no_update, no_update, f"Could not read {filename}: {exc}"
        return (
            text,
            source or (filename or "").rsplit(".", 1)[0],
            f"Loaded {filename} ({len(text):,} characters)",
        )

    @app.callback(
        Output(sid("results"), "children"),
        Output(sid("store"), "data"),
        Output(sid("propose"), "disabled"),
        Output(sid("msg"), "children"),
        Input(sid("run"), "n_clicks"),
        State(sid("text"), "value"),
        State(sid("source"), "value"),
        prevent_initial_call=True,
    )
    def _run(_n, text, source):  # type: ignore[no-untyped-def]
        if not (text or "").strip():
            return (
                no_update,
                no_update,
                True,
                dbc.Alert("Upload or paste a transcript first.", color="warning"),
            )
        try:
            res = finbert.analyze(text, source=(source or "").strip())
        except Exception as exc:  # noqa: BLE001 - model or parsing problems are shown, not raised
            return "", None, True, dbc.Alert(f"Sentiment run failed: {exc}", color="danger")
        return results_view(res), res.summary(), False, ""

    @app.callback(
        Output(sid("msg"), "children", allow_duplicate=True),
        Output(pid("proposals", STAGE), "children", allow_duplicate=True),
        Output(pid("gate", STAGE), "children", allow_duplicate=True),
        Input(sid("propose"), "n_clicks"),
        State(sid("store"), "data"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _propose(_n, summary, run_id):  # type: ignore[no-untyped-def]
        if not summary:
            return dbc.Alert("Analyze a transcript first.", color="warning"), no_update, no_update
        if not run_id:
            return (
                dbc.Alert("Select a research run at the top of the page.", color="warning"),
                no_update,
                no_update,
            )
        wf = workflow()
        try:
            proposal = build_proposal(summary, (wf.current(run_id, STAGE) or None))
            out = wf.add_proposals(run_id, STAGE, [proposal])
        except WorkflowError as exc:
            return dbc.Alert(str(exc), color="danger"), no_update, no_update
        msg = dbc.Alert(
            f"Added to the Stage 2 agent panel as proposal {proposal.proposal_id}. "
            "Accept, edit or reject it there.",
            color="success",
            duration=8000,
        )
        return msg, proposals_view(out), gate_view(STAGE, out, out.payload)


def build_proposal(summary: dict[str, Any], current: Any) -> Proposal:
    """Proposal that appends ``summary`` to the Stage 2 ``earnings_call_sentiment`` list."""
    existing = list((current.payload if current else {}).get(TARGET) or [])
    quote = (summary.get("most_negative") or summary.get("most_positive") or [{}])[0]
    return Proposal(
        agent_id="finbert",
        target_path=TARGET,
        proposed_value=[*existing, summary],
        rationale=(
            f"FinBERT tone {summary['tone']:+.2f} over {summary['sentences']} sentences of "
            f"{summary.get('source') or 'the uploaded transcript'}."
        ),
        evidence=[
            Evidence(
                source_type="transcript",
                ref=summary.get("source") or "uploaded transcript",
                locator=f"{summary['sentences']} sentences scored by {summary['model']}",
                quote=quote.get("text", ""),
            )
        ],
        claim_type=ClaimType.AI_GENERATED,
    )
