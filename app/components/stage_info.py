"""Stage header pills, on every stage.

* "Inputs": a small bubble that shows what the stage works from in a popover when clicked (click again
  or click elsewhere to close).
* The approval checklist's summary ("3 of 5 done", "Ready to approve", "Approved"): a click opens the
  checklist in the next-step bar. Its text is copied from that bar in the browser
  (app/assets/approval.js), so the two always agree and the header needs no callback of its own.
"""

from __future__ import annotations

from typing import Any

import dash_bootstrap_components as dbc
from dash import html

from erw.domain.models import StageId
from erw.domain.stages.base import StageSpec

PILLS = (("inputs", "Inputs", "bi-box-arrow-in-right", "fields_in", "What this stage works from"),)
CHECK_PILL = "Approval checklist"


def pill_id(stage: StageId | int, key: str) -> str:
    return f"stage{int(stage)}-info-{key}"


def info_pills(spec: StageSpec) -> html.Div:
    """The stage header's pills: Inputs (popover) and the approval checklist's summary."""
    children: list[Any] = []
    for key, label, icon, attr, title in PILLS:
        target = pill_id(spec.id, key)
        children += [
            html.Button(
                [
                    html.I(className=f"bi {icon}"),
                    label,
                    html.I(className="bi bi-chevron-down erw-info-caret"),
                ],
                id=target,
                n_clicks=0,
                type="button",
                className="erw-info-pill",
                title=f"Show the {label.lower()}",
            ),
            dbc.Popover(
                [dbc.PopoverHeader(title), dbc.PopoverBody(str(getattr(spec, attr, "") or "-"))],
                target=target,
                trigger="legacy",  # opens on click, closes on the next click anywhere
                placement="bottom-start",
                className="erw-info-popover",
            ),
        ]
    children.append(
        html.Button(
            [
                html.I(className="bi bi-list-check"),
                html.Span(CHECK_PILL, className="erw-apv-pill-text"),
                html.I(className="bi bi-chevron-down erw-info-caret"),
            ],
            id=pill_id(spec.id, "checklist"),
            type="button",
            className="erw-info-pill erw-apv-pill",
            title="What this stage needs before it can be approved, and what is done",
            **{"data-erw-fix": "checklist"},
        )
    )
    return html.Div(children, className="erw-info-pills")
