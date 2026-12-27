"""The Stage 5 market-signals agent: each source stands alone, a failed one proposes nothing and is named,
and accepted signals reach the Stage 5 page and the Stage 6 draft. No network."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.pages.stage5_valuation import signals_view
from erw.agents import stage5_signals as agent_mod
from erw.agents.base import EXTRA_AGENTS, AgentContext
from erw.agents.stage5_signals import SignalsAgent, latest, shares_outstanding
from erw.domain.models import ClaimType, StageId, StageInput
from erw.domain.stages.stage5_valuation import ValuationView
from erw.ingest import market_signals as ms
from erw.ingest.sec import CompanyMatch, SecError
from erw.ingest.sources import SourceError

TODAY = date(2026, 12, 26)


def signal(key: str, reading: str = "a reading.") -> ms.Signal:
    return ms.Signal(
        key, key.replace("_", " ").title(), reading, "2026-12-15", "A source", "https://x.test/" + key
    )


class Edgar:
    def __init__(self, tmp: Path, fail: bool = False, shares: list[dict[str, Any]] | None = None) -> None:
        self.cache_dir, self.fail, self.shares, self.user_agent = tmp, fail, shares or [], "test"

    def resolve(self, query: str) -> CompanyMatch:
        if self.fail:
            raise SecError("SEC returned HTTP 403 for the company search")
        return CompanyMatch(cik="0000796343", name="ADOBE INC.", ticker="ADBE")

    def companyfacts(self, cik: str) -> dict[str, Any]:
        return {"facts": {"dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": self.shares}}}}}


def ctx(payload: dict[str, Any] | None = None, ticker: str = "ADBE") -> AgentContext:
    inherited = {"brief": {"company": {"ticker": ticker}}}
    return AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(inherited=inherited),
        current_payload=payload or {},
    )


@pytest.fixture
def sources(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stand-ins for the three readers; set a value to an exception to make that source fail."""
    answers: dict[str, Any] = {
        "insider": signal("insider_transactions"),
        "13f": signal("institutional_ownership"),
        "short": signal("short_interest"),
        "seen": {},
    }

    def give(name: str) -> ms.Signal:
        if isinstance(answers[name], Exception):
            raise answers[name]
        return answers[name]

    def short(ticker: str, http: Any, today: date, outstanding: float | None) -> ms.Signal:
        answers["seen"].update(ticker=ticker, outstanding=outstanding)
        return give("short")

    def held(name: str, client: Any, **kw: Any) -> ms.Signal:
        answers["seen"].update(name=name, **kw)
        return give("13f")

    monkeypatch.setattr(agent_mod.ms, "insider_transactions", lambda cik, client, today: give("insider"))
    monkeypatch.setattr(agent_mod.ms, "institutional_ownership", held)
    monkeypatch.setattr(agent_mod.ms, "short_interest", short)
    return answers


def agent(tmp: Path, **kw: Any) -> SignalsAgent:
    return SignalsAgent(client=Edgar(tmp, **kw), http=object(), today=TODAY)


def test_registered_for_stage_5() -> None:
    assert any(isinstance(a, SignalsAgent) for a in EXTRA_AGENTS[StageId.VALUATION])
    assert ValuationView().market_signals == []


def test_three_signals_proposed_with_sources(tmp_path: Path, sources: dict[str, Any]) -> None:
    shares = [{"end": "2026-12-11", "val": 420e6}, {"end": "2025-12-12", "val": 440e6}]
    c = ctx()
    props = agent(tmp_path, shares=shares).propose(c)
    assert [p.proposed_value["key"] for p in props] == [
        "insider_transactions",
        "institutional_ownership",
        "short_interest",
    ]
    p = props[0]
    assert p.target_path == "market_signals[]" and p.claim_type is ClaimType.REPORTED_FACT
    assert p.evidence[0].page == "https://x.test/insider_transactions" and "changes no number" in p.rationale
    assert sources["seen"]["name"] == "ADOBE INC." and sources["seen"]["ticker"] == "ADBE"
    assert sources["seen"]["outstanding"] == 420e6 and c.notes == []


def test_each_failed_source_proposes_nothing_and_is_named(tmp_path: Path, sources: dict[str, Any]) -> None:
    sources["insider"] = SecError("SEC returned HTTP 503")
    sources["13f"] = ms.NoData("the name fits securities of more than one issuer")
    sources["short"] = SourceError("could not connect to api.finra.org")
    c = ctx()
    assert agent(tmp_path).propose(c) == []
    notes = " | ".join(c.notes)
    assert "Insider transactions (SEC Form 4): could not be read" in notes and "503" in notes
    assert "Institutional ownership (SEC Form 13F): nothing proposed: the name fits" in notes
    assert "Short interest (FINRA): could not be read" in notes and "finra" in notes


def test_one_failure_leaves_the_other_signals(tmp_path: Path, sources: dict[str, Any]) -> None:
    sources["13f"] = SecError("SEC returned HTTP 503")
    props = agent(tmp_path).propose(ctx())
    assert [p.proposed_value["key"] for p in props] == ["insider_transactions", "short_interest"]


def test_company_not_identified_proposes_nothing(tmp_path: Path, sources: dict[str, Any]) -> None:
    c = ctx()
    assert agent(tmp_path, fail=True).propose(c) == []
    assert any("could not identify the company" in n and "403" in n for n in c.notes)
    assert agent(tmp_path).propose(ctx(ticker="")) == []


def test_switch_off_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ERW_PUBLIC_DATA", "0")
    assert SignalsAgent().propose(ctx()) == []


def test_accepted_reading_is_not_proposed_again_but_a_new_one_is(
    tmp_path: Path, sources: dict[str, Any]
) -> None:
    have = {
        "market_signals": [
            signal("insider_transactions").as_dict(),
            signal("short_interest", "old.").as_dict(),
        ]
    }
    props = agent(tmp_path).propose(ctx(have))
    assert [p.proposed_value["key"] for p in props] == ["institutional_ownership", "short_interest"]


def test_share_count_must_be_recent(tmp_path: Path) -> None:
    old = Edgar(tmp_path, shares=[{"end": "2025-12-12", "val": 440e6}])
    assert shares_outstanding(old, "1", TODAY) is None
    assert shares_outstanding(Edgar(tmp_path), "1", TODAY) is None


def test_page_and_draft_show_the_newest_of_each_kind() -> None:
    payload = {
        "market_signals": [
            signal(
                "short_interest", "19.1 million shares sold short at the 2026-11-30 settlement."
            ).as_dict(),
            signal("insider_transactions", "Insiders sold $51.3 million of shares.").as_dict(),
            signal(
                "short_interest", "20.4 million shares sold short at the 2026-12-15 settlement."
            ).as_dict(),
        ]
    }
    assert [s["key"] for s in latest(payload)] == ["short_interest", "insider_transactions"]
    text = str(signals_view(payload))
    assert "20.4 million" in text and "19.1 million" not in text and "https://x.test/short_interest" in text


def test_draft_valuation_section_cites_the_accepted_signals() -> None:
    import copy

    from erw.domain.stages.stage6_templates import template_for
    from erw.services import report_draft as rdft
    from tests.unit.exhibits.test_exhibits import industrial

    inh = copy.deepcopy(industrial())
    reading = (
        "19.1 million shares sold short at the 2026-12-15 settlement, 3.0 days of average volume to cover."
    )
    inh[StageId.VALUATION.key]["market_signals"] = [signal("short_interest", reading).as_dict()]
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    template = template_for("sell_side", "cfa_research_challenge")
    d = rdft.draft(src, template)
    sec = next(s for s in d.sections if s.topic == "valuation")
    assert "**Ownership and positioning.**" in sec.body and "19.1 million shares sold short" in sec.body
    claim = next(c for c in sec.claims if "sold short" in c["text"])
    assert claim["claim_type"] == ClaimType.REPORTED_FACT.value

    plain = rdft.draft(rdft.load(None, industrial(), {}, context={}, edgar=False), template)
    assert "Ownership and positioning" not in next(s for s in plain.sections if s.topic == "valuation").body
