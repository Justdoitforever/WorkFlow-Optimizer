"""Stage header info pills: "Inputs" and "Approval rule" as small bubbles that show their details in a
popover only when clicked (click again or click elsewhere to close). Used by every stage header.
"""

from __future__ import annotations

from typing import Any

import dash_bootstrap_components as dbc
from dash import html

from erw.domain.models import StageId
from erw.domain.stages.base import StageSpec

PILLS = (
    ("inputs", "Inputs", "bi-box-arrow-in-right", "fields_in", "What this stage works from"),
    ("rule", "Approval rule", "bi-shield-check", "approval_rule", "What must be true to approve this stage"),
)


def pill_id(stage: StageId | int, key: str) -> str:
    return f"stage{int(stage)}-info-{key}"


def info_pills(spec: StageSpec) -> html.Div:
    """Two clickable pills with a popover each, for the stage header."""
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
    return html.Div(children, className="erw-info-pills")
