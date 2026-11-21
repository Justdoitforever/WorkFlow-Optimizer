"""Stage 2: the industry modules matched to each segment, and the fit check (read-only card).

Shows the accepted ``industry_fit`` of the Stage 2 payload (:mod:`erw.services.industry_fit`): a row per
segment with its module, share of segment revenue and the evidence, how many of each module's usual
measures the company reports, and the flags. Nothing is computed here; the agent proposes the fit and
the analyst accepts it in the agent panel.
"""

from __future__ import annotations

from typing import Any

from dash import html


def _share(v: Any) -> str:
    return f"{v:.0%}" if isinstance(v, (int, float)) else "n/a"


def fit_card(payload: dict[str, Any] | None) -> list[Any]:
    """The card as a list (empty when no fit has been accepted yet), to splice into the page."""
    data = (payload or {}).get("industry_fit") or {}
    rows = data.get("modules") or []
    if not rows:
        return []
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
        html.Div(source, className="erw-hint"),
        html.Table([head, html.Tbody(body)], className="table table-sm erw-table mt-2"),
    ]
    if coverage:
        children.append(html.Ul(coverage, className="erw-list"))
    if flags:
        children += [html.Div("Check", className="erw-label"), html.Ul(flags, className="erw-list")]
    return [html.Div(children, className="erw-s2-section")]
