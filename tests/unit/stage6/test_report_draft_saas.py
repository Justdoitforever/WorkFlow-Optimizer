"""Stage 6 reads the SaaS template's lines (ARR, NRR, billings, FCF less SBC, Rule of 40): the draft,
the key-financials exhibit and the number checker, with nothing the company does not report."""

from __future__ import annotations

from typing import Any

import pytest

from erw.domain.models import StageId
from erw.domain.stages.stage6_templates import template_for
from erw.services import report_draft as rdft
from erw.services import report_numbers as rn
from erw.services.report_draft.analysis import fin
from tests.unit.engine.saas_fixture import saas_facts
from tests.unit.engine.test_saas_model import NAMES, _model


def _inh(ticker: str) -> dict[str, Any]:
    return {
        StageId.BRIEF.key: {
            "company": {"name": NAMES[ticker], "ticker": ticker.upper()},
            "as_of_date": "2026-12-09",
            "framing": "sell_side",
        },
        StageId.BUSINESS.key: {"industry_pack_id": "software_saas"},
        StageId.HISTORY.key: {"facts": saas_facts(ticker)},
        StageId.FORECAST.key: _model(ticker),
        StageId.VALUATION.key: {},
    }


@pytest.fixture(scope="module")
def crwd() -> dict[str, Any]:
    return _inh("crwd")


def _draft(inh: dict[str, Any]) -> tuple[Any, rdft.Draft]:
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    return src, rdft.draft(src, template_for("sell_side", "cfa_research_challenge"))


def _text(d: rdft.Draft) -> str:
    return " ".join(s.body for s in d.sections)


def test_fin_reads_the_saas_lines_base_year_first(crwd: dict[str, Any]) -> None:
    src, _ = _draft(crwd)
    f = fin(src)
    sa = crwd[StageId.FORECAST.key]["statements"]["base"]["saas"]
    assert f.is_saas and not f.is_bank
    assert f.s("arr", 0) == pytest.approx(5252.751, abs=0.01)
    assert f.s("billings", 1) == pytest.approx(sa["billings"]["billings"][1])
    assert f.s("rule_of_40", 1) == pytest.approx(sa["cash"]["rule_of_40"][1])
    assert "grr" not in f.saas  # CrowdStrike does not report gross retention: no line, no figure


def test_the_draft_reads_arr_billings_and_the_rule_of_40(crwd: dict[str, Any]) -> None:
    _, d = _draft(crwd)
    text = _text(d)
    for phrase in ("ending ARR of", "billings of", "Rule of 40", "free cash flow less stock", "Ending ARR"):
        assert phrase in text, phrase
    assert "gross revenue retention was" not in text


def test_every_saas_figure_in_the_draft_matches_the_model(crwd: dict[str, Any]) -> None:
    _, d = _draft(crwd)
    refs = rn.references(crwd)
    assert refs.series["arr"][""][2026] == pytest.approx(5252.751, abs=0.01)
    bad = [f for s in d.sections for f in rn.scan(s.body, refs) if f.status == rn.MISMATCH and f.strict]
    assert not bad, [vars(f) for f in bad]


def test_a_company_without_arr_says_so_and_writes_no_arr() -> None:
    inh = _inh("crm")
    _, d = _draft(inh)
    text = _text(d)
    assert "ending ARR of" not in text and "Ending ARR" not in text
    # what our records lack is said of our records: nobody checked whether the company gives the figure
    assert "approved history has no figure for ARR" in text and "does not report ARR" not in text
    assert "current RPO of" in text


def test_key_financials_exhibit_shows_the_saas_lines(crwd: dict[str, Any]) -> None:
    from erw.exhibits import catalog
    from erw.exhibits.data import gather

    d = gather(crwd)
    table = catalog._kfin_build(d, {}).table or []
    names = [r[0] for r in table]
    assert any(n.startswith("Ending ARR") for n in names) and "Rule of 40" in names
    r40 = table[names.index("Rule of 40")]
    assert len(r40) == len(table[0])


def test_other_templates_have_no_saas_lines() -> None:
    from tests.unit.stage6.test_report_draft_bank import CAPITAL
    from tests.unit.stage6.test_report_draft_bank import _inh as bank_inh

    src, _ = _draft(bank_inh(CAPITAL))
    assert not fin(src).is_saas


def test_fcf_less_stock_compensation_is_checked_against_its_own_line(crwd: dict[str, Any]) -> None:
    # the draft writes "free cash flow less stock compensation": that is FCF less SBC, never plain FCF
    refs = rn.references(crwd)
    sa = crwd[StageId.FORECAST.key]["statements"]["base"]["saas"]
    v = sa["cash"]["fcf_less_sbc"][2]
    text = f"For FY28E that means free cash flow less stock compensation of ${v:,.0f}m."
    found = [f for f in rn.scan(text, refs) if f.text.startswith("$")]
    assert found and all(f.metric == "fcf_less_sbc" and f.status != rn.MISMATCH for f in found)


def test_net_new_arr_is_never_read_as_arr(crwd: dict[str, Any]) -> None:
    # the longer wording wins where two overlap: "Net new ARR" is its own measure, not ending ARR
    refs = rn.references(crwd)
    arr = crwd[StageId.FORECAST.key]["schedules"]["base"]["saas"]["arr"]
    nna = arr["base"] - arr["prior"]
    text = f"Net new ARR was ${nna:,.0f}m in FY26, taking ending ARR to ${arr['base']:,.0f}m."
    found = {f.text: f for f in rn.scan(text, refs) if f.text.startswith("$")}
    assert found[f"${nna:,.0f}m"].metric == "net_new_arr"
    assert all(f.status != rn.MISMATCH for f in found.values())


def test_the_fcf_after_sbc_sentence_reads_each_figure_as_its_own_measure(crwd: dict[str, Any]) -> None:
    # the drafted wording names each figure before it: free cash flow, free cash flow after SBC, then SBC
    # (it used to read "...from $1,310m to $214m after SBC", and the $214m was checked as SBC)
    refs = rn.references(crwd)
    fcf, sbc = refs.values("fcf", 2026)[0].value, refs.values("sbc", 2026)[0].value
    text = (
        f"In FY26 free cash flow was ${fcf:,.0f}m and free cash flow after SBC ${fcf - sbc:,.0f}m, less "
        f"stock-based compensation of ${sbc:,.0f}m."
    )
    found = [f for f in rn.scan(text, refs) if f.text.startswith("$")]
    assert [f.metric for f in found] == ["fcf", "fcf_less_sbc", "sbc"]
    assert found[0].status != rn.MISMATCH and found[2].status != rn.MISMATCH


def test_without_broker_reports_the_debates_say_none_are_uploaded(crwd: dict[str, Any]) -> None:
    # no broker notes at all: the section says so, never that "the uploaded broker reports" lack a view
    src = rdft.load(None, crwd, {}, context={}, edgar=False)
    d = rdft.draft(src, template_for("sell_side", "sell_side_note"))
    body = " ".join(s.body for s in d.sections)
    assert "No debate could be drafted: no broker reports are uploaded for this company" in body
    assert "the uploaded broker reports have no sentences" not in body


def test_cash_and_investments_is_checked_as_cash_plus_securities(crwd: dict[str, Any]) -> None:
    # the drafted risk mitigant says "cash and investments of $X" (cash plus marketable securities); it
    # was checked against cash alone and reported as a mismatch (Salesforce: $9,565m vs cash $7,327m)
    inh = {**crwd, StageId.HISTORY.key: {"facts": list(crwd[StageId.HISTORY.key]["facts"])}}
    facts = inh[StageId.HISTORY.key]["facts"]
    last = max((f for f in facts if f["line_item"] == "cash"), key=lambda f: f["period"])
    facts.append({**last, "line_item": "securities", "value": 1234.0})
    refs = rn.references(inh)
    y = max(refs.hist_years)
    cash = refs.values("cash", y)[0].value
    assert refs.series["securities"][""][y] == 1234.0
    for amount, ok in ((cash + 1234.0, True), (cash, False)):
        text = (
            f"Cash and investments of ${amount:,.0f}m at the FY{y % 100:02d} year end give time to respond."
        )
        found = [f for f in rn.scan(text, refs) if f.text.startswith("$")]
        assert [f.metric for f in found] == ["cash_investments"]
        assert (found[0].status != rn.MISMATCH) is ok


def test_the_reported_year_fcf_is_the_models_when_software_is_capitalised(crwd: dict[str, Any]) -> None:
    # CrowdStrike capitalises software: the template's free cash flow deducts it (cash from operations -
    # capex - capitalised software), and the FCF/SBC exhibit and the drafted sentence used to leave it in
    # ($1,310m and $214m against the model's $1,241m and $145m), which the number check blocked
    from erw.exhibits import saas as sx

    cash = crwd[StageId.FORECAST.key]["statements"]["base"]["saas"]["cash"]
    assert crwd[StageId.FORECAST.key]["schedules"]["base"]["saas"].get("cap_software")  # the case it covers
    src, _d = _draft(crwd)
    fs = sx.fcf_sbc(src.data)
    i = fs["n_hist"] - 1
    assert fs["pre"][i] == pytest.approx(cash["fcf"][0], abs=0.6)
    assert fs["after"][i] == pytest.approx(cash["fcf_less_sbc"][0], abs=0.6)
    # the drafted sentence (report_draft/saas.py) built from those figures passes the number check
    pre, after = fs["pre"][i], fs["after"][i]
    text = (
        f"In {fs['periods'][i]} free cash flow was ${pre:,.0f}m and free cash flow after SBC ${after:,.0f}m, "
        f"less stock-based compensation of ${pre - after:,.0f}m."
    )
    found = [f for f in rn.scan(text, rn.references(crwd)) if f.text.startswith("$")]
    assert [f.metric for f in found] == ["fcf", "fcf_less_sbc", "sbc"]
    assert all(f.status != rn.MISMATCH for f in found), [(f.text, f.expected_value) for f in found]
