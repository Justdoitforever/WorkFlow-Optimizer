"""Sentence-level writing for the drafting engine: every sentence carries its claim type and evidence.

A :class:`Writer` collects a section's Markdown one sentence (or bullet, or table) at a time. Each
sentence it is given becomes a claim in the Stage 6 payload's shape (``text``, ``claim_type``,
``evidence_ids``, ``object_refs``), so the editor highlights what is a reported fact, consensus,
guidance, an assumption from the approved model, or a judgment drafted for the analyst to own.

Evidence:

* ``refs``: approved stage outputs (``stage3:<output id>``; :class:`Refs` maps a stage number to it);
* ``urls``: a filing on SEC EDGAR, with a text fragment that opens the page at the quoted sentence;
* ``docs``: an uploaded document as ``"<doc id> p.<page>"`` (the run's document store).

Formatting helpers keep numbers in the units the report checks read (``$1,234m``, ``12.3%``,
``$45.67``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.domain.models import ClaimType

FACT = ClaimType.REPORTED_FACT.value
CONSENSUS = ClaimType.CONSENSUS.value
GUIDANCE = ClaimType.GUIDANCE.value
ASSUMPTION = ClaimType.ANALYST_ASSUMPTION.value
JUDGMENT = ClaimType.ANALYST_JUDGMENT.value
# A table caption that says where its figures come from ("History is from the approved Stage 3 ..."): not a
# claim about the company, so it is shown as a source line and carries no label (dress rehearsal 2: such
# sentences were labelled reported fact).
SOURCE = "source"


@dataclass
class Refs:
    """Stage number -> evidence ref of its approved output (``stage5:out_...``)."""

    by_stage: dict[int, str] = field(default_factory=dict)

    def __call__(self, *stages: int) -> list[str]:
        keys = {1: "brief", 2: "business", 3: "history", 4: "forecast", 5: "valuation"}
        return [self.by_stage.get(n) or f"stage{n}:{keys.get(n, 'output')}" for n in stages]


@dataclass
class Writer:
    """Builds one section: paragraphs of sentences, bullets and tables, and the claims behind them."""

    blocks: list[str] = field(default_factory=list)
    claims: list[dict[str, Any]] = field(default_factory=list)
    _para: list[str] = field(default_factory=list)

    def say(
        self,
        text: str,
        kind: str = FACT,
        refs: list[str] | None = None,
        urls: list[str] | None = None,
        docs: list[str] | None = None,
    ) -> Writer:
        """Add a sentence to the current paragraph, tagged with its claim type and evidence."""
        # one fiscal-year style in everything the engine writes: text copied from the model's own notes
        # ("FY2027E is set by the quarters reported so far") is put in the report's style here
        text = fiscal_years(clean(text))
        if not text:
            return self
        text = _stop(text)
        self._para.append(text)
        self._claim(text, kind, refs, urls, docs)
        return self

    def bullet(
        self,
        text: str,
        kind: str = FACT,
        refs: list[str] | None = None,
        urls: list[str] | None = None,
        docs: list[str] | None = None,
    ) -> Writer:
        self.end()
        text = fiscal_years(clean(text))
        if text:
            text = _stop(text)
            self.blocks.append(f"- {text}")
            self._claim(_plain(text), kind, refs, urls, docs)
        return self

    def lead(self, label: str) -> Writer:
        """A bold run-in heading for the next paragraph ("**Margins.**")."""
        self.end()
        self._para.append(f"**{label.rstrip('.')}.**")
        return self

    def table(
        self,
        rows: list[list[str]],
        caption: str = "",
        kind: str = FACT,
        refs: list[str] | None = None,
        urls: list[str] | None = None,
        docs: list[str] | None = None,
    ) -> Writer:
        """A Markdown table (first row is the header) and, optionally, its sourced caption sentence."""
        self.end()
        if len(rows) < 2:
            return self
        rows = [[fiscal_years(str(cell)) for cell in r] for r in rows]  # the report's one year style
        width = len(rows[0])
        lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
        lines += ["| " + " | ".join((r + [""] * width)[:width]) + " |" for r in rows[1:]]
        self.blocks.append("\n".join(lines))
        if caption and kind == SOURCE:
            text = clean(caption)
            if text:
                self.blocks.append(f"_Source: {_stop(text)}_")
        elif caption:
            self.say(caption, kind, refs, urls, docs)
            self.end()
        return self

    def cite(self, *charts: str) -> Writer:
        """Refer the current paragraph's last sentence (else the last bullet) to the exhibits that show its
        figures: ``w.cite("revenue", "margins")`` puts "(Exhibit 6, Exhibit 7)" before the sentence's full
        stop. Each chart key (or key prefix ending in ``_``, such as ``"segments_"``) is a marker,
        ``[[chart:revenue]]``, that :func:`link_exhibits` turns into the exhibit's tag (``[[ex_..]]``, which
        every rendering prints as "Exhibit N" in the report's live numbering) or drops when the report has
        no such exhibit. The sentence's claim gets the same text, so it keeps its label and evidence."""
        charts = tuple(dict.fromkeys(c for c in charts if c))
        if not charts or not self.claims:
            return self
        mark = " (" + ", ".join(f"[[chart:{c}]]" for c in charts) + ")"
        last = self.claims[-1]["text"]
        if self._para and self._para[-1] == last:
            self._para[-1] = _before_stop(last, mark)
        elif self.blocks and self.blocks[-1] == f"- {last}":
            self.blocks[-1] = f"- {_before_stop(last, mark)}"
        else:
            return self
        self.claims[-1]["text"] = _before_stop(last, mark)
        return self

    def note(self, text: str) -> Writer:
        """A note to the analyst inside the current paragraph (in italics): what was not found or could
        not be read. Not a claim about the company, so it carries no label."""
        text = fiscal_years(clean(text))
        if text:
            self._para.append(f"_{_stop(text)}_")
        return self

    def raw(self, text: str) -> Writer:
        """Text that is not a claim (a note to the analyst about what could not be read)."""
        self.end()
        if text.strip():
            self.blocks.append(text.strip())
        return self

    def end(self) -> Writer:
        if self._para:
            self.blocks.append(" ".join(self._para))
            self._para = []
        return self

    def body(self) -> str:
        self.end()
        return "\n\n".join(b for b in self.blocks if b.strip())

    def words(self) -> int:
        return len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'%./-]*", self.body()))

    def _claim(
        self,
        text: str,
        kind: str,
        refs: list[str] | None,
        urls: list[str] | None,
        docs: list[str] | None,
    ) -> None:
        sentence = " ".join(_plain(text).split())
        if not sentence:
            return
        self.claims.append(
            {
                "text": sentence,
                "claim_type": kind,
                # a document is cited by its id (the store's key); the page is in the text where it matters
                "evidence_ids": _uniq([*(urls or []), *(d.split(" ", 1)[0] for d in docs or [])]),
                "object_refs": _uniq(list(refs or [])),
            }
        )


def _stop(text: str) -> str:
    """End a sentence with one full stop (none after a quotation that already ends in one)."""
    if text[-1] in ".!?:" or (text[-1] in '”"’)' and len(text) > 1 and text[-2] in ".!?…"):
        return text
    return text + "."


def _before_stop(text: str, mark: str) -> str:
    """``mark`` inserted before the sentence's closing full stop (appended when it has none)."""
    if text.endswith(".") and not text.endswith(".."):
        return text[:-1] + mark + "."
    return text + mark


CHART_MARK = re.compile(r"\[\[chart:([a-z0-9_]+)\]\]")
_MARK_GROUP = re.compile(r" \((\[\[chart:[a-z0-9_]+\]\](?:, \[\[chart:[a-z0-9_]+\]\])*)\)")


def link_exhibits(text: str, chart_ids: dict[str, str]) -> str:
    """Chart markers (:meth:`Writer.cite`) -> exhibit tags. ``chart_ids``: chart key -> exhibit id of the
    report's exhibits (those already in it and those proposed with the draft). A marker ending in ``_``
    matches any chart with that prefix. A marker with no exhibit is dropped, with its brackets when none
    of the group is left, so a drafted sentence never cites an exhibit the report does not have."""

    def one(key: str) -> str:
        if key.endswith("_"):
            key = next((k for k in sorted(chart_ids) if k.startswith(key)), "")
        eid = chart_ids.get(key, "")
        return f"[[{eid}]]" if eid else ""

    def group(m: re.Match[str]) -> str:
        tags = list(dict.fromkeys(t for t in (one(k) for k in CHART_MARK.findall(m.group(1))) if t))
        return f" ({', '.join(tags)})" if tags else ""

    return CHART_MARK.sub("", _MARK_GROUP.sub(group, text or ""))


def _uniq(items: list[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


def _plain(text: str) -> str:
    """Claim text as it appears in the section (bold run-in labels are part of the paragraph)."""
    return text


def clean(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip().lstrip("•●▪◦·").strip()
    text = re.sub(r"\s+([,.;:%])", r"\1", text)
    return text


# ------------------------------------------------------------------ number formats
def money(v: float | None, dp: int = 2) -> str:
    """Per-share dollars: $123.45."""
    return f"${v:,.{dp}f}" if isinstance(v, (int, float)) else "n/a"


def musd(v: float | None) -> str:
    """USD millions as the report checks read them: $23,769m, or $1.2bn style for large sums."""
    if not isinstance(v, (int, float)):
        return "n/a"
    if abs(v) >= 10_000:
        return f"${v / 1000:,.1f}bn"
    return f"${v:,.0f}m"


def _no_negative_zero(v: float, dp: int) -> float:
    """0.0 for a value that rounds to zero, so a tiny negative does not print as "-0.0%"."""
    return 0.0 if round(v, dp) == 0 else v


def pct(v: float | None, dp: int = 1, sign: bool = False) -> str:
    if not isinstance(v, (int, float)):
        return "n/a"
    x = _no_negative_zero(v * 100, dp)
    return f"{x:+.{dp}f}%" if sign else f"{x:.{dp}f}%"


def pts(v: float | None, dp: int = 1) -> str:
    """A difference of two percentages, in percentage points."""
    return f"{_no_negative_zero(v * 100, dp):+.{dp}f} pts" if isinstance(v, (int, float)) else "n/a"


def times(v: float | None, dp: int = 1) -> str:
    return f"{v:.{dp}f}x" if isinstance(v, (int, float)) else "n/a"


def join_names(names: list[str], word: str = "and") -> str:
    names = [n for n in names if n]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + f" {word} " + names[-1]


def year_label(period: str) -> str:
    """'FY2026E' / 'FY 2025-...' / '2025' -> 'FY26E' / 'FY25'."""
    m = re.search(r"(?:FY\s*)?(?:20)?(\d{2})(?!\d)\s*([AE])?", str(period))
    if not m:
        return str(period)
    return f"FY{m.group(1)}{m.group(2) or ''}"


_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_FISCAL = re.compile(r"\b[Ff]iscal(?: [Yy]ear)? (20\d{2})\b(?! (?:and|to|through|-|–))")


def fiscal_years(text: str) -> str:
    """Fiscal years in the report's one style (the templates' ``FY26`` / ``FY26E``): "fiscal 2026",
    "fiscal year 2026" and "FY2026" -> "FY26"; "the first quarter of fiscal 2026" -> "Q1 FY26". Calendar
    years ("in 2026") and ranges ("fiscal 2024 and 2025") are left as written."""

    def quarter(m: re.Match[str]) -> str:
        return f"Q{_ORD[m.group(1).lower()]} FY{m.group(2)[2:]}"

    text = re.sub(
        r"\b(?:the )?(first|second|third|fourth) (?:fiscal )?quarter of (?:fiscal|FY) ?(?:year )?(20\d{2})\b",
        quarter,
        text,
        flags=re.I,
    )
    text = _FISCAL.sub(lambda m: f"FY{m.group(1)[2:]}", text)
    return re.sub(r"\bFY ?20(\d{2})([AE]?)\b", r"FY\1\2", text)


# ------------------------------------------------------------------ prose from filings
_IRREGULAR = {"are": "is", "have": "has", "do": "does", "were": "was", "go": "goes"}
_PAST = set(
    "made paid had did sold built began grew took gave spent bought held kept left led met ran saw sent "
    "set told "
    "won wrote became brought came chose found got knew lost put said cut".split()
)
_NOT_VERBS = {"believe", "expect", "anticipate", "estimate", "intend", "think", "plan"}
_NOT_A_VERB = {"or", "and", "nor", "as", "like", "along", "together", "both", "either", "too"}


def third_person(sentence: str, name: str) -> str:
    """A filing sentence in report prose: "We offer ... our customers" -> "Adobe offers ... its
    customers". Only first-person subjects and possessives are changed; the rest is the filing's words
    (and is cited as such). "We believe" becomes "management believes"."""
    s = clean(sentence)
    short = name or "The company"

    def verb(m: re.Match[str]) -> str:
        lead, adverb, w = m.group(1), m.group(2) or "", m.group(3)
        low = w.lower()
        if low in _NOT_A_VERB:  # "We or our providers", "We and our partners": no verb to conjugate
            return f"{short} {adverb}{w}"
        if low in _NOT_VERBS:
            return f"{'Management' if lead == 'We' else 'management'} {adverb}{_conj(low)}"
        return f"{short} {adverb}{_IRREGULAR.get(low) or _conj(low)}"

    s = re.sub(r"\(\s*[\"“]?(?:the company|we|us|our)\b[^)]{0,60}\)", "", s, flags=re.I)
    s = re.sub(r"\b(We|we) ((?:also|currently|primarily|generally|now) )?([a-z]+)\b", verb, s)
    if re.match(r"\s*We\b", sentence.strip()):
        # "We operate globally and are subject to ..." -> "... and is subject to ..."
        s = re.sub(r"\b(and|but) (are|have|were)\b", lambda m: f"{m.group(1)} {_IRREGULAR[m.group(2)]}", s)
    s = re.sub(r"\bWe\b", short, s)
    s = re.sub(r"\bwe\b", "it", s)
    s = re.sub(r"\bOur\b", "Its", s)
    s = re.sub(r"\bour\b", "its", s)
    s = re.sub(r"\bours\b", "its", s)
    s = re.sub(r"\bus\b", "it", s)
    return fiscal_years(clean(s))


def _conj(v: str) -> str:
    if v in _IRREGULAR:
        return _IRREGULAR[v]
    if v in _PAST or v.endswith("ed"):
        return v
    if v.endswith("s") and not v.endswith("ss"):
        return v  # already third person, or a modal-free plural noun ("We operations"): leave it
    if re.search(r"(?:s|sh|ch|x|z|o)$", v):
        return v + "es"
    if re.search(r"[^aeiou]y$", v):
        return v[:-1] + "ies"
    if v in ("can", "cannot", "may", "will", "could", "might", "must", "should", "would"):
        return v
    return v + "s"


def short_quote(text: str, words: int = 32) -> str:
    """A sentence cut to at most ``words`` words (an ellipsis marks the cut)."""
    parts = clean(text).split(" ")
    out = " ".join(parts[:words]).rstrip(",;:")
    return out + ("…" if len(parts) > words else "")


def fragment_url(url: str, quote: str) -> str:
    """A link that opens ``url`` at ``quote`` (browser text fragment)."""
    from erw.agents.stage2_sources import text_fragment_url

    return text_fragment_url(url, quote) if url else ""
