"""Offline EDGAR fixtures for Stage 2 tests: submissions, company search and a small 10-K page."""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path

from erw.ingest.sec import SecClient, SecError

CIK = "0001045810"
TENK_URL = "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000021/nvda-20260125.htm"

SUBMISSIONS = {
    "cik": "1045810",
    "name": "NVIDIA CORP",
    "tickers": ["NVDA"],
    "exchanges": ["Nasdaq"],
    "sic": "3674",
    "sicDescription": "Semiconductors & Related Devices",
    "fiscalYearEnd": "0125",
    "filings": {
        "recent": {
            "form": ["8-K", "10-K"],
            "filingDate": ["2026-11-17", "2026-02-25"],
            "reportDate": ["2026-11-17", "2026-01-25"],
            "accessionNumber": ["0001045810-26-000088", "0001045810-26-000021"],
            "primaryDocument": ["nvda-20261117.htm", "nvda-20260125.htm"],
            "items": ["2.02,9.01", ""],
        }
    },
}

SEARCH = {
    "advanced micro devices": ("0000002488", "ADVANCED MICRO DEVICES INC (AMD)", "AMD"),
    "amd": ("0000002488", "ADVANCED MICRO DEVICES INC (AMD)", "AMD"),
    "intel": ("0000050863", "INTEL CORP (INTC)", "INTC"),
    "broadcom": ("0001730168", "Broadcom Inc. (AVGO)", "AVGO"),
    "alphabet": ("0001652044", "Alphabet Inc. (GOOGL)", "GOOGL"),
    "amazon": ("0001018724", "AMAZON COM INC (AMZN)", "AMZN"),
    "marvell": ("0001835632", "Marvell Technology, Inc. (MRVL)", "MRVL"),
    # NVIDIA's foundry: a supplier, never a valuation peer
    "tsm": ("0001046179", "TAIWAN SEMICONDUCTOR MANUFACTURING CO LTD (TSM)", "TSM"),
    "microsoft": ("0000789019", "MICROSOFT CORP (MSFT)", "MSFT"),
    # "How do you see..." must not become Howmet (prefix match bug seen against live EDGAR)
    "how": ("0000004281", "Howmet Aerospace Inc. (HWM)", "HWM"),
}

TENK_HTML = """<html><body>
<div style="display:none"><ix:header>hidden xbrl header</ix:header></div>
<p>Table of Contents</p><p>Item 1. Business 4</p><p>Item 1A. Risk Factors 12</p>
<p>Item 1. Business</p>
<p>NVIDIA is a full-stack accelerated computing company. Data Center revenue grew 142% driven by hyperscale
cloud service providers. The average selling price of our systems rose with the new architecture.</p>
<p>Competition</p>
<p>Our current competitors include suppliers of GPUs and custom chips such as Advanced Micro Devices, Intel,
Broadcom and Huawei; and large cloud services companies with internal teams such as Alphabet and Amazon.</p>
<p>Item 1A. Risk Factors</p>
<p>New export control rules restrict sales of our products to China. Changes in export controls could
reduce revenue. Export control licence requirements may change without notice. We depend on foundry partners
in Taiwan for wafer supply and our supply chain may be disrupted. Our competitors may introduce new
technologies.</p>
<p>Item 1B. Unresolved Staff Comments</p>
<p>Item 7. Management&#8217;s Discussion and Analysis</p>
<p>Gross margin was 75.0%. Customer A accounted for 18% of total revenue. Purchase obligations were $50.3
billion. We repurchased $40.1 billion of common stock.
Research and development expenses were $18.5 billion.</p>
<p>Item 8. Financial Statements</p>
</body></html>"""

TRANSCRIPT = """NVIDIA Q3 earnings call
Operator: We will now begin the question and answer session.
Analyst: How do you see competition from Marvell and AMD in custom accelerators?
CFO: Gross margin will be in the low 70s as Vera Rubin ramps,
and purchase obligations reflect capacity we secured."""


class FakeTransport:
    def __init__(self, tenk_status: int = 200) -> None:
        self.tenk_status = tenk_status
        self.calls: list[str] = []

    def __call__(self, url: str, headers: dict[str, str]) -> bytes:
        self.calls.append(url)
        if "submissions" in url:
            return json.dumps(SUBMISSIONS).encode()
        if "company_tickers" in url:  # SEC's list of listed companies, built from the same fixture
            rows = {(cik, name, t) for cik, name, t in SEARCH.values()}
            rows.add((CIK, "NVIDIA CORP", "NVDA"))
            listed = [
                {"cik_str": int(cik), "ticker": t, "title": name.rsplit(" (", 1)[0]}
                for cik, name, t in sorted(rows)
            ]
            return json.dumps({str(i): r for i, r in enumerate(listed)}).encode()
        if "search-index" in url:
            q = urllib.parse.unquote(url.split("keysTyped=")[1]).lower()
            hit = SEARCH.get(q)
            hits = [{"_id": hit[0], "_source": {"entity": hit[1], "tickers": hit[2]}}] if hit else []
            return json.dumps({"hits": {"hits": hits}}).encode()
        if url.startswith("https://www.sec.gov/Archives/"):
            if self.tenk_status != 200:
                raise SecError(f"SEC returned HTTP {self.tenk_status} for {url}")
            return TENK_HTML.encode()
        raise SecError(f"unexpected url {url}")


def client(tmp: Path, tenk_status: int = 200) -> tuple[SecClient, FakeTransport]:
    t = FakeTransport(tenk_status)
    c = SecClient(user_agent="test", cache_dir=tmp, min_interval=0, fetch=t, sleep=lambda _s: None)
    return c, t
