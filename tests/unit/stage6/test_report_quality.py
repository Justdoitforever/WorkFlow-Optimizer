"""Report quality rubric: rubric files, scoring, what applies to which company, and the Quality tab."""

from __future__ import annotations

import copy
import sys
import types
from typing import Any

import pytest

from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.exhibits import report as exr
from erw.exhibits.data import gather
from erw.services import report_doc as rd
from erw.services import report_quality as rq
from erw.services.check_result import FAIL, NA, PARTIAL, PASS
from erw.services.report_quality import checks as ck
from tests.unit.exhibits.test_exhibits import bank, industrial

CFA = "cfa_research_challenge"
SELL = "sell_side_note"
BUY = "buy_side_memo"
# maximum points per section on CFA Institute's Research Report Evaluation Form
OFFICIAL = {
    "business": 5,
    "industry": 10,
    "summary": 15,
    "valuation": 20,
    "financials": 20,
    "risks": 15,
    "esg": 15,
}

FILL = (
    "This paragraph adds further detail so that the section is long enough to count as developed "
    "prose in a research report, with enough words for a reader to follow the reasoning from the "
    "evidence to the conclusion without having to open the model. "
) * 4

TEXT = {
    "Investment summary": (
        "We rate the shares Buy with a 12-month price target of $43.75.\n\n"
        "- Revenue growth of 10% a year is not in consensus estimates.\n"
        "- Margins expand as the Alpha segment scales; our EPS forecast is above the Street.\n"
        "- The valuation is undemanding: a DCF and peer multiples both point to upside.\n\n"
        "The main risk is a downturn in industrial demand. " + FILL
    ),
    "Business description": (
        "Acme sells industrial products and services to manufacturing customers through two segments. "
        "Revenue is driven by volume and pricing; the cost base is mostly materials and labour, so "
        "margin moves with input costs and capex needs are modest. " + FILL
    ),
    "Industry overview and competitive positioning": (
        "The addressable market is growing about 6% a year. Competitors include PEER, PEA and PEB; "
        "Acme holds a leading market share and its scale and switching costs form a durable advantage "
        "and moat against each competitor. " + FILL
    ),
    "Financial analysis": (
        "Revenue grew at a 10% CAGR and the operating margin held at 20%. Free cash flow conversion "
        "is strong and funds the dividend and buybacks. Net debt is low, leverage is under one turn "
        "and liquidity is ample. ROE of 25% and ROIC well above the cost of capital. " + FILL
    ),
    "Valuation": (
        "We value the shares with a DCF and cross-check with peer multiples. The discount rate, "
        "terminal growth and target multiple are set out in the exhibits. " + FILL
    ),
    "Investment risks": (
        "Demand downturn. Mitigation: a long order backlog. Input cost inflation. Mitigation: pricing "
        "clauses offset most of it. Customer concentration. Mitigation: contracts are multi-year. " + FILL
    ),
    "Environmental, social and governance": (
        "Environmental: emissions and energy use are falling. Social: workforce safety and employee "
        "turnover compare well. Governance: the board has a majority of independent directors, "
        "executive compensation is tied to returns, the CEO owns shares and insider ownership aligns "
        "management with shareholders. " + FILL
    ),
    "Catalysts": "Results and an investor day should test the thesis.",
    "Estimates and changes": "Our estimates sit above consensus on volume. " + FILL,
    "Disclosures and analyst certification": (
        "Personal research. The views expressed reflect the author's own opinion; the author holds no "
        "position in the shares and receives no compensation from the company."
    ),
}
RISKS = ["Demand downturn", "Input cost inflation", "Customer concentration"]


def inherited(two_methods: bool = True, segments: bool = True) -> dict[str, Any]:
    inh = copy.deepcopy(industrial(segments=segments))
    inh[StageId.BUSINESS.key] = {
        "peers": [{"ticker": t, "name": f"{t} Corp"} for t in ("PEER", "PEA", "PEB")],
        "esg_material": ["Emissions intensity"],
        "mgmt_governance": "Independent chair; pay tied to ROIC.",
    }
    if two_methods:
        val = inh[StageId.VALUATION.key]
        val["methods"] += [
            {"method": "pe", "case": c, "value_per_share": v, "weight": 0.4}
            for c, v in (("base", 44.0), ("upside", 52.0), ("downside", 31.0))
        ]
        val["comps"] = {"rows": [{"ticker": t, "pe": 18.0} for t in ("PEER", "PEA", "PEB")]}
    return inh


def strong(inh: dict[str, Any], titles: list[str] | None = None) -> dict[str, Any]:
    """A report with every part a professional report has, for the given outline."""
    titles = titles or list(rq.rubrics()[CFA]["outline"])
    view: dict[str, Any] = {
        "report_title": "Acme: growth the market has not priced",
        "sections": [{"id": f"s{i}", "title": t, "body": TEXT.get(t, FILL)} for i, t in enumerate(titles, 1)],
        "rating_or_conviction": "Buy",
        "price_target": 43.75,
        "fair_value_range": [30.0, 55.0],
        "market_view": "Consensus assumes 6% growth.",
        "variant_view": "We see 10% on Alpha volume.",
        "risks": list(RISKS),
        "catalysts": [
            {"event": "Q4 results", "date": "2027-02-10"},
            {"event": "Investor day", "date": "2027-05-20"},
        ],
        "disclaimer": "Personal research, not investment advice.",
        "claims": [],
        "exhibits": [],
    }
    d = gather(inh, view)
    for item in exr.default_set(d, view):
        view, _ = exr.add(view, item["chart"], item["section_id"])
    risk_sec = ck.Ctx(view, inh, rq.topics()).of_topic("risks")[0]["id"]
    view, _ = exr.add(view, "risk_matrix", risk_sec, settings="\n".join(f"{r} | 3 | 4" for r in RISKS))
    first = view["sections"][0]
    refs = " ".join(f"[[{e['id']}]]" for e in view["exhibits"])
    first["body"] += f"\n\nSee {refs}."
    view["claims"] = [
        {
            "text": "We rate the shares Buy with a 12-month price target of $43.75.",
            "claim_type": "analyst_judgment",
            "section_id": first["id"],
        }
    ]
    return rd.with_doc(view)


def weak(inh: dict[str, Any]) -> dict[str, Any]:
    return {
        "sections": [{"id": "s1", "title": "Summary", "body": "Good company. Buy."}],
        "risks": ["Competition"],
        "catalysts": [{"event": "Results", "date": ""}],
    }


def crit(q: rq.Quality, cid: str) -> rq.Criterion:
    return next(c for c in q.criteria() if c.id == cid)


# ------------------------------------------------------------------ rubric files
def test_rubrics_are_data_and_total_100_points():
    all_ = rq.rubrics()
    assert {CFA, SELL, BUY} <= set(all_)
    for rid, r in all_.items():
        assert rq.points(r) == pytest.approx(100), rid
        ids = [c["id"] for cat in r["categories"] for c in cat["criteria"]]
        assert len(ids) == len(set(ids)), rid
        for cat in r["categories"]:
            for c in cat["criteria"]:
                assert c["text"]
                if c.get("judgment"):
                    assert c.get("guidance") and not c.get("checks"), c["id"]
                else:
                    assert c.get("checks"), c["id"]
                    for chk in c["checks"]:
                        assert chk["check"] in ck.CHECKS, (c["id"], chk["check"])
                        for t in str(chk.get("topic") or "").split("|"):
                            assert not t or t in rq.topics(), (c["id"], t)


def test_cfa_rubric_uses_the_official_section_points():
    cats = {c["id"]: sum(x.get("points", 0) for x in c["criteria"]) for c in rq.rubrics()[CFA]["categories"]}
    assert {k: cats[k] for k in OFFICIAL} == OFFICIAL
    assert cats["requirements"] == 0  # report rules carry no points on the official form


def test_no_rubric_names_a_company_or_ticker():
    blob = "".join(p.read_text(encoding="utf-8") for p in rq.RUBRIC_DIR.glob("*.json")).lower()
    for word in ("adobe", "adbe", "nvidia", "nvda", "delta electronics", "cargojet"):
        assert word not in blob


def test_stage1_framing_picks_the_default_rubric_and_the_analyst_can_switch():
    assert rq.default_id({"brief": {"framing": "sell_side"}}) == SELL
    assert rq.default_id({"brief": {"framing": "buy_side"}}) == BUY
    assert rq.default_id({}) == BUY
    inh = {"brief": {"framing": "sell_side"}}
    assert rq.chosen({}, inh)["rubric"] == SELL
    assert rq.chosen({"quality": {"rubric": CFA}}, inh)["rubric"] == CFA
    assert rq.chosen({"quality": {"rubric": "gone"}}, inh)["rubric"] == SELL
    assert [o["value"] for o in rq.options()][:2] == [CFA, SELL]


# ------------------------------------------------------------------ high and low
def test_a_complete_report_scores_high_and_a_thin_one_low():
    inh = inherited()
    good = rq.evaluate(strong(inh), inh, rubric=CFA)
    bad = rq.evaluate(weak(inh), inh, rubric=CFA)
    assert good.pct is not None and good.pct >= 0.9, [(g.title, g.evidence) for g in good.gaps if g.lost]
    assert bad.pct is not None and bad.pct <= 0.4
    assert len([g for g in bad.gaps if g.lost]) > 10 > len([g for g in good.gaps if g.lost])
    # category scores follow: every scored category of the complete report is at least 75%
    assert all(c.pct >= 0.75 for c in good.categories if c.auto_points)


def test_sell_side_note_scores_high_on_its_own_rubric():
    inh = inherited()
    view = strong(inh, list(rq.rubrics()[SELL]["outline"]))
    q = rq.evaluate(view, inh, rubric=SELL)
    lost = {g.criterion: g for g in q.gaps if g.lost}
    # the one thing this run cannot have: Street estimates to compare with
    assert "estimates.consensus" in lost and "Street" in lost["estimates.consensus"].fix
    assert lost["estimates.consensus"].stage == "brief"
    assert q.pct is not None and q.pct >= 0.85, [(g.title, g.evidence) for g in lost.values()]
    assert crit(q, "estimates.changes").status == NA  # first report: no earlier estimates
    again = rq.evaluate(view, inh, rubric=SELL, prior_reports=1)
    assert crit(again, "estimates.changes").status in (PASS, PARTIAL, FAIL)


def test_an_empty_draft_still_scores_and_lists_what_to_write():
    inh = inherited()
    view = rd.ensure_sections({}, "Acme", list(rq.rubrics()[CFA]["outline"]))
    q = rq.evaluate(view, inh, rubric=CFA)
    assert q.pct is not None and q.pct < 0.5
    top = q.gaps[0]
    assert top.status == FAIL and top.fix.startswith("Write") and top.target.startswith("s")
    # one empty section is one gap: the checks that only need its text are folded into it
    esg = [g for g in q.gaps if "environmental" in g.title.lower() or "esg" in g.criterion]
    assert len([g for g in esg if g.target == top.target or "section" in g.criterion]) >= 1
    assert sum(g.criterion.startswith("esg.") and g.lost > 0 for g in q.gaps) <= 2
    assert rq.evaluate({}, {}, rubric=CFA).pct == 0  # nothing at all: no crash


# ------------------------------------------------------------------ checks: evidence and fixes
def test_one_method_is_a_gap_with_a_fix_that_points_at_stage5():
    inh = inherited(two_methods=False)
    q = rq.evaluate(strong(inh), inh, rubric=CFA)
    c = crit(q, "valuation.methods")
    assert c.status == PARTIAL and c.score == 0.5
    gap = next(g for g in q.gaps if g.criterion == "valuation.methods")
    assert gap.fix.startswith("Add a second valuation method in Stage 5") and gap.stage == "valuation"
    assert gap.lost == pytest.approx(2.0)
    assert "1 valuation method" in gap.evidence
    two = rq.evaluate(strong(inherited()), inherited(), rubric=CFA)
    assert crit(two, "valuation.methods").status == PASS
    # two DCF variants are one method
    inh["valuation"]["methods"].append(
        {"method": "dcf_exit_multiple", "case": "base", "value_per_share": 46.0}
    )
    assert crit(rq.evaluate(strong(inh), inh, rubric=CFA), "valuation.methods").status == PARTIAL


def test_front_page_needs_rating_target_price_and_upside():
    inh = inherited()
    view = strong(inh)
    assert crit(rq.evaluate(view, inh, rubric=CFA), "summary.front").status == PASS
    no_target = {**view, "price_target": None}
    c = crit(rq.evaluate(no_target, inh, rubric=CFA), "summary.front")
    assert c.status == PARTIAL and "price target" in c.checks[0].fix and c.checks[0].target == "fields"
    inh2 = copy.deepcopy(inh)
    inh2["valuation"]["wacc_build"].pop("share_price")
    inh2["valuation"]["reverse_dcf"].pop("price")
    c = crit(rq.evaluate(view, inh2, rubric=CFA), "summary.front")
    assert c.status == PARTIAL and c.checks[0].stage == "valuation"


def test_risks_need_three_each_rated_and_mitigated():
    inh = inherited()
    view = strong(inh)
    q = rq.evaluate(view, inh, rubric=CFA)
    assert [crit(q, f"risks.{k}").status for k in ("count", "rated", "mitigation", "matrix")] == [PASS] * 4
    fewer = {
        **view,
        "risks": RISKS[:2],
        "exhibits": [e for e in view["exhibits"] if e["chart"] != "risk_matrix"],
    }
    q = rq.evaluate(fewer, inh, rubric=CFA)
    assert crit(q, "risks.count").status == PARTIAL
    rated = crit(q, "risks.rated")
    assert rated.status == FAIL and "probability 1-5" in rated.checks[0].fix
    half = copy.deepcopy(view)
    for e in half["exhibits"]:
        if e["chart"] == "risk_matrix":
            e["settings"] = f"{RISKS[0]} | 2 | 5"
    assert crit(rq.evaluate(half, inh, rubric=CFA), "risks.rated").status == PARTIAL


def test_catalysts_need_dates():
    inh = inherited()
    view = strong(inh, list(rq.rubrics()[SELL]["outline"]))
    assert crit(rq.evaluate(view, inh, rubric=SELL), "catalysts.dated").status == PASS
    view["catalysts"][1]["date"] = ""
    c = crit(rq.evaluate(view, inh, rubric=SELL), "catalysts.dated")
    assert c.status == PARTIAL and "Investor day" in c.checks[0].fix


def test_every_exhibit_needs_a_source_and_broken_ones_are_named():
    inh = inherited()
    view = strong(inh)
    q = rq.evaluate(view, inh, rubric=CFA)
    assert crit(q, "requirements.sources").status == PASS
    view["exhibits"].append({"id": "ex_zzzz", "chart": "no_such_chart", "section_id": "s1"})
    c = crit(rq.evaluate(view, inh, rubric=CFA), "requirements.sources")
    assert c.status == PARTIAL and "cannot be drawn" in c.checks[0].fix
    # requirements carry no points (the unknown chart also costs a little under "report agrees with
    # the model", where erw.services.report_checks warns about it)
    assert c.points == 0 and rq.evaluate(view, inh, rubric=CFA).pct == pytest.approx(q.pct, abs=0.02)


def test_esg_section_is_checked_for_presence_and_the_three_pillars():
    inh = inherited()
    view = strong(inh)
    q = rq.evaluate(view, inh, rubric=CFA)
    assert crit(q, "esg.section").status == PASS and crit(q, "esg.pillars").status == PASS
    for s in view["sections"]:
        if s["title"].startswith("Environmental"):
            s["body"] = "Governance: the board is independent. " + FILL
    q = rq.evaluate(view, inh, rubric=CFA)
    c = crit(q, "esg.pillars")
    assert c.status == PARTIAL and "environmental" in c.checks[0].evidence
    view["sections"] = [s for s in view["sections"] if not s["title"].startswith("Environmental")]
    gap = next(g for g in rq.evaluate(view, inh, rubric=CFA).gaps if g.criterion == "esg.section")
    assert gap.target == "add-section:Environmental, social and governance"


def test_company_kpis_must_be_shown_with_numbers_not_just_named():
    inh = inherited()
    view = strong(inh, list(rq.rubrics()[SELL]["outline"]))
    assert crit(rq.evaluate(view, inh, rubric=SELL), "estimates.kpis").status == NA  # Stage 2 names none
    inh["business"]["kpis"] = [{"name": "Installed base"}, {"name": "Net revenue retention (NRR)"}]
    c = crit(rq.evaluate(view, inh, rubric=SELL), "estimates.kpis")
    assert c.status == FAIL and "Installed base" in c.checks[0].fix
    est = next(s for s in view["sections"] if s["title"].startswith("Estimates"))
    est["body"] += " Installed base grew and NRR held above 110%."
    assert crit(rq.evaluate(view, inh, rubric=SELL), "estimates.kpis").status == PARTIAL  # prose only
    est["body"] += (
        "\n\n| KPI | FY25 | FY26E |\n|---|---|---|\n| Installed base | 900 | 1,000 |\n| NRR | 111% | 112% |\n"
    )
    assert crit(rq.evaluate(view, inh, rubric=SELL), "estimates.kpis").status == PASS


def test_an_exhibit_that_is_placed_but_cannot_be_drawn_is_named_as_such():
    inh = inherited()
    view = strong(inh)
    for e in view["exhibits"]:
        if e["chart"] == "risk_matrix":
            e["settings"] = ""
    q = rq.evaluate(view, inh, rubric=CFA)
    c = crit(q, "risks.matrix")
    assert c.status == PARTIAL and "is in the report but cannot be drawn" in c.checks[0].evidence
    assert "Rate the risks first" in c.checks[0].fix
    rated = crit(q, "risks.rated")
    assert rated.status == FAIL and rated.checks[0].fix.startswith("In the “Risk matrix” exhibit's settings")


# ------------------------------------------------------------------ what applies to this company
def test_single_segment_company_is_not_scored_on_segment_analysis():
    multi, single = inherited(segments=True), inherited(segments=False)
    q_multi = rq.evaluate(strong(multi), multi, rubric=CFA)
    q_single = rq.evaluate(strong(single), single, rubric=CFA)
    assert crit(q_multi, "business.segments").status == PASS
    c = crit(q_single, "business.segments")
    assert c.status == NA and "no revenue split" in c.reason
    assert q_single.excluded_points >= 0.5
    assert q_single.auto_points == pytest.approx(q_multi.auto_points - 0.5)
    assert c in q_single.excluded and all(g.criterion != "business.segments" for g in q_single.gaps)


def test_methods_that_do_not_apply_are_left_out_with_the_reason():
    inh = inherited(two_methods=False)  # DCF only: no multiple to justify
    q = rq.evaluate(strong(inh), inh, rubric=CFA)
    assert crit(q, "valuation.multiple").status == NA
    assert "multiple" in crit(q, "valuation.multiple").reason
    assert crit(q, "valuation.discount_rate").status in (PASS, PARTIAL)
    fin = copy.deepcopy(bank())
    fin[StageId.VALUATION.key] = {
        "wacc_build": {"share_price": {"value": 50.0}},
        "methods": [
            {"method": "p_b", "case": "base", "value_per_share": 55.0, "weight": 0.6},
            {"method": "residual_income", "case": "base", "value_per_share": 53.0, "weight": 0.4},
        ],
    }
    q = rq.evaluate(strong(fin), fin, rubric=CFA)
    c = crit(q, "valuation.discount_rate")
    assert c.status == NA and "No DCF" in c.reason  # a bank valued on P/B has no WACC build to source
    assert crit(q, "valuation.methods").status == PASS
    assert crit(q, "business.segments").status == NA


def test_the_analyst_can_set_a_criterion_aside():
    inh = inherited()
    view = strong(inh)
    base = rq.evaluate(view, inh, rubric=CFA)
    view2 = rq.with_settings(view, CFA, [], ["esg.stage2", "esg.judgment"])
    q = rq.evaluate(view2, inh)
    assert q.rubric_id == CFA
    assert crit(q, "esg.stage2").status == NA and crit(q, "esg.stage2").reason == rq.EXCLUDED_BY_ANALYST
    assert q.auto_points == pytest.approx(base.auto_points - 1)
    assert q.judgment_points == pytest.approx(base.judgment_points - 6)


# ------------------------------------------------------------------ judgment is never faked
def test_judgment_criteria_get_no_computed_score():
    inh = inherited()
    view = strong(inh)
    q = rq.evaluate(view, inh, rubric=CFA)
    assert q.judgment_points == 38 and q.auto_points + q.judgment_points + q.excluded_points == 100
    for c in q.judgment:
        assert c.score is None and not c.checks and c.earned == 0 and c.guidance
    ticked = rq.evaluate(rq.with_settings(view, CFA, ["valuation.judgment"], []), inh)
    assert ticked.pct == pytest.approx(q.pct)  # ticks never move the automatic score
    assert ticked.self_points == 6 and q.self_points == 0
    assert ticked.self_total == pytest.approx(q.self_total + 100 * 6 / (q.auto_points + q.judgment_points))
    text = rq.summary(q)["text"]
    assert "can be checked automatically" in text and "need your judgment" in text


# ------------------------------------------------------------------ other check providers
def test_report_versus_model_checks_feed_the_consistency_criterion(monkeypatch):
    inh = inherited()
    view = strong(inh)
    assert crit(rq.evaluate(view, inh, rubric=CFA), "financials.consistency").status == PASS
    view["sections"][0]["body"] += " Our price target is $99.00 per share."
    c = crit(rq.evaluate(view, inh, rubric=CFA), "financials.consistency")
    # erw.services.report_checks: a target in the text that is not the report's target is an error
    bad = next(x for x in c.checks if x.status == FAIL)
    assert c.status == PARTIAL and bad.target == view["sections"][0]["id"] and "$43.75" in bad.fix

    item = types.SimpleNamespace
    fake = types.ModuleType("erw.services.report_checks")
    fake.run = lambda v, i, ctx=None: item(  # type: ignore[attr-defined]
        items=[
            item(group="numbers", level="error", text="Target $99 is not $43.75", section_id="s1"),
            item(group="numbers", level="pass", text="ok", section_id="s1"),
            item(group="freshness", level="warning", text="Price is 40 days old", section_id=""),
            item(group="claims", level="error", text="no evidence", section_id="s2"),
        ]
    )
    monkeypatch.setitem(sys.modules, "erw.services.report_checks", fake)
    import erw.services as services

    monkeypatch.setattr(services, "report_checks", fake, raising=False)
    c = crit(rq.evaluate(view, inh, rubric=CFA), "financials.consistency")
    assert {x.group: x.status for x in c.checks} == {"numbers": FAIL, "freshness": PARTIAL}
    assert c.score == pytest.approx(0.25)
    assert next(x for x in c.checks if x.group == "numbers").fix == "Target $99 is not $43.75"

    # the provider's own entry point: results() -> CheckResult, grouped by its group labels
    from erw.services.check_result import CheckResult

    fake.results = lambda v, i, run_id=None: [  # type: ignore[attr-defined]
        CheckResult(
            "numbers.mismatch",
            FAIL,
            "t",
            "found $99",
            "Change $99 to $43.75",
            "view",
            "s1",
            "",
            "Numbers match the model",
        ),
        CheckResult("numbers.unverified", "judgment", "t", group="Numbers match the model"),
        CheckResult("consistency.upside", PASS, "t", group="Internal consistency"),
        CheckResult("claims.no_evidence", FAIL, "t", group="Claims and evidence"),
    ]
    c = crit(rq.evaluate(view, inh, rubric=CFA), "financials.consistency")
    assert {x.group: x.status for x in c.checks} == {
        "Numbers match the model": FAIL,
        "Internal consistency": PASS,
    }
    numbers = next(x for x in c.checks if x.status == FAIL)
    assert (
        numbers.fix == "Change $99 to $43.75" and numbers.target == "s1" and "1 figures" in numbers.evidence
    )


# ------------------------------------------------------------------ advisory only
def test_quality_never_changes_approval():
    spec = STAGES[StageId.VIEW]
    inh = inherited()
    view = strong(inh)
    before = spec.approval_issues(view)
    after = spec.approval_issues(rq.with_settings(view, CFA, ["esg.judgment"], ["esg.stage2"]))
    assert before == after
    model = spec.parse(rq.with_settings(view, CFA, ["esg.judgment"], []))
    assert model.model_dump(mode="json")["quality"] == {
        "rubric": CFA,
        "self": ["esg.judgment"],
        "excluded": [],
    }
    low = rq.evaluate(weak(inh), inh, rubric=CFA)
    assert low.pct < 0.5 and "quality" not in " ".join(spec.approval_issues(weak(inh))).lower()


def test_summary_line_for_the_checklist_and_coverage():
    inh = inherited()
    line = rq.summary_line(strong(inh), inh, rubric=CFA)
    assert line and line.startswith("Quality score ") and "CFA Research Challenge" in line
    assert rq.summary_line({}, inh) is None
    # an older single-document report is split into sections first
    old = {"report_doc": "# T\n\n## Valuation\n\nWe value it at $45.00 per share.\n"}
    assert rq.summary_line(old, inh, rubric=CFA)


# ------------------------------------------------------------------ the Quality tab
def test_quality_tab_is_in_the_editor_and_renders_a_scorecard():
    from app.components import report_editor as ed
    from app.components import report_quality as ui

    assert '"quality"' in str(ed.layout().to_plotly_json()) or "quality" in str(ed.layout())
    inh = inherited(two_methods=False)
    q = rq.evaluate(strong(inh), inh, rubric=CFA)
    text = str(ui.scorecard(q))
    assert "of what can be checked automatically" in text and "Biggest gaps" in text
    assert "data-rq-stage" in text and "Add a second valuation method in Stage 5" in text
    assert [o["value"] for o in ui.self_options(q)] == [c.id for c in q.judgment]
    assert "valuation.multiple" not in [o["value"] for o in ui.exclude_options(q)]  # n/a by rule
    assert "multiple" in str(ui.na_list(q))


def test_missing_sections_of_a_rubric_are_found_by_topic():
    from app.components import report_quality as ui

    sell = rd.ensure_sections({}, "Acme", list(rq.rubrics()[SELL]["outline"]))
    missing = ui.missing_sections(sell, CFA)
    assert missing == [
        "Business description",
        "Industry overview and competitive positioning",
        "Environmental, social and governance",
    ]
    assert ui.missing_sections(rd.ensure_sections({}, "Acme", list(rq.rubrics()[CFA]["outline"])), CFA) == []


@pytest.mark.slow
def test_scoring_is_fast_enough_to_run_on_every_edit_with_the_tab_open():
    import time

    inh = inherited()
    view = strong(inh)
    rq.evaluate(view, inh, rubric=CFA)  # first call builds the exhibits (memoised by the exhibit layer)
    t0 = time.perf_counter()
    for _ in range(5):
        rq.evaluate(view, inh, rubric=CFA)
    assert (time.perf_counter() - t0) / 5 < 0.5


def test_approval_checklist_shows_the_score_as_information_only():
    from app.components import next_step
    from erw.services import readiness as rdn

    items = [rdn.Item("suggestions", "Every suggestion decided", True)]
    r = rdn.Readiness(StageId.VIEW, rdn.DRAFT, items)
    plain = str(next_step.checklist_view(r))
    with_line = str(next_step.checklist_view(r, "Quality score 69% of what can be checked automatically"))
    assert "Quality score" not in plain and "Quality score 69%" in with_line
    assert "does not affect approval" in with_line
    # not a checklist item: the count and the summary are unchanged
    assert "1 of 1 done" in plain and "1 of 1 done" in with_line and r.total == 1
