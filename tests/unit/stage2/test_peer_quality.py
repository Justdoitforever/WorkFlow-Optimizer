"""Peer sets for any company (SaaS rehearsal, gap 5): sub-industry peer groups from the industry library,
the peer-quality filter (US-listed operating company within a size band; failing peers are context only,
with the reason), and the early Stage 2 warning that a Stage 5 method will lack peers.

Everything here is synthetic: invented companies and tickers, and an invented peer group swapped into the
library, so no rule can lean on a real company."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.pages import stage2_business as page
from erw.agents.base import AgentContext
from erw.agents.stage2_packs import Pack
from erw.agents.stage2_research import suggest_peers
from erw.agents.stage5_valuation import peer_proposals
from erw.domain.models import StageId, StageInput
from erw.engine import comps as cp
from erw.ingest import industry_library as lib
from erw.ingest.sec import SecClient, SecError
from erw.services import peer_quality as pq
from tests.unit.stage2.test_peer_priority import _corpus, _peers

LISTED = [
    (1, "ALFA", "Alfa Design Corp"),
    (2, "BRVO", "Bravo Systems, Inc."),
    (3, "ZETAQ", "Zeta Labs Inc"),
    (4, "GRPA", "Group Alpha Corp"),
    (5, "GRPB", "Group Beta Corp"),
    (6, "GRPS", "Summit Acquisition Corp"),
    (7, "GRPO", "Group Omega Corp"),
    (9, "NWT", "Northwind Tools Inc"),
    (10, "PK1", "Packone Corp"),
    (11, "PK2", "Packtwo Corp"),
    (12, "PK3", "Packthree Corp"),
    (13, "PK4", "Packfour Corp"),
]
SUBMISSIONS = {
    "0000000004": {"sic": "7372", "name": "Group Alpha Corp", "exchanges": ["Nasdaq"]},
    "0000000005": {"sic": "7372", "name": "Group Beta Corp", "exchanges": ["NYSE"]},
    "0000000006": {"sic": "6770", "name": "Summit Acquisition Corp", "exchanges": ["Nasdaq"]},
    "0000000007": {"sic": "7372", "name": "Group Omega Corp", "exchanges": ["OTC"]},
    "0000000003": {"sic": "7372", "name": "Zeta Labs Inc", "exchanges": ["OTC"]},
}
GROUPS = [
    {
        "id": "design_tools",
        "label": "Design tools",
        "words": ["design software", "design teams"],
        "tickers": ["GRPA", "GONE", "GRPS", "GRPO", "GRPB"],
    },
    {"id": "back_office", "label": "Back-office tools", "words": ["payroll", "ledger"], "tickers": ["PK4"]},
]
PACK = Pack("toolmakers", "Toolmakers", (), (), (), (), sample_peers=("PK1", "PK2", "PK3", "PK4"))
BUSINESS = """Item 1. Business
Northwind Tools sells design software to design teams. Most design teams renew every year.

COMPETITION

Our competitors include Alfa Design, Bravo Systems and Zeta Labs."""


def client(tmp_path, tickers: bool = True) -> SecClient:
    def fetch(url: str, headers: dict[str, str]) -> bytes:
        if "company_tickers" in url:
            if not tickers:
                raise SecError("SEC returned HTTP 403")
            rows = [{"cik_str": c, "ticker": t, "title": n} for c, t, n in LISTED]
            return json.dumps({str(i): r for i, r in enumerate(rows)}).encode()
        for cik, sub in SUBMISSIONS.items():
            if f"CIK{cik}" in url:
                return json.dumps(sub).encode()
        if "keysTyped=" in url:
            return json.dumps({"hits": {"hits": []}}).encode()
        raise SecError("not served in this test")

    return SecClient(
        user_agent="test", cache_dir=tmp_path, min_interval=0, fetch=fetch, sleep=lambda _s: None
    )


@pytest.fixture
def groups(monkeypatch):
    monkeypatch.setattr(lib, "peer_groups", lambda module_id: GROUPS if module_id == "toolmakers" else [])


# ------------------------------------------------------------------ the library
def test_every_industry_module_has_sub_industry_peer_groups():
    for m in lib.modules():
        got = lib.peer_groups(m.id)
        if m.id == "generic":
            assert got == []
            continue
        assert len(got) >= 2, m.id
        assert len({g["id"] for g in got}) == len(got), m.id
        for g in got:
            assert g["label"] and len(g["words"]) >= 2, (m.id, g["id"])
            assert len(g["tickers"]) >= 2 and all(t == t.upper() for t in g["tickers"]), (m.id, g["id"])


def test_a_company_is_placed_by_its_own_listing_or_by_the_wordings_it_uses(groups):
    assert lib.match_peer_group("toolmakers", "", ["GRPB"])["how"] == "listed"
    by_words = lib.match_peer_group("toolmakers", BUSINESS, ["ZZZ"])
    assert by_words["id"] == "design_tools" and by_words["hits"] == {"design software": 1, "design teams": 2}
    assert lib.match_peer_group("toolmakers", "We sell hammers.", ["ZZZ"]) is None  # nothing places it
    both = "design software design teams payroll ledger"
    assert lib.match_peer_group("toolmakers", both, ["ZZZ"]) is None  # a tie is not a placement
    assert lib.match_peer_group("no_such_module", BUSINESS, ["ZZZ"]) is None
    assert lib.peer_group_of("toolmakers", "GRPB")["id"] == "design_tools"
    assert lib.peer_group_of("toolmakers", "ZZZ", ["GRPA"]) is None  # one shared peer is not enough
    assert lib.peer_group_of("toolmakers", "ZZZ", ["GRPA", "GRPB"])["id"] == "design_tools"


# ------------------------------------------------------------------ the rules
def test_listing_rules_name_what_they_found_and_nothing_else():
    assert pq.listing_reasons("ALFA", "Alfa Design Corp", "7372", ["Nasdaq"]) == []
    assert "bankruptcy" in pq.listing_reasons("ZETAQ", "Zeta Labs")[0]
    assert "warrant" in pq.listing_reasons("ABCDW")[0]
    assert pq.listing_reasons("ABCQ") == []  # four letters: an ordinary ticker
    assert "blank-check" in pq.listing_reasons("SUMT", "Summit Acquisition Corp")[0]
    assert "SIC 6770" in pq.listing_reasons("SUMT", "Summit Holdings", "6770")[0]
    assert "over the counter" in pq.listing_reasons("OMEG", "Omega", "7372", ["OTC"])[0]
    assert pq.listing_reasons("OMEG", "Omega", "7372", None) == []  # not checked is not a finding


def test_the_size_band_works_both_ways_and_says_nothing_about_an_unknown_size():
    assert pq.size_reason(500.0, 1000.0) is None
    assert "times the company's" in pq.size_reason(30000.0, 1000.0)
    assert "1/40" in pq.size_reason(25.0, 1000.0)
    assert pq.size_reason(None, 1000.0) is None and pq.size_reason(500.0, None) is None


def test_what_could_not_be_read_is_unchecked_never_a_finding():
    got = pq.assess({"ticker": "ALFA", "name": "Alfa Design Corp"})
    assert got["context_only"] is False and len(got["unchecked"]) == 2
    spac = pq.assess(
        {"ticker": "SUMT"}, {"sic": "6770", "exchanges": ["Nasdaq"]}, {"revenue": 1.0}, {"revenue": 1.0}
    )
    assert spac["context_only"] and spac["unchecked"] == []
    back = pq.assess({"ticker": "ZETAQ", "quality_override": True})
    assert back == {"context_only": False, "reason": "", "unchecked": []}

    class Down:
        def submissions(self, cik):
            raise OSError("EDGAR is down")

    assert pq.profile(Down(), "0000000001") is None and pq.profile(None, "1") is None
    assert pq.profile(Down(), "") is None


# ------------------------------------------------------------------ Stage 2 suggestions
def test_sub_industry_peers_come_after_named_competitors_and_before_the_pack(tmp_path, groups):
    notes: list[str] = []
    c = _corpus(business=BUSINESS, risk="")
    peers = _peers(suggest_peers(client(tmp_path), c, PACK, set(), notes=notes))
    assert [(p["ticker"], p["tier"]) for p in peers] == [
        ("ALFA", "management"),
        ("BRVO", "management"),
        ("ZETAQ", "management"),
        ("GRPA", "sub_industry"),
        ("GRPB", "sub_industry"),
    ]  # three named and two from its own group make five listed peers: the generic pack is not needed
    sub = peers[3]
    assert "Design tools" in sub["reason"] and "design teams" in sub["reason"]
    assert sub["named_by"] == ["Industry library: Design tools"]
    text = " ".join(notes)
    # GONE is not on SEC's list, GRPS is a SPAC, GRPO trades over the counter: none is proposed
    assert "GRPS (the SEC classes it as a blank-check company" in text
    assert "GRPO (its SEC record lists no US exchange" in text and "GONE" not in text
    assert "Sub-industry: Design tools." in text


def test_a_named_competitor_that_fails_the_filter_is_kept_as_context_only_with_the_reason(tmp_path, groups):
    notes: list[str] = []
    peers = _peers(
        suggest_peers(client(tmp_path), _corpus(business=BUSINESS, risk=""), PACK, set(), notes=notes)
    )
    zeta = next(p for p in peers if p["ticker"] == "ZETAQ")
    assert zeta["tier"] == "management" and zeta["context_only"] is True
    assert "bankruptcy" in zeta["context_reason"] and "over the counter" in zeta["context_reason"]
    alfa = next(p for p in peers if p["ticker"] == "ALFA")
    assert alfa["context_only"] is False
    # ALFA's SEC record is not served here: its listing is reported as not checked, not as a finding
    assert any(n.startswith("Listing not checked for") and "ALFA" in n for n in notes)


def test_without_secs_company_list_no_sub_industry_peer_is_proposed_and_the_note_says_so(tmp_path, groups):
    notes: list[str] = []
    c = _corpus(business="Item 1. Business\nWe sell design software to design teams.", risk="")
    peers = _peers(suggest_peers(client(tmp_path, tickers=False), c, PACK, set(), notes=notes))
    assert all(p["tier"] != "sub_industry" for p in peers)
    assert any("Sub-industry peers (Design tools) are not proposed" in n for n in notes)


def test_a_company_no_group_fits_gets_no_sub_industry_peers(tmp_path, groups):
    notes: list[str] = []
    c = _corpus(business="Item 1. Business\nWe sell hammers.", risk="")
    peers = _peers(suggest_peers(client(tmp_path), c, PACK, set(), notes=notes))
    assert [p["tier"] for p in peers] == ["pack"] * 4
    assert any("does not clearly place the company" in n for n in notes)


# ------------------------------------------------------------------ the early warning
def peer(ticker: str, **more: Any) -> dict[str, Any]:
    return {"ticker": ticker, "name": ticker, "listed": True, **more}


def row(growth: float, margin: float, revenue: float = 1000.0) -> dict[str, Any]:
    return {"revenue_growth": growth, "operating_margin": margin, "revenue": revenue}


def test_stage2_warns_when_a_stage5_method_will_lack_peers_and_says_who_to_add():
    peers = [peer("AAA"), peer("BBB"), peer("CCCCQ", context_only=True, context_reason="bankrupt")]
    rows = {"AAA": row(0.30, -0.1), "BBB": row(0.05, 0.2)}
    own = row(0.40, -0.2)
    lines = pq.readiness(peers, rows, own, needs_regression=True, group=GROUPS[0], own_ticker="GRPB")
    assert lines[0].startswith("Stage 5 peer median: 2 peer(s)") and "1 more" in lines[0]
    assert lines[1].startswith("Stage 5 growth regression") and "needs 5" in lines[1]
    assert lines[2].startswith("Stage 5 terminal margin: 1 of the 2 usable peers are mature")
    assert lines[3].startswith("Companies to consider adding, from the Design tools group")
    assert "GRPB" not in lines[3] and "GRPA" in lines[3]


def test_no_warning_when_the_set_is_enough_or_the_figures_are_not_all_loaded():
    five = [peer(t) for t in ("AAA", "BBB", "CCC", "DDD", "EEE")]
    mature = {t: row(0.05, 0.2) for t in ("AAA", "BBB", "CCC", "DDD", "EEE")}
    assert pq.readiness(five, mature, row(0.4, -0.2), needs_regression=True) == []
    # growth peers only, but two are still loading: the mature count is not stated yet
    part = {"AAA": row(0.4, -0.1), "BBB": row(0.4, -0.1), "CCC": row(0.4, -0.1)}
    assert pq.readiness(five, part, row(0.4, -0.2)) == []
    # a mature, profitable company does not need mature peers for its terminal margin
    growth = {t: row(0.4, -0.1) for t in ("AAA", "BBB", "CCC", "DDD", "EEE")}
    assert pq.readiness(five, growth, row(0.05, 0.25)) == []
    assert any("terminal margin" in x for x in pq.readiness(five, growth, row(0.4, -0.2)))


def test_a_peer_outside_the_size_band_does_not_count_towards_a_method():
    three = [peer("AAA"), peer("BBB"), peer("HUGE")]
    rows = {"AAA": row(0.05, 0.2), "BBB": row(0.05, 0.2), "HUGE": row(0.05, 0.2, revenue=90000.0)}
    assert pq.readiness(three, rows, row(0.05, 0.2))[0].startswith("Stage 5 peer median: 2 peer(s)")
    back = [peer("AAA"), peer("BBB"), peer("HUGE", quality_override=True)]
    assert pq.readiness(back, rows, row(0.05, 0.2)) == []


# ------------------------------------------------------------------ Stage 5
def test_a_context_only_peer_never_sets_a_multiple_in_the_comps_table():
    rows = [
        {"ticker": t, "pe_ttm": x, "fy_end": "2025-12-31"}
        for t, x in (("AAA", 10.0), ("BBB", 20.0), ("ZETAQ", 90.0))
    ]
    stage2 = [peer("AAA"), peer("BBB"), peer("ZETAQ", context_only=True, context_reason="bankrupt")]
    built = cp.build(None, rows, {}, "NWT", stage2)
    z = next(r for r in built["rows"] if r["ticker"] == "ZETAQ")
    assert z["in_stats"] is False and z["excluded_reason"].startswith("Context only: bankrupt")
    assert built["stats"]["pe"]["n"] == 2 and built["stats"]["pe"]["median"] == 15.0
    back = [peer("AAA"), peer("BBB"), peer("ZETAQ", context_only=True, quality_override=True)]
    assert cp.build(None, rows, {}, "NWT", back)["stats"]["pe"]["n"] == 3


def s5_ctx(peers: list[dict], revenue: float | None) -> AgentContext:
    inherited = {
        "brief": {"company": {"ticker": "NWT"}},
        "business": {"peers": peers},
        "forecast": {"schedules": {"base": {"revenue": revenue}}},
    }
    return AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited=inherited, user_inputs=[]),
        current_payload={},
    )


FETCHED = {
    "AAA": {"ticker": "AAA", "revenue": 800.0, "fy_end": "2025-12-31", "source": "10-K", "priced": True},
    "HUGE": {"ticker": "HUGE", "revenue": 90000.0, "fy_end": "2025-12-31", "source": "10-K", "priced": True},
    "ZETAQ": {"ticker": "ZETAQ", "revenue": 900.0, "fy_end": "2025-12-31", "source": "10-K", "priced": True},
}


def test_stage5_marks_peers_outside_the_size_band_and_those_stage2_set_aside():
    peers = [peer("AAA"), peer("HUGE"), peer("ZETAQ", context_only=True, context_reason="in bankruptcy")]
    ctx = s5_ctx(peers, 1000.0)
    rows = {r["ticker"]: r for r in peer_proposals(ctx, {}, FETCHED.get)[0].proposed_value}
    assert "context_only" not in rows["AAA"]
    assert rows["HUGE"]["context_only"] and "90 times" in rows["HUGE"]["context_reason"]
    assert rows["ZETAQ"]["context_reason"] == "in bankruptcy"
    assert any(n.startswith("Context only") and "HUGE" in n and "ZETAQ" in n for n in ctx.notes)
    # the analyst put the large peer back in Stage 2: it is used
    back = s5_ctx([peer("AAA"), peer("HUGE", quality_override=True)], 1000.0)
    kept = {r["ticker"]: r for r in peer_proposals(back, {}, FETCHED.get)[0].proposed_value}
    assert "context_only" not in kept["HUGE"]


def test_without_the_companys_own_revenue_size_is_not_checked_and_the_note_says_so():
    ctx = s5_ctx([peer("AAA"), peer("HUGE")], None)
    rows = peer_proposals(ctx, {}, FETCHED.get)[0].proposed_value
    assert all("context_only" not in r for r in rows)
    assert any(n.startswith("Peer size was not checked") for n in ctx.notes)


def test_stored_peer_rows_are_marked_again_without_another_fetch():
    stored = [{**FETCHED[t], "basis_checked": True} for t in ("AAA", "HUGE")]
    ctx = s5_ctx([peer("AAA"), peer("HUGE")], 1000.0)

    def no_fetch(ticker: str) -> None:
        raise AssertionError("stored rows are not fetched again")

    again = peer_proposals(ctx, {"peer_set": stored}, no_fetch)
    assert [bool(r.get("context_only")) for r in again[0].proposed_value] == [False, True]
    assert peer_proposals(ctx, {"peer_set": again[0].proposed_value}, no_fetch) == []


# ------------------------------------------------------------------ the page
def test_the_analyst_can_put_a_context_only_peer_back():
    payload = {"peers": [{**peer("ZETAQ"), "item_id": "p1", "context_only": True, "context_reason": "x"}]}
    back = page.use_in_comps(payload, "p1")["peers"][0]
    assert back["context_only"] is False and back["quality_override"] is True
    assert pq.usable([back]) == [back] and pq.usable(payload["peers"]) == []


def test_the_peer_row_says_context_only_with_the_reason_and_offers_the_override():
    item = {**peer("ZETAQ"), "item_id": "p1", "context_only": True, "context_reason": "in bankruptcy"}
    shown = json.dumps(page.render_sections({"peers": [item]}, [])[0].to_plotly_json(), default=str)
    assert "Context only: not used in valuation comps" in shown and "in bankruptcy" in shown
    assert "Use in comps" in shown
    states = {page.WARNINGS: {"lines": ["Stage 5 peer median: 0 peer(s) can give a valuation multiple"]}}
    warned = json.dumps(page.render_sections({"peers": [item]}, [], states)[0].to_plotly_json(), default=str)
    assert "Stage 5 peer median: 0 peer(s)" in warned
