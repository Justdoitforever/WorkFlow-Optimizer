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
<reportingOwner><reportingOwnerId><rptOwnerName>{owner}</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>false</isDirector><isOfficer>{officer}</isOfficer>
<isTenPercentOwner>{ten}</isTenPercentOwner>
<officerTitle>{title}</officerTitle></reportingOwnerRelationship></reportingOwner>
<aff10b5One>{plan}</aff10b5One><nonDerivativeTable>{exercise}<nonDerivativeTransaction>
<transactionDate><value>{date}</value></transactionDate>
<transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>{shares}</value></transactionShares>
<transactionPricePerShare><value>{price}</value><footnoteId id="F1"/></transactionPricePerShare>
</transactionAmounts><postTransactionAmounts><sharesOwnedFollowingTransaction><value>{held}</value>
</sharesOwnedFollowingTransaction></postTransactionAmounts></nonDerivativeTransaction></nonDerivativeTable>
</ownershipDocument>"""
EXERCISE = """<nonDerivativeTransaction><transactionDate><value>{date}</value></transactionDate>
<transactionCoding><transactionCode>M</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>{shares}</value></transactionShares>
<transactionPricePerShare><value>10.0</value></transactionPricePerShare></transactionAmounts>
</nonDerivativeTransaction>"""


def form4(
    code: str = "S",
    shares: int = 20000,
    price: float = 100.0,
    cik: str = CIK,
    plan: bool = False,
    *,
    owner: str = "DOE JANE",
    date: str = "2026-11-02",
    held: int = 90000,
    officer: bool = True,
    exercised: int = 0,
) -> str:
    """A Form 4 with one transaction (and, with ``exercised``, an option exercise the same day)."""
    return FORM4.format(
        code=code,
        shares=shares,
        price=price,
        cik=cik,
        plan="true" if plan else "false",
        owner=owner,
        date=date,
        held=held,
        officer="true" if officer else "false",
        ten="false" if officer else "true",
        title="Chief Financial Officer" if officer else "",
        exercise=EXERCISE.format(date=date, shares=exercised) if exercised else "",
    )


def shares_outstanding(n: float, end: str = "2026-10-20") -> dict:
    """SEC's company-concept answer for dei:EntityCommonStockSharesOutstanding."""
    return {"units": {"shares": [{"end": "2026-07-20", "val": n * 0.99}, {"end": end, "val": n}]}}


SHARES_KEY = "EntityCommonStockSharesOutstanding.json"


def schedule13(
    cik: str = CIK, holder: str = "Big Fund LP", pct: str = "6.3", *, rule: str = "c", filer: str = ""
) -> str:
    """A structured Schedule 13D/13G. ``rule``: "b" (institution), "c" (other passive holder), "d", or ""
    for a schedule that names no paragraph (a 13D)."""
    named = (
        f"<designateRulesPursuantThisScheduleFiled><designateRulePursuantThisScheduleFiled>Rule 13d-1({rule})"
        "</designateRulePursuantThisScheduleFiled></designateRulesPursuantThisScheduleFiled>"
        if rule
        else ""
    )
    creds = (
        f"<headerData><filerInfo><filer><filerCredentials><cik>{filer}</cik></filerCredentials></filer></filerInfo></headerData>"
        if filer
        else ""
    )
    return (
        f'<?xml version="1.0"?><edgarSubmission>{creds}<formData><coverPageHeader>'
        "<eventDateRequiresFilingThisStatement>09/30/2026</eventDateRequiresFilingThisStatement>"
        f"<issuerInfo><issuerCik>{cik}</issuerCik></issuerInfo>{named}</coverPageHeader>"
        f"<coverPageHeaderReportingPersonDetails><reportingPersonName>{holder}</reportingPersonName>"
        "<reportingPersonBeneficiallyOwnedAggregateNumberOfShares>1500000.00"
        "</reportingPersonBeneficiallyOwnedAggregateNumberOfShares>"
        f"<classPercent>{pct}</classPercent><typeOfReportingPerson>IA</typeOfReportingPerson>"
        "</coverPageHeaderReportingPersonDetails></formData></edgarSubmission>"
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
