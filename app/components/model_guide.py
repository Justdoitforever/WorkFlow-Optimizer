"""The model guide panel: how this company's industry is normally modelled and valued, and what the run
already has of it (:mod:`erw.engine.model_guide`). Shown where the industry is set (Stage 2), above the
forecast (Stage 4) and with the valuation method (Stage 5, its valuation part)."""

from __future__ import annotations

from typing import Any

from dash import html


def for_run(run_id: str | None, forecast: dict[str, Any] | None = None) -> dict[str, Any]:
    """The guide for a run from its Stage 2 and Stage 3 outputs (approved, else the latest draft); {} when
    the run cannot be read."""
    if not run_id:
        return {}
    from app.services import session_factory
    from erw.engine import model_guide as mg
    from erw.services.company_context import run_payloads

    parts = run_payloads(session_factory(), run_id)
    if not parts:
        return {}
    history = parts.get("history") or {}
    facts = history.get("facts") if history else None
    return mg.resolve(parts.get("business") or {}, facts, forecast)


def _li(head: str, rest: str, muted: bool = False) -> html.Li:
    return html.Li([html.Strong(f"{head}: "), rest], className="erw-muted" if muted else None)


def _needs(guide: dict[str, Any]) -> list[Any]:
    needs = guide.get("needs") or []
    if not needs:
        return []
    known = bool(guide.get("stage3"))
    rows = []
    for n in needs:
        if not known:
            state = "Stage 3 not read yet"
        elif n.get("have"):
            state = f"in Stage 3 ({n.get('line')})"
        else:
            state = ("missing: " if n.get("required") else "not in Stage 3 (optional): ") + str(
                n.get("where")
            )
        rows.append(
            html.Li(
                [
                    html.I(
                        className="bi bi-check-circle-fill me-1"
                        if n.get("have")
                        else "bi bi-circle me-1"
                        if not n.get("required") or not known
                        else "bi bi-x-circle me-1"
                    ),
                    html.Strong(f"{n.get('label')}: "),
                    state,
                ]
            )
        )
    return [html.Div("What the build reads", className="erw-label mt-2"), html.Ul(rows, className="mb-1")]


def _valuation(guide: dict[str, Any]) -> list[Any]:
    val = guide.get("valuation") or {}
    out: list[Any] = []
    if (val.get("primary") or {}).get("label"):
        rows = [_li("Primary", f"{val['primary']['label']}. {val.get('why') or ''}")]
        if val.get("cross"):
            rows.append(_li("Cross-checks", ", ".join(c["label"] for c in val["cross"])))
        rows += [
            _li(f"Not used, {e['label']}", e.get("why") or "", muted=True) for e in val.get("excluded") or []
        ]
        rows += [
            _li(
                f"Also used by practitioners, not computed here: {r.get('label')}",
                str(r.get("why") or ""),
                True,
            )
            for r in val.get("reference") or []
        ]
        out += [html.Div("How it is valued", className="erw-label mt-2"), html.Ul(rows, className="mb-1")]
    elif val.get("why"):
        out += [html.Div("How it is valued", className="erw-label mt-2"), html.Div(val["why"])]
    if guide.get("misleading"):
        out += [
            html.Div("What misleads for this industry", className="erw-label mt-2"),
            html.Ul(
                [_li(m.get("metric", ""), m.get("why", "")) for m in guide["misleading"]], className="mb-1"
            ),
        ]
    return out


def status_line(guide: dict[str, Any]) -> str:
    """One sentence: the industry build and whether the forecast uses it."""
    if not guide.get("known"):
        return str(guide.get("how") or "")
    build = guide.get("build") or {}
    active = guide.get("active") or {}
    if guide.get("template"):
        return f"This industry has its own forecast model here ({build.get('label')})."
    if guide.get("generic") or not build.get("patterns"):
        return "No industry build exists for this industry yet: the general build is used."
    if active.get("pattern") in build.get("patterns", []):
        return f"The forecast uses the industry build: {active.get('label')}."
    if not guide.get("stage3"):
        return f"Industry build: {build.get('label')}."
    missing = guide.get("missing") or []
    if missing:
        return (
            f"The industry build ({build.get('label')}) cannot start yet: Stage 3 has no "
            + ", ".join(str(n.get("label")) for n in missing)
            + "."
            + (f" The forecast uses {active['label']} for now." if active.get("label") else "")
        )
    return f"Stage 3 has what the industry build ({build.get('label')}) needs" + (
        f"; the forecast uses {active['label']}: run the Stage 4 agent or switch the Revenue build to it."
        if active.get("label")
        else "."
    )


def panel(guide: dict[str, Any] | None, part: str = "all", open_: bool = False) -> Any:
    """The panel (None when there is no guide). ``part``: "all", or "valuation" for the Stage 5 view."""
    if not guide:
        return None
    if not guide.get("known"):
        return html.Div(
            [html.I(className="bi bi-question-circle me-1"), str(guide.get("how") or "")],
            className="erw-plan-note mb-2",
        )
    head = f"Model guide: {guide.get('label')}" + (" (no industry build yet)" if guide.get("generic") else "")
    body: list[Any] = [html.Div(guide.get("summary") or "")]
    if part == "all":
        body.append(html.Div([html.Strong("Now: "), status_line(guide)], className="mt-1"))
        build = guide.get("build") or {}
        if build.get("lines"):
            body += [
                html.Div(f"The build: {build.get('label')}", className="erw-label mt-2"),
                html.Ul([_li(x.get("line", ""), x.get("how", "")) for x in build["lines"]], className="mb-1"),
            ]
        body += _needs(guide)
        if guide.get("metrics"):
            body += [
                html.Div("What to watch", className="erw-label mt-2"),
                html.Ul(
                    [_li(m.get("label", ""), m.get("why", "")) for m in guide["metrics"]], className="mb-1"
                ),
            ]
    body += _valuation(guide)
    if guide.get("limits"):
        body += [
            html.Div("What this does not do", className="erw-label mt-2"),
            html.Ul([html.Li(x) for x in guide["limits"]], className="mb-1"),
        ]
    body.append(html.Small(f"Industry recognised from {guide.get('how')}.", className="erw-hint d-block"))
    return html.Details(
        [html.Summary([html.I(className="bi bi-compass me-1"), head]), html.Div(body, className="mt-2")],
        className="erw-plan-note mb-2",
        open=open_,
    )


__all__ = ["for_run", "panel", "status_line"]
