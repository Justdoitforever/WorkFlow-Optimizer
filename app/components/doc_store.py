"""The run's research documents, in every stage's "Add inputs" card.

Drop broker reports, earnings-call transcripts or conference material (.pdf / .txt) once, at any stage:
each file is read once (OCR for scanned pages), classified and stored for the run
(:mod:`erw.services.research_docs`), and every stage's agent reads it on its next run. The list shows what
each file gave (broker, date, rating and target, forecast lines, guidance, KPIs).
"""

from __future__ import annotations

import base64
from typing import Any

from dash import MATCH, Input, Output, State, dcc, html, no_update

from app.components.stage_panel import pid


def doc_box(stage: Any, drop: bool = True) -> html.Div:
    children: list[Any] = [
        html.Span("Research documents (shared by all stages)", className="erw-label"),
        dcc.Store(id=pid("doc-tick", stage), data=0),
    ]
    if drop:
        children.append(
            dcc.Upload(
                id=pid("doc-upload", stage),
                children=html.Div(
                    [
                        html.I(className="bi bi-file-earmark-arrow-up"),
                        html.Span(" Drop broker reports, call transcripts or decks (.pdf, .txt), or click"),
                    ]
                ),
                accept=".pdf,.txt,.md",
                multiple=True,
                className="erw-drop",
            )
        )
    children += [
        dcc.Loading(html.Div(id=pid("doc-msg", stage), className="erw-hint"), type="dot"),
        html.Ul(id=pid("doc-list", stage), className="erw-list"),
    ]
    return html.Div(children, className="erw-doc-box mb-2")


def _run(run_id: str | None) -> tuple[str, str]:
    """(company name, ticker) of the run, for reading multi-company notes."""
    if not run_id:
        return "", ""
    try:
        from app.services import runs

        r = runs().get(run_id)
        return r.title.split(" - ")[0].split(":")[0].strip(), r.ticker
    except Exception:  # noqa: BLE001 - a missing run just means no company filter
        return "", ""


def add_files(run_id: str, stage: int, contents: list[str], filenames: list[str]) -> str:
    """Store uploaded files for the run; a one-line result per file."""
    from erw.services import research_docs as docs

    company, ticker = _run(run_id)
    if company.upper() == ticker.upper():
        company = ""
    out = []
    for content, name in zip(contents, filenames, strict=False):
        try:
            data = base64.b64decode(content.split(",", 1)[1])
            rec = docs.add_document(run_id, name, data, company=company, ticker=ticker, stage=stage)
        except Exception as exc:  # noqa: BLE001 - shown to the analyst
            out.append(f"{name}: could not read it ({exc}).")
            continue
        if rec.get("duplicate"):
            out.append(f"{name}: already in this run.")
        else:
            out.append(f"{name}: {docs.summary(rec)}.")
    from erw.services import street

    street.clear_memo()
    return " ".join(out) + " Run the agent at each stage to use them."


def doc_items(run_id: str | None) -> list[Any]:
    from erw.services import research_docs as docs

    recs = docs.documents(run_id, with_text=False)
    if not recs:
        return [html.Li("None yet.", className="erw-muted")]
    items = []
    for rec in recs:
        notes = rec.get("notes") or []
        items.append(
            html.Li(
                [
                    html.Strong(rec.get("filename", "")),
                    html.Span(" - " + docs.summary(rec)),
                    *([html.Div("; ".join(notes), className="erw-hint")] if notes else []),
                ]
            )
        )
    return items


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(pid("doc-msg", MATCH), "children"),
        Output(pid("doc-tick", MATCH), "data"),
        Input(pid("doc-upload", MATCH), "contents"),
        State(pid("doc-upload", MATCH), "filename"),
        State(pid("doc-upload", MATCH), "id"),
        State(pid("doc-tick", MATCH), "data"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _upload(contents, filenames, cid, tick, run_id):  # type: ignore[no-untyped-def]
        if not contents:
            return no_update, no_update
        if not run_id:
            return "Pick a research run first: documents are stored per run.", no_update
        return add_files(run_id, int(cid["stage"]), list(contents), list(filenames or [])), (tick or 0) + 1

    @app.callback(
        Output(pid("doc-list", MATCH), "children"),
        Input(pid("doc-tick", MATCH), "data"),
        Input("research-run", "value"),
    )
    def _list(_tick, run_id):  # type: ignore[no-untyped-def]
        return doc_items(run_id)
