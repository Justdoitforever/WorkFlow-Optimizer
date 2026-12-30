"""Stage 6 consistency checks: planted errors are caught, clean reports pass, realistic text raises no
false alarm, and errors (not warnings) block approval."""

from __future__ import annotations

import copy
from datetime import date
from typing import Any

import pytest

from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.engine import valuation as v
from erw.services import report_checks as rc
from erw.services import report_numbers as rn
from tests.unit.stage5.test_valuation_engine import INPUTS, forecast

# Engine-built model (tests/unit/stage5): revenue 1,000 in FY2025A, 1,046 in FY2026E, 1,089.93 in FY2027E;
# EPS 3.33 / 3.61; price $40, P/E target $64.99, bull $82.10 / bear $48.86, WACC 9.71%, growth 3%.


def inherited(segments: bool = False) -> dict[str, Any]:
    fc = forecast()
    inp = copy.deepcopy(INPUTS)
    inp["target"] = {"method": "pe", "multiple": 18.0}
    inp["method"] = {"primary": {"method": "pe"}, "cross_checks": [{"method": "dcf"}]}
    facts = []
    for i, year in enumerate(range(2021, 2026)):
        rev = round(1000.0 / (1.08 ** (4 - i)), 2)
        lines = {
            "revenue": rev,
            "gross_profit": rev * 0.4,
            "operating_income": rev * 0.15,
            "net_income": rev * 0.11,
        }
        for item, value in lines.items():
            facts.append(
                {
                    "line_item": item,
                    "period": f"FY {year - 1}-12-31..{year}-12-31",
                    "value": round(value, 2),
                    "unit": "USD",
                    "scale": 1_000_000,
                    "status": "approved",
                    "source": f"10-K {year}",
                }
            )
        if segments:
            head = "co.segments.segment.revenues"
            for member, label, share in (("a", "Cloud Platform", 0.7), ("b", "Devices", 0.3)):
                facts.append(
                    {
                        "line_item": f"{head}.x.{member}",
                        "period": f"FY {year - 1}-12-31..{year}-12-31",
                        "value": round(rev * share, 2),
                        "unit": "USD",
                        "scale": 1_000_000,
                        "status": "approved",
                        "statement": "segments",
                        "line_label": label,
                        "parent": head,
                        "style": "item",
                    }
                )
    return {
        StageId.BRIEF.key: {"company": {"name": "Acme", "ticker": "ACME"}, "framing": "sell_side"},
        StageId.BUSINESS.key: {"peers": [{"ticker": "PEER", "name": "Peer Corp"}]},
        StageId.HISTORY.key: {"facts": facts},
        StageId.FORECAST.key: fc,
        StageId.VALUATION.key: v.compute(fc, inp),
    }


CLEAN = {
    "s1": (
        "Investment summary",
        "We rate Acme Buy with a 12-month price target of $65, implying 62% upside from the current price "
        "of $40.00. Revenue grew 8% to $1,000 million in FY2025 and we forecast $1,046m in FY2026E, up 4.6%.",
    ),
    "s2": (
        "Estimates",
        "We expect FY2027 revenue of $1.09bn and EPS of $3.61. Operating margin was 15.0% in FY2025. "
        "Consensus expects FY2026 revenue of $1,100m, and Peer Corp trades at 22x earnings. "
        "If revenue falls below $900m we would change the rating. See Exhibit 1.\n\n"
        "| $ millions | FY2026E | FY2027E |\n|---|---|---|\n"
        "| Revenue | 1,046 | 1,090 |\n| EPS ($) | 3.33 | 3.61 |",
    ),
    "s3": (
        "Valuation",
        "Our WACC is 9.7% with terminal growth of 3.0%. The bull case is worth $82.10 (25% probability) and "
        "the bear case $48.86. Net cash is $100m and the diluted share count is 50 million shares.",
    ),
}


def report(**bodies: str) -> dict[str, Any]:
    secs = [{"id": k, "title": t, "body": bodies.get(k, b)} for k, (t, b) in CLEAN.items()]
    return {
        "rating_or_conviction": "Buy",
        "price_target": 65.0,
        "sections": secs,
        "exhibits": [{"id": "ex_1", "chart": "revenue", "section_id": "s2"}],
        "claims": [
            {
                "text": "Operating margin was 15.0% in FY2025.",
                "claim_type": "reported_fact",
                "evidence_ids": ["https://www.sec.gov/Archives/x"],
                "object_refs": ["stage3:history"],
                "section_id": "s2",
            }
        ],
    }


def codes(rep: rc.Report, level: str) -> list[str]:
    return [i.id for i in rep.of(level)]


def test_clean_report_has_no_errors_or_warnings() -> None:
    rep = rc.run(report(), inherited())
    assert rep.errors == [], [i.text for i in rep.errors]
    assert rep.of(rc.WARNING) == [], [i.text for i in rep.of(rc.WARNING)]
    assert rep.counts()["pass"] >= 15
    assert rc.blocking(report(), inherited()) == []
    # consensus, peer and conditional numbers are listed as unverified, never as errors
    unverified = " ".join(i.text for i in rep.of(rc.UNVERIFIED))
    assert "$1,100m" in unverified and "22x" in unverified


def test_wrong_revenue_figure_is_an_error_with_both_values_place_and_fix() -> None:
    view = report(s2=CLEAN["s2"][1].replace("revenue of $1.09bn", "revenue of $1.25bn"))
    rep = rc.run(view, inherited())
    (err,) = rep.errors
    assert err.id == "numbers.mismatch" and err.where == "Estimates" and err.target == "s2"
    assert err.found == "$1.25bn" and err.expected == "$1.09bn"
    assert view["sections"][1]["body"][err.start : err.end] == "$1.25bn"
    fixed, msg = rc.apply_fix(view, err.fix or {})
    assert "$1.09bn" in fixed["sections"][1]["body"] and "$1.25bn" not in fixed["sections"][1]["body"]
    assert "Replaced" in msg
    assert rc.run(fixed, inherited()).errors == []


def test_wrong_table_cell_is_an_error() -> None:
    view = report(s2=CLEAN["s2"][1].replace("| 1,046 |", "| 1,146 |"))
    (err,) = rc.run(view, inherited()).errors
    assert err.found == "1,146" and err.expected == "1,046" and "Revenue FY2026" in err.text


def test_mismatched_price_target_in_text_and_field() -> None:
    view = report(s1=CLEAN["s1"][1].replace("target of $65", "target of $72"))
    (err,) = rc.run(view, inherited()).errors
    assert err.id == "consistency.price_target" and err.found == "$72" and err.expected == "$65"
    view = report()
    view["price_target"] = 90.0  # the field no longer agrees with Stage 5 (64.99) or with the text
    ids = codes(rc.run(view, inherited()), rc.ERROR)
    assert "consistency.target_vs_valuation" in ids and "consistency.price_target" in ids
    fix = next(i.fix for i in rc.run(view, inherited()).errors if i.id == "consistency.target_vs_valuation")
    fixed, _ = rc.apply_fix(view, fix or {})
    assert fixed["price_target"] == pytest.approx(64.99)


def test_upside_must_equal_target_over_price_minus_one() -> None:
    view = report(s1=CLEAN["s1"][1].replace("62% upside", "45% upside"))
    (err,) = rc.run(view, inherited()).errors
    assert err.id == "consistency.upside" and err.found == "45%"


def test_scenario_value_and_probability_must_match_stage5() -> None:
    view = report(s3=CLEAN["s3"][1].replace("$82.10 (25% probability)", "$95.00 (40% probability)"))
    rep = rc.run(view, inherited())
    assert "40%" in [i.found for i in rep.errors]
    assert "$95.00" in [i.found for i in rep.errors + rep.of(rc.WARNING)]


def test_claim_without_evidence_and_unreviewed_ai_claim() -> None:
    view = report()
    view["claims"] += [
        {"text": "Revenue grew 8%", "claim_type": "reported_fact", "section_id": "s1"},
        {"text": "Margins will expand", "claim_type": "ai_generated", "section_id": "s1"},
        {"text": "EPS of $3.61", "claim_type": "reported_fact", "object_refs": ["stage5:valuation"]},
        {"text": "Street sees $1,100m", "claim_type": "consensus", "evidence_ids": ["doc_1"]},
    ]
    rep = rc.run(view, inherited())
    assert codes(rep, rc.ERROR) == ["claims.no_evidence", "claims.unreviewed"]
    warn = [i.text for i in rep.of(rc.WARNING)]
    assert any("reported fact should cite a filing" in t for t in warn)
    assert any("date the consensus was taken" in t for t in warn)


def test_bad_exhibit_reference() -> None:
    view = report(s2=CLEAN["s2"][1].replace("See Exhibit 1.", "See Exhibit 4 and [[ex_gone]]."))
    rep = rc.run(view, inherited())
    assert codes(rep, rc.ERROR) == ["exhibits.bad_ref", "exhibits.bad_ref"]
    assert any("Exhibit 4" in i.text for i in rep.errors)


class _Out:
    def __init__(
        self, oid: str, version: int, status: str, payload: dict[str, Any], parents: list[str]
    ) -> None:
        self.output_id, self.version, self.payload = oid, version, payload
        self.status = type("S", (), {"value": status})()
        self.approved_at, self.parent_output_ids, self.note = date(2026, 11, 20), parents, ""


class _Wf:
    """Stage versions as StageWorkflow lists them: Stage 4 was re-approved (v2) after the draft used v1."""

    def __init__(self, inh: dict[str, Any], new_forecast: dict[str, Any]) -> None:
        self.rows: dict[StageId, list[_Out]] = {
            s: [_Out(f"out_{s.key}1", 1, "approved", inh[s.key], [])] for s in StageId.VIEW.upstream
        }
        self.rows[StageId.FORECAST][0].status.value = "superseded"
        self.rows[StageId.FORECAST].append(_Out("out_forecast2", 2, "approved", new_forecast, []))
        parents = [f"out_{s.key}1" for s in StageId.VIEW.upstream]
        self.rows[StageId.VIEW] = [_Out("out_view1", 1, "stale", {}, parents)]

    def history(self, run_id: str, stage: StageId, proposals: bool = True) -> list[_Out]:
        return self.rows[stage]

    def current(self, run_id: str, stage: StageId) -> _Out:
        return self.rows[stage][-1]


def test_stale_exhibit_superseded_citation_and_freshness(monkeypatch: pytest.MonkeyPatch) -> None:
    from erw.exhibits import data as exdata

    monkeypatch.setattr(exdata, "load_context", lambda ticker, run_id: {})
    inh = inherited()
    newer = copy.deepcopy(inh[StageId.FORECAST.key])
    for case in newer["statements"].values():
        case["income_statement"]["revenue"] = [x * 1.2 for x in case["income_statement"]["revenue"]]
    view = report()
    view["claims"][0]["object_refs"] = ["stage4:out_forecast1"]
    ctx = rc.load_context("run_1", view, inh, wf=_Wf(inh, newer))
    ctx.today = date(2026, 3, 1)  # the share price is dated 2026-01-01
    rep = rc.run(view, inh, ctx)
    warn = {i.id: i.text for i in rep.of(rc.WARNING)}
    assert "exhibits.stale" in warn
    assert "v1 (superseded); v2 is approved now" in warn["claims.evidence_superseded"]
    assert (
        "Stage 4 was re-approved" in warn["freshness.upstream"]
        and "Revenue FY2026" in warn["freshness.upstream"]
    )
    assert "Estimates" in warn["freshness.upstream"]  # the sections that quote the changed numbers
    assert "older than 7 days" in warn["freshness.price"]
    assert rep.errors == []  # staleness warns; the workflow's own stale rule is what blocks


def test_errors_block_approval_and_warnings_do_not() -> None:
    spec, inh = STAGES[StageId.VIEW], inherited()
    base = [i for i in spec.approval_issues(report(), inh) if "Sell-side report" not in i]
    assert base == []
    bad = report(s2=CLEAN["s2"][1].replace("revenue of $1.09bn", "revenue of $1.25bn"))
    issues = spec.approval_issues(bad, inh)
    assert any("$1.25bn" in i and "$1.09bn" in i and "Estimates" in i for i in issues)
    rounding = report(s2=CLEAN["s2"][1].replace("EPS of $3.61", "EPS of $3.6").replace("$1.09bn", "$1.1bn"))
    rep = rc.run(rounding, inh)
    assert rep.errors == []
    assert [i for i in spec.approval_issues(rounding, inh) if "Sell-side report" not in i] == []
    assert spec.approval_issues(bad) != issues  # without the approved inputs only the payload rule runs


def test_every_blocking_message_lands_on_the_checklist_line() -> None:
    """The approval checklist files issues by text fragment (ViewStage.checks, first entry): every
    message blocking() can emit must match one, or it would show under the template line instead."""
    from erw.domain.stages.base import rule_checklist

    spec, inh = STAGES[StageId.VIEW], inherited()
    view = report(
        s1=CLEAN["s1"][1].replace("target of $65", "target of $72").replace("62% upside", "45% upside"),
        s2=CLEAN["s2"][1]
        .replace("$1.09bn", "$1.25bn")
        .replace("See Exhibit 1.", "See Exhibit 4, [[ex_gone]]."),
    )
    view["price_target"] = 90.0
    inh[StageId.VALUATION.key]["scenarios"]["cases"]["base"]["probability"] = 0.6
    issues = rc.blocking(view, inh)
    assert len(issues) >= 6
    first = rule_checklist(spec.checks, issues)[0]
    assert sorted(first.issues) == sorted(issues), set(issues) - set(first.issues)


def test_company_lines_are_matched_under_their_own_labels() -> None:
    inh = inherited(segments=True)
    good = "Cloud Platform revenue was $700m in FY2025 and Devices revenue $300m."
    bad = "Cloud Platform revenue was $820m in FY2025."
    view = {"sections": [{"id": "s1", "title": "Segments", "body": good}]}
    assert rc.run(view, inh).errors == []
    assert rc.run(view, inh).counts()["pass"] >= 2
    view["sections"][0]["body"] = bad
    (err,) = rc.run(view, inh).errors
    assert err.expected == "$700m" and "Cloud Platform" in err.text


def test_checks_that_do_not_apply_are_skipped() -> None:
    rep = rc.run({"sections": [{"id": "s1", "title": "Note", "body": "Revenue was $5bn in FY2025."}]}, {})
    assert rep.errors == [] and rep.of(rc.WARNING) == []
    assert rc.blocking({}, {}) == []


def test_results_use_the_shared_shape() -> None:
    out = rc.results(report(s1=CLEAN["s1"][1].replace("target of $65", "target of $72")), inherited())
    fail = [r for r in out if r.status == "fail"]
    assert len(fail) == 1 and fail[0].id == "consistency.price_target" and fail[0].stage == "view"
    assert fail[0].target == "s1" and "$65" in fail[0].fix
    assert {r.status for r in out} <= {"pass", "partial", "fail", "judgment"}


# Realistic report prose that is right, or that the model cannot judge. None of it may be flagged.
REALISTIC = [
    "We raise our price target to $65 from $58 after the quarter.",
    "Revenue rose from $926m in FY2024 to $1,000m in FY2025.",
    "FY2026E revenue of $1,046m compares with consensus of $1,060m.",
    "Management guided to FY2026 revenue of $1.02-1.06bn.",
    "The stock trades at 12.0x forward earnings versus a five-year average of 16x.",
    "Shares have fallen 18% year to date and are down 30% from the 52-week high of $57.",
    "Q3 revenue of $262m was up 5% year on year.",
    "We assume a WACC of 9.7%, a terminal growth rate of 3.0% and a tax rate of 21%.",
    "A 1% change in WACC moves our value per share by about $9.",
    "Revenue should compound at about 4% a year through FY2030.",
    "Gross margin of 40% in FY2026E is in line with FY2025.",
    "We would turn more positive if operating margin exceeded 20%.",
    "Net income of $110m in FY2025 implies a net margin of 11.0%.",
    "Our bear case of $48.86 assumes revenue declines 2% a year; we give it a 25% probability.",
    "The base case carries a 50% weight and the bull case 25%.",
    "On 19 Nov 2026 the company announced a $500m buyback programme.",
    "Peer Corp reported revenue growth of 12% and an operating margin of 31%.",
    "The industry is growing at 6-8% a year and the addressable market is about $40bn.",
    "At $40.00 the shares trade on 12.0x FY2026E EPS of $3.33.",
    "Our $65 target implies 62% upside, or 63% to our probability-weighted value of $65.27.",
    "Over the last three years revenue has grown at 8% a year.",
    "EPS grows from $3.33 in FY2026E to $4.29 in FY2030E.",
    "The company has $200m of cash and $100m of total debt, or net cash of $100m.",
    "Roughly 40% of revenue is recurring, on our estimate.",
    "Adjusted EBITDA margin was 24% last year.",
]


def test_false_positive_rate_on_realistic_text() -> None:
    inh = inherited()
    refs = rn.references(inh, {"price_target": 65.0})
    flagged, total = [], 0
    for sentence in REALISTIC:
        for f in rn.scan(sentence, refs):
            total += 1
            if f.status == rn.MISMATCH and f.strict:
                flagged.append((sentence, f.text, f.label, f.expected))
    assert total >= 45
    assert flagged == [], flagged  # 0 false errors on this corpus


def test_broker_assumptions_and_case_weights_are_not_errors() -> None:
    """Two false errors found on the full ADBE report (adbe-dress-rehearsal)."""
    body = (
        "Five brokers cover the stock. Two value the shares on free cash flow multiples, one on a DCF "
        "with a 12% WACC and 2% terminal growth, one on about 8x earnings.\n\n"
        "Approved forecast: 60 assumption sets; case weights base 50%, upside 25%, downside 25%."
    )
    rep = rc.run(
        {"price_target": 65.0, "sections": [{"id": "s1", "title": "Valuation", "body": body}]}, inherited()
    )
    assert rep.errors == [], [i.text for i in rep.errors]
    passed = [i.found for i in rep.of(rc.PASS) if i.metric == "probability"]
    assert passed == ["50%", "25%", "25%"]  # read as the case weights, and they match Stage 4
    # our own WACC in the next paragraph is still checked
    body += "\n\nWe use a WACC of 12% ourselves."
    rep = rc.run({"sections": [{"id": "s1", "title": "Valuation", "body": body}]}, inherited())
    assert [i.found for i in rep.errors] == ["12%"]


def test_exhibit_title_with_another_headline_value_is_flagged() -> None:
    refs = rn.references(inherited(), {"price_target": 50.0})
    view = {"price_target": 50.0}
    text = rc._other_headline("Probability-weighted value $65.27, +63%", view, refs)  # noqa: SLF001
    assert "$65.27" in text and "$50.00" in text
    assert rc._other_headline("Bull case $82.10, bear case $48.86", view, refs) == ""  # noqa: SLF001
    assert rc._other_headline("Probability-weighted value $65.27", {"price_target": 65.3}, refs) == ""  # noqa: SLF001


def test_an_exhibit_title_that_leads_with_the_target_may_name_the_cross_check() -> None:
    # the valuation exhibit's own title: the target first, the probability-weighted DCF value after it
    # as the labelled cross-check (it was flagged in every SaaS rehearsal run whose target is not the DCF)
    refs = rn.references(inherited(), {"price_target": 50.0})
    view = {"price_target": 50.0}
    title = "Price target $50.00, +25% vs the $40.00 price; probability-weighted DCF value $65.27"
    assert rc._other_headline(title, view, refs) == ""  # noqa: SLF001
    # a title that leads with the other value is still flagged
    assert "$65.27" in rc._other_headline("Probability-weighted DCF value $65.27; target $50.00", view, refs)  # noqa: SLF001


def test_the_rating_bands_sentence_is_not_read_as_the_rating() -> None:
    # the drafted bands name every rating; with a Sell they were warned as "the text reads Buy"
    body = (
        "Our rating bands: Buy at a target 15% or more above the price, Hold from 10% below to 15% above, "
        "Sell lower. We rate the shares Buy."
    )
    view = {"rating_or_conviction": "Sell", "sections": [{"id": "s1", "title": "Valuation", "body": body}]}
    found = [i.found for i in rc.run(view, inherited()).items if i.id == "consistency.rating"]
    assert found == ["rate the shares Buy"]  # the bands pass; a real "we rate ... Buy" is still caught


def test_share_price_in_an_exhibit_title_is_not_another_headline() -> None:
    refs = rn.references(inherited(), {"price_target": 65.0})
    title = "$64.99 vs a $40.00 share price (+62%)"
    assert rc._other_headline(title, {"price_target": 65.0}, refs) == ""  # noqa: SLF001
    assert all(r.value != 40.0 for r in refs.flat["value_per_share"])  # the price row is not a valuation


def test_number_tokens_and_periods() -> None:
    toks = {
        t.text: t
        for t in rn.tokens("$23.4bn, 12.5%, 150bps, 18.5x, $1,234.50, 450 million shares, 2026, 3 items")
    }
    assert set(toks) == {"$23.4bn", "12.5%", "150bps", "18.5x", "$1,234.50", "450 million shares"}
    assert toks["$23.4bn"].scale == 1e3 and toks["$23.4bn"].decimals == 1
    years = [
        (p.year, p.style, p.suffix) for p in rn.periods("FY2026E, FY27, fiscal 2028 and 2029; 19 Nov 2026")
    ]
    assert years == [(2026, "FY2026", "E"), (2027, "FY26", ""), (2028, "fiscal 2026", ""), (2029, "2026", "")]


def test_period_label_and_suffix_warnings() -> None:
    body = "Revenue was $1,000m in FY2025E. We forecast $1,046m in FY26 and $1.09bn in FY2027E."
    rep = rc.run({"sections": [{"id": "s1", "title": "T", "body": body}]}, inherited())
    ids = codes(rep, rc.WARNING)
    assert "consistency.period_suffix" in ids and "consistency.period_labels" in ids
    assert rep.errors == []


def test_non_gaap_eps_is_checked_against_the_non_gaap_line_never_gaap() -> None:
    """Gap 2: a non-GAAP EPS in the text is not a mismatch with GAAP EPS."""
    inh = inherited()
    st = inh[StageId.FORECAST.key]["statements"]["base"]
    periods = st["periods"]
    year = int(str(periods[1])[2:6])
    gaap = st["income_statement"]["eps_diluted"][1]
    ng_eps = round(gaap * 1.3, 2)
    text = f"We forecast non-GAAP EPS of ${ng_eps:.2f} in FY{year}."
    # no non-GAAP layer: not checked, and not compared with GAAP EPS
    (f,) = [x for x in rn.scan(text, rn.references(inh)) if x.text.endswith(f"{ng_eps:.2f}")]
    assert f.status == rn.UNVERIFIED and "non-gaap" in f.reason.lower()
    rep = rc.run({"sections": [{"id": "s1", "title": "Estimates", "body": text}]}, inh)
    assert rep.errors == [], [i.text for i in rep.errors]
    # with the layer: matched to it, and a wrong non-GAAP figure is an error against the non-GAAP line
    st["non_gaap"] = {
        "periods": periods,
        "eps": [None, ng_eps, *[None] * (len(periods) - 2)],
        "operating_income": [None] * len(periods),
        "operating_margin": [None] * len(periods),
        "net_income": [None] * len(periods),
    }
    refs = rn.references(inh)
    (f,) = [x for x in rn.scan(text, refs) if x.text.endswith(f"{ng_eps:.2f}")]
    assert f.status == rn.MATCH and f.metric == "eps_non_gaap"
    wrong = f"On a non-GAAP basis, EPS is ${ng_eps + 3:.2f} in FY{year}."
    (f,) = [x for x in rn.scan(wrong, refs) if x.text.startswith("$")]
    assert f.status == rn.MISMATCH and f.metric == "eps_non_gaap"
    # GAAP EPS named as GAAP in the same sentence is still checked against GAAP
    both = f"GAAP EPS of ${gaap:.2f} and non-GAAP EPS of ${ng_eps:.2f} in FY{year}."
    found = {x.metric: x.status for x in rn.scan(both, refs) if x.text.startswith("$")}
    assert found == {"eps_diluted": rn.MATCH, "eps_non_gaap": rn.MATCH}


def test_the_change_in_an_estimate_is_not_read_as_a_growth_rate() -> None:
    # "We lower FY26E revenue 9%": 9% is how far our estimate moved (checked against the estimate-changes
    # table by estimate_change_items), not revenue growth. A growth rate elsewhere is still checked.
    refs = rn.references(inherited(), {"price_target": 50.0})
    change = [f.text for f in rn.scan("We lower FY2026E revenue 97% to $1.0bn (from $1.2bn).", refs)]
    assert "97%" not in change
    growth = [f for f in rn.scan("Revenue grows 97% in FY2026E.", refs) if f.text == "97%"]
    assert growth and growth[0].status == rn.MISMATCH


def test_a_compound_rate_is_checked_over_the_years_of_its_own_clause() -> None:
    # "X% compound rate over FY23-FY25; ... in FY26E": FY23 to FY25, not FY23's growth and not FY23 to FY26
    inh = inherited()
    by_year: dict[int, float] = {}
    for f in inh["history"]["facts"]:
        if f["line_item"] == "revenue" and f["period"].startswith("FY "):
            by_year[int(f["period"][-10:-6])] = float(f["value"])
    years = sorted(by_year)
    a, b = years[0], years[-1]
    cagr = (by_year[b] / by_year[a]) ** (1 / (b - a)) - 1
    refs = rn.references(inh, {"price_target": 50.0})
    text = (
        f"Revenue grew at a {cagr:.1%} compound rate over FY{a % 100}-FY{b % 100}; in our base case growth "
        f"slows in FY{(b + 1) % 100}E."
    )
    (f,) = [x for x in rn.scan(text, refs) if x.text.endswith("%")]
    assert f.status == rn.MATCH, (f.status, f.reason, f.expected)
    wrong = text.replace(f"{cagr:.1%}", f"{cagr + 0.2:.1%}")
    (g,) = [x for x in rn.scan(wrong, refs) if x.text.endswith("%")]
    assert g.status == rn.MISMATCH
