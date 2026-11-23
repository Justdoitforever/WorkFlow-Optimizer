"""Stage 2 peers the analyst adds: approval with few or no peers, recognising a company, loading its
financials in the background, and how Stage 5 and the report behave when public peers are few.

Every company here is made up, and EDGAR is a stub: no test calls the network."""

from __future__ import annotations

import json
import urllib.parse

import pytest

from app.components import next_step
from app.pages import stage2_business as page
from app.pages import stage5_valuation as s5page
from erw.agents.base import AgentContext
from erw.agents.stage2_peers import usable_for_multiples
from erw.agents.stage5_valuation import peer_proposals
from erw.domain.models import StageId, StageInput
from erw.domain.stages import STAGES
from erw.domain.stages.stage2_business import has_financials, peer_note
from erw.engine import comps as cp
from erw.ingest.peer_fundamentals import fundamentals
from erw.ingest.sec import SecClient, SecError
from erw.services import WorkflowError, peer_data
from erw.services import readiness as rd
from erw.services.report_quality import checks as rq
from tests.fixtures_payloads import VALID
from tests.unit.stage5.test_valuation_engine import INPUTS, forecast

# cik -> (name, tickers, exchanges, annual form, country code, country, former names)
COMPANIES = {
    "1001": (
        "NORTHWIND TOOLS INC",
        ["NWT", "NWT-B"],
        ["NYSE", "NYSE"],
        "10-K",
        "OH",
        "OH",
        ["Northwind Hardware Co"],
    ),
    "1002": ("Alpine Software SE", ["ALPS"], ["NYSE"], "20-F", "2M", "Germany", []),
    "1003": ("KYOTO ROBOTICS CORP", ["KYRBY"], ["OTC"], "", "M0", "Japan", []),
    "1004": ("Harbor Freight Lines Corp", ["HFL"], ["Nasdaq"], "10-K", "TX", "TX", []),
    "1005": ("Harbor Bank Holdings Inc", ["HBH"], ["NYSE"], "10-K", "NY", "NY", []),
    "2001": ("Bluepine Design, Inc.", [], [], "", "CA", "CA", []),  # a private company with a Form D
    "2002": ("Granite Pipelines LLC", [], [], "10-K", "TX", "TX", []),  # public debt, no listed shares
}


def _facts(taxonomy: str, unit: str, form: str, tags: dict[str, str], years=(2023, 2024, 2025), scale=1.0):
    """Company facts with three fiscal years: revenue 1000, 1200, 1500 (in millions), and the rest."""
    rev = dict(zip(years, (1000e6, 1200e6, 1500e6), strict=True))

    def flow(mult: float, per_share: bool = False) -> list[dict]:
        return [
            {
                "start": f"{y}-01-01",
                "end": f"{y}-12-31",
                "val": (rev[y] / 1e8 if per_share else rev[y]) * mult * scale,
                "form": form,
                "fp": "FY",
                "filed": f"{y + 1}-02-15",
                "accn": f"0000000000-{y + 1 - 2000}-000001",
            }
            for y in years
        ]

    def stock(mult: float) -> list[dict]:
        return [
            {
                "end": f"{y}-12-31",
                "val": rev[y] * mult * scale,
                "form": form,
                "fp": "FY",
                "filed": f"{y + 1}-02-15",
            }
            for y in years
        ]

    t = tags
    concepts = {
        t["revenue"]: {"units": {unit: flow(1.0)}},
        t["operating_income"]: {"units": {unit: flow(0.25)}},
        t["net_income"]: {"units": {unit: flow(0.2)}},
        t["da"]: {"units": {unit: flow(0.05)}},
        t["eps"]: {"units": {f"{unit}/shares": flow(0.2, per_share=True)}},
        t["cfo"]: {"units": {unit: flow(0.3)}},
        t["capex"]: {"units": {unit: flow(0.1)}},
        t["shares"]: {"units": {"shares": flow(1 / 10)}},  # 100M, 120M, 150M shares
        t["equity"]: {"units": {unit: stock(0.8)}},
        t["cash"]: {"units": {unit: stock(0.3)}},
        t["debt"]: {"units": {unit: stock(0.1)}},
    }
    return {"entityName": "x", "facts": {taxonomy: concepts}}


US_TAGS = {
    "revenue": "Revenues",
    "operating_income": "OperatingIncomeLoss",
    "net_income": "NetIncomeLoss",
    "da": "DepreciationDepletionAndAmortization",
    "eps": "EarningsPerShareDiluted",
    "cfo": "NetCashProvidedByUsedInOperatingActivities",
    "capex": "PaymentsToAcquirePropertyPlantAndEquipment",
    "shares": "WeightedAverageNumberOfDilutedSharesOutstanding",
    "equity": "StockholdersEquity",
    "cash": "CashAndCashEquivalentsAtCarryingValue",
    "debt": "LongTermDebt",
}
IFRS_TAGS = {
    "revenue": "Revenue",
    "operating_income": "ProfitLossFromOperatingActivities",
    "net_income": "ProfitLoss",
    "da": "DepreciationAndAmortisationExpense",
    "eps": "DilutedEarningsLossPerShare",
    "cfo": "CashFlowsFromUsedInOperatingActivities",
    "capex": "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
    "shares": "AdjustedWeightedAverageShares",
    "equity": "Equity",
    "cash": "CashAndCashEquivalents",
    "debt": "Borrowings",
}
FACTS = {
    "1001": _facts("us-gaap", "USD", "10-K", US_TAGS),
    "1002": _facts("ifrs-full", "EUR", "20-F", IFRS_TAGS),
    "1005": _facts("us-gaap", "USD", "10-K", US_TAGS),
}


class Edgar:
    """SEC's ticker list, company search, submissions and company facts for the made-up companies."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.down = False

    def __call__(self, url: str, headers: dict[str, str]) -> bytes:
        self.calls.append(url)
        if self.down:
            raise SecError("Could not reach SEC EDGAR: offline")
        if "company_tickers" in url:
            rows = [
                {"cik_str": int(cik), "ticker": t, "title": name}
                for cik, (name, tickers, *_rest) in COMPANIES.items()
                for t in tickers
            ]
            return json.dumps({str(i): r for i, r in enumerate(rows)}).encode()
        if "search-index" in url:
            q = urllib.parse.unquote(url.split("keysTyped=")[1]).lower()
            hits = [
                {"_id": cik.zfill(10), "_source": {"entity": name, "tickers": ",".join(tickers)}}
                for cik, (name, tickers, *_rest) in COMPANIES.items()
                if q in name.lower()
            ]
            return json.dumps({"hits": {"hits": hits}}).encode()
        cik = str(int(url.split("CIK")[1].split(".")[0]))
        if "submissions" in url:
            name, tickers, exchanges, annual, code, country, former = COMPANIES[cik]
            return json.dumps(
                {
                    "name": name,
                    "tickers": tickers,
                    "exchanges": exchanges,
                    "addresses": {"business": {"stateOrCountry": code, "stateOrCountryDescription": country}},
                    "formerNames": [{"name": n} for n in former],
                    "filings": {"recent": {"form": ["8-K", annual] if annual else ["D", "F-6"]}},
                }
            ).encode()
        if "companyfacts" in url:
            if cik == "1004":
                raise SecError(f"Could not reach SEC EDGAR: timed out ({url})")
            if cik not in FACTS:
                raise SecError(f"SEC returned HTTP 404 for {url}")
            return json.dumps(FACTS[cik]).encode()
        raise SecError(f"unexpected url {url}")

    def count(self, part: str) -> int:
        return sum(part in u for u in self.calls)


@pytest.fixture
def edgar(tmp_path, monkeypatch):
    peer_data.reset()
    transport = Edgar()
    client = SecClient(user_agent="test", cache_dir=tmp_path, min_interval=0, fetch=transport)
    monkeypatch.setattr(peer_data, "_client", lambda: client)
    monkeypatch.setattr(peer_data, "_price", lambda ticker: {})  # no test asks for a share price
    yield client, transport
    peer_data.wait()
    peer_data.reset()


def _peers(*found: peer_data.Lookup) -> dict:
    payload: dict = {}
    for f in found:
        payload = page.add_found(payload, f, "")
    return payload


# ------------------------------------------------------------------ 1. no minimum number of peers
BASE = {"kpis": VALID[StageId.BUSINESS]["kpis"]}
PUBLIC = [{"ticker": t} for t in ("NWT", "ALPS", "HBH")]
PRIVATE = [{"ticker": "", "name": "Bluepine Design", "listed": False}]


@pytest.mark.parametrize("n", [0, 1, 2, 3])
def test_stage2_can_be_approved_with_any_number_of_peers(n):
    spec = STAGES[StageId.BUSINESS]
    payload = {**BASE, "peers": PUBLIC[:n]}
    assert spec.approval_issues(payload) == []
    assert all(i.done for i in spec.checklist([]))
    assert not any("peer" in c.label.lower() for c in spec.checks)  # nothing about peers can block


def test_a_thin_peer_set_is_an_information_line_not_a_blocker():
    assert peer_note({"peers": PUBLIC}) is None
    one = peer_note({"peers": PUBLIC[:1]})
    assert one.startswith("1 public peer:") and "comps in Stage 5 will be limited" in one
    two = peer_note({"peers": [*PUBLIC[:2], *PRIVATE]})
    assert two.startswith("2 public peers (1 more named competitor with no public financial data)")
    none = peer_note({"peers": PRIVATE, "peer_set_reason": "Competitors are private."})
    assert none.startswith("No public peers") and "no peer comps" in none
    assert none.endswith("Your reason: Competitors are private.")
    assert peer_note({}).startswith("No public peers:")


def test_approving_with_only_private_competitors(wf, runs, edgar):
    run_id = runs.start("New idea", "COST").run_id
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    wf.approve_stage(run_id, StageId.BRIEF)
    payload = {**BASE, **_peers(peer_data.lookup("Bluepine Design"), peer_data.keep_as_typed("Quietco"))}
    cur = wf.create_draft(run_id, StageId.BUSINESS, payload)
    ready = rd.readiness(wf, run_id, StageId.BUSINESS)
    assert ready.state == rd.READY and ready.done == ready.total
    # the line is shown with the checklist, marked advisory, and is not one of its items
    shown = json.dumps(
        next_step.checklist_view(ready, peer_note(payload)), default=lambda c: c.to_plotly_json()
    )
    assert "No public peers" in shown and "does not affect approval" in shown
    assert not any("peer" in i.label.lower() for i in ready.items)
    approved = wf.approve_stage(run_id, StageId.BUSINESS)
    assert approved.status.value == "approved" and approved.version == cur.version
    inherited = wf.create_draft(run_id, StageId.HISTORY, {}).input.inherited  # Stage 3 can start
    assert [p["name"] for p in inherited["business"]["peers"]] == ["Bluepine Design, Inc.", "Quietco"]


# ------------------------------------------------------------------ 2. recognising a company
def test_public_company_by_ticker_name_and_share_class(edgar):
    by_ticker = peer_data.lookup("NWT")
    assert by_ticker.recognition == peer_data.DATA and by_ticker.usable
    assert (by_ticker.ticker, by_ticker.cik, by_ticker.name) == ("NWT", "0000001001", "Northwind Tools Inc")
    assert "files 10-K annual reports with the SEC" in by_ticker.note
    assert "Formerly Northwind Hardware Co." in by_ticker.note  # the old name is said
    assert peer_data.lookup("northwind tools").ticker == "NWT"  # the name, any case, without "Inc"
    assert peer_data.lookup("Northwind Tools, Inc.").cik == by_ticker.cik
    other = peer_data.lookup("NWT.B")  # a second share class, written with a dot or a dash
    assert other.ticker == "NWT-B" and other.cik == by_ticker.cik
    assert "Other tickers of the same company: NWT" in other.note
    assert peer_data.lookup("nwt").ticker == "NWT"  # a ticker typed in lower case


def test_foreign_company_that_files_with_the_sec(edgar):
    found = peer_data.lookup("Alpine Software")
    assert found.recognition == peer_data.DATA and found.ticker == "ALPS"
    assert "Germany" in found.note and "files 20-F annual reports" in found.note
    assert "IFRS" in found.note


def test_recognised_but_no_financial_data(edgar):
    adr = peer_data.lookup("Kyoto Robotics")  # on SEC's list through an over-the-counter ADR only
    assert adr.recognition == peer_data.NO_DATA and not adr.usable
    assert "Japan" in adr.note and "no financial data is available" in adr.note
    assert "filed no annual report (10-K, 20-F or 40-F)" in adr.note and "over the counter" in adr.note
    private = peer_data.lookup("Bluepine Design")  # known to EDGAR (a Form D), never an annual report
    assert private.recognition == peer_data.NO_DATA and private.cik == "0000002001"
    assert "not used in valuation comps" in private.note
    table = peer_data.lookup("Huawei")  # the app's own table of private and foreign names
    assert table.recognition == peer_data.NO_DATA and table.name == "Huawei" and not table.cik
    assert "private company or one not listed in the US" in table.note
    debt_only = peer_data.lookup("Granite Pipelines")  # files a 10-K but has no listed shares
    assert debt_only.recognition == peer_data.NO_DATA and "no listed shares" in debt_only.note


def test_not_recognised_offers_close_matches(edgar):
    typo = peer_data.lookup("Northwnd Tools")
    assert typo.recognition == peer_data.AMBIGUOUS
    assert [o.ticker for o in typo.options] == ["NWT"] and "Did you mean" in typo.note
    part = peer_data.lookup("Harbor")  # part of a name is never taken as one company
    assert part.recognition == peer_data.AMBIGUOUS and {o.ticker for o in part.options} == {"HFL", "HBH"}
    chosen = peer_data.pick("HBH", "Harbor Bank Holdings Inc", "0000001005")
    assert chosen.recognition == peer_data.DATA and chosen.ticker == "HBH"
    nothing = peer_data.lookup("Qqzzyx Vrrm")
    assert nothing.recognition == peer_data.UNRECOGNIZED and not nothing.options
    assert "Not recognized" in nothing.note and "private company" in nothing.note
    kept = peer_data.keep_as_typed("Qqzzyx Vrrm")
    assert kept.recognition == peer_data.UNRECOGNIZED and kept.name == "Qqzzyx Vrrm"
    with pytest.raises(ValueError):
        peer_data.lookup("  ")
    alert = json.dumps(page.options_alert(part), default=lambda c: c.to_plotly_json())
    assert "Harbor Bank Holdings Inc (HBH)" in alert and "as typed (no financial data)" in alert


def test_added_companies_on_the_page(edgar):
    payload = _peers(
        peer_data.lookup("NWT"), peer_data.lookup("Kyoto Robotics"), peer_data.keep_as_typed("Quietco")
    )
    public, adr, unknown = payload["peers"]
    assert public["ticker"] == "NWT" and public["cik"] == "0000001001" and public["recognition"] == "data"
    assert has_financials(public) and usable_for_multiples(public)
    # no data: kept by name, without a ticker, as a business competitor, out of the multiples
    assert adr["ticker"] == "" and adr["listed"] is False and adr["relation"] == "competitor"
    assert adr["name"] == "Kyoto Robotics Corp" and adr["recognition"] == "no_data"
    assert unknown["recognition"] == "unrecognized" and not has_financials(unknown)
    with pytest.raises(WorkflowError, match="same company"):
        page.add_found(payload, peer_data.lookup("NWT-B"))  # another class of a company already there
    with pytest.raises(WorkflowError, match="already in the peer set"):
        page.add_found(payload, peer_data.keep_as_typed("quietco"))
    states = {
        public["item_id"]: {"status": "loaded", "text": "Data loaded: FY2023–FY2025 (10-K, US GAAP, USD)."}
    }
    shown = json.dumps(page.render_sections(payload, [], states)[0].to_plotly_json(), default=str)
    assert "Data loaded: FY2023" in shown
    assert shown.count("No financial data: not used in valuation comps") == 2
    assert "Not recognized" in shown and "over the counter" in shown
    assert "1 public peer (2 more named competitors" in shown  # the note beside the reason box


# ------------------------------------------------------------------ 3. financials in the background
def test_fundamentals_for_us_gaap_and_ifrs_filers():
    us = fundamentals(FACTS["1001"], "nwt")
    assert us["ticker"] == "NWT" and us["currency"] == "USD" and us["taxonomy"] == "us-gaap"
    assert us["years"] == ["FY2023", "FY2024", "FY2025"] and us["fy_end"] == "2025-12-31"
    assert us["revenue"] == 1500 and us["revenue_growth"] == pytest.approx(0.25)
    assert us["operating_margin"] == pytest.approx(0.25) and us["ebitda_margin"] == pytest.approx(0.30)
    assert us["fcf"] == pytest.approx(300) and us["net_debt"] == pytest.approx(-300)
    assert us["eps"] == pytest.approx(3.0) and us["diluted_shares"] == pytest.approx(150)
    assert us["coverage"].startswith("FY2023–FY2025 (10-K, US GAAP, USD): revenue, margins, EPS")
    assert len(us["history"]) == 3 and us["history"][0]["revenue_growth"] is None
    eu = fundamentals(FACTS["1002"], "ALPS")
    assert eu["currency"] == "EUR" and eu["taxonomy"] == "ifrs-full" and eu["form"] == "20-F"
    assert eu["net_margin"] == pytest.approx(0.2) and "(20-F, IFRS, EUR)" in eu["coverage"]
    assert fundamentals({"facts": {}}, "X") is None
    thin = {
        "entityName": "t",
        "facts": {"us-gaap": {"Revenues": FACTS["1001"]["facts"]["us-gaap"]["Revenues"]}},
    }
    got = fundamentals(thin, "T")
    assert got["ebitda_margin"] is None and got["fcf"] is None  # missing tags are not guessed
    # depreciation and amortisation of intangibles tagged separately (no combined tag): added together
    split = json.loads(json.dumps(FACTS["1001"]))
    gaap = split["facts"]["us-gaap"]
    combined = gaap.pop("DepreciationDepletionAndAmortization")
    gaap["Depreciation"] = combined  # 5% of revenue
    gaap["AmortizationOfIntangibleAssets"] = gaap["PaymentsToAcquirePropertyPlantAndEquipment"]  # 10%
    assert fundamentals(split, "NWT")["ebitda_margin"] == pytest.approx(0.25 + 0.05 + 0.10)
    assert "Not reported: margins, EPS, cash flow, balance sheet, share count" in got["coverage"]


def test_background_load_shows_progress_and_is_cached_per_company(edgar, monkeypatch):
    client, transport = edgar
    payload = _peers(peer_data.lookup("NWT"), peer_data.lookup("Alpine Software"), peer_data.lookup("Huawei"))
    peers = payload["peers"]
    assert peer_data.ensure(peers, client) == 0  # off in tests: nothing starts, the rows say nothing
    assert peer_data.state(peers[0], client.cache_dir)["status"] == "none"
    monkeypatch.setenv("ERW_PEER_FETCH", "1")
    assert peer_data.state(peers[0], client.cache_dir)["text"].startswith("Fetching")
    assert peer_data.state(peers[2], client.cache_dir)["status"] == "none"  # no data to fetch
    peer_data.ensure(peers, client)
    peer_data.wait()
    us, eu, _ = (peer_data.state(p, client.cache_dir) for p in peers)
    assert us["status"] == "loaded" and us["text"].startswith(
        "Data loaded: FY2023–FY2025 (10-K, US GAAP, USD)"
    )
    assert eu["status"] == "loaded" and "(20-F, IFRS, EUR)" in eu["text"]
    assert transport.count("companyfacts") == 2  # the private company was never asked for
    assert (client.cache_dir / "peers" / "0000001001.json").is_file()
    # the same company in another run: read from its file, no call to EDGAR
    before = len(transport.calls)
    other_run = _peers(peer_data.lookup("NWT"))["peers"]
    peer_data.ensure(other_run, client)
    peer_data.wait()
    assert peer_data.state(other_run[0], client.cache_dir)["status"] == "loaded"
    assert transport.count("companyfacts") == 2 and len(transport.calls) == before
    row = peer_data.comps_row_for("NWT", client)  # what Stage 5's agent reads
    assert row["ticker"] == "NWT" and row["revenue_growth"] == pytest.approx(0.25) and "history" not in row
    assert len(transport.calls) == before
    states, loading = page.peer_states(payload)
    assert not loading and states[peers[0]["item_id"]]["status"] == "loaded"


def test_load_failures_say_why(edgar, monkeypatch):
    client, transport = edgar
    monkeypatch.setenv("ERW_PEER_FETCH", "1")
    no_xbrl = {"ticker": "KYRBY", "cik": "0000001003", "item_id": "a"}  # listed, but SEC has no statements
    offline = {"ticker": "HFL", "cik": "0000001004", "item_id": "b"}
    peer_data.ensure([no_xbrl, offline], client)
    peer_data.wait()
    a, b = peer_data.state(no_xbrl, client.cache_dir), peer_data.state(offline, client.cache_dir)
    assert a["status"] == "no_data" and "no XBRL annual statements" in a["text"]
    assert b["status"] == "failed" and "timed out" in b["text"]
    assert not (client.cache_dir / "peers" / "0000001004.json").exists()  # a failure is never stored
    assert peer_data.comps_row_for("KYRBY", client) is None
    peer_data.ensure([offline], client)  # too soon to try again
    peer_data.wait()
    assert transport.count("CIK0000001004") == 1
    old = {"ticker": "HBH", "item_id": "c"}  # a peer saved before the CIK was kept: found by ticker
    peer_data.ensure([old], client)
    peer_data.wait()
    assert peer_data.state(old, client.cache_dir)["status"] == "loaded"


def test_trailing_multiples_only_where_price_and_statements_match(edgar, monkeypatch):
    client, _ = edgar
    price = {"last": 60.0, "last_date": "2026-11-20", "source": "Yahoo Finance (unofficial)"}
    monkeypatch.setattr(peer_data, "_price", lambda ticker: price)
    row = peer_data.comps_row(peer_data.fetch("1001", "NWT", client))
    assert row["price"] == 60.0 and row["market_cap"] == pytest.approx(9000)  # 150M shares
    assert row["pe_ttm"] == pytest.approx(20.0) and row["p_b_ttm"] == pytest.approx(7.5)
    assert row["ev"] == pytest.approx(8700) and row["ev_sales_ttm"] == pytest.approx(5.8)
    assert row["priced"] is True and "Yahoo Finance (unofficial)" in row["source"]
    rec = peer_data.fetch("1002", "ALPS", client)  # euro statements, a dollar price: no multiple
    eu = peer_data.comps_row(rec)
    assert eu["price"] == 60.0 and "pe_ttm" not in eu and "market_cap" not in eu and eu["priced"] is True
    assert "statements are in EUR" in rec["market"]["note"]
    assert (
        "statements are in EUR"
        in peer_data.state({"ticker": "ALPS", "cik": "1002"}, client.cache_dir)["text"]
    )
    monkeypatch.setattr(peer_data, "_price", lambda ticker: {})
    unpriced = peer_data.comps_row(peer_data.fetch("1001", "NWT", client))
    assert unpriced["priced"] is False and "pe_ttm" not in unpriced  # looked for, none: not asked again


# ------------------------------------------------------------------ downstream, with few public peers
def _s5_ctx(business: dict) -> AgentContext:
    return AgentContext("run_x", StageId.VALUATION, StageInput(inherited={"business": business}), {})


def test_stage5_takes_only_peers_with_financials(edgar):
    client, _ = edgar
    business = _peers(peer_data.lookup("NWT"), peer_data.lookup("Bluepine Design"))
    business["peer_set_reason"] = "The closest competitors are private."
    ctx = _s5_ctx(business)
    asked: list[str] = []

    def fetch(t: str):
        asked.append(t)
        return peer_data.comps_row_for(t, client)

    (proposal,) = peer_proposals(ctx, {}, fetch)
    assert asked == ["NWT"] and [r["ticker"] for r in proposal.proposed_value] == ["NWT"]
    notes = " ".join(ctx.notes)
    assert "left out of the comps: Bluepine Design, Inc." in notes
    assert "1 public peer(s)" in notes and "closest competitors are private" in notes
    only_private = _s5_ctx(_peers(peer_data.lookup("Huawei")))
    assert peer_proposals(only_private, {}, fetch) == [] and asked == ["NWT"]
    assert peer_proposals(_s5_ctx({}), {}, fetch) == []


def test_comps_with_one_or_no_public_peer_show_no_median():
    inherited = {"forecast": {}, "brief": {"company": {"ticker": "ACME"}}}
    business = {"peers": [{"ticker": "NWT"}, {"ticker": "", "name": "Bluepine Design", "listed": False}]}
    row = {"ticker": "NWT", "p_b": 7.5, "revenue_growth": 0.25, "roe": 0.3, "source": "SEC"}
    blocks = s5page.market_blocks({**inherited, "business": business}, [row])
    comps = blocks["comps"]
    assert [r["ticker"] for r in comps["rows"]] == ["NWT"] and comps["stats"]["p_b"]["n"] == 1
    assert "note" in comps["fits"]["p_b"] and "implied" not in comps["fits"]["p_b"]  # no fit from one
    view = str(s5page.comps_view({"comps": comps}))
    assert "Median: not enough public peers" in view
    # one company's multiple is never handed on as "the peer median"
    medians = s5page.with_peer_medians({"target": {}}, comps)["target"]["peer_medians"]
    assert all(m["n"] < 3 for m in medians.values())
    assert "comps" not in s5page.market_blocks(
        {**inherited, "business": {"peers": business["peers"][1:]}}, []
    )
    assert "comps" not in s5page.market_blocks({**inherited, "business": {}}, None)
    assert cp.build(None, None, {}, "ACME", [])["rows"] == []


def test_report_rubric_counts_private_competitors_and_accepts_a_reason():
    def outcome(business: dict) -> rq.Outcome:
        return rq.peers(rq.Ctx({}, {"business": business}, {}), {"min": 3})

    two = {"peers": [{"ticker": "NWT"}, {"ticker": "", "name": "Bluepine Design", "listed": False}]}
    short = outcome(two)
    assert short.status == rq.PARTIAL and "2 peers" in short.evidence and "(1 public)" in short.evidence
    assert "private ones count" in short.fix
    assert outcome({"peers": []}).status == rq.FAIL
    excused = outcome({**two, "peer_set_reason": "The closest competitors are private."})
    assert excused.status == rq.NA and "closest competitors are private" in excused.reason


def test_stage5_results_draw_with_one_public_peer_and_with_none():
    from erw.engine import methods as mt
    from erw.engine import valuation as v

    fc = forecast()
    choice = mt.choose(mt.Facts(sic="7372", net_income=110.0, revenue=1000.0)).as_dict()
    brief = {"company": {"ticker": "ACME"}}
    private = {"ticker": "", "name": "Bluepine Design", "listed": False}
    row = {
        "ticker": "NWT",
        "p_b_ttm": 7.5,
        "pe_ttm": 20.0,
        "revenue_growth": 0.25,
        "roe": 0.3,
        "source": "SEC",
    }
    for peers, peer_set in (([{"ticker": "NWT"}, private], [row]), ([private], []), ([], [])):
        inherited = {"forecast": fc, "brief": brief, "business": {"peers": peers}}
        market = s5page.market_blocks(inherited, peer_set)
        inputs = s5page.with_peer_medians(
            {**INPUTS, "method": choice, "target": {"multiple": 25.0}}, market.get("comps")
        )
        payload = {**v.compute(fc, inputs), **market}
        assert payload["price_target"]["target"] is not None  # the valuation itself does not need peers
        view = str(s5page.results(payload))
        assert ("Peer comps" in view) == bool(peer_set)
        if peer_set:
            assert "Median: not enough public peers" in view and "(trailing)" in view
        used = [x for x in payload["price_target"].get("cross_checks") or [] if x.get("multiple_source")]
        assert not any(x["multiple_source"] == "peer median" for x in used)  # no median from one company
