"""What a filing or release is and how much it matters: classification and ranking."""

# ruff: noqa: E501 - fixture text is kept as the documents write it

from __future__ import annotations

import pytest

from erw.ingest import industry_library as lib
from erw.ingest import news_events as ne
from tests.unit.news.helpers import CIK, form4, schedule13


@pytest.mark.parametrize(
    ("items", "kind", "major"),
    [
        ("2.02,9.01", "results", True),
        ("2.01,9.01", "acquisition", True),
        ("4.01", "auditor_change", True),
        ("4.02", "restatement", True),
        ("2.06", "impairment", True),
        ("1.03", "bankruptcy", True),
        ("1.01", "material_agreement", True),
        ("5.02", "executive_change", True),  # the item alone: not downgraded without the text
        ("5.07", "vote_results", False),
        ("7.01,9.01", "disclosure", False),
        ("8.01", "disclosure", False),
        ("2.03", "financing", False),
    ],
)
def test_8k_items_decide_the_kind(items, kind, major):
    ev = ne.classify_filing("8-K", items)
    assert ev is not None and ev.kind == kind and ev.major is major


def test_the_most_important_item_of_an_8k_wins():
    ev = ne.classify_filing("8-K", "5.07,4.02,9.01")
    assert ev.kind == "restatement" and ev.importance == ne.CRITICAL
    assert ev.tags[0] == "restatement" and "vote_results" in ev.tags


@pytest.mark.parametrize(
    ("form", "kind", "major"),
    [
        ("10-K", "annual_report", True),
        ("10-Q", "quarterly_report", True),
        ("DEF 14A", "proxy", True),
        ("NT 10-K", "late_filing", True),
        ("10-K/A", "annual_report", False),
        ("SC TO-T", "tender_offer", True),
    ],
)
def test_other_forms(form, kind, major):
    ev = ne.classify_filing(form)
    assert ev is not None and ev.kind == kind and ev.major is major


@pytest.mark.parametrize("form", ["424B2", "144", "S-8", "FWP", "13F-HR", "3", "DEFA14A"])
def test_routine_forms_are_not_followed(form):
    assert ne.classify_filing(form) is None


def test_item_502_is_an_executive_change_only_when_the_text_names_a_senior_officer():
    director = "Mr. Smith, a director of the Company, notified the Board that he will retire at the meeting."
    cfo = (
        "On November 17, the Company announced that Ann Lee will succeed Bob Ray as Chief Financial Officer."
    )
    assert ne.classify_filing("8-K", "5.02", director).kind == "board_change"
    assert not ne.classify_filing("8-K", "5.02", director).major
    assert ne.classify_filing("8-K", "5.02", cfo).kind == "executive_change"
    assert ne.classify_filing("8-K", "5.02", cfo).major


def test_a_credit_agreement_under_item_101_is_financing_not_a_major_agreement():
    text = "The Company entered into a Credit Agreement providing a $500 million revolving credit facility."
    ev = ne.classify_filing("8-K", "1.01,9.01", text)
    assert ev.kind == "financing" and not ev.major
    merger = "The Company entered into an Agreement and Plan of Merger with Target Inc."
    assert ne.classify_filing("8-K", "1.01", merger).kind == "material_agreement"
    assert "acquisition" in ne.classify_filing("8-K", "1.01", merger).tags


def test_a_generic_8k_takes_its_kind_from_what_its_text_states():
    assert (
        ne.classify_filing("8-K", "8.01", "The Board approved a three-for-one stock split.").kind == "split"
    )
    assert ne.classify_filing("8-K", "7.01", "Acme raises its full-year guidance.").kind == "guidance"
    assert ne.classify_filing("8-K", "8.01", "Acme has agreed to acquire Widget Co.").kind == "acquisition"
    plain = ne.classify_filing("8-K", "8.01", "The annual meeting will be held in May.")
    assert plain.kind == "disclosure" and not plain.major


def test_results_with_guidance_carry_both_tags():
    ev = ne.classify_filing("8-K", "2.02,9.01", "Acme reports third quarter results. It raised its guidance.")
    assert ev.kind == "results" and "guidance" in ev.tags


@pytest.mark.parametrize(
    ("headline", "kind", "major"),
    [
        ("Acme Reports Third Quarter 2026 Results", "results", True),
        ("Acme to Announce Third Quarter Results on November 4", "results_date", False),
        ("Acme to Acquire Widget Co. for $2 Billion", "acquisition", True),
        ("Acme Announces Three-for-One Stock Split", "split", True),
        ("Acme Names Ann Lee Chief Financial Officer", "executive_change", True),
        ("Acme Declares Quarterly Dividend", "capital_return", False),
        ("Acme Opens New Office in Austin", "press_release", False),
    ],
)
def test_press_release_headlines(headline, kind, major):
    ev = ne.classify_release(headline)
    assert ev.kind == kind and ev.major is major


# ------------------------------------------------------------------ industry events come from the library
@pytest.mark.parametrize(
    ("module", "headline", "key"),
    [
        ("pharma_biotech", "Acme Announces Positive Topline Results From Phase 3 Trial", "trial_results"),
        ("pharma_biotech", "FDA Approves Acme's New Drug", "regulatory_decision"),
        ("airlines", "Acme Air Reports November Traffic Results", "traffic_update"),
        ("utilities", "Commission Approves Settlement in Acme Power's General Rate Case", "rate_case"),
        ("banks", "Acme Bank Announces Stress Capital Buffer", "capital_requirement"),
    ],
)
def test_industry_events_apply_to_their_industry_only(module, headline, key):
    ev = ne.classify_release(headline, "", module)
    assert ev.kind == key and ev.industry is not None and ev.affects
    other = ne.classify_release(headline, "", "software_saas")
    assert other.kind != key  # a software company's release is not read as a trial or a rate case
    assert ne.classify_release(headline).kind != key  # nor is a company no module covers


def test_every_library_event_is_well_formed():
    import re

    seen = 0
    for m in lib.modules():
        for e in ne.industry_events(m.id):
            seen += 1
            assert e["label"] and 1 <= int(e["importance"]) <= 4
            for w in e["words"]:
                re.compile(w)
            for a in e["affects"]:
                assert a["why"] and (a["stage"] == "mna" or 1 <= int(a["stage"]) <= 6)
    assert seen >= 10
    assert ne.industry_events("generic") == [] and ne.industry_events(None) == []


def test_no_event_rule_names_a_company():
    import json

    text = json.dumps([ne.industry_events(m.id) for m in lib.modules()]).lower()
    for name in ("adobe", "jpmorgan", "delta", "exxon", "pfizer", "nvidia"):
        assert name not in text


# ------------------------------------------------------------------ Form 4 and Schedule 13D/13G
def test_form4_large_sale_purchase_and_routine():
    sale = ne.insider_filing(form4("S", 20000, 100.0))
    assert sale.issuer_cik == CIK and sale.sold_usd == 2_000_000 and sale.importance == ne.MAJOR
    assert "Chief Financial Officer" in ne.insider_headline(sale) and "$2.0 million" in ne.insider_headline(
        sale
    )
    small = ne.insider_filing(form4("S", 500, 100.0))
    assert small.importance == ne.ROUTINE
    buy = ne.insider_filing(form4("P", 2000, 100.0))
    assert buy.bought_usd == 200_000 and buy.importance == ne.MAJOR  # purchases matter at a lower size
    planned = ne.insider_filing(form4("S", 20000, 100.0, plan=True))
    assert planned.importance == ne.ROUTINE and planned.listed and "10b5-1" in ne.insider_headline(planned)
    grant = ne.insider_filing(form4("A", 20000, 0.0))
    assert not grant.open_market and grant.importance == ne.ROUTINE
    assert ne.insider_filing("<html>not a form</html>") is None


def test_schedule_13g_holder_and_stake():
    h = ne.holder_filing(schedule13(holder="Big Fund LP", pct="6.3"))
    assert h.issuer_cik == CIK and h.holders == ["Big Fund LP"] and h.percent == 6.3
    assert h.shares == 1_500_000 and h.event_date == "2026-09-30"
    assert ne.holder_filing("<html>an old paper schedule</html>") is None
    assert ne.holder_form("SCHEDULE 13D/A") == "13D" and ne.holder_form("SC 13G") == "13G"
    assert ne.holder_form("13F-HR") == ""


def test_index_parties():
    page = (
        '<span class="companyName">ACME CORP (Subject)<br/><acronym>CIK</acronym>: <a>0000012345 (see)</a></span>'
        '<span class="companyName">BIG FUND LP (Filed by)<br/><acronym>CIK</acronym>: <a>0000099999 (see)</a></span>'
    )
    got = ne.index_parties(page)
    assert got["subject"] == [("ACME CORP", "0000012345")] and got["filed by"][0][0] == "BIG FUND LP"


def test_results_slides_filed_beside_the_release_are_not_a_second_results_alert():
    slides = ne.classify_filing(
        "8-K", "7.01,9.01", "JPMORGAN CHASE & CO. EARNINGS PRESENTATION SLIDES - FINANCIAL RESULTS - 3Q26"
    )
    assert slides.kind == "results_materials" and slides.importance == ne.NOTABLE
    # ... whatever the deck says further down about buybacks
    deck = "Acme Earnings Presentation, third quarter. Common dividend of $4.4B and share repurchases."
    assert ne.classify_filing("8-K", "7.01", deck).kind == "results_materials"
    assert ne.classify_filing("8-K", "2.02,9.01", "Acme Reports Third Quarter 2026 Results").kind == "results"
    assert ne.classify_release("Acme Announces $2 Billion Share Repurchase Program").kind == "capital_return"
