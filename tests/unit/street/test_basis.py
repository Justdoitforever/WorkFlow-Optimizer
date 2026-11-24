"""Basis of Street figures: GAAP vs non-GAAP tagging, merging, units and like-for-like chips."""

from __future__ import annotations

from datetime import date

import pytest

from erw.engine import basis as bs
from erw.engine import consensus as cons

AS_OF = date(2026, 11, 1)
PERIODS = ["FY2026E", "FY2027E"]


def row(broker: str, metric: str, value: float, basis: str = "", doc: str = "", **kw: object) -> dict:
    return {
        "broker": broker,
        "source_kind": "broker",
        "doc_id": doc or broker,
        "report_date": "2026-09-15",
        "metric": metric,
        "period": "FY2026",
        "value": value,
        "unit": "pct" if "margin" in metric or metric == "roe" else "usd",
        "basis": basis,
        **kw,
    }


def test_detect_reads_labels() -> None:
    assert bs.detect("Non-GAAP EPS") == bs.NON_GAAP
    assert bs.detect("Adj. EPS") == bs.NON_GAAP
    assert bs.detect("EPS Normalized") == bs.NON_GAAP
    assert bs.detect("EPS (GAAP)") == bs.GAAP
    assert bs.detect("EPS") == bs.UNKNOWN


def test_unlabelled_repeat_merges_into_labelled_line_and_exact_duplicates_drop() -> None:
    rows = [
        row("UBS", "eps", 24.46, "non_gaap"),
        row("UBS", "eps", 24.46),  # the same figure printed again without a label
        row("UBS", "eps", 18.34, "gaap"),
        row("UBS", "fcf", 9800.0),
        row("UBS", "fcf", 9800.0),  # identical twice
    ]
    out = bs.clean(rows)
    eps = sorted((r["basis"], r["value"]) for r in out if r["metric"] == "eps")
    assert eps == [("gaap", 18.34), ("non_gaap", 24.46)]
    assert len([r for r in out if r["metric"] == "fcf"]) == 1
    assert bs.clean(out) == out  # idempotent


def test_percent_units_normalised() -> None:
    out = bs.clean([row("UBS", "roe", 80.6, unit=""), row("JPM", "roe", 0.833)])
    assert sorted(round(r["value"], 3) for r in out) == [0.806, 0.833]
    assert all(r["unit"] == "pct" for r in out)


def test_unlabelled_read_as_gaap_only_when_no_source_uses_non_gaap() -> None:
    # a retailer / bank: nobody labels anything adjusted -> unlabelled figures are reported (GAAP)
    gaap_co = bs.clean([row("UBS", "eps", 18.0), row("JPM", "operating_margin", 0.04)])
    assert {r["basis"] for r in gaap_co} == {"gaap"}
    assert all("read as reported" in r["basis_note"] for r in gaap_co)
    # a company the Street quotes on non-GAAP: an unlabelled EPS stays unknown, never guessed
    mixed = bs.clean([row("UBS", "eps", 24.46, "non_gaap"), row("WF", "eps", 24.1)])
    wf = next(r for r in mixed if r["broker"] == "WF")
    assert wf["basis"] == "" and "left out" in wf["basis_note"]


def test_gaap_chip_never_compares_with_non_gaap_street() -> None:
    rows = [
        row("UBS", "operating_margin", 0.45, "non_gaap"),
        row("JPM", "operating_margin", 0.452, "non_gaap"),
        row("WF", "operating_margin", 0.37, "gaap"),
        row("DB", "operating_margin", 0.44),  # basis not stated
    ]
    c = cons.consensus("ebit_margin", rows, PERIODS, 4, AS_OF)
    assert c.basis == "gaap" and c.values == [0.37]
    assert cons.headline(c) == "Street 37.0% GAAP"
    assert c.other_basis is not None and c.other_basis.median == pytest.approx(0.451)
    assert [e.broker for e in c.unknown] == ["DB"]
    why = cons.why(c)
    assert "non-GAAP figures" in why and "Basis not stated, so not used: DB 44.0%" in why
    # only non-GAAP figures: the GAAP chip says so instead of showing them
    only = cons.consensus("ebit_margin", rows[:2], PERIODS, 4, AS_OF)
    assert only.median is None and cons.headline(only) == "Street: non-GAAP only"
    assert "No GAAP figure" in cons.why(only)
    # the non-GAAP layer compares with the brokers' headline
    ng = cons.consensus("ebit_margin", rows, PERIODS, 4, AS_OF, basis="non_gaap")
    assert ng.median == pytest.approx(0.451) and ng.n == 2


def test_basis_free_lines_unchanged() -> None:
    rows = [
        {**row("UBS", "revenue", 26600.0), "unit": "usd_m"},
        {**row("UBS", "revenue", 29000.0), "unit": "usd_m", "period": "FY2027"},
        row("UBS", "eps", 24.46, "non_gaap"),
    ]
    c = cons.consensus("growth_final", rows, PERIODS, 4, AS_OF)
    assert c.basis == "" and c.median == pytest.approx(29000 / 26600 - 1)
    assert "GAAP" not in cons.headline(c)


def test_street_basis_detection() -> None:
    adbe = bs.clean(
        [
            row("UBS", "eps", 24.46, "non_gaap"),
            row("JPM", "eps", 24.4, "non_gaap"),
            row("DB", "eps", 18.3, "gaap"),
        ]
    )
    s = bs.street_basis(adbe)
    assert s["basis"] == "non_gaap" and "UBS" in s["why"] and "DB" in s["why"]
    cost = bs.clean([row("UBS", "eps", 18.0), row("JPM", "eps", 18.2)])
    s2 = bs.street_basis(cost, company_headline="gaap")
    assert s2["basis"] == "gaap" and "no non-GAAP reconciliation" in s2["why"]
    views = [{"broker": "WF", "valuation_method": "8x CY27E non-GAAP P/E"}]
    assert bs.street_basis([], views)["basis"] == "non_gaap"
    assert bs.street_basis([], [], company_headline="non_gaap")["basis"] == "non_gaap"
    assert bs.street_basis([], [])["basis"] == "gaap"
