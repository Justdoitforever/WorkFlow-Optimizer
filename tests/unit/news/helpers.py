"""A stand-in SEC EDGAR and small builders for the news tests. Nothing here reaches the network."""

# ruff: noqa: E501 - fixture text is kept as the documents write it

from __future__ import annotations

from pathlib import Path
from typing import Any

from erw.ingest.sec import CompanyMatch, SecError

CIK = "0000012345"
OTHER_CIK = "0000099999"


def sub(
    rows: list[dict[str, Any]], *, cik: str = CIK, name: str = "Acme Corp", sic: str = "3559", **extra: Any
) -> dict:
    """An EDGAR submissions document from rows of {form, filed, acc, items, primary, report}."""
    cols = {
        "form": [r["form"] for r in rows],
        "filingDate": [r["filed"] for r in rows],
        "accessionNumber": [r["acc"] for r in rows],
        "items": [r.get("items", "") for r in rows],
        "primaryDocument": [r.get("primary", "") for r in rows],
        "reportDate": [r.get("report", "") for r in rows],
        "primaryDocDescription": [r.get("desc", "") for r in rows],
    }
    return {
        "cik": cik,
        "name": name,
        "sic": sic,
        "tickers": ["ACME"],
        "filings": {"recent": cols, "files": []},
        **extra,
    }


class FakeSec:
    """EDGAR from dictionaries: ``subs`` by CIK, ``docs`` by "accession/file name"."""

    def __init__(
        self, tmp: Path, subs: dict[str, dict] | None = None, docs: dict[str, str] | None = None
    ) -> None:
        self.cache_dir = tmp / "cache"
        self.subs = subs or {}
        self.docs = docs or {}
        self.down = False  # EDGAR cannot be reached at all
        self.refuse: set[str] = set()  # file names EDGAR refuses
        self.asked: list[str] = []
        self.tickers = {"ACME": CompanyMatch(CIK, "Acme Corp", "ACME")}
        self.json: dict[str, Any] = {}

    def _check(self) -> None:
        if self.down:
            raise SecError("Could not reach SEC EDGAR: offline")

    def search(self, q: str) -> list[CompanyMatch]:
        self._check()
        m = self.tickers.get(q.upper())
        return [m] if m else []

    def submissions(self, cik: str, max_age_s: float = 0) -> dict:
        self._check()
        self.asked.append(f"submissions/{cik}")
        if cik not in self.subs:
            raise SecError(f"SEC returned HTTP 404 for {cik}")
        return self.subs[cik]

    def get_json(self, url: str, key: str, max_age_s: float) -> Any:
        self._check()
        self.asked.append(url)
        return self.json[url.rsplit("/", 1)[-1]]

    def fetch_raw(self, url: str) -> bytes:
        self._check()
        self.asked.append(url)
        parts = url.rstrip("/").split("/")
        name = parts[-1]
        if name in self.refuse:
            raise SecError(f"SEC returned HTTP 403 for {url}")
        acc = parts[-2]
        for key, body in self.docs.items():
            k_acc, k_name = key.split("/", 1)
            if k_acc.replace("-", "") == acc and k_name == name:
                return body.encode()
        raise SecError(f"SEC returned HTTP 404 for {url}")


def index_html(*exhibits: tuple[str, str]) -> str:
    """A filing index page listing EX-99 exhibits: (type, file name)."""
    rows = "".join(
        f'<tr><td>{i}</td><td>PRESS RELEASE</td><td><a href="/Archives/x/{name}">{name}</a></td>'
        f"<td>{typ}</td><td>4000</td></tr>"
        for i, (typ, name) in enumerate(exhibits, 2)
    )
    return f"<html><table>{rows}</table></html>"


RELEASE = """<html><body>
<p>Acme Reports Third Quarter 2026 Results</p>
<p>SPRINGFIELD, Oct. 20, 2026 - Acme Corp today reported third quarter revenue of $5.2 billion, up 11% from a year earlier, as demand for its machines stayed strong across every region it sells in.</p>
<p>Diluted earnings per share were $3.10 compared with $2.70 in the third quarter of 2025, helped by a higher operating margin and a lower share count.</p>
<p>The company raised its full-year revenue guidance to a range of $20.4 billion to $20.6 billion and now expects operating margin of about 24% for the year.</p>
<p>"Our teams delivered another strong quarter for customers and shareholders," said Jane Doe, chief executive officer of Acme Corp.</p>
</body></html>"""

FORM4 = """<?xml version="1.0"?><ownershipDocument><issuer><issuerCik>{cik}</issuerCik></issuer>
<reportingOwner><reportingOwnerId><rptOwnerName>DOE JANE</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>false</isDirector><isOfficer>true</isOfficer>
<officerTitle>Chief Financial Officer</officerTitle></reportingOwnerRelationship></reportingOwner>
<aff10b5One>{plan}</aff10b5One><nonDerivativeTable><nonDerivativeTransaction>
<transactionDate><value>2026-11-02</value></transactionDate>
<transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>{shares}</value></transactionShares>
<transactionPricePerShare><value>{price}</value><footnoteId id="F1"/></transactionPricePerShare>
</transactionAmounts><postTransactionAmounts><sharesOwnedFollowingTransaction><value>90000</value>
</sharesOwnedFollowingTransaction></postTransactionAmounts></nonDerivativeTransaction></nonDerivativeTable>
</ownershipDocument>"""


def form4(
    code: str = "S", shares: int = 20000, price: float = 100.0, cik: str = CIK, plan: bool = False
) -> str:
    return FORM4.format(code=code, shares=shares, price=price, cik=cik, plan="true" if plan else "false")


def schedule13(cik: str = CIK, holder: str = "Big Fund LP", pct: str = "6.3") -> str:
    return (
        '<?xml version="1.0"?><edgarSubmission><formData><coverPageHeader>'
        "<eventDateRequiresFilingThisStatement>09/30/2026</eventDateRequiresFilingThisStatement>"
        f"<issuerInfo><issuerCik>{cik}</issuerCik></issuerInfo></coverPageHeader>"
        f"<coverPageHeaderReportingPersonDetails><reportingPersonName>{holder}</reportingPersonName>"
        "<reportingPersonBeneficiallyOwnedAggregateNumberOfShares>1500000.00"
        "</reportingPersonBeneficiallyOwnedAggregateNumberOfShares>"
        f"<classPercent>{pct}</classPercent></coverPageHeaderReportingPersonDetails></formData></edgarSubmission>"
    )


class KeywordTone:
    """A keyword stand-in for FinBERT: no model is loaded in tests."""

    def __init__(self) -> None:
        self.calls = 0

    def score(self, texts: list[str]) -> list[dict[str, float]]:
        self.calls += 1
        out = []
        for t in texts:
            low = t.lower()
            if any(w in low for w in ("strong", "raised", "up 11%")):
                out.append({"positive": 0.9, "negative": 0.02, "neutral": 0.08})
            elif any(w in low for w in ("weak", "decline", "loss")):
                out.append({"positive": 0.02, "negative": 0.9, "neutral": 0.08})
            else:
                out.append({"positive": 0.1, "negative": 0.1, "neutral": 0.8})
        return out
