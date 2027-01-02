"""A captive finance arm read from a filing's tagged data (erw.ingest.captive_finance), the delivery timing
of the filed backlog (erw.ingest.order_book) and what Stage 3 proposes from them (erw.agents.stage3_captive).
Every failure path is fed its failure and must produce no fact."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from erw.agents import stage3_captive
from erw.agents.base import AgentContext
from erw.ingest import captive_finance as cf
from erw.ingest import order_book
from erw.ingest.filing import InstanceFact
from erw.ingest.sec import SecError

END, PRIOR = "2025-12-31", "2024-12-31"
PRODUCT_AXIS = "srt:ProductOrServiceAxis"
SEGMENT_AXIS = "us-gaap:StatementBusinessSegmentsAxis"


def fact(
    concept: str,
    value_m: float,
    member: str = "",
    axis: str = PRODUCT_AXIS,
    end: str = END,
    flow: bool = False,
) -> InstanceFact:
    dims = ((axis, member),) if member else ()
    start = f"{end[:4]}-01-01" if flow else ""
    return InstanceFact(f"us-gaap:{concept}", value_m * 1e6, "USD", start, end, dims, "-6")


def machinery() -> list[InstanceFact]:
    """A machinery maker: short-term and long-term debt consolidated and by business; the current portion
    of long-term debt by business only; interest split between the arm and 'all other'."""
    fin, prod = "xx:FinancialProductsMember", "xx:MachineryMember"
    return [
        fact("Assets", 98_000),
        fact("Liabilities", 77_000),
        fact("CashAndCashEquivalentsAtCarryingValue", 9_980),
        fact("ShortTermBorrowings", 5_514),
        fact("LongTermDebtNoncurrent", 30_696),
        fact("ShortTermBorrowings", 5_514, fin),
        fact("ShortTermBorrowings", 0, prod),
        fact("LongTermDebtAndCapitalLeaseObligationsCurrent", 7_085, fin),
        fact("LongTermDebtAndCapitalLeaseObligationsCurrent", 35, prod),
        fact("LongTermDebtAndCapitalLeaseObligations", 20_018, fin),
        fact("LongTermDebtAndCapitalLeaseObligations", 10_678, prod),
        fact("FinancingInterestExpense", 1_359, fin, flow=True),
        fact("InterestExpenseNonoperating", 502, "xx:AllOtherExcludingFinancialProductsMember", flow=True),
        fact("Revenues", 3_609, fin, flow=True),
        fact("Revenues", 63_980, prod, flow=True),
    ]


def test_debt_and_interest_are_split_and_add_up_to_the_company() -> None:
    s = cf.latest(cf.read(machinery()))
    assert s is not None and s.available and s.label == "Financial Products"
    assert s.finance["debt"] == pytest.approx(32_617)
    assert s.product["debt"] == pytest.approx(10_713)
    assert s.consolidated["debt"] == pytest.approx(43_330)
    assert s.finance["interest"] == pytest.approx(1_359)
    assert s.product["interest"] == pytest.approx(502)
    assert "by business only" in " ".join(s.notes)


def test_a_balance_sheet_reported_by_business_gives_book_equity() -> None:
    fin, truck = "xx:FinancialServicesMember", "xx:TruckPartsAndOtherMember"
    facts = [
        fact("Assets", 44_000),
        fact("Liabilities", 25_000),
        fact("Assets", 22_803, fin, SEGMENT_AXIS),
        fact("Liabilities", 17_181, fin, SEGMENT_AXIS),
        fact("DebtLongtermAndShorttermCombinedAmount", 15_666, fin, SEGMENT_AXIS),
        fact("CashAndCashEquivalentsAtCarryingValue", 6_046, truck, SEGMENT_AXIS),
        fact("Assets", 21_533, truck, SEGMENT_AXIS),
    ]
    s = cf.latest(cf.read(facts))
    assert s is not None and s.available
    assert s.finance["equity"] == pytest.approx(5_622)
    assert s.product == {"debt": 0.0, "cash": 6_046.0}


def test_a_named_arm_without_tagged_debt_is_reported_not_estimated() -> None:
    facts = [
        fact("Assets", 100_000),
        fact("LongTermDebtNoncurrent", 40_000),
        fact("Revenues", 5_930, "xx:FinancialServicesMember", flow=True),
        fact("Assets", 69_251, "xx:FinancialServicesMember"),
    ]
    s = cf.latest(cf.read(facts))
    assert s is not None and not s.available
    assert "does not tag its debt" in s.why
    assert s.product == {} and "debt" not in s.finance


def test_a_split_that_does_not_fit_the_company_is_not_used() -> None:
    fin = "xx:FinancialServicesMember"
    more_than_company = [
        fact("Assets", 50_000),
        fact("LongTermDebtNoncurrent", 1_000),
        fact("LongTermDebtNoncurrent", 4_000, fin),
    ]
    s = cf.latest(cf.read(more_than_company))
    assert s is not None and not s.available and "more than the consolidated line" in s.why
    # only the arm's commercial paper is tagged at a date: part of its debt is not its debt
    part = [fact("Assets", 50_000), fact("ShortTermBorrowings", 9_000), fact("CommercialPaper", 5_485, fin)]
    s = cf.latest(cf.read(part))
    assert s is not None and not s.available and "incomplete" in s.why
    # interest outside the arm but no debt outside it: the debt split is incomplete
    incomplete = [
        fact("Assets", 200_000),
        fact("Liabilities", 180_000),
        fact("DebtLongtermAndShorttermCombinedAmount", 141_000, fin),
        fact("InterestExpense", 7_000, fin, flow=True),
        fact("InterestExpense", 1_254, "xx:CompanyExcludingFinancialServicesMember", flow=True),
    ]
    s = cf.latest(cf.read(incomplete))
    assert s is not None and not s.available and "incomplete" in s.why


def test_no_finance_member_means_no_split_and_a_lender_is_not_a_captive() -> None:
    assert cf.read([fact("Assets", 10), fact("Revenues", 5, "xx:AerospaceMember", flow=True)]) == {}
    assert not cf.is_finance_member("xx:AllOtherExcludingFinancialProductsMember")
    assert cf.is_finance_member("xx:FordCreditMember") and cf.is_finance_member(
        "xx:FinancialProductsSegmentMember"
    )
    s = cf.latest(cf.read(machinery()))
    assert cf.is_lender_arm(s, 67_589)  # 5% of revenue: an arm
    assert not cf.is_lender_arm(s, 4_000)  # most of revenue: lending is the business


PCT = "RevenueRemainingPerformanceObligationPercentage"
TIMING = "RevenueRemainingPerformanceObligationExpectedTimingOfSatisfactionPeriod1"


def context(cid: str, day: str) -> str:
    entity = '<entity><identifier scheme="x">1</identifier></entity>'
    return f'<context id="{cid}">{entity}<period><instant>{day}</instant></period></context>'


def share(cid: str, value: float) -> str:
    return f'<us-gaap:{PCT} contextRef="{cid}" unitRef="pure">{value}</us-gaap:{PCT}>'


def instance(extra: str = "") -> bytes:
    head = '<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:us-gaap="http://fasb.org/us-gaap/2025">'
    body = (
        context("c1", END)
        + context("c2", PRIOR)
        + '<unit id="pure"><measure>pure</measure></unit>'
        + share("c1", 0.5)
        + f'<us-gaap:{TIMING} contextRef="c1">P12M</us-gaap:{TIMING}>'
    )
    return (head + body + extra + "</xbrl>").encode()


INSTANCE = instance()


def test_backlog_due_share_needs_one_percentage_with_its_period() -> None:
    assert order_book.timing(INSTANCE) == [order_book.Timing(END, 0.5, 12)]
    assert order_book.months_of("P1Y") == 12 and order_book.months_of("P18M") == 18
    assert order_book.months_of("soon") is None
    # a percentage without a period, and two bands at one date: neither is used
    assert [t.end for t in order_book.timing(instance(share("c2", 0.4)))] == [END]
    assert order_book.timing(instance(context("c3", END) + share("c3", 0.3))) == []


# ------------------------------------------------------------------ Stage 3 proposals
class Client:
    def __init__(self, fail: str = "") -> None:
        self.fail = fail

    def submissions(self, cik: str) -> dict[str, Any]:
        if self.fail == "submissions":
            raise SecError("HTTP 403")
        return {"filings": {"recent": {"accessionNumber": ["0001-26-000001"], "form": ["10-K"]}}}


def ctx() -> AgentContext:
    return SimpleNamespace(current_payload={"facts": [], "flags": []}, notes=[])  # type: ignore[return-value]


def revenue_fact(value_m: float = 67_589) -> Any:
    return SimpleNamespace(
        key="revenue", period_type="FY", end=END, period=f"FY 2025-01-01..{END}", value=value_m * 1e6
    )


def patch(monkeypatch: pytest.MonkeyPatch, facts: list[InstanceFact] | None, raw: bytes = INSTANCE) -> None:
    def instance(client: Any, cik: str, accn: str) -> list[InstanceFact]:
        if facts is None:
            raise SecError("HTTP 503")
        return facts

    monkeypatch.setattr(stage3_captive.filing, "filing_instance", instance)
    monkeypatch.setattr(stage3_captive.filing, "filing_labels", lambda *a: {})
    monkeypatch.setattr(stage3_captive, "_instance_bytes", lambda *a: raw)


def rows(proposals: list[Any]) -> dict[str, float]:
    return {
        r["model_key"]: r["value"] for p in proposals if p.target_path == "facts[]" for r in p.proposed_value
    }


def test_stage_3_proposes_the_split_and_the_backlog_timing(monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, machinery())
    c = ctx()
    got = rows(stage3_captive.captive_proposals("a", c, Client(), "18230", [revenue_fact()]))
    assert got["captive.finance.debt"] == pytest.approx(32_617)
    assert got["captive.product.debt"] == pytest.approx(10_713)
    assert got["captive.product.interest"] == pytest.approx(502)
    assert got["rpo_due_share"] == 0.5 and got["rpo_due_months"] == 12


def test_an_unreadable_filing_or_filing_list_proposes_nothing_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch(monkeypatch, None)
    c = ctx()
    assert stage3_captive.captive_proposals("a", c, Client(), "18230", [revenue_fact()]) == []
    assert "could not be read" in c.notes[0] and "not assumed" in c.notes[0]
    c = ctx()
    assert stage3_captive.captive_proposals("a", c, Client("submissions"), "18230", [revenue_fact()]) == []
    assert "was not checked" in c.notes[0]


def test_an_arm_without_tagged_debt_is_a_flag_not_a_fact(monkeypatch: pytest.MonkeyPatch) -> None:
    facts = [
        fact("Assets", 100_000),
        fact("Revenues", 5_930, "xx:FinancialServicesMember", flow=True),
    ]
    patch(monkeypatch, facts, b"<xbrl/>")
    got = stage3_captive.captive_proposals("a", ctx(), Client(), "1", [revenue_fact(50_000)])
    assert [p.target_path for p in got] == ["flags[]"]
    assert "is not separated" in got[0].proposed_value["title"]


def test_a_lender_gets_no_captive_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, machinery(), b"<xbrl/>")
    assert stage3_captive.captive_proposals("a", ctx(), Client(), "1", [revenue_fact(4_000)]) == []
