from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DatabaseError

from erw.domain.site_lab import SEED_BACKLOG, SEED_METHODOLOGY


def test_backlog_add_update_and_order(lab):
    low = lab.add_backlog_item("Low thing", priority="P3")
    bug = lab.add_backlog_item("Urgent bug", kind="bug", priority="P1", stage=3, github_issue="#7")
    lab.update_backlog_item(low, status="in_progress")
    rows = lab.list_backlog()
    assert [r["id"] for r in rows] == [low, bug]  # in progress first, then open by priority
    assert rows[1]["github_issue"] == "#7"
    assert [r["id"] for r in lab.list_backlog(status="open")] == [bug]


@pytest.mark.parametrize(
    "kwargs", [{"title": " "}, {"title": "x", "kind": "epic"}, {"title": "x", "priority": "P9"}]
)
def test_backlog_validation(lab, kwargs):
    with pytest.raises(ValueError):
        lab.add_backlog_item(**kwargs)


def test_backlog_update_rejects_unknown_field_and_bad_status(lab):
    item = lab.add_backlog_item("x")
    with pytest.raises(ValueError):
        lab.update_backlog_item(item, created_at="2020")
    with pytest.raises(ValueError):
        lab.update_backlog_item(item, status="maybe")


def test_feedback_reads_log_and_annotations_overlay(lab, log_decision, session_factory):
    log_decision("accepted")
    tagged = log_decision("edited", reason_code="wrong_number", minutes=3)
    untagged = log_decision("rejected", at="2026-11-02T10:00:00")
    assert len(lab.list_feedback()) == 3
    overrides = lab.list_feedback(overrides_only=True)
    assert [r["id"] for r in overrides] == [untagged, tagged]  # newest first

    lab.annotate_feedback(untagged, reason_code="missing_source", minutes_spent=7)
    row = lab.list_feedback(overrides_only=True)[0]
    assert row["reason_code"] == "missing_source" and row["minutes_spent"] == 7
    # the log's own reason code is kept when it has one
    lab.annotate_feedback(tagged, reason_code="other")
    assert lab.list_feedback(overrides_only=True)[1]["reason_code"] == "wrong_number"
    # feedback_log itself was not touched (it is append-only)
    with session_factory() as s:
        assert (
            s.execute(
                text("SELECT reason_code FROM feedback_log WHERE feedback_id = :i"), {"i": untagged}
            ).scalar()
            is None
        )


def test_annotation_validation(lab, log_decision):
    fid = log_decision("rejected")
    with pytest.raises(ValueError):
        lab.annotate_feedback(fid, reason_code="vibes")
    with pytest.raises(ValueError):
        lab.annotate_feedback(fid, minutes_spent=-1)
    with pytest.raises(ValueError):
        lab.annotate_feedback("fb_missing", reason_code="other")


def test_methodology_versions_are_append_only(lab, session_factory):
    assert lab.save_methodology("WACC", "WACC build", "v1 body") == 1
    assert lab.save_methodology("wacc", "WACC build", "v1 body") == 1  # unchanged: no new version
    assert lab.save_methodology("wacc", "WACC build", "v2 body", "use marginal tax rate") == 2
    latest = lab.list_methodology()
    assert len(latest) == 1 and latest[0]["version"] == 2 and latest[0]["body"] == "v2 body"
    history = lab.methodology_history("wacc")
    assert [h["version"] for h in history] == [2, 1] and history[1]["body"] == "v1 body"
    assert history[0]["created_by"] == "tester"
    with pytest.raises(DatabaseError, match="append-only"), session_factory.begin() as s:
        s.execute(text("UPDATE site_lab_methodology_note SET body = 'x'"))


def test_eval_requires_known_metric(lab):
    with pytest.raises(ValueError):
        lab.record_eval("a", "vibes", 1.0)
    with pytest.raises(ValueError):
        lab.record_eval(" ", "citation_precision", 1.0)


def test_seed_is_idempotent(lab):
    assert lab.seed_if_empty()
    assert not lab.seed_if_empty()
    assert len(lab.list_methodology()) == len(SEED_METHODOLOGY)
    assert len(lab.list_backlog()) == len(SEED_BACKLOG)
