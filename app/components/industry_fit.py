"""Stage 2: the industry pack, the industry modules matched to each segment, and the fit check.

Shows the Stage 2 payload's ``industry_pack_id`` and ``industry_fit`` (:mod:`erw.services.industry_fit`):
a row per segment with its module, share of segment revenue and the evidence, how many of each module's
usual measures the company reports, and the flags. Until they are accepted, the agents' suggestions for
both are shown here with Accept and Reject (dress rehearsal 2: they were only in the collapsed agent
panel, so the pack that decides KPIs, drivers and peers went unseen). Nothing is computed here.
"""

from __future__ import annotations

from typing import Any

import dash_bootstrap_components as dbc
from dash import html

from erw.ingest import industry_library as lib

# Accept / Reject use the Stage 2 work area's decision buttons (app/pages/stage2_business.py, ``_act``)
DECIDE = "s2-decide"


def _decide_buttons(proposal_id: str) -> html.Div:
    return html.Div(
        [
            dbc.Button(
                [html.I(className="bi bi-check-lg"), "Accept"],
                size="sm",
                color="success",
                id={"type": DECIDE, "proposal": proposal_id, "d": "accepted"},
                n_clicks=0,
            ),
            dbc.Button(
                [html.I(className="bi bi-x-lg"), "Reject"],
                size="sm",
                color="outline-danger",
                id={"type": DECIDE, "proposal": proposal_id, "d": "rejected"},
                n_clicks=0,
            ),
        ],
        className="erw-s2-acts",
    )


def _pending(proposals: list[dict[str, Any]] | None, path: str) -> list[dict[str, Any]]:
    return [
        p
        for p in proposals or []
        if isinstance(p, dict) and p.get("target_path") == path and p.get("decision") in (None, "")
    ]


def pack_rows(payload: dict[str, Any], proposals: list[dict[str, Any]] | None = None) -> list[Any]:
    """The pack in use and any suggested pack waiting for a decision, each with why."""
    names = lib.labels()
    rows: list[Any] = []
    current = str(payload.get("industry_pack_id") or "")
    if current:
        rows.append(
            html.Div(
                [
                    html.Span("Industry pack", className="erw-label"),
                    html.Span(names.get(current, current), className="erw-s2-name"),
                    html.Span("In use", className="erw-s2-badge"),
                ],
                className="erw-s2-head",
            )
        )
    for p in _pending(proposals, "industry_pack_id"):
        value = str(p.get("proposed_value") or "")
        rows.append(
            html.Div(
                [
                    html.Div(
                        [
                            html.Span(
                                "Industry pack" if not current else "Switch pack to", className="erw-label"
                            ),
                            html.Span(names.get(value, value), className="erw-s2-name"),
                            html.Span("Suggested", className="erw-s2-badge erw-s2-pending"),
                            html.Span(className="erw-spacer"),
                            _decide_buttons(str(p.get("proposal_id") or "")),
                        ],
                        className="erw-s2-head",
                    ),
                    html.Small(
                        str(p.get("rationale") or "")
                        + " The pack decides which KPIs, drivers and starter peers are proposed.",
                        className="erw-hint d-block",
                    ),
                ],
                className="erw-s2-item erw-s2-item-pending",
            )
        )
    return rows


def _share(v: Any) -> str:
    return f"{v:.0%}" if isinstance(v, (int, float)) else "n/a"


def fit_card(payload: dict[str, Any] | None, proposals: list[dict[str, Any]] | None = None) -> list[Any]:
    """The card as a list, to splice into the page: the pack and the fit, accepted or waiting for a
    decision (``proposals``: the draft's proposals as dicts). Empty when there is neither."""
    payload = payload or {}
    packs = pack_rows(payload, proposals)
    data = payload.get("industry_fit") or {}
    waiting = None
    if not data.get("modules"):
        waiting = next(iter(_pending(proposals, "industry_fit")), None)
        data = (waiting or {}).get("proposed_value") or {}
    rows = data.get("modules") or []
    if not rows:
        if not packs:
            return []
        title = html.Div([html.I(className="bi bi-diagram-3"), "Industry"], className="erw-card-title")
        return [html.Div([title, *packs], className="erw-s2-section")]
    head = html.Thead(
        html.Tr([html.Th("Segment"), html.Th("Module"), html.Th("Share of revenue"), html.Th("Why")])
    )
    body = []
    for r in rows:
        by_hand = " (set by you)" if r.get("chosen_by") == "analyst" else ""
        runner = f" Also close: {r['runner_up']}." if r.get("runner_up") else ""
        body.append(
            html.Tr(
                [
                    html.Td(r.get("segment") or "The company as a whole"),
                    html.Td(
                        (r.get("module") or "No module fits") + by_hand,
                        className="" if r.get("module_id") else "erw-muted",
                    ),
                    html.Td(_share(r.get("revenue_share"))),
                    html.Td("; ".join(r.get("why") or []) + "." + runner, className="erw-hint"),
                ]
            )
        )
    coverage = [
        html.Li(
            f"{c.get('module', mid)}: the company reports {c.get('reported', 0)} of its "
            f"{c.get('known', 0)} usual measures."
        )
        for mid, c in (data.get("coverage") or {}).items()
        if c.get("known") and data.get("measures_known")
    ]
    if not data.get("measures_known"):
        coverage = [
            html.Li(
                "The measures the company reports are not known yet (they come from Stage 3, its filings "
                "and its calls), so how well each module fits is not checked. Run the agent again later."
            )
        ]
    flags = [html.Li(f.get("text", "")) for f in data.get("flags") or []]
    source = {
        "filing": "Segments from the company's filings (Stage 3).",
        "10-K text": "Segments from the 10-K's wording; run the agent again after Stage 3 for "
        "revenue shares.",
        "none": "No segments found yet: the company is matched as a whole.",
    }.get(str(data.get("segments_from") or ""), "")
    children: list[Any] = [
        html.Div(
            [html.I(className="bi bi-diagram-3"), "Industry fit by segment"],
            className="erw-card-title",
        ),
        *packs,
    ]
    if waiting is not None:
        children.append(
            html.Div(
                [
                    html.Span("Fit by segment", className="erw-label"),
                    html.Span("Suggested", className="erw-s2-badge erw-s2-pending"),
                    html.Span(className="erw-spacer"),
                    _decide_buttons(str(waiting.get("proposal_id") or "")),
                ],
                className="erw-s2-head mt-2",
            )
        )
    children += [
        html.Div(source, className="erw-hint"),
        html.Table([head, html.Tbody(body)], className="table table-sm erw-table mt-2"),
    ]
    if coverage:
        children.append(html.Ul(coverage, className="erw-list"))
    if flags:
        children += [html.Div("Check", className="erw-label"), html.Ul(flags, className="erw-list")]
    return [html.Div(children, className="erw-s2-section")]
