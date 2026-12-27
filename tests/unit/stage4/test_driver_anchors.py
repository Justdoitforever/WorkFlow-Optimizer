"""Stage 4 reference points for the drivers: approved Stage 2 series and industry benchmarks, only as
proposals, and nothing when SEC EDGAR cannot be read. No network."""

from __future__ import annotations

from typing import Any

import pytest

from app.pages.stage4_forecast import anchors_view
from erw.agents.base import EXTRA_AGENTS, AgentContext
from erw.agents.stage4_anchors import AnchorAgent, benchmark_anchor, series_anchor
from erw.domain.models import ClaimType, StageId, StageInput
from erw.domain.stages.stage4_forecast import ForecastView
from erw.ingest.industry_benchmarks import Benchmark, IndustryBenchmarks
from erw.ingest.sec import CompanyMatch, SecError

JET = {
    "factor": "Jet fuel spot price",
    "sensitivity": "$2.31 per gallon on 2026-12-18, up 6.0% on a year earlier",
    "direction": "negative",
    "series": {
        "key": "jet_fuel_price",
        "label": "Jet fuel spot price",
        "provider": "eia",
        "series_id": "EER_EPJK_PF4_RGC_DPG",
        "value": 2.31,
        "change_1y": 0.06,
        "date": "2026-12-18",
        "url": "https://www.eia.gov/dnav/pet/hist/EER_EPJK_PF4_RGC_DPGD.htm",
        "source": "U.S. Energy Information Administration",
        "anchor": "Fuel cost per gallon",
    },
}
CPI = {  # a series with no driver named: context in Stage 2, not an anchor
    "factor": "Consumer price inflation",
    "sensitivity": "+2.9% on a year earlier",
    "series": {"key": "cpi_inflation", "provider": "bls", "series_id": "CUUR0000SA0", "anchor": ""},
}
TYPED = {"factor": "Pilot contract talks", "sensitivity": "wage step-ups in 2027"}  # the analyst's own


def bench(key: str = "operating_margin", label: str = "Operating margin") -> Benchmark:
    url = "https://data.sec.gov/api/xbrl/frames/us-gaap/OperatingIncomeLoss/USD/CY2025.json"
    return Benchmark(
        key, label, 12, -0.02, 0.01, 0.032, 0.08, 0.11, 2025, "SIC 4512", ("OperatingIncomeLoss",), (url,)
    )


def benchmarks(**kw: Any) -> IndustryBenchmarks:
    out = IndustryBenchmarks(sic="4512", module_id="airlines", module="Airlines", year=2025, scope="SIC 4512")
    out.metrics = {"operating_margin": bench()}
    for k, v in kw.items():
        setattr(out, k, v)
    return out


class Edgar:
    def __init__(self, fail: bool = False) -> None:
        self.fail, self.cache_dir = fail, None

    def resolve(self, query: str) -> CompanyMatch:
        if self.fail:
            raise SecError("SEC returned HTTP 403 for the company search")
        return CompanyMatch(cik="0000027904", name="Delta Air Lines", ticker=query)

    def submissions(self, cik: str) -> dict[str, Any]:
        return {"sic": "4512"}


def ctx(
    factors: list[dict[str, Any]], payload: dict[str, Any] | None = None, ticker: str = "DAL"
) -> AgentContext:
    inherited = {"business": {"external_factors": factors}, "brief": {"company": {"ticker": ticker}}}
    return AgentContext(
        run_id="r",
        stage=StageId.FORECAST,
        input=StageInput(inherited=inherited),
        current_payload=payload or {},
    )


def agent(b: IndustryBenchmarks | None = None, fail: bool = False) -> AnchorAgent:
    return AnchorAgent(client=Edgar(fail), benchmarks=lambda sic, client: b or benchmarks())


def test_registered_for_stage_4() -> None:
    assert any(isinstance(a, AnchorAgent) for a in EXTRA_AGENTS[StageId.FORECAST])
    assert ForecastView().driver_anchors == []


def test_approved_series_with_a_driver_becomes_an_anchor_and_others_do_not() -> None:
    props = agent().propose(ctx([JET, CPI, TYPED]))
    by_key = {p.proposed_value["key"]: p for p in props}
    assert set(by_key) == {"series:jet_fuel_price", "benchmark:operating_margin"}
    p = by_key["series:jet_fuel_price"]
    assert p.target_path == "driver_anchors[]" and p.claim_type is ClaimType.REPORTED_FACT
    v = p.proposed_value
    assert (v["driver"], v["value"], v["as_of"]) == ("Fuel cost per gallon", 2.31, "2026-12-18")
    assert v["reading"] == JET["sensitivity"]  # the reading the analyst approved, not read again
    assert "eia:EER_EPJK_PF4_RGC_DPG" in v["source"] and v["url"].startswith("https://www.eia.gov/")
    assert p.evidence[0].page == v["url"] and "changes no number" in p.rationale


def test_benchmark_anchor_carries_the_range_the_cohort_and_the_frame() -> None:
    v = benchmark_anchor(bench())
    assert v["name"] == "Industry operating margin" and v["value"] == 0.032
    assert "Median 3.2%" in v["reading"] and "middle half 1.0% to 8.0%" in v["reading"]
    assert "12 filers, SIC 4512, 2025" in v["reading"]
    assert v["url"].endswith("/OperatingIncomeLoss/USD/CY2025.json") and "OperatingIncomeLoss" in v["source"]


def test_an_abbreviation_keeps_its_capitals() -> None:
    assert benchmark_anchor(bench("rd", "R&D as % of revenue"))["name"] == "Industry R&D as % of revenue"


def test_series_anchor_needs_a_series_and_a_driver() -> None:
    assert series_anchor(TYPED) is None and series_anchor(CPI) is None
    assert series_anchor(JET)["kind"] == "series"  # type: ignore[index]


def test_sec_unreadable_proposes_no_benchmark_and_says_so() -> None:
    c = ctx([JET])
    props = agent(fail=True).propose(c)
    assert [p.proposed_value["key"] for p in props] == ["series:jet_fuel_price"]
    assert any("could not read" in n and "403" in n and "no benchmark anchors" in n for n in c.notes)


def test_frames_unreadable_proposes_no_benchmark_and_says_so() -> None:
    down = benchmarks(metrics={}, problems=["Could not read revenue for SIC 4512 from SEC EDGAR: HTTP 503"])
    c = ctx([])
    assert agent(down).propose(c) == []
    assert any("not read" in n and "503" in n for n in c.notes)


def test_too_few_filers_is_left_out_with_the_reason() -> None:
    thin = benchmarks(
        unavailable=[
            {"key": "gross_margin", "label": "Gross margin", "reason": "Only 0 filer(s) in SIC 4512 ..."}
        ]
    )
    c = ctx([])
    assert [p.proposed_value["key"] for p in agent(thin).propose(c)] == ["benchmark:operating_margin"]
    assert any("left out" in n and "Gross margin" in n for n in c.notes)


def test_accepted_anchor_is_not_proposed_again() -> None:
    have = {"driver_anchors": [{"key": "series:jet_fuel_price"}, {"key": "benchmark:operating_margin"}]}
    assert agent().propose(ctx([JET], have)) == []


def test_no_company_and_switch_off_read_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert agent().propose(ctx([], ticker="")) == []

    class Boom:
        def resolve(self, query: str) -> None:
            raise AssertionError("SEC must not be read when public data is off")

    monkeypatch.setenv("ERW_PUBLIC_DATA", "0")
    props = AnchorAgent(client=Boom()).propose(ctx([JET]))
    assert [p.proposed_value["key"] for p in props] == ["series:jet_fuel_price"]  # carried from Stage 2


def test_page_shows_accepted_anchors_with_their_sources() -> None:
    assert anchors_view({}) == []
    block = anchors_view({"driver_anchors": [series_anchor(JET), benchmark_anchor(bench())]})
    text = str(block[0])
    assert "Jet fuel spot price" in text and "Industry operating margin" in text
    assert "https://www.eia.gov/" in text and "frames/us-gaap/OperatingIncomeLoss" in text
