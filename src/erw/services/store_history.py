"""A company's store figures over several years, as they stood on a date.

Reads the annual reports and year-end results releases on SEC EDGAR with :mod:`erw.ingest.store_data` and
puts the years together: the newest document wins, because a later report is the company's own correction
of an earlier one. ``as_of`` leaves out every document filed after a date, so a back-test reads exactly
what a run on that date would have read, through the same code.

Used only for industries with ``store_tables`` in the industry library. A document that cannot be read is
named in ``problems`` and gives no figure; when the filing list itself cannot be read nothing is returned.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from erw.ingest import earnings_release as er
from erw.ingest import industry_library
from erw.ingest import store_data as sd
from erw.ingest.sec import SecClient, SecError, filing_url

REPORTS = 4  # annual reports read: each gives two or three years
RELEASES = 5  # year-end results releases read: each gives one or two
VERSION = 3  # raise when store_data reads a document differently, so stored readings are made again
_ANNUAL = ("10-K", "10-K/A", "10-KT")


@dataclass(frozen=True)
class Document:
    form: str
    filed: str
    end: str  # the fiscal year end it reports
    accession: str
    name: str  # "" for a release: its exhibits are on the index page


@dataclass
class StoreHistory:
    sic: str = ""  # the SEC industry code, which tells some store formats apart
    rows: list[dict[str, Any]] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    documents: list[dict[str, str]] = field(default_factory=list)


def _pages(client: SecClient, sub: dict[str, Any], since: str) -> list[dict[str, Any]]:
    """The filing lists that reach back to ``since``: the recent one and the older pages it needs."""
    filings = sub.get("filings") or {}
    pages = [filings.get("recent") or {}]
    oldest = min(pages[0].get("filingDate") or ["9999"])
    for f in filings.get("files") or []:
        if oldest > since and str(f.get("filingTo") or "") >= since:
            name = str(f["name"])
            pages.append(
                client.get_json(f"https://data.sec.gov/submissions/{name}", f"sub_{name[:-5]}", 30 * 86400)
            )
    return pages


def documents(client: SecClient, sub: dict[str, Any], fy_ends: list[str], as_of: str = "") -> list[Document]:
    """The annual reports and year-end releases to read, newest first, none filed after ``as_of``."""
    day = as_of or "9999-12-31"
    ends = sorted(e for e in fy_ends if e <= day)[-(RELEASES + 1) :]
    if not ends:
        return []
    annual: list[Document] = []
    releases: list[Document] = []
    for page in _pages(client, sub, ends[0]):
        forms = page.get("form") or []
        for i, form in enumerate(forms):
            filed = str(page["filingDate"][i])
            if filed > day or filed < ends[0]:
                continue
            acc = str(page["accessionNumber"][i])
            if form in _ANNUAL:
                name = str((page.get("primaryDocument") or [""] * len(forms))[i] or "")
                end = str((page.get("reportDate") or [""] * len(forms))[i] or "")
                if name and end:
                    annual.append(Document(form, filed, end, acc, name))
            elif form == "8-K" and er.ITEM in str((page.get("items") or [""] * len(forms))[i] or ""):
                before = [
                    e for e in ends if 7 <= (date.fromisoformat(filed) - date.fromisoformat(e)).days <= 75
                ]
                if before:
                    releases.append(Document(form, filed, before[-1], acc, ""))
    annual.sort(key=lambda d: d.filed, reverse=True)
    releases.sort(key=lambda d: d.filed, reverse=True)
    return sorted(annual[:REPORTS] + releases[: RELEASES + 2], key=lambda d: d.filed, reverse=True)


def _key(module_id: str) -> str:
    raw = json.dumps(industry_library.store_tables(module_id), sort_keys=True) + str(VERSION)
    return hashlib.sha1(raw.encode(), usedforsecurity=False).hexdigest()[:10]


def _read_one(client: SecClient, cik: str, name: str, d: Document, module_id: str, ctx: sd.Doc) -> sd.Read:
    """One document's figures, from the reading stored beside it when the patterns have not changed."""
    folder = client.cache_dir / "sec" / "archive" / d.accession
    # the year ends decide which columns are dated, so they are part of what a stored reading depends on
    ends = hashlib.sha1(
        "|".join(e for e in ctx.fy_ends if e <= ctx.end).encode(), usedforsecurity=False
    ).hexdigest()[:8]
    store = folder / f"{name}.stores-{_key(module_id)}-{ends}.json"
    if store.is_file():
        try:
            raw = json.loads(store.read_text(encoding="utf-8"))
            return sd.Read([sd.Figure(**f) for f in raw["figures"]], list(raw["left_out"]))
        except (ValueError, KeyError, TypeError):
            pass  # an unreadable stored copy is made again below
    got = sd.read(er._get(client, cik, d.accession, name), module_id, ctx)
    folder.mkdir(parents=True, exist_ok=True)
    store.write_text(
        json.dumps({"figures": [asdict(f) for f in got.figures], "left_out": got.left_out}), encoding="utf-8"
    )
    return got


def read(
    client: SecClient,
    cik: str,
    module_id: str,
    fy_ends: list[str],
    company: str = "",
    as_of: str = "",
) -> StoreHistory:
    """The company's store figures for its last fiscal years. Empty, with no problem named, when the
    industry has no ``store_tables``."""
    out = StoreHistory()
    if not industry_library.store_tables(module_id) or not fy_ends:
        return out
    try:
        sub = client.submissions(cik)
        out.sic = str(sub.get("sic") or "")
        docs = documents(client, sub, fy_ends, as_of)
    except (SecError, KeyError, ValueError) as exc:
        out.problems.append(f"SEC EDGAR's filing list could not be read ({exc}): no store figure was read")
        return out
    own = frozenset(w for w in "".join(c if c.isalnum() else " " for c in company.lower()).split())
    reads: list[tuple[str, sd.Read]] = []
    for d in docs:
        ctx = sd.Doc(d.end, tuple(sorted({*fy_ends, d.end})), own)
        try:
            names = [d.name]
            if not d.name:
                index = er._get(client, cik, d.accession, f"{d.accession}-index.htm")
                names = [e.name for e in er.exhibits(index) if not e.size or e.size <= er.MAX_EXHIBIT_BYTES][
                    : er.MAX_EXHIBITS
                ]
            for name in names:
                got = _read_one(client, cik, name, d, module_id, ctx)
                what = "annual report" if d.form in _ANNUAL else "results release"
                source = f"{d.form} {what} for the year ended {d.end}, {d.accession}, filed {d.filed}"
                reads.append((source, got))
                out.left_out += [f"{x} ({d.form} filed {d.filed})" for x in got.left_out]
                if got.figures:
                    out.documents.append(
                        {
                            "form": d.form,
                            "filed": d.filed,
                            "end": d.end,
                            "url": filing_url(cik, d.accession, name),
                        }
                    )
        except SecError as exc:
            out.problems.append(
                f"{d.form} filed {d.filed} could not be read ({exc}): its figures are missing"
            )
    oldest = (date.fromisoformat(max(fy_ends)) - timedelta(days=366 * 7)).isoformat()
    out.rows = [
        r for r in sd.as_rows(sd.merge(reads)) if r["end"] >= oldest and (not as_of or r["end"] <= as_of)
    ]
    out.left_out = list(dict.fromkeys(out.left_out))
    return out


LABELS = {
    "comp": "Comparable sales growth",
    "comp_core": "Comparable sales growth excluding fuel and currency",
    "comp_us": "U.S. comparable sales growth",
    "comp_stores_only": "Comparable sales growth in stores",
    "comp_digital": "Comparable sales growth online",
    "digital_share": "Online share of sales",
    "traffic": "Traffic (transactions) growth",
    "ticket": "Average ticket growth",
    "ticket_usd": "Average ticket ($)",
    "stores": "Stores, year end",
    "stores_begin": "Stores, start of year",
    "opened": "Stores opened",
    "closed": "Stores closed",
    "sqft": "Selling square feet (millions)",
    "sqft_gross": "Gross square feet (millions)",
    "sales_per_sqft": "Sales per square foot ($)",
    "seg_sales": "Net sales",
    "seg_op_income": "Operating income",
    "extra_week_sales": "Sales of the 53rd week",
    "other_income": "Membership and other income",
    "membership": "Membership fees",
    "credit": "Credit card income",
    "advertising": "Advertising",
    "capex_new": "Capital spending: new stores",
    "capex_remodel": "Capital spending: remodels and existing stores",
    "capex_tech": "Capital spending: supply chain and technology",
    "capex_other": "Capital spending: other",
}


def label(key: str) -> str:
    return LABELS.get(key, key.replace("_", " ").capitalize())


LEASE_TAGS = {
    "operating_liability": "OperatingLeaseLiability",
    "operating_cost": "OperatingLeaseCost",
    "finance_liability": "FinanceLeaseLiability",
}


def leases(companyfacts: dict[str, Any], fy_ends: list[str]) -> dict[str, Any]:
    """The latest annual report's lease liabilities and operating lease cost ($ millions), each as tagged
    for the last fiscal year end; a line that is not tagged for it is absent."""
    gaap = (companyfacts.get("facts") or {}).get("us-gaap") or {}
    end = max(fy_ends, default="")
    out: dict[str, Any] = {"end": end}
    for key, tag in LEASE_TAGS.items():
        rows = [
            r
            for r in ((gaap.get(tag) or {}).get("units") or {}).get("USD") or []
            if r.get("end") == end
            and str(r.get("form")).startswith("10-K")
            and (not r.get("start") or (date.fromisoformat(end) - date.fromisoformat(r["start"])).days > 340)
        ]
        if rows:
            out[key] = round(float(max(rows, key=lambda r: str(r.get("filed")))["val"]) / 1e6, 1)
    return out if len(out) > 1 else {}


def payload(
    client: SecClient, companyfacts: dict[str, Any], module_id: str, company: str = "", as_of: str = ""
) -> dict[str, Any]:
    """``history.store_data``: the figures, the fiscal year ends they belong to, and what was read. {} when
    the industry has no ``store_tables``."""
    from erw.ingest.xbrl import calendar

    if not industry_library.store_tables(module_id):
        return {}
    fy_ends, _q = calendar(companyfacts, years=12, quarters=0)
    got = read(client, str(companyfacts.get("cik") or ""), module_id, list(fy_ends), company, as_of)
    return {
        "rows": got.rows,
        "sic": got.sic,
        "leases": leases(companyfacts, list(fy_ends)),
        "fy_ends": list(fy_ends),
        "documents": got.documents,
        "left_out": got.left_out,
        "problems": got.problems,
    }


__all__ = ["LABELS", "Document", "StoreHistory", "documents", "label", "leases", "payload", "read"]
