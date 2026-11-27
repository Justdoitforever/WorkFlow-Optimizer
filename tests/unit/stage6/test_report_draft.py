"""The Stage 6 drafting engine: templates, sentence labels, sources that cannot be read, and the text
rules (boilerplate, other companies, dates, risk names). No network: EDGAR is a stub client or off."""

from __future__ import annotations

import threading
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from erw.agents.doc_agents_flow import broker_risks
from erw.domain.models import ClaimType, StageId
from erw.domain.stages.stage6_templates import (
    BUY_SIDE,
    CFA_RESEARCH_CHALLENGE,
    SELL_SIDE,
    layouts_for,
    report_template,
    substantive,
    template_for,
)
from erw.ingest.sec import SecError
from erw.services import report_doc as rd
from erw.services import report_draft as rdft
from erw.services.report_draft import catalysts as cat
from erw.services.report_draft import risks as rk
from erw.services.report_draft import text as tx
from erw.services.report_draft.analysis import basis_unstated, differences, fin, non_gaap_only, street
from erw.services.report_draft.risks import title
from erw.services.report_draft.sections import kpi_key, period_order, suggested_rating
from erw.services.report_draft.writer import Writer, third_person
from tests.unit.exhibits.test_exhibits import bank, industrial

TYPES = {t.value for t in ClaimType}


def _draft(inh: dict[str, Any], layout: str = "", client: Any = None, edgar: bool = False) -> rdft.Draft:
    src = rdft.load(None, inh, {}, context={}, client=client, edgar=edgar)
    return rdft.draft(src, template_for(inh[StageId.BRIEF.key].get("framing"), layout))


# ------------------------------------------------------------------ templates
def test_layouts_follow_the_framing():
    assert template_for("sell_side", "cfa_research_challenge") is CFA_RESEARCH_CHALLENGE
    assert template_for("buy_side", "cfa_research_challenge") is BUY_SIDE  # a layout of another framing
    assert [t.key for t in layouts_for("sell_side")] == ["sell_side", "cfa_research_challenge"]
    assert report_template(
        {"layout": "cfa_research_challenge"}, {"brief": {"framing": "sell_side"}}
    ).rubric == ("cfa_research_challenge")
    topics = {s.topic for s in CFA_RESEARCH_CHALLENGE.sections}
    assert {
        "business",
        "industry",
        "thesis",
        "financials",
        "valuation",
        "risks",
        "esg",
        "catalysts",
    } <= topics
    assert {"business", "industry"} <= {s.topic for s in SELL_SIDE.sections}


def test_placeholders_never_count_as_content():
    assert substantive("TODO: write the thesis") == ""
    assert substantive("- TBD\n[To come]") == ""
    guide = "State the rating and why."
    assert substantive(guide, guide) == ""
    assert substantive("Margins expand. TODO add a chart.").startswith("Margins expand")
    view = {"sections": [{"id": "s1", "title": t, "body": "TODO"} for t in SELL_SIDE.section_titles()]}
    assert any("empty" in i.lower() or "write" in i.lower() for i in SELL_SIDE.issues(view))


# ------------------------------------------------------------------ the draft
def test_sell_side_draft_follows_the_template_and_labels_every_sentence():
    d = _draft(industrial(), "cfa_research_challenge")
    assert [s.title for s in d.sections] == CFA_RESEARCH_CHALLENGE.section_titles()
    for s in d.sections:
        assert "TODO" not in s.body
        for c in s.claims:
            assert c["claim_type"] in TYPES and c["text"] in s.body
            if c["claim_type"] != ClaimType.ANALYST_JUDGMENT.value:
                assert c["evidence_ids"] or c["object_refs"]  # every non-judgment sentence is sourced
    opinion = {s.topic for s in d.sections if s.opinion}
    assert {"summary", "thesis"} <= opinion
    assert all(s.label.lower().startswith("draft for your judgment") for s in d.sections if s.opinion)
    # the approved weighted value is the value used everywhere (no price target set in this run)
    assert "$43.75" in d.title and "$43.75" in d.sections[0].body
    assert d.rating == suggested_rating("sell_side", 43.75 / 40 - 1) == "Hold"


def test_value_range_spans_the_targets_bear_and_bull_cases():
    # without a multiple-based target the range is the DCF cases (the values the report leads with)
    assert _draft(industrial()).fields["fair_value_range"] == [30.0, 55.0]
    inh = industrial()
    inh[StageId.VALUATION.key]["price_target"] = {
        "method": "pe",
        "target": 48.0,
        "cases": {
            c: {"multiple": m, "target": t}
            for c, m, t in (("base", 12, 48.0), ("upside", 14, 60.0), ("downside", 9, 33.0))
        },
    }
    d = _draft(inh)
    # with one, the range is the same method's bear and bull targets, not the DCF cross-check
    assert d.fields["price_target"] == 48.0 and d.fields["fair_value_range"] == [33.0, 60.0]


def test_a_bank_valued_on_book_gets_no_dcf_sentences():
    """Dress rehearsal 2 (JPM): with the DCF left out in Stage 5 the draft still quoted the probability-
    weighted DCF value as the cross-check, said "The DCF discounts at a WACC of 9.5%", gave DCF scenario
    values, and applied 1.9x P/B to "forward earnings"."""
    inh = industrial()
    val = inh[StageId.VALUATION.key]
    val["method_choice"] = {"primary": {"method": "p_b"}, "excluded": [{"method": "dcf"}]}
    val["wacc_build"] = {**val["wacc_build"], "wacc": 0.095, "cost_of_equity": 0.095}
    val["price_target"] = {
        "method": "p_b",
        "label": "P/B against ROE",
        "metric": "bvps",
        "multiple": 1.9,
        "target": 48.0,
        "target_date": "2027-11-19",
        "probability_weighted": 47.0,
        "cross_checks": [{"method": "residual_income", "label": "Residual income", "value": 44.0}],
        "cases": {c: {"target": t} for c, t in (("base", 48.0), ("upside", 56.0), ("downside", 36.0))},
    }
    d = _draft(inh)
    text = " ".join(s.body for s in d.sections)
    assert "DCF" not in text and "WACC" not in text
    by = {s.topic: s for s in d.sections}
    body = by["valuation"].body
    assert "forward book value per share" in body and "Residual income gives $44.00" in body
    assert "downside $36.00" in body and "The cost of equity is 9.5%" in body


def test_drafts_go_through_the_proposal_shape_and_merge():
    d = _draft(industrial())
    values = [s.proposal_value() for s in d.sections]
    merged = rd.merge_drafts({"draft_sections": values})
    assert [s["title"] for s in merged["sections"]] == SELL_SIDE.section_titles()
    ids = {s["id"] for s in merged["sections"]}
    assert merged["claims"] and all(c["section_id"] in ids for c in merged["claims"])
    assert "draft_sections" not in merged


def test_unreadable_edgar_is_reported_and_nothing_is_drafted_from_it():
    def boom(*_a: Any) -> Any:
        raise SecError("HTTP 403")

    client = SimpleNamespace(resolve=lambda q: SimpleNamespace(cik="1"), submissions=boom)
    d = _draft(industrial(), "cfa_research_challenge", client=client, edgar=True)
    assert any(p.startswith("10-K: could not reach SEC EDGAR") and "403" in p for p in d.problems)
    assert any(p.startswith("DEF 14A:") for p in d.problems)
    claims = [c for s in d.sections for c in s.claims]
    assert not any("sec.gov" in e for c in claims for e in c["evidence_ids"])
    by = {s.topic: s for s in d.sections}
    assert "could not be used" in by["business"].body
    assert not by["risks"].claims  # no risk is guessed from elsewhere
    assert "could not be used" in by["esg"].body and not [c for c in by["esg"].claims if "board" in c["text"]]
    # no date invented for the results: said not found, with the reason
    nxt = d.catalysts[0]
    assert nxt.date == "" and nxt.when == "date not found" and "SEC EDGAR" in nxt.basis


FILLER = "Pumps are installed at treatment plants and maintained under multi-year service contracts. " * 30
DEMAND = (
    "Capital budgets at utilities vary with interest rates and public funding, and a delay in orders reduces "
    "our revenue in the following quarters."
)
# a 10-K as html_to_text gives it: one paragraph per line
TENK = f"""Annual report

Item 1. Business

We make industrial pumps and valves for water utilities and refineries. Our products are sold through
distributors in North America and Europe.

{FILLER}

Competition

We compete with larger diversified manufacturers, and the principal competitive factors are price,
delivery time and service quality.

Item 1A. Risk Factors

Risks Related to Our Business

Demand for our pumps depends on capital spending by water utilities, which may decline.
{DEMAND} {FILLER}

General Risk Factors

Fluctuations in foreign currency exchange rates could adversely affect our results.
Our sales outside the United States are billed in local currencies. {FILLER}

Item 1B. Unresolved Staff Comments

None.
"""


def _tenk_client(tmp_path: Any, tenk: str = TENK, proxy: bool = False) -> Any:
    (tmp_path / "sec").mkdir(parents=True, exist_ok=True)
    (tmp_path / "sec" / "doc_0001-26-000001.txt").write_text(tenk, encoding="utf-8")
    forms = ["10-K", "8-K"] + (["DEF 14A"] if proxy else [])

    def fail_fetch(*_a: Any) -> bytes:
        raise SecError("HTTP 403")

    return SimpleNamespace(
        resolve=lambda q: SimpleNamespace(cik="1"),
        submissions=lambda cik: {
            "cik": "1",
            "filings": {
                "recent": {
                    "form": forms,
                    "accessionNumber": ["0001-26-000001", "0001-26-000002", "0001-26-000003"],
                    "filingDate": ["2026-02-20", "2026-02-05", "2026-03-01"],
                    "primaryDocument": ["a10k.htm", "a8k.htm", "def14a.htm"],
                    "items": ["", "2.02,9.01", ""],
                }
            },
        },
        cache_dir=tmp_path,
        _lock=threading.Lock(),
        min_interval=0.0,
        clock=lambda: 0.0,
        _last_call=0.0,
        sleep=lambda s: None,
        user_agent="test",
        fetch=fail_fetch,
    )


def test_tenk_business_and_risks_are_drafted_and_cited(tmp_path):
    d = _draft(industrial(), "cfa_research_challenge", client=_tenk_client(tmp_path, proxy=True), edgar=True)
    by = {s.topic: s for s in d.sections}
    assert "Acme makes industrial pumps" in by["business"].body  # the filing's words, in report prose
    assert any("sec.gov" in e for c in by["business"].claims for e in c["evidence_ids"])
    assert "Acme competes with larger diversified manufacturers" in by["industry"].body
    names = [r.name for r in d.risks]
    assert names and names[0].startswith("Demand for pumps")  # company-specific first
    assert all(r.probability in range(1, 6) and r.impact in range(1, 6) for r in d.risks)
    assert d.matrix_settings.splitlines()[0].startswith(names[0])
    # the proxy could not be read: reported, and no governance fact is drafted
    assert any(p.startswith("DEF 14A: could not read") for p in d.problems)
    assert "could not be used" in by["esg"].body


def test_results_date_projected_from_last_year_is_labelled_expected(tmp_path):
    inh = industrial()
    inh[StageId.BRIEF.key] = {**inh[StageId.BRIEF.key], "as_of_date": "2026-11-19"}
    src = rdft.load(None, inh, {}, context={}, client=_tenk_client(tmp_path), edgar=True)
    src.earnings_dates = ["2025-11-25", "2026-02-05"]
    src.as_of = date(2026, 11, 19)
    out = cat.build(src)
    first = out[0]
    assert first.event == "Next quarterly results" and first.date == "2026-11-24"
    assert first.when.startswith("expected around") and first.claim == ClaimType.ANALYST_ASSUMPTION.value


# ------------------------------------------------------------------ text rules
def test_third_person_turns_filing_prose_into_report_prose():
    assert (
        third_person("We offer our customers a platform.", "Acme") == "Acme offers its customers a platform."
    )
    assert third_person("We believe demand is strong.", "Acme") == "Management believes demand is strong."
    assert third_person("We made two acquisitions.", "Acme") == "Acme made two acquisitions."
    assert third_person("We operate globally and are subject to many laws.", "Acme") == (
        "Acme operates globally and is subject to many laws."
    )


def test_boilerplate_and_other_companies_are_excluded():
    assert tx.boilerplate("Please see the important disclosures at the end of this report.")
    assert tx.boilerplate("Relative to YOUR current earnings forecast, is there greater risk?")
    assert tx.boilerplate("and it continued from the previous page.")
    assert not tx.boilerplate("Revenue grew 12% on higher volumes in the quarter.")
    own = tx.names_of("Acme Industrial Inc.", "ACME")
    others = tx.other_names([{"name": "Peerco Corp", "ticker": "PEER"}], own)
    assert not tx.about_company("PEER raised its guidance for the year.", own, others)
    assert tx.about_company("Acme gains share from PEER in pumps.", own, others)
    page = "Analyst certification ... Important disclosures ... Conflicts of interest ... FINRA"
    assert tx.disclosure_page(page) and not tx.disclosure_page("Revenue grew and margins rose.")


def test_dates_are_read_as_written_never_inferred():
    found = {w: (d, exact) for d, w, exact in tx.dates_in("Results on March 3, 2027 and the launch in 2H27.")}
    assert found["March 3, 2027"] == (date(2027, 3, 3), True)
    assert found["2H27"] == (date(2027, 12, 31), False)
    assert tx.dates_in("Growth should improve next year.") == []


def test_risk_titles_are_three_to_seven_words_from_the_headline():
    cases = {
        "We participate in rapidly evolving and intensely competitive markets, and, if we do not compete "
        "effectively, our business could suffer.": "Rapidly evolving and intensely competitive markets",
        "Some of our solutions have long and complex sales cycles, which may increase costs.": (
            "Long and complex sales cycles"
        ),
        "If our reputation or our brands are damaged, our business may be adversely affected.": (
            "Damage to reputation or brands"
        ),
        "If we are unable to develop, manage and maintain our sales channels, including our direct sales "
        "force, our revenue may be adversely affected.": "Inability to develop sales channels",
        "We may be unsuccessful at innovating in response to rapid technological change.": (
            "Failure to innovate"
        ),
        "Acme Holdings faces significant legal risks from civil and governmental proceedings, including "
        "litigation.": "Legal risks from civil and governmental proceedings",
        "Acme Holdings’s businesses could be adversely affected by the failure or disruption of operational "
        "systems on which they depend.": "Failure or disruption of operational systems",
        "Failure or perceived failure to meet our environmental, social or governance (ESG) goals could "
        "adversely affect our business.": "Failure to meet ESG goals",
        "Climate change may have a long-term impact on our business.": "Exposure to climate change",
        # lists: places dropped, modifiers kept to two, "and other X" dropped, an opening list's first item
        "Changes in federal, state and foreign tax rates and legislation, could adversely affect our "
        "results.": "Changes in tax rates and legislation",
        "We are subject to risks associated with the legislative, judicial, accounting, regulatory, "
        "political and economic factors specific to the places where we operate, which could adversely "
        "affect our business.": "Risks of legislative, judicial and other factors",
        "We are subject to complex laws, rules, regulations, and political and other actions, including "
        "restrictions on the export of our products, which may adversely impact our business.": (
            "Complex laws, rules and regulations"
        ),
        "We are subject to stringent and changing data privacy and security laws, rules, regulations and "
        "other obligations.": "Changing data privacy and security laws",
        "Security incidents, improper access to or disclosure of our customers’ data or other cybersecurity "
        "incidents may harm our reputation.": "Exposure to security incidents",
        "Changes in or failure to comply with laws and regulations could adversely impact our business.": (
            "Compliance with changing laws and regulations"
        ),
        # the risk in the headline's second sentence; a good-news condition is not the risk
        "We seek to expand in existing markets to attain a greater overall market share. A new warehouse "
        "may draw members away from our existing warehouses and adversely affect their sales.": (
            "New warehouse drawing members from existing warehouses"
        ),
        "In the event that we are able to sell licensed products into a new market, we may not be able "
        "to pass along all or any of the tariff to our customers.": (
            "Inability to pass along tariff to customers"
        ),
        "Our intellectual property portfolio is a valuable asset and we may not be able to protect our "
        "intellectual property rights from infringement.": (
            "Inability to protect intellectual property rights"
        ),
        "Commercial arrangements expose us to counterparty risks.": (
            "Counterparty risks from commercial arrangements"
        ),
        "We may not timely identify or effectively respond to consumer tastes and preferences, which could "
        "negatively affect our market share.": "Failure to respond to consumer tastes",
        "We are highly dependent on the financial performance of our U.S. and Canadian operations.": (
            "Dependence on U.S. and Canadian operations"
        ),
        "We are involved in a number of legal proceedings and audits and some of these outcomes could "
        "adversely affect our business.": "Legal proceedings and audits",
        "Over the past three years, we have been subject to a series of shifting and expanding export "
        "control restrictions, impacting our ability to serve customers.": (
            "Shifting and expanding export control restrictions"
        ),
    }
    for headline, want in cases.items():
        got = title(headline, "Acme", ["ACME", "Acme Holdings"])
        assert got == want, (headline, got)
        assert 3 <= len(got.split()) <= 7


def test_a_sentence_carrying_on_from_the_last_is_never_a_risk_headline():
    text = "\n".join(
        [
            "Market",
            "Unfavorable market conditions could adversely affect Acme's wholesale businesses.",
            "x" * 300 + ".",
            "All of these outcomes could adversely affect Acme's earnings or its liquidity and capital.",
            "y" * 400 + ".",
        ]
    )
    heads = [f.headline for f in rk.tenk_factors(text)]
    assert heads == ["Unfavorable market conditions could adversely affect Acme's wholesale businesses."]


def _street(rows: list[dict[str, Any]]) -> Any:
    inh = industrial()
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    src.data.street_rows = rows
    return src


def _eps(value: float, basis: str = "", broker: str = "A") -> dict[str, Any]:
    return {
        "metric": "eps",
        "period": "FY2026",
        "value": value,
        "broker": broker,
        "basis": basis,
        "doc_id": f"doc_{broker}",
        "source_kind": "broker",
    }


def test_street_eps_is_compared_like_with_like():
    # another source quotes non-GAAP EPS: an unlabelled EPS is not stated, never compared with GAAP
    src = _street([_eps(2.9, "non_gaap", "A"), _eps(2.8, "", "B")])
    assert street(src, "eps", "FY26E", gaap_only=True) is None and basis_unstated(src, "eps", "FY26E")
    diffs = differences(src, fin(src))
    assert not any(d.metric == "EPS" for d in diffs)
    assert any("EPS" in n and "GAAP or non-GAAP" in n for n in src.notes)
    # no source labels anything adjusted: unlabelled EPS reads as reported (gap 2's rule) and is compared
    src2 = _street([_eps(2.7, "", "B")])
    fig = street(src2, "eps", "FY26E", gaap_only=True)
    assert fig is not None and fig.median == 2.7 and not basis_unstated(src2, "eps", "FY26E")
    assert non_gaap_only(_street([_eps(2.9, "non_gaap")]), "eps", "FY26E")


def test_kpis_match_by_name_not_by_a_shared_word():
    assert kpi_key("kpi.arr_growth") == kpi_key("ARR growth") == "arr growth"
    assert kpi_key("Firefly ARR") != kpi_key("ARR growth")
    assert period_order("Q3 FY2026") > period_order("Q2 FY2026") > period_order("FY25")


def test_writer_hook_rewrites_sentences_but_keeps_labels(monkeypatch):
    monkeypatch.setattr(rdft, "REWRITER", lambda text, kind, topic: text.replace("Our ", "OUR "))
    d = _draft(industrial())
    summary = d.sections[0]
    assert "OUR " in summary.body and all(c["text"] in summary.body for c in summary.claims)
    monkeypatch.setattr(rdft, "REWRITER", None)


def test_writer_adds_one_full_stop():
    w = Writer()
    w.say("He said “growth is back.”")
    w.say("Margins rose")
    assert w.body() == "He said “growth is back.” Margins rose."


def test_bank_without_valuation_says_so_and_invents_nothing():
    d = _draft(bank())
    by = {s.topic: s for s in d.sections}
    assert "cannot be drafted" in by["summary"].body and not d.fields.get("price_target")
    assert "premortem" not in d.fields  # a note that nothing could be drafted is not a pre-mortem
    assert not any(s.body.rstrip().endswith(":") for s in d.sections)


@pytest.mark.parametrize(
    "point, expect",
    [
        (
            {"kind": "risk", "text": "Key risks include slower seat growth and pricing pressure.", "page": 2},
            True,
        ),
        ({"kind": "risk", "text": "Upside risks include faster adoption of new tools.", "page": 2}, False),
        (
            {
                "kind": "risk",
                "text": "Relative to YOUR current earnings forecast, is there more risk?",
                "page": 5,
            },
            False,
        ),
    ],
)
def test_broker_risks_skip_upside_lists_and_survey_text(point, expect):
    rec = {"doc_id": "doc_1", "doc_type": "broker_report", "broker": "B", "points": [point]}
    assert bool(broker_risks([rec], {})) is expect


def test_thesis_breaks_skip_a_year_that_is_mostly_reported():
    """Dress rehearsal 2, gap 10: "FY26E growth 11.9% vs 11.8%" was a thesis break on a year with three of
    four quarters already reported."""
    first = _draft(industrial()).fields["thesis_breaks"]
    assert any("FY26E revenue growth" in t for t in first)  # nothing reported yet: the first year
    inh = industrial()
    down = inh[StageId.FORECAST.key]["statements"]["downside"]["income_statement"]
    down["revenue"][2] = down["revenue"][1] * 1.02  # the downside slows to 2% in FY27E
    inh[StageId.FORECAST.key]["schedules"] = {
        "current_year": {
            "fy": "FY2026",
            "quarters": {"Q1 FY2026": 380.0, "Q2 FY2026": 400.0, "Q3 FY2026": 410.0},
            "apply": True,
        }
    }
    breaks = _draft(inh).fields["thesis_breaks"]
    assert not any("FY26E" in t for t in breaks)
    assert any("FY27E revenue growth" in t for t in breaks)


def test_no_negative_zero_and_source_lines_are_not_labelled_facts():
    """Dress rehearsal 2 scores table: "-0.0%" against the brokers, and sentences about where a table's
    figures come from were labelled reported fact."""
    from erw.exhibits.outlook import signed_pct
    from erw.services.report_draft.writer import SOURCE, pct, pts

    assert pct(-0.0001, 1, sign=True) == "+0.0%" and pct(-0.0001) == "0.0%" and pts(-0.0002) == "+0.0 pts"
    assert pct(-0.016, 1, sign=True) == "-1.6%" and signed_pct(-0.00004) == "0.0%"
    assert signed_pct(0.012) == "+1.2%"
    w = Writer().table([["a", "b"], ["1", "2"]], "History is from the approved Stage 3", SOURCE, ["stage3:x"])
    assert w.claims == [] and "_Source: History is from the approved Stage 3._" in w.body()
    d = _draft(industrial())
    for s in d.sections:
        assert not [c for c in s.claims if c["text"].startswith(("History is from", "KPI values are"))]
