"""A retailer's store figures and retail template in the exhibits and the draft report: every figure is the
model's or a filing's, and nothing appears for what is not disclosed or for another kind of company."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from erw.domain.models import StageId
from erw.domain.stages.stage6_templates import template_for
from erw.exhibits import catalog
from erw.exhibits import retail as rx
from erw.exhibits.data import gather
from erw.services import report_draft as rdft
from erw.services import report_numbers as rn
from tests.unit.engine.retail_fixture import COMPS, facts, model, store_data

KEYS = {"retail_comp", "retail_stores", "retail_sqft", "retail_margin_bridge"}


def _inh(mode: str = "stores", other: bool = True) -> dict[str, Any]:
    return {
        StageId.BRIEF.key: {
            "company": {"name": "Acme Stores, Inc.", "ticker": "ACME"},
            "as_of_date": "2026-12-09",
            "framing": "sell_side",
        },
        StageId.BUSINESS.key: {"industry_pack_id": "retail"},
        StageId.HISTORY.key: {"facts": facts(other), "store_data": store_data(mode, other)},
        StageId.FORECAST.key: model(mode, other),
        StageId.VALUATION.key: {},
    }


@pytest.fixture(scope="module")
def acme() -> dict[str, Any]:
    return _inh()


def _applies(d: Any) -> set[str]:
    out = set()
    for k in KEYS:
        c = catalog.get(k)
        assert c is not None
        if c.applies(d):
            out.add(k)
    return out


def test_every_retail_exhibit_is_drawn_with_its_source(acme: dict[str, Any]) -> None:
    d = gather(acme)
    assert _applies(d) == KEYS
    for k in KEYS:
        b = catalog.build(k, d)
        assert b.takeaway and b.source.startswith("Source: "), k
    assert "Comparable sales rose 3.0% in" in catalog.build("retail_comp", d).takeaway
    assert "124 stores" in catalog.build("retail_stores", d).takeaway


def test_the_margin_bridge_adds_up(acme: dict[str, Any]) -> None:
    b = rx.margin_bridge(gather(acme))
    assert b["start"] + sum(v for _, v in b["steps"]) == pytest.approx(b["end"], abs=1e-9)
    assert [s for s, _ in b["steps"]] == [
        "Merchandise margin",
        "Other income mix",
        "Cost ratio",
        "Fixed-cost leverage",
    ]


def test_a_retailer_on_the_general_model_keeps_its_reported_exhibits(acme: dict[str, Any]) -> None:
    inh = {**acme, StageId.FORECAST.key: {}}
    d = gather(inh)
    assert _applies(d) == KEYS - {"retail_margin_bridge"}
    x, y, n = rx.series(d, "comp")
    assert n == len(x) and y == COMPS[-n:]


def test_nothing_is_drawn_for_what_is_not_disclosed_or_another_company(acme: dict[str, Any]) -> None:
    d = gather(_inh("comp", other=False))
    assert _applies(d) == {"retail_comp", "retail_margin_bridge"}
    none = {**acme, StageId.FORECAST.key: {}, StageId.HISTORY.key: {"facts": facts()}}
    assert _applies(gather(none)) == set()


def _draft(inh: dict[str, Any]) -> rdft.Draft:
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    return rdft.draft(src, template_for("sell_side", "cfa_research_challenge"))


def test_the_draft_reads_comparable_sales_stores_and_the_lease_basis(acme: dict[str, Any]) -> None:
    d = _draft(acme)
    text = " ".join(s.body for s in d.sections)
    for phrase in ("Comparable sales rose 3.0%", "124 stores", "We model comparable sales growth of"):
        assert phrase in text, phrase
    assert "traffic" not in text.lower()  # not disclosed
    refs = rn.references(acme)
    assert refs.series["comp"][""][2026] == pytest.approx(0.03)
    bad = [f for s in d.sections for f in rn.scan(s.body, refs) if f.status == rn.MISMATCH and f.strict]
    assert not bad, bad


def test_a_53rd_week_is_explained_where_growth_is_quoted_in_every_layout(acme: dict[str, Any]) -> None:
    """The short sell-side layout has no operating-metrics section, so the note cannot live there."""
    fc = copy.deepcopy(acme[StageId.FORECAST.key])
    block = fc["statements"]["base"]["retail"]
    inh = {**acme, StageId.FORECAST.key: fc}

    def estimates() -> str:
        src = rdft.load(None, inh, {}, context={}, edgar=False)
        d = rdft.draft(src, template_for("sell_side", "general"))
        return next(s.body for s in d.sections if "| Revenue growth |" in s.body)

    block["weeks"] = [52] * len(block["weeks"])
    assert "53 weeks" not in estimates()
    block["weeks"][2] = 53
    assert "has 53 weeks: on 52 weeks against 52, net sales grow" in estimates()
    refs = rn.references(inh)
    found = [f for f in rn.scan(estimates(), refs) if "52 weeks" in f.sentence]
    assert found and not [f for f in found if f.status == rn.MISMATCH]
    wrong = rn.scan("On 52 weeks against 52, net sales grow 29.9% in FY2027.", refs)
    assert [f.status for f in wrong] == [rn.UNVERIFIED]  # a measure of this kind is flagged, not failed
    row = next(x for x in estimates().splitlines() if x.startswith("| Comparable sales growth"))
    assert " - " not in row  # the years before the base year are disclosed too


def test_the_lease_basis_stands_beside_the_multiples(acme: dict[str, Any]) -> None:
    from erw.services.report_draft import retail as rt
    from erw.services.report_draft.writer import Writer

    for payload, shown in ((acme, True), ({**acme, StageId.FORECAST.key: {}}, False)):
        w = Writer()
        rt.lease_note(gather(payload), w)
        w.end()
        assert ("Lease basis" in " ".join(w.blocks)) is shown


def test_sales_per_square_foot_is_one_figure_in_the_chart_and_the_table(acme: dict[str, Any]) -> None:
    from erw.services.report_draft import retail as rt

    d = gather(acme)
    x, y, _n, how = rx.productivity(d)
    table = rt.reported(d, "sales_per_sqft")
    assert how.startswith("net sales") and x
    assert y == pytest.approx([table[k] for k in x])
    block = d.statement("base")["retail"]
    assert y[-1] == pytest.approx(block["sales_per_sqft"][0], abs=0.1)
    # without the template other income cannot be taken out, and the chart says what it divides
    assert rx.productivity(gather({**acme, StageId.FORECAST.key: {}}))[3].startswith("total revenue")
