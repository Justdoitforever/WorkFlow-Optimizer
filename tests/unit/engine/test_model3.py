"""Linked three-statement model (erw.engine.model3): linkages, checks, schedules, revolver, iteration."""

from __future__ import annotations

import json

import pytest

from erw.engine import model3
from erw.engine.forecast import default_cases, recalc, required_drivers, with_years
from erw.engine.history import base_rates, base_year, history_table

PERIODS = ["FY2027E", "FY2028E", "FY2029E"]


def _base(**over):
    b = {
        "label": "FY2026A",
        "fy_end": "2026-12-31",
        "periods": list(PERIODS),
        "model": "linked-v1",
        "revenue": 1000.0,
        "gross_profit": 600.0,
        "operating_income": 200.0,
        "net_income": 150.0,
        "rd": 200.0,
        "sga": 180.0,
        "da": 50.0,
        "capex": 60.0,
        "cash": 300.0,
        "securities": 100.0,
        "receivables": 120.0,
        "inventory": 80.0,
        "other_current_assets": 20.0,
        "ppe": 400.0,
        "goodwill": 150.0,
        "intangibles": 50.0,
        "payables": 70.0,
        "other_current_liabilities": 60.0,
        "debt": 250.0,
        "total_assets": 1300.0,
        "equity": 800.0,
        "diluted_shares": 100.0,
        "eps_diluted": 1.5,
    }
    b.update(over)
    return b


def _drivers(base, **over):
    d = {
        "revenue_growth": 0.10,
        "gross_margin": 0.60,
        "rd_pct": 0.20,
        "sga_pct": 0.18,
        "other_opex_pct": 0.02,
        "sbc_pct": 0.03,
        "tax_rate": 0.20,
        "capex_pct": 0.06,
        "dep_rate": 0.10,
        "amort_rate": 0.20,
        "dso": 45.0,
        "dio": 75.0,
        "dpo": 60.0,
        "other_ca_pct": 0.02,
        "other_cl_pct": 0.06,
        "debt_rate": 0.05,
        "cash_yield": 0.03,
        "debt_issuance": 0.0,
        "debt_repayment": 50.0,
        "dividend_pct": 0.2,
        "buyback_pct": 0.3,
        "buyback_price": 30.0,
        "dilution_pct": 0.01,
    }
    d.update(over)
    return {k: {p: v for p in base["periods"]} for k, v in d.items()}


def test_opening_balance_sheet_balances_with_plugs():
    b = model3.opening(_base())
    assets = sum(b[k] for k in model3.BS_ASSETS)
    claims = sum(b[k] for k in (*model3.BS_LIABS, *model3.BS_EQUITY))
    assert assets == pytest.approx(1300.0) and claims == pytest.approx(1300.0)
    assert b["other_noncurrent_assets"] == pytest.approx(1300 - 300 - 100 - 120 - 80 - 20 - 400 - 150 - 50)


def test_linkages_one_year_by_hand():
    base = _base()
    st = model3.project(base, _drivers(base))
    inc, bs, cf, sch = st["income_statement"], st["balance_sheet"], st["cash_flow"], st["schedules"]
    rev = 1100.0
    assert inc["revenue"][1] == rev
    assert inc["gross_profit"][1] == pytest.approx(660.0)
    assert inc["operating_income"][1] == pytest.approx(660 - 0.4 * rev)
    # interest on opening balances: (300 + 100) x 3% - 250 x 5%
    assert inc["net_interest"][1] == pytest.approx(12.0 - 12.5)
    # PP&E roll-forward: 400 + 66 - 40
    assert sch["ppe"]["closing"][1] == pytest.approx(426.0)
    assert inc["da"][1] == pytest.approx(40.0 + 10.0)
    assert bs["receivables"][1] == pytest.approx(rev * 45 / 365, abs=0.01)
    assert bs["inventory"][1] == pytest.approx(440 * 75 / 365, abs=0.01)
    # debt schedule and retained earnings
    assert bs["debt"][1] == pytest.approx(200.0)
    ni = inc["net_income"][1]
    assert bs["retained_earnings"][1] == pytest.approx(bs["retained_earnings"][0] + ni * 0.5, abs=0.02)
    assert bs["paid_in_capital"][1] == pytest.approx(33.0)  # SBC credited to paid-in capital
    # cash ties and every check passes every year
    assert bs["cash"][0] + cf["net_change_cash"][1] == pytest.approx(bs["cash"][1], abs=0.02)
    assert all(all(v) for v in st["checks"].values()), st["checks"]
    # shares: 100 + 1 issued - buybacks / price
    bb = ni * 0.3
    assert sch["shares"]["closing"][1] == pytest.approx(100 + 1 - bb / 30, abs=0.01)
    # unlevered FCF = EBIT(1-t) + D&A - capex - increase in NWC
    nwc0 = 120 + 80 + 20 - 70 - 60
    nwc1 = (
        bs["receivables"][1]
        + bs["inventory"][1]
        + bs["other_current_assets"][1]
        - bs["payables"][1]
        - bs["other_current_liabilities"][1]
    )
    ufcf = inc["operating_income"][1] * 0.8 + 50.0 - 66.0 - (nwc1 - nwc0)
    assert st["unlevered_fcf"][1] == pytest.approx(ufcf, abs=0.05)
    assert st["valuation"]["net_debt"] == pytest.approx(250 - 400)


def test_revolver_keeps_minimum_cash():
    base = _base(cash=50.0)
    d = _drivers(base, buyback_pct=3.0)  # buy back 3x net income: cash would go negative
    no_rev = model3.project(base, d)
    assert not all(no_rev["checks"]["cash_never_negative"])
    st = model3.project(base, d, {"min_cash": 100.0})
    assert st["balance_sheet"]["cash"][1:] == pytest.approx([100.0] * 3, abs=0.01)
    assert st["balance_sheet"]["revolver"][-1] > 0
    assert all(all(v) for v in st["checks"].values())


def test_average_interest_iterates_to_a_fixed_point():
    base = _base()
    d = _drivers(base)
    st = model3.project(base, d, {"interest_basis": "average"})
    bs, inc = st["balance_sheet"], st["income_statement"]
    assert st["schedules"]["iterations"] > 1
    avg_cash = (bs["cash"][0] + bs["cash"][1] + 200.0) / 2  # securities 100 at both ends
    assert inc["interest_income"][1] == pytest.approx(avg_cash * 0.03, abs=0.01)
    assert inc["interest_expense"][1] == pytest.approx((250 + 200) / 2 * 0.05, abs=0.01)
    assert all(all(v) for v in st["checks"].values())


def test_segments_drive_revenue():
    segs = [
        {"line_id": "co.segments.product.revenue.a", "label": "Data Center", "value": 800.0},
        {"line_id": "co.segments.product.revenue.b", "label": "Gaming", "value": 190.0},
    ]
    base = _base(segments=segs)
    assert required_drivers(base)[:2] == [f"seg:{s['line_id']}" for s in segs]
    d = _drivers(base)
    d["seg:co.segments.product.revenue.a"] = {p: 0.20 for p in PERIODS}
    d["seg:co.segments.product.revenue.b"] = {p: 0.0 for p in PERIODS}
    st = model3.project(base, d)
    # 960 + 190 + other 10 grown with the segments (1150 / 990)
    assert st["income_statement"]["revenue"][1] == pytest.approx(960 + 190 + 10 * 1150 / 990, abs=0.01)
    assert st["segments"]["active"] and st["segments"]["lines"][0]["values"][1] == 960.0
    assert model3.spec("seg:co.segments.product.revenue.a", base).label == "Growth: Data Center"


def test_legacy_base_and_drivers_still_project():
    legacy = {
        "label": "FY2026A",
        "periods": PERIODS,
        "revenue": 1000.0,
        "gross_profit": 600.0,
        "cash": 100.0,
        "debt": 50.0,
        "equity": 400.0,
        "nwc": 100.0,
        "other_net_assets": 250.0,
    }
    drivers = {
        k: {p: v for p in PERIODS}
        for k, v in {
            "revenue_growth": 0.1,
            "gross_margin": 0.6,
            "opex_pct": 0.3,
            "tax_rate": 0.2,
            "da_pct": 0.03,
            "capex_pct": 0.04,
            "nwc_pct": 0.1,
            "payout_pct": 0.5,
            "debt_rate": 0.05,
            "cash_yield": 0.03,
        }.items()
    }
    out = recalc(
        {
            "schedules": {"base": legacy},
            "assumptions": [{"driver": k, "case": "base", "values": v} for k, v in drivers.items()],
        }
    )
    assert all(out["model_checks"].values()), out["model_checks"]
    bs = out["statements"]["base"]["balance_sheet"]
    assert bs["other_current_assets"][1] == pytest.approx(110.0)
    assert bs["ppe"][1] == pytest.approx(250 + 44 - 33)


def test_years_are_configurable(facts_payload):
    out = recalc(with_years(facts_payload, 7))
    st = out["statements"]["base"]
    assert len(st["periods"]) == 8 and st["periods"][-1] == "FY2033E"
    assert out["schedules"]["settings"]["years"] == 7
    assert all(out["model_checks"].values())
    short = recalc(with_years(facts_payload, 3))
    assert len(short["statements"]["base"]["periods"]) == 4


@pytest.fixture(scope="module")
def facts_payload():
    import json
    from pathlib import Path

    from erw.agents.stage3_history import _fact_row
    from erw.ingest.xbrl import extract

    fix = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "companyfacts_nvda.json"
    facts = [_fact_row(f) for f in extract(json.loads(fix.read_text(encoding="utf-8")))]
    t = history_table(facts)
    base, rates = base_year(t), base_rates(t)
    return {"schedules": {"base": base, "base_rates": rates}, "assumptions": default_cases(base, rates)}


def test_hand_entered_facts_are_read():
    facts = [
        {"line_item": "Revenue", "period": "FY25", "value": 100.0, "unit": "USD", "scale": 1_000_000},
        {"line_item": "Revenue", "period": "FY26", "value": 150.0, "unit": "USD", "scale": 1_000_000},
        {"line_item": "Gross profit", "period": "FY26", "value": 90.0, "unit": "USD", "scale": 1_000_000},
        {"line_item": "Total debt", "period": "FY26 end (2026-01-25)", "value": 10.0, "scale": 1_000_000},
        {
            "line_item": "Shareholders' equity",
            "period": "FY26 end (2026-01-25)",
            "value": 80.0,
            "scale": 1_000_000,
        },
        {
            "line_item": "Cash and cash equivalents",
            "period": "FY26 end (2026-01-25)",
            "value": 20.0,
            "scale": 1_000_000,
        },
    ]
    t = history_table(facts)
    assert t.fy_ends == ["2025-01-25", "2026-01-25"]
    base = base_year(t)
    assert base and base["label"] == "FY2026A" and base["debt"] == 10.0 and base["cash"] == 20.0
    assert base_rates(t)["revenue_growth"]["last"] == pytest.approx(0.5)


def test_methods_are_shown(facts_payload):
    methods = {a["driver"]: a["method"] for a in facts_payload["assumptions"] if a["case"] == "base"}
    # the margin starts at the latest level and moves to the three-year average (forecast.margin_path)
    assert methods["gross_margin"].startswith("Last year (FY2026), moving to the normal level")
    assert "3-yr average" in methods["gross_margin"]
    assert "fading" in methods["revenue_growth"]
    assert methods["debt_issuance"] == "Default: none"


def test_page_tabs_checks_and_settings(facts_payload):
    from dash import html

    from app.pages import stage4_forecast as page

    payload = recalc(facts_payload)
    panes, checks, _ = page.render(payload, "base")
    assert len(panes) == len(page.TABS) and all(p is not None for p in panes)
    text = str(panes[1].to_plotly_json())
    assert "Total liabilities and equity" in text and "Retained earnings" in text
    assert "Unlevered free cash flow" in str(panes[3].to_plotly_json())
    assert len(checks) == len(payload["model_checks"]) and "erw-pill-ok" in str(checks[1].to_plotly_json())
    # a failed year shows red and the strip says approval is blocked
    bad = json.loads(json.dumps(payload))
    bad["model_checks"]["cash_ties"] = False
    bad["statements"]["base"]["checks"]["cash_ties"][2] = False
    strip = page.check_strip(bad, "base")
    assert "erw-fc-year-bad" in str([c.to_plotly_json() for c in strip if isinstance(c, html.Div)])
    # settings: years, revolver, interest basis
    out = recalc(page.apply_settings(payload, 6, 5000, "average"))
    assert len(out["statements"]["base"]["periods"]) == 7
    assert out["schedules"]["settings"] == {
        **out["schedules"]["settings"],
        "min_cash": 5000.0,
        "interest_basis": "average",
    }
    assert all(out["model_checks"].values())
    # grid shows days in days and money in $M, and edits round-trip
    rows, _ = page.grid_rows(payload, "base")
    dso = next(r for r in rows if r["driver"] == "dso")
    assert dso["unit"] == "days" and dso["FY2027E"] > 30
    dso["FY2027E"] = 90.0
    changed = recalc(page.apply_grid(payload, "base", rows))
    a = next(x for x in changed["assumptions"] if x["case"] == "base" and x["driver"] == "dso")
    assert a["values"]["FY2027E"] == 90.0


def _seg_fact(line_id, value, period, parent="", label=None):
    return {
        "line_item": line_id,
        "period": period,
        "value": value,
        "unit": "USD",
        "scale": 1_000_000,
        "statement": "segments",
        "parent": parent,
        "line_label": label or line_id.rsplit(".", 1)[-1].title(),
    }


def test_imported_segment_lines_drive_revenue():
    """Bloomberg-imported breakdowns (user.segments.revenue.*) are used when the filing has none; parts
    under another line are not drivers; non-GAAP lines are ignored."""
    p0, p1 = "FY 2024-01-01..2024-12-31", "FY 2025-01-01..2025-12-31"
    facts = [
        {"line_item": "revenue", "period": p0, "value": 90.0, "unit": "USD", "scale": 1_000_000},
        {"line_item": "revenue", "period": p1, "value": 100.0, "unit": "USD", "scale": 1_000_000},
        {"line_item": "equity", "period": "at 2025-12-31", "value": 50.0, "unit": "USD", "scale": 1_000_000},
        _seg_fact("user.segments.revenue.subscription", 70.0, p0, "user.segments.h.revenue"),
        _seg_fact("user.segments.revenue.subscription", 80.0, p1, "user.segments.h.revenue"),
        _seg_fact("user.segments.revenue.services", 20.0, p1, "user.segments.h.revenue"),
        _seg_fact("user.segments.revenue.cloud", 60.0, p1, "user.segments.revenue.subscription"),
        _seg_fact("user.segments.adjusted_ebit", 40.0, p1, "user.segments.h.adjusted_results"),
    ]
    base = base_year(history_table(facts))
    assert base is not None
    assert [s["line_id"] for s in base["segments"]] == [
        "user.segments.revenue.subscription",
        "user.segments.revenue.services",
    ]
    assert base["segment_growth"]["user.segments.revenue.subscription"] == pytest.approx(
        80 / 70 - 1, abs=1e-4
    )


def test_detection_for_dissimilar_companies():
    """Retailer tagging only cost of sales: gross profit derived. Bank: no operating income, interest in
    operations, pre-tax margin drives profit, missing lines left at zero rather than invented."""
    p0, p1 = "FY 2024-01-01..2024-12-31", "FY 2025-01-01..2025-12-31"

    def f(item, period, v):
        return {"line_item": item, "period": period, "value": v, "unit": "USD", "scale": 1_000_000}

    retail = [f("revenue", p0, 100.0), f("revenue", p1, 110.0), f("cogs", p0, 88.0), f("cogs", p1, 97.0)]
    retail += [f("operating_income", p1, 4.0), f("equity", "at 2025-12-31", 30.0)]
    t = history_table(retail)
    assert t.flow("gross_profit", "2025-12-31") == pytest.approx(13.0)
    assert "gross_margin" in required_drivers(base_year(t))

    bank = [f("revenue", p0, 170.0), f("revenue", p1, 180.0), f("pretax_income", p0, 60.0)]
    bank += [
        f("pretax_income", p1, 72.0),
        f("interest_expense", p1, 95.0),
        f("equity", "at 2025-12-31", 350.0),
    ]
    t = history_table(bank)
    base, rates = base_year(t), base_rates(t)
    assert base["interest_in_operations"] is True
    cases = {a["driver"]: a for a in default_cases(base, rates) if a["case"] == "base"}
    assert cases["ebit_margin"]["values"]["FY2026E"] == pytest.approx((60 / 170 + 72 / 180) / 2, abs=1e-4)
    assert cases["debt_rate"]["values"]["FY2026E"] == 0.0 and cases["cash_yield"]["values"]["FY2026E"] == 0.0
    assert cases["nwc_pct"]["values"]["FY2026E"] == 0.0 and cases["capex_pct"]["method"].startswith(
        "Not reported"
    )
    out = recalc({"schedules": {"base": base, "base_rates": rates}, "assumptions": list(cases.values())})
    assert out["statements"]["base"]["income_statement"]["pretax_income"][1] == pytest.approx(
        180
        * cases["ebit_margin"]["values"]["FY2026E"]
        * 1.03**0
        * (1 + cases["revenue_growth"]["values"]["FY2026E"]),
        rel=1e-3,
    )


def test_grid_leaves_tree_owned_rows_alone(facts_payload):
    """Rows compiled from a driver tree are greyed and labelled in the grid, and grid edits to them are
    ignored (they would be overwritten on recalc); the revenue build is where they change."""
    from app.pages import stage4_forecast as page

    payload = json.loads(json.dumps(facts_payload))
    for a in payload["assumptions"]:
        if a["case"] == "base" and a["driver"] == "revenue_growth":
            a["method"] = "Driver tree: units x price"
    rows, _ = page.grid_rows(payload, "base")
    g = next(r for r in rows if r["driver"] == "revenue_growth")
    assert g["tree"] == "yes" and "revenue build" in g["label"]
    g["FY2027E"] = 99.0
    out = page.apply_grid(payload, "base", rows)
    a = next(x for x in out["assumptions"] if x["case"] == "base" and x["driver"] == "revenue_growth")
    assert a["values"]["FY2027E"] != 0.99
