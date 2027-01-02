"""A captive finance arm from approved Stage 3 rows to the forecast and the valuation (erw.engine.captive):
interest is charged on the rest of the company's debt only, net debt leaves the arm's debt out, and an
EV multiple values the arm apart where the filing gives its profit and a value. Where the split is not on
file the consolidated treatment stays, visibly. Synthetic data."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from erw.engine import captive, target
from erw.engine.history import history_table
from erw.services import peer_quality as pq
from tests.unit.stage4.test_driver_tree import accept, flow, propose, stock

REV = {2022: 800.0, 2023: 900.0, 2024: 1000.0, 2025: 1100.0}
YEAR = 2025


def tagged(key: str, value: float, is_stock: bool = True) -> list[dict[str, Any]]:
    rows = (
        stock(f"co.segments.{key}", {YEAR: value}) if is_stock else flow(f"co.segments.{key}", {YEAR: value})
    )
    for r in rows:
        r.update(model_key=key, statement="segments", source="10-K 0001; tagged to Financial Products; url")
    return rows


def maker(split: bool = True, book: bool = False) -> list[dict[str, Any]]:
    """A maker with 600 of debt, 500 of it the finance arm's; interest 6 outside the arm, 20 inside."""
    facts = flow("revenue", REV) + flow("gross_profit", {y: v * 0.4 for y, v in REV.items()})
    facts += flow("operating_income", {y: v * 0.2 for y, v in REV.items()})
    facts += flow("net_income", {y: v * 0.14 for y, v in REV.items()})
    facts += flow("da", {y: v * 0.03 for y, v in REV.items()})
    facts += flow("interest_expense", {y: 26.0 for y in REV})
    facts += flow("diluted_shares", {y: 100.0 for y in REV}, unit="shares")
    facts += stock("cash", dict.fromkeys(REV, 100.0)) + stock("equity", dict.fromkeys(REV, 1000.0))
    facts += stock("debt", dict.fromkeys(REV, 600.0))
    if split:
        facts += tagged("captive.finance.debt", 500.0) + tagged("captive.product.debt", 100.0)
        facts += tagged("captive.finance.interest", 20.0, False) + tagged(
            "captive.product.interest", 6.0, False
        )
        facts += tagged("captive.finance.profit", 33.0, False)
        if book:
            facts += tagged("captive.finance.assets", 650.0) + tagged("captive.finance.liabilities", 560.0)
            facts += tagged("captive.finance.equity", 90.0)
    return facts


def forecast(**kw: Any) -> dict[str, Any]:
    return accept(*propose(maker(**kw), {"industry_pack_id": "generic"}))


def rate(f: dict[str, Any]) -> tuple[float, str]:
    a = next(a for a in f["assumptions"] if a["driver"] == "debt_rate" and a["case"] == "base")
    return next(iter(a["values"].values())), a["method"]


def test_interest_below_operating_income_is_the_rest_of_the_companys_only() -> None:
    f = forecast()
    c = f["schedules"]["base"]["captive"]
    assert c["available"] and c["label"] == "Financial Products"
    assert c["finance"]["debt"] == 500.0 and c["product"] == {"debt": 100.0, "interest": 6.0}
    value, method = rate(f)
    assert value == pytest.approx(6.0 / 600.0, abs=1e-4)
    assert "already in operating costs" in method
    # without the split the same company is charged on all of it
    plain, _ = rate(forecast(split=False))
    assert plain == pytest.approx(26.0 / 600.0, abs=1e-3)
    assert "captive" not in forecast(split=False)["schedules"]["base"]


def test_the_arm_is_valued_apart_on_an_ev_multiple() -> None:
    f = forecast()
    day = date(2026, 1, 15)
    sep = target.price_target(f, {"bridge": {}}, "ev_ebitda", 10.0, valuation_date=day)
    whole = target.price_target(
        f,
        {"bridge": {}, "industry": {"captive_treatment": "consolidated"}},
        "ev_ebitda",
        10.0,
        valuation_date=day,
    )
    fund = target.price_target(
        f, {"bridge": {}, "industry": {"captive_treatment": "funding"}}, "ev_ebitda", 10.0, valuation_date=day
    )
    assert sep["captive"]["treatment"] == "separate" and "captive" not in whole
    # no book value on file: ten times profit after tax, from the library
    tax = captive.tax_of(f)
    assert sep["captive"]["value"] == pytest.approx(33.0 * (1 - tax) * 10.0, abs=0.1)
    assert sep["metric_ntm_at_target"] < whole["metric_ntm_at_target"]  # EBITDA without the arm's profit
    # net debt without the arm's five sixths of debt
    assert whole["net_debt_at_target"] - fund["net_debt_at_target"] == pytest.approx(500.0, rel=0.02)
    assert fund["net_debt_at_target"] < whole["net_debt_at_target"]
    assert fund["target"] > whole["target"]  # subtracting the arm's debt in full understated the equity
    assert fund["metric_ntm_at_target"] == whole["metric_ntm_at_target"]  # funding view keeps EBITDA whole
    # P/E is on consolidated earnings: the treatment does not move it
    pe_a = target.price_target(f, {"bridge": {}}, "pe", 15.0, valuation_date=day)
    pe_b = target.price_target(
        f, {"bridge": {}, "industry": {"captive_treatment": "consolidated"}}, "pe", 15.0, valuation_date=day
    )
    assert pe_a["target"] == pytest.approx(pe_b["target"])


def test_book_value_is_preferred_where_the_filing_gives_it() -> None:
    f = forecast(book=True)
    v = captive.finance_value(f["schedules"]["base"]["captive"], 0.21)
    assert v["basis"] == "book" and v["value"] == 90.0 and "book equity" in v["text"]


def test_a_finance_arm_the_filing_does_not_split_stays_consolidated_and_says_so() -> None:
    t = history_table(maker(split=False))
    end = t.fy_ends[-1]
    assert captive.from_history(t, end, []) == {}  # no finance arm on file: nothing is said
    flagged = captive.from_history(t, end, ["Finance arm at 2025-12-31 is not separated: no tagged debt"])
    assert flagged["available"] is False and "not separated" in flagged["why"]
    base = {"captive": flagged, "debt": 600.0}
    assert captive.treatment(base) == captive.CONSOLIDATED
    assert captive.adjust(base, [1000.0, 1100.0], [600.0, 600.0]) == {}
    assert captive.product_interest_rate(base) is None
    # debt of the arm on file but not its profit: the funding view, never a made-up value
    partial = {
        "captive": {"available": True, "finance": {"debt": 500.0}, "product": {"debt": 100.0}, "label": "FS"},
        "debt": 600.0,
    }
    assert captive.treatment(partial) == captive.FUNDING
    assert captive.adjust(partial, [1000.0], [600.0])["value"] == 0.0


def test_the_bridge_splits_the_debt_it_holds_and_never_invents_a_zero() -> None:
    from erw.agents.stage5_valuation import _captive_bridge

    f = forecast()
    share = captive.debt_share(f["schedules"]["base"])
    # the latest filing gave a newer debt figure: that one is split
    newer: dict = {"debt": 720.0, "cash": 50.0}
    lines = _captive_bridge(f, {}, newer)
    assert newer["debt"] == pytest.approx(720.0 * (1 - share), abs=0.01)
    assert newer["captive"]["finance_debt"] == pytest.approx(720.0 * share, abs=0.01)
    assert "debt without Financial Products" in lines[0]
    # the latest filing gave cash only: the Stage 4 base year's debt is split, not zero
    cash_only: dict = {"cash": 50.0}
    _captive_bridge(f, {}, cash_only)
    base_debt = f["schedules"]["base"]["debt"]
    assert base_debt > 0 and cash_only["debt"] == pytest.approx(base_debt * (1 - share), abs=0.01)
    assert cash_only["captive"]["finance_debt"] == pytest.approx(base_debt * share, abs=0.01)
    # no debt figure anywhere: nothing is split and no debt is written
    bare = {"schedules": {"base": {**f["schedules"]["base"], "debt": None}}, "statements": f["statements"]}
    nothing: dict = {"cash": 50.0}
    said = _captive_bridge(bare, {}, nothing)
    assert "debt" not in nothing and "captive" not in nothing and "no debt figure to split" in said[0]


def test_cost_of_debt_reads_the_product_business_only_when_the_split_holds_it() -> None:
    from erw.agents.stage5_valuation import _product_interest

    base = forecast()["schedules"]["base"]
    interest, debt, said = _product_interest(base, 600.0)
    assert (interest, debt) == (6.0, 100.0)
    assert "without Financial Products: interest $6m on debt $100m" in said
    # no split on file, or a split without the product business's interest: nothing is read
    assert _product_interest(forecast(split=False)["schedules"]["base"], 600.0) == (None, 600.0, "")
    partial = {"captive": {"available": True, "finance": {"debt": 500.0}, "product": {"debt": 100.0}}}
    assert _product_interest(partial, 600.0) == (None, 600.0, "")


def test_the_cost_of_debt_check_compares_with_the_debt_the_interest_is_paid_on() -> None:
    from erw.engine import valuation as v

    name = "Cost of debt within"
    f = forecast()  # product business: interest 6 on debt 100 = 6.0%; Stage 4's rate is 6 / 600 = 1.0%
    got = next(c for c in v.consistency_checks({"cost_of_debt": 0.055}, f, {}) if name in c["name"])
    assert got["status"] == "pass" and "outside Financial Products 6.0%" in got["detail"]
    plain = forecast(split=False)
    got = next(c for c in v.consistency_checks({"cost_of_debt": 0.055}, plain, {}) if name in c["name"])
    assert "Stage 4 interest rate" in got["detail"] and "outside" not in got["detail"]


def test_history_is_restated_to_the_same_basis() -> None:
    f = forecast()
    rows = [{"end": "2025-12-31", "revenue": 1100.0, "ebitda": 253.0, "ebit": 220.0, "debt": 600.0}]
    out, note = captive.history_view(f, "", rows)
    assert out[0]["debt"] == pytest.approx(100.0) and out[0]["ebitda"] == pytest.approx(220.0)
    assert "restated without Financial Products" in note
    same, none = captive.history_view(f, "consolidated", rows)
    assert same == rows and none == ""


def test_a_lender_is_context_for_a_maker_and_a_peer_for_a_bank() -> None:
    bank = {"sic": "6021", "name": "A Bank", "exchanges": ["NYSE"]}
    for_maker = pq.assess({"ticker": "BNK"}, bank, own_module="industrials")
    assert for_maker["context_only"] and "it is a lender" in for_maker["reason"]
    assert not pq.assess({"ticker": "BNK"}, bank, own_module="banks")["context_only"]
    # the company's industry not known: nothing is held against the peer
    assert not pq.assess({"ticker": "BNK"}, bank)["context_only"]
    maker_peer = {"sic": "3531", "name": "A Maker", "exchanges": ["NYSE"]}
    assert not pq.assess({"ticker": "MKR"}, maker_peer, own_module="industrials")["context_only"]
    assert not pq.assess({"ticker": "BNK", "quality_override": True}, bank, own_module="industrials")[
        "context_only"
    ]
