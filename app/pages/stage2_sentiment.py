"""Earnings-call sentiment reader (FinBERT): under the Stage 2 workspace for every run, and under
Stage 3 for earnings-update runs, where it also compares the call with earlier calls.

The analyst uploads or pastes a transcript; ``erw.nlp.finbert`` scores every sentence locally and
the card shows tone overall, by call section, for outlook/guidance language and by speaker, plus the
most positive and negative sentences. "Send to Stage 2 as proposal" adds the summary to the Stage 2
agent panel (target ``earnings_call_sentiment``, claim type ``ai_generated``); nothing enters the
stage output until the analyst accepts it.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html, no_update

from app.components import sentiment_view as sv
from app.components.stage_panel import gate_view, pid, proposals_view
from app.services import runs, workflow
from erw.domain.models import ClaimType, Evidence, Proposal, RunType, StageId
from erw.nlp import finbert
from erw.services import WorkflowError

STAGE = StageId.BUSINESS
P = "sent"
TARGET = "earnings_call_sentiment"


def sid(name: str) -> str:
    return f"{P}-{name}"


# ------------------------------------------------------------------ rendering (pure)
_fmt_tone = sv.fmt_tone


def results_view(res: finbert.TranscriptSentiment) -> html.Div:
    """The shared call-detail view, plus the full sentence table (only available right after a run)."""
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
    return sv.detail(res.summary(), extra=[table])


# ------------------------------------------------------------------ readers
@dataclass(frozen=True)
class Reader:
    """One sentiment card. Stage 2 has one for every run; Stage 3 has one that shows only in
    earnings-update runs and compares the call with earlier calls for the same ticker."""

    stage: StageId
    prefix: str
    earnings: bool = False

    def id(self, name: str) -> str:
        return f"{self.prefix}-{name}"

    @property
    def stage_label(self) -> str:
        return f"Stage {int(self.stage)}"


STAGE2 = Reader(StageId.BUSINESS, P)
EARNINGS = Reader(StageId.HISTORY, "sent3", earnings=True)
READERS = (STAGE2, EARNINGS)


def is_earnings_update(run_id: str | None) -> bool:
    """Run type from the Stage 1 brief (latest version), else from the run record."""
    if not run_id:
        return False
    brief = workflow().current(run_id, StageId.BRIEF)
    run_type = (brief.payload.get("run_type") if brief else None) or runs().get(run_id).run_type
    return str(run_type) == RunType.EARNINGS_UPDATE.value


def prior_calls(run_id: str | None) -> list[dict[str, Any]]:
    """Sentiment summaries saved in earlier runs for the same ticker, newest run first."""
    if not run_id:
        return []
    wf, all_runs = workflow(), runs().list()
    this = next((r for r in all_runs if r.run_id == run_id), None)
    brief = wf.current(run_id, StageId.BRIEF)
    ticker = this.ticker if this else ""
    if not ticker and brief:
        ticker = (brief.payload.get("company") or {}).get("ticker", "")
    if not ticker:
        return []
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in sorted(all_runs, key=lambda r: r.created_at, reverse=True):
        if r.run_id == run_id or (r.ticker or "").upper() != ticker.upper():
            continue
        for stage in (StageId.HISTORY, StageId.BUSINESS):
            out = wf.approved(r.run_id, stage) or wf.current(r.run_id, stage)
            for summary in reversed((out.payload.get(TARGET) or []) if out else []):
                key = f"{summary.get('source')}|{summary.get('tone')}"
                if key not in seen:
                    seen.add(key)
                    found.append({**summary, "run": r.title, "run_date": f"{r.created_at:%Y-%m-%d}"})
    return found


def _call_label(c: dict[str, Any]) -> str:
    return f"{c.get('source') or 'Unnamed call'} · tone {c.get('tone', 0):+.2f} · run {c.get('run_date', '')}"


def comparison_view(now: dict[str, Any], prev: dict[str, Any]) -> html.Div:
    rows = finbert.compare(now, prev)

    def num(v: float | None, fmt: str) -> str:
        return "n/a" if v is None else format(0.0 if abs(v) < 0.005 else v, fmt)

    body = []
    for r in rows:
        share = r["metric"] == "Negative share"
        fmt = ".0%" if share else "+.2f"
        change = r["change"]
        moved = change is not None and abs(change) > 1e-9
        better = moved and ((change > 0) == r["higher_is_better"])
        arrow = "▲ " if moved and change > 0 else "▼ " if moved and change < 0 else ""
        text = "n/a" if change is None else arrow + (f"{change:+.0%}" if share else f"{change:+.2f}")
        css = "" if not moved else "erw-text-positive" if better else "erw-text-negative"
        body.append(
            html.Tr(
                [
                    html.Td(r["metric"]),
                    html.Td(num(r["previous"], fmt)),
                    html.Td(num(r["current"], fmt)),
                    html.Td(text, className=css),
                ]
            )
        )
    headline = rows[0]["change"]
    lead = ""
    if headline is not None:
        verb = "rose" if headline > 0 else "fell" if headline < 0 else "was unchanged"
        lead = f"Net tone {verb} {abs(headline):.2f} vs {prev.get('source') or 'the previous call'}."
    return html.Div(
        [
            html.Div(lead, className="mb-2"),
            dbc.Table(
                [
                    html.Thead(
                        html.Tr([html.Th(h) for h in ("Metric", "Previous call", "This call", "Change")])
                    ),
                    html.Tbody(body),
                ],
                size="sm",
                className="erw-compare",
            ),
            html.Small(
                "Blue = more positive than last time, red = more negative. "
                "Compare calls scored by the same model.",
                className="erw-hint",
            ),
        ]
    )


# ------------------------------------------------------------------ layout
def _card(reader: Reader) -> html.Div:
    sid_ = reader.id
    ready = finbert.available()
    model = finbert.default_backend().model_id
    if reader.earnings:
        title = "Earnings call sentiment · this quarter vs earlier calls"
        intro = (
            "Earnings update: score this quarter's call and compare it with an earlier call for the same "
            "company saved in a previous run. A drop in Q&A or outlook tone is a prompt to dig into the "
            "numbers, not a conclusion."
        )
    else:
        title = "Earnings call sentiment · FinBERT"
        intro = (
            "Upload or paste an earnings-call transcript. Each sentence is scored positive, neutral or "
            "negative; tone = P(positive) − P(negative). Use it to compare calls and spot where "
            "management or the Q&A turned cautious, not as a fact about the business."
        )
    compare_block: list[Any] = []
    if reader.earnings:
        compare_block = [
            html.Div(
                [
                    html.Div("Compare with", className="erw-label"),
                    dcc.Dropdown(
                        id=sid_("compare"), placeholder="Earlier call for this company", clearable=True
                    ),
                    html.Div(id=sid_("compare-hint"), className="erw-hint"),
                    html.Div(id=sid_("compare-view"), className="mt-2"),
                ],
                className="erw-form-aside mt-3",
            ),
            dcc.Store(id=sid_("prior")),
        ]
    status = f"AI-generated · runs locally · {model}" if ready else "FinBERT not installed: run `uv sync`"
    return html.Div(
        [
            html.Div(
                [html.I(className="bi bi-soundwave"), title, html.Span(status, className="erw-count")],
                className="erw-card-title",
            ),
            html.P(intro, className="erw-muted"),
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dcc.Upload(
                                id=sid_("upload"),
                                children=html.Div(
                                    [
                                        html.I(className="bi bi-file-earmark-arrow-up"),
                                        html.Span(" Drop a .txt or .pdf transcript, or click to choose"),
                                    ]
                                ),
                                accept=".txt,.pdf,.md",
                                className="erw-drop",
                            ),
                            html.Div(id=sid_("file"), className="erw-hint"),
                        ],
                        lg=5,
                    ),
                    dbc.Col(
                        [
                            html.Label("Source", className="erw-label"),
                            dbc.Input(
                                id=sid_("source"), placeholder="e.g. COST Q1 FY26 earnings call, 2025-12-11"
                            ),
                        ],
                        lg=7,
                    ),
                ],
                className="g-3 mb-2",
            ),
            dcc.Textarea(
                id=sid_("text"),
                placeholder="…or paste the transcript text here "
                "(speaker lines like “Jane Doe -- Chief Financial Officer”).",
                className="erw-paste",
            ),
            html.Div(
                [
                    dbc.Button(
                        [html.I(className="bi bi-play-fill"), "Analyze sentiment"],
                        id=sid_("run"),
                        n_clicks=0,
                        color="primary",
                        size="sm",
                        disabled=not ready,
                    ),
                    dbc.Button(
                        [html.I(className="bi bi-send-plus"), f"Send to {reader.stage_label} as proposal"],
                        id=sid_("propose"),
                        n_clicks=0,
                        color="outline-secondary",
                        size="sm",
                        disabled=True,
                    ),
                    html.Small("First run downloads the model (about 440 MB).", className="erw-hint m-0"),
                ],
                className="d-flex flex-wrap gap-2 align-items-center mt-2",
            ),
            html.Div(id=sid_("msg"), className="erw-msg"),
            *compare_block,
            dcc.Loading(html.Div(id=sid_("results"), className="mt-3"), type="dot", color="#1e4f8a"),
            dcc.Store(id=sid_("store")),
        ],
        className="erw-card erw-sentiment",
    )


def card() -> html.Div:
    """Stage 2 reader (every run)."""
    return _card(STAGE2)


def earnings_card() -> html.Div:
    """Stage 3 reader, hidden unless the run is an earnings update."""
    return html.Div(_card(EARNINGS), id=EARNINGS.id("wrap"), style={"display": "none"})


# ------------------------------------------------------------------ callbacks
def _decode(contents: str, filename: str) -> str:
    data = base64.b64decode(contents.split(",", 1)[1])
    if filename.lower().endswith(".pdf"):
        return finbert.read_pdf_text(data)
    return data.decode("utf-8", errors="replace")


def _register(app, reader: Reader) -> None:  # type: ignore[no-untyped-def]
    sid_ = reader.id

    @app.callback(
        Output(sid_("text"), "value"),
        Output(sid_("source"), "value"),
        Output(sid_("file"), "children"),
        Input(sid_("upload"), "contents"),
        State(sid_("upload"), "filename"),
        State(sid_("source"), "value"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _upload(contents, filename, source, run_id):  # type: ignore[no-untyped-def]
        if not contents:
            return no_update, no_update, no_update
        try:
            text = _decode(contents, filename or "")
        except Exception as exc:  # noqa: BLE001 - shown to the analyst
            return no_update, no_update, f"Could not read {filename}: {exc}"
        loaded = f"Loaded {filename} ({len(text):,} characters)"
        if run_id:  # one store per run: the transcript also informs every stage's agent
            try:
                from app.components.doc_store import add_files

                loaded += ". " + add_files(run_id, 2, [contents], [filename or "transcript.txt"])
            except Exception:  # noqa: BLE001 - sentiment works without the store
                pass
        return text, source or (filename or "").rsplit(".", 1)[0], loaded

    @app.callback(
        Output(sid_("results"), "children"),
        Output(sid_("store"), "data"),
        Output(sid_("propose"), "disabled"),
        Output(sid_("msg"), "children"),
        Input(sid_("run"), "n_clicks"),
        State(sid_("text"), "value"),
        State(sid_("source"), "value"),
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

    compare_state = [State(sid_("compare"), "value"), State(sid_("prior"), "data")] if reader.earnings else []

    @app.callback(
        Output(sid_("msg"), "children", allow_duplicate=True),
        Output(pid("proposals", reader.stage), "children", allow_duplicate=True),
        Output(pid("gate", reader.stage), "children", allow_duplicate=True),
        Output(pid("sent", reader.stage), "data", allow_duplicate=True),  # the list's signature: cleared
        Input(sid_("propose"), "n_clicks"),
        State(sid_("store"), "data"),
        State("research-run", "value"),
        State(pid("agent-open", reader.stage), "data"),
        *compare_state,
        prevent_initial_call=True,
    )
    def _propose(_n, summary, run_id, panel_open, compare_idx=None, prior=None):  # type: ignore[no-untyped-def]
        if not summary:
            return dbc.Alert("Analyze a transcript first.", color="warning"), no_update, no_update, no_update
        if not run_id:
            alert = dbc.Alert("Select a research run at the top of the page.", color="warning")
            return alert, no_update, no_update, no_update
        prev = prior[compare_idx] if prior and compare_idx is not None and compare_idx < len(prior) else None
        wf = workflow()
        try:
            proposal = build_proposal(summary, wf.current(run_id, reader.stage), previous=prev)
            out = wf.add_proposals(run_id, reader.stage, [proposal])
        except WorkflowError as exc:
            return dbc.Alert(str(exc), color="danger"), no_update, no_update, no_update
        msg = dbc.Alert(
            f"Added to the {reader.stage_label} agent panel as proposal {proposal.proposal_id}. "
            "Accept, edit or reject it there.",
            color="success",
            duration=8000,
        )
        return msg, proposals_view(out, panel_open), gate_view(reader.stage, out, out.payload), None

    if not reader.earnings:
        return

    @app.callback(
        Output(sid_("wrap"), "style"),
        Output(sid_("prior"), "data"),
        Output(sid_("compare"), "options"),
        Output(sid_("compare"), "value"),
        Output(sid_("compare-hint"), "children"),
        Input("research-run", "value"),
        Input("research-stage-tabs", "value"),
    )
    def _show(run_id, _tab):  # type: ignore[no-untyped-def]
        try:
            show = is_earnings_update(run_id)
            prior = prior_calls(run_id) if show else []
        except Exception:  # noqa: BLE001 - a missing run just hides the card
            show, prior = False, []
        options = [{"label": _call_label(c), "value": i} for i, c in enumerate(prior)]
        if prior:
            hint = f"{len(prior)} earlier call(s) found for this company."
        else:
            hint = (
                "No earlier call saved for this company yet. Accepted sentiment proposals from past "
                "runs (Stage 2 or 3) appear here."
            )
        style = {"display": "block"} if show else {"display": "none"}
        return style, prior, options, (0 if prior else None), hint

    @app.callback(
        Output(sid_("compare-view"), "children"),
        Input(sid_("store"), "data"),
        Input(sid_("compare"), "value"),
        State(sid_("prior"), "data"),
    )
    def _compare(summary, idx, prior):  # type: ignore[no-untyped-def]
        if not summary or idx is None or not prior or idx >= len(prior):
            return ""
        return comparison_view(summary, prior[idx])


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    for reader in READERS:
        _register(app, reader)


def build_proposal(summary: dict[str, Any], current: Any, previous: dict[str, Any] | None = None) -> Proposal:
    """Proposal that appends ``summary`` (plus the change vs ``previous``, if given) to the stage's
    ``earnings_call_sentiment`` list."""
    existing = list((current.payload if current else {}).get(TARGET) or [])
    record = dict(summary)
    vs = ""
    if previous:
        changes = {r["metric"]: r["change"] for r in finbert.compare(summary, previous)}
        record["compared_with"] = {
            "source": previous.get("source", ""),
            "run_date": previous.get("run_date", ""),
            "changes": changes,
        }
        if changes.get("Net tone") is not None:
            vs = f"; {changes['Net tone']:+.2f} vs {previous.get('source') or 'previous call'}"
    quote = (summary.get("most_negative") or summary.get("most_positive") or [{}])[0]
    return Proposal(
        agent_id="finbert",
        target_path=TARGET,
        proposed_value=[*existing, record],
        rationale=(
            f"FinBERT tone {summary['tone']:+.2f} over {summary['sentences']} sentences of "
            f"{summary.get('source') or 'the uploaded transcript'}{vs}."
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
