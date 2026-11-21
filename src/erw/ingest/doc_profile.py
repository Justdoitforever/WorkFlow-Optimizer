# ruff: noqa: E501
"""What a research document is and whom it is about (rules only, no AI service).

Works on the stored page text, so a document can be profiled again (a new rule, the run's company renamed)
without the original file:

- ``note_type``: initiation, rating change, earnings preview / review, company update, read-through,
  conference or meeting takeaways, industry deep-dive, earnings-call or conference transcript, company
  presentation; with a weight for how much the note's numbers should count.
- ``subjects`` / ``relation``: the company(ies) the document is about (name and ticker from the title
  block), and how it relates to the run's company: ``own`` (about it), ``related`` (about a supplier,
  customer, subsidiary or peer that mentions it: context only, its numbers are never the company's own) or
  ``unrelated`` (excluded, with the reason shown; the analyst can include it).
- ``text_sig`` / ``sig_similarity``: near-duplicate check on the text (the same report saved twice).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

PROFILE_VERSION = 1

NOTE_TYPES = {
    "initiation": "Initiation",
    "rating_change": "Rating change",
    "earnings_preview": "Earnings preview",
    "earnings_review": "Earnings review",
    "company_update": "Company update",
    "read_through": "Read-through",
    "conference_takeaways": "Conference / meeting takeaways",
    "industry_deep_dive": "Industry deep-dive",
    "earnings_call": "Earnings-call transcript",
    "conference_transcript": "Conference transcript",
    "company_presentation": "Company presentation",
    "own_report": "Your own report or notes",
    "other": "Other",
}
# how much a note's numbers count next to another's of the same age (a fresh full model beats a read-through)
TYPE_WEIGHT = {
    "initiation": 1.0,
    "rating_change": 1.0,
    "earnings_review": 0.95,
    "earnings_call": 1.0,
    "company_presentation": 0.9,
    "company_update": 0.85,
    "earnings_preview": 0.8,
    "conference_transcript": 0.8,
    "conference_takeaways": 0.7,
    "industry_deep_dive": 0.6,
    "read_through": 0.4,
    "other": 0.5,
}
HALF_LIFE_DAYS = 180
STALE_DAYS = 120

RELATION_KINDS = ("supplier", "customer", "subsidiary", "parent", "peer")


@dataclass
class Subject:
    name: str
    ticker: str = ""

    def label(self) -> str:
        return f"{self.name} ({self.ticker})" if self.ticker and self.name else self.name or self.ticker


@dataclass
class Profile:
    version: int = PROFILE_VERSION
    note_type: str = "other"
    note_reason: str = ""
    subjects: list[dict[str, str]] = field(default_factory=list)
    relation: str = "own"  # own | related | unrelated
    relation_kind: str = ""  # related: supplier | customer | subsidiary | parent | peer
    relation_reason: str = ""
    mentions: int = 0  # times the run's company is named
    company_key: str = ""  # the run company the relation was worked out for

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ------------------------------------------------------------------------------------------ helpers
def _head(pages: list[str], rows: int = 16) -> str:
    return "\n".join(pages[0].splitlines()[:rows]) if pages else ""


# "(ADBE)", "(ADBE.O)", "(2308.TW)", "(2308 TT)", "(ADBE US)", "NASDAQ: ADBE", "Nasdaq:ADBE"
TICKER_IN_PARENS = re.compile(r"\(\s*([A-Z0-9]{1,6}(?:[. ][A-Z]{1,3})?)\s*\)")
EXCHANGE_TICKER = re.compile(r"\b(?:NASDAQ|NYSE|NYSE American|AMEX)\s*:\s*([A-Z]{1,5})\b", re.I)
# "ADBE", "ADBE.O", "ADBE US", "BRK.B", "2308.TW", "2308 TT" (a number code needs its exchange suffix)
TICKER_SHAPE = re.compile(r"[A-Z]{1,5}(?:[. ][A-Z]{1,2})?|\d{4,6}[. ][A-Z]{1,2}")
NAME_BEFORE = re.compile(r"([A-Z][\w&.,'’-]*(?:\s+(?:[A-Z][\w&.,'’-]*|&|of|de|and)){0,5})\s*$")
NOT_TICKERS = {
    "USD", "EPS", "FCF", "GAAP", "EBIT", "ARR", "CEO", "CFO", "US", "UK", "TP", "PT", "OW", "UW", "EW",
    "BUY", "SELL", "HOLD", "TWD", "NT", "YOY", "QOQ", "AI", "OP", "N", "E", "A", "F", "X", "NM", "NA",
}  # fmt: skip


def base_ticker(t: str) -> str:
    """'2308.TW' / '2308 TT' / 'ADBE.O' / 'ADBE US' -> '2308' / 'ADBE'."""
    return re.split(r"[. ]", (t or "").strip().upper())[0]


def _clean_name(name: str) -> str:
    name = re.sub(
        r"^(?:on|of|for|in|and|the|with|from|to|at|by|re|our|update|upgrade|downgrade)\s+",
        "",
        name.strip(),
        flags=re.I,
    )  # noqa: E501
    name = re.sub(r"\s+(?:Inc|Corp|Corporation|Co|Ltd|Limited|plc|LLC|Holdings?)\.?,?$", "", name).strip(
        " ,.:;-"
    )
    return name


def subjects(pages: list[str]) -> list[Subject]:
    """Companies named with a ticker in the title block, first one first."""
    head = _head(pages, 20)
    out: list[Subject] = []
    seen: set[str] = set()
    for line in head.splitlines():
        for m in TICKER_IN_PARENS.finditer(line):
            tk = m.group(1)
            if not TICKER_SHAPE.fullmatch(tk) or base_ticker(tk) in NOT_TICKERS:
                continue
            nm = NAME_BEFORE.search(line[: m.start()])
            name = _clean_name(nm.group(1)) if nm else ""
            if not name:
                continue
            key = base_ticker(tk)
            if key not in seen:
                seen.add(key)
                out.append(Subject(name, tk))
        for m in EXCHANGE_TICKER.finditer(line):
            key = m.group(1).upper()
            if key not in seen:
                seen.add(key)
                out.append(Subject("", key))
    return out


def company_pattern(company: str, ticker: str) -> re.Pattern[str]:
    """The run's company as printed: full name, first word of the name (if distinctive) or ticker."""
    names = []
    if company and len(company) >= 2:
        names.append(re.escape(_clean_name(company) or company))
        first = company.split()[0]
        if len(first) >= 4 and first.lower() not in GENERIC_FIRST_WORDS:
            names.append(re.escape(first))
    alts = [f"(?i:{n})" for n in names]
    bt = base_ticker(ticker)
    if bt and len(bt) >= 2:  # tickers match in capitals only ("ON", "ALL" are words too)
        alts.append(re.escape(bt) + r"(?:[. ][A-Z]{1,3})?")
    return re.compile(r"\b(?:" + "|".join(alts or ["$^"]) + r")\b")


GENERIC_FIRST_WORDS = {
    "the", "inc", "corp", "international", "american", "united", "general", "first", "national", "global",
    "new", "north", "south", "western", "eastern", "royal", "bank", "china", "pacific",
}  # fmt: skip


def _is_run_company(s: Subject, company: str, ticker: str) -> bool:
    bt = base_ticker(ticker)
    if bt and base_ticker(s.ticker) == bt:
        return True
    if company and s.name:
        a, b = _clean_name(company).lower(), s.name.lower()
        return bool(a) and (
            a == b
            or a.startswith(b + " ")
            or b.startswith(a + " ")
            or a.split()[0] == b.split()[0]
            and len(a.split()[0]) >= 4
        )  # noqa: E501
    return False


# ------------------------------------------------------------------------------------------ note type
_R = (
    r"(?:overweight|underweight|equal[- ]weight|neutral|outperform|underperform|market perform|sector perform|"
    r"peer perform|in-line|buy|hold|sell|accumulate|reduce|ow|uw|ew|op|up|n)"
)
# "Upgrade to Buy", "downgrading to Neutral from Buy", "Upgrade: ...", a title line "Downgrade"
RATING_CHANGE = (
    rf"\b(?:upgrad|downgrad)\w*\s+(?:\w+\s+){{0,4}}?(?:to|from)\s+{_R}\b|^\s*(?:upgrade|downgrade)\s*(?::|$)"
    r"|\brating (?:upgrade|downgrade)\b"
)


def note_type(pages: list[str], doc_type: str, scope: str = "", n_pages: int = 0) -> tuple[str, str]:
    """(note type, the words that decided it)."""
    if doc_type in ("earnings_call", "conference_transcript", "company_presentation"):
        return doc_type, ""
    if doc_type == "industry_report":
        return "industry_deep_dive", "industry report"
    if doc_type == "own_report":
        return "own_report", "no broker's name or disclosures"
    head = _head(pages, 18)
    first = pages[0] if pages else ""
    tests: list[tuple[str, str]] = [
        ("initiation", r"\binitiat\w*\s+(?:coverage|with|at)\b|\binitiation\b|\bcoverage initiat"),
        ("rating_change", RATING_CHANGE),
        ("read_through", r"\bread[- ]?(?:through|across)s?\b|\bimplications? for\b|\breadthrough"),
        (
            "conference_takeaways",
            r"\btakeaways?\b|\bbus tour\b|\bnon-deal road ?show\b|\bndr\b|\bfireside\b|\b(?:met|meeting|dinner) with (?:management|the cfo|the ceo)\b|\b(?:notes|feedback) from\b|\b(?:analyst|investor) day (?:recap|takeaways|notes)\b|\bconference (?:recap|takeaways|notes|highlights)\b",
        ),  # noqa: E501
        (
            "earnings_preview",
            r"\bpreview\b|\bahead of (?:the )?(?:results|earnings|print|q[1-4]|[1-4]q)|\binto (?:the )?(?:print|results|earnings)\b|\bwhat to (?:watch|expect)\b",
        ),  # noqa: E501
        (
            "earnings_review",
            r"\b(?:[1-4]q|q[1-4]|f[1-4]q|fy)\s?'?\d{2,4}\s+(?:results|earnings|review|recap)\b|\bresults? (?:review|recap)\b|\b(?:beat|miss)(?:es)? (?:and|&) (?:raise|lower)|\bpost[- ](?:results|earnings)\b|\bfirst take\b|\bquick take\b",
        ),  # noqa: E501
    ]
    for kind, pat in tests:
        m = re.search(pat, head, re.I | re.M)
        if m:
            return kind, m.group(0).strip()
    for kind, pat in tests[:2]:  # an initiation or rating change stated in the first page's body
        m = re.search(pat, first[:2500], re.I | re.M)
        if m and kind == "initiation":
            return kind, m.group(0).strip()
        if m and kind == "rating_change":
            return kind, m.group(0).strip()
    if scope == "sector" and (
        n_pages >= 30
        or re.search(
            r"\b(?:industry|sector)\b.*\b(?:deep[- ]dive|primer|insight|outlook)\b|\bdeep[- ]dive\b|\bprimer\b",
            head,
            re.I,
        )
    ):  # noqa: E501
        return "industry_deep_dive", "sector note" + (f", {n_pages} pages" if n_pages >= 30 else "")
    if re.search(r"\b(?:results|reported|beat|missed|quarter)\b", head, re.I):
        return "earnings_review", "results"
    return "company_update", ""


def weight(note: str, report_date: str, today: date | None = None) -> float:
    """Type weight times recency (halves every HALF_LIFE_DAYS)."""
    w = TYPE_WEIGHT.get(note, 0.5)
    age = age_days(report_date, today)
    if age is not None:
        w *= 0.5 ** (max(age, 0) / HALF_LIFE_DAYS)
    return round(w, 3)


def age_days(report_date: str, today: date | None = None) -> int | None:
    try:
        d = date.fromisoformat((report_date or "")[:10])
    except ValueError:
        return None
    return ((today or date.today()) - d).days


# ------------------------------------------------------------------------------------------ relation
KIND_WORDS = {
    "supplier": r"\bsuppl(?:ier|ies|y)\b|\bvendor\b|\bsources? from\b|\bbuys? from\b",
    "customer": r"\bcustomers?\b|\bclients?\b|\bdemand from\b|\bsells? to\b|\bbuyers?\b",
    "subsidiary": r"\bsubsidiar(?:y|ies)\b|\bunit of\b|\bowned by\b|\bparent\b",
    "peer": r"\bpeers?\b|\bcompetitors?\b|\brivals?\b|\bcompetes?\b|\bcomparables?\b|\bcomps\b",
}


def relation(
    pages: list[str], company: str, ticker: str, subs: list[Subject], scope: str = ""
) -> tuple[str, str, str, int]:
    """(own | related | unrelated, relation kind, reason, mentions of the run company)."""
    if not company and not ticker:
        return "own", "", "", 0
    pat = company_pattern(company, ticker)
    text = "\n".join(pages)
    mentions = len(pat.findall(text))
    who = company or ticker
    if subs and any(_is_run_company(s, company, ticker) for s in subs[:1]):
        return "own", "", f"about {subs[0].label()}", mentions
    head = _head(pages, 12)
    if pat.search(head) and (not subs or any(_is_run_company(s, company, ticker) for s in subs)):
        return "own", "", f"{who} is named in the title", mentions
    if scope == "sector" and mentions >= 3:
        return "own", "", f"sector note covering {who} ({mentions} mentions)", mentions
    main = subs[0].label() if subs else ""
    if mentions == 0:
        reason = f"about {main}; {who} is not mentioned" if main else f"{who} is not mentioned"
        return "unrelated", "", reason, 0
    # about another company that mentions ours: what is the link?
    window = []
    for m in pat.finditer(text):
        window.append(text[max(0, m.start() - 160) : m.end() + 160])
    near = " ".join(window).lower()
    kind = ""
    best = 0
    for k, kp in KIND_WORDS.items():
        n = len(re.findall(kp, near))
        if n > best:
            kind, best = k, n
    if main and company and re.search(re.escape(company.split()[0]), main, re.I):
        kind = "subsidiary"  # "Delta Thailand" for "Delta Electronics"
    reason = (
        f"about {main or 'another company'}; {who} is mentioned {mentions} time{'s' if mentions != 1 else ''}"
    )
    if kind:
        reason += f" (as {'a ' if kind != 'subsidiary' else ''}{kind if kind != 'subsidiary' else 'a related group company'})"  # noqa: E501
    return "related", kind or "peer", reason, mentions


def profile(pages: list[str], doc_type: str, company: str, ticker: str, scope: str = "") -> Profile:
    subs = subjects(pages)
    nt, why = note_type(pages, doc_type, scope, len(pages))
    if doc_type in ("earnings_call", "conference_transcript", "company_presentation") and not subs:
        # transcripts name the company in the title, not with a ticker
        rel, kind, reason, mentions = relation(pages, company, ticker, [], "company")
        if rel != "own" and mentions >= 5:
            rel, kind, reason = "own", "", f"{company or ticker} is named {mentions} times"
    else:
        rel, kind, reason, mentions = relation(pages, company, ticker, subs, scope)
    if nt == "read_through" and rel == "own" and len(subs) > 1:
        reason += f"; read-through from {subs[1].label()}"
    return Profile(
        note_type=nt,
        note_reason=why,
        subjects=[asdict(s) for s in subs[:6]],
        relation=rel,
        relation_kind=kind if rel == "related" else "",
        relation_reason=reason,
        mentions=mentions,
        company_key=f"{company}|{ticker}".lower(),
    )


# ------------------------------------------------------------------------------------------ near-duplicates
def text_sig(pages: list[str]) -> list[int]:
    """A small signature stored with the document: 256 smallest shingle hashes (stable across runs)."""
    import zlib

    words = re.findall(r"[a-z0-9]+", " ".join(pages).lower())
    hs = {zlib.crc32(" ".join(words[i : i + 5]).encode()) for i in range(max(len(words) - 4, 0))}
    return sorted(hs)[:256]


def sig_similarity(a: list[int], b: list[int]) -> float:
    """Jaccard estimate from two bottom-k signatures."""
    if not a or not b:
        return 0.0
    k = min(len(a), len(b))
    union = sorted(set(a) | set(b))[:k]
    both = set(a) & set(b)
    return sum(1 for h in union if h in both) / max(len(union), 1)


NEAR_DUPLICATE = 0.9


__all__ = [
    "HALF_LIFE_DAYS",
    "NEAR_DUPLICATE",
    "NOTE_TYPES",
    "PROFILE_VERSION",
    "RELATION_KINDS",
    "STALE_DAYS",
    "TYPE_WEIGHT",
    "Profile",
    "Subject",
    "age_days",
    "base_ticker",
    "company_pattern",
    "note_type",
    "profile",
    "relation",
    "sig_similarity",
    "subjects",
    "text_sig",
    "weight",
]
