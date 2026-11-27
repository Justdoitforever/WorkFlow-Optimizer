"""Stage 6 reads a bank's own lines from the bank template (erw.engine.bank_model): net interest margin,
provisions, efficiency, CET1, ROTCE and tangible book, never EBIT or operating margins. CET1 is written only
when the analyst entered it (it is not in SEC XBRL); otherwise the draft says so. No network: EDGAR is off."""

from __future__ import annotations

from typing import Any

import pytest

from erw.domain.models import StageId
from erw.domain.stages.stage6_templates import template_for
from erw.services import report_draft as rdft
from erw.services import report_numbers as rn
from erw.services.report_draft.analysis import fin
from erw.services.report_draft.risks import _downside
from tests.unit.engine.bank_fixture import bank_facts, companyfacts
from tests.unit.engine.test_bank_model import CAPITAL, _model


def _inh(capital: dict[str, Any] | None) -> dict[str, Any]:
    return {
        StageId.BRIEF.key: {
            "company": {"name": "Test Bank", "ticker": "TBK"},
            "as_of_date": "2026-11-24",
            "framing": "sell_side",
        },
        StageId.BUSINESS.key: {"industry_pack_id": "banks"},
        StageId.HISTORY.key: {"facts": bank_facts(companyfacts("jpm_bank"))},
        StageId.FORECAST.key: _model("jpm_bank", capital),
        StageId.VALUATION.key: {},
    }


@pytest.fixture(scope="module")
def with_capital() -> dict[str, Any]:
    return _inh(CAPITAL)


def _draft(inh: dict[str, Any]) -> tuple[Any, rdft.Draft]:
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    return src, rdft.draft(src, template_for("sell_side", "cfa_research_challenge"))


def _text(d: rdft.Draft) -> str:
    return " ".join(s.body for s in d.sections)


def test_fin_reads_the_bank_lines_base_year_first(with_capital: dict[str, Any]) -> None:
    src, _ = _draft(with_capital)
    f = fin(src)
    st = with_capital[StageId.FORECAST.key]["statements"]["base"]
    assert f.is_bank and f.financial
    assert f.b("nim", 0) == pytest.approx(st["ratios"]["nim"][0])
    assert f.b("provision", 1) == pytest.approx(st["income_statement"]["provision"][1])
    assert f.b("cet1_ratio", 0) == pytest.approx(0.15)


def test_the_draft_reads_nim_provisions_cet1_and_rotce_not_margins(with_capital: dict[str, Any]) -> None:
    _, d = _draft(with_capital)
    text = _text(d)
    for phrase in (
        "net interest margin",
        "provisions for credit losses",
        "ROTCE",
        "CET1 ratio",
        "Efficiency",
    ):
        assert phrase in text, phrase
    assert "operating margin" not in text.lower() and "EBIT" not in text
    assert "Tangible book value per share" in text


def test_every_bank_figure_in_the_draft_matches_the_model(with_capital: dict[str, Any]) -> None:
    _, d = _draft(with_capital)
    refs = rn.references(with_capital)
    bad = [f for s in d.sections for f in rn.scan(s.body, refs) if f.status == rn.MISMATCH and f.strict]
    assert not bad, [(f.text, f.context) for f in bad]


def test_without_a_cet1_input_capital_is_said_to_be_missing_never_written() -> None:
    inh = _inh(None)
    _, d = _draft(inh)
    text = _text(d)
    assert "CET1 ratio was" not in text and "CET1 ratio |" not in text
    assert "CET1 and risk-weighted assets are not in the SEC XBRL data" in text


def test_a_credit_risk_reads_the_downside_cases_provisions(with_capital: dict[str, Any]) -> None:
    src, _ = _draft(with_capital)
    f = fin(src)
    line = _downside(src, f, "A deterioration in credit quality could raise loan losses")
    assert "provisions for credit losses" in line and "against the base case" in line
    rate = _downside(src, f, "Lower interest rates would compress the net interest margin")
    assert "net interest margin" in rate and "points" in rate


def test_key_financials_exhibit_shows_the_bank_lines(with_capital: dict[str, Any]) -> None:
    from erw.exhibits import catalog
    from erw.exhibits.data import gather

    d = gather(with_capital)
    table = catalog._kfin_build(d, {}).table or []
    names = [r[0] for r in table]
    assert {"Net interest margin", "ROTCE", "CET1 ratio"} <= set(names)
    assert "Operating margin" not in names
    nim = table[names.index("Net interest margin")]
    assert nim[0] == "Net interest margin" and len(nim) == len(table[0])
