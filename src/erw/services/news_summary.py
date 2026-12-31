"""Extractive summaries for the news alerts: the key sentences of a filing or release, word for word.

No model writes anything here. :func:`key_sentences` *picks* sentences from the document's own prose
(:func:`erw.ingest.earnings_release.prose` has already dropped tables, the legal legend and the "About"
paragraph) and returns them unchanged, in the order they appear:

* sentences near the top (a release leads with its news);
* sentences that carry a figure (dollars, percentages, per-share amounts);
* sentences with the words of the event (results: revenue, earnings; guidance: expects, outlook; an
  executive change: appointed, resigned ...).

:func:`item_sections` finds the body of each "Item N.NN" in an 8-K's own text, so a filing with no press
release exhibit is summarised from what the company wrote under the item.

FinBERT (:func:`tone`) marks each picked sentence positive, negative or neutral. It is asked only for
kinds where tone means something (results, guidance, press releases); when the model is not installed or
fails, no tone is shown and nothing is said about tone.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

MAX_SENTENCES = 5
MAX_CHARS = 420
TONE_KINDS = {"results", "guidance", "press_release", "disclosure", "restructuring", "impairment"}

_FIGURE = re.compile(
    r"\$\s?\d|\d(?:\.\d+)?\s?%|\b\d[\d,.]*\s+(?:million|billion|percent|basis\s+points|per\s+share)\b", re.I
)
_KIND_WORDS: dict[str, str] = {
    "results": r"revenue|net\s+income|earnings\s+per\s+share|\bEPS\b|operating\s+(?:income|margin)|"
    r"cash\s+flow|compared\s+(?:to|with)|year[- ]over[- ]year|increase|decrease|record",
    "guidance": r"guidance|outlook|expects?|anticipates?|forecast|target|range\s+of|full[- ]year",
    "acquisition": r"acquir|merger|purchase\s+price|per\s+share\s+in\s+cash|consideration|expected\s+to\s+"
    r"close|closing|divest|sale\s+of|enterprise\s+value|accretive",
    "executive_change": r"appoint|resign|retire|succeed|effective|chief\s+\w+\s+officer|president|"
    r"step\s+down|interim|named",
    "board_change": r"director|board|elected|retire|resign|compensat|award|plan",
    "auditor_change": r"dismiss|engag|appoint|independent\s+registered|disagreements?|audit\s+committee",
    "impairment": r"impairment|charge|write-?down|goodwill|carrying\s+value",
    "restructuring": r"restructuring|workforce|charge|positions|savings|severance|expected\s+to",
    "restatement": r"relied\s+upon|restat|error|misstatement|audit\s+committee|material\s+weakness",
    "split": r"split|for-\w+|stock\s+dividend|record\s+date|shareholders\s+of\s+record|begin\s+trading",
    "financing": r"notes|credit|facility|principal\s+amount|matur|interest|due\s+20\d\d|proceeds",
    "material_agreement": r"agreement|entered\s+into|term|pursuant|parties|effective",
    "capital_return": r"repurchase|dividend|authori[sz]|per\s+share|payable|record\s+date",
    "bankruptcy": r"chapter|petition|court|restructuring|creditors|debtor",
    "legal": r"settle|complaint|court|alleg|investigation|penalt|subpoena",
}
_BOILER = re.compile(
    r"forward-looking|safe\s+harbor|undertakes?\s+no\s+obligation|should\s+not\s+be\s+deemed|"
    r"shall\s+not\s+be\s+deemed|incorporated\s+(?:herein\s+)?by\s+reference|furnished\s+(?:as|herewith|"
    r"pursuant)|attached\s+(?:hereto\s+)?as\s+exhibit|press\s+release\s+is\s+(?:attached|furnished)|"
    r"conference\s+call|webcast|investor\s+relations\s+contact|media\s+contact|for\s+more\s+information|"
    r"non-?GAAP\s+financial\s+measures?\s+(?:are|is|should)|securities\s+exchange\s+act\s+of\s+1934|"
    r"signature|duly\s+authorized|emerging\s+growth\s+company|check\s+the\s+appropriate\s+box|"
    r"©|all\s+rights\s+reserved|cookies",
    re.I,
)
_FRAGMENT = re.compile(r"^\d[\d.,]*%?\s+(?:and|or|of|to|in|from|with)\b")
_SLIDE = re.compile(r"\bslide\s+\d+\b|\bsee\s+note\s+\d+\s+on\b", re.I)
_ITEM = re.compile(r"(?im)^\s*item\s+(\d\.\d\d)\b\.?\s*(.*)$")


_ABBREV = {
    "mr", "ms", "mrs", "dr", "inc", "corp", "co", "ltd", "no", "nos", "u.s", "u.k", "st", "jr", "sr", "vs",
    "approx", "e.g", "i.e", "fig", "est", "messrs", "prof", "gen", "gov", "sen", "rep", "hon", "u.s.a",
    "n.a", "l.p", "l.l.c", "p.l.c", "d.c", "calif", "mass", "conn", "wash", "tex", "fla", "ill", "pa",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
}  # fmt: skip
_END = re.compile(r"[.!?][\"”’)\]]*\s+(?=[\"“‘(\[]?[A-Z0-9$])")


def split_sentences(text: str) -> list[str]:
    """Sentences of one paragraph. A full stop after a title, an initial or a common abbreviation
    ("Mr.", "U.S.", "Inc.", "No.") does not end a sentence."""
    text = re.sub(r"\s+", " ", text or "").strip()
    out, start = [], 0
    for m in _END.finditer(text):
        before = text[start : m.start()].rsplit(" ", 1)[-1].lower().strip('("“‘[')
        if text[m.start()] == "." and (before in _ABBREV or re.fullmatch(r"[a-z]", before)):
            continue
        if text[m.start()] == "." and text[m.end()].isdigit() and re.fullmatch(r"[a-z]{1,5}", before):
            continue  # "Oct. 20", "approx. 3": a short word and a number
        out.append(text[start : m.end()].strip())
        start = m.end()
    if text[start:].strip():
        out.append(text[start:].strip())
    return out


# "34% and Rovuma, Mozambique to 50%, where ...": the end of a sentence cut at a decimal point or a
# line break, starting with a bare number and a joining word
_NUMBER_TAIL = re.compile(
    r"^\$?\d[\d.,]*%?\s+(?:and|or|to|of|in|from|for|with|versus|vs\.?|but|while)\b", re.I
)


def sentences(text: str) -> list[str]:
    """The document's sentences, each as written (whitespace tidied), without boilerplate."""
    out: list[str] = []
    for para in re.split(r"\n\s*\n", text or ""):
        for s in split_sentences(para):
            s = re.sub(r"\s+", " ", s).strip()
            words = s.split()
            if len(words) < 6 or len(s) > 900 or _BOILER.search(s):
                continue
            if s[0].islower() or _FRAGMENT.match(s) or _NUMBER_TAIL.match(s):
                continue  # the tail of a sentence broken across lines in the source
            if sum(c.isalpha() for c in s) < 0.5 * len(s):
                continue  # a row of numbers that survived as text
            if sum(any(c.isdigit() for c in w) for w in words) > 0.35 * len(words) or _SLIDE.search(s):
                continue  # a slide's or a table's cells run together, not a sentence
            if s not in out:
                out.append(s)
    return out


def key_sentences(text: str, kind: str = "", n: int = MAX_SENTENCES) -> list[str]:
    """Up to ``n`` sentences of ``text``, unchanged apart from a cut at :data:`MAX_CHARS` (marked with an
    ellipsis), in document order. [] when the text has no usable sentence."""
    all_s = sentences(text)
    if not all_s:
        return []
    words = re.compile(_KIND_WORDS.get(kind, r"$^"), re.I)
    scored = []
    for i, s in enumerate(all_s):
        score = 3.0 if i == 0 else 2.0 if i < 3 else 1.0 if i < 8 else 0.0
        if _FIGURE.search(s):
            score += 2.0
        score += min(2.0, 1.0 * len(words.findall(s)))
        scored.append((score, -i, i))
    top = sorted(scored, reverse=True)[:n]
    keep = sorted(i for score, _neg, i in top if score > 0 or len(all_s) <= n)
    return [_cut(all_s[i]) for i in keep]


def _cut(s: str) -> str:
    if len(s) <= MAX_CHARS:
        return s
    return s[:MAX_CHARS].rsplit(" ", 1)[0] + " …"


def item_sections(text: str) -> dict[str, str]:
    """An 8-K's own text by item number ("5.02" -> the paragraphs under that item). Item 9.01 (the
    exhibit list) is left out."""
    marks = [(m.start(), m.end(), m.group(1)) for m in _ITEM.finditer(text or "")]
    out: dict[str, str] = {}
    for i, (_start, end, code) in enumerate(marks):
        if code == "9.01":
            continue
        stop = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        body = text[end:stop]
        body = re.split(r"(?im)^\s*signatures?\s*$", body)[0].strip()
        if body and code not in out:
            out[code] = body
    return out


def headline_of(text: str) -> str:
    """A press release's own headline: its first short line that reads like a title ("" when none)."""
    for line in (text or "").split("\n")[:12]:
        line = re.sub(r"\s+", " ", line).strip()
        n = len(line.split())
        if 4 <= n <= 30 and not line.endswith(".") and not _BOILER.search(line) and not _DATELINE.match(line):
            return line
    return ""


_DATELINE = re.compile(
    r"^(?:exhibit\s+99|news\s+release|press\s+release|for\s+immediate\s+release|contacts?:?)", re.I
)


# ------------------------------------------------------------------ tone
def tone(lines: Sequence[str], backend: Any) -> list[dict[str, Any]]:
    """[{label, score}] per sentence from a FinBERT-style backend (``score(texts)`` -> probabilities).
    ``score`` is positive minus negative."""
    out = []
    for probs in backend.score(list(lines)):
        pos, neg = float(probs.get("positive", 0.0)), float(probs.get("negative", 0.0))
        label = "positive" if pos - neg > 0.25 else "negative" if neg - pos > 0.25 else "neutral"
        out.append({"label": label, "score": round(pos - neg, 3)})
    return out


def overall_tone(marks: Sequence[dict[str, Any]]) -> str:
    """ "positive", "negative", "mixed" or "" (nothing worth saying: all neutral, or no marks)."""
    labels = [m.get("label") for m in marks]
    pos, neg = labels.count("positive"), labels.count("negative")
    if pos and neg:
        return "mixed"
    return "positive" if pos else "negative" if neg else ""


__all__ = ["headline_of", "item_sections", "key_sentences", "overall_tone", "sentences", "tone"]
