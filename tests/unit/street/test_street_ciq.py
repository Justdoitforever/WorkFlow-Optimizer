"""Capital IQ consensus exports (synthetic sheets in the layouts the reader accepts)."""

from __future__ import annotations

import io
from datetime import date

import pytest
from openpyxl import Workbook

from app.components import street_chip
from erw.engine import consensus as cons
from erw.ingest import street_ciq as ciq
from erw.services import street

AS_OF = date(2026, 11, 20)
PERIODS = ["FY2026E", "FY2027E", "FY2028E"]

STACKED = [
    ["Adobe Inc. (NasdaqGS:ADBE) > Estimates > Consensus"],
    ["As of Nov-18-2026"],
    ["Currency: USD in Millions"],
    [None, "FY Nov-2026", "FY Nov-2027", "FY Nov-2028", "LTM", "Q1 FY2027"],
    ["Revenue"],
    ["  Mean", 26_600, 29_000, 31_500, 25_000, 7_000],
    ["  Median", 26_590, 28_950, 31_400],
    ["  High", 26_700, 29_800, 33_000],
    ["  Low", 26_500, 28_300, 30_000],
    ["  # of Estimates", 30, 31, 20],
    ["EBIT Margin %"],
    ["  Mean", 46.1, 46.5, 47.0],
    ["  Median", 46.0, 46.4, 47.1],
    ["Capital Expenditure"],
    ["  Mean", -260, -280, -300],
    ["EPS Normalized"],
    ["  Mean", 24.5, 27.4, 30.0],
    ["EPS (GAAP)"],
    ["  Mean", 18.0, 20.0, 22.0],
    ["Some other heading"],
    ["Target Price"],
    ["  Mean", 300.0],
    ["  Median", 290.0],
    ["  High", 450.0],
    ["  Low", 200.0],
    ["  # of Estimates", 33],
    ["Avg. Broker Recommendation"],
    ["  Mean", 2.4],
]


def _xlsx(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Consensus"
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_stacked_statistics_layout():
    grid, as_of = ciq.read_file(_xlsx(STACKED), "ADBE_consensus.xlsx")
    assert as_of == "2026-11-18"
    rev = grid[("revenue", 2026)]
    assert (rev["mean"], rev["median"], rev["high"], rev["low"], rev["n"]) == (
        26_600,
        26_590,
        26_700,
        26_500,
        30,
    )
    assert rev["cell"] == "Consensus!B6"
    assert ("revenue", 2025) not in grid  # LTM and quarter columns are skipped
    assert grid[("operating_margin", 2027)]["median"] == pytest.approx(0.464)  # percent points -> fraction
    assert (
        grid[("eps", 2026)]["mean"] == 24.5 and grid[("eps", 2026)]["basis"] == "non_gaap"
    )  # first basis kept
    assert grid[("price_target", 2026)]["median"] == 290.0


def test_rows_and_price_target_view():
    snap = ciq.parse(_xlsx(STACKED), "ADBE_consensus.xlsx")
    rev = next(r for r in snap["rows"] if r["metric"] == "revenue" and r["period"] == "FY2026")
    assert rev["value"] == 26_590 and rev["n_analysts"] == 30 and rev["source_kind"] == "aggregator"
    assert rev["broker"] == ciq.SOURCE and "Consensus!B" in rev["quote"]
    v = snap["views"][0]
    assert v["price_target"] == 290.0 and (v["low"], v["high"], v["n_analysts"]) == (200.0, 450.0, 33)
    assert v["rating"] == "Outperform (2.4 on 1-5)"  # CIQ scale: 1 Strong Buy ... 5 Sell
    assert snap["summary"]["periods"] == ["FY2026", "FY2027", "FY2028"]


def test_combined_labels_csv_in_billions():
    csv = (
        b"Consensus estimates\nUSD in Billions\n,FY2026E,FY2027E\n"
        b"Revenue - Mean,26.6,29.0\nRevenue - Median,26.5,28.9\nRevenue - # of Estimates,30,31\n"
        b"Gross Margin (%) - Median,89.1,89.3\nEffective Tax Rate - Mean,18.5%,18.6%\n"
    )
    grid, _ = ciq.read_file(csv, "ciq_2026-11-18.csv")
    assert grid[("revenue", 2026)]["median"] == pytest.approx(26_500)
    assert grid[("revenue", 2027)]["n"] == 31
    assert grid[("gross_margin", 2026)]["median"] == pytest.approx(0.891)
    assert grid[("tax_rate", 2027)]["mean"] == pytest.approx(0.186)


def test_metric_and_statistic_in_two_columns():
    rows = [
        [None, None, "FY2026", "FY2027"],
        ["Revenue", "Mean", 26_600, 29_000],
        [None, "Median", 26_590, 28_950],
    ]
    grid = ciq.read_grid(rows, "S")
    assert grid[("revenue", 2027)]["median"] == 28_950


def test_fiscal_year_headers():
    assert ciq.fiscal_year("FY Nov-27-2026") == 2026
    assert ciq.fiscal_year("FY2027E") == 2027
    assert ciq.fiscal_year("FY27") == 2027
    assert ciq.fiscal_year(date(2026, 11, 27)) == 2026
    assert ciq.fiscal_year("Q1 FY2027") is None
    assert ciq.fiscal_year("LTM") is None


def test_capital_iq_outranks_guidance_and_yahoo_and_backs_brokers():
    snap = ciq.parse(_xlsx(STACKED), "ADBE_consensus.xlsx")
    yahoo = {
        "broker": "Yahoo Finance (unofficial)",
        "source_kind": "aggregator",
        "metric": "revenue_growth",
        "period": "FY2027",
        "value": 0.2,
        "report_date": "2026-11-20",
    }
    guide = {
        "broker": "Company guidance",
        "source_kind": "guidance",
        "metric": "revenue_growth",
        "period": "FY2027",
        "value": 0.08,
        "report_date": "2026-09-10",
    }
    rows = [*snap["rows"], yahoo, guide]
    periods = ["FY2027E", "FY2028E"]
    c = cons.consensus("growth_y1", rows, periods, 4, AS_OF)  # growth derived from CIQ revenue levels
    assert c.kind == "aggregator" and c.provider and c.source_label == ciq.SOURCE
    assert c.median == pytest.approx(28_950 / 26_590 - 1)
    assert cons.headline(c).startswith("Street ") and "Company guidance 8.0%" in cons.why(c)
    m = cons.consensus("ebit_margin", rows, periods, 4, AS_OF)
    # the export's EPS is "Normalized" and its EBIT margin names no basis: not compared with a GAAP input
    assert m.median is None and [e.value for e in m.unknown] == [pytest.approx(0.464)]
    assert cons.headline(m) == "Street: basis?" and "Basis not stated" in cons.why(m)
    rows = [{**r, "basis": "non_gaap"} if r.get("metric") == "operating_margin" else r for r in rows]
    m = cons.consensus("ebit_margin", rows, periods, 4, AS_OF, basis="non_gaap")
    assert m.median == pytest.approx(0.464) and m.n == 1
    broker = {
        "broker": "UBS",
        "metric": "operating_margin",
        "period": "FY2027",
        "value": 0.47,
        "report_date": "2026-09-15",
        "basis": "non_gaap",
    }
    b = cons.consensus("ebit_margin", [*rows, broker], periods, 4, AS_OF, basis="non_gaap")
    assert b.kind == "consensus" and b.reference[0].broker == ciq.SOURCE
    assert "S&P Capital IQ consensus: 46.4%" in cons.why(b)
    assert any(s["kind"] == "aggregator" for s in cons.sources(b)) and len(b.evidence()) == 2


def test_store_round_trip_and_bad_file(tmp_path):
    street.clear_memo()
    snap = street.import_ciq("adbe", _xlsx(STACKED), "ADBE_consensus.xlsx", base=tmp_path)
    assert (tmp_path / "ciq_ADBE.json").is_file() and snap["ticker"] == "ADBE"
    data = street.load("ADBE", None, use_yahoo=False, street_base=tmp_path)
    assert any(r["broker"] == ciq.SOURCE for r in data.rows) and data.views
    assert "as of 2026-11-18" in street_chip.ciq_status(street.load_ciq("ADBE", tmp_path))
    with pytest.raises(ValueError):
        street.import_ciq("ADBE", b"just,some\ntext,here\n", "notes.csv", base=tmp_path)
    assert street.remove_ciq("ADBE", tmp_path) and street.load_ciq("ADBE", tmp_path) is None
    assert street_chip.ciq_status(None).startswith("No Capital IQ export")


def test_terminal_providers_rank_first_and_peer_rows_are_ignored():
    def agg(name, value, peer=None):
        r = {
            "broker": name,
            "source_kind": "aggregator",
            "metric": "gross_margin",
            "period": "FY2026",
            "value": value,
            "report_date": "2026-11-10",
        }
        return {**r, "peer": peer} if peer else r

    rows = [
        agg("Yahoo Finance (unofficial)", 0.80),
        agg("Bloomberg consensus", 0.89),
        agg("FactSet consensus", 0.5, "MSFT"),
    ]
    c = cons.consensus("gross_margin", rows, PERIODS, 4, AS_OF)
    assert c.provider and c.source_label == "Bloomberg consensus" and c.median == 0.89
    assert cons.agg_rank("FactSet consensus") == 0 and cons.agg_rank("Consensus (cited by UBS)") == 1
    views = [
        {"broker": "UBS", "price_target": 300, "report_date": "2026-09-01"},
        {"broker": "UBS", "price_target": 900, "report_date": "2026-10-01", "peer": "MSFT"},
    ]
    assert cons.targets(views, AS_OF).summary()["median"] == 300
