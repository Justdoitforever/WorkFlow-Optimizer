"""A small synthetic filer ("Acme", calendar fiscal year, $ millions) and its fourth-quarter earnings
release, for the release readers' tests. Filed: fiscal 2023 and 2024, and the first three quarters of 2025
(with their year-to-date figures). The release, filed 2026-01-28, reports the fourth quarter and the year
2025, which no filing gives yet."""

from __future__ import annotations

import json
from typing import Any

from erw.ingest.sec import SecClient, SecError

ACCN_10K = "0000000001-25-000010"
ACCN_8K = "0000000001-26-000003"
CIK = "0000000001"


def _f(
    start: str | None, end: str, val: float, form: str = "10-K", filed: str = "2025-02-20"
) -> dict[str, Any]:
    row: dict[str, Any] = {"end": end, "val": val * 1e6, "form": form, "accn": ACCN_10K, "filed": filed}
    if start:
        row["start"] = start
    return row


def flow(
    label: str, fy23: float, fy24: float, q24: tuple[float, float, float], q25: tuple[float, float, float]
):
    rows = [
        _f("2023-01-01", "2023-12-31", fy23, filed="2024-02-20"),
        _f("2024-01-01", "2024-12-31", fy24),
    ]
    for year, qs, filed in ((2024, q24, "2024"), (2025, q25, "2025")):
        starts = [f"{year}-01-01", f"{year}-04-01", f"{year}-07-01"]
        ends = [f"{year}-03-31", f"{year}-06-30", f"{year}-09-30"]
        months = ["05", "08", "11"]
        for i in range(3):
            rows.append(_f(starts[i], ends[i], qs[i], "10-Q", f"{filed}-{months[i]}-05"))
            if i:
                rows.append(_f(starts[0], ends[i], sum(qs[: i + 1]), "10-Q", f"{filed}-{months[i]}-05"))
    return {"label": label, "units": {"USD": rows}}


def stock(label: str, at23: float, at24: float, at_q3_25: float) -> dict[str, Any]:
    return {
        "label": label,
        "units": {
            "USD": [
                _f(None, "2023-12-31", at23, filed="2024-02-20"),
                _f(None, "2024-12-31", at24),
                _f(None, "2025-09-30", at_q3_25, "10-Q", "2025-11-05"),
            ]
        },
    }


def companyfacts(**extra: dict[str, Any]) -> dict[str, Any]:
    return {
        "cik": 1,
        "entityName": "Acme Corp",
        "facts": {
            "us-gaap": {
                "Revenues": flow("Revenues", 800, 900, (210, 220, 230), (240, 250, 260)),
                "NetIncomeLoss": flow("Net income", 80, 100, (22, 24, 26), (28, 30, 32)),
                "CostOfRevenue": flow("Cost of revenue", 360, 400, (95, 98, 102), (105, 110, 115)),
                "Assets": stock("Assets", 1000, 1100, 1180),
                "CashAndCashEquivalentsAtCarryingValue": stock("Cash", 150, 180, 200),
                **extra,
            }
        },
    }


def table(rows: list[list[Any]]) -> str:
    """<table> from rows of cells; a cell is text or (text, colspan)."""
    out = ["<table>"]
    for r in rows:
        out.append("<tr>")
        for c in r:
            text, span = c if isinstance(c, tuple) else (c, 1)
            out.append(f'<td colspan="{span}">{text}</td>' if span > 1 else f"<td>{text}</td>")
        out.append("</tr>")
    out.append("</table>")
    return "".join(out)


INCOME = table(
    [
        ["", ("Three Months Ended", 2), ("Twelve Months Ended", 2)],
        ["", "December 31, 2025", "December 31, 2024", "December 31, 2025", "December 31, 2024"],
        ["Total revenue", "280", "240", "1,030", "900"],
        ["Cost of revenue", "120", "101", "450", "395"],  # 2024 recast: the filings say 400
        ["Net income", "35", "28", "125", "100"],
    ]
)
BALANCE = table(
    [
        ["", "December 31, 2025", "December 31, 2024"],
        ["Cash and cash equivalents", "230", "180"],
        ["Total assets", "1,250", "1,100"],
    ]
)
GUIDANCE = table(
    [
        ["", "Q1 FY26 Guidance", "Full Year FY26 Guidance"],
        ["Total revenue", "$270 - $276 million", "$1,150 - $1,170 million"],
        ["Non-GAAP net income per share, diluted", "$0.40", "$1.80 - $1.90"],
        ["GAAP operating margin", "21% - 22%", "22% - 23%"],
        ["Free cash flow", "$60", "$250"],  # no scale printed
    ]
)


def release(extra: str = "", income: str = INCOME, guidance: str = GUIDANCE) -> str:
    return (
        "<html><body>"
        "<p>Acme Reports Fourth Quarter and Fiscal Year 2025 Financial Results</p>"
        "<p>SPRINGFIELD, January 28, 2026 - Acme Corp today announced financial results for the fourth "
        "quarter and fiscal year ended December 31, 2025.</p>"
        f"{extra}"
        "<p>Financial Outlook</p><p>Acme is providing the following guidance:</p>"
        f"{guidance}"
        "<p>Condensed Consolidated Statements of Income</p><p>(In millions; unaudited)</p>"
        f"{income}"
        "<p>Condensed Consolidated Balance Sheets</p><p>(In millions; unaudited)</p>"
        f"{BALANCE}"
        "</body></html>"
    )


def index_page(name: str = "ex991.htm", size: int = 50_000) -> str:
    return (
        "<html><table>"
        "<tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>"
        f'<tr><td>1</td><td>8-K</td><td><a href="/Archives/x/acme8k.htm">acme8k.htm</a></td><td>8-K</td>'
        "<td>20000</td></tr>"
        f'<tr><td>2</td><td>Press release</td><td><a href="/Archives/x/{name}">{name}</a></td>'
        f"<td>EX-99.1</td><td>{size}</td></tr>"
        "</table></html>"
    )


def submissions(with_release: bool = True) -> dict[str, Any]:
    forms = ["8-K", "10-Q", "10-K"] if with_release else ["10-Q", "10-K"]
    n = len(forms)
    return {
        "cik": CIK,
        "name": "Acme Corp",
        "sic": "7372",
        "tickers": ["ACME"],
        "filings": {
            "recent": {
                "form": forms,
                "items": (["2.02,9.01"] if with_release else []) + ["", ""],
                "filingDate": (["2026-01-28"] if with_release else []) + ["2025-11-05", "2025-02-20"],
                "reportDate": (["2026-01-28"] if with_release else []) + ["2025-09-30", "2024-12-31"],
                "accessionNumber": ([ACCN_8K] if with_release else []) + ["0000000001-25-000030", ACCN_10K],
                "primaryDocument": ["acme8k.htm", "q3.htm", "k.htm"][-n:],
            }
        },
    }


def client(tmp_path, cf: dict[str, Any] | None = None, html: str | None = None, fail: str = "") -> SecClient:
    """A SEC client that serves the synthetic filer. ``fail``: a URL fragment that answers HTTP 403."""
    cf = cf or companyfacts()
    html = release() if html is None else html

    def fetch(url: str, headers: dict[str, str]) -> bytes:
        if fail and fail in url:
            raise SecError(f"SEC returned HTTP 403 for {url}")
        if "companyfacts/" in url:
            return json.dumps(cf).encode()
        if "submissions/" in url:
            return json.dumps(submissions()).encode()
        if url.endswith("-index.htm"):
            return index_page().encode()
        if url.endswith("ex991.htm"):
            return html.encode()
        raise SecError(f"SEC returned HTTP 403 for {url}")  # the 10-K and 10-Q documents

    return SecClient("Test test@example.com", tmp_path, fetch=fetch, sleep=lambda s: None)
