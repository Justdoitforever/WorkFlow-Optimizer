"""Stage 6's ESG and governance section, drafted from the ESG facts accepted in Stage 2."""

from __future__ import annotations

import copy
from typing import Any

from erw.domain.models import ClaimType, StageId
from erw.domain.stages.stage6_templates import template_for
from erw.services import report_draft as rdft
from erw.services import report_quality as rq
from erw.services.check_result import PASS
from tests.unit.exhibits.test_exhibits import industrial

URL = "https://www.sec.gov/Archives/edgar/data/1/0001-26-000010/def14a.htm"
TENK_URL = "https://www.sec.gov/Archives/edgar/data/1/0001-26-000005/10k.htm"


def item(name: str, pillar: str, topic: str, detail: str, url: str = URL, **kw: Any) -> dict[str, Any]:
    return {
        "name": name,
        "pillar": pillar,
        "topic": topic,
        "detail": detail,
        "material": kw.pop("material", True),
        "sources": [{"source_type": "DEF 14A", "url": url, "quote": detail[:60]}],
        **kw,
    }


ITEMS = [
    item(
        "Board independence",
        "G",
        "board_independence",
        "8 of the 9 director nominees are independent.",
        value=8 / 9,
    ),
    item(
        "Board leadership",
        "G",
        "board_leadership",
        "The chief executive is also chair of the board, with a lead independent director.",
        extra={"kind": "combined", "lead": True},
    ),
    item(
        "Say-on-pay vote",
        "G",
        "say_on_pay",
        "At the last annual meeting, 60% of the votes cast approved executive pay in the say-on-pay vote.",
        value=0.6,
    ),
    item("CEO pay ratio", "G", "pay_ratio", "The CEO's pay is 180 times the median employee's.", value=180.0),
    item(
        "Major holders",
        "G",
        "major_holders",
        "Holders of 5% or more listed in the proxy: Big Index Fund Group (9.1%).",
    ),
    item(
        "Voting structure",
        "G",
        "control",
        "Each share of common stock carries one vote.",
        extra={"dual_class": False},
    ),
    item(
        "Headcount",
        "S",
        "human_capital",
        "Acme employed 12,500 people at the end of 2025.",
        TENK_URL,
        topic_label="Human capital",
    ),
    item(
        "Greenhouse gas emissions",
        "E",
        "ghg_emissions",
        "Changes in greenhouse gas emissions rules could raise Acme's energy costs.",
        TENK_URL,
        topic_label="Greenhouse gas emissions",
    ),
]


def with_esg(items: list[dict[str, Any]]) -> dict[str, Any]:
    inh = copy.deepcopy(industrial())
    inh[StageId.BUSINESS.key] = {
        **inh[StageId.BUSINESS.key],
        "industry_pack_id": "industrials",
        "esg_items": items,
    }
    return inh


def draft(inh: dict[str, Any]) -> rdft.Draft:
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    return rdft.draft(src, template_for("sell_side", "cfa_research_challenge"))


def test_esg_section_is_drafted_from_stage2_facts_with_labels_and_citations():
    d = draft(with_esg(ITEMS))
    sec = next(s for s in d.sections if s.topic == "esg")
    body = sec.body
    for heading in ("Governance: the board", "Management incentives and pay", "Ownership", "Environmental"):
        assert heading in body
    facts = [c for c in sec.claims if c["claim_type"] == ClaimType.REPORTED_FACT.value]
    assert any("8 of the 9" in c["text"] and URL.split("#")[0] in c["evidence_ids"][0] for c in facts)
    assert all(c["claim_type"] in {t.value for t in ClaimType} for c in sec.claims)
    # the view on governance is judgment, with the thresholds it applies
    judg = [c["text"] for c in sec.claims if c["claim_type"] == ClaimType.ANALYST_JUDGMENT.value]
    assert any("60% in the say-on-pay vote, below the 70%" in t for t in judg)
    assert any("one share, one vote" in t for t in judg)
    # what it means for the valuation: the discount rate carries no ESG premium unless the analyst sets one
    assert "cost of equity" in body
    # the scorecard exhibit
    assert "| Factor | Pillar | Material for the industry | What the filings show |" in body
    assert "8 of the 9 director nominees" in body.split("| Factor |")[1]


def test_the_cfa_esg_criteria_pass_with_the_drafted_section():
    inh = with_esg(ITEMS)
    d = draft(inh)
    view = {
        "layout": "cfa_research_challenge",
        "sections": [{"id": s.id, "title": s.title, "topic": s.topic, "body": s.body} for s in d.sections],
    }
    q = rq.evaluate(view, inh, rubric="cfa_research_challenge")
    by = {c.id: c for c in q.criteria()}
    for cid in ("esg.section", "esg.pillars", "esg.governance", "esg.stage2"):
        assert by[cid].status == PASS, (cid, [x.evidence for x in by[cid].checks])


def test_without_stage2_facts_or_edgar_the_section_says_what_is_missing():
    inh = with_esg([])
    d = draft(inh)
    sec = next(s for s in d.sections if s.topic == "esg")
    assert "could not be used" in sec.body
    assert not [c for c in sec.claims if c["claim_type"] == ClaimType.REPORTED_FACT.value]


def test_years_are_written_one_way_in_text_and_scorecard():
    turnover = item(
        "Employee turnover", "S", "human_capital_turnover", "During fiscal year 2025, turnover was 7%."
    )
    body = next(s for s in draft(with_esg([*ITEMS, turnover])).sections if s.topic == "esg").body
    assert "FY25" in body and "fiscal year 2025" not in body


# ------------------------------------------------------------------ optional ESG section, sell-side note
def test_the_sell_side_esg_section_is_optional():
    from erw.domain.stages.stage6_templates import report_template

    inh = with_esg(ITEMS)
    plain = report_template({}, inh)
    assert "ESG and governance" not in plain.section_titles()  # not in the note unless the analyst adds it
    chosen = report_template({"optional_sections": ["esg"]}, inh)
    titles = chosen.section_titles()
    assert titles.index("ESG and governance") == titles.index("Catalysts") - 1
    assert len(titles) == len(plain.section_titles()) + 1
    # the buy-side memo offers no ESG section: the choice changes nothing there
    buy = copy.deepcopy(inh)
    buy[StageId.BRIEF.key] = {**buy[StageId.BRIEF.key], "framing": "buy_side"}
    assert report_template({"optional_sections": ["esg"]}, buy) == report_template({}, buy)


def test_the_optional_section_is_drafted_short_with_labels_and_citations():
    from erw.domain.stages.stage6_templates import report_template

    inh = with_esg(ITEMS)
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    view = {"optional_sections": ["esg"]}
    d = rdft.draft(src, report_template(view, inh), view)
    sec = next(s for s in d.sections if s.title == "ESG and governance")
    assert "60% of the votes cast" in sec.body and "| Factor |" not in sec.body  # short: no scorecard
    assert "**" not in sec.body  # one paragraph, no run-in headings
    facts = [c for c in sec.claims if c["claim_type"] == ClaimType.REPORTED_FACT.value]
    assert facts and all(c["evidence_ids"] for c in facts)
    assert any(c["claim_type"] == ClaimType.ANALYST_JUDGMENT.value for c in sec.claims)
    # without the choice, the note has no ESG section
    plain = rdft.draft(src, report_template({}, inh))
    assert not any(s.topic == "esg" for s in plain.sections)


def test_the_choice_is_saved_from_the_editor():
    from app.pages.stage6_view import apply_edits, field_values

    view = {"optional_sections": ["esg"]}
    values = field_values(view)
    out = apply_edits(view, {}, {}, values, [], [])
    assert out["optional_sections"] == ["esg"]
    from erw.domain.stages.stage6_view import ViewOutput

    assert ViewOutput.model_validate({"optional_sections": ["esg"]}).optional_sections == ["esg"]
