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
    r"full[- ]year|fiscal (20)?\d\d|reaffirm|raise[sd]?|lower(ed|ing)|headwind|tailwind)\b",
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
            _limit_threads()
            self._pipe = pipeline(
                "text-classification",
                model=self.model_id,
                top_k=None,
                truncation=True,
                max_length=512,
                device=-1,  # CPU: the laptop this runs on has no usable GPU memory to spare
            )
        return self._pipe

    def unload(self) -> None:
        """Drop the model from memory (about 0.5 GB). It is loaded again on the next use."""
        self._pipe = None
        import gc

        gc.collect()

    def score(self, texts: Sequence[str]) -> list[dict[str, float]]:
        if not texts:
            return []
        raw = self._pipeline()(list(texts), batch_size=self.batch_size)
        return [{d["label"].lower(): float(d["score"]) for d in row} for row in raw]

    def attribute(self, text: str, steps: int = 24) -> list[tuple[str, float]]:
        """Integrated gradients of tone (P(pos) - P(neg)) with respect to the input embeddings, from a
        [PAD] baseline, summed per word. Each word's value is its share of the tone; they add up to
        roughly tone(text) - tone(baseline), so words that repeat one idea each get credit."""
        import torch

        pipe = self._pipeline()
        model, tok = pipe.model, pipe.tokenizer
        labels = {v.lower(): int(k) for k, v in model.config.id2label.items()}
        enc = tok(text, return_tensors="pt", truncation=True, max_length=512)
        emb_layer = model.get_input_embeddings()
        with torch.no_grad():
            emb = emb_layer(enc["input_ids"])
            base_ids = enc["input_ids"].clone()
            special = torch.tensor(
                tok.get_special_tokens_mask(enc["input_ids"][0].tolist(), already_has_special_tokens=True)
            ).bool()
            base_ids[0, ~special] = tok.pad_token_id
            base = emb_layer(base_ids)
        alphas = torch.linspace(1.0 / steps, 1.0, steps).view(-1, 1, 1)
        path = (base + alphas * (emb - base)).detach().requires_grad_(True)
        mask = enc["attention_mask"].expand(steps, -1)
        probs = torch.softmax(model(inputs_embeds=path, attention_mask=mask).logits, dim=-1)
        tone = probs[:, labels["positive"]] - probs[:, labels["negative"]]
        (grads,) = torch.autograd.grad(tone.sum(), path)
        token_attr = ((emb - base) * grads.mean(dim=0, keepdim=True)).sum(-1)[0].detach()
        words: dict[int, float] = {}
        for i, wid in enumerate(enc.word_ids(0)):
            if wid is not None:
                words[wid] = words.get(wid, 0.0) + float(token_attr[i])
        out = []
        for wid, value in words.items():
            start, end = enc.word_to_chars(0, wid)
            out.append((text[start:end], value))
        return out


def _limit_threads() -> None:
    """Leave half the cores to the app and the browser while a call is scored (``ERW_FINBERT_THREADS``
    overrides; at most four by default)."""
    try:
        import torch

        wanted = int(os.environ.get("ERW_FINBERT_THREADS") or min(4, max(1, (os.cpu_count() or 2) // 2)))
        torch.set_num_threads(max(1, wanted))
    except Exception:  # noqa: BLE001 - a tuning step only
        pass


@lru_cache(maxsize=1)
def default_backend() -> SentimentBackend:
    """The model the app scores with. It runs in a child process that is stopped when idle, so the
    server never holds torch or the model (:mod:`erw.nlp.finbert_worker`); ``ERW_FINBERT_INPROCESS=1``
    loads it in this process instead, as before."""
    if os.environ.get("ERW_FINBERT_INPROCESS") == "1":
        return FinBertBackend()
    from erw.nlp.finbert_worker import WorkerBackend

    return WorkerBackend()


def available() -> bool:
    """True when torch and transformers are installed (the model itself may still need downloading).

    Asked without importing them: the page layout calls this, and importing torch and transformers
    costs the server about 175 MB it then never gives back (docs/perf/memory.md)."""
    from importlib.util import find_spec

    try:
        return find_spec("torch") is not None and find_spec("transformers") is not None
    except (ImportError, ValueError):
        return False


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
    # words that moved the score most (see ``explain``): [{"word", "impact"}], impact on tone
    drivers: list[dict[str, Any]] = Field(default_factory=list)

    def quote(self) -> dict[str, Any]:
        return {
            "speaker": self.speaker,
            "role": self.role,
            "section": self.section,
            "text": self.text,
            "label": self.label,
            "tone": round(self.tone, 3),
            "drivers": self.drivers,
            "why": why(self.label, self.drivers),
        }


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

    def summary(self, quotes: int = 5) -> dict[str, Any]:
        """Record saved in the stage payload: everything the call-detail view shows, without the full
        sentence list. ``by_section`` (name -> tone) is kept for ``compare``; ``sections`` adds counts
        and shares."""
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
            "sections": [_group_dict(g) for g in self.by_section],
            "outlook": _group_dict(self.outlook) if self.outlook else None,
            "by_speaker": [_group_dict(g) for g in self.by_speaker],
            "most_negative": [s.quote() for s in self.most_negative[:quotes]],
            "most_positive": [s.quote() for s in self.most_positive[:quotes]],
            "claim_type": "ai_generated",
        }


def _group_dict(g: GroupTone) -> dict[str, Any]:
    return {
        "name": g.name,
        "speaker": g.name,  # older readers of by_speaker use "speaker"
        "role": g.role,
        "sentences": g.sentences,
        "tone": round(g.tone, 3),
        "shares": {
            "positive": round(g.positive_share, 3),
            "neutral": round(g.neutral_share, 3),
            "negative": round(g.negative_share, 3),
        },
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


# ------------------------------------------------------------------ why: word-level explanation
_HAS_LETTER = re.compile(r"[A-Za-z]")
# Function words are kept in the model input but never shown as reasons.
_STOPWORDS = frozenset(
    "a an the and or but nor so yet of to in on at by for from with as into onto than then that this these "
    "those it its is are was were be been being we our us you your they their i me my he she his her "
    "because about also again just very there here which who whom what when where while if do does did "
    "has have had will would can could should may might must not no".split()
)
_EDGE_PUNCT = "\"'“”‘’()[]{}.,;:!?"


def explain(
    texts: Sequence[str],
    backend: SentimentBackend,
    *,
    top: int = 4,
    min_impact: float = 0.05,
    max_words: int = 60,
) -> list[list[dict[str, Any]]]:
    """For each sentence, the words that drive its score, by occlusion: the sentence is re-scored with
    each word left out, and a word's ``impact`` is how much the tone (P(pos) - P(neg)) falls when it is
    removed. Positive impact pushed the sentence toward positive, negative impact toward negative.

    Only words pushing in the direction of the sentence's overall tone are returned, strongest first.
    This explains the model's reading; it is not a judgement about the business."""
    texts = list(texts)
    if not texts:
        return []
    attribute = getattr(backend, "attribute", None)
    if callable(attribute):
        return [_top_drivers(attribute(t), top=top) for t in texts]
    variants: list[str] = []
    where: list[tuple[int, str]] = []
    for ti, text in enumerate(texts):
        words = text.split()
        for wi, word in enumerate(words[:max_words]):
            if _HAS_LETTER.search(word) and word.strip(_EDGE_PUNCT).lower() not in _STOPWORDS:
                variants.append(" ".join(words[:wi] + words[wi + 1 :]))
                where.append((ti, word.strip(_EDGE_PUNCT)))
    base = [p.get("positive", 0.0) - p.get("negative", 0.0) for p in backend.score(texts)]
    found: list[dict[str, float]] = [{} for _ in texts]
    for (ti, word), p in zip(where, backend.score(variants), strict=True):
        impact = base[ti] - (p.get("positive", 0.0) - p.get("negative", 0.0))
        if abs(impact) > abs(found[ti].get(word, 0.0)):
            found[ti][word] = impact
    out = []
    for ti, impacts in enumerate(found):
        sign = 1 if base[ti] >= 0 else -1
        ranked = sorted(
            (item for item in impacts.items() if item[1] * sign >= min_impact),
            key=lambda item: abs(item[1]),
            reverse=True,
        )[:top]
        out.append([{"word": w, "impact": round(v, 3)} for w, v in ranked])
    return out


def _top_drivers(attrs: list[tuple[str, float]], *, top: int = 4, rel: float = 0.15) -> list[dict[str, Any]]:
    """Strongest words pushing the same way as the sentence's total attribution."""
    words = [(w.strip(_EDGE_PUNCT), v) for w, v in attrs if _HAS_LETTER.search(w)]
    words = [(w, v) for w, v in words if w.lower() not in _STOPWORDS]
    if not words:
        return []
    total = sum(v for _, v in words)
    sign = 1 if total >= 0 else -1
    strongest = max(abs(v) for _, v in words)
    merged: dict[str, float] = {}
    for w, v in words:
        if v * sign > 0 and abs(v) >= rel * strongest:
            merged[w] = merged.get(w, 0.0) + v
    ranked = sorted(merged.items(), key=lambda item: abs(item[1]), reverse=True)[:top]
    return [{"word": w, "impact": round(v, 3)} for w, v in ranked]


def why(label: str, drivers: list[dict[str, Any]]) -> str:
    """One plain sentence on what drove a sentence's score."""
    if not drivers:
        return f"Read as {label}; no single word moved the score much (the whole phrasing did)."
    words = ", ".join(f"“{d['word']}”" for d in drivers[:3])
    return f"Read as {label} mainly because of {words}."


def analyze(
    text: str,
    backend: SentimentBackend | None = None,
    *,
    source: str = "",
    top: int = 5,
    max_speakers: int = 10,
    explain_quotes: bool = True,
) -> TranscriptSentiment:
    """Score every sentence of a transcript and summarise tone overall, by section and by speaker.

    With ``explain_quotes`` the most positive and negative sentences also get their driving words
    (``explain``), at the cost of re-scoring each of those sentences once per word."""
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
    most_negative = [s for s in ranked[:top] if s.label == "negative"]
    most_positive = [s for s in reversed(ranked[-top:]) if s.label == "positive"]
    if explain_quotes:
        quoted = {s.index: s for s in [*most_negative, *most_positive]}
        for s, drivers in zip(
            quoted.values(), explain([s.text for s in quoted.values()], backend), strict=True
        ):
            s.drivers = drivers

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
        most_negative=most_negative,
        most_positive=most_positive,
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
