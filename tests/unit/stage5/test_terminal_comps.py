"""Terminal-export template and import, peer comps, multiple bands and market blocks on the page."""

from __future__ import annotations

import io
from datetime import date

import openpyxl
import pytest

from erw.engine import comps as cp
from erw.engine import methods as mt
from erw.engine import valuation as v
from erw.ingest import terminal_export as te
from erw.services import street
from tests.unit.stage5.test_valuation_engine import INPUTS, forecast


def filled(ticker="NVDA", source="Bloomberg", as_of="2026-11-20", fy=True) -> bytes:
    wb = openpyxl.load_workbook(io.BytesIO(te.make_template()))
    ws = wb["Company"]
    values = {
        "ticker": ticker,
        "source": source,
        "as_of": as_of,
        "price": 125.5,
        "beta_adjusted": 1.55,
        "bond_yield": 5.1,
        "rating_sp": "AA-",
        "target_price_mean": 160,
        "target_price_high": 220,
        "target_price_low": 100,
        "market_cap": 3_000_000,
    }
    for row in ws.iter_rows(min_row=2):
        if row[0].value in values:
            row[1].value = values[row[0].value]
    ws = wb["Consensus"]
    data = {
        "revenue": (300000, 260000, 320000, 360000),
        "eps": (5.2, 4.6, 5.6, 6.3),
        "ebitda": (200000, 1, 1, 1),
    }
    for row in ws.iter_rows(min_row=2):
        if row[0].value == "Fiscal year" and fy:
            row[2].value, row[3].value, row[4].value = 2027, 2028, 2029
        if row[0].value in data:
            for c, x in zip(row[1:5], data[row[0].value], strict=True):
                c.value = x
    ws = wb["Peers"]
    ws.append(
        [
            "AMD",
            "Advanced Micro",
            150,
            240000,
            238000,
            40000,
            10000,
            None,
            5.0,
            None,
            38000,
            45000,
            4.0,
            5.0,
            None,
            None,
            12,
            -3000,
        ]
    )
    ws.append(
        [
            "AVGO",
            "Broadcom",
            330,
            1500000,
            1560000,
            70000,
            45000,
            None,
            11.0,
            None,
            65000,
            75000,
            10.0,
            12.0,
            None,
            None,
            30,
            60000,
        ]
    )
    ws.append(
        [
            "INTC",
            "Intel",
            30,
            130000,
            160000,
            54000,
            15000,
            None,
            1.0,
            None,
            53000,
            55000,
            0.8,
            1.2,
            None,
            None,
            2,
            30000,
        ]
    )
    ws = wb["MultipleHistory"]
    for i in range(20):
        ws.append([date(2025, 1, 1 + i).isoformat(), ticker, 25 + i % 5, 20 + i % 3])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_template_has_the_sheets_and_vendor_fields():
    wb = openpyxl.load_workbook(io.BytesIO(te.make_template()))
    assert wb.sheetnames == ["README", "Company", "Consensus", "Peers", "MultipleHistory"]
    assert any("BEST_EPS" in str(c.value) for row in wb["Consensus"].iter_rows() for c in row)
    assert any("IQ_EPS_EST" in str(c.value) for row in wb["Consensus"].iter_rows() for c in row)


def test_parse_filled_template():
    got = te.parse(filled(), "nvda_bbg.xlsx", "NVDA")
    assert not got["errors"], got["errors"]
    assert got["source"] == "Bloomberg" and got["as_of"] == "2026-11-20"
    assert got["consensus"]["eps"]["NTM"] == 5.2 and got["fiscal_years"]["FY1"] == "FY2027"
    assert {p["ticker"] for p in got["peers"]} == {"AMD", "AVGO", "INTC"}
    amd = next(p for p in got["peers"] if p["ticker"] == "AMD")
    assert amd["pe_ntm"] == pytest.approx(30.0) and amd["eps_growth"] == pytest.approx(0.25)
    assert len(got["history"]["NVDA"]["pe"]["values"]) == 20
    eps_rows = [r for r in got["rows"] if r["metric"] == "eps" and not r.get("peer")]
    assert {r["period"] for r in eps_rows} == {"NTM", "FY2027", "FY2028", "FY2029"}
    assert all(r["broker"] == "Bloomberg consensus" and r["report_date"] == "2026-11-20" for r in eps_rows)
    assert got["views"][0]["price_target"] == 160
    assert any(r["metric"] == "cost_of_debt" and r["value"] == pytest.approx(0.051) for r in got["rows"])


def test_validation_refuses_wrong_ticker_and_future_date():
    assert any("NVDA" in e for e in te.parse(filled("AMD"), "x.xlsx", "NVDA")["errors"])
    assert any("future" in e for e in te.parse(filled(as_of="2099-01-01"), "x.xlsx", "NVDA")["errors"])
    no_fy = te.parse(filled(fy=False), "x.xlsx", "NVDA")
    assert any("Fiscal year" in w for w in no_fy["warnings"])
    assert te.parse(b"not excel", "x.xlsx", "NVDA")["errors"]


def test_import_stores_and_feeds_street(tmp_path):
    snap = street.import_terminal("NVDA", filled(), "nvda_bbg.xlsx", base=tmp_path)
    assert (tmp_path / "terminal_NVDA.json").is_file() and snap["ticker"] == "NVDA"
    assert street.load_terminal("NVDA", base=tmp_path)["source"] == "Bloomberg"
    with pytest.raises(ValueError):
        street.import_terminal("NVDA", filled("AMD"), "x.xlsx", base=tmp_path)
    data = street.load("NVDA", use_yahoo=False, street_base=tmp_path)
    assert not any(r.get("peer") for r in data.rows)
    assert any(r.get("peer") == "AMD" for r in data.peer_rows)
    eps = next(r for r in data.rows if r["metric"] == "eps")
    assert eps["unit"] == "usd" and data.views[0]["n_analysts"] is None
    assert any("Bloomberg export" in s for s in data.sources)


def test_comps_build_stats_fit_and_bands():
    term = te.parse(filled(), "x.xlsx", "NVDA")
    fc = forecast()
    sec = [{"ticker": "AMD", "roe": 0.07, "ebitda_margin": 0.1, "source": "SEC 10-K"}]
    c = cp.build(term, sec, fc, "NVDA", ["AMD", "AVGO"])
    rows = {r["ticker"]: r for r in c["rows"]}
    assert rows["AMD"]["roe"] == 0.12  # terminal value wins over the SEC trailing one
    assert rows["INTC"]["in_stage2"] is False
    assert c["stats"]["pe"]["n"] == 3 and c["stats"]["pe"]["median"] == pytest.approx(30.0)
    fit = c["fits"]["pe"]
    assert fit["n"] == 3 and fit["x"] == "eps_growth" and "implied" in fit
    b = cp.bands(term, "NVDA")
    assert set(b) == {"pe", "ev_ebitda"} and b["pe"]["mean"] == pytest.approx(27.0)


def test_comps_keep_competitor_only_peers_out_of_the_median():
    term = te.parse(filled(), "x.xlsx", "NVDA")
    fc = forecast()
    extra = [
        {"ticker": t, "pe_ntm": pe, "eps_growth": g}
        for t, pe, g in (("QCOM", 18.0, 0.1), ("TXN", 22.0, 0.05))
    ]
    s2 = [
        {"ticker": "AMD", "relation": "valuation_comp"},
        {"ticker": "AVGO", "relation": "both"},
        {"ticker": "INTC", "relation": "competitor"},
        {"ticker": "QCOM", "relation": ""},  # older peers have no relation: a valuation comp
    ]
    c = cp.build(term, extra, fc, "NVDA", s2)
    rows = {r["ticker"]: r for r in c["rows"]}
    assert rows["INTC"]["in_stats"] is False and "competitor" in rows["INTC"]["excluded_reason"]
    assert rows["TXN"]["in_stats"] is True and rows["TXN"]["in_stage2"] is False  # flagged, still counted
    assert c["stats"]["pe"]["n"] == 4  # AMD, AVGO, QCOM, TXN
    assert "INTC" not in {p["ticker"] for p in c["fits"]["pe"]["points"]}
    # too few valuation comps: competitors count too, so the median is not built from one or two names
    few = cp.build(
        term,
        None,
        fc,
        "NVDA",
        [{"ticker": "AMD", "relation": "valuation_comp"}, {"ticker": "INTC", "relation": "competitor"}],
    )
    assert {r["ticker"] for r in few["rows"] if r["in_stats"]} == {"AMD", "AVGO", "INTC"}
    from app.pages import stage5_valuation as page

    view = str(page.comps_view({"comps": c}))
    assert "competitor, not a valuation comp" in view and "Left out of the median" in view


def test_market_blocks_and_page_render():
    from app.pages import stage5_valuation as page

    fc = forecast()
    term = te.parse(filled(), "x.xlsx", "NVDA")
    inherited = {
        "forecast": fc,
        "brief": {"company": {"ticker": "NVDA"}},
        "business": {"peers": [{"ticker": "AMD"}, {"ticker": "AVGO"}]},
    }
    views = [
        {"broker": "GS", "price_target": 200.0},
        {"broker": "MS", "price_target": 150.0},
        {"broker": "Bloomberg consensus", "source_kind": "aggregator", "price_target": 160.0},
    ]
    m = page.market_blocks(inherited, [], term, views, {"low": 90.0, "high": 190.0, "last": 125.0})
    kinds = [r["kind"] for r in m["football_extra"]]
    assert kinds == ["broker", "consensus", "52w"]
    choice = mt.choose(mt.Facts(sic="3674", net_income=110.0, revenue=1000.0)).as_dict()
    payload = {**v.compute(fc, {**INPUTS, "method": choice, "target": {"multiple": 25.0}}), **m}
    view = str(page.results(payload))
    assert "Peer comps" in view and "Multiple history" in view
    assert page.target_evidence(payload) is not None
    labels = [r["label"] for r in page.football_rows(payload)]
    assert any("Broker price targets" in lbl for lbl in labels) and "52-week range" in labels
    assert any(lbl.startswith("Price target") for lbl in labels)
    assert "Bloomberg export" in page.terminal_status(term)
