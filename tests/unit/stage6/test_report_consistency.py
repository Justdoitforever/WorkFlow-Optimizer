"""The report compared with itself (erw.services.report_consistency): each rule on a made-up company, with
the near-misses that must stay quiet."""

from __future__ import annotations

from typing import Any

import pytest

from erw.domain.stages.stage6_view import CONTRADICTION_PHRASES
from erw.services import report_checks as rc
from erw.services import report_consistency as co
from erw.services import report_numbers as rn

PRICE = 100.0


def inherited(**over: Any) -> dict[str, Any]:
    periods = ["FY2025A", "FY2026E", "FY2027E"]
    base = {
        "periods": periods,
        "income_statement": {
            "revenue": [1000.0, 1100.0, 1250.0],
            "operating_income": [200.0, 231.0, 275.0],
            "eps_diluted": [2.0, 2.3, 2.8],
        },
        "cash_flow": {"cash_from_operations": [300.0, 330.0, 380.0], "capex": [-50.0, -55.0, -60.0]},
        "unlevered_fcf": [None, 240.0, 270.0],
    }
    facts = [
        {
            "line_item": k,
            "period": f"FY {y - 1}-12-31..{y}-12-31",
            "value": v,
            "unit": "USD",
            "scale": 1_000_000,
            "status": "approved",
        }
        for y, r, o in ((2024, 950.0, 180.0), (2025, 1000.0, 200.0))
        for k, v in (("revenue", r), ("operating_income", o))
    ]
    out: dict[str, Any] = {
        "brief": {"company": {"ticker": "ACME", "name": "Acme Corp"}},
        "business": {"kpis": [{"name": "Renewal rate"}, {"name": "Comparable sales growth"}]},
        "history": {"facts": facts},
        "forecast": {"statements": {"base": base}},
        "valuation": {"share_price": PRICE},
    }
    return {**out, **over}


def check(*bodies: str, exhibits: Any = None, view: dict[str, Any] | None = None, **over: Any) -> co.Result:
    inh = inherited(**over)
    refs = rn.references(inh, view or {})
    texts = [
        co.Text(co.Place(f"Section {i}", f"s{i}"), b, rn.scan(b, refs)) for i, b in enumerate(bodies, start=1)
    ]
    return co.check(texts, refs, view or {}, inh, exhibits)


def rules(res: co.Result) -> list[tuple[str, str]]:
    return [(i.rule, i.level) for i in res.items]


# ------------------------------------------------------------------ (a) one measure, two values
def test_one_measure_with_two_values_is_an_error_that_shows_both_places():
    res = check("SBC was $50m in FY2025.", "In FY2025 SBC was $62m.")
    assert rules(res) == [("value", "error")]
    item = res.items[0]
    assert "$50m" in item.text and "$62m" in item.text and "Section 1" in item.text + item.place.where


@pytest.mark.parametrize(
    "a, b",
    [
        ("SBC was $50m in FY2025.", "SBC was $62m in FY2026."),  # another year
        ("SBC was $50.4m in FY2025.", "In FY2025 SBC was $50m."),  # rounding
        ("SBC was $50m in FY2025.", "In FY2025 consensus SBC was $62m."),  # the Street's
        ("Net income was $50m in FY2025.", "In FY2025 adjusted net income was $62m."),  # another basis
        ("Free cash flow was $250m in FY2025.", "In FY2025 unlevered free cash flow was $200m."),
        ("SBC is $50m in FY2026E.", "In the bear case SBC is $62m in FY2026E."),  # another case
        ("SBC was $50m in FY2025.", "If SBC were $62m in FY2025, the plan would fail."),  # a condition
        ("SBC was $50m in FY2025.", "Our previous estimate of FY2025 SBC was $62m."),
        ("SBC was $50m in FY2025.", "SBC was $12m in Q4 FY2025."),  # a quarter
        ("SBC was $50m in FY2025.", "SBC was about $52m in FY2025."),  # said to be approximate
    ],
)
def test_values_on_a_stated_different_basis_are_not_contradictions(a: str, b: str):
    assert check(a, b).items == []


def test_a_table_pasted_as_one_line_is_not_read():
    flat = "Fiscal Year 2026 Summary Revenue$215,938 $130,497 Up 65% Opex $23,076 $16,405 Operating income "
    flat += "$130,387 $81,453 Net income $120,067 $72,880 Diluted EPS $4.90 $2.94"
    assert check(flat).items == []


def test_an_exhibit_is_compared_with_the_text():
    table = [["", "FY24", "FY25"], ["SBC ($m)", "40.0", "44.0"]]
    res = check("SBC was $52m in FY2025.", exhibits=[(2, "Costs", table)])
    assert rules(res) == [("value", "error")] and "Exhibit 2" in res.items[0].text + res.items[0].place.where


def test_a_dcf_value_outside_its_own_methods_or_range():
    bad = check(
        "Our price target weights 100% our DCF ($27.75).",
        "Base-case values by method: DCF perpetuity $9.49 and DCF exit multiple $9.60.",
    )
    assert rules(bad) == [("value", "error")]
    assert rules(check("The DCF gives $27.75 per share. The DCF value ranges from $8.40 to $11.42.")) == [
        ("value", "error")
    ]
    ok = "The DCF gives $27.75 per share. The probability-weighted DCF value of $40.00 is a cross-check. "
    assert check(ok + "The DCF value ranges from $21.00 to $31.42.").items == []


# ------------------------------------------------------------------ (b) not available, yet used
def test_a_measure_called_not_reported_that_a_broker_quotes_and_the_report_watches():
    res = check(
        "Acme does not report ARR.",
        "J.P. Morgan: “Total ARR exited the quarter at $27.5bn, ahead of consensus.”",
        "Watch ARR and revenue growth each quarter.",
    )
    assert rules(res) == [("availability", "warning")] * 2
    assert "Section 2" in res.items[0].text and "Section 3" in res.items[1].text


def test_the_other_ways_of_saying_not_available():
    quoted = "ARR was $27.5bn at the end of the year."
    for said in (
        "ARR is not disclosed.",
        "_Not shown, as the data is not reported: ARR bridge; net revenue retention._",
        "ARR and net revenue retention (the company reports neither).",
    ):
        assert ("availability", "warning") in rules(check(said, quoted)), said


@pytest.mark.parametrize(
    "said",
    [
        "Acme does not report EPS by quarter.",  # one cut of it
        "ARR was not reported for FY2021.",  # one year
        "Zenith Inc does not report ARR.",  # another company
        "The approved history has no ARR figure.",  # about our records, not about the company
        "NR = Not Rated, NA = Not Available, ARR = annual recurring revenue.",  # a glossary
    ],
)
def test_a_narrower_statement_does_not_clash(said: str):
    biz = {"peers": [{"ticker": "ZEN", "name": "Zenith Inc"}]}
    assert check(said, "ARR was $27.5bn. EPS was $2.30 in FY2026E.", business=biz).items == []


def test_watching_a_measure_against_a_path_the_model_does_not_have():
    res = check("Watch renewal rate and revenue growth: two quarters below the base-case path break it.")
    assert rules(res) == [("availability", "warning")] and "Renewal rate" in res.items[0].text
    res = check("Watch comparable sales growth each quarter against the base-case path.")
    assert "Comparable sales growth" in res.items[0].text  # not revenue growth, though it says "sales"


def test_watching_measures_the_model_forecasts_is_fine_and_so_is_following_one_without_a_path():
    assert check("Watch revenue growth and the operating margin against the base-case path.").items == []
    assert check("We also follow RPO, which our model does not forecast.", "RPO was $22bn.").items == []


def test_no_kpi_was_approved_next_to_a_kpi_table():
    table = "| KPI | Latest value | Period |\n|---|---|---|\n| RPO | $22.2bn | Q3 FY26 |\n"
    assert rules(check("No company KPI was approved in Stage 3.", table)) == [("availability", "warning")]


# ------------------------------------------------------------------ (c) price, target, scenarios
def test_a_percentage_that_the_two_amounts_do_not_give():
    res = check("Our target of $120.00 is +35% from the $100.00 share price.")
    assert rules(res) == [("percent", "error")] and res.items[0].expected == "+20%"
    assert rules(check("Our revenue of $1,100m is 5.0% above the median of 3 brokers at $1,000m.")) == [
        ("percent", "error")
    ]
    assert rules(check("Our revenue of $950m is 5.0% above the median of 3 brokers at $1,000m.")) == [
        ("percent", "error")
    ]  # right size, wrong side


@pytest.mark.parametrize(
    "text",
    [
        "Our target of $120.00 is +20% from the $100.00 share price.",
        "Our downside case values the shares at $80.00 (-20% vs the share price).",
        "Our revenue of $28.0bn is 3.9% below the median of 3 brokers at $29.1bn.",
        "In FY2026 to date Acme reported revenue of $4,440m, +26.6% on the same quarters of the year before "
        "($3,507m).",
        "Our target is +31% against that median.",
        "Revenue was $1,000m, 74% of the total, against $900m a year ago.",
    ],
)
def test_percentages_that_hold_or_measure_something_else(text: str):
    assert check(text).items == []


def test_scenario_values_in_order_and_weighted():
    fine = "Scenario values per share: downside $60.00 (25% probability), base $100.00 (50% probability) and "
    fine += "upside $140.00 (25% probability). "
    assert check(fine + "Weighted by probability they give $100.00.").items == []
    assert rules(check(fine + "Weighted by probability they give $112.00.")) == [("scenario", "error")]
    swapped = fine.replace("$60.00", "$160.00")
    assert ("scenario", "error") in rules(check(swapped))
    assert ("scenario", "error") in rules(check(fine.replace("50%", "60%")))


def test_a_rating_against_its_own_target():
    view = {"rating_or_conviction": "Buy", "price_target": 80.0}
    assert rules(check("Text.", view=view)) == [("scenario", "warning")]
    assert check("The rating is a judgment beyond the bands.", view=view).items == []
    assert check("Text.", view={**view, "price_target": 130.0}).items == []


# ------------------------------------------------------------------ (d) directions
def test_a_verb_the_numbers_do_not_support():
    assert rules(check("The operating margin expands from 20.0% in FY2025 to 18.0% by FY2027E.")) == [
        ("direction", "warning")
    ]
    assert rules(check("We lower FY26E GAAP EPS 40% to $-0.36 (from $-0.60).")) == [("direction", "error")]
    # growth was 5.3% in FY2025 and is 10.0% in FY2026E: it does not slow
    res = check("In our base case growth slows to 10.0% in FY2026E.")
    assert rules(res) == [("direction", "warning")] and "5.3%" in res.items[0].text
    assert rules(check("Our revenue of $1,100m is in line with consensus of $1,250m.")) == [
        ("direction", "warning")
    ]
    assert rules(check("Our Q4 estimate of $900m is within company guidance of $800m to $850m.")) == [
        ("direction", "error")
    ]


@pytest.mark.parametrize(
    "text",
    [
        "The operating margin expands from -6.1% in FY2025 to -1.5% by FY2027E.",
        "In our base case growth accelerates to 10.0% in FY2026E.",
        "After FY2030E growth fades from 13.9% to 3.0% over 5 years.",  # "growth" is not a verb
        "We raise FY26E GAAP EPS to $-0.36 (from $-0.60).",
        "We raise FY26E revenue 3% to $1,100m (from $1,068m), in line with consensus.",
        "Our Q4 estimate of $825m is within company guidance of $800m to $850m.",
        "Right if FY2027E revenue growth runs at 13.6% or better; wrong if it slows towards 5.0%.",
    ],
)
def test_verbs_that_fit(text: str):
    assert check(text).items == []


# ------------------------------------------------------------------ (e) heading and answer
def test_a_debate_answered_with_another_measure():
    head = "**Debate 1: EPS.**\n\n- Bull case: “Buybacks help.”\n\nWhere we stand: "
    res = check(head + "our base case, with 10.0% revenue growth in FY26E, sits closer to the bull case.")
    assert rules(res) == [("heading", "warning")]
    assert check(head + "our non-GAAP EPS is $2.30 in FY26E.").items == []
    other = "**Debate 1: Competition.**\n\nWhere we stand: our base case has 10.0% revenue growth in FY26E."
    assert check(other).items == []  # no measure in the heading: nothing to hold the answer to


def test_a_key_question_about_what_the_price_implies_is_about_growth():
    q = {"question": "What growth does the current price imply?", "answer": "Revenue growth of 9%."}
    assert check("Text.", view={"key_question_answers": [q]}).items == []
    q = {"question": "Can free cash flow keep up?", "answer": "Revenue grows."}
    assert rules(check("Text.", view={"key_question_answers": [q]})) == [("heading", "warning")]


# ------------------------------------------------------------------ (f) tables
def table(*rows: list[str]) -> list[tuple[int, str, list[list[str]]]]:
    return [(1, "A table", list(rows))]


def test_a_blended_row_that_does_not_blend_the_rows_above_it():
    head = ["Method", "Weight", "Base", "Upside"]
    a, b = ["DCF perpetuity", "60%", "$410.00", "$434.82"], ["DCF exit multiple", "40%", "$361.15", "$382.99"]
    res = check("Text.", exhibits=table(head, a, b, ["Blended", "100%", "$336.77", "$356.88"]))
    assert rules(res) == [("table", "error")] and "same holds for Upside" in res.items[0].text  # one per row
    assert (
        check("Text.", exhibits=table(head, a, b, ["DCF blended", "100%", "$390.46", "$414.09"])).items == []
    )
    target = ["Price target by case (P/E)", "-", "$336.77", "$356.88"]
    assert check("Text.", exhibits=table(head, a, b, target)).items == []


def test_x_less_y_on_two_bases():
    head = ["", "FY25", "FY26E"]
    fcf = ["Free cash flow ($bn)", "9.9", "9.0"]
    bad = check("Text.", exhibits=table(head, fcf, ["FCF less SBC ($bn)", "7.9", "9.0"]))
    assert rules(bad) == [("table", "error")] and "FY26E" in bad.items[0].text
    assert check("Text.", exhibits=table(head, fcf, ["FCF less SBC ($bn)", "7.9", "6.8"])).items == []
    # a company with next to no stock compensation: the two rows are close in every year
    tiny = ["FCF less SBC ($bn)", "9.9", "9.0"]
    assert check("Text.", exhibits=table(head, fcf, tiny)).items == []


def test_growth_and_margin_rows_against_the_rows_they_come_from():
    head = ["$ millions", "FY24", "FY25", "FY26E"]
    rev, oi = ["Revenue", "950", "1,000", "1,100"], ["Operating income", "180", "200", "231"]
    good = [["Revenue growth", "-", "5.3%", "10.0%"], ["Operating margin", "18.9%", "20.0%", "21.0%"]]
    assert check("Text.", exhibits=table(head, rev, *good[:1], oi, *good[1:])).items == []
    stale = ["Revenue growth", "-", "5.3%", "14.0%"]
    assert ("table", "error") in rules(check("Text.", exhibits=table(head, rev, stale)))
    stale = ["Operating margin", "18.9%", "20.0%", "25.0%"]
    assert ("table", "error") in rules(check("Text.", exhibits=table(head, rev, oi, stale)))


def test_a_growth_column_that_skips_a_year():
    res = check(
        "Text.", exhibits=table(["", "FY26", "FY28E"], ["Sales", "100", "250"], ["Growth", "-", "150.0%"])
    )
    assert ("table", "warning") in rules(res)


def test_change_and_total_rows():
    head = ["", "Period", "New", "Previous", "Change"]
    assert rules(
        check("Text.", exhibits=table(head, ["EPS ($)", "FY27E", "$-0.36", "$-0.60", "-40.0%"]))
    ) == [("table", "error")]
    assert check("Text.", exhibits=table(head, ["EPS ($)", "FY27E", "$-0.36", "$-0.60", "n.m."])).items == []
    split = [["Segment", "FY25"], ["North", "600"], ["South", "300"]]
    assert rules(check("Text.", exhibits=table(*split, ["Total", "1,000"]))) == [("table", "warning")]
    assert check("Text.", exhibits=table(*split, ["Total", "901"])).items == []  # rounding


# ------------------------------------------------------------------ in the checks
def view(body: str) -> dict[str, Any]:
    return {"sections": [{"id": "a", "title": "Estimates", "body": body}]}


def test_errors_block_approval_warnings_do_not_and_both_have_a_place_to_go():
    clash = view("SBC was $50m in FY2024. Later: SBC was $62m in FY2024.")
    rep = rc.run(clash, inherited())
    item = next(i for i in rep.items if i.group == "contradictions")
    assert (
        item.level == "error"
        and item.target == "a"
        and clash["sections"][0]["body"][item.start : item.end]
        in (
            "$50m",
            "$62m",
        )
    )
    assert item.fix is None  # the analyst's words are never changed for them
    assert any("$62m" in x for x in rc.blocking(clash, inherited()))
    soft = view("Watch renewal rate against the base-case path.")
    assert not rc.blocking(soft, inherited())
    assert any(i.id == "contradictions.availability" for i in rc.run(soft, inherited()).of("warning"))


def test_a_report_that_agrees_with_itself_says_so():
    rep = rc.run(view("Revenue was $1,000m in FY2025."), inherited())
    got = [i for i in rep.items if i.group == "contradictions"]
    assert [i.level for i in got] == ["pass"]


def test_every_error_text_reaches_its_own_line_of_the_approval_checklist():
    head = ["Method", "Weight", "Base"]
    bodies = [
        "SBC was $50m in FY2025. Then again, SBC was $62m in FY2025.",
        "Our target of $120.00 is +35% from the $100.00 share price.",
        "We lower FY26E GAAP EPS 40% to $-0.36 (from $-0.60).",
        "The DCF gives $27.75 per share. The DCF value ranges from $8.40 to $11.42.",
        "Our Q4 estimate of $900m is within company guidance of $800m to $850m.",
        "Values: downside $160.00 (25% probability), base $100.00 (60% probability), upside $140.00 (25%).",
        "Values: downside $60.00 (25%), base $100.00 (50%), upside $140.00 (25%). Weighted by probability "
        "they give $140.00.",
    ]
    ex = [
        (1, "a", [head, ["A", "60%", "$4"], ["B", "40%", "$3"], ["Blended", "100%", "$9"]]),
        (2, "b", [["", "FY25", "FY26E"], ["FCF", "9.9", "9.0"], ["FCF less SBC", "7.9", "9.0"]]),
        (3, "c", [["", "FY25", "FY26E"], ["Revenue", "100", "110"], ["Growth", "-", "30.0%"]]),
        (4, "d", [["", "New", "Previous", "Change"], ["EPS", "-0.36", "-0.60", "-40.0%"]]),
    ]
    errors = [i for i in check(*bodies, exhibits=ex).items if i.level == "error"]
    assert len(errors) >= 11
    for e in errors:
        assert any(p in e.text.lower() for p in CONTRADICTION_PHRASES), e.text


def test_growth_with_a_53rd_week_taken_out_is_not_the_growth_of_the_revenue_row():
    head, rev = ["$ millions", "FY24", "FY25"], ["Revenue", "107,412", "106,566"]
    plain = check("Text.", exhibits=table(head, rev, ["Net sales growth", "2.0%", "0.8%"]))
    assert ("table", "error") in rules(plain)  # reported growth was -0.8%
    row = ["Net sales growth, 52 weeks on 52", "2.0%", "0.8%"]
    assert check("Text.", exhibits=table(head, rev, row)).items == []
