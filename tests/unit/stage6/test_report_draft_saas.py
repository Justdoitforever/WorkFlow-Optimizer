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
    assert "does not report ARR" in text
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
