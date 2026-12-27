"""Reasonableness justifications in the Stage 6 report: support sentences in the draft and the
"Key assumptions and how they compare" exhibit. No network."""

from __future__ import annotations

from typing import Any

from erw.domain.models import ClaimType, StageId
from erw.domain.stages.stage6_templates import template_for
from erw.engine import sanity as eng
from erw.exhibits import catalog
from erw.services import report_draft as rdft
from erw.services import sanity
from tests.unit.exhibits.test_exhibits import industrial

WHY = "the two new plants are already contracted"


def _justified() -> dict[str, Any]:
    """The fixture company with its one flag (net margin above its own history) justified in Stage 4."""
    inh = industrial()
    flag = sanity.for_report(rdft.load(None, inh, {}, context={}, edgar=False).data).flag(
        "history.net_margin"
    )
    assert flag is not None and flag.stage == 4
    inh[StageId.FORECAST.key] = eng.with_note(
        inh[StageId.FORECAST.key], flag.id, WHY, flag=flag, at="2026-12-26T10:00:00"
    )
    return inh


def _draft(inh: dict[str, Any]) -> rdft.Draft:
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    return rdft.draft(src, template_for(inh[StageId.BRIEF.key].get("framing"), ""), exhibit_marks=True)


def _section(d: rdft.Draft, topic: str) -> Any:
    return next(s for s in d.sections if s.topic == topic)


def test_a_justified_flag_becomes_an_assumption_sentence_with_its_benchmark():
    d = _draft(_justified())
    est = _section(d, "estimates")
    assert "**Assumptions outside their benchmarks.**" in est.body
    claim = next(c for c in est.claims if WHY in c["text"])
    assert claim["text"].startswith("We assume net margin of 16.0% in FY2026E, above the company's own range")
    assert claim["claim_type"] == ClaimType.ANALYST_ASSUMPTION.value
    assert "[[chart:key_assumptions]]" in claim["text"]
    assert any(ref.startswith("stage4:") for ref in claim["object_refs"])
    assert WHY not in _section(d, "valuation").body  # a forecast flag is not valuation support


def test_an_open_flag_puts_no_sentence_in_the_report():
    d = _draft(industrial())
    assert all("Assumptions outside their benchmarks" not in s.body for s in d.sections)


def test_exhibit_lists_each_assumption_with_its_yardsticks_and_the_reason():
    data = rdft.load(None, _justified(), {}, context={}, edgar=False).data
    assert catalog.get("key_assumptions").applies(data)
    built = catalog.build("key_assumptions", data, {})
    head, rows = built.table[0], {r[0]: r for r in built.table[1:]}
    assert head[0] == "Assumption" and head[-4:-1] == ["Own history", "Industry / peers", "Street"]
    net = rows["Net margin"]
    assert "16.0%" in net and net[-4] == "15.0% to 15.0%" and net[-1] == f"above own history: {WHY}"
    assert rows["Operating margin"][-1] == ""  # inside its ranges: nothing to explain
    assert (
        net[-3] == "n/a" and "Not compared (n/a)" in built.note
    )  # no peers in the fixture: said, not guessed
    assert "1 of the 1 outside one carry the analyst's reason" in built.takeaway


def test_exhibit_says_no_reason_given_for_an_open_flag():
    data = rdft.load(None, industrial(), {}, context={}, edgar=False).data
    rows = {r[0]: r for r in catalog.build("key_assumptions", data, {}).table[1:]}
    assert rows["Net margin"][-1] == "above own history: no reason given"


def test_a_review_that_cannot_run_leaves_the_support_out_and_says_so(monkeypatch):
    def broken(data: Any) -> Any:
        raise OSError("peer files unreadable")

    monkeypatch.setattr(sanity, "for_report", broken)
    inh = _justified_without_review(monkeypatch)
    d = _draft(inh)
    assert all(WHY not in s.body for s in d.sections)
    data = rdft.load(None, inh, {}, context={}, edgar=False).data
    built = catalog.build("key_assumptions", data, {})
    assert (
        built.table is None
        and "could not be run" in built.missing
        and "peer files unreadable" in built.missing
    )


def _justified_without_review(monkeypatch: Any) -> dict[str, Any]:
    inh = industrial()
    inh[StageId.FORECAST.key] = {
        **inh[StageId.FORECAST.key],
        eng.NOTES_KEY: {"history.net_margin": {"note": WHY, "at": "2026-12-26T10:00:00"}},
    }
    return inh
