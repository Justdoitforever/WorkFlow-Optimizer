"""Yahoo fallback (offline, injected fetcher), the Street loader and the page helpers."""

from __future__ import annotations

import os
from datetime import date

from erw.engine import consensus as cons
from erw.ingest import street_yahoo as yh
from erw.services import street

RAW = {
    "ticker": "ADBE",
    "fetched_at": "2026-11-20T10:00:00+00:00",
    "next_fy_end": 1795824000,  # 2026-11-28
    "recommendation": "hold",
    "n_opinions": 33,
    "revenue": [
        {"period": "0q", "avg": 6.8e9, "low": 6.7e9, "high": 6.9e9, "numberOfAnalysts": 27, "growth": 0.10},
        {
            "period": "0y",
            "avg": 26.6e9,
            "low": 26.5e9,
            "high": 26.7e9,
            "numberOfAnalysts": 35,
            "yearAgoRevenue": 23.769e9,
            "growth": 0.119,
        },
        {
            "period": "+1y",
            "avg": 29.0e9,
            "low": 28.3e9,
            "high": 29.8e9,
            "numberOfAnalysts": 36,
            "yearAgoRevenue": 26.6e9,
            "growth": 0.0913,
        },
    ],
    "price_targets": {"current": 224.0, "high": 373.0, "low": 140.0, "mean": 266.9, "median": 260.0},
}


def test_yahoo_rows_map_fiscal_years_and_skip_quarters():
    rows, views = yh.to_rows(RAW)
    growth = {r["period"]: r for r in rows if r["metric"] == "revenue_growth"}
    assert set(growth) == {"FY2026", "FY2027"}
    assert growth["FY2026"]["n_analysts"] == 35 and growth["FY2026"]["source_kind"] == "aggregator"
    assert views[0]["price_target"] == 266.9 and views[0]["rating"] == "Hold"
    c = cons.consensus("growth_y1", rows, ["FY2026E", "FY2027E"], 4, date(2026, 11, 20))
    assert c.kind == "aggregator" and round(c.median, 3) == 0.119


def test_yahoo_cache_and_disable(tmp_path, monkeypatch):
    calls = []

    def fetch(t):
        calls.append(t)
        return RAW

    assert yh.load("ADBE", tmp_path, fetch=fetch)["ticker"] == "ADBE"
    assert yh.load("ADBE", tmp_path, fetch=fetch)["ticker"] == "ADBE"  # served from the day cache
    assert calls == ["ADBE"]
    # stale cache is still used when a refresh fails
    later = os.path.getmtime(tmp_path / "street" / "yahoo_ADBE.json") + yh.TTL_SECONDS + 1
    assert yh.load("ADBE", tmp_path, fetch=lambda t: None, now=later)["ticker"] == "ADBE"
    monkeypatch.setenv("ERW_STREET_YAHOO", "0")
    assert yh.load("ADBE", tmp_path, fetch=fetch) is None


def test_yahoo_failure_returns_nothing(tmp_path):
    def boom(t):
        raise RuntimeError("rate limited")

    assert yh.load("MSFT", tmp_path, fetch=boom) is None
    assert yh.to_rows(None) == ([], [])


def test_loader_prefers_uploaded_reports_and_adds_yahoo(tmp_path, monkeypatch):
    street.clear_memo()
    up = [{"broker": "UBS", "doc_id": "u1", "metric": "gross_margin", "period": "FY2026", "value": 0.89}]
    monkeypatch.setattr(street, "uploaded", lambda t, r: (up, [{"broker": "UBS", "doc_id": "u1"}]))
    d = street.load("adbe", "run1", cache_dir=tmp_path, yahoo_fetch=lambda t: RAW)
    assert d.rows[0]["broker"] == "UBS" and any(r.get("source_kind") == "aggregator" for r in d.rows)
    assert d.sources == ["1 uploaded report(s)", yh.SOURCE]
    street.clear_memo()
    assert street.load("", None).empty


def test_uploaded_tolerates_missing_extractor(monkeypatch):
    monkeypatch.setattr(street, "EXTRACTOR_MODULES", ("erw.no_such_module",))
    assert street.uploaded("ADBE", None) == ([], [])
