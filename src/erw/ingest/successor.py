"""A company that became a new SEC registrant: its history is under its predecessor's CIK.

When a company forms a holding company or moves its place of incorporation, the shares pass to a new
registrant (Rule 12g-3) which files a Form 8-K12B (or 8-K12G3) to say so. SEC's company list then gives the
ticker to the new CIK, whose company facts start with its first own 10-Q: no fiscal year, no 10-K, so no
history and no forecast. The filings before that day are under the predecessor's CIK.

:func:`find` looks for that predecessor and accepts it only when the figures prove it: the comparative
figures in the new registrant's reports must equal what the predecessor filed for the same periods. A name
alone is never enough. When EDGAR cannot be read, or nothing passes, there is no predecessor and the note
says why, so a short history is never shown as the company's whole history.

:func:`merge_submissions` and :func:`merge_facts` put the predecessor's filings (up to the day of the
succession) under the new registrant's. ``SecClient`` calls them, so every stage sees one company.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from erw.ingest.sec import SecClient

FORMS = ("8-K12B", "8-K12G3", "8-K12B/A", "8-K12G3/A")
PERIODIC = ("10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "40-F")
MIN_SHARED = 10  # figures both registrants filed for the same concept and period ...
MIN_EQUAL = 0.95  # ... of which this share must be identical (the rest: later recasts)
MAX_YEARS = 7  # an older succession is outside every window the app reads
UNCHECKED = (
    "The company's list of filings could not be read ({why}), so it was not checked whether earlier filings "
    "are under another registrant."
)
_CIK = re.compile(r"CIK=(\d{10})")
_NAME = r"(?P<name>[A-Z][\w&.,’'()/ -]{2,80}?)"
_NAMED = (
    re.compile(
        rf"successor (?:issuer|registrant) (?:to|of) {_NAME}"
        r"(?=,? (?:pursuant|under|and|for|as)\b|’s|\.\s)"
    ),
    re.compile(rf"{_NAME},? (?:an?|the) [^.;]{{0,60}}predecessor (?:registrant|issuer)"),
)


@dataclass(frozen=True)
class Predecessor:
    cik: str
    name: str
    until: str  # the day the new registrant took over (the 8-K12B's date)
    shared: int  # figures filed by both for the same periods
    equal: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "cik": self.cik,
            "name": self.name,
            "until": self.until,
            "evidence": f"{self.equal} of {self.shared} figures both registrants filed are identical",
        }


def event(sub: dict[str, Any]) -> dict[str, str] | None:
    """The latest succession report (8-K12B / 8-K12G3) among the registrant's filings, or None."""
    recent = sub.get("filings", {}).get("recent", {})
    forms, dates = recent.get("form", []), recent.get("filingDate", [])
    for i, form in enumerate(forms):
        if form not in FORMS:
            continue
        if dates and int(dates[0][:4]) - int(dates[i][:4]) > MAX_YEARS:
            return None
        return {
            "date": dates[i],
            "accession": recent["accessionNumber"][i],
            "document": (recent.get("primaryDocument") or [""] * (i + 1))[i],
        }
    return None


def maybe_new(facts: dict[str, Any]) -> bool:
    """Whether the facts are short enough for the company to be a new registrant: its first annual report
    was filed under this CIK less than ``MAX_YEARS`` ago, or never. Saves reading the filing list of every
    long-standing company."""
    dates: list[str] = []
    for tax in ("us-gaap", "ifrs-full"):
        for concept in ("Assets", "StockholdersEquity", "NetIncomeLoss", "ProfitLoss", "Equity"):
            body = facts.get("facts", {}).get(tax, {}).get(concept, {})
            for rows in body.get("units", {}).values():
                dates += [str(r.get("filed") or "") for r in rows if r.get("filed")]
    return not dates or int(max(dates)[:4]) - int(min(dates)[:4]) < MAX_YEARS


def compare(new: dict[str, Any], old: dict[str, Any]) -> tuple[int, int]:
    """(figures filed by both for the same concept, unit and period; how many of them are identical)."""
    shared = equal = 0
    before = old.get("facts", {}).get("us-gaap", {})
    for concept, body in new.get("facts", {}).get("us-gaap", {}).items():
        for unit, rows in body.get("units", {}).items():
            was = {
                (r.get("start"), r["end"]): r["val"]
                for r in before.get(concept, {}).get("units", {}).get(unit, [])
            }
            for key, val in {(r.get("start"), r["end"]): r["val"] for r in rows}.items():
                if key in was:
                    shared += 1
                    equal += was[key] == val
    return shared, equal


def _candidates(client: SecClient, sub: dict[str, Any], own: str, ev: dict[str, str]) -> list[str]:
    """CIKs to test: the other filers of the reports the new registrant filed jointly around the
    succession, then the company its succession report names."""
    from erw.ingest.sec import filing_url, pad_cik

    recent = sub["filings"]["recent"]
    joint = [ev["accession"]] + [
        a for a, f in zip(recent["accessionNumber"], recent["form"], strict=False) if f in PERIODIC
    ][-2:]
    out: list[str] = []
    for accn in joint:
        page = client.get_text(filing_url(own, accn, f"{accn}-index.htm"), f"{accn}_index_htm")
        out += [c for c in _CIK.findall(page) if c != own and c not in out]
    if ev["document"]:
        url = filing_url(own, ev["accession"], ev["document"])
        html = client.get_text(url, f"succession_{ev['accession']}")
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>|&#160;|&nbsp;", " ", html)).replace("&#8217;", "’")
        for pattern in _NAMED:
            m = pattern.search(text)
            if m:
                name = re.sub(r"\s*\(.*$", "", m.group("name")).strip(" ,")
                out += [pad_cik(c.cik) for c in client.search(name)[:3] if pad_cik(c.cik) not in (*out, own)]
    return out


def find(client: SecClient, own: str, sub: dict[str, Any]) -> tuple[Predecessor | None, str]:
    """(the predecessor registrant or None, why there is none: "" when the company never changed)."""
    from erw.ingest.sec import SecError

    ev = event(sub)
    if ev is None:
        return None, ""
    said = (
        f"{sub.get('name') or 'The company'} became a new SEC registrant on {ev['date']} (form 8-K12B or "
        "8-K12G3), and its filings before that day are under another CIK"
    )
    try:
        new = client.own_companyfacts(own)
        for cik in _candidates(client, sub, own, ev):
            old_sub = client.own_submissions(cik)
            try:
                old = client.own_companyfacts(cik)
            except SecError as exc:
                if "404" in str(exc):
                    continue  # a joint filer with no figures of its own
                raise
            shared, equal = compare(new, old)
            if shared >= MIN_SHARED and equal >= MIN_EQUAL * shared:
                return Predecessor(cik, str(old_sub.get("name") or ""), ev["date"], shared, equal), ""
    except SecError as exc:
        return None, (
            f"{said}. EDGAR could not be read to find them ({exc}), so only the filings since then are used: "
            "the history is incomplete."
        )
    return None, (
        f"{said}. No earlier registrant could be proven from matching figures, so only the filings since "
        "then are used: the history is incomplete."
    )


def merge_submissions(sub: dict[str, Any], old: dict[str, Any], p: Predecessor) -> dict[str, Any]:
    """``sub`` with the predecessor's filings up to the succession after its own, newest first."""
    new_r, old_r = sub["filings"]["recent"], old["filings"]["recent"]
    have = set(new_r["accessionNumber"])
    rows = [("new", i) for i in range(len(new_r["accessionNumber"]))]
    rows += [
        ("old", i)
        for i, a in enumerate(old_r["accessionNumber"])
        if a not in have and old_r["filingDate"][i] <= p.until
    ]
    source = {"new": new_r, "old": old_r}
    rows.sort(key=lambda r: source[r[0]]["filingDate"][r[1]], reverse=True)

    def cell(key: str, which: str, i: int) -> Any:
        column = source[which].get(key) or []
        return column[i] if i < len(column) else ""

    recent = {k: [cell(k, w, i) for w, i in rows] for k in new_r}
    names = [*(sub.get("formerNames") or []), {"name": p.name, "from": "", "to": p.until}]
    return {
        **sub,
        "filings": {**sub["filings"], "recent": recent},
        "formerNames": names + list(old.get("formerNames") or []),
        "predecessor": p.as_dict(),
    }


def merge_facts(new: dict[str, Any], old: dict[str, Any], p: Predecessor) -> dict[str, Any]:
    """``new`` with every fact the predecessor filed up to the succession added."""
    facts = {tax: dict(body) for tax, body in new.get("facts", {}).items()}
    for tax, body in old.get("facts", {}).items():
        mine = facts.setdefault(tax, {})
        for concept, spec in body.items():
            have = mine.get(concept)
            units = {u: list(rows) for u, rows in (have or {}).get("units", {}).items()}
            for unit, rows in spec.get("units", {}).items():
                seen = {(r.get("start"), r["end"], r.get("accn")) for r in units.get(unit, [])}
                add = [
                    r
                    for r in rows
                    if str(r.get("filed") or "") <= p.until
                    and (r.get("start"), r["end"], r.get("accn")) not in seen
                ]
                if add:
                    units[unit] = sorted([*units.get(unit, []), *add], key=lambda r: (r["end"], r["filed"]))
            if units:
                mine[concept] = {**spec, **(have or {}), "units": units}
    return {**new, "facts": facts, "predecessor": p.as_dict()}
