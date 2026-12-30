"""Stage 6 work area: the report editor (blueprint 2.2 F, 6.2).

Outline (add / reorder / remove sections) · editor tabs (Write: sections + claim tagger; View & fields;
Key questions; Claims; Preview) · checks, insert helpers and export. The stage payload JSON (under
"Advanced") stays the single source the review gate saves: editor edits rebuild it (``report_doc`` is
assembled from the sections, so Coverage and exports keep working), and a payload change from elsewhere
(run picked, draft created, saved, agent proposal accepted) re-renders the editor. A ``rep-origin`` store
holds the hash of the last payload the editor wrote, so the editor does not re-render under the
analyst's cursor after its own edit.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

from app.components import exhibit_view as exv
from app.components import report_editor as ed
from app.components import report_quality, trace_panel
from app.components.plan_view import key_questions
from app.components.plan_view import load as load_json
from app.components.report_view import report_view
from app.components.stage_panel import pid
from erw.domain.models import Framing, StageId
from erw.domain.stages import STAGES
from erw.domain.stages.stage6_templates import ReportTemplate, framing_of, report_template
from erw.domain.stages.stage6_view import DEFAULT_DISCLAIMER, norm_question
from erw.exhibits import report as exr
from erw.export.report_pdf import report_pdf
from erw.services import report_checks as rc
from erw.services import report_doc as rd
from erw.services import scorecard as sc

STAGE = StageId.VIEW
PREVIEW = "view-preview"
STUBS = "view-kq-stubs"


def parse(payload_text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(payload_text) if payload_text and payload_text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def dump(view: dict[str, Any]) -> str:
    return json.dumps(view, indent=2, default=str)


def digest(text: str | None) -> str:
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()


def add_answer_slots(payload_text: str | None, brief: dict[str, Any]) -> str | None:
    """Add an empty answer for every key question in the brief that has none. None if nothing to add."""
    data = parse(payload_text)
    answers = [a for a in data.get("key_question_answers") or [] if isinstance(a, dict)]
    have = {norm_question(a.get("question", "")) for a in answers}
    added = [
        {
            "question": q["question"],
            "answer": "",
            "claim_type": "analyst_judgment",
            "evidence_ids": [],
            "object_refs": [],
        }
        for q in key_questions(brief)
        if norm_question(q["question"]) not in have
    ]
    if not added:
        return None
    data["key_question_answers"] = answers + added
    return dump(data)


def _company(inherited: dict[str, Any]) -> tuple[str, str]:
    company = (inherited.get(StageId.BRIEF.key) or {}).get("company") or {}
    return str(company.get("name") or ""), str(company.get("ticker") or "")


def editor_view(payload_text: str | None, inherited: dict[str, Any]) -> dict[str, Any]:
    """The payload as the editor sees it: sections filled (split from report_doc for older payloads)."""
    name, ticker = _company(inherited)
    label = f"{name} ({ticker})" if name and ticker else name or ticker
    view = parse(payload_text)
    template = report_template(view, inherited)
    view = rd.ensure_sections(view, label, template.section_titles())
    view.setdefault("disclaimer", default_disclaimer(template))
    return view


# ------------------------------------------------------------------ fields <-> payload
def _split_refs(refs: list[str] | None, evidence: list[str] | None = None) -> tuple[list[str], list[str]]:
    """(evidence_ids, object_refs) from one evidence picker: URLs and refs that were already evidence ids
    go to evidence_ids, everything else (approved stage outputs) to object_refs."""
    refs = [r for r in refs or [] if r]
    ev = set(evidence or [])
    is_ev = [r.startswith("http") or r in ev for r in refs]
    return [r for r, e in zip(refs, is_ev, strict=True) if e], [
        r for r, e in zip(refs, is_ev, strict=True) if not e
    ]


def _num(v: Any) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def field_values(view: dict[str, Any]) -> list[Any]:
    """Values for the static form fields, in ``ed.FIELDS`` order."""
    rng = view.get("fair_value_range") or [None, None]
    cats = "\n".join(
        f"{c.get('event', '')}{' | ' + c['date'] if c.get('date') else ''}"
        for c in view.get("catalysts") or []
        if isinstance(c, dict)
    )
    values = {
        "rating_or_conviction": view.get("rating_or_conviction", ""),
        "price_target": view.get("price_target"),
        "fair_value_range_low": rng[0] if len(rng) > 0 else None,
        "fair_value_range_high": rng[1] if len(rng) > 1 else None,
        "position_size": view.get("position_size", ""),
        "market_view": view.get("market_view", ""),
        "variant_view": view.get("variant_view", ""),
        "catalysts": cats,
        "risks": "\n".join(view.get("risks") or []),
        "thesis_breaks": "\n".join(view.get("thesis_breaks") or []),
        "kpis_to_monitor": "\n".join(view.get("kpis_to_monitor") or []),
        "premortem": view.get("premortem", ""),
        "disclaimer": view.get("disclaimer", ""),
        "report_title": view.get("report_title", ""),
        "layout": view.get("layout", "") or "",
        "optional_sections": list(view.get("optional_sections") or []),
    }
    return [values[key] for _, key in ed.FIELDS]


def apply_edits(
    view: dict[str, Any],
    brief: dict[str, Any],
    sections: dict[str, dict[str, str]],
    fields: list[Any],
    kq: list[tuple[str, str, list[str]]],
    claims: list[tuple[str, list[str]]],
) -> dict[str, Any]:
    """New payload from the editor's current values.

    ``sections``: section id -> {"title", "body"}; ``fields``: values in ``ed.FIELDS`` order; ``kq``:
    (answer, claim type, refs) per row of ``ed.kq_rows``; ``claims``: (claim type, refs) per claim.
    """
    out = dict(view)
    out["sections"] = [
        {**s, **{k: v for k, v in (sections.get(str(s.get("id"))) or {}).items() if v is not None}}
        for s in out.get("sections") or []
    ]
    f = dict(zip([key for _, key in ed.FIELDS], fields, strict=True))
    lines = lambda key: [x.strip() for x in str(f[key] or "").splitlines() if x.strip()]  # noqa: E731
    cats = []
    for line in lines("catalysts"):
        event, _, when = line.partition("|")
        cats.append({"event": event.strip(), "date": when.strip()})
    low, high = _num(f["fair_value_range_low"]), _num(f["fair_value_range_high"])
    out.update(
        rating_or_conviction=str(f["rating_or_conviction"] or "").strip(),
        price_target=_num(f["price_target"]),
        fair_value_range=[low, high] if low is not None and high is not None else None,
        position_size=str(f["position_size"] or "").strip(),
        market_view=str(f["market_view"] or "").strip(),
        variant_view=str(f["variant_view"] or "").strip(),
        catalysts=cats,
        risks=lines("risks"),
        thesis_breaks=lines("thesis_breaks"),
        kpis_to_monitor=lines("kpis_to_monitor"),
        premortem=str(f["premortem"] or "").strip(),
        disclaimer=str(f["disclaimer"] or "").strip(),
        report_title=str(f["report_title"] or "").strip(),
        layout=str(f["layout"] or "").strip(),
        optional_sections=[str(x) for x in f["optional_sections"] or [] if str(x).strip()],
    )
    existing = {
        norm_question(a.get("question", ""))
        for a in view.get("key_question_answers") or []
        if isinstance(a, dict)
    }
    answers = []
    for i, row in enumerate(ed.kq_rows(view, brief)):
        if i < len(kq):
            ans, ctype, refs = kq[i]
            urls, objs = _split_refs(refs, row.get("evidence_ids"))
        else:
            ans, ctype = row.get("answer", ""), row.get("claim_type")
            urls, objs = list(row.get("evidence_ids") or []), list(row.get("object_refs") or [])
        # keep a row once it has an answer or was already in the payload (e.g. an "Add answer slots" slot);
        # never invent empty answers, which the approval rule would count as unanswered
        if str(ans or "").strip() or norm_question(row.get("question", "")) in existing:
            answers.append(
                {
                    "question": row.get("question", ""),
                    "answer": str(ans or ""),
                    "claim_type": ctype or "analyst_judgment",
                    "evidence_ids": urls,
                    "object_refs": objs,
                }
            )
    out["key_question_answers"] = answers
    new_claims = []
    for i, c in enumerate(view.get("claims") or []):
        if i < len(claims):
            ctype, refs = claims[i]
            urls, objs = _split_refs(refs, c.get("evidence_ids"))
        else:
            ctype, urls, objs = c.get("claim_type"), c.get("evidence_ids", []), c.get("object_refs", [])
        new_claims.append(
            {**c, "claim_type": ctype or c.get("claim_type"), "evidence_ids": urls, "object_refs": objs}
        )
    out["claims"] = new_claims
    return rd.with_doc(out)


def from_valuation(view: dict[str, Any], inherited: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Price target and fair value range from the approved Stage 5 valuation.

    The target is the price target Stage 5 approved (its primary method: a multiple on a forward metric)
    when there is one; valuations without it (DCF only) give the probability-weighted value."""
    val = inherited.get(StageId.VALUATION.key) or {}
    fc = inherited.get(StageId.FORECAST.key) or {}
    approved = val.get("price_target")
    target = approved.get("target") if isinstance(approved, dict) else None
    what = "price target"
    if not isinstance(target, (int, float)) or isinstance(target, bool) or target <= 0:
        target, what = sc.weighted_value(val, fc), "value"
    weighted = target
    rng = sc.value_range(val, fc)
    if weighted is None and not rng:
        return view, "No approved Stage 5 valuation to take values from."
    out = dict(view)
    if weighted is not None:
        out["price_target"] = round(weighted, 2)
    if rng:
        out["fair_value_range"] = rng
    price = sc.share_price(val)
    note = f"From Stage 5: {what} {weighted:,.2f}" if weighted is not None else "From Stage 5"
    if price and weighted is not None:
        note += f" vs price {price:,.2f} ({weighted / price - 1:+.0%})"
    return out, note + "."


# ------------------------------------------------------------------ page
def check_report(view: dict[str, Any], inherited: dict[str, Any], run_id: str | None) -> rc.Report:
    """The consistency checks for the editor: with the run's records (stage versions, documents, Street
    dates, exhibit data) when they can be read, else the checks that need only the payloads."""
    context = None
    if run_id and inherited:
        try:
            context = rc.load_context(run_id, view, inherited)
        except Exception:  # noqa: BLE001 - the payload-only checks still run
            context = None
    return rc.run(view, inherited, context)


def work_area() -> html.Div:
    return ed.layout()


def _framing(inherited: dict[str, Any]) -> str:
    return framing_of(inherited)


def default_disclaimer(template: ReportTemplate) -> str:
    """The standard disclaimer, plus the template's extra line (sell-side: analyst certification)."""
    return f"{DEFAULT_DISCLAIMER} {template.disclaimer_extra}".strip()


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    payload = pid("payload", STAGE)
    inherited_id = pid("inherited", STAGE)
    field_ids = [ed.fid(name) for name, _ in ed.FIELDS]

    # -------------------------------------------------- render: payload -> editor
    @app.callback(
        Output("rep-outline", "children"),
        Output("rep-sections", "children"),
        Output("rep-kq", "children"),
        Output("rep-claims", "children"),
        Output(PREVIEW, "children"),
        Output("rep-checks", "children"),
        Output("rep-tag-section", "options"),
        Output("rep-tag-refs", "options"),
        Output("rep-rating-list", "children"),
        Output("rep-l-rating", "children"),
        Output("rep-l-target", "children"),
        Output("rep-l-position", "children"),
        Output("rep-exhibits", "children"),
        *[Output(i, "value") for i in field_ids],
        Input(payload, "value"),
        Input(inherited_id, "children"),
        State("rep-origin", "data"),
        State("research-run", "value"),
    )
    def _render(payload_text, inherited_text, origin, run_id):  # type: ignore[no-untyped-def]
        inherited = load_json(inherited_text)
        brief = inherited.get(StageId.BRIEF.key) or {}
        view = editor_view(payload_text, inherited)
        data = exv.report_data(inherited, view, run_id) if inherited else None
        checks = ed.checks_view(rd.editor_checks(view, inherited))
        preview = report_view(
            view,
            "Start a draft for this stage to write the report.",
            brief=brief,
            valuation=inherited.get(StageId.VALUATION.key) or {},
            forecast=inherited.get(StageId.FORECAST.key) or {},
            data=data,
        )
        mine = origin is not None and origin == digest(payload_text) and ctx.triggered_id == payload
        if mine:  # the editor wrote this payload: keep inputs as they are, refresh read-only parts
            return (
                ed.outline(view),
                no_update,
                no_update,
                ed.claim_editors(view, rd.evidence_options(inherited)),
                preview,
                checks,
                [{"label": s.get("title", ""), "value": s.get("id")} for s in view.get("sections") or []],
                no_update,
                no_update,
                no_update,
                no_update,
                no_update,
                no_update,
                *[no_update] * len(field_ids),
            )
        options = rd.evidence_options(inherited)
        template = report_template(view, inherited)
        ratings = list(template.rating_options)
        return (
            ed.outline(view),
            ed.section_editors(view, template.guidance, exv.section_lines(view, data)),
            ed.kq_editors(view, brief, options),
            ed.claim_editors(view, options),
            preview,
            checks,
            [{"label": s.get("title", ""), "value": s.get("id")} for s in view.get("sections") or []],
            options,
            [html.Option(value=r) for r in ratings],
            template.rating_label,
            template.target_label,
            "Position size" if template.framing == Framing.BUY_SIDE else "Position size (n/a for sell-side)",
            ed.exhibit_editors(view, exv.placed(view, data), exv.suggestion_rows(view, data))
            if data is not None
            else ed.exhibit_editors(view, [], []),
            *field_values(view),
        )

    @app.callback(
        Output({"type": "rep-ex-sec", "eid": ALL}, "options"),
        Input(payload, "value"),
        State({"type": "rep-ex-sec", "eid": ALL}, "id"),
        prevent_initial_call=True,
    )
    def _exhibit_section_names(payload_text, ids):  # type: ignore[no-untyped-def]
        """Section pickers follow renamed, added and removed sections. The Exhibits tab is not rebuilt
        after the editor's own edits (that would interrupt typing), so only the options are refreshed."""
        opts = ed.section_options(load_json(payload_text))
        return [opts for _ in ids]

    # -------------------------------------------------- edits: editor -> payload
    @app.callback(
        Output(payload, "value", allow_duplicate=True),
        Output("rep-origin", "data", allow_duplicate=True),
        Input({"type": "rep-sec-title", "sid": ALL}, "value"),
        Input({"type": "rep-sec-body", "sid": ALL}, "value"),
        *[Input(i, "value") for i in field_ids],
        Input({"type": "rep-kq-ans", "i": ALL}, "value"),
        Input({"type": "rep-kq-type", "i": ALL}, "value"),
        Input({"type": "rep-kq-refs", "i": ALL}, "value"),
        Input({"type": "rep-cl-type", "i": ALL}, "value"),
        Input({"type": "rep-cl-refs", "i": ALL}, "value"),
        Input({"type": "rep-ex-title", "eid": ALL}, "value"),
        Input({"type": "rep-ex-cap", "eid": ALL}, "value"),
        Input({"type": "rep-ex-set", "eid": ALL}, "value"),
        State(payload, "value"),
        State(inherited_id, "children"),
        prevent_initial_call=True,
    )
    def _edit(titles, bodies, *rest):  # type: ignore[no-untyped-def]
        n = len(field_ids)
        fields = list(rest[:n])
        (
            kq_ans,
            kq_type,
            kq_refs,
            cl_type,
            cl_refs,
            ex_title,
            ex_cap,
            ex_set,
            payload_text,
            inherited_text,
        ) = rest[n:]
        inherited = load_json(inherited_text)
        view = editor_view(payload_text, inherited)
        sec_ids = [x["id"]["sid"] for x in ctx.inputs_list[0]]
        sections = {sid: {"title": t, "body": b} for sid, t, b in zip(sec_ids, titles, bodies, strict=False)}
        kq = list(zip(kq_ans, kq_type, kq_refs, strict=False))
        claims = list(zip(cl_type, cl_refs, strict=False))
        new = apply_edits(view, inherited.get(StageId.BRIEF.key) or {}, sections, fields, kq, claims)
        ex_ids = [x["id"]["eid"] for x in ctx.inputs_list[-3]]
        for eid, t, c, st in zip(ex_ids, ex_title, ex_cap, ex_set, strict=False):
            new = exr.update(new, eid, title=(t or "").strip(), caption=(c or "").strip(), settings=st or "")
        new = STAGES[StageId.VIEW].settle(rd.with_doc(new), inherited, view, typed=True)
        text = dump(new)
        if parse(text) == parse(payload_text):
            return no_update, no_update
        return text, digest(text)

    # -------------------------------------------------- structural actions
    @app.callback(
        Output(payload, "value", allow_duplicate=True),
        Output("rep-origin", "data", allow_duplicate=True),
        Output("rep-tag-msg", "children"),
        Output("rep-val-note", "children"),
        Output("rep-ex-msg", "children"),
        Input("rep-add-sec", "n_clicks"),
        Input({"type": "rep-sec-up", "sid": ALL}, "n_clicks"),
        Input({"type": "rep-sec-down", "sid": ALL}, "n_clicks"),
        Input({"type": "rep-sec-del", "sid": ALL}, "n_clicks"),
        Input({"type": "rep-cl-del", "i": ALL}, "n_clicks"),
        Input("rep-tag-btn", "n_clicks"),
        Input("rep-ins-val", "n_clicks"),
        Input("rep-ins-scen", "n_clicks"),
        Input("rep-ins-fin", "n_clicks"),
        Input("rep-f-fromval", "n_clicks"),
        Input(STUBS, "n_clicks"),
        Input("rep-ex-default", "n_clicks"),
        Input({"type": "rep-ex-add", "chart": ALL}, "n_clicks"),
        Input({"type": "rep-ex-up", "eid": ALL}, "n_clicks"),
        Input({"type": "rep-ex-down", "eid": ALL}, "n_clicks"),
        Input({"type": "rep-ex-del", "eid": ALL}, "n_clicks"),
        Input({"type": "rep-ex-sec", "eid": ALL}, "value"),
        State(payload, "value"),
        State(inherited_id, "children"),
        State("research-run", "value"),
        State("rep-new-title", "value"),
        State("rep-tag-section", "value"),
        State("rep-tag-text", "value"),
        State("rep-tag-type", "value"),
        State("rep-tag-refs", "value"),
        State("rep-tag-url", "value"),
        prevent_initial_call=True,
    )
    def _action(*args):  # type: ignore[no-untyped-def]
        payload_text, inherited_text, run_id, new_title, tag_sec, tag_text, tag_type, tag_refs, tag_url = (
            args[-9:]
        )
        trig = ctx.triggered_id
        nothing = (no_update,) * 5
        if trig is None or not ctx.triggered or not ctx.triggered[0].get("value"):
            return nothing
        inherited = load_json(inherited_text)
        brief = inherited.get(StageId.BRIEF.key) or {}
        view = editor_view(payload_text, inherited)
        before = view
        msg: Any = no_update
        note: Any = no_update
        ex_msg: Any = no_update
        kind = trig.get("type") if isinstance(trig, dict) else trig
        if kind == "rep-ex-sec":
            current = next((e for e in exr.exhibits(view) if e["id"] == trig["eid"]), None)
            new_sec = ctx.triggered[0].get("value")
            if current is None or not new_sec or current.get("section_id") == new_sec:
                return nothing
            view = exr.update(view, trig["eid"], section_id=new_sec)
        elif kind in ("rep-ex-up", "rep-ex-down"):
            view = exr.move(view, trig["eid"], -1 if kind == "rep-ex-up" else 1)
        elif kind == "rep-ex-del":
            view = exr.remove(view, trig["eid"])
        elif kind in ("rep-ex-add", "rep-ex-default"):
            data = exv.report_data(inherited, view, run_id)
            if kind == "rep-ex-add":
                sug = next((s for s in exr.suggestions(data, view) if s.chart.key == trig["chart"]), None)
                if sug is None or not sug.section_id:
                    return (
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        "That exhibit has no data for this run.",
                    )
                view, _ = exr.add(view, sug.chart.key, sug.section_id)
                ex_msg = f"Added “{sug.chart.name}” to “{sug.section_title}”."
            else:
                items = exr.default_set(data, view)
                if not items:
                    return (
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        "Nothing to add: the suggested set is in.",
                    )
                for item in items:
                    view, _ = exr.add(view, item["chart"], item["section_id"])
                ex_msg = f"Added {len(items)} exhibits."
        elif kind == "rep-add-sec":
            view, _ = rd.add_section(view, new_title or "New section")
        elif kind == "rep-sec-up":
            view = rd.move_section(view, trig["sid"], -1)
        elif kind == "rep-sec-down":
            view = rd.move_section(view, trig["sid"], 1)
        elif kind == "rep-sec-del":
            view = rd.remove_section(view, trig["sid"])
        elif kind == "rep-cl-del":
            claims = list(view.get("claims") or [])
            if 0 <= trig["i"] < len(claims):
                claims.pop(trig["i"])
            view = {**view, "claims": claims}
        elif kind == "rep-tag-btn":
            refs = [*(tag_refs or []), *([tag_url.strip()] if tag_url and tag_url.strip() else [])]
            view, err = rd.tag_claim(view, tag_sec or "", tag_text or "", tag_type or "", refs)
            msg = (
                html.Div(err, className="text-danger small")
                if err
                else html.Div("Claim tagged.", className="text-success small")
            )
            if err:
                return no_update, no_update, msg, no_update, no_update
        elif kind in ("rep-ins-val", "rep-ins-scen", "rep-ins-fin"):
            builder, section = {
                "rep-ins-val": (rd.valuation_table, "Valuation"),
                "rep-ins-scen": (rd.scenario_table, "Valuation"),
                "rep-ins-fin": (rd.key_financials, "Earnings quality"),
            }[kind]
            text, claims = builder(inherited)
            if not text:
                return (
                    no_update,
                    no_update,
                    html.Div("No approved data for that table yet.", className="text-danger small"),
                    no_update,
                    no_update,
                )
            view = rd.insert_block(view, section, text, claims)
            msg = html.Div(f"Inserted into “{section}”.", className="text-success small")
        elif kind == "rep-f-fromval":
            view, note = from_valuation(view, inherited)
        elif kind == STUBS:
            out = add_answer_slots(dump(view), brief)
            if out is None:
                return nothing
            view = parse(out)
        view = STAGES[StageId.VIEW].settle(rd.with_doc(view), inherited, before)
        return dump(view), None, msg, note, ex_msg

    # -------------------------------------------------- consistency checks (only while their tab is open)
    @app.callback(
        Output("rep-chk-body", "children"),
        Output("rep-chk-fixes", "data"),
        Input("rep-tabs", "active_tab"),
        Input("rep-chk-run", "n_clicks"),
        Input(payload, "value"),
        State(inherited_id, "children"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _checks(tab, _run, payload_text, inherited_text, run_id):  # type: ignore[no-untyped-def]
        if tab != "checks":
            return no_update, no_update
        inherited = load_json(inherited_text)
        view = editor_view(payload_text, inherited)
        return ed.consistency_view(check_report(view, inherited, run_id), rc.GROUPS)

    # -------------------------------------------------- trace a number (only while its tab is open)
    @app.callback(
        Output("rep-trace-body", "children"),
        Input("rep-tabs", "active_tab"),
        Input(payload, "value"),
        State(inherited_id, "children"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _trace(tab, payload_text, inherited_text, run_id):  # type: ignore[no-untyped-def]
        if tab != "trace":
            return no_update
        inherited = load_json(inherited_text)
        view = editor_view(payload_text, inherited)
        try:
            return trace_panel.report_view(trace_panel.report_result(view, inherited, run_id))
        except Exception as exc:  # noqa: BLE001 - said on the tab; the editor keeps working
            return html.Div(
                f"The trace could not be built ({type(exc).__name__}: {exc}).", className="text-danger small"
            )

    @app.callback(
        Output(payload, "value", allow_duplicate=True),
        Output("rep-origin", "data", allow_duplicate=True),
        Output("rep-chk-msg", "children"),
        Input({"type": "rep-chk-fix", "i": ALL}, "n_clicks"),
        State("rep-chk-fixes", "data"),
        State(payload, "value"),
        State(inherited_id, "children"),
        prevent_initial_call=True,
    )
    def _fix(_clicks, fixes, payload_text, inherited_text):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered or not ctx.triggered[0].get("value"):
            return no_update, no_update, no_update
        fixes = fixes or []
        if not 0 <= trig["i"] < len(fixes):
            return no_update, no_update, no_update
        inherited = load_json(inherited_text)
        view = editor_view(payload_text, inherited)
        fixed, message = rc.apply_fix(view, fixes[trig["i"]], inherited)
        if fixed is view:
            return no_update, no_update, html.Div(message, className="text-danger small")
        fixed = STAGES[StageId.VIEW].settle(rd.with_doc(fixed), inherited, view)
        return dump(fixed), None, html.Div(message, className="text-success small")

    @app.callback(
        Output("rep-tabs", "active_tab", allow_duplicate=True),
        Input({"type": "rep-chk-go", "t": ALL, "n": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def _go(_clicks):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered or not ctx.triggered[0].get("value"):
            return no_update
        return ed.CHK_TABS.get(trig["t"], "write")  # a section id opens the Write tab

    # -------------------------------------------------- export
    @app.callback(
        Output("rep-download", "data"),
        Output("rep-exp-msg", "children"),
        Input("rep-exp-md", "n_clicks"),
        Input("rep-exp-pdf", "n_clicks"),
        State(payload, "value"),
        State(inherited_id, "children"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _export(_md, _pdf, payload_text, inherited_text, run_id):  # type: ignore[no-untyped-def]
        if not ctx.triggered or not ctx.triggered[0].get("value"):
            return no_update, no_update
        inherited = load_json(inherited_text)
        view = rd.with_doc(editor_view(payload_text, inherited))
        name, ticker = _company(inherited)
        data = exv.report_data(inherited, view, run_id) if inherited else None
        stem = f"{ticker or 'report'}_research_report_draft"
        # the same checks as the Checks tab: the file still downloads, with a warning if errors remain
        banner = ed.export_banner(check_report(view, inherited, run_id).errors)
        if ctx.triggered_id == "rep-exp-pdf":
            return dcc.send_bytes(report_pdf(view, name, ticker, data=data), f"{stem}.pdf"), banner
        md = (
            exr.markdown(view, data) if view.get("sections") else (view.get("report_doc") or "")
        ).rstrip() + f"\n\n---\n\n*{view.get('disclaimer') or DEFAULT_DISCLAIMER}*\n"
        return dict(content=md, filename=f"{stem}.md", type="text/markdown"), banner

    # -------------------------------------------------- report quality (advisory; own tab)
    report_quality.register_callbacks(app, payload, inherited_id, editor_view, dump, digest)
