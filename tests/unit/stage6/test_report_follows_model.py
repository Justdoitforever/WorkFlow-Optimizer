"""Report text follows the model and its sources (SaaS rehearsal gap 9), for any template:

* the business-model sentence is read from the approved Stage 4 build (SaaS, bank, general), never from
  the industry pack's driver names;
* a risk's mitigant is specific to that risk or is said to be missing; no sentence is given twice;
* a key-metric name and a risk title are well-formed names, repaired from the heading or left out;
* broker quotes go through the document screen and carry no page furniture;
* a decided section whose figures changed gets a redraft proposal that shows the change and touches only
  the sentences the analyst did not edit;
* one fiscal-year style, and consensus claims carry the date the consensus was taken.

Synthetic text and the SEC fixtures; no company or sector is named in the rules."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from erw.domain.models import StageId
from erw.domain.stages.stage6_templates import template_for
from erw.ingest import name_check, research_extract
from erw.services import doc_screen
from erw.services import report_doc as rd
from erw.services import report_draft as rdft
from erw.services.report_draft import build, stale
from erw.services.report_draft import risks as rk
from erw.services.report_draft.writer import ASSUMPTION, CONSENSUS, Writer
from tests.unit.engine import test_bank_model as bank_tests
from tests.unit.engine import test_saas_model as saas_tests
from tests.unit.exhibits.test_exhibits import industrial
from tests.unit.stage4.test_driver_tree import company, propose, seg
from tests.unit.stage4.test_segment_build import accept_all
from tests.unit.stage6.test_report_draft import FILLER, _draft, _tenk_client

REV = {2022: 800.0, 2023: 880.0, 2024: 960.0, 2025: 1000.0}


# ------------------------------------------------------------------ names
@pytest.mark.parametrize(
    "text",
    [
        "inherently variable at our customers' discretion",
        "As of October",
        "As of October 31",
        "of the",
        "which grew",
        "approximately",
        "cost- of revenue",
    ],
)
def test_a_sentence_fragment_is_not_a_metric_name(text: str) -> None:
    assert name_check.problem(text), text


@pytest.mark.parametrize(
    "text",
    [
        "Net revenue retention rate",
        "Monthly active users",
        "Customers with ARR over $100,000",
        "ARR",
        "Paid members",
        "Dollar-based net retention",
        "Net interest margin",
        "Comparable sales growth",
        "Early-stage pipeline",
    ],
)
def test_a_measure_keeps_its_name(text: str) -> None:
    assert name_check.problem(text) == "", text


@pytest.mark.parametrize(
    "text",
    [
        "Failure to -scale and adapt existing technology",
        "Third-party developers and vendors do not continue",
        "Sales to larger enterprise customers may involve",
        "May be subject to risks from governmental",
        "Success depends in part on continued services",
    ],
)
def test_a_clause_or_a_cut_word_is_not_a_title(text: str) -> None:
    assert name_check.problem(text, "title"), text


def test_document_kpis_are_not_made_from_the_middle_of_a_sentence() -> None:
    for s in (
        "Consumption is inherently variable at our customers' discretion and was 126% of the prior level.",
        "Usage that is inherently variable at our customers' discretion was 126%.",
        "As of October 31, 2026 the balance of 4,512 contracts remained.",
    ):
        assert research_extract.general_kpis(s, "FY2026", 1) == [], s
    for s, label in (
        ("Net revenue retention was 126%.", "Net revenue retention"),
        ("Dollar-based net retention was 126%.", "Dollar-based net retention"),
        ("Paid members were 4,512,000.", "Paid members"),
    ):
        assert [st.label for st in research_extract.general_kpis(s, "FY2026", 1)] == [label]


# ------------------------------------------------------------------ risk titles
HEADINGS = {
    "We may not timely and cost-effectively scale and adapt our existing technology to meet our customers’ "
    "performance and other requirements.": "Failure to scale and adapt existing technology",
    "If we do not effectively expand and train our direct sales force, we may be unable to add new "
    "customers, and our business will be adversely affected.": "Failure to expand direct sales force",
    "Sales to larger enterprise customers may involve more time-consuming and expensive sales cycles, all "
    "of which could harm our business.": "Sales to larger enterprise customers",
    "We may be subject to risks from governmental sanctions and export and import controls that could "
    "impair our ability to compete.": "Governmental sanctions and export and import controls",
    "Our success depends in part on the continued services of our executive officers, as well as our other "
    "key employees.": "Dependence on continued services of executive officers",
    "We do business with federal, state, local, and foreign governments and agencies; as a result, we face "
    "heightened risks.": "Doing business with governments and agencies",
    "Any actual or perceived failure to comply with these requirements could have a material adverse "
    "effect on our business.": "Failure to comply with requirements",
}


@pytest.mark.parametrize("heading", list(HEADINGS))
def test_a_title_is_repaired_from_its_heading(heading: str) -> None:
    assert rk.title(heading, "Acme", ["Acme"]) == HEADINGS[heading]


def test_a_heading_no_title_can_be_made_from_gives_none_and_never_a_fragment() -> None:
    heading = "We or our third-party service providers could suffer disruptions, outages and defects."
    assert rk.title(heading, "Acme", ["Acme"]) == ""
    for h in [*HEADINGS, heading]:
        t = rk.title(h, "Acme", ["Acme"])
        assert t == "" or name_check.well_formed(t, "title"), t


TENK = f"""Annual report

Item 1. Business

We make industrial pumps and valves for water utilities and refineries. Our products are sold through
distributors in North America and Europe.

We hold multi-year service contracts with water utilities that diversify our revenue away from new orders.

{FILLER}

Item 1A. Risk Factors

Risks Related to Our Business

Demand for our pumps depends on capital spending by water utilities, which may decline.
Capital budgets at water utilities vary with rates, and a delay in orders reduces our revenue. {FILLER}

We or our component suppliers could suffer disruptions, outages and defects that delay shipments.
A single foundry casts most of our pump housings. {FILLER}

Our pricing could come under pressure from larger manufacturers of pumps and valves.
Larger manufacturers bundle pumps with controls and discount the bundle. {FILLER}

Item 1B. Unresolved Staff Comments

None.
"""


def test_risks_get_their_own_mitigant_or_say_none_and_fragments_are_left_out(tmp_path: Any) -> None:
    d = _draft(industrial(), "cfa_research_challenge", client=_tenk_client(tmp_path, tenk=TENK), edgar=True)
    names = [r.name for r in d.risks]
    assert names and all(name_check.well_formed(n, "title") for n in names)
    assert not any("suffer" in n or n.startswith(("We ", "Or")) for n in names)
    # the heading no title could be made from is listed, not printed as a fragment
    assert any("no well-formed title" in p and "component suppliers" in p for p in d.problems)
    # one 10-K sentence is the mitigant of at most one risk
    given = [r.mitigation for r in d.risks if r.mitigation]
    assert len(given) == len(set(given))
    assert any("multi-year service contracts" in m for m in given)
    body = next(s.body for s in d.sections if s.topic == "risks")
    without = sum(1 for r in d.risks if not r.mitigation)
    assert body.count("none specific to this risk was found") == without and without >= 1
    # what limits the damage from any risk is said once, not as each risk's mitigant
    assert body.count("Against all of them") <= 1
    assert body.count("limits the financial damage") <= 1 and body.count("leaves a cushion") <= 1


def test_an_operating_loss_is_never_called_a_cushion() -> None:
    from erw.services.report_draft import sections

    f = SimpleNamespace(financial=False, last="FY25", h=lambda k: {"op_margin": -0.306}.get(k))
    assert sections._cushion(SimpleNamespace(f=f)) == ""  # type: ignore[arg-type]
    f = SimpleNamespace(financial=False, last="FY25", h=lambda k: {"op_margin": 0.2}.get(k))
    assert "20.0%" in sections._cushion(SimpleNamespace(f=f))  # type: ignore[arg-type]


# ------------------------------------------------------------------ the business-model sentence
@pytest.fixture(scope="module")
def saas_models() -> dict[str, dict[str, Any]]:
    return {tk: saas_tests._model(tk) for tk in saas_tests.NAMES}


def test_each_saas_build_is_described_as_itself(saas_models: dict[str, dict[str, Any]]) -> None:
    said = {tk: build.revenue_build(m) for tk, m in saas_models.items()}
    assert len(set(said.values())) == len(said)  # four builds, four sentences
    for tk, m in saas_models.items():
        mode = m["schedules"]["base"]["saas"]["revenue_mode"]
        text = said[tk] or ""
        want = {
            "arr": "ARR",
            "retention": "net revenue retention on last year's revenue",
            "crpo": "current remaining performance obligations",
            "customers": "revenue per customer",
            "subscription": "growth in subscription revenue",
        }[mode]
        assert want in text, (tk, mode, text)
        assert "customers x ARPU" not in text and "new bookings" not in text
        # the figures are the base case's own first-year drivers
        period = m["schedules"]["base"]["periods"][0]
        assert f"FY{period[4:6]}E" in text, text


def test_a_bank_build_is_the_spread_or_the_margin() -> None:
    text = build.revenue_build(bank_tests._model("usb_bank")) or ""
    assert "net interest income built from the balance sheet" in text and "fee income" in text
    assert "loan growth" in text
    # without the interest lines the margin is assumed, and the sentence says that build
    lean = bank_tests._model("usb_bank", drop=("interest_income", "interest_expense"))
    if not lean["schedules"]["base"]["bank"].get("spread", {}).get("mode"):
        assert "average earning assets times the net interest margin" in (build.revenue_build(lean) or "")


def test_a_general_build_is_its_driver_trees_or_its_growth_rate() -> None:
    facts = company(REV)
    for member, share in {"alpha": 0.6, "beta": 0.4}.items():
        facts += seg(
            "segment",
            "revenues",
            f"{member}member",
            member.capitalize(),
            {y: v * share for y, v in REV.items()},
        )
    payload, trees = propose(facts)
    out = accept_all(payload, trees)
    text = build.revenue_build(out) or ""
    assert "Alpha" in text and "Beta" in text and "growth rate" in text
    payload, trees = propose(company(REV))
    plain = build.revenue_build(accept_all(payload, trees)) or ""
    assert "one growth rate for total revenue" in plain
    # no approved forecast: nothing is said about how revenue is modelled
    assert build.revenue_build({}) is None and build.revenue_build(None) is None


def test_the_business_section_says_the_models_build_not_the_packs_drivers(
    saas_models: dict[str, dict[str, Any]],
) -> None:
    pack_drivers = [
        {"name": "Customers x ARPU", "kind": "revenue"},
        {"name": "Net revenue retention", "kind": "revenue"},
        {"name": "New bookings / RPO", "kind": "revenue"},
    ]

    def inh(ticker: str, forecast: dict[str, Any]) -> dict[str, Any]:
        return {
            StageId.BRIEF.key: {
                "company": {"name": saas_tests.NAMES[ticker], "ticker": ticker.upper()},
                "as_of_date": "2026-12-09",
                "framing": "sell_side",
            },
            StageId.BUSINESS.key: {"industry_pack_id": "software_saas", "driver_tree": pack_drivers},
            StageId.HISTORY.key: {"facts": saas_tests.saas_facts(ticker)},
            StageId.FORECAST.key: forecast,
            StageId.VALUATION.key: {},
        }

    def business(i: dict[str, Any]) -> str:
        src = rdft.load(None, i, {}, context={}, edgar=False)
        d = rdft.draft(src, template_for("sell_side", "cfa_research_challenge"))
        return next(s.body for s in d.sections if s.topic == "business")

    for tk in ("snow", "crm"):
        body = business(inh(tk, saas_models[tk]))
        assert f"We model revenue from {build.revenue_build(saas_models[tk])}" in body.replace("FY20", "FY")
        assert "We model revenue from customers x ARPU" not in body
    # no approved forecast: Stage 2's drivers are named as Stage 2's, not as the model
    body = business(inh("snow", {}))
    assert "We model revenue from" not in body
    assert "Stage 2 names customers x ARPU" in body and "no forecast is approved yet" in body


# ------------------------------------------------------------------ broker quotes
def test_a_quote_carries_no_page_furniture() -> None:
    c = doc_screen.clean_quote
    assert c("(-) RPO grew 8% y/y and cRPO grew 9% y/y, slower than before.").startswith("RPO grew 8%")
    assert "non-GAAP EPS" in c("F4Q non- GAAP EPS guidance of $6.30 is better than expected.")
    assert "newly-acquired" in c("The newly -acquired business is in the guide for the year.")
    side = c(
        "Total ARR exited the quarter at $27.50B, while free cash flow of $2.44B tracked Quarterly "
        "Forecasts (FYE Nov) meaningfully above expectations."
    )
    assert "Quarterly Forecasts" not in side and "tracked meaningfully above expectations" in side
    assert c("Growth is trending towards mid-single\ufffe digits this year.").endswith(
        "mid-single-digits this year."
    )
    assert c("Margins held in the quarter. © COPYRIGHT 2026, A Broker LLC").endswith("in the quarter.")
    # ordinary words are not furniture
    plain = "Revenue grew 12% and the key data business held its margins."
    assert c(plain) == plain
    assert c("•  ") == ""


def test_page_furniture_and_tables_are_never_broker_sentences() -> None:
    from erw.services.report_draft.analysis import broker_sentences

    page = (
        "Acme reported revenue growth of 12% and guided to a stronger second half of the year. "
        "(-) Acme services revenue declined as the company moves customers to subscriptions over time. "
        "Source: Company data, Broker estimates for Acme. "
        "Acme Rating history and price target history are shown in the chart on the next page here."
    )
    src = SimpleNamespace(
        company="Acme Corp",
        ticker="ACME",
        data=SimpleNamespace(business={}, broker_views=[]),
        docs=[
            {
                "doc_type": "broker_report",
                "doc_id": "doc_1",
                "broker": "Broker",
                "report_date": "2026-10-01",
                "text": [page],
            }
        ],
    )
    quotes = [q.text for q in broker_sentences(src)]  # type: ignore[arg-type]
    assert any(q.startswith("Acme reported revenue growth") for q in quotes)
    assert any(q.startswith("Acme services revenue declined") for q in quotes)  # the bullet is gone
    assert not any("Source:" in q or "price target history" in q for q in quotes)


# ------------------------------------------------------------------ stale drafts
def _view() -> dict[str, Any]:
    drafted = [
        "We set the 12-month price target at $336.77 using 40% EV/FCF.",
        "The shares trade at 7.1x on the same basis, against our 8.5x.",
        "We rate the shares Buy.",
        "Our DCF implies 11.8x, a cross-check on the multiple.",
    ]
    body = " ".join(drafted[:3]) + " The analyst added this sentence. " + drafted[3].replace("11.8x", "12x")
    return {
        "sections": [{"id": "s7", "title": "Valuation", "body": body}],
        "claims": [{"text": t, "claim_type": "analyst_assumption", "section_id": "s7"} for t in drafted],
    }


FRESH = [
    {
        "text": "We set the 12-month price target at $301.10 using 40% EV/FCF.",
        "claim_type": "analyst_assumption",
    },
    {
        "text": "The shares trade at 7.1x on the same basis, against our 8.5x.",
        "claim_type": "analyst_assumption",
    },
    {"text": "Our DCF implies 10.2x, a cross-check on the multiple.", "claim_type": "analyst_assumption"},
]


def test_only_untouched_drafted_sentences_with_changed_figures_are_stale() -> None:
    view = _view()
    st = stale.find(view, view["sections"][0], FRESH)
    assert st.replace == [
        (
            "We set the 12-month price target at $336.77 using 40% EV/FCF.",
            "We set the 12-month price target at $301.10 using 40% EV/FCF.",
        )
    ]
    # the DCF sentence was edited by the analyst (12x): it is theirs now, and is not proposed
    assert not any("DCF" in old for old, _ in st.replace)
    # a drafted sentence the stages no longer produce is listed, and left alone
    assert st.gone == ["We rate the shares Buy."]
    text = stale.summary("Valuation", st)
    assert "$336.77" in text and "$301.10" in text and "We rate the shares Buy." in text
    # nothing changed: nothing is proposed
    same = [{"text": c["text"]} for c in view["claims"]]
    assert not stale.find(view, view["sections"][0], same)


def test_accepting_a_redraft_replaces_those_sentences_and_nothing_else() -> None:
    view = _view()
    st = stale.find(view, view["sections"][0], FRESH)
    value = stale.proposal_value(view["sections"][0], st)
    assert "Was: We set the 12-month price target at $336.77" in value["body"]
    out = rd.merge_drafts({**view, "draft_sections": [value]})
    body = out["sections"][0]["body"]
    assert "$301.10" in body and "$336.77" not in body
    assert "The analyst added this sentence." in body and "Our DCF implies 12x" in body
    assert "Redraft:" not in body and "Was:" not in body  # the proposal's own text is not added
    assert any(c["text"].startswith("We set the 12-month price target at $301.10") for c in out["claims"])
    assert not any("$336.77" in c["text"] for c in out["claims"])
    # the analyst edits the sentence after the redraft was proposed: accepting then leaves it alone
    later = _view()
    later["sections"][0]["body"] = later["sections"][0]["body"].replace("$336.77", "$340")
    kept = rd.merge_drafts({**later, "draft_sections": [value]})
    assert "$340" in kept["sections"][0]["body"] and "$301.10" not in kept["sections"][0]["body"]


def test_the_agent_proposes_a_redraft_for_a_decided_section_whose_figures_changed() -> None:
    from erw.agents.stage6_view import ViewAgent
    from tests.unit.stage6.test_report_prose import _ctx

    inh = industrial()
    first = ViewAgent(edgar=False).propose(_ctx(inh))
    drafts = [p.proposed_value for p in first if p.target_path == "draft_sections[]"]
    view = rd.merge_drafts({"draft_sections": drafts})
    sec = next(s for s in view["sections"] if any(ch.isdigit() for ch in s["body"]))
    claim = next(
        c for c in view["claims"] if c["section_id"] == sec["id"] and any(ch.isdigit() for ch in c["text"])
    )
    # the report as accepted earlier printed another figure in one drafted sentence
    import re

    old = re.sub(r"\d", "7", claim["text"], count=1)
    if old == claim["text"]:
        old = re.sub(r"\d", "3", claim["text"], count=1)
    sec["body"] = sec["body"].replace(claim["text"], old)
    claim["text"] = old
    ctx = _ctx(inh)
    ctx.current_payload = view
    again = ViewAgent(edgar=False).propose(ctx)
    redrafts = [p for p in again if p.target_path == "draft_sections[]" and p.proposed_value.get("_replace")]
    assert len(redrafts) == 1
    assert redrafts[0].proposed_value["title"] == sec["title"]
    assert stale.plain(old) in redrafts[0].rationale and "your own edits stay" in redrafts[0].rationale
    # sections that still match are not proposed again
    assert not [
        p for p in again if p.target_path == "draft_sections[]" and not p.proposed_value.get("_replace")
    ]


TABLE = "| $m | FY26 | FY27E |\n|---|---|---|\n| Revenue | 100 | {} |\n| EPS | 1.00 | 1.20 |"


def _estimates(table: str = TABLE.format(110)) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    """(the report, today's draft of the section, its claims): the estimates paragraph is worded anew."""
    drafted = [
        "Revenue was $100m.",
        "These are our first estimates.",
        "Our target is $50.00.",
        "Cash was $9m.",
    ]
    body = (
        f"{table}\n\n{drafted[0]}\n\n{drafted[1]} {drafted[2]}\n\n{drafted[3]}\n\nMy own paragraph: $50.00."
    )
    view = {
        "sections": [{"id": "s6", "title": "Estimates", "body": body}],
        "claims": [{"text": t, "claim_type": "reported_fact", "section_id": "s6"} for t in drafted],
    }
    new = ["Revenue was $100m.", "We raise our target 10% to $55.00 (from $50.00).", "Cash was $9m."]
    fresh = "\n\n".join([TABLE.format(120), *new])
    return view, fresh, [{"text": t, "claim_type": "analyst_assumption"} for t in new]


def test_a_paragraph_worded_anew_and_the_engines_table_are_replaced_whole() -> None:
    view, fresh, claims = _estimates()
    st = stale.find(view, view["sections"][0], claims, fresh, [TABLE.format(110) + "\n\nRevenue was $100m."])
    assert not st.gone and not st.tables and len(st.replace) == 2
    value = stale.proposal_value(view["sections"][0], st)
    assert "Revenue: 100 | 110." in value["body"] and "Revenue: 100 | 120." in value["body"]
    assert "EPS" not in value["body"]  # only the rows that changed are shown
    out = rd.merge_drafts({**view, "draft_sections": [value]})
    body = out["sections"][0]["body"]
    assert "| Revenue | 100 | 120 |" in body and "first estimates" not in body
    assert "We raise our target 10% to $55.00 (from $50.00)." in body and "My own paragraph: $50.00." in body
    assert [c["text"] for c in out["claims"]] == [c["text"] for c in claims]  # labels follow the text
    assert out["claims"][1]["section_id"] == "s6"


def test_a_table_or_paragraph_the_analyst_changed_is_named_and_left() -> None:
    mine = TABLE.format(115)
    view, fresh, claims = _estimates(mine)
    body = view["sections"][0]["body"].replace("first estimates.", "first estimates, and we like them.")
    view["sections"][0]["body"] = body
    st = stale.find(view, view["sections"][0], claims, fresh, [TABLE.format(110)])
    assert st.replace == [] and "$m | FY26 | FY27E" in st.review() and "Our target is $50.00." in st.review()
    # the engine's earlier text is not known: a table is not taken for the engine's
    view, fresh, claims = _estimates()
    assert stale.find(view, view["sections"][0], claims, fresh, []).tables


def test_an_old_figure_in_a_sentence_the_analyst_edited_is_named() -> None:
    view = _view()
    view["sections"][0]["body"] = view["sections"][0]["body"].replace("40% EV/FCF.", "40% EV/FCF, as agreed.")
    st = stale.find(view, view["sections"][0], FRESH)
    assert "$336.77 is now $301.10" in st.review() and not any("$336.77" in o for o, _ in st.replace)


def _rerun(price_target: float | None = None, readable: bool = True) -> tuple[dict[str, Any], list[Any]]:
    """The report written on one valuation, then the agent on another: (the report, its proposals)."""
    import copy

    from erw.agents.stage6_view import ViewAgent
    from tests.unit.stage6.test_report_prose import _ctx

    before = industrial()
    after = copy.deepcopy(before)
    scale = 1.1
    for inh, k in ((before, 1.0), (after, scale)):
        inh["valuation"]["price_target"] = {
            "target": 50.0 * k,
            "method": "pe",
            "multiple": 15.0,
            "cases": {"downside": {"target": 40.0 * k}, "upside": {"target": 60.0 * k}},
        }
    view: dict[str, Any] = {}
    ctx = _ctx(before)
    ctx.current_payload = view
    if price_target is not None:
        ctx.current_payload = view = {"price_target": price_target}
    first = ViewAgent(edgar=False).propose(ctx)
    for p in first:
        if p.target_path in stale.FIELDS:
            view[p.target_path] = p.proposed_value
    view["draft_sections"] = [p.proposed_value for p in first if p.target_path == "draft_sections[]"]
    view = rd.merge_drafts(view)
    again = _ctx(after)
    again.current_payload = view
    again.previous = lambda: [before] if readable else [{"valuation": 7}]
    return view, ViewAgent(edgar=False).propose(again)


def test_the_target_the_engine_filled_moves_with_the_valuation_and_the_text_uses_it() -> None:
    view, props = _rerun()
    assert view["price_target"] == 50.0
    new = {p.target_path: p.proposed_value for p in props if p.target_path in stale.FIELDS}
    assert new["price_target"] == 55.0 and new["fair_value_range"] == [44.0, 66.0]
    assert "$55.00" in new["report_title"]
    text = " ".join(
        n for p in props if p.target_path == "draft_sections[]" for _, n in p.proposed_value["_replace"]
    )
    assert "$55.00" in text


def test_a_target_of_the_analysts_own_is_not_moved_and_the_text_keeps_it() -> None:
    view, props = _rerun(price_target=47.0)
    assert view["price_target"] == 47.0
    assert "price_target" not in [p.target_path for p in props]
    for p in props:
        if p.target_path == "draft_sections[]":
            assert not any(
                "$47.00" in o and "$55.00" in n and "$47.00" not in n for o, n in p.proposed_value["_replace"]
            )


def test_when_the_earlier_inputs_cannot_be_read_no_field_is_moved() -> None:
    _, props = _rerun(readable=False)
    assert not [p for p in props if p.target_path in stale.FIELDS]


# ------------------------------------------------------------------ one year style, dated consensus
def test_everything_the_engine_writes_uses_one_fiscal_year_style() -> None:
    w = Writer()
    w.say("FY2027E is set by the quarters reported so far (Q4 FY2027 from Q4 FY2026)", ASSUMPTION)
    w.note("fiscal 2026 could not be read")
    w.bullet("Operating leverage to 7.4% in FY2031E", ASSUMPTION)
    w.table([["Measure", "Period"], ["RPO", "Q3 FY2026"]])
    body = w.body()
    assert "| RPO | Q3 FY26 |" in body
    assert "FY27E is set" in body and "Q4 FY27 from Q4 FY26" in body and "FY31E" in body
    assert "FY20" not in body and "fiscal 2026" not in body
    assert all("FY20" not in c["text"] for c in w.claims)


def test_a_consensus_claim_carries_the_date_the_consensus_was_taken() -> None:
    src = SimpleNamespace(
        docs=[
            {"doc_id": "doc_1", "report_date": "2026-10-01"},
            {"doc_id": "doc_2", "report_date": "2026-11-15"},
        ],
        data=SimpleNamespace(as_of="2026-12-09"),
    )
    cited = {"claim_type": CONSENSUS, "text": "The brokers expect more.", "evidence_ids": ["doc_1", "doc_2"]}
    assert rdft._dated(cited, src)["as_of"] == "2026-11-15"  # type: ignore[arg-type]
    plain = {"claim_type": CONSENSUS, "text": "The Street expects more.", "evidence_ids": []}
    assert rdft._dated(plain, src)["as_of"] == "2026-12-09"  # type: ignore[arg-type]
    fact = {"claim_type": "reported_fact", "text": "Revenue was $1,000m.", "evidence_ids": []}
    assert "as_of" not in rdft._dated(fact, src)  # type: ignore[arg-type]
    # no date known: none is made up
    undated = SimpleNamespace(docs=[], data=SimpleNamespace(as_of=""))
    assert "as_of" not in rdft._dated(plain, undated)  # type: ignore[arg-type]
