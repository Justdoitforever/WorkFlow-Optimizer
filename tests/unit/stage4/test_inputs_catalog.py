"""Stage 4 slider catalogue (erw.engine.inputs_catalog): relevance by detection for dissimilar companies,
add / remove round trip, persistence in the payload, and older payloads unchanged.

The company bases below are shaped like each company's reported statements (which lines exist), not
copies of their numbers: nothing in the catalogue knows a company or sector name."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.pages import stage4_forecast as page
from erw.agents.stage3_history import _fact_row
from erw.engine import discount as disc
from erw.engine import inputs_catalog as ic
from erw.engine.forecast import default_cases, recalc
from erw.engine.history import base_rates, base_year, history_table
from erw.ingest.xbrl import extract

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "companyfacts_nvda.json"
PERIODS = ["FY2026E", "FY2027E", "FY2028E"]


def _rate(*vals: float) -> dict:
    by = {f"FY{2022 + i}": v for i, v in enumerate(vals)}
    recent = list(vals)[-3:]
    return {
        "by_year": by,
        "last": vals[-1],
        "avg3": round(sum(recent) / len(recent), 4),
        "min": min(vals),
        "max": max(vals),
        "years": list(by)[-3:],
    }


def _payload(base: dict, rates: dict) -> dict:
    base = {
        "label": "FY2025A",
        "fy_end": "2025-12-31",
        "periods": list(PERIODS),
        "model": "linked-v1",
        **base,
    }
    return recalc(
        {"schedules": {"base": base, "base_rates": rates}, "assumptions": default_cases(base, rates)}
    )


def _segs(*labels: str, total: float) -> list[dict]:
    return [
        {"line_id": f"seg.x.axis.Rev.{i}", "label": lb, "value": total / len(labels)}
        for i, lb in enumerate(labels)
    ]


@pytest.fixture(scope="module")
def nvda() -> dict:
    facts = [_fact_row(f) for f in extract(json.loads(FIX.read_text(encoding="utf-8")))]
    t = history_table(facts)
    base, rates = base_year(t), base_rates(t)
    return recalc(
        {"schedules": {"base": base, "base_rates": rates}, "assumptions": default_cases(base, rates)}
    )


@pytest.fixture(scope="module")
def adbe() -> dict:
    """Software: gross profit, R&D and SG&A, receivables and payables, no inventory; buybacks, no
    dividends; acquired intangibles; three reported segments."""
    base = {
        "revenue": 21500.0,
        "gross_profit": 19000.0,
        "operating_income": 7700.0,
        "net_income": 5500.0,
        "rd": 3900.0,
        "sga": 7400.0,
        "sbc": 1800.0,
        "da": 850.0,
        "capex": 200.0,
        "cash": 7600.0,
        "securities": 300.0,
        "receivables": 2100.0,
        "payables": 360.0,
        "other_current_assets": 1100.0,
        "other_current_liabilities": 9000.0,
        "ppe": 1900.0,
        "goodwill": 12800.0,
        "intangibles": 780.0,
        "debt": 6200.0,
        "total_assets": 30000.0,
        "equity": 13000.0,
        "diluted_shares": 440.0,
        "eps_diluted": 12.5,
        "buybacks": 9500.0,
        "segments": _segs("Digital Media", "Digital Experience", "Publishing and Advertising", total=21500.0),
    }
    rates = {
        "revenue_growth": _rate(0.12, 0.10, 0.11),
        "gross_margin": _rate(0.88, 0.88, 0.89),
        "rd_pct": _rate(0.18, 0.18, 0.18),
        "sga_pct": _rate(0.35, 0.34, 0.34),
        "other_opex_pct": _rate(0.0, 0.0, 0.0),
        "sbc_pct": _rate(0.08, 0.08, 0.08),
        "tax_rate": _rate(0.19, 0.18, 0.18),
        "capex_pct": _rate(0.01, 0.01, 0.01),
        "dso": _rate(36, 35, 36),
        "dpo": _rate(60, 58, 55),
        "dividend_pct": _rate(0.0, 0.0, 0.0),
        "buyback_pct": _rate(1.2, 1.3, 1.7),
        "payout_pct": _rate(1.2, 1.3, 1.7),
    }
    return _payload(base, rates)


@pytest.fixture(scope="module")
def cost() -> dict:
    """Membership warehouse retailer: no gross profit tag (operating margin drives costs), inventory,
    dividends and buybacks; revenue reported as net sales plus membership fees."""
    base = {
        "revenue": 275000.0,
        "gross_profit": None,
        "operating_income": 9300.0,
        "net_income": 7400.0,
        "sga": 24000.0,
        "da": 2300.0,
        "capex": 4700.0,
        "cash": 13000.0,
        "receivables": 3200.0,
        "inventory": 18600.0,
        "payables": 19400.0,
        "other_current_assets": 1700.0,
        "other_current_liabilities": 17000.0,
        "ppe": 29000.0,
        "debt": 5800.0,
        "total_assets": 70000.0,
        "equity": 24000.0,
        "diluted_shares": 445.0,
        "eps_diluted": 16.6,
        "dividends": 8600.0,
        "buybacks": 700.0,
        "segments": [
            {"line_id": "seg.x.product.Rev.0", "label": "Net sales", "value": 270000.0},
            {"line_id": "seg.x.product.Rev.1", "label": "Membership fees", "value": 5000.0},
        ],
    }
    rates = {
        "revenue_growth": _rate(0.07, 0.05, 0.08),
        "ebit_margin": _rate(0.033, 0.034, 0.035),
        "tax_rate": _rate(0.25, 0.25, 0.25),
        "capex_pct": _rate(0.017, 0.017, 0.017),
        "dso": _rate(4, 4, 4),
        "dio": _rate(30, 30, 29),
        "dpo": _rate(31, 31, 31),
        "dividend_pct": _rate(0.25, 1.1, 0.25),
        "buyback_pct": _rate(0.10, 0.10, 0.10),
        "payout_pct": _rate(0.35, 1.2, 0.35),
    }
    return _payload(base, rates)


@pytest.fixture(scope="module")
def jpm() -> dict:
    """Bank: no gross profit or operating income, interest expense a large share of revenue (interest is
    in operations), no inventory or payables, dividends and buybacks, large debt."""
    base = {
        "revenue": 270000.0,
        "gross_profit": None,
        "operating_income": None,
        "pretax_income": 75000.0,
        "net_income": 58000.0,
        "interest_expense": 100000.0,
        "interest_in_operations": True,
        "cash": 470000.0,
        "receivables": 100000.0,
        "ppe": 32000.0,
        "goodwill": 52000.0,
        "intangibles": 2000.0,
        "debt": 400000.0,
        "total_assets": 4000000.0,
        "equity": 350000.0,
        "diluted_shares": 2850.0,
        "eps_diluted": 20.0,
        "dividends": 14000.0,
        "buybacks": 18000.0,
    }
    rates = {
        "revenue_growth": _rate(0.20, 0.12, 0.03),
        "pretax_margin": _rate(0.29, 0.28, 0.28),
        "tax_rate": _rate(0.22, 0.23, 0.22),
        "dividend_pct": _rate(0.25, 0.25, 0.24),
        "buyback_pct": _rate(0.20, 0.25, 0.31),
        "payout_pct": _rate(0.45, 0.50, 0.55),
    }
    return _payload(base, rates)


def _st(p: dict) -> dict:
    return ic.status(p)


# ------------------------------------------------------------------ relevance by detection
def test_software_company(adbe):
    st, shown = _st(adbe), ic.shown(adbe)
    assert {
        "gross_margin",
        "opex_pct",
        "rd_pct",
        "sga_pct",
        "other_opex_pct",
        "sbc_pct",
        "dso",
        "dpo",
    } <= set(shown)
    assert {"amort_rate", "dep_rate", "buyback_pct", "buyback_price", "debt_rate", "debt_repayment"} <= set(
        shown
    )
    assert st["dio"].state == "na" and "inventory" in st["dio"].reason  # no inventory for software
    assert st["ebit_margin"].state == "na"
    assert st["dividend_pct"].state == "optional"  # no dividends paid: behind Add slider
    assert len([k for k in shown if k.startswith("seg:")]) == 3  # one growth slider per segment


def test_retailer_without_gross_profit(cost):
    st, shown = _st(cost), ic.shown(cost)
    assert "ebit_margin" in shown and {"dso", "dio", "dpo", "dividend_pct", "buyback_pct"} <= set(shown)
    for k in ("gross_margin", "opex_pct", "rd_pct", "sga_pct"):
        assert st[k].state == "na" and "gross profit" in st[k].reason, k
    segs = [k for k in shown if k.startswith("seg:")]
    labels = [page._label(k, cost["schedules"]["base"]) for k in segs]
    assert any("Membership fees" in lb for lb in labels)  # membership fees get their own growth slider


def test_bank(jpm):
    st, shown = _st(jpm), ic.shown(jpm)
    assert "ebit_margin" in shown and "dividend_pct" in shown and "buyback_pct" in shown
    for k in ("debt_rate", "cash_yield"):
        assert st[k].state == "na" and "interest is in revenue" in st[k].reason
    for k in ("dio", "dpo", "gross_margin"):
        assert st[k].state == "na", k
    assert "dso" in shown  # receivables (loans) reported


def test_nvda_fixture(nvda):
    st, shown = _st(nvda), ic.shown(nvda)
    assert {"gross_margin", "opex_pct", "dio", "dividend_pct", "buyback_pct"} <= set(shown)
    assert st["ebit_margin"].state == "na"
    assert st["rd_pct"].state == "optional"  # operating expenses modelled in one line here


def test_every_model_driver_has_a_slider():
    from erw.engine import model3

    keys = set(disc.SPEC) | {"revenue_growth"}  # revenue growth = growth_y1 / growth_final
    assert set(model3.DRIVER_SPECS) <= keys
    assert disc.spec_of("seg:anything").unit == "%"


# ------------------------------------------------------------------ add / remove, persistence
def test_add_creates_rows_in_every_case_and_keeps_opex_total(nvda):
    before = disc.read(nvda, "base")["opex_pct"]
    out = recalc(ic.add(nvda, "rd_pct"))
    assert "rd_pct" in ic.shown(out) and out["schedules"]["inputs_shown"] == {
        "added": ["rd_pct"],
        "removed": [],
    }
    for case in ("base", "upside", "downside"):
        drivers = {a["driver"]: a for a in out["assumptions"] if a["case"] == case}
        assert {"rd_pct", "sga_pct", "other_opex_pct"} <= set(drivers)
        assert drivers["other_opex_pct"]["method"].startswith("Rest of total operating expenses")
    assert disc.read(out, "base")["opex_pct"] == pytest.approx(before)  # split keeps the total
    st = out["statements"]["base"]["income_statement"]
    assert st["rd"][1] is not None


def test_add_refuses_what_the_model_cannot_use(adbe):
    assert ic.add(adbe, "dio") is adbe


def test_add_optional_flat_driver(adbe):
    out = ic.add(adbe, "dividend_pct")
    assert "dividend_pct" in ic.shown(out)
    out = ic.remove(out, "dividend_pct")
    assert "dividend_pct" not in ic.shown(out)
    assert out["schedules"]["inputs_shown"] == {"added": [], "removed": []}  # back to the default


def test_remove_hides_but_keeps_values(adbe):
    out = ic.remove(adbe, "sbc_pct")
    assert "sbc_pct" not in ic.shown(out)
    assert out["schedules"]["inputs_shown"]["removed"] == ["sbc_pct"]
    assert any(a["driver"] == "sbc_pct" for a in out["assumptions"])
    assert ("sbc_pct", ic.status(out)["sbc_pct"]) in ic.hidden(out)
    back = ic.add(out, "sbc_pct")
    assert "sbc_pct" in ic.shown(back) and back["schedules"]["inputs_shown"]["removed"] == []


def test_choice_survives_recalc_and_json_round_trip(adbe):
    out = ic.remove(ic.add(adbe, "dividend_pct"), "amort_rate")
    again = recalc(json.loads(json.dumps(out)))
    assert ic.shown(again) == ic.shown(out)
    from erw.domain.models import StageId
    from erw.domain.stages import STAGES

    model = STAGES[StageId.FORECAST].payload_model.model_validate(again)
    assert model.model_dump(mode="json")["schedules"]["inputs_shown"] == out["schedules"]["inputs_shown"]


def test_old_payload_without_key_shows_relevant_set(adbe):
    assert "inputs_shown" not in adbe["schedules"]
    st = ic.status(adbe)
    assert ic.shown(adbe) == [k for k in ic.catalog(adbe) if st[k].state == "relevant"]


def test_legacy_base_keeps_todays_sliders():
    base = {
        "periods": PERIODS,
        "revenue": 100.0,
        "gross_profit": 50.0,
        "cash": 10.0,
        "debt": 5.0,
        "equity": 50.0,
    }
    p = recalc({"schedules": {"base": base, "base_rates": {}}, "assumptions": default_cases(base, {})})
    assert set(ic.shown(p)) == disc.available(p)


# ------------------------------------------------------------------ sliders: segments, trees, ranges
def test_segment_slider_fades_to_final_and_skips_tree_rows(adbe):
    seg = next(k for k in ic.shown(adbe) if k.startswith("seg:"))
    out = disc.write(adbe, "base", seg, 0.20)
    vals = list(
        next(a for a in out["assumptions"] if a["case"] == "base" and a["driver"] == seg)["values"].values()
    )
    assert vals[0] == 0.20 and vals[-1] == pytest.approx(0.03, abs=0.02)
    owned = [
        dict(a, method="Driver tree: units x price") if a["driver"] == seg else a for a in adbe["assumptions"]
    ]
    tree = {**adbe, "assumptions": owned}
    assert disc.write(tree, "base", seg, 0.5)["assumptions"] == owned  # the revenue build owns it
    grown = disc.write(tree, "base", "growth_y1", 0.3)
    row = next(a for a in grown["assumptions"] if a["case"] == "base" and a["driver"] == seg)
    assert row["values"] == next(a for a in owned if a["case"] == "base" and a["driver"] == seg)["values"]
    slot = page._page_key(tree, seg)
    props = page.slider_props(tree, "base")
    assert props["disabled"][page.KEYS.index(slot)] is True
    assert page.input_values(tree, "base")[2][page.KEYS.index(slot)] == page.TREE_HINT


def test_money_and_price_ranges_follow_the_company(adbe, jpm):
    lo, hi, _ = disc.bounds(adbe, "debt_repayment")
    assert lo == 0 and hi >= 6200 and hi < 20000
    assert disc.bounds(jpm, "debt_repayment")[1] >= 400000
    assert 100 <= disc.bounds(adbe, "buyback_price")[1] <= 2000  # ~30x EPS placeholder x 3


# ------------------------------------------------------------------ page helpers
def test_page_keys_follow_layout_order():
    order = [k for gid in disc.GROUPS for k in page.KEYS if page._spec(k).group == gid]
    assert order == page.KEYS  # ALL outputs come back in layout order


def test_page_shows_the_catalogue(adbe, jpm):
    styles = page.row_styles(jpm)
    assert styles[page.KEYS.index("debt_rate")] == {"display": "none"}
    assert styles[page.KEYS.index("ebit_margin")] == {}
    assert all(styles[page.KEYS.index(s)] == {"display": "none"} for s in page.SLOT_KEYS)  # no segments
    items = json.dumps([i.to_plotly_json() for i in page.add_menu(jpm)], default=str)
    assert "interest is in revenue" in items and "Dividends" not in items
    slot = page._page_key(adbe, next(k for k in ic.shown(adbe) if k.startswith("seg:")))
    assert page.slider_props(adbe, "base")["label"][page.KEYS.index(slot)].startswith("Growth: Digital Media")
    added = page.apply_shown(adbe, "dividend_pct", add=True)
    assert added and page.row_styles(added)[page.KEYS.index("dividend_pct")] == {}
    assert page.apply_shown(adbe, "seg_12", add=True) is None  # an empty slot


def test_composite_and_street_keys_still_work(adbe):
    out = disc.write(adbe, "base", "opex_pct", 0.60)
    r = disc.read(out, "base")
    assert r["opex_pct"] == pytest.approx(0.60)
    assert r["rd_pct"] + r["sga_pct"] + r["other_opex_pct"] == pytest.approx(0.60)
    assert {"opex_pct", "payout_pct", "gross_margin"} <= set(page.STREET_KEYS)


def test_margin_slider_locked_when_a_tree_sets_it(adbe):
    owned = [
        dict(a, method="Driver tree: mix margin") if a["driver"] == "gross_margin" else a
        for a in adbe["assumptions"]
    ]
    tree = {**adbe, "assumptions": owned}
    assert disc.write(tree, "base", "gross_margin", 0.5)["assumptions"] == owned
    assert page.slider_props(tree, "base")["disabled"][page.KEYS.index("gross_margin")] is True
    assert page.slider_props(adbe, "base")["disabled"][page.KEYS.index("gross_margin")] is False
