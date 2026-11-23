"""The Stage 3 gap audit (erw.engine.gap_audit) and the agent proposals it makes: filed industry measures
no line shows, income statements that don't add up, quarter-only lines, and filings that could not be
read. Synthetic filings, no network; the same rules for a software company, a bank and a retailer."""

from __future__ import annotations

import json
from typing import Any

from erw.agents.base import AgentContext
from erw.agents.stage3_history import HistoryAgent
from erw.domain.models import StageId, StageInput
from erw.engine import gap_audit as G
from erw.ingest.sec import SecClient, SecError
from erw.services.approvals import set_path

FY = ["2024-12-31", "2025-12-31"]
Q = ["2026-03-31"]


def _row(start: str | None, end: str, val: float, form: str = "10-K") -> dict[str, Any]:
    row = {"end": end, "val": val, "form": form, "accn": "0000000001-26-000001", "filed": "2026-04-20"}
    if start:
        row["start"] = start
    return row


def _stock(label: str, *vals: float, unit: str = "USD") -> dict[str, Any]:
    ends = [*FY, *Q]
    return {
        "label": label,
        "units": {
            unit: [_row(None, e, v, "10-Q" if e in Q else "10-K") for e, v in zip(ends, vals, strict=True)]
        },
    }


def _flow(label: str, *vals: float) -> dict[str, Any]:
    spans = [("2024-01-01", "2024-12-31"), ("2025-01-01", "2025-12-31")]
    return {"label": label, "units": {"USD": [_row(s, e, v) for (s, e), v in zip(spans, vals, strict=True)]}}


def companyfacts(**extra: dict[str, Any]) -> dict[str, Any]:
    return {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": _flow("Revenues", 800e6, 900e6),
                "Assets": _stock("Assets", 1_000e6, 1_100e6, 1_150e6),
                **extra,
            }
        },
    }


RPO = _stock("Revenue, Remaining Performance Obligation, Amount", 600e6, 700e6, 720e6)
RPO_PCT = _stock("Revenue, Remaining Performance Obligation, Percentage", 0.6, 0.62, 0.63, unit="pure")
DEPOSITS = _stock("Deposits", 5_000e6, 5_200e6, 5_300e6)
DEPOSITS_DOMESTIC = _stock("Deposits, Domestic", 4_000e6, 4_100e6, 4_150e6)
DEPOSIT_FLOW = _flow("Increase (Decrease) in Deposits", 100e6, 200e6)
STORES = _stock("Number of Stores", 800, 820, 830, unit="store")


def measures(cf: dict[str, Any], industry: str, rows: list[dict[str, Any]] | None = None) -> dict[str, str]:
    found = G.filed_measures(cf, rows or [], industry, FY, Q)
    return {m.family: m.concept for m in found}


# ------------------------------------------------------------------ filed measures
def test_rpo_is_found_for_any_industry_and_movements_are_not():
    cf = companyfacts(
        RevenueRemainingPerformanceObligation=RPO,
        RevenueRemainingPerformanceObligationPercentage=RPO_PCT,
        IncreaseDecreaseInDeposits=DEPOSIT_FLOW,
    )
    for industry in ("software_saas", "retail", "banks", ""):
        assert measures(cf, industry).get("kpi.rpo") == "RevenueRemainingPerformanceObligation"
    assert "fin.deposits" not in measures(cf, "banks")  # a movement in deposits is not the measure


def test_industry_decides_what_applies():
    cf = companyfacts(Deposits=DEPOSITS, NumberOfStores=STORES)
    assert measures(cf, "banks").get("fin.deposits") == "Deposits"
    assert "fin.deposits" not in measures(cf, "software_saas")
    assert measures(cf, "retail").get("kpi.store_count") == "NumberOfStores"
    assert "kpi.store_count" not in measures(cf, "banks")


def test_a_measure_already_shown_is_not_proposed_again_in_parts():
    cf = companyfacts(Deposits=DEPOSITS, DepositsDomestic=DEPOSITS_DOMESTIC)
    assert measures(cf, "banks")["fin.deposits"] == "Deposits"  # the largest, not a part of it
    shown = [{"line_item": "co.balance.x.deposits", "period": "at 2025-12-31", "value": 5_200.0,
              "source": "10-K 1 filed 2026-02-20; us-gaap:Deposits; url"}]  # fmt: skip
    assert "fin.deposits" not in measures(cf, "banks", shown)


def test_same_figure_as_an_existing_line_is_not_proposed():
    cf = companyfacts(RevenueRemainingPerformanceObligation=RPO)
    rows = [{"line_item": "doc.segments.rpo", "period": "at 2025-12-31", "value": 700.0}]
    assert "kpi.rpo" not in measures(cf, "software_saas", rows)


# ------------------------------------------------------------------ footing
def _fy(year: int, **values: float) -> list[dict[str, Any]]:
    period = f"FY {year}-01-01..{year}-12-31"
    return [{"line_item": k, "period": period, "value": v, "status": "approved"} for k, v in values.items()]


def test_other_income_that_already_holds_interest_gets_the_fix():
    rows = []
    for y, oi, other, interest in ((2024, 500.0, 20.0, 30.0), (2025, 600.0, -10.0, 40.0)):
        rows += _fy(y, revenue=2000.0, operating_income=oi, other_income=other, interest_expense=interest,
                    pretax_income=oi + other)  # fmt: skip
    (gap,) = G.footing(rows)
    assert gap.check == "pretax" and gap.years == ["FY2024", "FY2025"]
    assert {"line_id": "interest_expense", "statement": "income", "parent": "other_income"} in gap.fix


def test_a_gap_with_no_known_cause_is_flagged_without_a_fix():
    rows = _fy(2025, revenue=2000.0, cogs=900.0, gross_profit=1000.0, pretax_income=500.0,
               income_tax=100.0, net_income=350.0)  # fmt: skip
    gaps = {g.check: g for g in G.footing(rows)}
    assert set(gaps) == {"gross_profit", "net_income"}
    assert all(not g.fix for g in gaps.values()) and "off by 100" in gaps["gross_profit"].text


def test_statements_that_add_up_raise_nothing():
    rows = _fy(2025, revenue=2000.0, cogs=900.0, gross_profit=1100.0, operating_income=500.0,
               other_income=20.0, interest_expense=30.0, pretax_income=490.0, income_tax=90.0,
               net_income=400.0)  # fmt: skip
    assert G.footing(rows) == []


def test_quarter_only_lines():
    rows = [
        {"line_item": "doc.segments.arr", "line_label": "Total ARR", "period": "Q3 FY2026", "value": 25.0},
        {"line_item": "revenue", "period": "FY 2025-01-01..2025-12-31", "value": 2000.0},
        {"line_item": "revenue", "period": "3M 2026-01-01..2026-03-31", "value": 520.0},
    ]
    assert G.quarter_only(rows) == [("Total ARR", ["Q3 FY2026"])]


# ------------------------------------------------------------------ the agent
def _client(tmp_path, cf: dict[str, Any]) -> SecClient:
    def fetch(url: str, headers: dict[str, str]) -> bytes:
        if "companyfacts/" in url:
            return json.dumps(cf).encode()
        raise SecError(f"SEC returned HTTP 403 for {url}")  # the filings themselves can't be read

    return SecClient("Test test@example.com", tmp_path, fetch=fetch, sleep=lambda s: None)


def test_agent_flags_unreadable_filings_and_proposes_what_it_found(tmp_path):
    cf = companyfacts(
        RevenueRemainingPerformanceObligation=RPO,
        OperatingIncomeLoss=_flow("Operating income", 200e6, 250e6),
        NonoperatingIncomeExpense=_flow("Nonoperating", 10e6, -5e6),
        InterestExpense=_flow("Interest expense", 15e6, 20e6),
        IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest=_flow(
            "Pretax", 210e6, 245e6
        ),
    )
    inp = StageInput(
        inherited={
            "brief": {"company": {"ticker": "ACME", "cik": "0000000001"}},
            "business": {"industry_pack_id": "software_saas"},
        }
    )
    props = HistoryAgent(_client(tmp_path, cf)).propose(AgentContext("r", StageId.HISTORY, inp, {}))
    audit = [p for p in props if p.rationale.startswith("Gap audit")]
    flags = [p.proposed_value for p in audit if p.target_path == "flags[]"]
    assert any(f["severity"] == "medium" and "could not be read" in f["title"] for f in flags)
    rpo = next(p for p in audit if p.target_path == "facts[]")
    assert rpo.proposed_value[0]["line_item"] == "co.segments.filed.RevenueRemainingPerformanceObligation"
    assert rpo.proposed_value[0]["statement"] == "segments" and rpo.evidence
    fix = next(p for p in audit if p.target_path == "lines[]")
    payload: dict[str, Any] = {}
    for p in props:
        payload = set_path(payload, p.target_path, p.proposed_value)
    # accepted once, the same fix and flags are not proposed again
    again = HistoryAgent(_client(tmp_path, cf)).propose(AgentContext("r", StageId.HISTORY, inp, payload))
    assert not [p for p in again if p.rationale.startswith("Gap audit")]
    assert fix.proposed_value[0]["parent"] == "other_income"


def test_filed_figures_join_the_documents_line_for_the_same_measure():
    cf = companyfacts(RevenueRemainingPerformanceObligation=RPO)
    doc = [{"line_item": "doc.segments.rpo", "line_label": "RPO", "period": "Q1 FY2026", "value": 715.0,
            "source": "Imported from call.pdf, cell p.7"}]  # fmt: skip
    (m,) = G.filed_measures(cf, doc, "software_saas", FY, Q)
    assert (m.line_item, m.line_label) == ("doc.segments.rpo", "RPO")


def test_the_accepted_fix_makes_the_statement_add_up():
    rows = []
    for y, oi, other, interest in ((2024, 500.0, 20.0, 30.0), (2025, 600.0, -10.0, 40.0)):
        rows += _fy(y, revenue=2000.0, operating_income=oi, other_income=other, interest_expense=interest,
                    pretax_income=oi + other)  # fmt: skip
    (gap,) = G.footing(rows)
    assert G.footing(rows, [{"status": "approved", **spec} for spec in gap.fix]) == []
