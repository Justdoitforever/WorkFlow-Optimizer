"""Stage 6 "Quality" tab: the report scored against a rubric (erw.services.report_quality).

Advisory: nothing here blocks approval. Design note: docs/design/report-quality-rubric.md.

Speed (docs/perf/README.md): the score is computed only while the Quality tab is open. A clientside
callback hands the draft to the server when the tab is on screen and the draft, rubric or run changed;
with the tab closed an edit costs no extra round trip and nothing is drawn. Fix links are plain anchors
handled by ``assets/report_quality.js`` (no callback per gap).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, ctx, dcc, html, no_update

from erw.domain.models import StageId
from erw.services import report_doc as rd
from erw.services import report_quality as rq
from erw.services.bounded import Bounded
from erw.services.check_result import FAIL, NA, PARTIAL, PASS

TAB = "quality"
STAGE_NO = {s.key: int(s) for s in StageId}
STAGE_NAME = {
    "brief": "Stage 1",
    "business": "Stage 2",
    "history": "Stage 3",
    "forecast": "Stage 4",
    "valuation": "Stage 5",
}
ICON = {
    PASS: ("bi-check-circle-fill", "erw-rq-pass"),
    PARTIAL: ("bi-circle-half", "erw-rq-partial"),
    FAIL: ("bi-x-circle-fill", "erw-rq-fail"),
}
TOP_GAPS = 8


# ------------------------------------------------------------------ layout
def tab() -> html.Div:
    return html.Div(
        [
            dcc.Store(id="rq-req"),
            html.Div(
                [
                    html.Div(
                        [
                            html.Label("Score against", className="erw-label mb-0"),
                            dbc.Select(
                                id="rq-rubric", options=rq.options(), size="sm", className="erw-rq-pick"
                            ),
                        ],
                        className="d-flex align-items-center gap-2",
                    ),
                    dbc.Button(
                        [
                            html.I(className="bi bi-layout-text-sidebar-reverse"),
                            " Add this rubric's missing sections",
                        ],
                        id="rq-add-sections",
                        n_clicks=0,
                        size="sm",
                        color="outline-secondary",
                    ),
                ],
                className="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-2",
            ),
            html.Small(
                "Advisory: this score never blocks approval. Rules can check that the parts of a "
                "professional report are present, complete and consistent with the approved stages. They "
                "cannot judge whether the argument is good: those criteria are listed for you to assess.",
                className="erw-hint d-block mb-3",
            ),
            html.Div(
                html.Small("The score appears here when the tab is open.", className="erw-muted"),
                id="rq-result",
            ),
            html.Div(
                [
                    html.Div(
                        [html.I(className="bi bi-person-check"), "Needs your judgment"],
                        className="erw-form-title",
                    ),
                    html.Small(
                        "No rule can score these. Tick a criterion when you have read its guidance and the "
                        "report meets it; ticks are saved with the draft and reported as self-assessed.",
                        className="erw-hint d-block mb-2",
                    ),
                    dcc.Checklist(id="rq-self", options=[], value=[], className="erw-rq-self"),
                ],
                className="erw-report-block mt-3",
            ),
            html.Div(
                [
                    html.Div(
                        [html.I(className="bi bi-slash-circle"), "Left out of the score"],
                        className="erw-form-title",
                    ),
                    html.Div(id="rq-na"),
                    html.Small(
                        "Set a criterion aside when it does not apply to this company; it is then left out "
                        "of the score and listed here.",
                        className="erw-hint d-block mt-2 mb-1",
                    ),
                    dcc.Dropdown(
                        id="rq-exclude", multi=True, placeholder="Set a criterion aside…", options=[]
                    ),
                ],
                className="erw-report-block mt-3",
            ),
            html.Small(id="rq-source", className="erw-hint d-block mt-3"),
        ],
        className="erw-rq",
    )


# ------------------------------------------------------------------ rendering
def _pts(v: float) -> str:
    return f"{v:.1f}".rstrip("0").rstrip(".")


def go(text: str, stage: str, target: str) -> Any:
    """A fix as a link to the place it is made (handled by assets/report_quality.js)."""
    if not text:
        return None
    attrs = {"data-rq-stage": str(STAGE_NO.get(stage or "view", 6)), "data-rq-target": target or ""}
    where = STAGE_NAME.get(stage, "")
    return html.A(
        [
            text,
            html.Span(f" Go to {where}" if where else " Show me", className="erw-rq-go-cue"),
            html.I(className="bi bi-arrow-right-short"),
        ],
        href="#",
        className="erw-rq-go",
        **attrs,  # type: ignore[arg-type]
    )


def _gap(g: rq.Gap) -> html.Li:
    icon, cls = ICON.get(g.status, ICON[FAIL])
    return html.Li(
        [
            html.I(className=f"bi {icon} {cls} erw-rq-ico"),
            html.Div(
                [
                    html.Div(
                        [
                            html.Span(g.title, className="erw-rq-gap-title"),
                            html.Span(f"−{_pts(g.lost)} pts", className="erw-rq-lost")
                            if g.lost > 0
                            else None,
                        ],
                        className="erw-rq-gap-head",
                    ),
                    html.Div(
                        [html.Span(g.category, className="erw-rq-cat"), " ", g.evidence],
                        className="erw-rq-ev",
                    ),
                    go(g.fix, g.stage, g.target),
                ],
                className="erw-rq-gap-body",
            ),
        ],
        className="erw-rq-gap",
    )


def _bar(pct: float | None) -> html.Div:
    if pct is None:
        return html.Div(className="erw-rq-bar erw-rq-bar-none")
    tone = "good" if pct >= 0.8 else "mid" if pct >= 0.5 else "low"
    return html.Div(
        html.Div(className=f"erw-rq-fill erw-rq-{tone}", style={"width": f"{round(100 * pct)}%"}),
        className="erw-rq-bar",
        title=f"{round(100 * pct)}%",
    )


def _check_rows(c: rq.Criterion) -> list[Any]:
    rows = []
    for x in c.checks:
        if x.status == NA:
            rows.append(
                html.Div(
                    [html.I(className="bi bi-dash-circle erw-rq-ico erw-muted"), x.reason],
                    className="erw-rq-chk",
                )
            )
            continue
        icon, cls = ICON.get(x.status, ICON[FAIL])
        rows.append(
            html.Div(
                [html.I(className=f"bi {icon} {cls} erw-rq-ico"), html.Span(x.evidence or x.title)],
                className="erw-rq-chk",
            )
        )
    return rows


def _category(cat: rq.Category) -> html.Details:
    n_gaps = sum(1 for c in cat.criteria if c.kind != "judgment" and c.status in (FAIL, PARTIAL))
    scored = cat.auto_points > 0
    head = html.Summary(
        [
            html.Span(cat.name, className="erw-rq-cat-name"),
            _bar(cat.pct) if scored else html.Span("not scored", className="erw-rq-cat-note"),
            html.Span(
                f"{_pts(cat.earned)} / {_pts(cat.auto_points)}" if scored else "",
                className="erw-rq-cat-pts",
                title="Points earned of the points that can be checked automatically",
            ),
            html.Span(
                f"+ {_pts(cat.judgment_points)} yours" if cat.judgment_points else "",
                className="erw-rq-cat-j",
                title="Points only you can award (see “Needs your judgment”)",
            ),
            html.Span(
                f"{n_gaps} gap{'' if n_gaps == 1 else 's'}" if n_gaps else "", className="erw-rq-cat-gaps"
            ),
        ],
        className="erw-rq-cat-row",
    )
    body: list[Any] = [html.Small(cat.note, className="erw-hint d-block mb-1")] if cat.note else []
    for c in cat.criteria:
        if c.status == NA:
            tag, cls = "n/a", "erw-rq-na"
        elif c.kind == "judgment":
            tag, cls = ("ticked" if c.ticked else "your judgment"), "erw-rq-j"
        elif c.kind == "requirement":
            tag, cls = {PASS: "met", PARTIAL: "partly", FAIL: "not met"}[c.status], ICON[c.status][1]
        else:
            tag, cls = f"{_pts(c.earned)} / {_pts(c.points)}", ICON.get(c.status, ICON[FAIL])[1]
        body.append(
            html.Div(
                [
                    html.Div(
                        [html.Span(c.text), html.Span(tag, className=f"erw-rq-tag {cls}")],
                        className="erw-rq-crit-head",
                    ),
                    html.Div(c.reason, className="erw-rq-chk erw-muted") if c.status == NA else None,
                    *(_check_rows(c) if c.status != NA else []),
                ],
                className="erw-rq-crit",
            )
        )
    return html.Details([head, html.Div(body, className="erw-rq-cat-body")], className="erw-rq-cat-block")


def scorecard(q: rq.Quality) -> list[Any]:
    """Overall score, score by category, and the ranked gaps."""
    pct = q.pct
    scored = [g for g in q.gaps if g.lost > 0]
    reqs = [g for g in q.gaps if g.lost <= 0]
    total = q.auto_points + q.judgment_points
    lines = [
        html.Div(
            [
                html.Span(f"{round(100 * pct)}%" if pct is not None else "–", className="erw-rq-big"),
                html.Span(
                    [
                        html.Div("of what can be checked automatically", className="erw-rq-big-sub"),
                        html.Div(
                            f"{_pts(q.earned)} of {_pts(q.auto_points)} points · {len(scored)} "
                            f"gap{'' if len(scored) == 1 else 's'}",
                            className="erw-muted",
                        ),
                    ]
                ),
            ],
            className="erw-rq-score",
        ),
        html.Div(
            [
                html.Div(
                    [
                        html.B(f"{_pts(q.judgment_points)} of {_pts(total)} points need your judgment. "),
                        f"You have ticked {_pts(q.self_points)}. With your own ticks the report stands at "
                        f"{round(q.self_total or 0)}/100 (self-assessed, not verified).",
                    ]
                )
                if q.judgment_points
                else None,
                html.Div(
                    f"{_pts(q.excluded_points)} points are left out because they do not apply to this "
                    "company (listed below)."
                )
                if q.excluded_points
                else None,
            ],
            className="erw-rq-notes",
        ),
    ]
    cats = html.Div(
        [
            html.Div(
                [html.I(className="bi bi-bar-chart-steps"), "Score by category"], className="erw-form-title"
            ),
            html.Div([_category(c) for c in q.categories], className="erw-rq-cats"),
        ],
        className="erw-report-block",
    )
    gap_items = [_gap(g) for g in scored]
    gaps = html.Div(
        [
            html.Div(
                [html.I(className="bi bi-sort-down"), f"Biggest gaps ({len(scored)})"],
                className="erw-form-title",
            ),
            html.Ol(gap_items[:TOP_GAPS], className="erw-rq-gaps")
            if gap_items
            else html.Small("No gaps in what can be checked automatically.", className="erw-rq-pass"),
            html.Details(
                [
                    html.Summary(f"Show {len(gap_items) - TOP_GAPS} more"),
                    html.Ol(gap_items[TOP_GAPS:], className="erw-rq-gaps", start=str(TOP_GAPS + 1)),
                ],
                className="erw-rq-more",
            )
            if len(gap_items) > TOP_GAPS
            else None,
            html.Div(
                [
                    html.Div("Requirements that carry no points", className="erw-rq-subhead"),
                    html.Ul([_gap(g) for g in reqs], className="erw-rq-gaps"),
                ]
            )
            if reqs
            else None,
        ],
        className="erw-report-block",
    )
    return [
        html.Div(lines, className="erw-report-block erw-rq-top"),
        html.Div([gaps, cats], className="erw-rq-cols"),
    ]


def self_options(q: rq.Quality) -> list[dict[str, Any]]:
    cat_of = {c.id: cat.name for cat in q.categories for c in cat.criteria}
    return [
        {
            "label": html.Span(
                [
                    html.Span(c.text, className="erw-rq-j-text"),
                    html.Span(f"{cat_of[c.id]} · {_pts(c.points)} pts", className="erw-rq-cat"),
                    html.Div(c.guidance, className="erw-rq-guide"),
                ],
                className="erw-rq-j-item",
            ),
            "value": c.id,
        }
        for c in q.judgment
    ]


def exclude_options(q: rq.Quality) -> list[dict[str, str]]:
    """Criteria the analyst may set aside: all that apply by rule, plus those already set aside."""
    out = []
    for cat in q.categories:
        for c in cat.criteria:
            if c.kind != "requirement" and (c.status != NA or c.reason == rq.EXCLUDED_BY_ANALYST):
                out.append({"label": f"{cat.name}: {c.text} ({_pts(c.points)} pts)", "value": c.id})
    return out


def na_list(q: rq.Quality) -> Any:
    if not q.excluded:
        return html.Small("Every criterion of this rubric applies to this company.", className="erw-muted")
    return html.Ul(
        [html.Li([html.B(c.text), f" ({_pts(c.points)} pts): ", c.reason]) for c in q.excluded],
        className="erw-rq-na-list",
    )


# ------------------------------------------------------------------ run context
_PRIOR: Bounded[tuple[str, str], tuple[float, int]] = Bounded(64)


def prior_reports(ticker: str, run_id: str | None) -> int | None:
    """Earlier completed reports on the company (memoised for two minutes); None when unknown."""
    if not ticker:
        return None
    key = (ticker.upper(), run_id or "")
    hit = _PRIOR.get(key)
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    try:
        from app.services import session_factory
        from erw.services import coverage as cov

        co = cov.company(session_factory(), ticker)
        n = len([r for r in (co.runs if co else []) if r.run.run_id != run_id])
    except Exception:  # noqa: BLE001 - context only: without it the estimate-change criterion is left out
        return None
    _PRIOR[key] = (time.time(), n)
    return n


def missing_sections(view: dict[str, Any], rubric_id: str) -> list[str]:
    """Outline titles of the rubric that no section of the report covers yet (matched by topic)."""
    from erw.services.report_quality import checks as ck

    topics = rq.topics()
    have = [ck.norm(str(s.get("title", ""))) for s in view.get("sections") or []]
    out = []
    for title in rq.rubrics()[rubric_id].get("outline") or []:
        t = ck.norm(title)
        mine = [spec for spec in topics.values() if ck._title_matches(t, spec)]
        covered = t in have or any(ck._title_matches(h, spec) for h in have for spec in mine)
        if not covered:
            out.append(title)
    return out


# ------------------------------------------------------------------ callbacks
def register_callbacks(
    app: Any,
    payload: Any,
    inherited_id: Any,
    editor_view: Callable[[str | None, dict[str, Any]], dict[str, Any]],
    dump: Callable[[dict[str, Any]], str],
    digest: Callable[[str | None], str],
) -> None:
    from app.components import exhibit_view as exv
    from app.components.plan_view import load as load_json

    # the draft reaches the server only while the Quality tab is on screen
    app.clientside_callback(
        """
        function(tab, payload, inherited, run) {
            if (tab !== 'quality') { return window.dash_clientside.no_update; }
            return {p: payload || '', i: inherited || '', r: run || ''};
        }
        """,
        Output("rq-req", "data"),
        Input("rep-tabs", "active_tab"),
        Input(payload, "value"),
        State(inherited_id, "children"),
        State("research-run", "value"),
    )

    @app.callback(
        Output("rq-result", "children"),
        Output("rq-self", "options"),
        Output("rq-self", "value"),
        Output("rq-exclude", "options"),
        Output("rq-exclude", "value"),
        Output("rq-rubric", "value"),
        Output("rq-na", "children"),
        Output("rq-source", "children"),
        Input("rq-req", "data"),
        prevent_initial_call=True,
    )
    def _score(req):  # type: ignore[no-untyped-def]
        if not req:
            return (no_update,) * 8
        inherited = load_json(req.get("i"))
        view = editor_view(req.get("p"), inherited)
        run_id = req.get("r") or None
        if not req.get("p"):
            empty = html.Small("Start a draft for this stage to score the report.", className="erw-muted")
            return empty, [], [], [], [], rq.default_id(inherited), None, ""
        data = exv.report_data(inherited, view, run_id) if inherited else None
        ticker = str(((inherited.get(StageId.BRIEF.key) or {}).get("company") or {}).get("ticker") or "")
        q = rq.evaluate(
            view, inherited, data=data, prior_reports=prior_reports(ticker, run_id), run_id=run_id
        )
        s = rq.chosen(view, inherited)
        return (
            scorecard(q),
            self_options(q),
            [c.id for c in q.judgment if c.ticked],
            exclude_options(q),
            [x for x in s["excluded"] if x in {c.id for c in q.criteria()}],
            q.rubric_id,
            na_list(q),
            q.source,
        )

    @app.callback(
        Output(payload, "value", allow_duplicate=True),
        Output("rep-origin", "data", allow_duplicate=True),
        Input("rq-rubric", "value"),
        Input("rq-self", "value"),
        Input("rq-exclude", "value"),
        Input("rq-add-sections", "n_clicks"),
        State(payload, "value"),
        State(inherited_id, "children"),
        State("rq-self", "options"),
        State("rq-exclude", "options"),
        prevent_initial_call=True,
    )
    def _settings(rubric, ticked, excluded, _add, payload_text, inherited_text, self_opts, ex_opts):  # type: ignore[no-untyped-def]
        if not payload_text:
            return no_update, no_update
        inherited = load_json(inherited_text)
        view = editor_view(payload_text, inherited)
        now = rq.chosen(view, inherited)
        rid = rubric if rubric in rq.rubrics() else now["rubric"]
        if ctx.triggered_id == "rq-add-sections":
            if not ctx.triggered or not ctx.triggered[0].get("value"):
                return no_update, no_update
            titles = missing_sections(view, rid)
            if not titles:
                return no_update, no_update
            for t in titles:
                view, _ = rd.add_section(view, t)
            # sections changed: the editor must redraw its section boxes (origin None)
            return dump(rd.with_doc(view)), None
        # only what is on screen can be changed here: ticks and set-asides that are not offered (another
        # rubric's, or a criterion that does not apply right now) are kept as they are
        on_self = {o["value"] for o in self_opts or []}
        on_ex = {o["value"] for o in ex_opts or []}
        new = {
            "rubric": rid,
            "self": sorted({*(x for x in now["self"] if x not in on_self), *(ticked or [])}),
            "excluded": sorted({*(x for x in now["excluded"] if x not in on_ex), *(excluded or [])}),
        }
        if ctx.triggered_id == "rq-rubric":
            new["self"], new["excluded"] = sorted(now["self"]), sorted(now["excluded"])
        same = new == {
            "rubric": now["rubric"],
            "self": sorted(now["self"]),
            "excluded": sorted(now["excluded"]),
        }
        if same:
            return no_update, no_update
        text = dump(rq.with_settings(view, new["rubric"], new["self"], new["excluded"]))
        if json.loads(text) == json.loads(payload_text or "{}"):
            return no_update, no_update
        return text, digest(text)  # the editor's own inputs stay as they are
