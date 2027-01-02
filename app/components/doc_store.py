"""The run's research documents, in every stage's "Add inputs" card.

Drop broker reports, earnings-call transcripts, conference material, Word files or spreadsheets once, at
any stage (the same box on every stage): each file is read once (OCR for scanned pages), classified and
stored for the run (:mod:`erw.services.research_docs`), and every stage's agent reads it on its next run.
Spreadsheets go to the importer that fits them (:func:`add_files`). The list shows, per document, what it
gave (note type, broker, date, subject company, rating and target, forecast lines, guidance, KPIs), the
stage it was added at, the stages that can use it and the stages whose proposals cite it, whether it is
used, context only (about a related company) or left out, and why; "Include" / "Exclude" overrides that.
A second copy of a file already in the run is linked to it, not stored again. Stages that already have a
version are told about documents added since (:mod:`erw.services.doc_flow`): flagged, never made stale.

How a file gets here (docs/perf/memory.md): the drop box is plain HTML and ``assets/doc_upload.js`` sends
the dropped files to :data:`UPLOAD_URL` one after another, each as a streamed form upload that the web
server spools to disk, and shows which file is being read. The earlier ``dcc.Upload`` sent every dropped
file together as one base64 string inside one JSON callback: eight PDFs (52 MB) were about 70 MB of text
held by the browser and three times over by the server, read in one request that never came back on a
machine short of memory. The server reads one upload at a time (:data:`_ONE_AT_A_TIME`).
"""

from __future__ import annotations

import base64
import re
import threading
from typing import Any

from dash import ALL, MATCH, Input, Output, State, callback_context, dcc, html, no_update
from dash.exceptions import PreventUpdate

from app.components.stage_panel import pid
from erw.ingest.doc_formats import ACCEPT

UPLOAD_URL = "/erw/documents/upload"  # one file per request (assets/doc_upload.js)
FINISH_URL = UPLOAD_URL + "/finish"  # after the last file of a drop: which stages to re-run
NO_RUN = "Pick a research run first: documents are stored per run."
# One upload is read at a time, whatever the browser (or several browser tabs) send: reading a scanned
# PDF renders and OCRs its pages, and two at once double the memory the server needs at its peak.
_ONE_AT_A_TIME = threading.Lock()


def doc_box(stage: Any, drop: bool = True) -> html.Div:
    children: list[Any] = [
        html.Span("Research documents (shared by all stages)", className="erw-label"),
        dcc.Store(id=pid("doc-tick", stage), data=0),
    ]
    if drop:
        children.append(
            html.Div(
                [
                    html.Div(
                        [
                            html.I(className="bi bi-file-earmark-arrow-up"),
                            html.Span(
                                " Drop broker reports, call transcripts, decks, Word files or spreadsheets "
                                "(.pdf, .docx, .txt, .md, .xlsx, .csv), or click"
                            ),
                        ]
                    ),
                ],
                id=pid("doc-upload", stage),
                className="erw-drop erw-doc-drop",
                role="button",
                tabIndex=0,
                # the script makes the file picker itself (Dash's html has no <input>)
                **{"data-stage": str(int(stage)), "data-url": UPLOAD_URL, "data-accept": ACCEPT},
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


STAT_CELL = re.compile(
    r"^(?:.{0,40}?\s[-–(:]\s*)?(mean|median|high|low|std\.? ?dev(?:iation)?|"
    r"(?:#|no\.?|num(?:ber)?) ?(?:of )?(?:estimates|est\.?|analysts|brokers))\)?$",
    re.I,
)


def looks_like_consensus(grids: dict[str, list[list[str]]]) -> bool:
    """A consensus export labels rows or columns with the statistics of the estimates alone ("Mean",
    "Median", "High", "Low", "# of Estimates", or "Revenue - Mean"); a financial model or a broker's own
    model does not. At least three of them are needed, so a model's own forecasts never become "the
    Street" (a sentence like "low end of the target" is not a label)."""
    found = set()
    for rows in grids.values():
        for r in rows[:300]:
            for c in r:
                m = STAT_CELL.match(c.strip()) if c else None
                if m:
                    word = m.group(1).lower()
                    found.add("n" if word[0] in "#n" else word[:3])
    return len(found) >= 3


def route_sheet(ticker: str, data: bytes, name: str, company: str = "") -> str:
    """Send a spreadsheet to the importer it belongs to. Returns what it was imported as ("" when it is
    not a consensus or terminal export: then it is stored as a document, and Stage 3 reads its tables).
    A file that is a terminal export but is refused returns "!<why>" (shown, nothing imported)."""
    from erw.ingest import doc_formats
    from erw.ingest import terminal_export as te
    from erw.ingest import terminal_tables as tt
    from erw.services import street

    if not ticker:
        return ""
    grids = doc_formats.sheets_of(data, name)
    sheets = {k.lower().replace(" ", "").replace("_", "") for k in grids}
    template = "company" in sheets and bool(sheets & {"consensus", "peers", "multiplehistory"})
    # a comps screen exported on its own (every sheet a peer table): a model with a comps tab stays a
    # document, so Stage 3 still offers its statements
    filled = [rows for rows in grids.values() if any(any(c not in (None, "") for c in r) for r in rows)]
    peer_sheets = [rows for rows in filled if len(tt.read_peers([list(r) for r in rows]).peers) >= 2]
    peer_table = bool(peer_sheets) and len(peer_sheets) == len(filled)
    consensus = looks_like_consensus(grids)
    source = te._source({}, [(k, [list(r) for r in v]) for k, v in grids.items()], name)
    if template or peer_table or (consensus and source in ("Bloomberg", "FactSet")):
        try:  # the template, a comps screen, or a Bloomberg / FactSet consensus page
            snap = street.import_terminal(ticker, data, name, company=company)
        except ValueError as e:
            return f"!{e}"
        parts = ", ".join(snap.get("read_now") or [])
        return (
            f"a {snap.get('source') or 'terminal'} export ({parts}) for Stage 5 comps, the Street chips and "
            "Stage 6; see Stage 5 for what was read and what is missing"
        )
    if not consensus:  # a model or your own export: stored as a document
        return ""
    try:
        from erw.ingest import street_ciq

        parsed = street_ciq.parse(data, name)
        if len(parsed["summary"]["metrics"]) >= 2:
            street.import_ciq(ticker, data, name)
            return "a Capital IQ consensus export for the Street chips (Stages 4 and 5)"
    except Exception:  # noqa: BLE001 - not that layout: stored as a document
        pass
    return ""


def _context(run_id: str) -> tuple[str, str, Any]:
    """(company name, ticker, identity) the run's uploads are read with."""
    company, ticker = _run(run_id)
    if company.upper() == ticker.upper():
        company = ""
    return company, ticker, _identity(run_id)


def add_one(
    run_id: str, stage: int, name: str, data: bytes, context: tuple[str, str, Any] | None = None
) -> tuple[str, dict[str, Any] | None]:
    """Store one uploaded file for the run: (the line shown for it, its record when it was added).

    A supported file goes into the run's one document store. A spreadsheet that is a Capital IQ or
    terminal export is also imported where it belongs (the Street chips) and listed, but not read again as
    a document. An unsupported type, an unreadable file or a scan without text gets a line saying why, and
    a second copy of a stored file is linked to it: both return no record."""
    from erw.ingest.doc_formats import UnsupportedFile, kind_of
    from erw.services import research_docs as docs

    company, ticker, identity = context or _context(run_id)
    try:
        kind = kind_of(name, data)
        routed = route_sheet(ticker, data, name, company) if kind == "sheet" else ""
        refused = routed[1:] if routed.startswith("!") else ""
        routed = "" if refused else routed
        rec = docs.add_document(
            run_id, name, data, company=company, ticker=ticker, stage=stage, identity=identity
        )
        if routed and not rec.get("duplicate"):
            docs.set_routed(run_id, rec["doc_id"], routed)
            rec["routed"] = routed
    except UnsupportedFile as exc:
        return f"{name}: {exc}", None
    except Exception as exc:  # noqa: BLE001 - shown to the analyst
        return f"{name}: could not read it ({exc}).", None
    if rec.get("duplicate"):
        same = "the same file" if rec.get("similarity", 1) >= 0.999 else "the same report"
        return f"{name}: {same} as {rec.get('filename', 'a file')} already in this run; linked to it.", None
    line = f"{name}: {docs.summary(rec)}"
    if rec.get("routed"):
        line += f"; imported as {rec['routed']}"
    elif kind == "sheet" and refused:
        line += f"; a terminal export, but not imported: {refused.rstrip('.')}. Nothing from it was stored"
    elif kind == "sheet":
        line += "; its tables are offered in Stage 3 (Import financials, from documents)"
    state, why = docs.status(rec)
    if state != "used" and not rec.get("routed"):
        line += f" [{'context only' if state == 'related' else 'not used'}: {why}]"
    return line + ".", rec


def finish(run_id: str, added: bool) -> str:
    """After the last file of a drop: forget memoised Street data and say which stages to re-run."""
    from erw.services import doc_flow, street

    street.clear_memo()
    tail = " Run the agent at each stage to use them."
    try:  # stages that already have a version: flag them (approved data is never changed)
        from app.services import workflow

        flagged = sorted(doc_flow.pending(workflow(), run_id))
        if flagged and added:
            tail = (
                " Stages with a version that can use the new document(s): "
                + ", ".join(f"{s} ({doc_flow.STAGE_NAMES[s]})" for s in flagged)
                + ". Each shows a notice; re-run its agent to get proposals (approved data is unchanged)."
            )
    except Exception:  # noqa: BLE001 - the hint is optional
        pass
    return tail


def add_files(run_id: str, stage: int, contents: list[str], filenames: list[str]) -> str:
    """Store files given as ``dcc.Upload`` contents (base64 data URLs: the single-file boxes of Stage 2
    still send those); a one-line result per file, then which stages to re-run. The drop box in every
    stage's inputs card does not come through here: see :func:`add_one` and :data:`UPLOAD_URL`."""
    context = _context(run_id)
    out = []
    added = False
    for content, name in zip(contents, filenames, strict=False):
        try:
            data = base64.b64decode(content.split(",", 1)[1])
        except Exception as exc:  # noqa: BLE001 - shown to the analyst
            out.append(f"{name}: could not read it ({exc}).")
            continue
        with _ONE_AT_A_TIME:
            line, rec = add_one(run_id, stage, name, data, context)
        del data
        out.append(line)
        added = added or rec is not None
    return " ".join(out) + finish(run_id, added)


def upload_one(run_id: str, stage: int, upload: Any) -> dict[str, Any]:
    """One file from the drop box (a werkzeug ``FileStorage``, already spooled to disk by the web
    server): read it, store it, answer with its line. Waits its turn behind any upload being read."""
    name = str(getattr(upload, "filename", "") or "document")
    with _ONE_AT_A_TIME:
        data = upload.read()
        try:
            upload.close()
        except Exception:  # noqa: BLE001 - the spool file is removed with the request anyway
            pass
        line, rec = add_one(run_id, stage, name, data)
    return {"line": line, "added": rec is not None}


def _subject(rec: dict[str, Any]) -> str:
    subs = (rec.get("profile") or {}).get("subjects") or []
    names = [s.get("ticker") or s.get("name") or "" for s in subs[:3]]
    return ", ".join(n for n in names if n)


def _used_by(run_id: str) -> dict[str, list[int]]:
    try:
        from app.services import workflow
        from erw.services import doc_flow

        return doc_flow.used_by(workflow(), run_id)
    except Exception:  # noqa: BLE001 - the list works without it
        return {}


def doc_meta(rec: dict[str, Any], cited: list[int]) -> str:
    """'added at Stage 1 · about ADBE · can inform Stage 1, 2, 4, 5, 6 · cited in Stage 2, 4'."""
    from erw.services import doc_flow

    bits = []
    if rec.get("added_stage"):
        bits.append(f"added at Stage {rec['added_stage']}")
    subject = _subject(rec)
    if subject:
        bits.append(f"about {subject}")
    can = doc_flow.stages_for(rec)
    if can:
        bits.append("can inform Stage " + ", ".join(str(s) for s in can))
    bits.append(("cited in Stage " + ", ".join(str(s) for s in cited)) if cited else "not cited yet")
    return " · ".join(bits)


def doc_items(run_id: str | None, stage: Any = 0) -> list[Any]:
    from erw.services import research_docs as docs

    recs = docs.documents(run_id, with_text=False)
    if not recs:
        return [html.Li("None yet.", className="erw-muted")]
    cited = _used_by(run_id or "")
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
                    html.Div(doc_meta(rec, cited.get(rec["doc_id"], [])), className="erw-hint"),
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
                    *(
                        [_decode_button(run_id or "", rec["doc_id"])]
                        if rec.get("doc_type") == "broker_report" and rec.get("ticker")
                        else []
                    ),
                    *([html.Div("; ".join(notes), className="erw-hint")] if notes else []),
                ]
            )
        )
    return items


def _decode_button(run_id: str, doc_id: str) -> Any:
    """Opens the Broker targets tab on this report: its price target reverse-engineered."""
    from app.pages import broker_targets

    return broker_targets.open_button(run_id, doc_id)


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


def list_needed(trigger: Any, shown_run: str | None, run_id: str | None) -> bool:
    """Whether a stage's document list should be redrawn.

    The list is read from the run's one document store each time the stage's panel is drawn for the open
    run (``shown-run``, set by the stage callback in app/pages/research.py: a run is opened, the stage's
    tab is selected, the page loads), so a document added at one stage is there when a later stage is
    opened. A stage that is not on screen is not drawn, and neither is its list: redrawing all six lists
    on every run change was a third of the callbacks at page load (docs/perf/README.md). An upload or an
    include/exclude click in the stage (``doc-tick``) always redraws its list.
    """
    if isinstance(trigger, dict) and trigger.get("type") == "stage-doc-tick":
        return True
    return shown_run == run_id


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    from flask import jsonify, request

    def _stage_of(value: Any) -> int:
        try:
            return min(6, max(1, int(value)))
        except (TypeError, ValueError):
            return 1

    # The drop box posts here (assets/doc_upload.js), one file per request; the answer is that file's
    # line. Nothing of the file goes through a Dash callback or stays in the page.
    @app.server.route(UPLOAD_URL, methods=["POST"])
    def _upload():  # type: ignore[no-untyped-def]
        run_id = (request.form.get("run") or "").strip()
        upload = request.files.get("file")
        if not run_id:
            return jsonify(line=NO_RUN, added=False, no_run=True)
        if upload is None:
            return jsonify(line="No file was received.", added=False), 400
        return jsonify(upload_one(run_id, _stage_of(request.form.get("stage")), upload))

    @app.server.route(FINISH_URL, methods=["POST"])
    def _upload_finish():  # type: ignore[no-untyped-def]
        run_id = (request.form.get("run") or "").strip()
        if not run_id:
            return jsonify(tail="")
        return jsonify(tail=finish(run_id, request.form.get("added") == "1"))

    @app.callback(
        Output(pid("doc-list", MATCH), "children"),
        Input(pid("doc-tick", MATCH), "data"),
        Input(pid("shown-run", MATCH), "data"),
        State("research-run", "value"),
        State(pid("doc-list", MATCH), "id"),
    )
    def _list(_tick, shown_run, run_id, cid):  # type: ignore[no-untyped-def]
        if not list_needed(callback_context.triggered_id, shown_run, run_id):
            raise PreventUpdate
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
