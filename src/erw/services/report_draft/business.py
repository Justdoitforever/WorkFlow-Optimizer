"""The business description in plain analyst language: what the company sells, to whom, how it charges,
and its revenue mix with numbers.

Filing sentences are the evidence, but the 10-K's Item 1 is also the company's sales pitch. A sentence is
used only when it states something plainly: promotional words that carry no fact ("innovative",
"leading", "seamless") are taken out, and a sentence that rests on superlatives or slogans ("the world's
largest", "empowers everyone to create", "a generational opportunity") is left out altogether. The words
that remain are the filing's, cited to it; nothing is quoted as the company's own words unless it is
marked as a quote.

Nothing here names a company, a ticker or an industry: the word lists are about how companies write, and
the revenue mix is read from whatever revenue-type lines the approved history carries.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from erw.services.report_draft import text as tx
from erw.services.report_draft.writer import fiscal_years, join_names, pct

# words that sell rather than describe: removed when the sentence still says something without them
_PUFF = re.compile(
    r"\b(?:innovative|industry[- ]leading|market[- ]leading|leading|world[- ]class|best[- ]in[- ]class|"
    r"cutting[- ]edge|state[- ]of[- ]the[- ]art|powerful|seamless(?:ly)?|robust|comprehensive|extensive|"
    r"expansive|unique|unparalleled|unrivall?ed|premier|trusted|differentiated|holistic|frictionless|"
    r"intuitive|rich|deep|end[- ]to[- ]end|all[- ]in[- ]one|easy[- ]to[- ]use|high[- ]quality|"
    r"exceptional|outstanding|exciting|compelling|dynamic|vibrant|iconic|renowned|vast|massive|"
    r"incredible|remarkable|truly|highly|dramatically|fundamentally)\b[,]?\s*",
    re.I,
)
# a sentence built on these is a slogan, a mission or a boast: not used at all
_PITCH = re.compile(
    r"\b(?:world['’]?s|most (?!of\b)\w+|largest|greatest|fastest|best|biggest|leader(?:ship)?s?|pioneer\w*|"
    r"empower\w*|unleash\w*|transform\w*|revolution\w*|reshap\w+|redefin\w+|reimagin\w+|"
    r"democratiz\w+|delight\w*|passion\w*|mission|vision|purpose|value proposition|strategy is|"
    r"we believe|opportunity|opportunities|foundation of|at the heart of|journey|ecosystem|"
    r"(?:entire|every|everyone|everywhere|all types of)|unlock\w*|harness\w*|amplif\w+|"
    r"breakthrough\w*|game[- ]chang\w+|next[- ]generation|new era|essential to|critical to|"
    r"immensely|impossible|big bang|differentiat\w+|increased value|value (?:we|it) provides?|"
    r"focus(?:ed)? on several key|growth drivers)\b",
    re.I,
)
# what the company sells: a plain verb of offering
_SELLS = re.compile(
    r"\b(?:sells?|offers?|provides?|operates?|manufactures?|designs?|develops?|makes?|distributes?|"
    r"(?:is|are) (?:principally |primarily |mainly )?engaged in|is an? (?:[\w-]+ ){0,4}(?:company|firm|bank|"
    r"provider|manufacturer|retailer|operator|producer|holding company|insurer|developer|designer|"
    r"supplier|platform))\b",
    re.I,
)
_WHOM = re.compile(
    r"\b(?:customers?|clients?|members?|consumers?|users?|subscribers?|patients?|businesses|enterprises|"
    r"governments?|professionals|households|retailers|distributors|OEMs?)\b",
    re.I,
)
_TO_WHOM = re.compile(
    r"\b(?:serv(?:e|es|ing)|sold to|sells? to|used by|customer (?:groups?|audiences?|base)|"
    r"(?:customers?|clients?|members?) (?:include|are|range|consist)|audiences?|primarily to|mainly to)\b",
    re.I,
)
_CHARGE = re.compile(
    r"\b(?:subscriptions?|subscription plans?|membership fees?|annual fees?|"
    r"licen[cs]e fees?|licen[cs]ing fees|"
    r"royalt(?:y|ies)|commission (?:income|revenue)|interest income|net interest|fees? (?:for|from|on)|"
    r"advertising revenue|"
    r"usage[- ]based|pay[- ]as[- ]you[- ]go|per[- ](?:seat|user|unit|transaction)|recurring revenue|"
    r"recogni[sz]ed ratably|transaction fees?|rental income|tiered (?:subscription )?plans?)\b",
    re.I,
)
_SKIP = re.compile(
    r"\bitem\s*1\b|forward-looking|incorporated by reference|website|free of charge|form 10-[kq]|"
    r"\bhuman capital\b|\bemployees\b|\bheadquartered\b|\bincorporated in\b|\bsection 1[35]",
    re.I,
)
# revenue-type lines (how the company charges), by the words their labels use
_TYPE_WORDS = re.compile(
    r"subscription|membership|licen[cs]|service|product|net sales|merchandise|advertis|fee|royalt|rental|"
    r"lease|maintenance|transaction|commission|hardware|software|cloud|support|interest",
    re.I,
)


@dataclass
class Line:
    """One sentence for the description: its text, the filing sentence it comes from ("" for one built
    from approved data) and what it says (sells / whom / charges / about)."""

    text: str
    source: str
    role: str


def plain(sentence: str) -> str:
    """A filing sentence without its promotional words, or "" when it is a pitch rather than a fact
    (superlatives, slogans, strategy and mission statements) or loses its sense without them. Defined
    terms in brackets ("(the “Firm”)") are dropped too."""
    s = tx_clean(re.sub(r"\s*\([^()]*[“\"][^()]*\)", "", str(sentence or "")))
    if not s or (_PITCH.search(s) and not _quoted(s)):
        return ""
    out = _PUFF.sub("", s)
    out = re.sub(r"\b(a|an) (?=[aeiouAEIOU])", "an ", out)
    out = re.sub(r"\ban (?=[^aeiouAEIOU\W])", "a ", out)
    out = re.sub(r"\s+([,.;:])", r"\1", re.sub(r"\s{2,}", " ", out)).strip()
    out = re.sub(r",\s*(?:and|or)\s*,", ",", out)
    if len(out.split()) < 6 or len(out) < 0.6 * len(s):
        return ""
    return fiscal_years(out)


def _quoted(s: str) -> bool:
    return s.count("“") >= 1 and s.count("”") >= 1


def tx_clean(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def sentences(text: str) -> list[str]:
    """Filing sentences, with a split after an initial ("J.P. Morgan") joined back."""
    raw = tx.filing_sentences(text)
    out: list[str] = []
    for s in raw:
        if out and re.search(r"(?:\b[A-Z]\.){1,3}$", out[-1]):
            out[-1] = f"{out[-1]} {s}"
        else:
            out.append(s)
    return out


def from_filing(text: str, own: list[str], limit_chars: int = 80000) -> list[Line]:
    """What the 10-K's Item 1 says plainly about what the company sells, to whom and how it charges:
    at most one sentence per role, the earliest plain one."""
    picked: dict[str, Line] = {}
    # the "Item 1. Business" heading would glue onto the first sentence (and be skipped with it)
    text = re.sub(r"(?im)^[ \t]*item\s*1\s*[.:\-–—]?\s*business\.?[ \t]*$", "", text[:limit_chars])
    for s in sentences(text):
        if len(s) < 50 or len(s) > 380 or tx.boilerplate(s) or _SKIP.search(s):
            continue
        about_it = bool(re.match(r"^(?:We|Our)\b", s)) or tx.mentions(s, own)
        role = ""
        if _CHARGE.search(s):
            role = "charges"
        elif _WHOM.search(s) and _TO_WHOM.search(s):
            role = "whom"
        elif about_it and _SELLS.search(s):
            role = "sells"
        if not role or role in picked:
            continue
        p = plain(s)
        if p:
            picked[role] = Line(p, s, role)
        if len(picked) == 3:
            break
    return [picked[r] for r in ("sells", "whom", "charges") if r in picked]


def revenue_types(data: Any) -> tuple[str, list[tuple[str, float]]] | None:
    """(year, [(label, share of revenue)]) of the revenue-type lines in the approved history that add up
    to revenue (subscription / product / services, net sales / membership fees, net interest income /
    noninterest income), largest first. None when the history has no such split."""
    ends = list(getattr(data, "fy_ends", []) or [])
    if not ends:
        return None
    end = ends[-1]
    hist = data.hist
    rev = hist.flow("revenue", end)
    if not rev:
        return None
    nii, nonii = hist.flow("net_interest_income", end), hist.flow("noninterest_income", end)
    if nii is not None and nonii is not None and abs((nii + nonii) / rev - 1) <= 0.05:
        return _year(end), [("net interest income", nii / rev), ("noninterest income", nonii / rev)]
    lines = getattr(hist, "lines", {}) or {}
    cand: list[tuple[str, float]] = []
    for k, ln in lines.items():
        if not str(k).startswith("co.segments.product.") or "cost" in str(k).split(".")[3]:
            continue
        label = str((ln or {}).get("label") or "")
        v = hist.flow(k, end)
        if not label or v is None or v <= 0 or not _TYPE_WORDS.search(label):
            continue
        cand.append((label, v))
    if len(cand) < 2:
        return None
    total = sum(v for _, v in cand)
    if abs(total / rev - 1) > 0.05:
        return None
    return _year(end), sorted(((lb, v / rev) for lb, v in cand), key=lambda x: -x[1])


def mix_sentence(name: str, year: str, parts: list[tuple[str, float]]) -> str:
    """ "Subscription brought in 95% of FY25 revenue, Product 3% and Services and other 2%"."""
    first, *rest = parts
    lead = f"{_cap(first[0])} brought in {pct(first[1], 0)} of {name}'s {year} revenue"
    if not rest:
        return lead
    return lead + ", " + join_names([f"{_lc(lb)} {pct(sh, 0)}" for lb, sh in rest])


def _year(end: Any) -> str:
    m = re.search(r"(\d{4})", str(end))
    return f"FY{m.group(1)[2:]}" if m else str(end)


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _lc(s: str) -> str:
    """Lower-case a label's capitalised words but keep acronyms ("Services and other", "ARPU")."""
    return " ".join(w if (w.isupper() and len(w) > 1) else w[:1].lower() + w[1:] for w in s.split())


def lc_names(names: list[str]) -> list[str]:
    """Driver and KPI names inside a sentence: "Customers x ARPU" -> "customers x ARPU"."""
    return [_lc(n) for n in names]
