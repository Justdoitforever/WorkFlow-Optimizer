"""The Stage 6 draft's KPI trends, near-term outlook and scenario checks (gap 1's Stage 4 schedules), and
the two exhibits built from them. Three shapes of company: a software company whose ARR drives the revenue
build (like ADBE), a retailer with no KPI and no reported quarters (like COST), a bank whose quarterly
revenue is a different measure from its annual revenue (like JPM); plus a company with no guidance and
broker figures that cannot be read. No network: EDGAR is off and the brokers' figures are passed in."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from erw.domain.models import ClaimType, StageId
from erw.domain.stages.stage6_templates import template_for
from erw.exhibits import catalog
from erw.exhibits import outlook as ol
from erw.exhibits.data import gather
from erw.services import report_draft as rdft
from tests.unit.exhibits.test_exhibits import bank, industrial

FACT = ClaimType.REPORTED_FACT.value
ASSUMPTION = ClaimType.ANALYST_ASSUMPTION.value
CONSENSUS = ClaimType.CONSENSUS.value
GUIDANCE = ClaimType.GUIDANCE.value
PERIODS = ["FY2026E", "FY2027E", "FY2028E"]


# ------------------------------------------------------------------ fixtures
def _arr_tree() -> dict[str, Any]:
    """A company-wide ARR build over two segments, started from the latest reported quarter."""
    return {
        "key": "grp",
        "target": "group:grp",
        "label": "All segments",
        "pattern": "arr",
        "active": True,
        "members": ["co.segments.segment.revenues.acme.amember", "co.segments.segment.revenues.acme.bmember"],
        "base_label": "FY2025",
        "base_revenue": 1464.1,
        "formula": "avg(arr) * realization",
        "nodes": [
            {
                "key": "net_new_arr",
                "label": "Net new ARR",
                "unit": "usd_m",
                "role": "input",
                "values": {"base": dict.fromkeys(PERIODS, 100.0)},
            },
            {
                "key": "arr",
                "label": "Ending ARR",
                "unit": "usd_m",
                "role": "derived",
                "formula": "prev(arr) + net_new_arr",
                "street_metric": "kpi.arr",
            },
            {
                "key": "realization",
                "label": "Revenue / average ARR",
                "unit": "pct",
                "role": "input",
                "values": {"base": dict.fromkeys(PERIODS, 0.95)},
            },
        ],
        "anchor": {"period": "FY2026E", "levels": {"arr": 1700.0}, "revenue": {"base": 1610.0}},
    }


KPIS = [
    {
        "line": "doc.segments.rpo",
        "label": "RPO",
        "kind": "other",
        "values": {},
        "quarters": {"Q2 FY2026": 2100.0, "Q3 FY2026": 2150.0},
        "used": "Not an operating driver the builds use (units, subscribers, ARR, ...): shown for reference",
    },
    {
        "line": "doc.segments.arr",
        "label": "Total ending ARR",
        "kind": "arr",
        "values": {},
        "quarters": {"Q2 FY2026": 1600.0, "Q3 FY2026": 1650.0},
        "used": "Drives the revenue build 'All segments' (ARR roll-forward)",
    },
    {
        "line": "doc.segments.arr_growth",
        "label": "ARR growth",
        "kind": "ratio",
        "values": {},
        "quarters": {"Q3 FY2026": 0.12},
        "used": "A rate about a measure, not the measure itself: shown for reference",
    },
]


def _quarter_rows(guidance: bool = True) -> list[dict[str, Any]]:
    g = {"mid": 410.0, "low": 400.0, "high": 420.0, "source": "company press release"} if guidance else None
    return [
        {"quarter": "Q4 FY2026", "revenue": 410.0, "method": "FY2026E less year to date", "guidance": g},
        {"quarter": "Q1 FY2027", "revenue": 420.0, "method": "FY2027E x 23.7%", "guidance": None},
        {"quarter": "Q2 FY2027", "revenue": 440.0, "method": "FY2027E x 24.8%", "guidance": None},
        {"quarter": "Q3 FY2027", "revenue": 450.0, "method": "FY2027E x 25.4%", "guidance": None},
    ]


def software(guidance: bool = True) -> dict[str, Any]:
    """Like ADBE: ARR drives the build, RPO is context, the year to date sets FY2026E."""
    inh: dict[str, Any] = industrial()
    fc = inh[StageId.FORECAST.key]
    fc["schedules"] = {
        "base": {"periods": PERIODS},
        "driver_trees": {"grp": _arr_tree()},
        "kpis": copy.deepcopy(KPIS),
        "current_year": {
            "fy": "FY2026",
            "period": "FY2026E",
            "line": "revenue",
            "quarters": {"Q1 FY2026": 390.0, "Q2 FY2026": 400.0, "Q3 FY2026": 410.0},
            "prior": {"Q1 FY2025": 350.0, "Q2 FY2025": 360.0, "Q3 FY2025": 370.0, "Q4 FY2025": 384.1},
            "sources": {"Q1 FY2026": "10-Q filed 2026-03-25; https://www.sec.gov/Archives/edgar/data/1/q1/"},
            "apply": True,
        },
        "quarters": {
            "base": {
                "rows": _quarter_rows(guidance),
                "seasonality": "FY2025 quarterly mix",
                "last_reported": "Q3 FY2026",
            }
        },
        "scenario_checks": [],
    }
    return inh


def broker_lines() -> list[dict[str, Any]]:
    """The brokers' quarterly figures as research_docs.forecast_lines gives them."""
    src = [
        {"broker": "Broker A", "doc_id": "doc_a", "page": 3, "report_date": "2026-10-12"},
        {"broker": "Broker B", "doc_id": "doc_b", "page": 2, "report_date": "2026-09-11"},
    ]
    return [
        {
            "metric": "revenue",
            "basis": "",
            "brokers": {"Broker A": {"Q4 FY2026": 405.0}, "Broker B": {"Q4 FY2026": 415.0}},
            "sources": src,
        },
        {
            "metric": "eps",
            "basis": "non_gaap",
            "brokers": {"Broker A": {"Q4 FY2026": 0.80}, "Broker B": {"Q4 FY2026": 0.84}},
            "sources": src,
        },
        {"metric": "eps", "basis": "gaap", "brokers": {"Broker B": {"Q4 FY2026": 0.55}}, "sources": src[1:]},
        {"metric": "eps", "basis": "", "brokers": {"Broker A": {"Q4 FY2026": 0.60}}, "sources": src[:1]},
        {
            "metric": "kpi.arr",
            "basis": "",
            "brokers": {"Broker A": {"Q4 FY2026": 1720.0}, "Broker B": {"Q4 FY2026": 1680.0}},
            "sources": src,
        },
    ]


def retailer() -> dict[str, Any]:
    """Like COST: segment growth builds, no KPI in Stage 3 and no reported quarter of the current year."""
    inh: dict[str, Any] = industrial()
    inh[StageId.FORECAST.key]["schedules"] = {
        "base": {"periods": PERIODS},
        "driver_trees": {
            "a": {
                "key": "a",
                "target": "seg:a",
                "label": "United States",
                "pattern": "growth",
                "active": True,
            },
            "b": {"key": "b", "target": "seg:b", "label": "Canada", "pattern": "growth", "active": True},
        },
        "scenario_checks": [],
    }
    return inh


def lender() -> dict[str, Any]:
    """Like JPM: quarterly revenue is net of interest expense, annual revenue is not (not reconciled)."""
    inh: dict[str, Any] = bank()
    inh[StageId.BRIEF.key]["framing"] = "sell_side"
    inh[StageId.BUSINESS.key] = {"industry_pack_id": "banks"}
    rev = [6200.0, 6500.0, 6800.0, 7100.0]
    inh[StageId.FORECAST.key] = {
        "statements": {
            "base": {
                "periods": ["FY2025A", *PERIODS],
                "income_statement": {"revenue": rev, "net_income": [1600.0, 1700.0, 1800.0, 1900.0]},
            }
        },
        "schedules": {
            "base": {"periods": PERIODS},
            "current_year": {
                "fy": "FY2026",
                "period": "FY2026E",
                "quarters": {"Q1 FY2026": 1300.0, "Q2 FY2026": 1400.0, "Q3 FY2026": 1350.0},
                "prior": {"Q1 FY2025": 1200.0, "Q2 FY2025": 1250.0, "Q3 FY2025": 1220.0},
                "apply": False,
                "reason": "the quarters are reported as us-gaap:RevenuesNetOfInterestExpense and the years "
                "as us-gaap:Revenues.",
            },
            "quarters": {
                "base": {
                    "rows": [
                        {"quarter": "Q4 FY2026", "revenue": 2450.0, "method": "FY less YTD", "guidance": None}
                    ],
                    "seasonality": "even split (no full year of quarters reported)",
                    "last_reported": "Q3 FY2026",
                }
            },
            "scenario_checks": [],
        },
    }
    return inh


def _draft(inh: dict[str, Any], context: dict[str, Any] | None = None, layout: str = "") -> rdft.Draft:
    src = rdft.load(None, inh, {}, context=context or {}, edgar=False)
    return rdft.draft(src, template_for(inh[StageId.BRIEF.key].get("framing"), layout))


def _section(d: rdft.Draft, topic: str) -> rdft.DraftSection:
    return next(s for s in d.sections if s.topic == topic)


def _claims(s: rdft.DraftSection, word: str) -> list[dict[str, Any]]:
    return [c for c in s.claims if word in c["text"]]


def _sourced(d: rdft.Draft) -> None:
    for s in d.sections:
        for c in s.claims:
            assert c["text"] in s.body
            if c["claim_type"] != ClaimType.ANALYST_JUDGMENT.value:
                assert c["evidence_ids"] or c["object_refs"], c["text"]


# ------------------------------------------------------------------ software company (ARR)
def test_arr_drives_the_build_and_other_kpis_are_context_only():
    d = _draft(software(), {"quarter_lines": broker_lines()})
    _sourced(d)
    biz = _section(d, "business")
    assert "Total ending ARR was $1,650m in Q3 FY26, from $1,600m in Q2 FY26 (+3.1%)" in biz.body
    hist = _claims(biz, "Total ending ARR was")[0]
    assert hist["claim_type"] == FACT
    fc = _claims(biz, "It drives our build")[0]
    assert fc["claim_type"] == ASSUMPTION
    assert "$1,700m at the end of FY26E and $1,800m at the end of FY27E" in fc["text"]
    st = _claims(biz, "The brokers expect")[0]
    assert st["claim_type"] == CONSENSUS and "doc_a" in st["evidence_ids"]
    assert "$1,700m at the end of Q4 FY26" in st["text"] and "in line with" in st["text"]
    ctx = _claims(biz, "which our forecast does not use")[0]
    assert "RPO 2,150 (Q3 FY26)" in ctx["text"]  # no unit stated anywhere: no $ guessed
    assert "Total ending ARR" not in ctx["text"]


def test_near_term_outlook_year_to_date_guidance_and_street():
    d = _draft(software(), {"quarter_lines": broker_lines()})
    est = _section(d, "estimates")
    ytd = _claims(est, "to date")[0]
    assert ytd["claim_type"] == FACT and "$1,200m" in ytd["text"] and "+11.1%" in ytd["text"]
    assert any("sec.gov" in e for e in ytd["evidence_ids"])
    # FY2026E revenue 1,610 less the 1,200 reported leaves 410 for Q4, against 384.1 a year earlier
    rest = _claims(est, "implies")[0]
    assert (
        rest["claim_type"] == ASSUMPTION and "$410m for Q4 FY26" in rest["text"] and "+6.7%" in rest["text"]
    )
    g = _claims(est, "Company guidance of $400m to $420m for Q4 FY26")[0]
    assert g["claim_type"] == GUIDANCE and "$1,600m to $1,620m" in g["text"] and "within" in g["text"]
    assert "| Q4 FY26E | 410 | 400 to 420 | 0.0% | 410 (2) | 0.0% |" in est.body
    # EPS by basis: never pooled; a figure with no stated basis is labelled so
    head = next(line for line in est.body.splitlines() if line.startswith("| Quarter"))
    assert "Street EPS, GAAP ($)" in head and "Street EPS, non-GAAP ($)" in head
    assert "Street EPS, basis not stated ($)" in head
    assert "| 0.55 (1) | 0.82 (2) | 0.60 (1) |" in est.body
    eps = _claims(est, "EPS is")
    assert {c["claim_type"] for c in eps} == {CONSENSUS}
    assert any("on a non-GAAP basis" in c["text"] for c in eps)
    assert any("with no GAAP or non-GAAP basis stated" in c["text"] for c in eps)
    street = _claims(est, "the brokers at $410m")[0]
    assert street["claim_type"] == CONSENSUS and "as of 2026-10-12" in street["text"]


def test_kpi_and_quarterly_exhibits_for_the_software_company():
    data = gather(software(), {}, quarter_lines=broker_lines())
    keys = {c.key for c, _ in catalog.available(data)}
    assert {"kpi_drivers", "quarterly_estimates"} <= keys
    k = catalog.build("kpi_drivers", data)
    assert not k.missing and list(k.fig.data[0].x) == ["Q2 FY26", "Q3 FY26", "FY26E", "FY27E", "FY28E"]
    assert list(k.fig.data[0].y) == [1600.0, 1650.0, 1700.0, 1800.0, 1900.0]
    q = catalog.build("quarterly_estimates", data)
    assert not q.missing and q.table[1][:2] == ["Q4 FY26E", "410"]
    assert "in line with" in q.takeaway


# ------------------------------------------------------------------ retailer: no KPI, no quarters
def test_retailer_without_kpis_or_quarters_says_so_and_proposes_nothing():
    d = _draft(retailer())
    _sourced(d)
    biz = _section(d, "business")
    built = _claims(biz, "Our revenue forecast is built from")[0]
    assert "United States and Canada (growth rates)" in built["text"]
    assert "_No company KPI was approved in Stage 3, so no KPI trend is drafted._" in biz.body  # a note
    est = _section(d, "estimates")
    assert "no reported quarter of the current fiscal year" in est.body
    assert "Stage 4 has no quarterly estimates" in est.body
    assert not [c for c in est.claims if "to date" in c["text"] or "Q4 FY26" in c["text"]]
    keys = {c.key for c, _ in catalog.available(gather(retailer(), {}))}
    assert not {"kpi_drivers", "quarterly_estimates"} & keys


def test_forecast_approved_before_the_kpi_inventory_asks_for_a_rerun():
    inh = industrial()
    inh[StageId.FORECAST.key]["schedules"] = {"base": {"periods": PERIODS}}
    biz = _section(_draft(inh), "business")
    assert "re-run the Stage 4 agent" in biz.body and not _claims(biz, "KPI")


# ------------------------------------------------------------------ bank: year to date of another measure
def test_bank_year_to_date_of_another_measure_is_not_turned_into_a_quarter():
    d = _draft(lender())
    _sourced(d)
    est = _section(d, "estimates")
    ytd = _claims(est, "to date")[0]
    assert "$4,050m" in ytd["text"] and "+10.4%" in ytd["text"]  # like for like: quarters vs quarters
    assert "RevenuesNetOfInterestExpense" in est.body  # the reason is given
    assert not _claims(est, "implies") and "2,450" not in est.body  # FY less YTD of another measure
    assert "not drafted for the same reason" in est.body
    assert "No company KPI was approved" in _section(d, "business").body  # no ARR for a bank
    keys = {c.key for c, _ in catalog.available(gather(lender(), {}))}
    assert "quarterly_estimates" not in keys


# ------------------------------------------------------------------ guidance given as growth
@pytest.mark.parametrize(
    "low, high, label, said",
    [
        (0.90, 0.90, "Total Revenue YoY (%)", "is below it"),
        (-0.90, -0.80, "Total Revenue YoY (%)", "is above it"),
        (-0.90, 0.90, "Total Revenue YoY (%)", "is in line with it"),
        (0.90, 0.90, "Adjusted revenue growth", ""),  # another measure: not compared
    ],
)
def test_growth_guidance_is_compared_with_the_growth_our_estimate_implies(low, high, label, said):
    inh = software(guidance=False)
    row = {"metric": "revenue_growth", "label": label, "period": "Q4 FY2026", "unit": "pct"}
    inh[StageId.FORECAST.key]["guidance_track"] = [{**row, "low": low, "high": high, "value": high}]
    est = _section(_draft(inh), "estimates")
    got = _claims(est, "The company guides Q4 FY26 revenue growth of")
    assert bool(got) == bool(said)
    if said:
        assert said in got[0]["text"] and got[0]["claim_type"] == GUIDANCE
    assert ("not compared with guidance" in est.body) == (not said)


# ------------------------------------------------------------------ no guidance; unreadable brokers
def test_no_guidance_is_said_and_nothing_is_compared_with_it():
    d = _draft(software(guidance=False))
    est = _section(d, "estimates")
    assert "No company guidance for Q4 FY26 revenue as an amount was accepted in Stage 4" in est.body
    assert not [c for c in est.claims if c["claim_type"] == GUIDANCE and "Q4 FY26" in c["text"]]
    head = next(line for line in est.body.splitlines() if line.startswith("| Quarter"))
    assert "Guidance" not in head and "Street" not in head
    assert "No uploaded broker report gives revenue by quarter" in est.body


def test_unreadable_broker_figures_are_reported_never_guessed():
    d = _draft(software(), {"quarter_lines_error": "OSError: disk unreadable"})
    est = _section(d, "estimates")
    assert "could not be read (OSError: disk unreadable)" in est.body
    assert not [c for c in est.claims if c["claim_type"] == CONSENSUS and "Q4 FY26" in c["text"]]
    assert not _claims(_section(d, "business"), "The brokers expect")
    q = catalog.build("quarterly_estimates", gather(software(), {}, quarter_lines_error="OSError: x"))
    assert "could not be read (OSError: x)" in q.note


def test_quarterly_eps_is_grouped_by_basis():
    out = ol.street_q(broker_lines(), "eps", "Q4 FY2026")
    assert [(q.basis, round(q.median, 4), q.n) for q in out] == [
        ("gaap", 0.55, 1),
        ("non_gaap", 0.82, 2),
        ("", 0.6, 1),
    ]
    rev = ol.street_q(broker_lines(), "revenue", "Q4 FY2026")
    assert len(rev) == 1 and rev[0].median == 410.0 and rev[0].docs == ["doc_a p.3", "doc_b p.2"]
    assert ol.street_q(broker_lines(), "revenue", "Q1 FY2027") == []


# ------------------------------------------------------------------ scenario checks
def test_a_scenario_warning_is_stated_in_the_risks():
    inh = software()
    inh[StageId.FORECAST.key]["schedules"]["scenario_checks"] = [
        {
            "case": "upside",
            "line": "revenue",
            "periods": ["FY2027E"],
            "message": "Upside revenue is below base",
        }
    ]
    risks = _section(_draft(inh), "risks")
    warn = _claims(risks, "upside case has revenue below the base case in FY27E")[0]
    assert warn["claim_type"] == ASSUMPTION
    clean = _section(_draft(software()), "risks")
    assert "Model check" not in clean.body


def test_a_collapsed_revenue_spread_is_stated_as_such_not_as_crossed_cases():
    inh = software()
    inh[StageId.FORECAST.key]["schedules"]["scenario_checks"] = [
        {
            "case": "both",
            "kind": "spread",
            "line": "revenue",
            "periods": ["FY2027E"],
            "spread": 0.006,
            "expected": 0.012,
            "message": "Revenue spread collapsed",
        }
    ]
    risks = _section(_draft(inh), "risks")
    warn = _claims(risks, "differ by only 0.6% of base revenue in FY27E")[0]
    assert warn["claim_type"] == ASSUMPTION and "below the base case" not in risks.body
