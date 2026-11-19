"""Earnings-call sentiment with FinBERT (Araci 2019; model ``ProsusAI/finbert`` on Hugging Face).

FinBERT is BERT further trained on financial text and fine-tuned on the Financial PhraseBank. For
each sentence it returns probabilities for positive, negative and neutral. Here a sentence's
**tone** is ``P(positive) - P(negative)``, from -1 to +1, and a group's tone is the mean over its
sentences. Neutral sentences pull a group's tone toward zero, which is what an analyst wants: a call
that is mostly factual reads as near-neutral.

The model runs locally on CPU (no API key, nothing leaves the machine). It downloads once (about
440 MB) into the Hugging Face cache on first use. ``ERW_FINBERT_MODEL`` swaps in another model with
the same three labels (e.g. ``yiyanghkust/finbert-tone``).

Output is AI-generated (claim type ``ai_generated``): it enters a stage only as a proposal the analyst
accepts, edits or rejects.
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from functools import lru_cache
from typing import Any, Protocol

from pydantic import BaseModel, Field

from erw.nlp.transcript import PREPARED, QA, Sentence, sentences

LABELS = ("positive", "negative", "neutral")
DEFAULT_MODEL = "ProsusAI/finbert"
OUTLOOK = re.compile(
    r"\b(guidance|outlook|expect|expects|expected|anticipate|forecast|going forward|next (quarter|year)|"
    r"full[- ]year|fiscal (20)?\d\d|reaffirm|raise[sd]?|lower(ed|ing)?|headwind|tailwind)\b",
    re.I,
)


class SentimentBackend(Protocol):
    model_id: str

    def score(self, texts: Sequence[str]) -> list[dict[str, float]]:
        """One {positive, negative, neutral} probability dict per text."""
        ...


class FinBertBackend:
    """Hugging Face ``transformers`` pipeline, loaded on first use."""

    def __init__(self, model_id: str | None = None, batch_size: int = 16) -> None:
        self.model_id = model_id or os.environ.get("ERW_FINBERT_MODEL", DEFAULT_MODEL)
        self.batch_size = batch_size
        self._pipe: Any = None

    def _pipeline(self) -> Any:
        if self._pipe is None:
            try:
                from transformers import pipeline
            except ImportError as exc:  # pragma: no cover - depends on the environment
                raise RuntimeError(
                    "FinBERT needs the 'sentiment' dependency group: run `uv sync` in the repo."
                ) from exc
            self._pipe = pipeline(
                "text-classification", model=self.model_id, top_k=None, truncation=True, max_length=512
            )
        return self._pipe

    def score(self, texts: Sequence[str]) -> list[dict[str, float]]:
        if not texts:
            return []
        raw = self._pipeline()(list(texts), batch_size=self.batch_size)
        return [{d["label"].lower(): float(d["score"]) for d in row} for row in raw]


@lru_cache(maxsize=1)
def default_backend() -> FinBertBackend:
    return FinBertBackend()


def available() -> bool:
    """True when torch and transformers are installed (the model itself may still need downloading)."""
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except ImportError:
        return False
    return True


# ------------------------------------------------------------------ results
class ScoredSentence(BaseModel):
    index: int
    speaker: str
    role: str = ""
    section: str
    text: str
    label: str
    positive: float
    negative: float
    neutral: float
    tone: float  # positive - negative
    outlook: bool = False  # mentions guidance / outlook language


class GroupTone(BaseModel):
    name: str
    role: str = ""
    sentences: int
    tone: float
    positive_share: float
    negative_share: float
    neutral_share: float


class TranscriptSentiment(BaseModel):
    source: str = ""
    model_id: str
    sentences: int
    tone: float
    positive_share: float
    negative_share: float
    neutral_share: float
    by_section: list[GroupTone] = Field(default_factory=list)
    by_speaker: list[GroupTone] = Field(default_factory=list)
    outlook: GroupTone | None = None
    most_positive: list[ScoredSentence] = Field(default_factory=list)
    most_negative: list[ScoredSentence] = Field(default_factory=list)
    scored: list[ScoredSentence] = Field(default_factory=list)

    def summary(self, quotes: int = 3) -> dict[str, Any]:
        """Compact record for the Stage 2 payload (no full sentence list)."""
        return {
            "source": self.source,
            "model": self.model_id,
            "sentences": self.sentences,
            "tone": round(self.tone, 3),
            "shares": {
                "positive": round(self.positive_share, 3),
                "neutral": round(self.neutral_share, 3),
                "negative": round(self.negative_share, 3),
            },
            "by_section": {g.name: round(g.tone, 3) for g in self.by_section},
            "outlook_tone": round(self.outlook.tone, 3) if self.outlook else None,
            "by_speaker": [
                {"speaker": g.name, "role": g.role, "sentences": g.sentences, "tone": round(g.tone, 3)}
                for g in self.by_speaker
            ],
            "most_negative": [{"speaker": s.speaker, "text": s.text} for s in self.most_negative[:quotes]],
            "most_positive": [{"speaker": s.speaker, "text": s.text} for s in self.most_positive[:quotes]],
            "claim_type": "ai_generated",
        }


def _group(name: str, items: list[ScoredSentence], role: str = "") -> GroupTone:
    n = len(items)
    return GroupTone(
        name=name,
        role=role,
        sentences=n,
        tone=sum(s.tone for s in items) / n if n else 0.0,
        positive_share=sum(s.label == "positive" for s in items) / n if n else 0.0,
        negative_share=sum(s.label == "negative" for s in items) / n if n else 0.0,
        neutral_share=sum(s.label == "neutral" for s in items) / n if n else 0.0,
    )


def score_sentences(items: Iterable[Sentence], backend: SentimentBackend) -> list[ScoredSentence]:
    items = list(items)
    probs = backend.score([s.text for s in items])
    out = []
    for s, p in zip(items, probs, strict=True):
        pos, neg, neu = (p.get(k, 0.0) for k in LABELS)
        label = max(LABELS, key=lambda k: p.get(k, 0.0))
        out.append(
            ScoredSentence(
                index=s.index,
                speaker=s.speaker,
                role=s.role,
                section=s.section,
                text=s.text,
                label=label,
                positive=pos,
                negative=neg,
                neutral=neu,
                tone=pos - neg,
                outlook=bool(OUTLOOK.search(s.text)),
            )
        )
    return out


def analyze(
    text: str,
    backend: SentimentBackend | None = None,
    *,
    source: str = "",
    top: int = 5,
    max_speakers: int = 10,
) -> TranscriptSentiment:
    """Score every sentence of a transcript and summarise tone overall, by section and by speaker."""
    backend = backend or default_backend()
    scored = score_sentences(sentences(text), backend)
    if not scored:
        raise ValueError("No scorable sentences found. Paste the transcript text (not a link).")
    overall = _group("All", scored)

    sections = [
        _group(name, [s for s in scored if s.section == key])
        for key, name in ((PREPARED, "Prepared remarks"), (QA, "Q&A"))
    ]
    speakers: dict[str, list[ScoredSentence]] = defaultdict(list)
    roles: dict[str, str] = {}
    for s in scored:
        speakers[s.speaker].append(s)
        roles.setdefault(s.speaker, s.role)
    by_speaker = sorted(
        (_group(name, items, roles[name]) for name, items in speakers.items()),
        key=lambda g: g.sentences,
        reverse=True,
    )[:max_speakers]
    outlook_items = [s for s in scored if s.outlook]
    ranked = sorted(scored, key=lambda s: s.tone)

    return TranscriptSentiment(
        source=source,
        model_id=backend.model_id,
        sentences=overall.sentences,
        tone=overall.tone,
        positive_share=overall.positive_share,
        negative_share=overall.negative_share,
        neutral_share=overall.neutral_share,
        by_section=[g for g in sections if g.sentences],
        by_speaker=by_speaker,
        outlook=_group("Outlook language", outlook_items) if outlook_items else None,
        most_negative=[s for s in ranked[:top] if s.label == "negative"],
        most_positive=[s for s in reversed(ranked[-top:]) if s.label == "positive"],
        scored=scored,
    )


def read_pdf_text(data: bytes) -> str:
    """Text of a PDF transcript (needs ``pypdf``, in the sentiment group)."""
    from io import BytesIO

    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(data)).pages)


# ------------------------------------------------------------------ call-over-call comparison
COMPARE_METRICS: list[tuple[str, str]] = [
    ("Net tone", "tone"),
    ("Prepared remarks", "by_section.Prepared remarks"),
    ("Q&A", "by_section.Q&A"),
    ("Outlook language", "outlook_tone"),
    ("Negative share", "shares.negative"),
]


def _get(summary: dict[str, Any], path: str) -> float | None:
    node: Any = summary
    for key in path.split(".", 1) if path.startswith(("by_section.", "shares.")) else [path]:
        node = node.get(key) if isinstance(node, dict) else None
    return float(node) if isinstance(node, int | float) else None


def compare(now: dict[str, Any], prev: dict[str, Any]) -> list[dict[str, Any]]:
    """Metric-by-metric change between two ``TranscriptSentiment.summary()`` records (now - prev).

    For every metric a higher value reads as more positive, except ``Negative share``."""
    rows = []
    for label, path in COMPARE_METRICS:
        a, b = _get(prev, path), _get(now, path)
        rows.append(
            {
                "metric": label,
                "previous": a,
                "current": b,
                "change": None if a is None or b is None else b - a,
                "higher_is_better": path != "shares.negative",
            }
        )
    return rows
