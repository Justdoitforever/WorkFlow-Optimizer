"""Earnings-call tone by section, speaker group and topic, on top of FinBERT sentence scores.

Two steps, kept apart because the first is slow and the second depends on the run:

1. :func:`score` reads one call's material (a transcript, or a press release and prepared remarks) into
   sentences and scores each with FinBERT. The result is a list of plain rows that is cached per company
   and call, so a call is scored once.
2. :func:`summarize` groups those rows: by section (prepared remarks, Q&A, press release), by who spoke
   (management, analysts) and by **topic**. Topics are not a fixed list: they are the run's own Stage 2
   drivers, KPIs, factors and segments plus the industry template's drivers and KPIs
   (:func:`topics_for`). A topic no sentence mentions is listed as not discussed.

FinBERT reads the tone of a sentence's wording. It does not check facts, does not know whether a number
beat expectations, and reads a cautious legal phrase as negative. Everything here is AI-generated
(claim type ``ai_generated``) and is context for the analyst, not a reported fact.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from erw.ingest import earnings_release as er
from erw.nlp import finbert
from erw.nlp import transcript as tr

VERSION = 2  # bump when sentence reading changes: cached scores are redone
LIMITS = (
    "FinBERT scores the tone of each sentence's wording (positive, neutral or negative). It does not "
    "check facts, does not know whether a result beat expectations, and can read cautious or legal "
    "phrasing as negative. Use it to see where the language changed, then check the numbers."
)
MANAGEMENT, ANALYSTS, COMPANY = "Management", "Analysts", "Company (written)"
SECTION_LABEL = {
    tr.PREPARED: "Prepared remarks",
    tr.QA: "Q&A",
    er.RELEASE: "Press release",
    er.REMARKS: "Prepared remarks",
}
_EXEC = re.compile(
    r"(chief|officer|president|\bceo\b|\bcfo\b|\bcoo\b|\bcto\b|chair|founder|treasurer|controller|"
    r"investor relations|\bvp\b|head of|general counsel|managing director of)",
    re.I,
)
_ANALYST = re.compile(r"\banalyst\b", re.I)
_SAID = re.compile(
    r"(?:said|stated|commented|added|noted)\s+([A-Z][\w.'’-]+(?:\s+[A-Z][\w.'’-]+){1,3}),\s*([^.;]{3,90})"
)
_MIN_WORDS = 5

Progress = Callable[[int, int], None]


# ------------------------------------------------------------------ sentences
@dataclass(frozen=True)
class Line:
    text: str
    speaker: str
    role: str
    section: str  # label shown to the analyst
    group: str


def _transcript_lines(text: str) -> list[Line]:
    sents = tr.sentences(text, min_words=_MIN_WORDS)
    in_prepared = {s.speaker for s in sents if s.section == tr.PREPARED}
    has_qa = any(s.section == tr.QA for s in sents)
    out = []
    for s in sents:
        if _ANALYST.search(s.role):
            group = ANALYSTS
        elif _EXEC.search(s.role) or not has_qa or s.speaker in in_prepared:
            group = MANAGEMENT
        else:  # speaks only in the Q&A and holds no company title: someone asking
            group = ANALYSTS
        out.append(Line(s.text, s.speaker, s.role, SECTION_LABEL[s.section], group))
    return out


def _written_lines(part: er.Part) -> list[Line]:
    out = []
    for para in part.text.split("\n\n"):
        quoted = _SAID.search(para) if any(q in para for q in '“"”') else None
        speaker, role, group = part.label, "", COMPANY
        if quoted:  # an executive quoted in the release speaks for management
            speaker, role, group = quoted.group(1), quoted.group(2).strip(), MANAGEMENT
        for s in tr.split_sentences(para):
            if len(s.split()) < _MIN_WORDS or tr._BOILERPLATE.search(s):
                continue
            out.append(Line(s, speaker, role, part.label, group))
    return out


def lines(material: er.Material) -> list[Line]:
    """Scorable sentences of a call's material, each with section, speaker and speaker group."""
    out: list[Line] = []
    for part in material.parts:
        out += _transcript_lines(part.text) if part.kind == er.TRANSCRIPT else _written_lines(part)
    return out


def call_key(material: er.Material) -> str:
    """Identifies one call's material: date, kind and a hash of the text (a corrected transcript is a
    new key, so it is scored again)."""
    digest = hashlib.sha1(material.text.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
    return f"{material.call_date or 'undated'}_{material.kind}_{digest}"


# ------------------------------------------------------------------ scoring (slow, cached by the caller)
def score(
    material: er.Material,
    backend: finbert.SentimentBackend,
    *,
    progress: Progress | None = None,
    explain_top: int = 4,
    chunk: int = 32,
) -> dict[str, Any]:
    """Score every sentence. Returns the record that is cached: the material's description, one row per
    sentence and, for the most positive and negative sentences, the words that moved the score."""
    found = lines(material)
    if not found:
        raise ValueError("No scorable sentences in this document.")
    probs: list[dict[str, float]] = []
    for start in range(0, len(found), chunk):
        probs += backend.score([ln.text for ln in found[start : start + chunk]])
        if progress:
            progress(min(start + chunk, len(found)), len(found))
    rows: list[dict[str, Any]] = []
    for i, (ln, p) in enumerate(zip(found, probs, strict=True)):
        pos, neg, neu = (float(p.get(k, 0.0)) for k in finbert.LABELS)
        rows.append(
            {
                "i": i,
                "text": ln.text,
                "speaker": ln.speaker,
                "role": ln.role,
                "section": ln.section,
                "group": ln.group,
                "pos": round(pos, 4),
                "neg": round(neg, 4),
                "neu": round(neu, 4),
                "label": max(finbert.LABELS, key=lambda k: p.get(k, 0.0)),
                "tone": round(pos - neg, 4),
                "outlook": bool(finbert.OUTLOOK.search(ln.text)),
            }
        )
    drivers: dict[str, list[dict[str, Any]]] = {}
    if explain_top:
        ranked = sorted(rows, key=lambda r: r["tone"])
        picked = [r for r in ranked[:explain_top] if r["label"] == "negative"]
        picked += [r for r in ranked[-explain_top:] if r["label"] == "positive"]
        try:
            explained = finbert.explain([r["text"] for r in picked], backend)
        except Exception:  # noqa: BLE001 - the explanation is optional; the scores stand without it
            explained = [[] for _ in picked]
        drivers = {str(r["i"]): d for r, d in zip(picked, explained, strict=True)}
    return {
        "version": VERSION,
        "call_key": call_key(material),
        "model": backend.model_id,
        "meta": {
            "kind": material.kind,
            "kind_label": er.KIND_LABEL.get(material.kind, material.kind),
            "complete": material.complete,
            "call_date": material.call_date,
            "period": material.period,
            "source": material.source,
            "url": material.url,
            "accession": material.accession,
            "doc_id": material.doc_id,
            "origin": material.origin,
            "parts": [
                {"label": p.label, "kind": p.kind, "url": p.url, "words": len(p.text.split())}
                for p in material.parts
            ],
        },
        "rows": rows,
        "drivers": drivers,
    }


# ------------------------------------------------------------------ topics (from the run, not a fixed list)
@dataclass(frozen=True)
class Topic:
    name: str
    origin: str  # "Stage 2 driver", "Stage 2 KPI", "Industry template (Banks)", ...
    phrases: tuple[str, ...]

    def pattern(self) -> re.Pattern[str] | None:
        parts = [_phrase_regex(p) for p in self.phrases]
        parts = [p for p in parts if p]
        if not parts:
            return None
        return re.compile(r"(?<![A-Za-z])(?:" + "|".join(parts) + r")(?![A-Za-z])", re.I)


# words too common in any results text to mark a topic on their own
_TOO_GENERAL = frozenset(
    "revenue revenues sales growth total other cost costs company business segment segments income "
    "results quarter year rate rates price prices value number average net gross per share and the of "
    "from with for".split()
)
_SUFFIX = re.compile(r"(ations?|itions?|ions?|ivity|ive|ors?|ers?|ing|ments?|ies|es|s)$", re.I)


def _phrase_regex(phrase: str) -> str:
    words = re.findall(r"[A-Za-z0-9&%$+.]+", phrase.replace("’", "'"))
    words = [w.strip(".") for w in words if w.strip(".")]
    if not words:
        return ""
    if len(words) == 1:
        w = words[0]
        if w.lower() in _TOO_GENERAL or len(w) < 3:
            return ""
        if w.isupper() or len(w) < 6:  # an abbreviation or a short word: as written (plural allowed)
            return re.escape(w) + r"(?:s|es)?"
        stem = _SUFFIX.sub("", w)
        stem = stem if len(stem) >= 5 else w
        return re.escape(stem) + r"[a-z]*"  # "competition" also finds "competitive", "competitors"
    return r"[\s-]+".join(re.escape(w) for w in words) + r"(?:s|es)?"


def _name_phrases(name: str) -> list[str]:
    """Phrases that mark a driver or KPI in running text, from its name: the whole name, and each side
    of a product or ratio ("Earning assets x net interest margin" gives both)."""
    base = re.sub(r"\([^)]*\)", " ", name).strip()
    out = [base]
    parts = [p.strip() for p in re.split(r"\s+[x×*/]\s+|\s*/\s*|,|\s+and\s+|\s+&\s+|\s+-\s+|:", base)]
    out += [p for p in parts if p and p != base]
    return [p for p in dict.fromkeys(out) if p and len(p.split()) <= 5]


def _walk(drivers: Iterable[dict[str, Any]]) -> Iterable[dict[str, Any]]:
    for d in drivers or []:
        if isinstance(d, dict):
            yield d
            yield from _walk(d.get("children") or [])


def topics_for(business: dict[str, Any] | None, module_ids: Sequence[str] = ()) -> list[Topic]:
    """Topics for one run: its Stage 2 drivers, KPIs, factors and segments first, then the drivers and
    KPIs of its industry templates (``module_ids``; the generic template when none fits)."""
    from erw.ingest import industry_library as lib

    business = business or {}
    packs = []
    for mid in dict.fromkeys([*module_ids, lib.GENERIC_ID]):
        mod = lib.module_by_id(mid)
        if mod is not None and mod.pack:
            packs.append((mod, mod.pack))
    known: dict[str, list[str]] = {}  # template item name -> its keywords, to enrich Stage 2 items
    for mod, pack in packs:
        for group in ("revenue_drivers", "cost_drivers", "kpis", "external"):
            for item in pack.get(group) or []:
                if isinstance(item, dict) and item.get("name"):
                    known.setdefault(str(item["name"]).lower(), [str(k) for k in item.get("keywords") or []])
        for measure in mod.measures:
            known.setdefault(
                str(measure.get("label", "")).lower(), [str(w) for w in measure.get("wordings") or []]
            )

    out: dict[str, Topic] = {}

    def add(name: str, origin: str, extra: Iterable[str] = ()) -> None:
        name = " ".join(str(name).split())
        key = name.lower()
        if not name or key in out or len(name) > 70:
            return
        phrases = tuple(dict.fromkeys([*_name_phrases(name), *known.get(key, []), *extra]))
        topic = Topic(name, origin, phrases)
        if topic.pattern() is not None:
            out[key] = topic

    for d in _walk(business.get("driver_tree") or []):
        add(str(d.get("name") or ""), "Stage 2 driver")
    for k in business.get("kpis") or []:
        if isinstance(k, dict):
            add(str(k.get("name") or ""), "Stage 2 KPI")
    for seg in business.get("segments") or []:
        if isinstance(seg, dict):
            add(str(seg.get("name") or seg.get("segment") or ""), "Segment")
    for field, origin in (
        ("external_factors", "Stage 2 external factor"),
        ("internal_factors", "Stage 2 internal factor"),
    ):
        for f in business.get(field) or []:
            if not isinstance(f, dict):
                continue
            if f.get("category"):
                add(str(f["category"]).capitalize(), origin)
            if f.get("factor") and len(str(f["factor"]).split()) <= 4:
                add(str(f["factor"]), origin)
    for mod, pack in packs:
        origin = f"Industry template ({mod.label})"
        for group in ("revenue_drivers", "cost_drivers", "kpis", "external"):
            for item in pack.get(group) or []:
                if isinstance(item, dict):
                    add(str(item.get("name") or item.get("factor") or ""), origin, item.get("keywords") or [])
    return list(out.values())


# ------------------------------------------------------------------ grouping (fast, done on read)
def _agg(name: str, rows: list[dict[str, Any]], role: str = "") -> dict[str, Any]:
    n = len(rows)
    return {
        "name": name,
        "speaker": name,
        "role": role,
        "sentences": n,
        "tone": round(sum(r["tone"] for r in rows) / n, 3) if n else 0.0,
        "shares": {
            k: round(sum(r["label"] == k for r in rows) / n, 3) if n else 0.0
            for k in ("positive", "neutral", "negative")
        },
    }


def _quote(row: dict[str, Any], total: int, drivers: dict[str, Any] | None = None) -> dict[str, Any]:
    found = (drivers or {}).get(str(row["i"])) or []
    return {
        "speaker": row["speaker"],
        "role": row["role"],
        "section": row["section"],
        "group": row["group"],
        "text": row["text"],
        "label": row["label"],
        "tone": round(row["tone"], 3),
        "location": f"{row['section']} · sentence {row['i'] + 1} of {total}",
        "drivers": found,
        "why": finbert.why(row["label"], found) if found else "",
    }


def summarize(
    record: dict[str, Any], topics: Sequence[Topic] = (), *, quotes: int = 4, max_topics: int = 14
) -> dict[str, Any]:
    """Everything shown about one scored call. Same keys as ``TranscriptSentiment.summary()`` (so the
    existing call views, history and comparison read it), plus the kind of material, tone by speaker
    group and tone by topic."""
    # guidance wording is re-read here, so a better rule applies to calls already scored
    rows: list[dict[str, Any]] = [
        {**r, "outlook": bool(finbert.OUTLOOK.search(r["text"]))} for r in record["rows"]
    ]
    meta: dict[str, Any] = record["meta"]
    drivers = record.get("drivers") or {}
    n = len(rows)
    overall = _agg("All", rows)

    section_names = list(dict.fromkeys(r["section"] for r in rows))
    sections = [_agg(name, [r for r in rows if r["section"] == name]) for name in section_names]
    groups = [
        _agg(name, [r for r in rows if r["group"] == name])
        for name in (MANAGEMENT, ANALYSTS, COMPANY)
        if any(r["group"] == name for r in rows)
    ]
    speakers: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        speakers.setdefault(r["speaker"], []).append(r)
    by_speaker = sorted(
        (_agg(name, items, items[0]["role"]) for name, items in speakers.items()),
        key=lambda g: g["sentences"],
        reverse=True,
    )[:10]
    outlook_rows = [r for r in rows if r["outlook"]]
    outlook = _agg("Outlook language", outlook_rows) if outlook_rows else None

    # "Where did the company turn cautious" is about what the company said: an analyst's pointed
    # question is not the company's tone, so the extremes leave questions out and list them apart.
    asked = [r for r in rows if r["group"] == ANALYSTS]
    said = [r for r in rows if r["group"] != ANALYSTS] or rows
    ranked = sorted(said, key=lambda r: r["tone"])
    most_negative = [_quote(r, n, drivers) for r in ranked[:quotes] if r["label"] == "negative"]
    most_positive = [_quote(r, n, drivers) for r in reversed(ranked[-quotes:]) if r["label"] == "positive"]
    questions = [_quote(r, n) for r in sorted(asked, key=lambda r: r["tone"])[:3] if r["label"] == "negative"]

    by_topic: list[dict[str, Any]] = []
    silent: list[dict[str, str]] = []
    same: dict[frozenset[int], dict[str, Any]] = {}
    for topic in topics:
        pattern = topic.pattern()
        hit = [r for r in rows if pattern is not None and pattern.search(r["text"])]
        if not hit:
            silent.append({"name": topic.name, "origin": topic.origin})
            continue
        where = frozenset(r["i"] for r in hit)
        if where in same:  # two names for the same sentences ("Gross margin", "GAAP gross margin"): one row
            same[where]["also"].append(topic.name)
            continue
        entry = _agg(topic.name, hit, topic.origin)
        entry["origin"] = topic.origin
        entry["also"] = []
        same[where] = entry
        ahead = [r for r in hit if r["outlook"]]
        entry["outlook_sentences"] = len(ahead)
        entry["outlook_tone"] = round(sum(r["tone"] for r in ahead) / len(ahead), 3) if ahead else None
        strongest = max(hit, key=lambda r: abs(r["tone"]))
        entry["quote"] = _quote(strongest, n)
        by_topic.append(entry)
    by_topic.sort(key=lambda t: t["sentences"], reverse=True)

    return {
        "source": meta.get("source", ""),
        "model": record.get("model", ""),
        "sentences": n,
        "tone": overall["tone"],
        "shares": overall["shares"],
        "by_section": {g["name"]: g["tone"] for g in sections},
        "outlook_tone": outlook["tone"] if outlook else None,
        "sections": sections,
        "outlook": outlook,
        "by_speaker": by_speaker,
        "by_group": groups,
        "by_topic": by_topic[:max_topics],
        "topics_not_discussed": silent[:30],
        "most_negative": most_negative,
        "most_positive": most_positive,
        "analyst_questions": questions,  # the most negative questions asked, kept apart from the above
        "claim_type": "ai_generated",
        # what was read
        "call_key": record.get("call_key", ""),
        "kind": meta.get("kind", ""),
        "kind_label": meta.get("kind_label", ""),
        "complete": bool(meta.get("complete")),
        "call_date": meta.get("call_date", ""),
        "period": meta.get("period", ""),
        "url": meta.get("url", ""),
        "accession": meta.get("accession", ""),
        "doc_id": meta.get("doc_id", ""),
        "origin": meta.get("origin", ""),
        "parts": meta.get("parts", []),
        "limits": LIMITS,
    }


def outlook_quotes(record: dict[str, Any], top: int = 3) -> dict[str, list[dict[str, Any]]]:
    """The most positive and most negative guidance-type sentences (for the forecast stage)."""
    rows = [r for r in record["rows"] if r["group"] != ANALYSTS and finbert.OUTLOOK.search(r["text"])]
    n = len(record["rows"])
    ranked = sorted(rows, key=lambda r: r["tone"])
    return {
        "negative": [_quote(r, n) for r in ranked[:top] if r["label"] == "negative"],
        "positive": [_quote(r, n) for r in reversed(ranked[-top:]) if r["label"] == "positive"],
    }


def change(now: dict[str, Any], prev: dict[str, Any], min_sentences: int = 3) -> dict[str, Any]:
    """How tone moved between two summaries of the same kind of material: the headline metrics
    (:func:`erw.nlp.finbert.compare`) and each topic both calls discuss."""
    before = {t["name"]: t for t in prev.get("by_topic") or []}
    topics = []
    for t in now.get("by_topic") or []:
        b = before.get(t["name"])
        if b and t["sentences"] >= min_sentences and b["sentences"] >= min_sentences:
            topics.append(
                {
                    "name": t["name"],
                    "previous": b["tone"],
                    "current": t["tone"],
                    "change": round(t["tone"] - b["tone"], 3),
                }
            )
    topics.sort(key=lambda t: abs(t["change"]), reverse=True)
    return {
        "source": prev.get("source", ""),
        "call_date": prev.get("call_date", ""),
        "kind": prev.get("kind", ""),
        "like_for_like": prev.get("kind") == now.get("kind"),
        "metrics": finbert.compare(now, prev),
        "topics": topics,
    }


__all__ = [
    "ANALYSTS",
    "COMPANY",
    "LIMITS",
    "MANAGEMENT",
    "VERSION",
    "Line",
    "Topic",
    "call_key",
    "change",
    "lines",
    "outlook_quotes",
    "score",
    "summarize",
    "topics_for",
]
