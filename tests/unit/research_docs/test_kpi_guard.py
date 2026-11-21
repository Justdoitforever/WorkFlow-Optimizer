"""Guard: standard rows that brokers print for every company must never become a company KPI.

Brokers' "key financials" tables repeat the same financial-statement and per-share rows for any company
they cover (book value per share, FCF yield, net debt...). If one of these were read as a KPI, Stage 3
would propose it for every company. When a new false KPI shows up on some company's reports, add its
label here (made-up wording is fine) and fix ``erw.ingest.kpi_vocab`` until this passes.
"""

from __future__ import annotations

import pytest

from erw.ingest import kpi_vocab as kv

STANDARD_ROWS = [
    "Book value per share", "BVPS", "Tangible book value per share", "Dividend per share", "DPS",
    "Cash per share", "NAV per share", "CFPS", "Per share data", "Shares outstanding",
    "Diluted shares", "FCF yield", "Dividend yield", "Earnings yield", "Payout ratio", "Net debt",
    "Net cash", "Net debt/EBITDA", "Gearing", "Current ratio", "Total assets", "Total equity",
    "Shareholders' equity", "Accounts receivable", "Accounts payable", "Inventories",
    "Working capital", "Long term debt", "Total liabilities", "Capex", "Capex/sales",
    "Capital expenditure", "Operating cash flow", "Free cash flow", "Cash flow from operations",
    "D&A", "Depreciation", "Amortisation", "SG&A", "R&D", "Interest expense", "Pre-tax profit",
    "Income tax", "Effective tax rate", "Minority interests", "Net profit", "Gross profit",
    "EBITDA", "EBITDA margin", "EBIT", "Operating margin", "ROE", "ROIC", "ROA",
    "Return on equity", "Acquisitions", "Dividends", "Share buybacks", "Stock-based comp",
]  # fmt: skip


@pytest.mark.parametrize("label", STANDARD_ROWS)
def test_standard_rows_are_not_kpis(label):
    assert not kv.canonical(label).startswith("kpi."), kv.canonical(label)


@pytest.mark.parametrize("industry", ["", "generic", "software_saas", "semis_accelerated_compute"])
def test_industry_lines_need_the_industry_or_the_company(industry):
    # a bank / REIT line in a non-bank's broker table: left out, whatever the brokers print
    for key in ("fin.book_value_per_share", "fin.loans", "kpi.net_interest_margin", "kpi.occupancy"):
        assert not kv.applies(key, industry, brokers=3).applies
        assert kv.applies(key, industry, company_reports=True).applies  # unless the company reports it
    assert kv.applies("fin.book_value_per_share", "banks", brokers=1).applies


@pytest.mark.parametrize(
    ("label", "key"),
    [
        ("Comparable sales", "kpi.comparable_sales"),
        ("Paid memberships", "kpi.paid_subscribers"),
        ("Deliveries", "kpi.deliveries"),
        ("Load factor", "kpi.load_factor"),
        ("Passenger yield", "kpi.passenger_yield"),
        ("Store count", "kpi.store_count"),
    ],
)
def test_operating_measures_stay_kpis(label, key):
    assert kv.canonical(label) == key


def test_stored_documents_follow_rule_fixes(tmp_path, monkeypatch):
    """A document stored under older naming rules is re-keyed from its printed labels on read."""
    import json

    from erw.services import research_docs as docs

    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    old = {
        "doc_id": "doc_old",
        "company": "Widget Corp",
        "ticker": "WDGT",
        "doc_type": "broker_report",
        "text": ["XYZ Securities\nWidget Corp (WDGT)"],
        "values": [
            {"metric": "kpi.book_value_per_share", "label": "Book value per share"},
            {"metric": "kpi.accounts_payable", "label": "Accounts payable"},
            {"metric": "kpi.total_widget_arr", "label": "Total Widget ARR"},
            {"metric": "revenue", "label": "Revenue"},
        ],
        "statements": [{"metric": "kpi.share_price", "label": "Share price"}],
    }
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "doc_old.json").write_text(json.dumps(old), encoding="utf-8")
    (rec,) = docs.documents("r")
    assert [v["metric"] for v in rec["values"]] == [
        "fin.book_value_per_share",
        "fin.accounts_payable",
        "kpi.arr",
        "revenue",
    ]
    assert rec["statements"] == []  # not a measure: dropped


def test_stored_views_gain_missing_dcf_inputs_and_pages(tmp_path, monkeypatch):
    import json

    from erw.services import research_docs as docs

    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    old = {
        "doc_id": "doc_v",
        "company": "Widget Corp",
        "ticker": "WDGT",
        "doc_type": "broker_report",
        "scope": "company",
        "text": [
            "XYZ Securities\nWidget Corp (WDGT) Rating: Hold. Price target $260.",
            "Our DCF is based on a WACC of 12%. We use a terminal growth rate of 2%.",
        ],
        "values": [],
        "statements": [],
        "view": {"rating": "Hold", "price_target": 260, "wacc": 0.12, "page": 1, "quote": ""},
    }
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "doc_v.json").write_text(json.dumps(old), encoding="utf-8")
    (view,) = docs.broker_estimates("WDGT", "r")[1]
    assert (view["wacc"], view["terminal_growth"]) == (0.12, 0.02)
    assert (view["wacc_page"], view["terminal_growth_page"], view["page"]) == (2, 2, 1)
