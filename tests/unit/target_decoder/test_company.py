"""The company side of a decode when a source fails: nothing is filled in, and the problem is named."""

from __future__ import annotations

from typing import Any

from erw.services import target_decoder as td
from tests.unit.target_decoder import synth


class DeadMarket:
    """Every market source unreadable."""

    def __getattr__(self, name: str) -> Any:
        def fail(*_a: Any, **_k: Any) -> Any:
            raise OSError(f"{name}: no connection")

        return fail


def no_rate(_day: Any) -> None:
    return None


def test_sec_unreadable_gives_no_history_and_says_so():
    def facts(_ticker: str) -> Any:
        raise OSError("403 Forbidden")

    co = td.load("NWT", "", td.Fetchers(facts=facts, rate=no_rate, market=DeadMarket(), today=synth.TODAY))
    assert co.years == [] and co.shares is None and co.price is None
    assert not co.rates_ok and co.rates == {}
    assert any("SEC EDGAR could not be read" in p and "403" in p for p in co.problems)
    # "could not check" never becomes a statement about the company
    assert not any("not listed" in p or "has no company facts" in p for p in co.problems)


def test_a_ticker_sec_does_not_know_is_reported_as_that():
    co = td.load(
        "ZZZZ", "", td.Fetchers(facts=lambda _t: None, rate=no_rate, market=DeadMarket(), today=synth.TODAY)
    )
    assert co.years == []
    assert any("no company facts under the ticker ZZZZ" in p for p in co.problems)


def test_unreadable_rate_sources_leave_the_cost_of_capital_unbuilt():
    co = td.load(
        "NWT", "", td.Fetchers(facts=lambda _t: None, rate=no_rate, market=DeadMarket(), today=synth.TODAY)
    )
    assert not co.rates_ok
    assert any(p.startswith("Risk-free rate") for p in co.problems)
    assert any(p.startswith("Cost of capital: not built") for p in co.problems)


def test_a_decode_on_a_company_nothing_could_be_read_for_still_shows_the_analysts_arithmetic():
    co = td.load(
        "NWT", "", td.Fetchers(facts=lambda _t: None, rate=no_rate, market=DeadMarket(), today=synth.TODAY)
    )
    doc = synth.report(
        "Valuation. Our $55 price target is based on 20x our FY2027 EPS estimate of $2.75.", 55.0
    )
    d = td.decode(doc, co, today=synth.TODAY)
    assert d["arithmetic"]["reproduced"] is True  # P/E needs nothing but the report
    e = d["expectations"]
    assert e.get("at_price") is None and e.get("at_target") is None
    assert d["company"]["problems"]
    ev = synth.report("Valuation. Our $50 price target is based on 11x FY2027E EV/EBITDA.", 50.0)
    a = td.decode(ev, co, today=synth.TODAY)["arithmetic"]
    assert a["value"] is None  # no share count or net cash: the walk to equity is not guessed
    assert {m["key"] for m in a["missing"]} >= {"shares"}


def test_a_bank_is_not_read_on_enterprise_cash_flow_and_a_manufacturer_is():
    from erw.services.target_decoder import company as cm

    bank = td.CompanyData(ticker="BNK", sic="6021", sic_description="National commercial banks")
    cm._enterprise(bank)
    assert bank.enterprise_ok is False
    assert "financial company" in bank.enterprise_reason and "6021" in bank.enterprise_reason
    maker = synth.company()
    cm._enterprise(maker)
    assert maker.enterprise_ok is True and maker.enterprise_reason == ""
