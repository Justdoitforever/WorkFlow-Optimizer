"""ESG and governance: the filing readers, the Stage 2 agent (offline EDGAR fixtures), materiality from the
industry library, and the failures that must give no facts."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from erw.agents.base import AgentContext
from erw.agents.stage2_esg import EsgAgent
from erw.domain.models import StageId, StageInput
from erw.domain.stages.stage2_business import BusinessView, esg_summary
from erw.ingest import industry_library as lib
from erw.ingest.sec import SecError
from erw.services import esg_governance as eg
from erw.services.report_draft.sources import tenk_parts

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "esg"
PROXY = (FIX / "proxy.txt").read_text(encoding="utf-8")
VOTE = (FIX / "vote_8k.txt").read_text(encoding="utf-8")
TENK = (FIX / "tenk.txt").read_text(encoding="utf-8")
FACTS = json.loads((FIX / "companyfacts_ecd.json").read_text(encoding="utf-8"))
NAMES = ["ACME", "Acme Software", "Acme"]


def by_topic(findings: list[eg.Finding]) -> dict[str, eg.Finding]:
    return {f.topic: f for f in findings}


# ------------------------------------------------------------------ proxy statement
def test_proxy_reads_the_board_pay_and_ownership():
    r = eg.proxy(PROXY, NAMES, "proxy statement (DEF 14A filed 2026-03-01)")
    f = by_topic(r.findings)
    assert f["board_independence"].extra == {"independent": 8, "board": 9}
    assert f["board_leadership"].extra == {"kind": "combined", "lead": True}
    assert f["board_tenure"].value == 7.5
    assert f["committees"].extra["committees"] == [
        "Audit Committee",
        "Compensation Committee",
        "Nominating and Governance Committee",
    ]
    assert f["pay_mix"].value == 0.92
    assert f["pay_measures"].extra["measures"] == ["Revenue", "Non-GAAP Operating Margin", "Relative TSR"]
    assert f["pay_ratio"].value == 180
    holders = f["major_holders"].extra["holders"]
    assert [h["name"] for h in holders] == ["Big Index Fund Group", "Large Asset Management, Inc."]
    assert holders[0]["pct"] == 9.1
    assert "less than 1%" in f["insider_ownership"].text
    assert f["control"].extra == {"dual_class": False}
    assert f["related_party"].value == 0
    assert all(x.pillar == eg.G for x in r.findings)
    assert all(x.quote for x in r.findings)  # each fact keeps the filing's words for its citation


def test_a_directors_other_company_is_not_the_companys_leadership():
    text = (
        "Ms. Jane Roe served as Chairman and Chief Executive Officer of Other Industries Corp. from 2010 to "
        "2018.\nMr. Smith is Chairman and CEO of Faraway Holdings.\n"
    )
    r = eg.proxy(text, NAMES, "proxy")
    assert "board_leadership" not in by_topic(r.findings)
    assert "board leadership structure (proxy)" in r.not_found


def test_a_non_executive_chair_is_a_split_role():
    text = (
        "Currently the positions of Chairman and Chief Executive Officer are filled separately.\n"
        "Our non-executive Chairman presides over executive sessions.\n"
    )
    f = by_topic(eg.proxy(text, NAMES, "proxy").findings)
    assert f["board_leadership"].extra["kind"] == "split"


def test_what_the_proxy_does_not_state_is_listed_not_invented():
    r = eg.proxy("Annual meeting of stockholders.\nPlease vote.\n", NAMES, "proxy statement (DEF 14A)")
    assert r.findings == []
    assert "board independence count (proxy statement (DEF 14A))" in r.not_found
    assert any(n.startswith("5% holders") for n in r.not_found)
    assert any(n.startswith("the CEO pay ratio") for n in r.not_found)


def test_except_as_discussed_is_not_a_statement_of_no_transactions():
    text = (
        "Transactions with Related Persons\n"
        "Except as discussed below, there were no transactions with related persons since the beginning of "
        "fiscal 2026. The son of our CEO is employed by the Company with annual pay of $250,000.\n"
    )
    f = by_topic(eg.proxy(text, NAMES, "proxy").findings)
    assert f["related_party"].value == 1


# ------------------------------------------------------------------ 8-K Item 5.07
def test_say_on_pay_is_read_from_the_vote_table_not_the_frequency_vote():
    f = eg.vote_8k(VOTE)
    assert f is not None and f.topic == "say_on_pay"
    assert f.extra == {"for": 180_000_000, "against": 118_000_000, "abstain": 2_000_000}
    assert round(f.value or 0, 3) == 0.6


def test_labelled_vote_lines_stop_at_the_next_proposal():
    text = (
        "2. Stockholders approved, on an advisory basis, the compensation of our named executive officers.\n"
        "Number of shares For1,500,000\nNumber of shares Against500,000\nNumber of shares Abstaining79,128\n"
        "3. Stockholders ratified the auditor.\nNumber of shares For9,999,999\n"
    )
    f = eg.vote_8k(text)
    assert f is not None and f.extra == {"for": 1_500_000, "against": 500_000, "abstain": 79_128}


def test_glued_numbers_split_only_when_unambiguous():
    assert eg.split_glued("148,837,167144,993,886687,68941,927,404") == [
        148_837_167,
        144_993_886,
        687_689,
        41_927_404,
    ]
    assert eg.split_glued("500144,993") is None  # a number under 1,000 first: cannot be split safely
    assert eg.vote_8k("3. Advisory vote on executive compensation.\nForAgainst\n500144,993\n") is None


# ------------------------------------------------------------------ 10-K
def test_tenk_reads_people_auditor_cyber_and_legal():
    topics = lib.esg_topics()
    r = eg.tenk(TENK, tenk_parts(TENK), "Acme", "10-K filed 2026-02-20", topics)
    f = by_topic(r.findings)
    assert f["human_capital"].value == 12_500
    assert "7.5%" in f["human_capital_turnover"].text
    assert f["auditor"].extra == {"firm": "Example Audit Partners LLP", "since": 1999}
    assert "Chief Information Security Officer" in f["cyber_governance"].text
    # Item 3 only points to a note: the note's statement is used
    assert "class action" in f["legal"].text
    assert f["data_privacy_security"].pillar == eg.S
    assert f["ghg_emissions"].pillar == eg.E
    assert "Acme" in f["human_capital"].text and "we employed" not in f["human_capital"].text


# ------------------------------------------------------------------ XBRL pay versus performance
def test_pay_versus_performance_from_companyfacts():
    found, meta = eg.pay_vs_performance(FACTS)
    f = by_topic(found)
    assert f["ceo_pay"].value == 35_000_000 and "$35.0 million" in f["ceo_pay"].text
    al = f["pay_alignment"].extra
    assert round(al["cap_change"], 3) == -0.667 and round(al["tsr_change"], 3) == 0.2
    assert al["peer_tsr"] == 160.0
    assert meta["accn"] == "0001999999-26-000010"
    assert eg.pay_vs_performance({"facts": {"us-gaap": {}}}) == ([], {})


def test_assessment_states_its_thresholds():
    items = [
        {"topic": "board_independence", "value": 8 / 9},
        {"topic": "board_leadership", "extra": {"kind": "combined", "lead": True}},
        {"topic": "say_on_pay", "value": 0.6},
        {"topic": "control", "extra": {"dual_class": False}},
        {"topic": "auditor", "extra": {"since": 1999}},
        {"topic": "pay_alignment", "extra": {"cap_change": -0.67, "tsr_change": 0.2}},
    ]
    a = eg.assess(items, 2026)
    assert any("independent board (89%" in s for s in a.strengths)
    assert any("one share, one vote" == s for s in a.strengths)
    assert any("say-on-pay vote, below the 70%" in s for s in a.concerns)
    assert any("long-serving auditor (27 years" in s for s in a.concerns)
    assert any("moved against shareholder returns" in s for s in a.concerns)
    assert eg.assess([], 2026).strengths == [] and eg.assess([], 2026).concerns == []


# ------------------------------------------------------------------ industry library
def test_every_industry_has_material_topics_from_the_catalogue():
    topics = lib.esg_topics()
    assert all(t["pillar"] in ("E", "S", "G") and t["words"] for t in topics.values())
    for m in lib.modules():
        mat = lib.esg_material(m.id)
        assert mat, m.id
        assert all(x["topic"] in topics and x["why"] for x in mat), m.id
    assert lib.esg_material("no_such_module") == lib.esg_material(lib.GENERIC_ID)
    # what is material differs by industry: emissions for utilities, privacy for software, conduct for banks
    assert "ghg_emissions" in {x["topic"] for x in lib.esg_material("utilities")}
    assert "data_privacy_security" in {x["topic"] for x in lib.esg_material("software_saas")}
    assert "ghg_emissions" not in {x["topic"] for x in lib.esg_material("software_saas")}
    assert "customer_conduct" in {x["topic"] for x in lib.esg_material("banks")}


# ------------------------------------------------------------------ the Stage 2 agent (offline EDGAR)
ACC = {"proxy": "0001999999-26-000010", "vote": "0001999999-26-000020", "tenk": "0001999999-26-000005"}


def client(tmp_path: Any, *, cached: bool = True, facts: Any = FACTS, sic: str = "7372") -> Any:
    sec = tmp_path / "sec"
    sec.mkdir(parents=True, exist_ok=True)
    if cached:  # filing_text reads the cache first: these are the documents EDGAR would serve
        (sec / f"doc_{ACC['proxy']}.txt").write_text(PROXY, encoding="utf-8")
        (sec / f"doc_{ACC['vote']}.txt").write_text(VOTE, encoding="utf-8")
        (sec / f"doc_{ACC['tenk']}.txt").write_text(TENK, encoding="utf-8")

    def fail_fetch(*_a: Any) -> bytes:
        raise SecError("HTTP 403 (no contact in the User-Agent)")

    def companyfacts(_cik: str) -> Any:
        if isinstance(facts, Exception):
            raise facts
        return facts

    return SimpleNamespace(
        resolve=lambda q: SimpleNamespace(cik="1999999"),
        submissions=lambda cik: {
            "cik": "1999999",
            "name": "Acme Software Inc.",
            "sic": sic,
            "filings": {
                "recent": {
                    "form": ["8-K", "DEF 14A", "10-K"],
                    "accessionNumber": [ACC["vote"], ACC["proxy"], ACC["tenk"]],
                    "filingDate": ["2026-05-01", "2026-03-01", "2026-02-20"],
                    "primaryDocument": ["vote.htm", "def14a.htm", "10k.htm"],
                    "items": ["5.07", "", ""],
                }
            },
        },
        companyfacts=companyfacts,
        cache_dir=tmp_path,
        _lock=threading.Lock(),
        min_interval=0.0,
        clock=lambda: 0.0,
        _last_call=0.0,
        sleep=lambda s: None,
        user_agent="test",
        fetch=fail_fetch,
    )


BRIEF = {"company": {"ticker": "ACME", "name": "Acme Software Inc."}}


def run(tmp_path: Any, payload: dict[str, Any] | None = None, **kw: Any) -> tuple[list[Any], list[str]]:
    notes: list[str] = []
    props = EsgAgent(client(tmp_path, **kw)).run(BRIEF, payload or {}, notes)
    return props, notes


def test_agent_proposes_cited_esg_items_marked_material_for_the_industry(tmp_path):
    props, notes = run(tmp_path)
    items = [p.proposed_value for p in props]
    assert all(p.target_path == "esg_items[]" for p in props)
    by = {i["topic"]: i for i in items}
    # governance from the proxy, the vote and XBRL; social from the 10-K
    for t in ("board_independence", "say_on_pay", "pay_alignment", "auditor", "cyber_governance"):
        assert by[t]["pillar"] == "G" and by[t]["material"], t
    assert by["say_on_pay"]["sources"][0]["source_type"] == "8-K"
    assert by["board_independence"]["sources"][0]["url"].endswith("def14a.htm")
    assert by["board_independence"]["sources"][0]["quote"]
    assert by["pay_alignment"]["sources"][0]["source_type"] == "xbrl"
    assert by["data_privacy_security"]["material"] and "Software" in by["data_privacy_security"]["why"]
    # emissions are not material for software in the library: left out, and the notes say so and why
    assert "ghg_emissions" not in by
    assert any("left out" in n and "Greenhouse gas emissions" in n for n in notes)
    BusinessView.model_validate({"esg_items": items})  # every item fits the Stage 2 model


def test_the_same_filings_for_a_utility_keep_emissions(tmp_path):
    props, _ = run(tmp_path, sic="4911")
    by = {p.proposed_value["topic"]: p.proposed_value for p in props}
    assert by["ghg_emissions"]["material"] and by["ghg_emissions"]["pillar"] == "E"


def test_items_already_accepted_are_not_proposed_again(tmp_path):
    first, _ = run(tmp_path)
    have = {"esg_items": [p.proposed_value for p in first]}
    again, _ = run(tmp_path, payload=have)
    assert again == []


def test_edgar_unreachable_gives_no_facts_and_says_so(tmp_path):
    def boom(_q: str) -> Any:
        raise SecError("HTTP 503")

    c = client(tmp_path)
    c.resolve = boom
    notes: list[str] = []
    assert EsgAgent(c).run(BRIEF, {}, notes) == []
    assert any("could not reach SEC EDGAR" in n and "HTTP 503" in n for n in notes)


def test_unreadable_documents_give_no_facts_from_them(tmp_path):
    props, notes = run(tmp_path, cached=False, facts=SecError("HTTP 403"))
    assert props == []  # nothing from the proxy, the 8-K, the 10-K or XBRL
    assert any("could not read the proxy statement" in n and "403" in n for n in notes)
    assert any("could not read the 10-K" in n for n in notes)
    assert any("could not read SEC companyfacts" in n for n in notes)
    assert not any("does not" in n and "company" in n for n in notes)  # no claim about the company


def test_agent_runs_inside_stage2(tmp_path):
    ctx = AgentContext("r1", StageId.BUSINESS, StageInput(inherited={StageId.BRIEF.key: BRIEF}))
    props = EsgAgent(client(tmp_path)).propose(ctx)
    assert props and any("left out" in n for n in ctx.notes)


# ------------------------------------------------------------------ Stage 2 summary (rubric, Stage 6)
def test_esg_summary_prefers_the_analysts_words_then_the_accepted_items():
    items = [
        {
            "name": "Board independence",
            "pillar": "G",
            "detail": "8 of the 9 director nominees are independent.",
        },
        {"name": "Headcount", "pillar": "S", "topic_label": "Human capital", "detail": "x", "material": True},
        {"name": "Water", "pillar": "E", "topic_label": "Water and waste", "detail": "y", "material": False},
    ]
    s = esg_summary({"esg_items": items})
    assert s["esg_material"] == ["Human capital"]
    assert "8 of the 9" in s["mgmt_governance"]
    typed = esg_summary({"esg_items": items, "esg_material": ["Emissions"], "mgmt_governance": "Mine."})
    assert typed == {"esg_material": ["Emissions"], "mgmt_governance": "Mine."}
