"""The Stage 2 public-data agent: series readings as external factors, company records as internal
factors, only what applies to the industry, and nothing when a source fails. No network."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from erw.agents.base import EXTRA_AGENTS
from erw.agents.stage2_data import DataAgent
from erw.domain.models import ClaimType, StageId
from erw.domain.stages.stage2_business import BusinessView
from erw.ingest.sec import CompanyMatch, SecError
from erw.ingest.sources import KEYS, Http, SourceError

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "free_data"
TODAY = date(2026, 12, 26)


def fixture(name: str) -> bytes:
    return (FIX / name).read_bytes()


def weekly_csv(series_id: str) -> bytes:
    rows = ["observation_date," + series_id]
    d = TODAY - timedelta(days=7 * 150 + 1)
    for i in range(150):
        d += timedelta(days=7)
        rows.append(f"{d.isoformat()},{2.0 + 0.005 * i:.3f}")
    return "\n".join(rows).encode()


class Web:
    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes, self.calls = routes, []

    def __call__(self, url: str, headers: dict[str, str], data: bytes | None) -> bytes:
        self.calls.append(url + (data.decode() if data else ""))
        for part, answer in self.routes.items():
            if part in self.calls[-1]:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise SourceError("HTTP 404")


class Edgar:
    """A SEC client stub: one company, its SIC code and its XBRL revenue."""

    def __init__(self, sic: str, name: str = "Test Co", revenue: float | None = None, fail: bool = False):
        self.sic, self.name, self.revenue, self.fail = sic, name, revenue, fail

    def resolve(self, query: str) -> CompanyMatch:
        if self.fail:
            raise SecError("SEC returned HTTP 403 for the company search")
        return CompanyMatch(cik="0000000001", name=self.name, ticker=query)

    def submissions(self, cik: str) -> dict[str, Any]:
        return {"sic": self.sic, "name": self.name, "cik": cik}

    def companyfacts(self, cik: str) -> dict[str, Any]:
        if self.revenue is None:
            raise SecError("no facts")
        row = {
            "start": "2025-01-01",
            "end": "2025-12-31",
            "val": self.revenue,
            "form": "10-K",
            "accn": "0000000001-26-000001",
            "filed": "2026-02-01",
        }
        return {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [row]}}}}}


def agent(tmp_path: Path, web: Web, edgar: Edgar) -> DataAgent:
    return DataAgent(
        client=edgar, http=Http(cache_dir=tmp_path, fetch=web, sleep=lambda s: None), today=TODAY
    )


def brief(name: str = "Test Co", ticker: str = "TST") -> dict[str, Any]:
    return {"company": {"name": name, "ticker": ticker}}


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    for var, _where, _req in KEYS.values():
        monkeypatch.setenv(var, "")


AIRLINE_WEB = {
    "id=WJFUELUSGULF": weekly_csv("WJFUELUSGULF"),
    "data.bts.gov": fixture("bts_passengers.json"),
    "CUSR0000SA0": fixture("bls_cpi.json"),
}


def test_the_agent_is_registered_and_is_off_in_test_runs():
    assert any(a.agent_id == "stage2-data" for a in EXTRA_AGENTS[StageId.BUSINESS])
    from erw.agents.stage2_data import enabled

    assert not enabled()  # tests/conftest.py: no test reaches the network through a run's agent pass


def test_an_airline_gets_its_series_as_external_factors_with_the_reading_and_the_source(tmp_path):
    notes: list[str] = []
    props = agent(tmp_path, Web(dict(AIRLINE_WEB)), Edgar("4512")).run(brief(), {}, notes)
    by = {p.proposed_value["factor"]: p for p in props}
    assert set(by) == {"Jet fuel spot price", "US airline passenger growth", "Consumer price inflation"}
    jet = by["Jet fuel spot price"]
    assert jet.target_path == "external_factors[]" and jet.claim_type == ClaimType.REPORTED_FACT
    v = jet.proposed_value
    assert v["sensitivity"].startswith("$2.75 per gallon (week of ") and v["direction"] == "-"
    assert v["series"]["series_id"] == "WJFUELUSGULF" and v["series"]["provider"] == "fred"
    assert v["series"]["value"] == pytest.approx(2.745) and v["series"]["change_1y"] > 0
    assert v["series"]["url"] == "https://fred.stlouisfed.org/series/WJFUELUSGULF"
    src = v["sources"][0]
    assert src["source_type"] == "public_data" and src["url"] == v["series"]["url"]
    assert src["ref"] == "fred:WJFUELUSGULF" and src["published"] == v["series"]["date"]
    assert jet.evidence and jet.evidence[0].page == v["series"]["url"]
    assert "Reference point for Stage 4: fuel cost per gallon" in jet.rationale
    BusinessView.model_validate({"external_factors": [p.proposed_value for p in props]})
    # what could not be read is named with its source, and nothing is proposed for it
    note = next(n for n in notes if "not read (nothing proposed for these)" in n)
    assert "Airfare inflation: not read (BLS series CUSR0000SETG01: HTTP 404" in note
    assert "Real GDP growth: not read (BEA needs a free API key (ERW_BEA_API_KEY" in note
    # nothing of another industry was asked for
    asked = " ".join(web_call for web_call in jet.evidence[0].ref.split())
    assert "TOTLL" not in asked


def test_only_the_industrys_sources_are_called(tmp_path):
    web = Web(dict(AIRLINE_WEB))
    agent(tmp_path, web, Edgar("4512")).run(brief(), {}, [])
    calls = " ".join(web.calls)
    assert "TOTLL" not in calls and "RSAFS" not in calls, "no bank or retail series for an airline"
    assert "clinicaltrials" not in calls and "api.fda.gov" not in calls and "usaspending" not in calls


def test_every_source_down_proposes_nothing_and_says_so(tmp_path):
    notes: list[str] = []
    props = agent(tmp_path, Web({"": SourceError("could not connect (TimeoutError)")}), Edgar("4512")).run(
        brief(), {}, notes
    )
    assert props == []
    note = next(n for n in notes if "not read (nothing proposed for these)" in n)
    assert note.count(": not read (") == 7 and "could not connect" in note


def test_a_factor_already_in_stage_2_is_not_proposed_again(tmp_path):
    notes: list[str] = []
    a = agent(tmp_path, Web(dict(AIRLINE_WEB)), Edgar("4512"))
    first = a.run(brief(), {}, notes)
    jet = next(p.proposed_value for p in first if p.proposed_value["factor"] == "Jet fuel spot price")
    again = a.run(brief(), {"external_factors": [jet]}, notes)
    assert "Jet fuel spot price" not in {p.proposed_value["factor"] for p in again}
    old = dict(jet, series=dict(jet["series"], date="2026-06-05"))
    notes.clear()
    a.run(brief(), {"external_factors": [old]}, notes)
    assert any("is in Stage 2 with the reading of 2026-06-05; the latest: $2.75" in n for n in notes)


def test_edgar_unreadable_and_no_pack_reads_only_the_generic_set(tmp_path):
    web = Web(dict(AIRLINE_WEB))
    notes: list[str] = []
    props = agent(tmp_path, web, Edgar("", fail=True)).run(brief(), {}, notes)
    assert [p.proposed_value["factor"] for p in props] == ["Consumer price inflation"]
    assert any("could not read the company's SIC code from SEC EDGAR (SecError" in n for n in notes)
    assert any("industry is not known yet" in n for n in notes)
    assert "WJFUELUSGULF" not in " ".join(web.calls) and "usaspending" not in " ".join(web.calls)
    # with Stage 2's pack chosen, the industry comes from there
    props2 = agent(tmp_path / "b", Web(dict(AIRLINE_WEB)), Edgar("", fail=True)).run(
        brief(), {"industry_pack_id": "airlines"}, []
    )
    assert "Jet fuel spot price" in {p.proposed_value["factor"] for p in props2}


def test_a_drug_company_gets_its_pipeline_and_approvals(tmp_path):
    web = Web(
        {
            "clinicaltrials.gov": fixture("clinicaltrials_vertex.json"),
            "api.fda.gov": fixture("openfda_vertex.json"),
        }
    )
    notes: list[str] = []
    props = agent(tmp_path, web, Edgar("2834")).run(brief("Vertex Pharmaceuticals Inc", "VRTX"), {}, notes)
    by = {p.proposed_value["factor"]: p for p in props if p.target_path == "internal_factors[]"}
    assert set(by) == {"Clinical pipeline", "Recent FDA approvals"}
    pipe = by["Clinical pipeline"].proposed_value
    assert pipe["detail"].startswith("14 active trials led by Vertex Pharmaceuticals Incorporated: ")
    assert "in Phase 3" in pipe["detail"] and "Next Phase 3 primary completions: " in pipe["detail"]
    assert pipe["sources"][0]["url"].startswith("https://clinicaltrials.gov/search?")
    assert all(s["url"].startswith("https://clinicaltrials.gov/") for s in pipe["sources"])
    fda = by["Recent FDA approvals"].proposed_value
    assert fda["detail"].startswith("2 new drug or biologic approvals since 2023-12-01")
    assert "Journavx" in fda["detail"] and "VERTEX PHARMS" in fda["detail"]
    assert "Applies to Pharma & biotech" in by["Clinical pipeline"].rationale
    BusinessView.model_validate({"internal_factors": [pipe, fda]})
    assert "usaspending" not in " ".join(web.calls), "federal contracts are not looked up for a drug company"


def test_no_matching_record_is_a_note_not_a_statement_about_the_company(tmp_path):
    empty = json.dumps({"studies": []}).encode()
    notes: list[str] = []
    props = agent(tmp_path, Web({"clinicaltrials.gov": empty}), Edgar("2834")).run(
        brief("Nosuch Bio Inc"), {}, notes
    )
    assert [p for p in props if p.target_path == "internal_factors[]"] == []
    assert any(
        "returned no active trial whose lead sponsor's name starts with 'nosuch bio'" in n for n in notes
    )
    assert any("openFDA lists no original new-drug or biologic approval" in n for n in notes)


def test_a_record_source_that_is_down_is_reported(tmp_path):
    notes: list[str] = []
    web = Web({"clinicaltrials.gov": SourceError("HTTP 503"), "api.fda.gov": SourceError("HTTP 500")})
    props = agent(tmp_path, web, Edgar("2834")).run(brief("Vertex Pharmaceuticals Inc"), {}, notes)
    assert [p for p in props if p.target_path == "internal_factors[]"] == []
    assert any("Clinical pipeline not read (HTTP 503" in n and "nothing proposed" in n for n in notes)
    assert any("FDA approvals not read (HTTP 500" in n for n in notes)


def contracts_web() -> Web:
    return Web(
        {
            "2026-09-30": fixture("usaspending_lockheed_fy2026.json"),
            "2025-09-30": fixture("usaspending_lockheed_fy2025.json"),
        }
    )


def test_a_government_contractor_gets_its_federal_contracts_sized_against_revenue(tmp_path):
    notes: list[str] = []
    a = agent(tmp_path, contracts_web(), Edgar("3760", revenue=71_000_000_000.0))
    props = a.run(brief("Lockheed Martin Corp", "LMT"), {}, notes)
    item = next(p.proposed_value for p in props if p.target_path == "internal_factors[]")
    assert item["factor"] == "Federal contract revenue" and item["category"] == "concentration"
    assert (
        item["detail"].startswith("Federal contract obligations of $") and "in fiscal 2026" in item["detail"]
    )
    assert (
        "of the latest fiscal year's revenue" in item["detail"] and "not revenue recognised" in item["detail"]
    )
    assert "Recipients counted: LOCKHEED MARTIN" in item["detail"]
    assert item["sources"][0]["url"] == "https://www.usaspending.gov/search"


def test_immaterial_federal_contracts_are_left_out_with_the_reason(tmp_path):
    notes: list[str] = []
    a = agent(tmp_path, contracts_web(), Edgar("3760", revenue=9e13))
    props = a.run(brief("Lockheed Martin Corp", "LMT"), {}, notes)
    assert [p for p in props if p.target_path == "internal_factors[]"] == []
    assert any("of revenue, under 2%: not a material customer, left out" in n for n in notes)
