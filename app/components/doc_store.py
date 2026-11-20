"""The run's research documents, in every stage's "Add inputs" card.

Drop broker reports, earnings-call transcripts or conference material (.pdf / .txt) once, at any stage:
each file is read once (OCR for scanned pages), classified and stored for the run
(:mod:`erw.services.research_docs`), and every stage's agent reads it on its next run. The list shows what
each file gave (note type, broker, date, rating and target, forecast lines, guidance, KPIs), whether it is
used, context only (about a related company) or left out, and why; "Include" / "Exclude" overrides that.
A second copy of a file already in the run is linked to it, not stored again.
"""

from __future__ import annotations

import base64
from typing import Any

from dash import ALL, MATCH, Input, Output, State, callback_context, dcc, html, no_update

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


def _identity(run_id: str | None) -> Any:
    """The run company's identity (SEC names and tickers, SIC, its own segment names), or None."""
    if not run_id:
        return None
    try:
        from app.services import session_factory
        from erw.services.company_context import identity_for_run

        return identity_for_run(session_factory(), run_id)
    except Exception:  # noqa: BLE001 - without it the run's title and ticker are used
        return None


def add_files(run_id: str, stage: int, contents: list[str], filenames: list[str]) -> str:
    """Store uploaded files for the run; a one-line result per file."""
    from erw.services import research_docs as docs

    company, ticker = _run(run_id)
    if company.upper() == ticker.upper():
        company = ""
    identity = _identity(run_id)
    out = []
    for content, name in zip(contents, filenames, strict=False):
        try:
            data = base64.b64decode(content.split(",", 1)[1])
            rec = docs.add_document(
                run_id, name, data, company=company, ticker=ticker, stage=stage, identity=identity
            )
        except Exception as exc:  # noqa: BLE001 - shown to the analyst
            out.append(f"{name}: could not read it ({exc}).")
            continue
        if rec.get("duplicate"):
            same = "the same file" if rec.get("similarity", 1) >= 0.999 else "the same report"
            out.append(
                f"{name}: {same} as {rec.get('filename', 'a file')} already in this run; linked to it."
            )
        else:
            out.append(f"{name}: {docs.summary(rec)}.")
    from erw.services import street

    street.clear_memo()
    return " ".join(out) + " Run the agent at each stage to use them."


def doc_items(run_id: str | None, stage: Any = 0) -> list[Any]:
    from erw.services import research_docs as docs

    recs = docs.documents(run_id, with_text=False)
    if not recs:
        return [html.Li("None yet.", className="erw-muted")]
    items = []
    for rec in recs:
        notes = list(rec.get("notes") or [])
        state, why = docs.status(rec)
        badge = {"used": "Used", "related": "Context only", "excluded": "Not used"}[state]
        aliases = [a.get("filename", "") for a in rec.get("aliases") or []]
        if aliases:
            notes.append("Also uploaded as " + ", ".join(aliases) + " (stored once).")
        override = rec.get("include")
        btn_label = "Exclude" if state == "used" else "Include"
        if override is not None:
            btn_label = "Undo"
        items.append(
            html.Li(
                [
                    html.Strong(rec.get("filename", "")),
                    html.Span(" - " + docs.summary(rec)),
                    html.Span(
                        f" [{badge}" + (f": {why}" if why else "") + "]",
                        className="erw-muted" if state != "used" else "erw-hint",
                    ),
                    html.Button(
                        btn_label,
                        id={"type": "erw-doc-include", "stage": stage, "doc": rec["doc_id"]},
                        n_clicks=0,
                        className="btn btn-link btn-sm py-0",
                        title="Override whether this document's numbers are used for the run's company",
                    ),
                    *([html.Div("; ".join(notes), className="erw-hint")] if notes else []),
                ]
            )
        )
    return items


def toggle_include(run_id: str, doc_id: str) -> None:
    """Exclude a used document, include one the rules left out, or hand an override back to the rules."""
    from erw.services import research_docs as docs
    from erw.services import street

    rec = next((r for r in docs.documents(run_id, with_text=False) if r["doc_id"] == doc_id), None)
    if rec is None:
        return
    if rec.get("include") is not None:
        docs.set_include(run_id, doc_id, None)
    else:
        docs.set_include(run_id, doc_id, docs.status(rec)[0] != "used")
    street.clear_memo()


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
        State(pid("doc-list", MATCH), "id"),
    )
    def _list(_tick, run_id, cid):  # type: ignore[no-untyped-def]
        return doc_items(run_id, (cid or {}).get("stage", 0))

    @app.callback(
        Output(pid("doc-tick", MATCH), "data", allow_duplicate=True),
        Input({"type": "erw-doc-include", "stage": MATCH, "doc": ALL}, "n_clicks"),
        State(pid("doc-tick", MATCH), "data"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _include(clicks, tick, run_id):  # type: ignore[no-untyped-def]
        trig = callback_context.triggered_id
        if not run_id or not isinstance(trig, dict) or not any(clicks or []):
            return no_update  # a re-drawn list (buttons at 0 clicks), not a click
        toggle_include(run_id, str(trig.get("doc", "")))
        return (tick or 0) + 1
