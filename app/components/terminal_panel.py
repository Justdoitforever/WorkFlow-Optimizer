"""Terminal-export upload slot with its "How to export" guide and the read / missing lists.

The same panel sits in Stage 2 (peers), and Stage 5 (comps and consensus); the Stage 1 document drop routes
the same files here (``app.components.doc_store.route_sheet``). Every slot adds to the company's one
snapshot (``erw.services.street.import_terminal``): a peers export does not remove the consensus.

Ids are pattern-matched on ``where`` ("s2", "s5"), so one set of callbacks serves every slot. After an
upload the slot shows what was read (peers, metrics, years, bases, each with its source and date) and what
is still missing, each with a one-line fix (``erw.ingest.terminal_guide.report``). A refused file says
exactly why and nothing from it is stored.
"""

from __future__ import annotations

import base64
import re
from typing import Any

import dash_bootstrap_components as dbc
from dash import MATCH, Input, Output, State, ctx, dcc, html, no_update

from erw.ingest import terminal_guide as tg

ACCEPT = ".xlsx,.xlsm,.csv"
SLOTS = ("s2", "s5")  # Stage 2 peers, Stage 5 comps and consensus


def _id(kind: str, where: str) -> dict[str, str]:
    return {"type": f"term-{kind}", "where": where}


def guide() -> html.Div:
    """The step-by-step export guide: one tab per terminal, Bloomberg first."""
    tabs = []
    for source, steps in tg.GUIDE.items():
        body = [
            html.Div(
                [
                    html.Div(s.title, className="erw-label"),
                    html.Ul([html.Li(line) for line in s.lines], className="erw-hint mb-2"),
                ]
            )
            for s in steps
        ]
        tabs.append(dbc.Tab(html.Div(body, className="pt-2"), label=source))
    return html.Div(
        [
            dbc.Tabs(tabs),
            html.Small(tg.ACCEPTS, className="erw-hint d-block mt-1"),
            html.Small(
                "Files are kept on this computer only (data/street, outside git): terminal data is licensed.",
                className="erw-hint d-block",
            ),
        ]
    )


def panel(where: str, title: str, hint: str) -> html.Div:
    """Upload chip, template download, the guide (collapsed) and the status lists."""
    return html.Div(
        [
            html.Div(
                [
                    html.Span(title, className="erw-label me-1"),
                    dcc.Upload(
                        html.Span(
                            [html.I(className="bi bi-upload"), "Upload terminal export"],
                            className="erw-street-chip",
                            title="Bloomberg, Capital IQ or FactSet: the filled template, or a consensus "
                            "or comps screen exported to Excel as it is.",
                        ),
                        id=_id("upload", where),
                        accept=ACCEPT,
                        multiple=False,
                    ),
                    html.Span(
                        [html.I(className="bi bi-download"), "Excel template"],
                        id=_id("template", where),
                        n_clicks=0,
                        className="erw-street-chip",
                        role="button",
                        title="The template for the Bloomberg / Capital IQ / FactSet Excel add-ins, with "
                        "the field for each cell",
                    ),
                    html.Span(
                        [html.I(className="bi bi-question-circle"), "How to export"],
                        id=_id("guide-btn", where),
                        n_clicks=0,
                        className="erw-street-chip",
                        role="button",
                    ),
                    dcc.Download(id=_id("dl", where)),
                    dcc.Store(id=_id("ver", where), data=0),
                ],
                className="d-flex gap-2 align-items-center flex-wrap",
            ),
            html.Small(hint, className="erw-hint d-block"),
            dbc.Collapse(guide(), id=_id("guide", where), is_open=False, className="mt-1"),
            dcc.Loading(html.Div(id=_id("status", where), className="mt-1"), type="dot"),
        ],
        className="erw-term-panel mb-2",
    )


# ------------------------------------------------------------------ status (pure, tested)
def run_context(run_id: str | None) -> dict[str, Any]:
    """Ticker, company name, Stage 2 peer tickers, the Stage 4 model's forecast years and the Stage 5
    methods for a run (each best-effort: a part that cannot be read is left empty)."""
    out: dict[str, Any] = {"ticker": "", "company": "", "peers": [], "years": [], "methods": []}
    if not run_id:
        return out
    try:
        from app.services import runs, workflow
        from erw.domain.models import StageId
    except Exception:  # noqa: BLE001
        return out

    def payload(stage: Any) -> dict[str, Any]:
        try:
            cur = workflow().current(run_id, stage)
            return dict(cur.payload or {}) if cur else {}
        except Exception:  # noqa: BLE001
            return {}

    try:
        run = runs().get(run_id)
        out["ticker"] = str(run.ticker or "").upper()
        brief = payload(StageId.BRIEF)
        out["company"] = str(((brief.get("company") or {}).get("name")) or "")
    except Exception:  # noqa: BLE001
        return out

    business = payload(StageId.BUSINESS)
    out["peers"] = [
        str(p.get("ticker")).upper()
        for p in business.get("peers") or []
        if isinstance(p, dict) and p.get("ticker")
    ]
    forecast = payload(StageId.FORECAST)
    out["years"] = model_years(forecast)
    valuation = payload(StageId.VALUATION)
    choice = valuation.get("method_choice") or (valuation.get("inputs") or {}).get("method") or {}
    if isinstance(choice, dict) and choice.get("primary"):
        out["methods"] = [
            str(m.get("method"))
            for m in [choice.get("primary"), *(choice.get("cross_checks") or [])]
            if isinstance(m, dict) and m.get("method")
        ]
    if not out["methods"]:
        try:
            from erw.engine import methods as mt

            choice_ = mt.choose(mt.facts_from(business, forecast))
            out["methods"] = [str(m["method"]) for m in [choice_.primary, *choice_.cross_checks]]
        except Exception:  # noqa: BLE001
            pass
    return out


def model_years(forecast: dict[str, Any]) -> list[str]:
    """The model's forecast years as "FY2027" (base case; the reported year, "FY2025A", is left out)."""
    st = ((forecast or {}).get("statements") or {}).get("base") or {}
    out = []
    for p in st.get("periods") or []:
        if str(p).strip().upper().endswith("A"):
            continue
        m = re.search(r"FY\s*'?(\d{4}|\d{2})", str(p), re.I) or re.search(r"(\d{4})", str(p))
        if m:
            y = int(m.group(1))
            out.append(f"FY{y + 2000 if y < 100 else y}")
    return out


def status_view(snap: dict[str, Any] | None, context: dict[str, Any], note: str = "") -> html.Div:
    """What is loaded and what is missing, each missing item with its fix."""
    rep = tg.report(
        snap,
        stage2_peers=context.get("peers") or None,
        model_years=context.get("years") or None,
        methods=context.get("methods") or None,
    )
    children: list[Any] = []
    if note:
        children.append(html.Div(note, className="erw-hint mb-1"))
    if rep["read"]:
        files = (snap or {}).get("files") or []
        children.append(
            html.Div(
                [
                    html.Span("Read", className="erw-label"),
                    html.Ul([html.Li(line) for line in rep["read"]], className="erw-hint mb-1"),
                ]
            )
        )
        if files:
            children.append(
                html.Small(
                    "Files: "
                    + "; ".join(
                        f"{f.get('filename')} ({f.get('source')}, as of {f.get('as_of')}: "
                        f"{', '.join(f.get('parts') or [])})"
                        for f in files
                    ),
                    className="erw-hint d-block mb-1",
                )
            )
    if rep["missing"]:
        children.append(
            html.Div(
                [
                    html.Span("Still missing", className="erw-label"),
                    html.Ul(
                        [html.Li([html.Strong(what + ". "), fix]) for what, fix in rep["missing"]],
                        className="erw-hint mb-0",
                    ),
                ]
            )
        )
    warns = (snap or {}).get("warnings") or []
    if warns:
        children.append(html.Small("Check: " + " ".join(warns), className="erw-hint d-block"))
    return html.Div(children)


def import_file(run_id: str | None, contents: str, filename: str) -> tuple[dict[str, Any] | None, str]:
    """(snapshot, message) after an upload; (None, why) when the file is refused."""
    from erw.services import street

    context = run_context(run_id)
    ticker = context["ticker"]
    if not ticker:
        return None, "Open a run with a ticker first."
    try:
        data = base64.b64decode(contents.split(",", 1)[1])
        snap = street.import_terminal(ticker, data, filename or "export.xlsx", company=context["company"])
    except Exception as e:  # noqa: BLE001 - a bad file is reported, never raised into the page
        return None, f"Not imported ({filename}): {e} Nothing from this file was stored."
    parts = ", ".join(snap.get("read_now") or []) or "nothing"
    return snap, f"Imported {filename}: {parts}."


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(_id("guide", MATCH), "is_open"),
        Input(_id("guide-btn", MATCH), "n_clicks"),
        State(_id("guide", MATCH), "is_open"),
        prevent_initial_call=True,
    )
    def _toggle(n, is_open):  # type: ignore[no-untyped-def]
        return not is_open if n else no_update

    @app.callback(
        Output(_id("dl", MATCH), "data"),
        Input(_id("template", MATCH), "n_clicks"),
        prevent_initial_call=True,
    )
    def _template(n):  # type: ignore[no-untyped-def]
        from erw.ingest.terminal_export import make_template

        if not n:
            return no_update
        return dcc.send_bytes(make_template(), "terminal_export_template.xlsx")

    for where in SLOTS:  # one callback per slot: a pattern-matched one would run for every stage
        _register_status(app, where)


def _register_status(app, where: str) -> None:  # type: ignore[no-untyped-def]
    @app.callback(
        Output(_id("status", where), "children"),
        Output(_id("ver", where), "data"),
        Input(_id("upload", where), "contents"),
        Input("research-run", "value"),
        State(_id("upload", where), "filename"),
        State(_id("ver", where), "data"),
    )
    def _status(contents, run_id, filename, ver):  # type: ignore[no-untyped-def]
        from erw.services import street

        trig = ctx.triggered_id
        if isinstance(trig, dict) and trig.get("type") == "term-upload" and contents:
            snap, note = import_file(run_id, contents, filename)
            context = run_context(run_id)
            if snap is None:
                return status_view(street.load_terminal(context["ticker"]), context, note), no_update
            return status_view(snap, context, note), (ver or 0) + 1
        context = run_context(run_id)
        if not context["ticker"]:
            return html.Div(), no_update
        return status_view(street.load_terminal(context["ticker"]), context), no_update
