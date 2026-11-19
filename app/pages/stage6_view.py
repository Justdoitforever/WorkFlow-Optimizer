"""Stage 6 work area: the research report rendered in the app (blueprint 2.2 F).

Shows the Stage 6 output as a formatted report (summary, report text, catalysts, risks, claims with
their types and evidence) instead of raw JSON. The JSON stays under "Advanced" in the center card and
is still what the review gate saves; this view refreshes whenever it changes.
"""

from __future__ import annotations

import json
from typing import Any

from dash import Input, Output, html

from app.components.report_view import report_view
from app.components.stage_panel import pid
from erw.domain.models import StageId

STAGE = StageId.VIEW
PREVIEW = "view-preview"


def parse(payload_text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(payload_text) if payload_text and payload_text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def work_area() -> html.Div:
    return html.Div(
        [
            html.Small(
                "The report as it will be archived in Coverage. Edit it under "
                "“Advanced: stage output as JSON” below, then Save draft.",
                className="erw-hint d-block mb-3",
            ),
            html.Div(id=PREVIEW),
        ]
    )


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    @app.callback(Output(PREVIEW, "children"), Input(pid("payload", STAGE), "value"))
    def _preview(payload_text):  # type: ignore[no-untyped-def]
        return report_view(parse(payload_text), "Start a draft for this stage to write the report.")
