"""Stage 6 report rendered in the app instead of raw JSON."""

from __future__ import annotations

import json

from app.components.report_view import report_view
from app.pages import stage6_view
from erw.domain.models import StageId
from tests.fixtures_payloads import VALID


def text(component) -> str:
    return json.dumps(component.to_plotly_json(), default=str)


def test_renders_report_text_stats_and_claim_types():
    view = dict(VALID[StageId.VIEW])
    view.update(
        report_doc="# ACME: buy\n\nBody text.",
        rating_or_conviction="Buy",
        price_target=123.0,
        claims=[
            {"text": "Revenue was $1B", "claim_type": "reported_fact", "object_refs": ["https://x.test/10k"]}
        ],
        risks=["Competition"],
    )
    out = text(report_view(view))
    assert "# ACME: buy" in out and "Buy" in out and "$123.00" in out
    assert "erw-claim-reported_fact" in out and "https://x.test/10k" in out and "Competition" in out


def test_empty_and_bad_payloads_show_a_hint():
    assert "No report yet" in text(report_view({}))
    assert stage6_view.parse("{oops") == {}
    assert stage6_view.parse('{"report_doc": "x"}') == {"report_doc": "x"}


def test_claim_without_evidence_is_called_out():
    out = text(report_view({"report_doc": "x", "claims": [{"text": "t", "claim_type": "guidance"}]}))
    assert "No evidence linked" in out
