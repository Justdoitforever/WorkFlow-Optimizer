"""Company profile from SEC EDGAR submissions: identity, industry code and recent filings."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from erw.ingest.sec import SecClient, filing_url, pad_cik

KEY_FORMS = ("10-K", "10-Q", "20-F", "40-F", "10-K/A", "10-Q/A")


@dataclass(frozen=True)
class Filing:
    form: str
    filed: str
    period: str  # report date
    accession: str
    url: str
    items: str = ""  # 8-K item numbers, e.g. "2.02,9.01"


@dataclass(frozen=True)
class CompanyProfile:
    cik: str
    name: str
    tickers: list[str] = field(default_factory=list)
    exchanges: list[str] = field(default_factory=list)
    sic: str = ""
    sic_description: str = ""
    fiscal_year_end: str = ""  # MMDD
    state_of_incorporation: str = ""
    filer_category: str = ""
    filings: list[Filing] = field(default_factory=list)

    @property
    def ticker(self) -> str:
        return self.tickers[0] if self.tickers else ""

    @property
    def sec_url(self) -> str:
        return f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={self.cik}"

    def latest(self, *forms: str) -> Filing | None:
        return next((f for f in self.filings if f.form in forms), None)


def profile_from_submissions(sub: dict[str, Any], limit: int = 12) -> CompanyProfile:
    cik = pad_cik(sub.get("cik", "0"))
    recent = sub.get("filings", {}).get("recent", {})
    filings: list[Filing] = []
    for i, form in enumerate(recent.get("form", [])):
        items = (recent.get("items") or [""] * (i + 1))[i] or ""
        if form in KEY_FORMS or (form == "8-K" and "2.02" in items):
            accn = recent["accessionNumber"][i]
            filings.append(
                Filing(
                    form=form,
                    filed=recent["filingDate"][i],
                    period=recent.get("reportDate", [""] * (i + 1))[i] or "",
                    accession=accn,
                    url=filing_url(cik, accn, recent.get("primaryDocument", [""] * (i + 1))[i] or ""),
                    items=items,
                )
            )
        if len(filings) >= limit:
            break
    return CompanyProfile(
        cik=cik,
        name=sub.get("name", ""),
        tickers=[t for t in sub.get("tickers") or [] if t],
        exchanges=[e for e in sub.get("exchanges") or [] if e],
        sic=str(sub.get("sic") or ""),
        sic_description=sub.get("sicDescription") or "",
        fiscal_year_end=sub.get("fiscalYearEnd") or "",
        state_of_incorporation=sub.get("stateOfIncorporation") or "",
        filer_category=sub.get("category") or "",
        filings=filings,
    )


def lookup(client: SecClient, query: str) -> CompanyProfile | None:
    """Ticker or company name -> profile, or None when EDGAR has no match."""
    match = client.resolve(query)
    if match is None:
        return None
    profile = profile_from_submissions(client.submissions(match.cik))
    if not profile.tickers and match.ticker:
        profile = CompanyProfile(**{**profile.__dict__, "tickers": [match.ticker]})
    return profile
