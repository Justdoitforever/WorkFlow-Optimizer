# ruff: noqa: E501
"""Ranking the drivers of value on evidence: broker coverage, revisions, thesis mentions, revenue share
and value sensitivity in the Stage 4/5 model; the analyst confirms."""

from __future__ import annotations

from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage4_forecast import ForecastAgent
from erw.domain.models import StageId, StageInput
from erw.engine import driver_rank as dr
from erw.engine.forecast import recalc
from erw.services import driver_rank as svc
from erw.services import research_docs as docs
from erw.services.approvals import set_path

YEARS = (2022, 2023, 2024, 2025)


def flow(item: str, values: dict[int, float], **extra: Any) -> list[dict[str, Any]]:
    return [
        {
            "line_item": item,
            "period": f"FY {y}-01-01..{y}-12-31",
            "value": v,
            "unit": "USD",
            "scale": 1_000_000,
            "status": "approved",
            "source": "test",
            **extra,
        }
        for y, v in values.items()
    ]


def stock(item: str, values: dict[int, float]) -> list[dict[str, Any]]:
    return [
        {
            "line_item": item,
            "period": f"at {y}-12-31",
            "value": v,
            "unit": "USD",
            "scale": 1_000_000,
            "status": "approved",
            "source": "test",
        }
        for y, v in values.items()
    ]


def seg(member: str, label: str, values: dict[int, float]) -> list[dict[str, Any]]:
    head = "co.segments.segment.revenues"
    return flow(
        f"{head}.acme.{member}", values, statement="segments", line_label=label, parent=head, style="item"
    )


def facts() -> list[dict[str, Any]]:
    big = {y: 700.0 + 60 * i for i, y in enumerate(YEARS)}
    small = {y: 300.0 + 10 * i for i, y in enumerate(YEARS)}
    rev = {y: big[y] + small[y] for y in YEARS}
    out = flow("revenue", rev)
    out += flow("gross_profit", {y: v * 0.6 for y, v in rev.items()})
    out += flow("operating_income", {y: v * 0.25 for y, v in rev.items()})
    out += flow("net_income", {y: v * 0.18 for y, v in rev.items()})
    out += flow("diluted_shares", {y: 100.0 for y in YEARS}, unit="shares", scale=1_000_000)
    out += stock("cash", {y: 200.0 for y in YEARS})
    out += stock("equity", {y: 1500.0 for y in YEARS})
    out += stock("debt", {y: 100.0 for y in YEARS})
    out += seg("cloud", "Cloud Services", big)
    out += seg("devices", "Devices", small)
    return out


def stage4() -> dict[str, Any]:
    inp = StageInput(inherited={"history": {"facts": facts()}, "business": {}})
    ctx = AgentContext(run_id="", stage=StageId.FORECAST, input=inp)
    payload: dict[str, Any] = {}
    for p in ForecastAgent().propose(ctx):
        payload = set_path(payload, p.target_path, p.proposed_value)
    return recalc(payload)


NOTE_A = "\n".join(
    [
        "Alpha Securities Equity Research",
        "Acme Corp (ACME)  12 September 2026",
        "Rating: Overweight. We raise our PT to $40 from $36.",
        "Key risks include slower Cloud Services growth and pricing pressure on gross margin.",
        "",
        "Estimate changes ($m)        FY26E     FY26E     FY27E     FY27E",
        "                              Old       New       Old       New",
        "Cloud Services                 900       950       990     1,060",
        "Devices                        330       330       340       340",
        "Revenue                      1,230     1,280     1,330     1,400",
        "Gross margin (%)              60.0      60.5      60.0      60.8",
        "EPS                           2.40      2.55      2.70      2.90",
        "Source: Alpha Securities",
    ]
)
NOTE_B = "\n".join(
    [
        "Beta Capital Markets Research",
        "Acme Corp (ACME)  14 September 2026",
        "Rating: Neutral. PT $35.",
        "We believe Cloud Services is the key debate for the stock.",
        "",
        "Forecasts ($m)        FY25A     FY26E     FY27E",
        "Cloud Services          880       940     1,020",
        "Devices                 330       335       345",
        "Revenue               1,210     1,275     1,365",
        "EPS                    2.30      2.50      2.80",
        "Source: Beta Capital Markets",
    ]
)


@pytest.fixture()
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    for name, note in (("alpha.txt", NOTE_A), ("beta.txt", NOTE_B)):
        docs.add_document("r", name, note.encode(), company="Acme Corp", ticker="ACME")
    return "r"


def test_candidate_keys():
    assert dr.candidate_key("revenue") == "revenue_growth"
    assert dr.candidate_key("seg.cloud_service_growth") == "seg.cloud_service"
    assert dr.candidate_key("operating_income") == "operating_margin"
    assert dr.candidate_key("eps") == "" and dr.candidate_key("net_income") == ""  # outcomes
    assert dr.candidate_key("multiple.pe") == ""


def test_ranking_on_evidence(run):
    payload = stage4()
    res = svc.rank(run, payload)
    by = {c["key"]: c for c in res["candidates"]}
    assert res["brokers"] == 2
    cloud = by["seg.cloud_service"]
    # coverage, revisions, mentions, share and sensitivity, each with its evidence
    assert len(cloud["evidence"]["brokers"]) == 2
    assert cloud["evidence"]["revisions"]["n"] == 2 and cloud["evidence"]["revisions"]["up"] == 2
    assert any("Cloud Services" in m["text"] and m["page"] for m in cloud["evidence"]["mentions"])
    assert cloud["evidence"]["share"] == pytest.approx(880 / 1210, abs=0.01)
    assert cloud["evidence"]["sensitivity"]["delta"] > 0
    assert cloud["model_drivers"] == ["seg:co.segments.segment.revenues.acme.cloud"]
    devices = by["seg.device"]
    assert cloud["score"] > devices["score"]
    # company-wide drivers are measured on the whole model
    assert by["gross_margin"]["evidence"]["sensitivity"]["delta"] > 0
    assert by["gross_margin"]["evidence"]["revisions"]["rate"] is True
    assert (
        by["revenue_growth"]["evidence"]["sensitivity"]["delta"] > cloud["evidence"]["sensitivity"]["delta"]
    )
    # EPS is an outcome, listed apart with the reason
    assert any(e["metric"] == "eps" for e in res["excluded"])
    assert "eps" not in by
    assert res["candidates"] == sorted(res["candidates"], key=lambda c: -c["score"])
    assert all(c["reason"] for c in res["candidates"])


def test_analyst_confirms(run):
    payload = svc.store(stage4(), svc.rank(run, stage4(), measure=False))
    payload = svc.confirm(payload, ["seg.cloud_service", "gross_margin"])
    assert svc.confirmed(payload) == [
        k
        for k in (c["key"] for c in payload["schedules"]["driver_rank"]["candidates"])
        if k in ("seg.cloud_service", "gross_margin")
    ]
    again = svc.rank(run, payload, measure=False)  # re-ranking keeps the analyst's choices
    assert set(again["confirmed"]) == {"seg.cloud_service", "gross_margin"}


def test_no_documents_still_ranks_the_model(tmp_path, monkeypatch):
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    res = svc.rank("empty", stage4())
    keys = [c["key"] for c in res["candidates"]]
    assert {"revenue_growth", "gross_margin", "seg.cloud_service", "seg.device"} <= set(keys)
    assert all("no broker models it" in c["missing"] for c in res["candidates"])


def test_panel_renders_the_ranking(run):
    from app.components import driver_rank as panel

    payload = svc.confirm(svc.store(stage4(), svc.rank(run, stage4())), ["seg.cloud_service"])
    out = panel.render(payload)
    html = str(out)
    assert "Cloud Services" in html and "Alpha Securities" in html
    rows = out[0].children[1].children
    ticks = {r.children[0].children.id["key"]: r.children[0].children.value for r in rows}
    assert ticks["seg.cloud_service"] == ["ok"] and ticks["gross_margin"] == []
    assert "Not drivers (outcomes of the model): eps" in html
    assert "Not ranked yet" in str(panel.render(stage4()))


def test_no_shares_ranks_on_enterprise_value(tmp_path, monkeypatch):
    """Stage 5 not filled in (no shares, so no value per share): sensitivity is the % move in EV."""
    from erw.engine import valuation as V

    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    monkeypatch.setattr(V, "per_share", lambda ev, inp: None)
    by = {c["key"]: c for c in svc.rank("empty", stage4())["candidates"]}
    sens = by["gross_margin"]["evidence"]["sensitivity"]
    assert sens["measure"] == "enterprise_value" and sens["delta_pct"] > 0
    assert "enterprise value" in by["gross_margin"]["reason"]
    assert by["gross_margin"]["score"] > 0
