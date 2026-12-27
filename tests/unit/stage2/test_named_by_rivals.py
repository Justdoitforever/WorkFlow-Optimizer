"""Other companies whose own 10-K names the run's company as a competitor (free-data's EDGAR search,
erw.ingest.competitor_mentions): kept in the competitor scan, proposed in Stage 2 with the sentence read
in that filing, and told apart from the company's own 10-K in Stage 6. A stub search: no network.
"""

from __future__ import annotations

from erw.agents import stage2_peers as pm
from erw.ingest import competitor_mentions as cm
from erw.ingest.sec import SecError
from erw.services import competitor_scan as cs
from tests.unit.stage2.test_peer_priority import ROWS as PEER_ROWS

OWN = "0000000009"
ECHO_CIK = "0000000005"
QUOTE = "We compete with Northwind Tools and Contoso in design software."


class _Client:
    def submissions(self, cik):
        return {"sic": "7372"}


def _found(*_a, **_k):
    r = cm.Mentions(company="Northwind Tools Inc", names=["northwind tools"])
    r.competitors = [
        cm.Mention(
            ECHO_CIK, "ECHO SOFTWARE CORP", "7372", "10-K", "2026-02-20", "https://sec/echo-10k", [QUOTE]
        ),
        cm.Mention(OWN, "NORTHWIND TOOLS INC", "7372", "10-K", "2026-03-01", "https://sec/own", ["x compet"]),
        cm.Mention("0000099999", "PRIVATE-ISH LLC", "7372", "10-K", "2025-11-01", "https://sec/p", [QUOTE]),
    ]
    r.other_role = [cm.Mention("0000000006", "F", "", "10-K", "2026-01-01", "u", ["a customer"])]
    r.hits = 4
    return r


def scan_with_rivals(monkeypatch):
    monkeypatch.setattr(cm, "named_as_competitor", _found)
    return cs.named_by_rivals(_Client(), OWN, "Northwind Tools Inc", pm.TickerBook(PEER_ROWS))


def test_rivals_are_listed_with_ticker_sentence_and_filing_never_the_company_itself(monkeypatch):
    block = scan_with_rivals(monkeypatch)
    assert block["status"] == "ok"
    by = {r["cik"]: r for r in block["competitors"]}
    assert OWN not in by
    assert by[ECHO_CIK]["ticker"] == "ECHO" and by[ECHO_CIK]["quotes"] == [QUOTE]
    assert by["0000099999"]["ticker"] == ""  # not on SEC's ticker list: named, no multiples
    assert "2 name it as a competitor, 1 as a customer, supplier or partner" in block["note"]


def test_a_failed_search_names_nobody_and_says_so(monkeypatch):
    def fail(*_a, **_k):
        raise SecError("SEC returned HTTP 403")

    monkeypatch.setattr(cm, "named_as_competitor", fail)
    block = cs.named_by_rivals(_Client(), OWN, "Northwind Tools Inc", None)
    assert block["status"] == "failed" and block["competitors"] == []
    assert "not the same as none naming it" in block["note"]
    assert cs.named_by_rivals(_Client(), "", "", None)["competitors"] == []


def test_stage2_proposes_them_with_the_rivals_own_sentence_and_stage6_keeps_them_apart(monkeypatch, tmp_path):
    from erw.agents.stage2_research import suggest_peers
    from erw.services.report_draft.sections import _management_named, _named_by_rivals
    from tests.unit.stage2.test_peer_priority import PACK, _client, _corpus

    scan = {
        "company": "Northwind Tools Inc",
        "competitors": [],
        "coverage": {"summary": ""},
        "notes": [],
        "first_year": 2022,
        "last_year": 2026,
        "named_by_rivals": scan_with_rivals(monkeypatch),
    }
    notes: list[str] = []
    props = suggest_peers(
        _client(tmp_path), _corpus(business="", risk=""), PACK, set(), notes=notes, call_scan=scan
    )
    peers = {p.proposed_value["ticker"] or p.proposed_value["name"]: p.proposed_value for p in props}
    echo = peers["ECHO"]
    assert echo["tier"] == "document"
    assert "Echo Software Corp's own 10-K (2026-02-20)" in echo["reason"]
    assert "does not name it" in echo["reason"]
    src = echo["sources"][0]
    assert src["quote"] == QUOTE and src["url"] == "https://sec/echo-10k" and src["source_type"] == "10-K"
    assert any("Other companies' 10-Ks" in n for n in notes)
    # Stage 6: a rival's 10-K is not "in its 10-K, management names ..."
    in_10k, _calls = _management_named([{**echo, "tier": "management"}])
    assert in_10k == []
    assert _named_by_rivals([echo]) == [echo]
