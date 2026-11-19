from __future__ import annotations

from datetime import UTC, datetime

import pytest

from erw.db.tables import FeedbackLogRow
from erw.domain.models import new_id
from erw.services.site_lab import SiteLabService


@pytest.fixture
def lab(session_factory):
    return SiteLabService(session_factory, analyst="tester")


@pytest.fixture
def log_decision(session_factory):
    """Insert a feedback_log row the way erw.services.approvals would."""

    def _log(
        decision, agent_id="extractor", stage=3, at="2026-11-01T10:00:00", reason_code=None, minutes=None
    ):
        row = FeedbackLogRow(
            feedback_id=new_id("fb"),
            run_id="run_1",
            output_id="out_1",
            proposal_id=new_id("pr"),
            stage=stage,
            agent_id=agent_id,
            decision=decision,
            reason_code=reason_code,
            minutes_spent=minutes,
            note="",
            decided_at=datetime.fromisoformat(at).replace(tzinfo=UTC),
        )
        with session_factory.begin() as s:
            s.add(row)
        return row.feedback_id

    return _log
