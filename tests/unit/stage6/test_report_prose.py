"""Drafted prose (dress rehearsal 2, gap 4): exhibit references, one answer per key question, risk titles,
a plain business description and one fiscal-year style. No network: EDGAR is a stub client or off."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from erw.agents.stage6_view import ViewAgent
from erw.domain.models import ClaimType, StageId
from erw.domain.stages.stage6_templates import template_for
from erw.exhibits import report as exr
from erw.services import report_checks as rc
from erw.services import report_doc as rd
from erw.services import report_draft as rdft
from erw.services.report_draft import answers as ans
from erw.services.report_draft import business as bz
from erw.services.report_draft.writer import CHART_MARK, Writer, fiscal_years, link_exhibits
from tests.unit.exhibits.test_exhibits import _ctx, industrial
from tests.unit.stage6.test_report_draft import _tenk_client


# ------------------------------------------------------------------ exhibit references
def test_cite_marks_the_sentence_and_its_claim_and_links_to_live_exhibits():
    w = Writer()
    w.say("Revenue grew 10% to $1,000m in FY25", "reported_fact", ["stage3:h"]).cite("revenue", "segments_")
    w.bullet("Margins held", "analyst_judgment").cite("margins")
    body = w.body()
    assert body.startswith("Revenue grew 10% to $1,000m in FY25 ([[chart:revenue]], [[chart:segments_]]).")
    assert [c["text"] in body for c in w.claims] == [True, True]  # the claim keeps the marked text
    ids = {"revenue": "ex_aaaa", "segments_product": "ex_bbbb"}
    linked = link_exhibits(body, ids)
    assert "FY25 ([[ex_aaaa]], [[ex_bbbb]])." in linked  # a prefix finds the split the report has
    assert "- Margins held." in linked  # no margins exhibit: the marker and its brackets go
    assert not CHART_MARK.search(linked)
    nums = {"ex_aaaa": 3, "ex_bbbb": 4}
    assert "FY25 (Exhibit 3, Exhibit 4)." in exr.resolve_refs(linked, nums)


def test_the_draft_drops_markers_unless_asked_to_keep_them():
    inh = industrial()
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    plain = rdft.draft(src, template_for("sell_side"))
    marked = rdft.draft(src, template_for("sell_side"), exhibit_marks=True)
    assert not any(CHART_MARK.search(s.body) for s in plain.sections)
    assert not any(CHART_MARK.search(str(v)) for v in plain.fields.values())
    assert any(CHART_MARK.search(s.body) for s in marked.sections)
    for s in marked.sections:  # a section linked to no exhibit reads exactly as the plain draft
        value = rdft.link_section(s.proposal_value(), {})
        twin = next(p for p in plain.sections if p.title == s.title)
        assert value["body"] == twin.body


def test_agent_cites_the_exhibits_it_proposes_and_their_ids_are_stable():
    inh = industrial()
    props = ViewAgent().propose(_ctx(inh))
    ex = {p.proposed_value["id"]: p.proposed_value for p in props if p.target_path == "exhibits[]"}
    drafts = [p.proposed_value for p in props if p.target_path == "draft_sections[]"]
    text = " ".join(d["body"] for d in drafts)
    cited = set(exr.REF.findall(text))
    assert cited and cited <= set(ex)  # every tag is an exhibit proposed with the text
    assert len(cited) >= len(ex) // 2
    for d in drafts:  # every claim is still the sentence in the body, tag included
        assert all(c["text"] in d["body"] for c in d["_claims"])
    again = ViewAgent().propose(_ctx(inh))
    assert {p.proposed_value["id"] for p in again if p.target_path == "exhibits[]"} == set(ex)
    # accepted together: no broken reference, and the rubric's "text refers to its exhibits" holds
    view = rd.merge_drafts({"draft_sections": drafts, "exhibits": list(ex.values())})
    assert exr.broken_refs(view) == []


def test_checks_flag_an_uncited_exhibit_and_a_citation_of_a_missing_one():
    view = {
        "sections": [
            {"id": "s1", "title": "Summary", "body": "Revenue grew ([[ex_aaaa]]). See [[ex_zzzz]]."},
            {"id": "s2", "title": "Valuation", "body": "Our target is set by the multiple. See Exhibit 3."},
        ],
        "exhibits": [
            {"id": "ex_aaaa", "chart": "revenue", "section_id": "s1"},
            {"id": "ex_bbbb", "chart": "margins", "section_id": "s1"},
            {"id": "ex_cccc", "chart": "football_field", "section_id": "s2"},
        ],
    }
    items = rc.exhibit_items(view, None)
    uncited = [i.where for i in items if i.id == "exhibits.uncited"]
    assert uncited == ["Exhibit 2"]  # 1 by its tag, 3 by its number
    bad = [i.text for i in items if i.id == "exhibits.bad_ref"]
    assert bad and "[[ex_zzzz]]" in bad[0]


# ------------------------------------------------------------------ key questions
def _section(topic: str, *claims: tuple[str, str]) -> Any:
    return SimpleNamespace(
        topic=topic,
        claims=[
            {"text": t, "claim_type": k, "evidence_ids": [], "object_refs": [f"stage:{topic}"]}
            for t, k in claims
        ],
    )


FACT, ASSUMPTION, JUDGMENT = "reported_fact", "analyst_assumption", "analyst_judgment"
SECTIONS = [
    _section(
        "valuation",
        ("We set the 12-month price target at $60.00 using 15.0x P/E on forward EPS.", ASSUMPTION),
        (
            "The reverse DCF shows the $50.00 share price implies first-year revenue growth of 3.0%.",
            ASSUMPTION,
        ),
    ),
    _section(
        "estimates",
        (
            "Company guidance of $1,100m to $1,150m for FY26 revenue; our estimate is within that range.",
            "guidance",
        ),
        ("Our FY26E revenue of $1,120m is +2.0% against the Street at $1,098m.", "consensus"),
    ),
    _section(
        "business",
        ("We model revenue from units x price and services attach.", ASSUMPTION),
        ("In FY25 the gross margin was 40.0% and the operating margin 15.0%.", FACT),
    ),
    _section(
        "risks",
        ("Our downside case values the shares at $40.00, -20% from $50.00.", ASSUMPTION),
    ),
]


def test_each_key_question_gets_its_own_answer_from_relevant_evidence():
    a = ans.Answerer(SECTIONS, ["Acme"])
    price = a.answer("What growth does the current price imply?")
    guide = a.answer("Can the company deliver its FY26 guidance?")
    street = a.answer("Where do we differ from the Street?")
    durable = a.answer("What drives revenue and margins?")
    assert "reverse DCF" in price.text
    assert guide.text.startswith("Company guidance")
    assert "against the Street" in street.text
    assert "We model revenue" in durable.text or "gross margin" in durable.text
    texts = [x.text for x in (price, guide, street, durable)]
    assert len(set(texts)) == 4  # no two questions share an answer
    for x in (price, guide, street, durable):  # built from labelled draft sentences, with their evidence
        assert x.found and x.claims and all(c["text"] in x.text for c in x.claims)
        assert x.claim_type in {t.value for t in ClaimType}


def test_a_question_nothing_bears_on_says_so_instead_of_borrowing_an_answer():
    a = ans.Answerer(SECTIONS, ["Acme"])
    a.answer("What does the current price imply for growth?")
    odd = a.answer("Will the new headquarters in Lisbon open on schedule?")
    assert not odd.found and odd.text == ans.NOTHING
    assert odd.claim_type == ClaimType.ANALYST_JUDGMENT.value


def test_a_brokers_valuation_risk_is_answered_with_the_downside_not_our_target():
    # the quote says "Valuation" and "multiples", but the question asks how likely and how costly the risk is
    a = ans.Answerer(SECTIONS, ["Acme"])
    got = a.answer(
        'How likely and how costly is the risk Broker (2026-09-10) names: "Valuation: At CY27e multiples of '
        '12x on EPS, Acme shares may have further downside if unit growth slows."?'
    )
    assert got.found
    assert "downside case" in got.text
    assert "price target" not in got.text  # our base case is not an answer about a risk
    # the target is still there for a question about the valuation itself
    assert (
        "price target" in ans.Answerer(SECTIONS, ["Acme"]).answer("What is our price target based on?").text
    )


def test_a_sentence_that_leans_on_the_one_before_is_never_an_answer():
    sec = _section(
        "valuation",
        ("Scenario values per share: downside $40.00, base $60.00 and upside $70.00.", ASSUMPTION),
        ("Weighted by probability they give $58.00.", ASSUMPTION),
        ("It drives our build for units: the base case has 120 at the end of FY26E.", ASSUMPTION),
    )
    got = ans.Answerer([sec], ["Acme"]).answer("What are the scenario values and their probability?")
    assert "Scenario values" in got.text
    assert "they give" not in got.text and "It drives" not in got.text


def test_agent_answers_each_key_question_from_the_draft():
    inh = industrial()
    inh[StageId.BRIEF.key] = {
        **inh[StageId.BRIEF.key],
        "key_questions": [
            {"question": "What does the price imply?", "stage": 5},
            {"question": "Is the valuation stretched against the scenarios?", "stage": 5},
            {"question": "What drives revenue and margins?", "stage": 2},
        ],
    }
    props = ViewAgent().propose(_ctx(inh))
    answers = [p.proposed_value for p in props if p.target_path == "key_question_answers[]"]
    assert len(answers) == 3
    assert len({a["answer"] for a in answers}) == 3  # two Stage 5 questions, two different answers
    assert all(a["object_refs"] for a in answers)
    assert not any(CHART_MARK.search(a["answer"]) or "[[ex_" in a["answer"] for a in answers)


# ------------------------------------------------------------------ business description
def test_plain_drops_sales_words_and_leaves_out_pitches():
    assert bz.plain("We offer innovative, industry-leading pumps and valves for water utilities.") == (
        "We offer pumps and valves for water utilities."
    )
    for pitch in (
        "Our mission is to empower everyone to create.",
        "We are the world's largest maker of pumps for water utilities.",
        "AI represents a generational opportunity to serve an increasingly large customer universe.",
        "Our competitive differentiation comes from the increased value we provide customers.",
    ):
        assert bz.plain(pitch) == "", pitch
    quoted = "Management calls it “the most complete platform for pumps and valves in the industry”."
    assert bz.plain(quoted)  # marked as a quote: kept


def test_business_says_what_it_sells_and_how_it_charges(tmp_path):
    tenk = (
        "Annual report\n\nItem 1. Business\n\n"
        "We are the leading innovator in industrial pumps, transforming how the world moves water.\n"
        "We make industrial pumps and valves for water utilities and refineries.\n"
        "Our customers include water utilities, refineries and municipal governments.\n"
        "Most of our software is sold as annual subscriptions billed per site.\n\n"
        "Item 1A. Risk Factors\n\nDemand for our pumps depends on capital spending, which may decline.\n"
        + "x" * 300
        + ".\n\nItem 1B. Unresolved Staff Comments\n\nNone.\n"
    )
    src = rdft.load(None, industrial(), {}, context={}, client=_tenk_client(tmp_path, tenk), edgar=True)
    d = rdft.draft(src, template_for("sell_side"))
    body = next(s.body for s in d.sections if s.topic == "business")
    assert "Acme makes industrial pumps and valves" in body
    assert "Its customers include water utilities" in body
    assert "annual subscriptions billed per site" in body
    assert "leading innovator" not in body and "transforming" not in body
    assert "Stage 2" not in body and "driver tree" not in body


def test_business_without_the_10k_proposes_no_filing_sentence():
    src = rdft.load(None, industrial(), {}, context={}, edgar=False)
    d = rdft.draft(src, template_for("sell_side"))
    biz = next(s for s in d.sections if s.topic == "business")
    assert "_The 10-K business section could not be used" in biz.body
    assert not any("sec.gov" in e for c in biz.claims for e in c["evidence_ids"])


def test_revenue_types_read_the_history_and_need_lines_that_add_up():
    lines = {
        "co.segments.product.revenues.x.subscriptionmember": {"label": "Subscription"},
        "co.segments.product.revenues.x.servicemember": {"label": "Services and other"},
    }
    flows = {"revenue": 100.0, "co.segments.product.revenues.x.subscriptionmember": 90.0}
    hist = SimpleNamespace(lines=lines, flow=lambda k, end: flows.get(k))
    data = SimpleNamespace(fy_ends=["2025-11-28"], hist=hist)
    assert bz.revenue_types(data) is None  # one line only: no split is invented
    flows["co.segments.product.revenues.x.servicemember"] = 10.0
    year, parts = bz.revenue_types(data)  # type: ignore[misc]
    assert year == "FY25" and parts == [("Subscription", 0.9), ("Services and other", 0.1)]
    assert bz.mix_sentence("Acme", year, parts) == (
        "Subscription brought in 90% of Acme's FY25 revenue, services and other 10%"
    )


# ------------------------------------------------------------------ style
def test_fiscal_years_are_written_one_way():
    assert fiscal_years("Effective in the first quarter of fiscal 2026, segments combine.") == (
        "Effective in Q1 FY26, segments combine."
    )
    assert (
        fiscal_years("In fiscal year 2026 we launched; FY2027E revenue")
        == "In FY26 we launched; FY27E revenue"
    )
    assert fiscal_years("fiscal 2024 and 2025") == "fiscal 2024 and 2025"  # a range stays as written


def test_no_meta_sentences_are_labelled_as_facts():
    inh = industrial()
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    for layout in ("", "cfa_research_challenge"):
        d = rdft.draft(src, template_for("sell_side", layout))
        for s in d.sections:
            if s.topic == "disclosures":
                continue
            for c in s.claims:
                t = c["text"]
                assert not (
                    "drafting rules" in t
                    or "industry module" in t
                    or "approved Stage" in t
                    or "this section" in t
                ), (s.title, t)


# ------------------------------------------------------------------ the AI hook (off)
def test_a_rewrite_that_changes_a_figure_is_not_used(monkeypatch):
    assert rdft.REWRITER is None  # no AI model: the hook is off
    assert rdft.same_figures(
        "Revenue grew 10.8% to $23.8bn in FY25.", "In FY25 revenue rose 10.8% to $23.8bn."
    )
    assert not rdft.same_figures(
        "Revenue grew 10.8% to $23.8bn in FY25.", "Revenue grew 11% to $23.8bn in FY25."
    )
    assert not rdft.same_figures("Margins held ([[ex_ab12]]).", "Margins held.")
    src = rdft.load(None, industrial(), {}, context={}, edgar=False)
    base = rdft.draft(src, template_for("sell_side"))
    monkeypatch.setattr(rdft, "REWRITER", lambda s, kind, title: s.replace("%", " percent"))
    worse = rdft.draft(src, template_for("sell_side"))
    assert [s.body for s in worse.sections] == [s.body for s in base.sections]  # every change refused
    monkeypatch.setattr(rdft, "REWRITER", lambda s, kind, title: "Note: " + s)
    styled = rdft.draft(src, template_for("sell_side"))
    for s in styled.sections:
        for c in s.claims:  # applied, with its label and evidence kept
            assert c["text"] in s.body and c["claim_type"]
    assert any(c["text"].startswith("Note: ") for s in styled.sections for c in s.claims)
