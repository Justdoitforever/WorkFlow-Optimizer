"""Stage 3's store figures and Stage 4's choice of the retail template (erw.agents.stage3_stores,
ForecastAgent): a failed source gives no figure and is named, and the analyst can choose either model."""

from __future__ import annotations

from typing import Any

import pytest

from erw.agents import stage3_stores
from erw.agents.base import AgentContext
from erw.agents.stage4_forecast import ForecastAgent
from erw.domain.models import StageId, StageInput, UserInput
from erw.services import store_history
from tests.unit.engine.retail_fixture import facts, store_data


def _stage3(
    monkeypatch: pytest.MonkeyPatch,
    got: dict[str, Any],
    pack: str = "retail",
    now: dict[str, Any] | None = None,
) -> tuple[list[Any], list[str]]:
    monkeypatch.setattr(store_history, "payload", lambda *a, **k: got)
    inp = StageInput(
        inherited={"brief": {"company": {"name": "Acme Stores"}}, "business": {"industry_pack_id": pack}}
    )
    ctx = AgentContext("r", StageId.HISTORY, inp, now or {})
    return stage3_stores.store_proposals("sec", ctx, None, {}), ctx.notes


def _got(**over: Any) -> dict[str, Any]:
    return store_data(
        documents=[{"form": "10-K", "filed": "2026-03-20", "url": "https://www.sec.gov/x"}], **over
    )


def test_figures_are_proposed_once_with_their_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    (p,), _ = _stage3(monkeypatch, _got())
    assert p.target_path == "store_data" and p.evidence and "comparable sales growth" in p.rationale
    again, _ = _stage3(monkeypatch, _got(), now={"store_data": p.proposed_value})
    assert again == []


def test_an_unreadable_source_proposes_nothing_and_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    problem = "the SEC filing list could not be read (HTTP 403)"
    props, notes = _stage3(monkeypatch, _got(rows=[], problems=[problem]))
    assert props == [] and len(notes) == 1 and problem in notes[0]


def test_another_industry_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _stage3(monkeypatch, _got(), pack="software_saas") == ([], [])


def _stage4(data: dict[str, Any], *typed: str) -> tuple[str, str]:
    """(the template used, the notes)."""
    inp = StageInput(
        inherited={
            StageId.BRIEF.key: {"company": {"name": "Acme Stores"}},
            StageId.BUSINESS.key: {"industry_pack_id": "retail"},
            StageId.HISTORY.key: {"facts": facts(), "store_data": data},
        },
        user_inputs=[UserInput(stage=StageId.FORECAST, kind="note", content=t) for t in typed],
    )
    ctx = AgentContext("r", StageId.FORECAST, inp, {})
    props = ForecastAgent(price_fetch=lambda *a, **k: {}, case_sources=lambda *a, **k: {}).propose(ctx)
    base = next(p.proposed_value for p in props if p.target_path == "schedules.base")
    return str(base.get("template") or ""), " ".join(ctx.notes)


def test_the_template_is_used_on_request_and_brings_its_lease_basis() -> None:
    template, notes = _stage4(store_data(use_template=None), "use the retail template")
    assert template == "retail" and "Lease basis" in notes
    template, notes = _stage4(store_data(use_template=None))
    assert template == "" and "warehouse club" in notes and "use the retail template" in notes
    assert _stage4(store_data(use_template=None), "use the retail template", "Use the general model")[0] == ""


def test_the_analyst_can_choose_the_general_model() -> None:
    assert _stage4(store_data(use_template=None), "Use the general model")[0] == ""
    assert (
        _stage4(store_data(use_template=None), "use the general model", "use the retail template")[0]
        == "retail"
    )


def test_without_store_figures_the_general_model_stays_and_the_note_names_the_source() -> None:
    template, notes = _stage4(
        {"rows": [], "problems": ["10-K filed 2026-03-20 could not be read (HTTP 503)"]}
    )
    assert template == "" and "HTTP 503" in notes and "general" in notes


@pytest.mark.parametrize(
    ("data", "trees"), [(store_data(), False), (store_data(use_template=None), True), ({}, True)]
)
def test_segment_trees_are_not_proposed_beside_the_retail_template(data: dict[str, Any], trees: bool) -> None:
    """Both agents run in one pass, before the base year is accepted."""
    from erw.agents.stage4_drivers import DriverTreeAgent

    segments = [
        {**f, "line_item": f"doc.segments.{n}", "label": n, "statement": "segments", "value": f["value"] * w}
        for f in facts()
        if f["line_item"] == "revenue"
        for n, w in (("north", 0.8), ("south", 0.2))
    ]
    inp = StageInput(
        inherited={
            StageId.BRIEF.key: {"company": {"name": "Acme Stores"}},
            StageId.BUSINESS.key: {"industry_pack_id": "retail"},
            StageId.HISTORY.key: {"facts": facts() + segments, "store_data": data},
        }
    )
    ctx = AgentContext("r", StageId.FORECAST, inp, {})
    props = DriverTreeAgent().propose(ctx)
    assert any("driver_trees" in p.target_path for p in props) is trees
    assert any("no segment revenue trees" in n for n in ctx.notes) is not trees
