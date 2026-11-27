"""Answers to the brief's key questions, each drawn from the evidence that bears on that question.

The pool is the draft itself: every labelled sentence the sections drafted (a reported fact, a model
assumption, a consensus figure, a judgment), with its evidence. A question is matched to sentences by its
own words and by what it asks about (the valuation, the Street, guidance, a risk, earnings quality, what
drives the business), so "Can the company deliver its guidance?" gets the guidance sentences and "How
costly is this risk?" the risk's rating and downside. A sentence already used for one question is not
used again for another, so no two questions share an answer. When nothing in the draft bears on a
question, the answer says so instead of borrowing another question's.

Rules about the wording of questions and of the draft, nothing about any company or industry.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.domain.models import ClaimType
from erw.services.report_draft.writer import link_exhibits

NOTHING = (
    "Nothing in the approved stages or the documents read bears on this question directly: it needs your own "
    "answer."
)
_STOP = set(
    "a an the and or of to in on for by with at from as is are was were be been being do does did can could "
    "will would should may might what which who whom whose how why when where whether this that these those "
    "it its it's their they them we our us you your there here than then so if not no any some much many "
    "more most less least very just also into over under about between against per vs via each other own "
    "same such only both all one two three name names named risk's company company's business".split()
)
# what a question asks about: (pattern on the question, section topics that answer it, words to look for)
_TOPICS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        r"\bvalu|\bprice\b|\btarget|multiple|\bworth|impl(?:y|ies|ied)|upside|cheap|expensive|priced|re-?rat",
        ("valuation", "expected_return", "summary"),
        ("target", "multiple", "dcf", "reverse", "implies", "upside", "p/e", "value", "trade", "scenario"),
    ),
    (
        r"street|consensus|broker|sell-?side|differ|variant|market (?:expect|think|believe)",
        ("estimates", "variant", "valuation", "financials"),
        ("street", "consensus", "brokers", "median", "against", "broker"),
    ),
    (
        r"guid|deliver|outlook|forecast|next (?:quarter|year)|meet|achiev",
        ("estimates", "financials"),
        ("guidance", "quarter", "year to date", "within", "range", "forecast", "q4", "q1"),
    ),
    (
        r"\brisks?\b|downside|costly|likely|threat|break|wrong|bear",
        ("risks", "downside", "premortem", "exit"),
        ("probability", "impact", "downside", "mitigation", "case"),
    ),
    (
        r"earnings|clean|repeatable|quality|accounting|one-?off|adjust|non-?gaap|cash conversion|restat",
        ("estimates", "financials", "kpis"),
        ("gaap", "non-gaap", "adjustments", "conversion", "free cash flow", "net income", "flags", "eps"),
    ),
    (
        r"durab|moat|competit|drive|driver|sustain|position|advantage|share|pricing power",
        ("business", "industry", "thesis"),
        ("model", "competitors", "drivers", "margin", "segment", "peers", "compete", "customers"),
    ),
    (
        r"\bgrow|growth|expan|accelerat|slow",
        ("estimates", "business", "thesis", "financials"),
        ("growth", "compound", "cagr", "forecast", "accelerates", "slows"),
    ),
    (
        r"margin|cost|profitab|leverage|opex|expense",
        ("estimates", "financials", "business"),
        ("margin", "operating", "gross", "expenses", "cost"),
    ),
    (
        r"balance sheet|capital|liquidity|debt|leverage|buyback|dividend|cash",
        ("financials", "estimates", "business"),
        ("cash", "debt", "repurchased", "dividends", "equity", "net cash", "capital"),
    ),
    (
        r"catalyst|event|when|timing|re-?rate",
        ("catalysts",),
        ("results", "expected", "meeting", "date"),
    ),
)
# sentences about how the report is made, not about the company: never an answer
_GENERIC = re.compile(
    r"rating bands|company-specific risks to the target|rated 1 to 5 by rule|^In the model:|^Mitigation:|"
    r"not mixed in any one comparison|following the brokers' basis|^The investment case|^Our case for|"
    r"^We see \d|^Probability \d of 5|"  # a risk's rating, cut off from the risk it rates
    r"^(?:It|They|These|This|Those|Weighted by \w+ they)\b",  # leans on the sentence before it
    re.I,
)
# a question about a named risk: "How likely and how costly is the risk UBS names: “...”?"
_RISK_FRAME = re.compile(r"\bhow (?:likely|costly|probable|severe)\b|\bprobability\b|\bimpact\b", re.I)
_QUOTED = re.compile(r"[“\"]([^”\"]{12,})[”\"]")
# our own price target and its basis: the base case, not an answer to how likely or costly a risk is
_TARGET = re.compile(
    r"\bprice target\b|\btarget (?:rests|multiple|uses|is set)\b|\bour \$[\d,.]+ target\b|"
    r"\bset the\b.*\btarget\b",
    re.I,
)
_ORDER = {
    ClaimType.ANALYST_JUDGMENT.value: 0,
    ClaimType.ANALYST_ASSUMPTION.value: 1,
    ClaimType.CONSENSUS.value: 2,
    ClaimType.GUIDANCE.value: 3,
    ClaimType.REPORTED_FACT.value: 4,
}


@dataclass
class Answer:
    text: str
    claim_type: str
    claims: list[dict[str, Any]] = field(default_factory=list)  # the draft sentences it is built from

    @property
    def found(self) -> bool:
        return bool(self.claims)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9/'-]*", text.lower()) if w not in _STOP and len(w) > 1}


@dataclass
class Answerer:
    """Answers key questions from a draft's sections, never using one sentence for two questions."""

    sections: list[Any]  # DraftSection
    names: list[str] = field(default_factory=list)  # the company's names, not evidence of relevance
    used: set[str] = field(default_factory=set)

    def pool(self) -> list[tuple[str, dict[str, Any]]]:
        out, seen = [], set()
        for s in self.sections:
            if s.topic in ("disclosures",):
                continue
            for cl in s.claims:
                text = link_exhibits(str(cl.get("text") or ""), {}).strip()
                if len(text) < 25 or text in seen or text.endswith(":"):
                    continue
                seen.add(text)
                out.append((s.topic, {**cl, "text": text}))
        return out

    def answer(self, question: str, limit: int = 3) -> Answer:
        q = question.lower()
        own = {w.lower() for n in self.names for w in n.split()}
        qw = _words(q) - own
        # a quoted risk ("... names: “Valuation: at 8x ... downside if ARR growth slows”"): the question's own
        # words say what it asks (how likely, how costly); the quote only adds what the risk is about
        quoted = _QUOTED.search(question)
        frame = (q[: quoted.start()] + " " + q[quoted.end() :]) if quoted else q
        about = quoted.group(1).lower() if quoted else ""
        named_risk = bool(quoted) and bool(_RISK_FRAME.search(frame))
        # what the question asks about, in the order it asks (its first subject counts most)
        found = sorted(
            ((m.start(), secs, words) for pat, secs, words in _TOPICS if (m := re.search(pat, frame))),
            key=lambda x: x[0],
        )
        found += [
            (len(frame) + m.start(), secs, words)
            for pat, secs, words in _TOPICS
            if (m := re.search(pat, about)) and all(secs != f[1] for f in found)
        ]
        bonus: dict[str, float] = {}
        cues: dict[str, float] = {}
        for k, (_pos, secs, words) in enumerate(found):
            for j, t in enumerate(secs):
                bonus.setdefault(t, max(1.0, 4.0 - k - 0.5 * j))
            for c in words:
                cues.setdefault(c, 1.5 if k == 0 else 1.0)
        scored = []
        for i, (topic, cl) in enumerate(self.pool()):
            text = cl["text"]
            if text in self.used or _GENERIC.search(text) or (named_risk and _TARGET.search(text)):
                continue
            low = text.lower()
            hit = len(qw & (_words(text) - own))
            cue = min(sum(v for c, v in cues.items() if c in low), 4.0)
            tb = bonus.get(topic, 0.0)
            if not tb and hit < 2:
                continue  # not where the question's subject is drafted, and barely its words
            if not hit and not cue:
                continue
            score = hit + cue + tb + (0.5 if re.search(r"\d", text) else 0.0)
            scored.append((score, -i, topic, cl))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        best = [x for x in scored if x[0] >= 3.0]
        picked: list[dict[str, Any]] = []
        figures: list[set[str]] = []
        for score, _i, _topic, cl in best:
            if len(picked) >= limit or (picked and score < best[0][0] * 0.5):
                break
            nums = set(re.findall(r"\d[\d,.]*%?", cl["text"]))
            if nums and any(nums <= f for f in figures):
                continue  # the same figures said again in other words
            picked.append(cl)
            figures.append(nums)
        if not picked:
            return Answer(NOTHING, ClaimType.ANALYST_JUDGMENT.value)
        self.used |= {cl["text"] for cl in picked}
        kind = min((str(cl.get("claim_type") or "") for cl in picked), key=lambda k: _ORDER.get(k, 0))
        return Answer(" ".join(cl["text"] for cl in picked), kind, picked)
