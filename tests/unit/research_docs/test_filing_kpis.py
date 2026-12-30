"""KPIs a company names in its own filings (MD&A, earnings release). Made-up companies and text only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from erw.ingest import company_identity as ci
from erw.ingest import filing_kpis as fk
from erw.services import company_measures as cm

ACME = ci.from_names("Acme Corp", "ACME")


def keys(text: str, kind: str | None = None) -> set[str]:
    return {f.key for f in fk.scan(text, "mdna", ACME) if kind is None or f.kind == kind}


@pytest.mark.parametrize(
    ("sentence", "expected"),
    [
        # the label before, with its abbreviation
        (
            "During fiscal 2025, Annualized Recurring Revenue (“ARR”) was the key performance metric our "
            "management used to assess the health of the business.",
            {"kpi.arr"},
        ),
        # the label after, with the company's name in it and a trailing clause
        (
            "The key performance metric used by management to evaluate progress is Total Acme ARR, which "
            "represents the annual value of subscription contracts.",
            {"kpi.arr"},
        ),
        # a list, for a retailer
        (
            "Key operating metrics we review include comparable sales, store count and average ticket.",
            {"kpi.comparable_sales", "kpi.store_count", "kpi.average_ticket"},
        ),
        # "we use ... to evaluate", for a bank
        (
            "We use net interest margin and the efficiency ratio to evaluate our performance.",
            {"kpi.net_interest_margin", "kpi.efficiency_ratio"},
        ),
        # a measure the vocabulary does not know is still a KPI when management calls it one
        ("Pallet turns is a key operating metric for our warehouses.", {"kpi.pallet_turns"}),
    ],
)
def test_measures_management_names(sentence, expected):
    assert keys(sentence, "named") == expected


def test_what_is_not_a_key_metric():
    # standard lines always apply and are not listed; estimates and judgments are not measures
    assert keys("Revenue is a key performance indicator for us.") == set()
    assert keys("Free cash flow and adjusted EBITDA are key financial measures.") == set()
    assert keys("We use estimates and judgments to evaluate our reserves.") == set()
    assert keys("These areas are key components of our results of operations.") == set()


def test_tables_and_stated_measures():
    text = "\n".join(
        [
            "Results of Operations",
            "(dollars in millions)202520242023",
            "Subscription$22,904 $20,521 $18,284 12 %%",  # a revenue type, not an operating measure
            "Percentage of total revenue96 %%95 %%94 %%",
            "Total revenue$23,769 $21,505 $19,409",
            "Warehouses in operation914 891 871",  # reads as an operating measure
            "",
            "Key Operating Metrics",
            "Renewal rate92.9 %92.7 %",  # under the heading: named, even with no cue word
            "Paid members81,000 76,200",
            "",
            "Comparable sales increased 4.2% in the year.",
        ]
    )
    found = {(f.key, f.kind) for f in fk.scan(text, "mdna", ACME)}
    assert ("kpi.paid_subscribers", "named") in found and ("kpi.renewal_rate", "named") in found
    assert ("kpi.comparable_sales", "stated") in found
    assert not any(k.startswith(("fin.subscription", "seg.total")) or k == "revenue" for k, _ in found)


def test_mdna_section_of_annual_and_quarterly_reports():
    tenk = (
        "Item 7. Management's Discussion and Analysis\nARR is a key performance metric.\n"
        "Item 7A. Quantitative Disclosures\nother"
    )
    tenq = (
        "Item 2. Management's Discussion and Analysis\nOccupancy is a key operating metric.\n"
        "Item 3. Quantitative Disclosures\nother"
    )
    assert "key performance metric" in fk.mdna(tenk, "10-K") and "other" not in fk.mdna(tenk, "10-K")
    assert "Occupancy" in fk.mdna(tenq, "10-Q") and "other" not in fk.mdna(tenq, "10-Q")


# ------------------------------------------------------------------ reading a company (fake EDGAR)
class FakeClient:
    """Serves a made-up company's filings; counts requests."""

    user_agent = "test"
    min_interval = 0.0

    def __init__(self, cache_dir: Path) -> None:
        import threading

        self.cache_dir = cache_dir
        self.calls: list[str] = []
        self._lock = threading.Lock()
        self._last_call = 0.0
        self.pages = {
            "acme-10k.htm": "<p>Item 7. Management's Discussion and Analysis</p>"
            "<p>Net revenue retention is a key performance metric for Acme.</p><p>Item 8. Financial</p>",
            "acme-10q.htm": "<p>Item 2. Management's Discussion and Analysis</p>"
            "<p>We use ARR to evaluate our business.</p><p>Item 3. Quantitative</p>",
            "ex991.htm": "<p>Key Metrics</p><p>Paid members81,000 76,200</p>",
            "index.json": json.dumps(
                {"directory": {"item": [{"name": "acme-8k.htm"}, {"name": "ex991.htm"}]}}
            ),
        }

    def clock(self) -> float:
        return 0.0

    def sleep(self, _s: float) -> None:
        return None

    def fetch(self, url: str, _headers: dict[str, str]) -> bytes:
        self.calls.append(url)
        return self.pages[url.rsplit("/", 1)[-1]].encode()

    def fetch_raw(self, url: str) -> bytes:
        return self.fetch(url, {})

    def submissions(self, _cik: str) -> dict:
        return SUB


SUB = {
    "name": "ACME CORP",
    "cik": "1234",
    "tickers": ["ACME"],
    "filings": {
        "recent": {
            "form": ["8-K", "10-Q", "8-K", "10-K"],
            "items": ["2.02,9.01", "", "5.02", ""],
            "accessionNumber": ["0001-26-000004", "0001-26-000003", "0001-26-000002", "0001-26-000001"],
            "filingDate": ["2026-10-20", "2026-10-21", "2026-08-01", "2026-02-10"],
            "reportDate": ["2026-09-30", "2026-09-30", "", "2025-12-31"],
            "primaryDocument": ["acme-8k.htm", "acme-10q.htm", "other.htm", "acme-10k.htm"],
        }
    },
}


def test_reads_latest_filings_once_and_feeds_the_measure_set(tmp_path):
    client = FakeClient(tmp_path)
    assert fk.cached(client, "1234") == []
    found = fk.refresh(client, "1234")
    got = {(f.key, f.source, f.form) for f in found}
    assert ("kpi.net_revenue_retention", "mdna", "10-K") in got
    assert ("kpi.arr", "mdna", "10-Q") in got
    assert ("kpi.paid_subscribers", "earnings_release", "8-K") in got
    assert not any("other.htm" in u for u in client.calls)  # an 8-K without results is not read
    n = len(client.calls)
    assert fk.refresh(client, "1234") == found and len(client.calls) == n  # no new filing: no requests
    assert fk.cached(client, "1234") == found

    measures = {m.key: m for m in cm.build(found=found)}
    assert measures["kpi.net_revenue_retention"].status == "reported"
    assert measures["kpi.net_revenue_retention"].why() == "named a key metric in its MD&A (1 period)"
    assert measures["kpi.paid_subscribers"].sightings[0].source == "release_kpi"

    found2, note = cm.refresh_filings({"cik": "1234"}, client=client)
    assert found2 == found and note == ""


def test_a_refused_request_is_a_note_not_an_error(tmp_path):
    class Refusing(FakeClient):
        def fetch(self, url: str, _headers: dict[str, str]) -> bytes:
            from erw.ingest.sec import SecError

            raise SecError("SEC returned HTTP 403")

    found, note = cm.refresh_filings({"cik": "1234"}, client=Refusing(tmp_path))
    assert found == [] and "could not be read" in note and "403" in note


# ------------------------------------------------------------------ wide tables
def test_a_wide_table_row_is_read_in_milliseconds():
    # a machinery maker's sales by segment and region: seven columns and a dash took 15 s for one row and
    # the whole of Stage 3 over 15 minutes, because every digit doubled the ways to split the figures
    import time

    row = "Machinery Sales9,055 1,758 3,124 2,789 16,726 — 16,726"
    start = time.perf_counter()
    for _ in range(50):
        assert fk.TABLE_ROW.match(row) is None  # a dash column is not a figure
    assert time.perf_counter() - start < 0.5
    assert keys("\n".join([row] * 200)) == set()


@pytest.mark.parametrize(
    ("row", "label", "nums"),
    [
        ("Paid memberships81,000 76,200", "Paid memberships", "81,000 76,200"),
        ("Load factor 85.3% 84.9%", "Load factor", "85.3% 84.9%"),
        ("Net change (1,234) $5.6", "Net change", "(1,234) $5.6"),
        # columns glued together by the text extraction stay one run of figures, not part of the label
        ("Shares outstanding (B)463.4474.9", "Shares outstanding (B)", "463.4474.9"),
    ],
)
def test_table_rows_are_split_into_label_and_figures(row, label, nums):
    m = fk.TABLE_ROW.match(row)
    assert m and (m.group("label"), m.group("nums")) == (label, nums)
