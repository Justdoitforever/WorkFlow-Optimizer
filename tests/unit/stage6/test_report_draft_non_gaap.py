"""The drafted report compares earnings with the Street like with like: non-GAAP to non-GAAP when the
Stage 4 non-GAAP layer is on and the Street quotes non-GAAP figures, GAAP to GAAP otherwise, and nothing
when the bases do not match or are not stated (said so in the draft). No network: EDGAR is off."""

from __future__ import annotations

import copy
from typing import Any

from erw.domain.models import StageId
from erw.domain.stages.stage6_templates import template_for
from erw.engine import non_gaap as ng
from erw.exhibits import catalog
from erw.services import report_draft as rdft
from erw.services import report_numbers as rn
from erw.services.report_draft.analysis import differences, earnings_compare, fin
from tests.unit.exhibits.test_exhibits import industrial

SEC_URL = "https://www.sec.gov/Archives/edgar/data/1/000000000125000001/ex99.htm"
PERIODS = ["FY2025A", "FY2026E", "FY2027E", "FY2028E"]


def _layer() -> dict[str, Any]:
    """A base-case non-GAAP layer on the industrial fixture (revenue 1,464 / 1,610 / 1,771 / 1,948)."""
    return {
        "basis": "non_gaap",
        "periods": PERIODS,
        "lines": [
            {
                "line": "sbc",
                "label": "Stock-based compensation",
                "section": "operating",
                "values": [50.0, 60.0, 66.0, 72.0],
                "include": True,
            },
            {
                "line": "amortization_intangibles",
                "label": "Amortization of acquired intangibles",
                "section": "operating",
                "values": [20.0, 20.0, 18.0, 16.0],
                "include": True,
            },
        ],
        "operating_income": [410.0, 418.6, 460.5, 506.5],
        "operating_margin": [0.28, 0.26, 0.26, 0.26],
        "net_income": [300.0, 340.0, 380.0, 420.0],
        "gaap_eps": [2.3, 2.6, 2.9, 3.2],
        "eps": [3.0, 3.4, 3.8, 4.2],
        "diluted_shares": [100.0, 100.0, 100.0, 100.0],
        "base_source": {"filed": "2025-12-10", "url": SEC_URL, "exhibit": "EX-99.1"},
    }


def _schedule(use: bool = True) -> dict[str, Any]:
    return {
        "status": "company" if use else "none",
        "use": use,
        "street": {"basis": "non_gaap" if use else "gaap", "label": "", "why": ""},
        "history": [
            {"period": "FY2025", "non_gaap_eps": 3.0, "non_gaap_operating_income": 410.0},
            {"period": "FY2024", "non_gaap_eps": 2.7, "non_gaap_operating_income": 370.0},
        ],
    }


def _inh(use: bool = True, layer: bool = True, basis: str = "non_gaap") -> dict[str, Any]:
    inh = copy.deepcopy(industrial())
    fc = inh[StageId.FORECAST.key]
    fc["schedules"] = {"non_gaap": _schedule(use)}
    if layer:
        fc["statements"]["base"]["non_gaap"] = _layer()
    word = "non-GAAP" if basis == "non_gaap" else "GAAP"
    val = inh[StageId.VALUATION.key]
    val["price_target"] = {
        "target": 48.0,
        "multiple": 14.0,
        "label": f"P/E on forward {word} EPS",
        "target_date": "2027-11-19",
        "earnings_basis": basis,
        "earnings_basis_note": f"{word} earnings: the brokers' basis.",
    }
    return inh


def _row(metric: str, value: float, basis: str, broker: str, period: str = "FY2026") -> dict[str, Any]:
    return {
        "metric": metric,
        "period": period,
        "value": value,
        "broker": broker,
        "basis": basis,
        "doc_id": f"doc_{broker}",
        "page": 2,
        "report_date": "2026-11-01",
        "source_kind": "broker",
    }


NG_STREET = [
    _row("eps", 3.3, "non_gaap", "A"),
    _row("eps", 3.5, "non_gaap", "B"),
    _row("eps", 2.5, "gaap", "C"),
    _row("operating_margin", 0.25, "non_gaap", "A"),
    _row("revenue", 1600.0, "", "A"),
]


def _src(inh: dict[str, Any], rows: list[dict[str, Any]]) -> Any:
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    src.data.street_rows = [dict(r) for r in rows]
    return src


def _draft(src: Any, layout: str = "cfa_research_challenge") -> rdft.Draft:
    return rdft.draft(src, template_for("sell_side", layout))


def _errors(d: rdft.Draft, inh: dict[str, Any]) -> list[Any]:
    refs = rn.references(inh)
    out = []
    for s in d.sections:
        out += [f for f in rn.scan(s.body, refs) if f.status == rn.MISMATCH and f.strict]
    return out


# ------------------------------------------------------------------ layer on, Street non-GAAP
def test_layer_on_compares_non_gaap_with_the_streets_non_gaap():
    inh = _inh()
    src = _src(inh, NG_STREET)
    f = fin(src)
    assert f.non_gaap and f.fc["eps_ng"][:2] == [3.4, 3.8]
    diffs = {(x.metric, x.year): x for x in differences(src, f)}
    eps = diffs[("non-GAAP EPS", "FY26E")]
    assert eps.ours == 3.4 and eps.street == 3.4  # median of A 3.3 and B 3.5; C's GAAP 2.5 is not used
    margin = diffs[("non-GAAP operating margin", "FY26E")]
    assert margin.ours == 0.26 and margin.street == 0.25
    assert "non-GAAP operating margin moving from 28.0% in FY25" in margin.driver
    # GAAP EPS is never set against a non-GAAP figure, nor against the GAAP broker once non-GAAP exists
    assert not any(m in ("EPS", "GAAP EPS") for m, _y in diffs)


def test_layer_on_draft_names_the_basis_and_gives_the_gaap_bridge():
    inh = _inh()
    src = _src(inh, NG_STREET)
    d = _draft(src)
    body = "\n".join(s.body for s in d.sections)
    assert "Our FY26E non-GAAP EPS of $3.40 is +0.0% against the median of 2 brokers" in body
    assert "non-GAAP operating margin of 26.0% is +1.0 pts against" in body
    # the GAAP figure and the reconciliation gap, from the company's own reconciliation lines
    assert "Our FY26E GAAP diluted EPS is $2.60, against non-GAAP EPS of $3.40." in body
    assert "leave out stock-based compensation and amortisation of acquired intangibles, net of" in body
    bridge = [c for s in d.sections for c in s.claims if "GAAP diluted EPS is $2.60" in c["text"]]
    assert bridge and all(SEC_URL in c["evidence_ids"] for c in bridge)
    # the estimates table carries both bases, each labelled
    assert "| Non-GAAP EPS ($) |" in body and "| GAAP diluted EPS ($) |" in body
    # the valuation follows the target's earnings basis
    assert "applied to the forward non-GAAP earnings of the 12 months" in body
    assert "The target multiple is applied to non-GAAP earnings" in body
    assert "not mixed in any one comparison" not in body
    # the old "not compared" sentence is gone: the comparison is now made like with like
    assert "so they are not compared with our GAAP" not in body
    assert _errors(d, inh) == []


def test_exhibit_compares_non_gaap_eps_and_margin_when_the_draft_does():
    inh = _inh()
    src = _src(inh, NG_STREET)
    built = catalog._cons_build(src.data, {})
    names = [r[0] for r in built.table]
    assert "Non-GAAP operating margin" in names and "Non-GAAP EPS ($)" in names
    eps = next(r for r in built.table if r[0] == "Non-GAAP EPS ($)")
    assert eps[2:6] == ["3.40", "3.40", "3.30-3.50", "2"]
    assert "Operating margin" not in names  # the GAAP margin is not shown against a non-GAAP Street


# ------------------------------------------------------------------ layer off: GAAP exactly as before
def test_layer_off_keeps_the_gaap_comparison_unchanged():
    on_off = _inh(use=False, layer=False, basis="gaap")
    plain = copy.deepcopy(industrial())
    plain[StageId.VALUATION.key]["price_target"] = on_off[StageId.VALUATION.key]["price_target"]
    a, b = _src(on_off, NG_STREET), _src(plain, NG_STREET)
    fa = fin(a)
    assert not fa.non_gaap and "eps_ng" not in fa.fc
    da, db = _draft(a), _draft(b)
    assert [s.body for s in da.sections] == [s.body for s in db.sections]
    body = "\n".join(s.body for s in da.sections)
    assert "non-GAAP EPS of" not in body and "Non-GAAP EPS ($)" not in body
    assert "Our FY26E GAAP EPS of $2.60 is +4.0% against" in body  # GAAP to GAAP (broker C)
    assert ng.comparison_basis(on_off[StageId.FORECAST.key], NG_STREET)["basis"] == "gaap"


def test_layer_on_without_non_gaap_street_stays_on_gaap():
    inh = _inh(basis="gaap")
    rows = [_row("eps", 2.5, "", "C")]  # no source labels anything adjusted: read as reported
    src = _src(inh, rows)
    f = fin(src)
    assert not f.non_gaap and f.layer  # the layer exists but the Street is GAAP
    diffs = differences(src, f)
    assert [x.metric for x in diffs if "EPS" in x.metric] == ["EPS"]
    body = "\n".join(s.body for s in _draft(src).sections)
    assert "non-GAAP EPS of" not in body


def test_target_on_another_basis_than_the_comparison_is_said():
    inh = _inh(basis="gaap")
    inh[StageId.VALUATION.key]["price_target"]["label"] = "P/E on forward GAAP EPS"
    src = _src(inh, NG_STREET)
    body = "\n".join(s.body for s in _draft(src).sections)
    assert "applied to the forward GAAP earnings" in body
    assert "compared with the Street on a non-GAAP basis, while the target uses GAAP earnings" in body


# ------------------------------------------------------------------ bases mixed or not stated
def test_unstated_basis_is_not_compared_and_the_draft_says_so():
    inh = _inh()
    rows = [
        _row("eps", 3.3, "", "A"),  # basis not stated
        _row("eps", 3.6, "", "B", "FY2027"),
        _row("operating_margin", 0.25, "non_gaap", "A"),  # the company is quoted non-GAAP elsewhere
    ]
    src = _src(inh, rows)
    f = fin(src)
    assert f.non_gaap
    cmp = earnings_compare(src, f, "eps", 0)
    assert cmp.diff is None and "do not say whether they are GAAP or non-GAAP" in cmp.note
    diffs = differences(src, f)
    assert not any("EPS" in x.metric for x in diffs)
    assert any("FY26E EPS" in n and "not compared" in n for n in src.notes)
    est = next(s for s in _draft(src).sections if s.topic == "financials")
    assert "do not say whether they are GAAP or non-GAAP; not compared with our" in est.body


def test_mixed_bases_compare_only_like_with_like():
    inh = _inh()
    rows = [
        _row("eps", 2.5, "gaap", "C"),  # EPS: GAAP only
        _row("operating_margin", 0.25, "non_gaap", "A"),  # margin: non-GAAP only
    ]
    src = _src(inh, rows)
    f = fin(src)
    diffs = {x.metric: x for x in differences(src, f) if x.year == "FY26E"}
    assert diffs["GAAP EPS"].ours == 2.6 and diffs["GAAP EPS"].street == 2.5
    assert diffs["non-GAAP operating margin"].ours == 0.26
    assert "non-GAAP EPS" not in diffs and "operating margin" not in diffs
    # a year where the Street has only the other basis: not compared, and said
    rows2 = [_row("eps", 3.3, "non_gaap", "A"), _row("eps", 2.9, "gaap", "C", "FY2027")]
    src2 = _src(inh, rows2)
    f2 = fin(src2)
    f2.fc["eps_diluted"] = [2.6, None]  # no GAAP EPS for FY27E: nothing to set the GAAP figure against
    f2.fc["eps_ng"] = [3.4, None]
    cmp = earnings_compare(src2, f2, "eps", 1)
    assert cmp.diff is None and cmp.note == ""  # nothing of ours to compare: no claim, no note
    f2.fc["eps_ng"] = [3.4, 3.8]
    cmp = earnings_compare(src2, f2, "eps", 1)
    assert cmp.diff is None and "only on a GAAP basis" in cmp.note
