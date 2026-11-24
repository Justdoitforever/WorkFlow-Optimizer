"""Stage 5 multiples state their earnings basis and default to the Street's (gap 2)."""

from __future__ import annotations

import copy
from datetime import date

import pytest

from erw.engine import target as tg
from erw.engine.forecast import recalc
from tests.unit.export.test_model_sheets import _synthetic

VD = date(2027, 3, 1)


def with_layer(street: str = "non_gaap", status: str = "company") -> dict:
    payload = _synthetic({})
    periods = payload["schedules"]["base"]["periods"]
    payload["schedules"]["non_gaap"] = {
        "status": status,
        "use": status == "company",
        "street": {"basis": street, "label": street, "why": "UBS, JPM quote non-GAAP earnings."},
        "history": [],
        "tax_rate": {"value": 0.2},
        "lines": [
            {"line": "sbc", "label": "SBC", "section": "operating", "method": "model_sbc", "include": True},
            {
                "line": "amortization_intangibles",
                "label": "Amortization",
                "section": "operating",
                "method": "model_amortization",
                "include": True,
                "values": {p: 1.0 for p in periods},
            },
        ],
    }
    return recalc(payload)


def test_pe_defaults_to_the_street_basis_and_says_so() -> None:
    fc = with_layer()
    auto = tg.price_target(fc, {}, "pe", 20.0, "base", VD, 12, False)
    gaap = tg.price_target(fc, {"target": {"earnings_basis": "gaap"}}, "pe", 20.0, "base", VD, 12, False)
    assert auto["earnings_basis"] == "non_gaap" and "non-GAAP EPS" in auto["label"]
    assert "brokers' basis" in auto["earnings_basis_note"]
    assert gaap["earnings_basis"] == "gaap" and "GAAP EPS" in gaap["label"]
    assert auto["target"] > gaap["target"]  # adjusted EPS adds SBC and amortisation back
    layer = fc["statements"]["base"]["non_gaap"]
    assert auto["metric_ntm_at_target"] == pytest.approx(
        tg.ntm(layer["eps"], tg.series(fc, "base", VD)["ends"], date.fromisoformat(auto["target_date"])),
        rel=1e-6,
    )
    ev = tg.price_target(fc, {}, "ev_ebitda", 12.0, "base", VD, 12, False)
    ev_g = tg.price_target(
        fc, {"target": {"earnings_basis": "gaap"}}, "ev_ebitda", 12.0, "base", VD, 12, False
    )
    assert "adjusted EBITDA" in ev["label"] and ev["target"] > ev_g["target"]
    sales = tg.price_target(fc, {}, "ev_sales", 3.0, "base", VD, 12, False)
    assert sales["earnings_basis"] == "" and "GAAP" not in sales["label"]  # revenue has no basis


def test_gaap_only_company_and_missing_layer() -> None:
    cost = with_layer(street="gaap", status="none")
    pt = tg.price_target(cost, {}, "pe", 20.0, "base", VD, 12, False)
    assert pt["earnings_basis"] == "gaap" and "GAAP earnings only" in pt["earnings_basis_note"]
    fc = with_layer()
    no_layer = copy.deepcopy(fc)
    no_layer["statements"]["base"].pop("non_gaap")
    pt = tg.price_target(
        no_layer, {"target": {"earnings_basis": "non_gaap"}}, "pe", 20.0, "base", VD, 12, False
    )
    assert pt["earnings_basis"] == "gaap" and "no non-GAAP layer" in pt["earnings_basis_note"]
