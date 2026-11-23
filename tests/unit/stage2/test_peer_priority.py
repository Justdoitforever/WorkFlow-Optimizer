"""Stage 2 peers ranked by who names them: management, then analysts, then the industry pack.

All text here is synthetic: short made-up filing, call and broker snippets for an invented company
("Northwind Tools", NWT) so no rule can lean on a real one."""

from __future__ import annotations

from typing import Any

from app.pages import stage2_business as page
from erw.agents import stage2_peers as pm
from erw.agents.stage2_packs import Pack
from erw.agents.stage2_research import Corpus, suggest_peers
from erw.agents.stage2_sources import UserDoc
from erw.domain.models import ClaimType
from erw.domain.stages.stage2_business import SourceRef
from erw.ingest.sec import SecClient

LISTED = [
    (1, "ALFA", "Alfa Design Corp"),
    (2, "BRVO", "Bravo Systems, Inc."),
    (3, "CHRL", "Charlie Cloud Inc"),
    (4, "DLTA", "Delta Works Holdings"),
    (5, "ECHO", "Echo Software Corp"),
    (6, "ARR", "Armour Residential REIT, Inc."),
    (7, "FOXT", "Foxtrot Foundry Ltd"),
    (8, "GOLF", "Golf Brokerage Group"),
    (9, "NWT", "Northwind Tools Inc"),
    (10, "PK1", "Packone Corp"),
    (11, "PK2", "Packtwo Corp"),
    (12, "PK3", "Packthree Corp"),
    (13, "GENA", "General Atlas Corp"),
    (14, "GENB", "General Borealis Corp"),
    (15, "SPRK", "Spark Aerospace Inc"),
]
ROWS = [{"cik_str": cik, "ticker": t, "title": name} for cik, t, name in LISTED]
PACK = Pack("toolmakers", "Toolmakers", (), (), (), (), sample_peers=("PK1", "PK2", "ALFA", "PK3", "NWT"))

BUSINESS = """Item 1. Business
Northwind Tools sells design software. Our Spark product line grew again this year. Spark is sold by
subscription to design teams. Most customers renew Spark every year. We launched Spark for schools in May.

COMPETITION

The markets for our products are intensely competitive. Our competitors include Alfa Design, Bravo
Systems and Zeta Labs. We rely on Foxtrot Foundry, our hosting vendor, to run our services.

HUMAN CAPITAL

We employ 900 people."""
RISK = "Competition from Charlie Cloud could reduce our prices. Our supply chain may be disrupted."


class _Client(SecClient):
    """An SecClient that serves SEC's ticker list from the rows above and nothing else."""


def _client(tmp_path) -> SecClient:
    import json

    def fetch(url: str, headers: dict[str, str]) -> bytes:
        assert "company_tickers" in url, url
        return json.dumps({str(i): r for i, r in enumerate(ROWS)}).encode()

    return SecClient(
        user_agent="test", cache_dir=tmp_path, min_interval=0, fetch=fetch, sleep=lambda _s: None
    )


def _corpus(docs: list[UserDoc] | None = None, business: str = BUSINESS, risk: str = RISK) -> Corpus:
    return Corpus(
        company="Northwind Tools Inc",
        cik="0000000009",
        tickers=["NWT"],
        filing_url="https://sec.test/nwt-10k.htm",
        filing_ref="10-K filed 2026-02-01",
        filing_date="2026-02-01",
        accession="0000000009-26-000001",
        parts={"business": business, "risk": risk, "mdna": ""},
        docs=docs or [],
    )


def _report(broker: str, when: str, *pages: str, scope: str = "") -> UserDoc:
    return UserDoc(
        f"doc_{broker[:3].lower()}{when[-2:]}",
        "document",
        f"{broker} ({when}): note.pdf",
        "\n\n".join(pages),
        "",
        "analyst_report",
        broker=broker,
        published=when,
        scope=scope,
        store_type="broker_report",
        pages=tuple(enumerate(pages, 1)),
    )


def _call(when: str, *pages: str) -> UserDoc:
    return UserDoc(
        "doc_call",
        "document",
        "Q3 call.pdf",
        "\n\n".join(pages),
        "",
        "earnings_call",
        published=when,
        store_type="earnings_call",
        pages=tuple(enumerate(pages, 1)),
    )


def _peers(props: list[Any]) -> list[dict[str, Any]]:
    return [p.proposed_value for p in props if p.target_path == "peers[]"]


def _src(quote: str = "q") -> SourceRef:
    return SourceRef(source_type="analyst_report", title="t", quote=quote)


def _passage(text: str, who: str = "analyst", label: str = "Broker A", **kw: Any) -> pm.Passage:
    return pm.Passage(text, lambda q, rel: _src(q), who, label, **kw)


# ------------------------------------------------------------------ names -> companies
def test_names_resolve_against_the_sec_list_and_aliases():
    book = pm.TickerBook(ROWS)
    assert book.find("Alfa Design").ticker == "ALFA"  # full name less "Corp"
    assert book.find("Bravo").ticker == "BRVO"  # first word of a longer name
    assert book.find("Bravo Systems, Inc.").ticker == "BRVO"
    assert book.find("Bravo's Studio").ticker == "BRVO"  # a product named with its owner
    assert book.find("Zeta Labs") is None  # not listed: private or foreign
    # two listed companies start with "General": a third name is neither of them
    assert book.find("General Atlantic") is None
    assert book.find("General Atlas").ticker == "GENA"
    # an ordinary word the text also uses in lower case needs the whole name
    assert book.find("Delta", common={"delta"}) is None
    assert book.find("Delta Works", common={"delta"}).ticker == "DLTA"
    # a brand whose registered name differs comes from the alias table; an unlisted one has no ticker
    private = book.find("OpenAI")
    assert private is not None and private.ticker == "" and private.name == "OpenAI"


def test_a_bare_ticker_counts_only_where_the_text_uses_it_as_one():
    book = pm.TickerBook(ROWS)
    assert book.find("ARR", ticker_ok=True) is None  # the metric, never Armour Residential
    assert book.find("CHRL") is None
    assert book.find("CHRL", ticker_ok=True).ticker == "CHRL"
    hits = pm.collect(
        [
            _passage("We lower our ARR estimates given competition in the core business."),
            _passage("Competition from Echo Software (ECHO) and CHRL is rising."),
        ],
        book,
    )
    assert set(hits) == {"ECHO", "CHRL"}


# ------------------------------------------------------------------ what a sentence says
def test_a_sentence_names_competitors_or_valuation_comps():
    rival = pm.mentions(_passage("We see competition from Alfa Design, Bravo and Zeta Labs."))
    assert {(m.name, m.relation, m.enumerated) for m in rival} >= {
        ("Alfa Design", "competitor", True),
        ("Bravo", "competitor", True),
        ("Zeta Labs", "competitor", True),
    }
    comps = pm.mentions(_passage("The stock trades at a discount to peers such as Charlie Cloud and Echo."))
    assert {(m.name, m.relation) for m in comps} == {
        ("Charlie Cloud", "valuation_comp"),
        ("Echo", "valuation_comp"),
    }
    # "vendors such as X" says nothing by itself; the heading before it makes it competitive
    plain = "Established vendors, including Charlie Cloud and Echo Software, keep investing."
    assert pm.mentions(_passage(plain)) == []
    assert pm.mentions(_passage(plain, context="Rising Competition from Established Vendors."))
    # a transcript roams between topics: there the cue must be in the sentence itself
    assert pm.mentions(_passage(plain, context="Rising competition.", strict=True)) == []
    # "competitive pay" is about wages, not rivals
    assert pm.mentions(_passage("We offer competitive pay; Echo Software is our payroll provider.")) == []


def test_suppliers_customers_and_partners_are_not_peers():
    book = pm.TickerBook(ROWS)
    hits = pm.collect(
        [
            _passage("Competition is intense; we rely on Foxtrot Foundry, our hosting vendor, for capacity."),
            _passage("Our partnership with Charlie Cloud helps us compete against Alfa Design."),
            _passage("Customers such as Delta Works also compete with us in some markets."),
        ],
        book,
    )
    assert "FOXT" not in hits and "CHRL" not in hits
    assert {"ALFA", "DLTA"} <= set(hits)  # a customer the text also calls a competitor stays


def test_private_names_are_kept_as_competitors_but_never_as_comps():
    book = pm.TickerBook(ROWS)
    hits = pm.collect(
        [
            _passage("We see competition from Zeta Labs/other private start ups."),
            _passage("It trades at a premium to peers such as Charlie Cloud and Yonder Labs on 6x sales."),
        ],
        book,
    )
    zeta = hits["name:zeta labs"]
    assert zeta.company.ticker == "" and zeta.relation == "competitor"
    assert "unlisted" in pm.reason(zeta) or "not SEC-listed" in pm.reason(zeta)
    assert "name:yonder labs" not in hits and hits["CHRL"].relation == "valuation_comp"
    assert not pm.usable_for_multiples({"ticker": "", "name": "Zeta Labs", "listed": False})
    assert pm.usable_for_multiples({"ticker": "CHRL"})


def test_the_companys_own_products_are_not_competitors():
    own = pm.own_vocabulary(BUSINESS)
    assert "spark" in own and "alfa design" not in own  # named in the Competition section: a rival
    book = pm.TickerBook(ROWS)
    text = "Competition is rising, but Spark and Bravo keep adding features."
    without = pm.collect([_passage(text)], book)
    assert "SPRK" in without  # "Spark" is also a listed company's first word
    hits = pm.collect([_passage(text)], book, own_terms=own)
    assert set(hits) == {"BRVO"}


def test_a_note_on_many_companies_counts_only_where_it_names_this_one():
    book = pm.TickerBook(ROWS)
    kw = {"needs_company": True}
    other = _passage("Echo Software faces competition from Delta Works in payroll.", **kw)
    ours = _passage("Northwind faces competition from Bravo Systems in design.", **kw)
    hits = pm.collect([other, ours], book, own_names={"northwind"}, own_tickers={"NWT"})
    assert set(hits) == {"BRVO"}
    # the broker that wrote the note is not a peer, whatever its page header says
    header = _passage(
        "Golf Brokerage Equity Research: competition from Alfa Design.", ignore=frozenset({"golf"})
    )
    assert set(pm.collect([header], book)) == {"ALFA"}


def test_comp_table_rows_are_valuation_comps():
    book = pm.TickerBook(ROWS)
    table = "\n".join(
        [
            "Exhibit 4 - Comparable companies, EV/Sales",
            "Company NTM EV/Sales",
            "Alfa Design Corp (ALFA) 6.1x 5.2x",
            "Bravo Systems, Inc. 4.0x 3.8x",
            "CHRL 9.9x 8.0x",
            "Peer average 6.7x",
        ]
    )
    found = pm.comp_tables(table, lambda n: book.find(n, frozenset(), True))
    assert [c.ticker for c in found[0]["companies"]] == ["ALFA", "BRVO", "CHRL"]
    # a sentence that mentions peers is not a table title, and a list without multiples is not a table
    assert (
        pm.comp_tables("valuation well below software peers,\nAlfa Design\nBravo Systems\nCHRL", book.find)
        == []
    )
    assert pm.comp_tables("Peer group\nAlfa Design\nBravo Systems\nCharlie Cloud", book.find) == []


def test_the_competition_section_is_found_whatever_the_headings_case():
    section = pm.competition_section(BUSINESS)
    assert section.startswith("COMPETITION") and "Zeta Labs" in section and "employ" not in section
    assert pm.competition_section("Item 1. Business\nWe make tools.\n\nProperties\n\nNone.") == ""


# ------------------------------------------------------------------ the ranking
def test_management_first_then_analysts_then_the_pack(tmp_path):
    docs = [
        _report("Broker A", "2026-09-10", "Risks: competition from Echo Software and Delta Works."),
        _report("Broker B", "2026-09-12", "Northwind could lose share to Delta Works over time."),
        _call("2026-09-09", "CFO: We compete with Charlie Cloud in the enterprise, and we keep winning."),
    ]
    notes: list[str] = []
    peers = _peers(suggest_peers(_client(tmp_path), _corpus(docs), PACK, set(), notes=notes))
    order = [p["ticker"] or p["name"] for p in peers]
    tiers = [p["tier"] for p in peers]
    # management's names first: the Competition section, then the risk factors and the call
    assert order[:4] == ["ALFA", "BRVO", "Zeta Labs", "CHRL"]
    assert tiers[:4] == ["management"] * 4
    # then analysts: two brokers name Delta Works, one names Echo
    assert order[4:6] == ["DLTA", "ECHO"] and tiers[4:6] == ["analyst", "analyst"]
    # five listed peers are named, so the pack's generic list is left out
    assert "pack" not in tiers and not {"PK1", "PK2", "PK3"} & set(order)
    assert "NWT" not in order and "FOXT" not in order  # never itself, never its supplier
    by = {p["ticker"] or p["name"]: p for p in peers}
    assert by["ALFA"]["named_by"] == ["10-K Item 1 Competition"]
    assert by["ALFA"]["relation"] == "competitor" and by["ALFA"]["listed"] is True
    assert by["CHRL"]["named_by"] == ["10-K Item 1A Risk Factors", "Earnings call 2026-09-09"]
    assert by["DLTA"]["named_by"] == ["Broker B (2026-09-12)", "Broker A (2026-09-10)"]
    assert (
        "2 analyst sources" in by["DLTA"]["reason"] and "Management does not name it" in by["DLTA"]["reason"]
    )
    zeta = by["Zeta Labs"]
    assert (
        zeta["ticker"] == ""
        and zeta["listed"] is False
        and "cannot give a valuation multiple" in zeta["reason"]
    )
    assert [p["priority"] for p in peers] == list(range(1, len(peers) + 1))
    assert notes and notes[0].startswith("Peers: 4 named by management, 2 by analysts")


def test_each_peer_carries_the_quote_document_and_page(tmp_path):
    docs = [_report("Broker A", "2026-09-10", "Summary page.", "Risks: competition from Echo Software.")]
    props = [
        p for p in suggest_peers(_client(tmp_path), _corpus(docs), PACK, set()) if p.target_path == "peers[]"
    ]
    by = {p.proposed_value["ticker"] or p.proposed_value["name"]: p for p in props}
    filing = by["ALFA"].proposed_value["sources"][0]
    assert filing["source_type"] == "10-K" and filing["locator"] == "Item 1. Business > Competition"
    assert "Alfa Design" in filing["quote"] and filing["url"].startswith("https://sec.test/")
    assert by["ALFA"].claim_type == ClaimType.REPORTED_FACT and by["ALFA"].confidence > by["ECHO"].confidence
    broker = by["ECHO"].proposed_value["sources"][0]
    assert broker["source_type"] == "analyst_report" and broker["title"].startswith("Broker A (2026-09-10)")
    assert broker["locator"] == "p. 2 · named as a competitor" and broker["published"] == "2026-09-10"
    assert by["ECHO"].claim_type == ClaimType.ANALYST_JUDGMENT
    assert by["ECHO"].evidence and "Echo Software" in by["ECHO"].evidence[0].quote


def test_more_brokers_and_newer_reports_rank_higher(tmp_path):
    docs = [
        _report("Broker A", "2024-01-10", "Competition from Echo Software is the main risk."),
        _report("Broker B", "2026-09-12", "Competition from Charlie Cloud is the main risk."),
        _report("Broker C", "2026-09-01", "We see competition from Delta Works and Charlie Cloud."),
    ]
    c = _corpus(docs, business="Item 1. Business\nWe make tools.", risk="")
    order = [p["ticker"] for p in _peers(suggest_peers(_client(tmp_path), c, PACK, set()))]
    assert order[:3] == ["CHRL", "DLTA", "ECHO"]  # two brokers; one recent broker; one old report
    assert pm.recency("2026-09-12", "2026-09-12") == 1.0 and pm.recency("2025-09-12", "2026-09-12") == 0.5


def test_a_question_on_the_call_is_the_analyst_not_management(tmp_path):
    docs = [_call("2026-09-09", "Analyst: How do you see competition from Echo Software next year?")]
    c = _corpus(docs, business="Item 1. Business\nWe make tools.", risk="")
    peer = _peers(suggest_peers(_client(tmp_path), c, PACK, set()))[0]
    assert peer["ticker"] == "ECHO" and peer["tier"] == "analyst"
    assert peer["named_by"] == ["Analyst question, earnings call 2026-09-09 (2026-09-09)"]


def test_the_pack_only_fills_gaps_and_says_it_is_generic(tmp_path):
    c = _corpus(business="Item 1. Business\nWe make tools.\n\nCompetition\n\nWe face many rivals.", risk="")
    notes: list[str] = []
    peers = _peers(suggest_peers(_client(tmp_path), c, PACK, set(), notes=notes))
    assert [p["ticker"] for p in peers] == ["PK1", "PK2", "ALFA", "PK3"]  # the pack, never the company itself
    assert all(p["tier"] == "pack" and p["reason"].startswith("Generic:") for p in peers)
    assert any("names no company" in n for n in notes) and any("No broker report" in n for n in notes)
    # with some peers named, the pack tops the list up to five listed peers and no further
    named = _corpus([_report("Broker A", "2026-09-10", "Competition from Echo Software and Delta Works.")])
    tiers = [p["tier"] for p in _peers(suggest_peers(_client(tmp_path), named, PACK, set()))]
    assert tiers.count("pack") == 0  # ALFA, BRVO, CHRL, DLTA, ECHO are named: five listed peers
    few = _corpus(
        business="Item 1. Business\nWe make tools.\n\nCompetition\n\nWe compete with Bravo Systems.", risk=""
    )
    got = _peers(suggest_peers(_client(tmp_path), few, PACK, set()))
    assert [p["tier"] for p in got] == ["management", "pack", "pack", "pack", "pack"]
    # without EDGAR nothing can be resolved: the pack alone, as before
    assert all(p["tier"] == "pack" for p in _peers(suggest_peers(None, _corpus(), PACK, set())))


def test_accepted_peers_are_kept_and_pack_only_ones_can_be_upgraded(tmp_path):
    old_pack = {  # as saved before the ranking existed: no tier, only the pack as its source
        "ticker": "ECHO",
        "origin": "suggested",
        "item_id": "s2_old",
        "reason": "Typical peer in the Toolmakers industry pack.",
        "sources": [{"source_type": "industry_pack", "title": "Industry pack: Toolmakers"}],
    }
    lonely = {**old_pack, "ticker": "PK2", "item_id": "s2_pk2"}
    chosen = {
        "ticker": "ALFA",
        "origin": "user",
        "item_id": "s2_alfa",
        "sources": [{"source_type": "analyst"}],
    }
    assert [pm.stored_tier(p) for p in (old_pack, lonely, chosen)] == ["pack", "pack", "user"]
    docs = [_report("Broker A", "2026-09-10", "Competition from Echo Software is rising.")]
    notes: list[str] = []
    existing = [old_pack, lonely, chosen]
    peers = _peers(
        suggest_peers(_client(tmp_path), _corpus(docs), PACK, {"ECHO", "PK2", "ALFA"}, existing, notes)
    )
    tickers = [p["ticker"] for p in peers]
    assert "ALFA" not in tickers and "PK2" not in tickers  # already in the set: never changed silently
    echo = next(p for p in peers if p["ticker"] == "ECHO")  # named now: offered again with its evidence
    assert echo["tier"] == "analyst" and echo["named_by"] == ["Broker A (2026-09-10)"]
    assert any(n.startswith("ECHO was in your peer set from the pack only") for n in notes)
    assert any(n.startswith("PK2 is in your peer set from the generic pack list only") for n in notes)
    # accepting it replaces the pack-only entry instead of listing the company twice
    merged = page.merge_duplicate_peers({"peers": [old_pack, lonely, chosen, echo]})
    assert [p["item_id"] for p in merged["peers"]] == ["s2_pk2", "s2_alfa", echo["item_id"]]
    same = {"peers": [lonely, chosen]}
    assert page.merge_duplicate_peers(same) is same


# ------------------------------------------------------------------ the page
def _text(node: Any) -> str:
    if node is None or isinstance(node, bool):
        return ""
    if isinstance(node, (str, int, float)):
        return str(node)
    if isinstance(node, (list, tuple)):
        return " ".join(_text(n) for n in node)
    return _text(getattr(node, "children", None))


def test_the_page_sorts_by_who_names_the_peer_and_flags_pack_only_ones(tmp_path):
    docs = [_report("Broker A", "2026-09-10", "Competition from Echo Software and Zeta Labs is rising.")]
    props = [
        p for p in suggest_peers(_client(tmp_path), _corpus(docs), PACK, set()) if p.target_path == "peers[]"
    ]
    pending = [p.model_dump(mode="json") for p in reversed(props)]  # stored in any order
    sap_like = {
        "ticker": "PK3",
        "origin": "suggested",
        "item_id": "s2_pk3",
        "reason": "Typical peer in the Toolmakers industry pack.",
        "sources": [{"source_type": "industry_pack", "title": "Industry pack: Toolmakers"}],
    }
    mine = {"ticker": "GOLF", "origin": "user", "item_id": "s2_golf", "sources": []}
    entries = page.section_entries({"peers": [sap_like, mine]}, pending, "peers")
    assert [e["status"] for e in entries[:2]] == ["accepted", "accepted"]
    assert [e["item"]["ticker"] for e in entries[:2]] == ["GOLF", "PK3"]  # the pack-only peer last
    tiers = [pm.stored_tier(e["item"]) for e in entries[2:]]
    assert tiers == sorted(tiers, key=lambda t: page.PEER_ORDER[t]) and tiers[0] == "management"
    rows = {page.item_name("peers", e["item"]): _text(page._item_row("peers", e)) for e in entries}
    assert "Pack only" in rows["PK3"] and "not named by management or by an analyst" in rows["PK3"]
    assert "Your pick" in rows["GOLF"] and "Pack only" not in rows["GOLF"]
    alfa = rows["ALFA · Alfa Design Corp"]
    assert "Management" in alfa and "Business competitor" in alfa and "10-K Item 1 Competition" in alfa
    zeta = rows["Zeta Labs"]  # a private competitor: no ticker, flagged
    assert "No financial data: not used in valuation comps" in zeta and "Named by:" in zeta


def test_suggest_withdraws_waiting_generic_pack_peers():
    pack = [{"source_type": "industry_pack"}]

    def waiting(pid: str, path: str, value: dict[str, Any], agent: str = "stage2-research", decision=None):
        return {
            "proposal_id": pid,
            "agent_id": agent,
            "target_path": path,
            "decision": decision,
            "proposed_value": value,
        }

    proposals = [
        waiting("p1", "peers[]", {"ticker": "PK1", "sources": pack}),
        waiting(
            "p2",
            "peers[]",
            {"ticker": "ECHO", "tier": "analyst", "sources": [{"source_type": "analyst_report"}]},
        ),
        waiting("p3", "peers[]", {"ticker": "PK2", "sources": pack}, decision="rejected"),
        waiting("p4", "kpis[]", {"name": "Seats", "sources": pack}),
        # the industry fit's starter peers for a segment are another agent's: left for the analyst
        waiting("p5", "peers[]", {"ticker": "PK3", "tier": "pack", "sources": pack}, agent="industry-fit"),
    ]
    assert page.stale_pack_proposals(proposals) == ["p1"]


# ------------------------------------------------------------------ when SEC's list cannot be read
def _search_client(tmp_path, found: dict[str, tuple[str, str, str]]) -> tuple[SecClient, list[str]]:
    """EDGAR answers the company search but refuses the ticker list (403 without a contact address)."""
    import json
    import urllib.parse

    from erw.ingest.sec import SecError

    asked: list[str] = []

    def fetch(url: str, headers: dict[str, str]) -> bytes:
        if "company_tickers" in url:
            raise SecError("SEC returned HTTP 403")
        q = urllib.parse.unquote(url.split("keysTyped=")[1]).lower()
        asked.append(q)
        hit = found.get(q)
        hits = [{"_id": hit[0], "_source": {"entity": hit[1], "tickers": hit[2]}}] if hit else []
        return json.dumps({"hits": {"hits": hits}}).encode()

    client = SecClient(user_agent="t", cache_dir=tmp_path, min_interval=0, fetch=fetch, sleep=lambda _s: None)
    return client, asked


def test_without_the_ticker_list_the_same_guards_hold(tmp_path):
    found = {
        "arr": ("0000000006", "Armour Residential REIT, Inc. (ARR)", "ARR"),
        "echo software": ("0000000005", "Echo Software Corp (ECHO)", "ECHO"),
    }
    client, asked = _search_client(tmp_path, found)
    docs = [
        _report(
            "Broker A",
            "2026-09-10",
            "Cutting our ARR estimates on competitive pressure. CIO Survey Update shows competition.",
            "Risks: competition from Echo Software, Zeta Labs and Google is rising.",
        )
    ]
    notes: list[str] = []
    c = _corpus(docs, business="Item 1. Business\nWe make tools.", risk="")
    peers = _peers(suggest_peers(client, c, PACK, set(), notes=notes))
    by = {p["ticker"] or p["name"]: p for p in peers}
    assert "ARR" not in by and "arr" not in asked  # the metric is never searched for, let alone a peer
    assert by["ECHO"]["tier"] == "analyst"
    # a brand in the alias table resolves without the list, with its ticker: not "private"
    assert by["GOOGL"]["listed"] is True and by["GOOGL"]["tier"] == "analyst"
    # "not found by a search" does not mean "private": the name is dropped, not flagged unlisted
    assert "Zeta Labs" not in by and all(p["ticker"] for p in peers)
    assert len({p["ticker"] for p in peers}) == len(peers)  # nobody twice
    assert any(n.startswith("Warning: SEC's list of listed companies could not be read") for n in notes)


def test_the_same_peer_proposed_again_is_recognised(tmp_path):
    from erw.services.agent_runs import value_key

    docs = [_report("Broker A", "2026-09-10", "Competition from Echo Software and Zeta Labs is rising.")]
    c = _corpus(docs, business="Item 1. Business\nWe make tools.", risk="")
    first = _peers(suggest_peers(_client(tmp_path), c, PACK, set()))
    again = _peers(suggest_peers(_client(tmp_path), c, PACK, set()))
    assert first[0]["item_id"] != again[0]["item_id"]  # ids are new on every run
    assert [value_key(p) for p in first] == [value_key(p) for p in again]  # so a rejection is remembered
    # an accepted peer is not offered again, listed or private
    zeta = next(p for p in first if p["name"] == "Zeta Labs")
    echo = next(p for p in first if p["ticker"] == "ECHO")
    later = _peers(suggest_peers(_client(tmp_path), c, PACK, {"ECHO"}, existing=[zeta, echo]))
    assert not {p["ticker"] or p["name"] for p in later} & {"ECHO", "Zeta Labs"}
