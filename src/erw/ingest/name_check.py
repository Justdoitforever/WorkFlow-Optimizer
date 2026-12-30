"""Is this text a name? One check for every name the workflow lifts out of running text.

A KPI name read from a sentence ("<measure> was 126%") and a risk title cut from a 10-K heading are both
pieces of somebody else's sentence, and a cut in the wrong place leaves a fragment: "inherently variable at
our customers' discretion", "As of October", "Failure to -scale", "Sales to larger enterprise customers may
involve" (SaaS rehearsal gap 9). A name is a noun phrase; these rules say when a text cannot be one. They
are about English wording only, never about a company or an industry.

``problem(text, kind)`` returns "" for a well-formed name, else the reason in words (shown to the analyst
when a name is dropped). ``kind``: "metric" (a KPI or measure) or "title" (a risk or section title: also no
finite verb, since "X may involve" is a clause). Whether a title was cut before its object ("Failure to
expand [and train its sales force]") only its maker can tell: ``erw.services.report_draft.risks``.

A name that fails is repaired by its caller from the source heading where a rule exists, else it is
dropped and listed: a fragment is never printed.
"""

from __future__ import annotations

import re

MAX_WORDS = 9
# words a name cannot start with: prepositions, conjunctions, pronouns, auxiliaries
_BAD_START = frozenset(
    "as of at in on by for to from with within without and or but nor if when while because that which "
    "than due since during after before through although though whereas where whether there here it this "
    "these those such is are was were be been being has have had may might could would will can shall "
    "should must do does did not no also however therefore thus then so".split()
)
# words a name cannot end with: it would be cut mid-phrase
_BAD_END = frozenset(
    "of to and or the a an in on at by for with from as than that which its their our your his her per "
    "is are was were be been being has have had may might could would will can shall should must do does "
    "did not no into onto upon about over under between among across via versus vs including such any "
    "all each every some other certain many several".split()
)
_PERSON = re.compile(r"\b(?:we|our|ours|us|you|your|i|my)\b", re.I)
# two prepositions that never meet in a name ("Ability of to insure"): what stood between them was cut
_BROKEN_PAIR = re.compile(r"\b(?:of|for|with|from|by) (?:to|of|with|by)\b", re.I)
# finite or modal verbs: a title with one is a clause ("Developers do not continue", "Success depends on")
_FINITE = re.compile(
    r"\b(?:may|might|could|would|will|can|cannot|shall|should|must|do|does|did|is|are|was|were|be|been|"
    r"has|have|had|not|depends|relies|faces|remains|continues|requires|involves|operates)\b",
    re.I,
)
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
    r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DATE_ONLY = re.compile(
    rf"^(?:(?:as of|at|on|in|for|through|ended|ending|the|quarter|year|period|fiscal|month|months|"
    rf"three|six|nine|twelve|{_MONTH}|q[1-4]|fy|\d+(?:st|nd|rd|th)?|,)\s*)+$",
    re.I,
)
# "-ly" words that are not sentence adverbs: periodic adjectives and nouns
_LY_OK = re.compile(
    r"^(?:(?:bi|semi)?-?(?:month|week|year|quarter|hour|night|dai)ly|early|only|family|supply|assembly|"
    r"monopoly|anomaly|italy|july|reply|ally|rally|likely|elderly|costly|timely|hourly)$",
    re.I,
)


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"\s+", text.strip()) if w]


def problem(text: str, kind: str = "metric") -> str:
    """ "" when ``text`` can be a name, else why it cannot."""
    s = str(text or "").strip().strip(".,;:")
    words = _words(s)
    if not words or not re.search(r"[A-Za-z]", s):
        return "it has no words"
    if len(words) > MAX_WORDS:
        return f"it is {len(words)} words long: a sentence, not a name"
    bare = [re.sub(r"^[^\w$%-]+|[^\w$%-]+$", "", w) for w in words]
    for w in bare:
        if w.startswith("-") or (w.endswith("-") and len(w) > 1):
            return f"“{w}” is a piece of a hyphenated word"
    first, last = bare[0].lower(), bare[-1].lower()
    if _DATE_ONLY.match(s):
        return "it is a date, not a name"
    if first in _BAD_START:
        return f"it starts with “{bare[0]}”: the middle of a sentence"
    # "inherently variable ..." is the middle of a sentence; a title may open with one ("Rapidly evolving
    # markets")
    if kind != "title" and first.endswith("ly") and len(first) > 4 and not _LY_OK.match(first):
        return f"it starts with the adverb “{bare[0]}”: the middle of a sentence"
    if last in _BAD_END:
        return f"it ends with “{bare[-1]}”: cut mid-phrase"
    if m := _PERSON.search(s):
        return f"it says “{m.group(0)}”: a piece of the company's own sentence"
    if m := _BROKEN_PAIR.search(s):
        return f"it says “{m.group(0)}”: words were lost from the middle"
    if kind == "title":
        if m := _FINITE.search(s):
            return f"it has the verb “{m.group(0)}”: a clause, not a title"
        if len(words) < 2:
            return "one word is not a title"
    return ""


def well_formed(text: str, kind: str = "metric") -> bool:
    return not problem(text, kind)


__all__ = ["problem", "well_formed"]
