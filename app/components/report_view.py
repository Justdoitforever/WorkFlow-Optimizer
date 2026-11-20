"""Rendered research report (blueprint 2.2 F, 6.2): one view used by Stage 6 and the Coverage page.

Built from a Stage 6 ``ViewOutput`` payload: summary strip (view, value, range, position), the report
text rendered from Markdown, catalysts / risks / thesis breaks / KPIs, and the claims list with each
claim's type (fact, guidance, consensus, assumption, judgment, AI draft) and its evidence. With the run's
``data`` (erw.exhibits.data.ReportData) each section is followed by its exhibits (charts and tables) and
exhibit tags in the text read "Exhibit N".
"""

from __future__ import annotations

from typing import Any

from dash import dcc, html

from app.components.plan_view import questions_block, scorecard_block
from app.components.stage_panel import CLAIM_LABEL
from erw.domain.models import ClaimType
from erw.services import report_doc as rd


def _money(v: Any) -> str:
    return f"${v:,.2f}" if isinstance(v, (int, float)) else "-"


def _stat(label: str, value: Any) -> html.Div:
    return html.Div(
        [html.Div(label, className="erw-label"), html.Div(value, className="erw-stat-value")],
        className="erw-stat",
    )


def _list(title: str, icon: str, items: list[Any]) -> html.Div | None:
    if not items:
        return None
    return html.Div(
        [
            html.Div([html.I(className=f"bi {icon}"), title], className="erw-form-title"),
            html.Ul([html.Li(i) for i in items], className="erw-report-list"),
        ],
        className="erw-report-block",
    )


def _claim(c: dict[str, Any]) -> html.Li:
    try:
        ct = ClaimType(c.get("claim_type") or ClaimType.AI_GENERATED)
    except ValueError:
        ct = ClaimType.AI_GENERATED
    refs = [*(c.get("evidence_ids") or []), *(c.get("object_refs") or [])]
    evidence = [
        html.A(r if len(r) < 60 else r[:57] + "…", href=r, target="_blank")
        if str(r).startswith("http")
        else html.Code(r)
        for r in refs
    ]
    return html.Li(
        [
            html.Span(CLAIM_LABEL.get(ct, ct.value), className=f"erw-claim erw-claim-{ct.value}"),
            html.Span(c.get("text", ""), className="erw-claim-text"),
            html.Div(
                [
                    html.Span("Evidence: ", className="erw-muted"),
                    *[x for e in evidence for x in (e, html.Span(" · "))][:-1],
                ]
                if evidence
                else html.Span("No evidence linked", className="text-danger"),
                className="erw-claim-ev",
            ),
        ]
    )


CLAIM_LEGEND = [
    (ClaimType.REPORTED_FACT, "Fact"),
    (ClaimType.GUIDANCE, "Guidance"),
    (ClaimType.CONSENSUS, "Consensus"),
    (ClaimType.ANALYST_ASSUMPTION, "Assumption"),
    (ClaimType.ANALYST_JUDGMENT, "Judgment"),
    (ClaimType.AI_GENERATED, "AI draft"),
]


def _exhibits(view: dict[str, Any], data: Any, section_id: str | None) -> list[Any]:
    if data is None:
        return []
    from app.components.exhibit_view import exhibit_block
    from erw.exhibits import report as exr

    key = exr.data_key(data)
    items = exr.orphans(view) if section_id is None else exr.in_section(view, section_id)
    return [exhibit_block(n, e, exr.built(data, e, key)) for n, e in items]


def _sections_view(view: dict[str, Any], data: Any = None) -> html.Div:
    """Report text from the editor's sections, with tagged claims highlighted by claim type, each
    followed by its exhibits."""
    from erw.exhibits import report as exr

    nums = exr.numbers(view)
    claims = [c for c in view.get("claims") or [] if isinstance(c, dict)]
    blocks: list[Any] = []
    if (view.get("report_title") or "").strip():
        blocks.append(html.H1(view["report_title"]))
    if any(c.get("section_id") for c in claims):
        blocks.append(
            html.Div(
                [html.Span(label, className=f"erw-hl erw-hl-{ct.value}") for ct, label in CLAIM_LEGEND],
                className="erw-hl-legend",
            )
        )
    for s in view.get("sections") or []:
        body = exr.resolve_refs((s.get("body") or "").strip(), nums)
        exs = _exhibits(view, data, str(s.get("id")))
        if not body and not exs:
            continue
        mine = [
            {**c, "text": exr.resolve_refs(str(c.get("text", "")), nums)}
            for c in claims
            if c.get("section_id") == s.get("id")
        ]
        blocks.append(html.H2(s.get("title", "")))
        if body:
            blocks.append(
                dcc.Markdown(rd.highlight(body, mine), dangerously_allow_html=True, link_target="_blank")
            )
        if exs:
            blocks.append(html.Div(exs, className="erw-ex-grid"))
    orphans = _exhibits(view, data, None)
    if orphans:
        blocks += [html.H2("Other exhibits"), html.Div(orphans, className="erw-ex-grid")]
    return html.Div(blocks or [html.P("No report text yet.", className="erw-muted")], className="erw-report")


def report_view(
    view: dict[str, Any] | None,
    empty_hint: str = "",
    brief: dict[str, Any] | None = None,
    valuation: dict[str, Any] | None = None,
    forecast: dict[str, Any] | None = None,
    data: Any = None,
) -> html.Div:
    """Render a Stage 6 payload. ``view`` may be partial (a draft). With the run's approved ``brief``
    (and ``valuation`` / ``forecast``) it also shows the key questions with their answers and the
    decision scorecard."""
    view = view or {}
    doc = (view.get("report_doc") or "").strip()
    if (
        not doc
        and not view.get("rating_or_conviction")
        and not view.get("claims")
        and not view.get("exhibits")
    ):
        return html.Div(
            [
                html.I(className="bi bi-journal-text"),
                html.H5("No report yet"),
                html.Div(empty_hint or "The report appears here once Stage 6 has a draft."),
            ],
            className="erw-empty",
        )
    rng = view.get("fair_value_range") or []
    stats = html.Div(
        [
            _stat("View", view.get("rating_or_conviction") or "-"),
            _stat("Price target / value", _money(view.get("price_target"))),
            _stat("Fair value range", " – ".join(_money(x) for x in rng) or "-"),
            _stat("Position", view.get("position_size") or "-"),
        ],
        className="erw-stats",
    )
    catalysts = [
        f"{c.get('event', '')}{' · ' + c['date'] if c.get('date') else ''}"
        for c in view.get("catalysts") or []
    ]
    side = [
        _list("Catalysts", "bi-calendar-event", catalysts),
        _list("Risks", "bi-exclamation-triangle", view.get("risks") or []),
        _list("Thesis breaks", "bi-sign-stop", view.get("thesis_breaks") or []),
        _list("KPIs to monitor", "bi-speedometer2", view.get("kpis_to_monitor") or []),
    ]
    claims = view.get("claims") or []
    disclaimer = view.get("disclaimer") or ""
    return html.Div(
        [
            stats,
            scorecard_block(brief or {}, valuation, forecast),
            questions_block(brief or {}, view),
            html.Div(
                [
                    html.Div(
                        _sections_view(view, data)
                        if view.get("sections")
                        else dcc.Markdown(
                            doc or "_No report text yet._", className="erw-report", link_target="_blank"
                        ),
                        className="erw-report-main",
                    ),
                    html.Div([s for s in side if s is not None], className="erw-report-side"),
                ],
                className="erw-report-grid",
            ),
            html.Div(
                [
                    html.Div(
                        [html.I(className="bi bi-patch-check"), f"Claims and evidence ({len(claims)})"],
                        className="erw-form-title",
                    ),
                    html.Ul([_claim(c) for c in claims], className="erw-claims"),
                ],
                className="erw-report-block",
            )
            if claims
            else None,
            html.Div(disclaimer, className="erw-disclaimer") if disclaimer else None,
        ],
        className="erw-report-view",
    )
