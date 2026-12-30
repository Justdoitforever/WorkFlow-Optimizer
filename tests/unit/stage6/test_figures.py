"""Report figures follow the approved stages (erw.services.figures), for any company:

* the engine's figures are linked; after the model changes they read as the new approved values;
* the words around a figure can be edited and the link holds; a figure the analyst types stays as typed;
* nothing is guessed: no year named, two possible values, a value the stages no longer hold or a turned sign
  is left alone and named; a linking fault never loses the text."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from app.pages import stage6_view as s6
from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.services import figures as fg
from erw.services import report_checks as rc
from erw.services import scorecard as sc
from erw.services.approvals import WorkflowError
from tests.fixtures_payloads import VALID

BODY = (
    "We set the price target at $120.00 using 57% 13.0x EV/FCF (FCF before SBC, the peers' basis) "
    "+ 43% DCF, +20% from $100.00.\n\n"
    "Revenue in FY2027E is $1.10bn, growth of 10.0%.\n\n"
    "| Line | FY2027E | FY2028E |\n|---|---|---|\n| Revenue ($m) | 1,100 | 1,210 |\n"
    "| Net income ($m) | 50 | 60 |"
)


def inputs(target: float = 120.0, rev: float = 1100.0, ni: float = 50.0) -> dict[str, Any]:
    statement = {
        "periods": ["FY2026A", "FY2027E", "FY2028E"],
        "income_statement": {"revenue": [1000.0, rev, rev * 1.1], "net_income": [40.0, ni, ni * 1.2]},
    }
    cases = {
        "downside": {"target": target - 40},
        "base": {"target": target},
        "upside": {"target": target + 30},
    }
    return {
        StageId.FORECAST.key: {"statements": {"base": statement}},
        StageId.VALUATION.key: {
            "wacc_build": {"share_price": {"value": 100.0}},
            "price_target": {"target": target, "cases": cases, "multiple": 13.0},
        },
    }


def report(body: str = BODY, **extra: Any) -> dict[str, Any]:
    view = {
        "report_title": "ACME: price target $120.00",
        "price_target": 120.0,
        "fair_value_range": [80.0, 150.0],
        "sections": [{"id": "s1", "title": "Valuation", "body": body}],
        "claims": [{"text": body.split("\n\n")[0], "section_id": "s1", "claim_type": "company_fact"}],
        **extra,
    }
    return fg.settle(view, inputs())


def body(view: dict[str, Any]) -> str:
    return str(view["sections"][0]["body"])


def test_every_copy_of_a_figure_follows_the_model() -> None:
    new = inputs(150.0, 1250.0, 55.0)
    out = fg.refresh(report(), new)
    assert out["price_target"] == 150.0 and out["fair_value_range"] == [110.0, 180.0]
    assert out["report_title"] == "ACME: price target $150.00"
    # the sentence that names "the peers' basis" too: it is the one that kept its old target
    assert "price target at $150.00" in body(out) and "+50% from $100.00" in body(out)
    assert "$1.25bn, growth of 25.0%" in body(out)
    assert "| Revenue ($m) | 1,250 | 1,375 |" in body(out) and "| Net income ($m) | 55 | 66 |" in body(out)
    assert out["claims"][0]["text"] == body(out).split("\n\n")[0]  # the claim stays on its sentence
    assert "$150.00" in out["report_doc"]
    assert {"Price target field", "Report title", "Valuation"} == {
        c["where"] for c in out["figures"]["changes"]
    } - {"Value range field"}
    assert fg.out_of_date(out, new) == [] and fg.out_of_date(report(), inputs()) == []


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("Buy, price target $120.00 (20% upside)", "Buy, price target $150.00 (50% upside)"),
        ("Buy, 12-month target $120.00 (+20%)", "Buy, 12-month target $150.00 (+50%)"),
        (
            # the sign turned: left as it is, and named
            "Our downside case values the shares at $80.00 (-20% vs the share price).",
            "Our downside case values the shares at $110.00 (-20% vs the share price).",
        ),
        (
            "Our upside case values the shares at $150.00 (+50% vs the share price).",
            "Our upside case values the shares at $180.00 (+80% vs the share price).",
        ),
        ("Our price target is $120.00; margins were 20% last year.",
         "Our price target is $150.00; margins were 20% last year."),
    ],
)  # fmt: skip
def test_a_percentage_against_the_price_follows_its_value(text: str, want: str) -> None:
    out = fg.refresh(report(text), inputs(150.0))
    assert body(out) == want
    assert bool(out["figures"]["left"]) == ("downside case" in text)


def test_the_words_around_a_figure_can_change_and_it_still_follows() -> None:
    view = report()
    edited = copy.deepcopy(view)
    edited["sections"][0]["body"] = "Intro of mine. " + BODY.replace(
        "We set the price target at $120.00 using",
        "After checking by hand we are comfortable with $120.00, on",
    )
    edited = fg.settle(edited, inputs(), view, typed=True)
    assert "comfortable with $150.00, on" in body(fg.refresh(edited, inputs(150.0)))
    assert fg.count(edited) == fg.count(view)


def test_a_figure_the_analyst_types_stays_as_typed() -> None:
    view = report()
    edited = copy.deepcopy(view)
    edited["sections"][0]["body"] = BODY.replace("$120.00", "$135.00") + "\n\nI value it at $120.00 myself."
    edited["price_target"] = 135.0
    edited = fg.settle(edited, inputs(), view, typed=True)
    out = fg.refresh(edited, inputs(150.0))
    assert out["price_target"] == 135.0 and "price target at $135.00" in body(out)
    assert "I value it at $120.00 myself" in body(out)
    # the title was linked to the target: it follows the analyst's own target, not Stage 5's
    assert out["report_title"] == "ACME: price target $135.00"


def test_a_typed_figure_can_be_linked_and_a_linked_one_kept() -> None:
    view = report()
    typed = copy.deepcopy(view)
    typed["sections"][0]["body"] = BODY + "\n\nOur price target is $120.00."
    typed = fg.settle(typed, inputs(), view, typed=True)
    own = fg.own_figures(typed, inputs())
    assert [x["t"] for x in own] == ["$120.00"]
    fix = next(i.fix for i in rc.figure_items(typed, inputs(), []) if i.id == "figures.own")
    linked, said = rc.apply_fix(typed, fix, inputs())
    assert "follows" in said and body(fg.refresh(linked, inputs(150.0))).endswith(
        "Our price target is $150.00."
    )
    first = view["figures"]["places"]["section:s1"]["links"][0]
    kept = fg.keep(view, "section:s1", first["s"])
    assert "price target at $120.00" in body(fg.refresh(kept, inputs(150.0)))


@pytest.mark.parametrize(
    "text",
    [
        "NTM revenue growth of 10% supports the multiple.",  # no fiscal year's figure
        "The Street's price target is $120.00.",
        "Peer Corp revenue in FY2027E is $1.10bn.",
        "We raise the price target from $120.00.",  # the target before
        "Buy only below $100.00.",
        "If revenue growth in FY2027E fell to 10% we would sell.",
    ],
)
def test_a_figure_that_is_not_plainly_the_models_is_not_linked(text: str) -> None:
    inh = inputs()
    inh[StageId.BUSINESS.key] = {"peers": [{"ticker": "PEER", "name": "Peer Corp"}]}
    assert fg.links_in(text, fg.approved(inh)) == []


def test_a_turned_sign_is_named_and_blocks_and_a_table_cell_takes_its_sign() -> None:
    text = "Net income in FY2027E is $50m.\n\n| Line | FY2027E |\n|---|---|\n| Net income ($m) | 50 |"
    new = inputs(ni=-20.0)
    out = fg.refresh(report(text), new)
    assert "is $50m." in body(out) and "| -20 |" in body(out)
    assert "turned negative" in out["figures"]["left"][0]["why"]
    items = [i for i in rc.run(out, new).errors if i.found == "$50m"]
    assert items and "the approved value is" in items[0].text


def test_a_figure_the_stages_no_longer_hold_is_left_and_named() -> None:
    gone = inputs()
    gone[StageId.FORECAST.key] = {}
    gone[StageId.VALUATION.key] = {}
    out = fg.refresh(report(), gone)
    assert body(out) == BODY and out["price_target"] == 120.0
    assert {"the approved stages no longer hold it", "Stage 5 no longer gives it"} == {
        x["why"] for x in out["figures"]["left"]
    }
    assert out["figures"]["changes"] == []


def test_a_figure_that_could_be_two_values_is_left() -> None:
    link = {"m": "value_per_share", "h": "value", "l": "Value", "src": ["a", "b"], "cs": [""], "v": 9.0}
    refs = fg.approved(inputs())
    refs.flat["value_per_share"] = [fg.rn.Ref(9.0, "", "a"), fg.rn.Ref(11.0, "", "b")]
    now, _, why = fg._now({**link, "t": "$9.00", "k": 1.0, "s": 0}, refs)
    assert now is None and "$11.00 or $9.00" in why


def test_a_linking_fault_never_loses_the_text(monkeypatch: Any) -> None:
    def broken(*_a: Any, **_k: Any) -> Any:
        raise ValueError("no")

    monkeypatch.setattr(fg, "links_in", broken)
    view = {"sections": [{"id": "s1", "title": "V", "body": BODY}]}
    out = STAGES[StageId.VIEW].settle(view, inputs())
    assert body(out) == BODY
    assert "could not be linked" in rc.figure_items(out, inputs(), [])[0].text


def test_the_checks_list_what_changed() -> None:
    new = inputs(150.0)
    rep = rc.run(fg.refresh(report(), new), new)
    said = [i.text for i in rep.items if i.id == "figures.updated"]
    assert any("$120.00 → $150.00" in t for t in said)
    assert any("not linked (57%, 13.0x, 43%)" in t for t in said)  # the rest of the target's sentence


def test_one_definition_of_the_value_range() -> None:
    val = inputs()[StageId.VALUATION.key]
    assert s6.from_valuation({}, {StageId.VALUATION.key: val})[0]["fair_value_range"] == [80.0, 150.0]
    dcf = {
        "scenarios": {},
        "football_field": [{"case": c, "blended": v} for c, v in (("downside", 3), ("base", 5))],
    }
    assert sc.value_range(dcf) == [3.0, 5.0] and sc.value_range({}) is None


def _with_target(value: float) -> dict[str, Any]:
    return {
        **VALID[StageId.VALUATION],
        "price_target": {"target": value, "cases": {"base": {"target": value}}},
    }


def test_a_new_version_follows_the_reapproved_valuation(wf: Any, runs: Any) -> None:
    run = runs.start("ACME", "ACME").run_id
    for st in StageId.VIEW.upstream:
        wf.create_draft(run, st, _with_target(120.0) if st == StageId.VALUATION else VALID[st])
        wf.approve_stage(run, st)
    text = "Our price target is $120.00."
    view = {**VALID[StageId.VIEW], "price_target": 120.0, "fair_value_range": None, "claims": []}
    view["sections"] = [{"id": "s1", "title": "Valuation", "body": text}]
    wf.create_draft(run, StageId.VIEW, view)
    edited = copy.deepcopy(wf.current(run, StageId.VIEW).payload)
    edited["sections"][0]["body"] = "Checked by hand: our price target is $120.00."
    wf.update_draft(run, StageId.VIEW, edited)
    wf.edit_approved(run, StageId.VALUATION, _with_target(150.0), note="new multiple")
    with pytest.raises(WorkflowError, match="approved value is"):  # the old text cannot be approved as is
        wf.reapprove_unchanged(run, StageId.VIEW, note="no change")
    out = wf.rerun_on_new_inputs(run, StageId.VIEW).payload
    assert out["price_target"] == 150.0
    assert out["sections"][0]["body"] == "Checked by hand: our price target is $150.00."
    assert [c["now"] for c in out["figures"]["changes"]] == ["$150.00", "$150.00"]
