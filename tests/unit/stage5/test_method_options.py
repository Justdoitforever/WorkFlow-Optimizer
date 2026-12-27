"""Valuation method options: the methods the uploaded broker reports use (every one a sentence names), the
reasoning for each, fairness-opinion research on SEC EDGAR (stub client, saved filing excerpts, failure
paths that propose nothing), the agent's proposals and the page's choose buttons."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.pages import stage5_valuation as page
from erw.agents.base import AgentContext
from erw.agents.stage5_valuation import method_proposals, method_research_proposals
from erw.domain.models import ClaimType, StageId, StageInput
from erw.engine import method_options as mo
from erw.engine import methods as mt
from erw.ingest import fairness_opinions as fo
from erw.ingest.sec import SecClient, SecError
from tests.unit.stage5.saas_fixture import business, forecast

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec"
TODAY = date(2026, 12, 26)

# the four broker calls of an uploaded set (as research_docs.broker_views returns them, newest first)
VIEWS = [
    {
        "broker": "Wells Fargo",
        "report_date": "2026-12-11",
        "rating": "Overweight",
        "price_target": 420.0,
        "valuation_method": "P/E",
        "multiple": 8.0,
        "multiple_basis": "CY27E EPS",
        "page": 1,
        "doc_id": "d1",
        "doc_title": "WF ADBE",
        "quote": "Our $420 PT is based on ~N8x CY27E P/E, & EV/FCF, which we believe is reasonable given the "
        "durable cash generation.",
    },
    {
        "broker": "Deutsche Bank",
        "report_date": "2026-12-11",
        "valuation_method": "DCF",
        "wacc": 0.12,
        "page": 3,
        "doc_id": "d2",
        "quote": "Our price target is derived from a DCF using a 12% WACC and 3% terminal growth.",
    },
    {
        "broker": "J.P. Morgan",
        "report_date": "2026-12-10",
        "valuation_method": "EV/FCF",
        "multiple": None,
        "multiple_basis": "CY2028E FCF",
        "page": 2,
        "doc_id": "d3",
        "quote": "Our Dec-27 price target is based on EV/uFCF on CY28E.",
    },
    {
        "broker": "UBS",
        "report_date": "2026-12-09",
        "valuation_method": "EV/FCF",
        "multiple": 7.0,
        "multiple_basis": "CY2028E FCF",
        "page": 1,
        "doc_id": "d4",
        "quote": "PT based on 7x CY28E FCF, a discount to peers to reflect slower growth.",
    },
    {  # an older report of a broker already listed: the newest call counts
        "broker": "UBS",
        "report_date": "2026-09-01",
        "valuation_method": "P/E",
        "multiple": 20.0,
        "quote": "PT on 20x P/E.",
    },
]


# ------------------------------------------------------------------ broker reports
def test_every_method_a_valuation_sentence_names_is_found() -> None:
    assert mo.find_methods("based on ~8x CY27E P/E, & EV/FCF") == ["pe", "ev_fcf"]
    assert mo.find_methods("a 12x EV/EBITDA multiple") == ["ev_ebitda"]
    assert "dcf" in mo.find_methods("DCF + EV/FCF")
    assert mo.find_methods("strong quarter, raising estimates") == []


def test_broker_entries_one_per_broker_and_method_with_the_multiple_on_its_own_method() -> None:
    rows = mo.broker_entries(VIEWS)
    wf = [r for r in rows if r["broker"] == "Wells Fargo"]
    assert [r["method"] for r in wf] == ["pe", "ev_fcf"]
    assert wf[0]["multiple"] == 8.0 and wf[1]["multiple"] is None  # 8x belongs to the P/E only
    assert "N8x" in wf[0]["multiple_check"]  # scanned text: the digit before 8x may be lost
    assert "reasonable given the durable cash generation" in wf[0]["stated_reason"]
    ubs = [r for r in rows if r["broker"] == "UBS"]
    assert [(r["method"], r["multiple"]) for r in ubs] == [("ev_fcf", 7.0)]  # the September P/E is older
    assert "to reflect slower growth" in ubs[0]["stated_reason"]
    db = next(r for r in rows if r["broker"] == "Deutsche Bank")
    assert db["method"] == "dcf" and db["wacc"] == 0.12


def test_the_brokers_most_used_multiple_method_is_recommended_ties_go_to_the_industry_rule() -> None:
    rule = mt.choose(mt.facts_from(business("adbe"), forecast("adbe"))).as_dict()
    pick, why = mo.recommend_primary(VIEWS, rule) or ("", "")
    assert pick == "ev_fcf" and "3 of 4" in why and "UBS" in why
    tie = [VIEWS[0] | {"quote": "P/E"}, VIEWS[3]]  # one P/E, one EV/FCF
    assert mo.recommend_primary(tie, {"primary": {"method": "pe"}})[0] == "pe"  # type: ignore[index]
    assert mo.recommend_primary(tie, {"primary": {"method": "ev_fcf"}})[0] == "ev_fcf"  # type: ignore[index]
    assert mo.recommend_primary([], rule) is None
    # a method the industry rule excludes is never recommended
    assert mo.recommend_primary([VIEWS[0] | {"quote": ""}], {"excluded": [{"method": "pe"}]}) is None


def test_options_carry_sources_reasoning_and_this_companys_figures() -> None:
    opts = mo.options(VIEWS, None, business("adbe"), forecast("adbe"))
    assert opts[0]["method"] == "ev_fcf" and opts[0]["n_brokers"] == 3
    ev = opts[0]
    assert ev["why"] and ev["cautions"] and ev["applies"]
    assert any("Free cash flow margin" in line for line in ev["for_company"])
    pe = next(o for o in opts if o["method"] == "pe")
    assert any("Forward GAAP net income" in line for line in pe["for_company"])
    assert {e["broker"] for e in pe["brokers"]} == {"Wells Fargo"}


def test_a_method_that_does_not_fit_the_company_says_why() -> None:
    m = mo.company_metrics(business("adbe"), forecast("adbe"))
    pb = mo.reasoning("p_b", m)
    assert not pb["applies"] and pb["not_applicable"]
    m_loss = {**m, "fwd_net_income": -50.0}
    assert "negative" in mo.reasoning("pe", m_loss)["not_applicable"]
    assert "One reportable segment" in mo.reasoning("sotp", {**m, "segments": ["All"]})["not_applicable"]


def test_choosing_a_primary_keeps_the_old_one_as_a_cross_check_and_marks_the_override() -> None:
    old = {"label": "Mature software", "primary": {"method": "pe", "label": "P/E", "reason": "x"}}
    new = mo.with_primary(old, "ev_fcf", "brokers")
    assert new["primary"]["method"] == "ev_fcf" and new["analyst_override"] is True
    assert new["cross_checks"][0]["method"] == "pe"
    cross = mo.with_cross_check(new, "dcf", "brokers")
    assert [c["method"] for c in cross["cross_checks"]] == ["pe", "dcf"]
    assert mo.with_cross_check(new, "ev_fcf", "x")["cross_checks"] == new["cross_checks"]  # already primary


# ------------------------------------------------------------------ fairness opinions
def _doc(name: str) -> str:
    return fo.text_of((FIX / name).read_bytes())


def test_fairness_opinion_analyses_with_multiples_ranges_and_dcf_inputs() -> None:
    a = {x["heading"]: x for x in fo.analyses(_doc("fairness_smartsheet.htm"))}
    assert set(a) == {
        "Discounted Cash Flow Analysis",
        "Selected Companies Analysis",
        "Selected Transactions Analysis",
    }
    assert all(x["advisor"] == "Qatalyst Partners" for x in a.values())
    comps = {m["method"]: m for m in a["Selected Companies Analysis"]["multiples"]}
    assert comps["ev_sales"]["range"] == [3.5, 6.0] and comps["ev_fcf"]["range"] == [18.0, 27.0]
    assert a["Discounted Cash Flow Analysis"]["details"]["discount_rate"] == [0.115, 0.13]
    assert a["Discounted Cash Flow Analysis"]["details"]["terminal_growth"] == [0.025, 0.045]
    assert a["Selected Transactions Analysis"]["method"] == "precedent_transactions"

    b = {x["heading"]: x for x in fo.analyses(_doc("fairness_confluent.htm"))}
    assert b["Public Trading Comparables Analysis"]["multiples"][0]["range"] == [5.0, 7.0]
    dcf = b["Discounted Cash Flow Analysis"]
    assert dcf["advisor"] == "Morgan Stanley" and "stock-based compensation" in dcf["details"]["sbc"]
    assert dcf["details"]["terminal_multiple"] == [12.5, 17.5]


def test_the_adviser_is_named_without_a_leading_clause() -> None:
    assert fo._advisor("Using the Forecasts, Tidal Partners performed a discounted cash flow analysis.") == (
        "Tidal Partners"
    )
    assert fo._advisor("Qatalyst Partners reviewed and compared selected financial information.") == (
        "Qatalyst Partners"
    )
    assert fo._advisor("The following table summarizes the analyses performed.") == ""
    assert fo._advisor("Kroll noted that while it considered the transactions, none was comparable.") == ""


def _hit(adsh: str, file: str, cik: str, name: str, form: str = "DEFM14A", ftype: str = "") -> dict[str, Any]:
    return {
        "_id": f"{adsh}:{file}",
        "_source": {
            "ciks": [cik],
            "display_names": [f"{name} (CIK {cik})"],
            "file_date": "2024-11-04",
            "form": form,
            "file_type": ftype or form,
            "sics": ["7372"],
        },
    }


SEARCH = {
    "hits": {
        "hits": [
            _hit("0001-24-000001", "smar.htm", "0001366561", "Smartsheet Inc.  (SMAR)"),
            _hit("0001-24-000001", "ex99.htm", "0001366561", "Smartsheet Inc.", ftype="EX-99.1"),
            _hit("0002-25-000002", "spac.htm", "0001999999", "Example Acquisition Corp"),
            _hit("0003-25-000003", "cflt.htm", "0001699838", "Confluent, Inc.  (CFLT)", form="SC 14D9"),
        ]
    }
}
SPAC_DOC = b"<p>Example Acquisition Corp is a blank check company.</p><p>Discounted Cash Flow Analysis</p>"


class FakeSec:
    def __init__(self, *, down: bool = False, bad_doc: str = "") -> None:
        self.urls: list[str] = []
        self.down, self.bad_doc = down, bad_doc

    def __call__(self, url: str, headers: dict[str, str]) -> bytes:
        self.urls.append(url)
        if self.down:
            raise SecError("SEC request failed: HTTP Error 403: Forbidden")
        if url.startswith(fo.FTS_URL):
            data = SEARCH if "entityName=0001699838" in url or "sics=" in url else {"hits": {"hits": []}}
            return json.dumps(data).encode()
        if self.bad_doc and url.endswith(self.bad_doc):
            raise SecError("SEC request failed: timed out")
        name = url.rsplit("/", 1)[-1]
        return {
            "smar.htm": (FIX / "fairness_smartsheet.htm").read_bytes(),
            "cflt.htm": (FIX / "fairness_confluent.htm").read_bytes(),
            "spac.htm": SPAC_DOC,
        }[name]


def client(tmp_path: Path, fetch: FakeSec) -> SecClient:
    return SecClient("test", tmp_path, min_interval=0, fetch=fetch, sleep=lambda s: None)


def test_research_reads_peers_first_skips_spacs_and_exhibits_and_cites_each_filing(tmp_path) -> None:
    fake = FakeSec()
    res = fo.research(
        client(tmp_path, fake), sic="7372", peers=[{"ticker": "CFLT", "cik": "1699838"}], today=TODAY
    )
    assert "error" not in res
    names = [f["company"] for f in res["filings"]]
    assert names[0].startswith("Confluent") and res["filings"][0]["peer"] is True  # the peer comes first
    assert any(n.startswith("Smartsheet") for n in names)
    assert not any("ex99" in f["url"] for f in res["filings"])  # exhibits are not the main document
    assert [s["why"] for s in res["skipped"]] == ["a SPAC merger: a private target valued on its projections"]
    url = res["filings"][0]["url"]
    assert url == "https://www.sec.gov/Archives/edgar/data/1699838/000325000003/cflt.htm"
    assert {r["method"] for r in res["summary"]} >= {"ev_sales", "dcf", "precedent_transactions"}
    assert "control premium" in res["note"]
    # filings do not change: a second run reads the cache, not EDGAR, for the documents
    n = len([u for u in fake.urls if "Archives" in u])
    fo.research(client(tmp_path, fake), sic="7372", peers=[{"ticker": "CFLT", "cik": "1699838"}], today=TODAY)
    assert len([u for u in fake.urls if "Archives" in u]) == n


def test_research_when_edgar_cannot_be_read_returns_the_error_and_no_filings(tmp_path) -> None:
    res = fo.research(client(tmp_path, FakeSec(down=True)), sic="7372", peers=[], today=TODAY)
    assert res.get("filings") is None and "403" in res["error"] and "SEC EDGAR" in res["source"]


def test_another_industrys_cached_answer_is_an_error_not_this_industrys_filings(tmp_path) -> None:
    """EDGAR's search can answer a SIC search with another code's cached filings: none of them is used."""
    res = fo.research(client(tmp_path, FakeSec()), sic="6021", peers=[], today=TODAY)
    assert res.get("filings") is None and "another industry" in res["error"] and "7372" in res["error"]
    assert not list((tmp_path / "sec").glob("fts_*.json"))  # the wrong answer is not cached
    # each SIC code asks with its own dates, so EDGAR cannot serve one code's answer for another
    assert fo.search_params(TODAY, sic="6021")["startdt"] != fo.search_params(TODAY, sic="7372")["startdt"]


def test_a_peer_search_keeps_only_that_companys_filings(tmp_path) -> None:
    fake = FakeSec()
    res = fo.research(
        client(tmp_path, fake), sic="", peers=[{"ticker": "CFLT", "cik": "1699838"}], today=TODAY
    )
    assert [f["company"] for f in res["filings"]] == ["Confluent, Inc."]


def test_a_document_that_cannot_be_read_is_listed_as_skipped_with_the_error(tmp_path) -> None:
    res = fo.research(client(tmp_path, FakeSec(bad_doc="cflt.htm")), sic="7372", peers=[], today=TODAY)
    assert all(not f["company"].startswith("Confluent") for f in res["filings"])
    assert any(s["company"].startswith("Confluent") and "timed out" in s["why"] for s in res["skipped"])


# ------------------------------------------------------------------ the agent
def _ctx(inputs: dict[str, Any]) -> AgentContext:
    inherited = {
        "brief": {"company": {"ticker": "ADBE"}},
        "business": {**business("adbe"), "peers": [{"ticker": "CFLT"}, {"ticker": "", "listed": False}]},
        "forecast": forecast("adbe"),
    }
    return AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited=inherited, user_inputs=[]),
        current_payload={"inputs": inputs},
    )


OLD_METHOD = {  # a method accepted before broker methods were weighed (no basis_key)
    "profile": "software",
    "label": "Mature software / internet",
    "primary": {"method": "pe", "label": "P/E", "reason": "old rule"},
    "cross_checks": [],
}


def test_an_old_method_is_re_proposed_with_the_brokers_method_and_the_target_follows() -> None:
    inputs = {"method": OLD_METHOD, "target": {"method": "pe", "multiple": 13.9}}
    props = {p.target_path: p for p in method_proposals(_ctx(inputs), inputs, None, VIEWS)}
    m = props["inputs.method"]
    assert m.proposed_value["primary"]["method"] == "ev_fcf" and m.proposed_value["basis_key"]
    assert "J.P. Morgan" in m.rationale and "Valuation methods to choose from" in m.rationale
    assert any(e.ref == "WF ADBE" and e.page == "1" for e in m.evidence)
    t = props["inputs.target"].proposed_value
    assert t["method"] == "ev_fcf" and t.get("multiple") != 13.9  # the P/E multiple is not carried over
    assert "UBS 7x CY2028E FCF" in props["inputs.target"].rationale


def test_a_method_the_analyst_chose_is_never_re_proposed() -> None:
    chosen = {**OLD_METHOD, "analyst_override": True}
    inputs = {"method": chosen, "target": {"method": "pe", "multiple": 13.9}}
    assert not [
        p for p in method_proposals(_ctx(inputs), inputs, None, VIEWS) if p.target_path == "inputs.method"
    ]


def test_the_same_basis_is_not_proposed_twice() -> None:
    first = next(p for p in method_proposals(_ctx({}), {}, None, VIEWS) if p.target_path == "inputs.method")
    inputs = {"method": first.proposed_value}
    assert not [
        p for p in method_proposals(_ctx(inputs), inputs, None, VIEWS) if p.target_path == "inputs.method"
    ]


def _research(sic: str, peers: list[dict[str, Any]]) -> dict[str, Any]:
    assert sic == "7372" and peers == [{"ticker": "CFLT"}]
    return {
        "source": fo.SOURCE,
        "as_of": date.today().isoformat(),
        "filings": [
            {
                "company": "Confluent, Inc.",
                "form": "SC 14D9",
                "date": "2025-12-20",
                "url": "https://www.sec.gov/Archives/edgar/data/1699838/x/cflt.htm",
                "peer": True,
                "analyses": fo.analyses(_doc("fairness_confluent.htm")),
            }
        ],
        "summary": [{"method": "dcf", "label": "DCF", "n": 1, "companies": ["Confluent, Inc."]}],
        "note": "Advisers value a company for a sale.",
    }


def test_method_research_is_proposed_as_a_reported_fact_citing_each_filing() -> None:
    c = _ctx({})
    (p,) = method_research_proposals(c, {}, _research)
    assert p.target_path == "inputs.method_research" and p.claim_type == ClaimType.REPORTED_FACT
    assert p.evidence[0].page.startswith("https://www.sec.gov/Archives/")  # type: ignore[union-attr]
    assert "Morgan Stanley" in p.rationale and "a Stage 2 peer" in p.rationale
    # accepted and fresh, for the same SIC and peers: not proposed again
    assert method_research_proposals(c, {"method_research": p.proposed_value}, _research) == []


@pytest.mark.parametrize(
    "research",
    [
        lambda s, p: {"source": fo.SOURCE, "error": "SEC request failed: HTTP Error 403"},
        lambda s, p: (_ for _ in ()).throw(OSError("network down")),
    ],
)
def test_method_research_that_fails_proposes_nothing_and_names_the_source(research) -> None:
    c = _ctx({})
    assert method_research_proposals(c, {}, research) == []
    assert any("could not be read" in n and ("403" in n or "network down" in n) for n in c.notes)


def test_method_research_with_no_fairness_opinion_proposes_nothing_and_says_so() -> None:
    c = _ctx({})
    empty = {"source": fo.SOURCE, "filings": [], "skipped": [{"company": "X", "why": "a SPAC merger"}]}
    assert method_research_proposals(c, {}, lambda s, p: empty) == []
    assert any("no fairness opinion" in n and "SPAC" in n for n in c.notes)


# ------------------------------------------------------------------ the page
def test_the_page_lists_the_options_and_a_choice_updates_the_method_and_target() -> None:
    inherited = {"business": business("adbe"), "forecast": forecast("adbe")}
    payload = {"inputs": {"method": OLD_METHOD, "target": {"method": "pe", "multiple": 13.9}}}
    opts = mo.options(VIEWS, None, inherited["business"], inherited["forecast"], OLD_METHOD)
    view = page.method_options_view(opts, None)
    text = json.dumps(view.to_plotly_json(), default=lambda o: o.to_plotly_json())
    assert "Valuation methods to choose from" in text and "Wells Fargo" in text
    assert '"type": "val-mopt-use", "method": "ev_fcf"' in text
    rule = mt.choose(mt.facts_from(inherited["business"], inherited["forecast"])).as_dict()
    new, msg = page.apply_option(payload, opts, "ev_fcf", "primary", rule)
    assert new["inputs"]["method"]["primary"]["method"] == "ev_fcf"
    assert new["inputs"]["method"]["analyst_override"] is True
    assert new["inputs"]["target"] == {"method": "ev_fcf"}  # the P/E multiple is cleared
    assert "UBS 7x" in msg
    new2, msg2 = page.apply_option(new, opts, "dcf", "cross_check", rule)
    assert "dcf" in [c["method"] for c in new2["inputs"]["method"]["cross_checks"]] and "cross-check" in msg2
