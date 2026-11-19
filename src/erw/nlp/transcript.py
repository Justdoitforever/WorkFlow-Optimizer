"""Earnings-call transcript parsing: speaker turns, call section, sentences.

Transcripts come from company IR sites, 8-K exhibits or a licensed provider, pasted or uploaded by the
analyst. Formats vary, so parsing is deliberately forgiving:

* a speaker line is a short line such as ``Jane Doe -- Chief Financial Officer``, ``Jane Doe, CFO:`` or
  ``Operator``; text after ``Name:`` on the same line is kept as that speaker's words
* the call switches from ``prepared`` remarks to ``qa`` at a "Question-and-Answer" heading, or at the
  first time the Operator opens the line for questions
* operator housekeeping ("this call is being recorded", "your line is open") is dropped before scoring
"""

from __future__ import annotations

import re
from dataclasses import dataclass

PREPARED = "prepared"
QA = "qa"

_QA_HEADING = re.compile(r"^\s*(question[-\s]*(and|&)[-\s]*answer|q\s*&\s*a)\b", re.I)
_QA_OPERATOR = re.compile(
    r"(first question|open (the|up the) (line|call) for questions|question-and-answer)", re.I
)
_SPEAKER_DASH = re.compile(r"^\s*([A-Z][\w.'’-]*(?:\s+[A-Z][\w.'’-]*){0,4})\s+(?:--|—|–|-)\s+(.{2,80})$")
_SPEAKER_COLON = re.compile(r"^\s*([A-Z][\w.'’-]*(?:\s+[A-Z][\w.'’-]*){0,4})(?:,\s*([^:]{2,60}))?:\s*(.*)$")
_SENTENCE_END = re.compile(r"(?<=[.!?])[\"')\]]?\s+(?=[\"'(\[]?[A-Z0-9$])")
_BOILERPLATE = re.compile(
    r"(being recorded|forward-looking statements|safe harbor|your line is (now )?open|"
    r"please go ahead|press star|\*\s*1|thank you for standing by|that concludes|you may now disconnect|"
    r"next question comes from|our next question|^thank you\.?$|^thanks\.?$)",
    re.I,
)
_NOT_SPEAKERS = {
    "Question",
    "Questions",
    "Answer",
    "Thank",
    "Thanks",
    "Good",
    "Yes",
    "No",
    "So",
    "And",
    "Well",
}


@dataclass(frozen=True)
class Turn:
    speaker: str
    role: str
    section: str
    text: str


@dataclass(frozen=True)
class Sentence:
    index: int
    speaker: str
    role: str
    section: str
    text: str


def _speaker(line: str) -> tuple[str, str, str] | None:
    """(name, role, rest-of-line) when ``line`` opens a speaker turn."""
    stripped = line.strip()
    if stripped.lower() == "operator" or stripped.lower().startswith("operator:"):
        return "Operator", "Operator", stripped.partition(":")[2].strip()
    m = _SPEAKER_DASH.match(stripped)
    if m and len(stripped) <= 120 and not stripped.endswith("."):
        return m.group(1), m.group(2).strip(), ""
    m = _SPEAKER_COLON.match(stripped)
    if m and m.group(1).split()[0] not in _NOT_SPEAKERS:
        return m.group(1), (m.group(2) or "").strip(), m.group(3).strip()
    return None


def parse_turns(text: str) -> list[Turn]:
    """Split a transcript into speaker turns, each tagged prepared or qa."""
    turns: list[Turn] = []
    section = PREPARED
    speaker, role = "Unknown", ""
    buf: list[str] = []

    def flush() -> None:
        body = " ".join(buf).strip()
        if body:
            turns.append(Turn(speaker, role, section, body))
        buf.clear()

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if _QA_HEADING.match(line) and len(line) < 60:
            flush()
            section = QA
            continue
        found = _speaker(line)
        if found:
            flush()
            speaker, role, rest = found
            if rest:
                buf.append(rest)
            continue
        if speaker == "Operator" and _QA_OPERATOR.search(line):
            buf.append(line)
            flush()
            section = QA
            continue
        buf.append(line)
    flush()
    return turns


def split_sentences(text: str) -> list[str]:
    parts = _SENTENCE_END.split(re.sub(r"\s+", " ", text).strip())
    return [p.strip() for p in parts if p.strip()]


def sentences(text: str, min_words: int = 4) -> list[Sentence]:
    """Scorable sentences with speaker and section; operator turns and boilerplate dropped."""
    out: list[Sentence] = []
    turns = parse_turns(text)
    named = any(t.speaker not in ("Unknown", "Operator") for t in turns)
    for turn in turns:
        if turn.speaker == "Operator":
            continue
        if named and turn.speaker == "Unknown" and len(turn.text.split()) < 25:
            continue  # a title or date line above the first speaker
        for s in split_sentences(turn.text):
            if len(s.split()) < min_words or _BOILERPLATE.search(s):
                continue
            out.append(Sentence(len(out), turn.speaker, turn.role, turn.section, s))
    return out
