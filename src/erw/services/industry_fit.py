"""Which industry modules fit a company, segment by segment, and how well.

Design: docs/design/company-first-industry-fit.md, step 4. One SIC code for a whole company is a weak
signal: the code can be stale, a company can run several businesses, and some fit no module. So each
reportable segment is matched to the library module (:mod:`erw.ingest.industry_library`) its own evidence
points to, and the result says how well each module fits, instead of applying one template silently.

Evidence, strongest first (every point of the score is listed in ``why``):

1. the segment's **name** carries the module's words ("Consumer Banking", "Cloud Services");
2. its **description** in the 10-K's business section does;
3. the **measures the company reports** (:mod:`erw.services.company_measures`) belong to the module:
   a measure tied to the segment counts for that segment, a company-wide one for every segment whose
   name or description already points to the module (or the only segment);
4. the **SIC code**: a tie-breaker, and the answer only when nothing else is known.

A segment no module reaches the threshold for gets none: it then uses what the company reports and no
template. The fit check compares each assigned module with the company's reported measures and flags a
module that may not fit, measures no module covers, and a SIC code that disagrees with the segments.

Any US company: the segments come from its own filings (Stage 3 facts), or from the wording of its 10-K
when Stage 3 has not run yet; the modules and their words are data.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from erw.ingest import industry_library as lib
from erw.ingest import kpi_vocab as kv

THRESHOLD = 3.0  # points a module needs to be assigned to a segment
NAME_POINTS, DESC_POINTS, SEG_MEASURE_POINTS, CO_MEASURE_POINTS, SIC_POINTS = 3.0, 1.0, 2.0, 1.0, 1.0
WHOLE = ""  # the segment name used for the company as a whole


@dataclass
class Segment:
    name: str
    revenue: float | None = None
    share: float | None = None  # of the segments' total revenue
    description: str = ""
    source: str = ""  # filing | 10-K text


@dataclass
class Match:
    segment: str  # "" = the company as a whole
    module_id: str  # "" = no module fits
    module: str = ""
    score: float = 0.0
    revenue_share: float | None = None
    why: list[str] = field(default_factory=list)
    chosen_by: str = "rules"  # rules | analyst
    runner_up: str = ""


@dataclass
class Fit:
    modules: list[Match] = field(default_factory=list)
    primary: str = ""  # the module of the largest segment (the run's industry_pack_id)
    sic: str = ""
    sic_module: str = ""
    coverage: dict[str, dict[str, Any]] = field(default_factory=dict)  # module -> {reported, known, share}
    uncovered: list[dict[str, str]] = field(default_factory=list)  # reported measures no module covers
    flags: list[dict[str, str]] = field(default_factory=list)  # {kind, text}
    segments_from: str = ""  # filing | 10-K text | none
    measures_known: int = 0  # measures the company reports that were known when this was worked out

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def module_ids(self) -> list[str]:
        return list(dict.fromkeys(m.module_id for m in self.modules if m.module_id))


# ------------------------------------------------------------------ the company's segments
TOTALS = re.compile(
    r"^(?:total\b.*|consolidated\b.*|net (?:sales|revenues?)|revenues?|sales|other|all other|"
    r"eliminations?.*|intersegment.*|corporate(?: and other| & other|/other)?|reconciling items?|"
    r"unallocated.*|segment totals?)$",
    re.I,
)
REVENUE_CONCEPT = re.compile(r"revenue|sales", re.I)


def _fy(period: str) -> int:
    m = re.fullmatch(r"FY(\d{4})", period or "")
    return int(m.group(1)) if m else 0


def segments_from_facts(facts: list[dict[str, Any]]) -> list[Segment]:
    """Reportable segments (else products / services) with their latest annual revenue, from the
    company's own XBRL members in the Stage 3 facts (``co.segments.<axis>.<concept>.<member>``)."""
    by_axis: dict[str, dict[str, tuple[int, float]]] = {}
    for f in facts or []:
        item = str(f.get("line_item") or "")
        parts = item.split(".")
        if not item.startswith("co.segments.") or len(parts) < 5 or not REVENUE_CONCEPT.search(parts[3]):
            continue
        name = re.split(r"\s*[:|–—]\s*|\s+-\s+", str(f.get("line_label") or ""))[0].strip()
        name = re.sub(r"\s*\[member\]\s*$|\s+member$", "", name, flags=re.I)
        year = _fy(str(f.get("period") or ""))
        value = f.get("value")
        if not name or TOTALS.match(name) or not year or not isinstance(value, (int, float)):
            continue
        best = by_axis.setdefault(parts[2], {})
        if name not in best or year > best[name][0]:
            best[name] = (year, float(value))
    for axis in ("segment", "product"):  # business segments first; products when it reports one segment
        members = by_axis.get(axis) or {}
        latest = max((y for y, _ in members.values()), default=0)
        rows = {n: v for n, (y, v) in members.items() if y == latest and v > 0}
        if len(rows) >= 2 or (axis == "segment" and rows):
            total = sum(rows.values())
            out = [
                Segment(n, v, round(v / total, 4) if total else None, source="filing")
                for n, v in rows.items()
            ]
            return sorted(out, key=lambda s: -(s.revenue or 0))
    return []


SEGMENT_SENTENCE = re.compile(
    r"\b(?:(?:two|three|four|five|six|seven|eight|\d)\s+)?(?:reportable|operating|business|reporting)\s+"
    r"segments?\s*(?:[:,]|\bare\b|\binclude\b|\bconsist(?:s|ing)? of\b|\bas follows\b:?|\bwhich are\b|"
    r"\bnamely\b)+\s*(?P<list>[^.;]{4,220})",
    re.I,
)


def _split_list(body: str) -> list[str]:
    """The items of "A, B and C", keeping an "and" that is part of a name: after the last comma the
    first "and" ends the list, so "A, B and C and D" and "A, B, and C and D" both give A, B, "C and D"."""
    parts = [p.strip() for p in body.split(",") if p.strip()]
    if not parts:
        return []
    last = parts[-1]
    if len(parts) >= 2 and re.match(r"and\s+", last, re.I):
        return [*parts[:-1], re.sub(r"^and\s+", "", last, flags=re.I)]  # Oxford comma: last is whole
    head, sep, tail = last.partition(" and ")
    if sep and tail[:1].isupper():
        return [*parts[:-1], head, tail]  # "B and C": the first "and" ends the list
    return parts


def segments_from_text(text: str) -> list[Segment]:
    """Segment names from the 10-K's own wording ("we have three reportable segments: A, B and C"),
    for a run whose Stage 3 has not read the filings' XBRL yet. No revenue shares."""
    for m in SEGMENT_SENTENCE.finditer(text or ""):
        body = re.split(r"\s+(?:which|that|each of|as described|see note)\b|\(", m.group("list"))[0]
        names = []
        for part in _split_list(body):
            name = re.sub(r"^(?:the|our|and)\s+", "", part.strip(" .:"), flags=re.I)
            name = re.sub(r"\s+segments?$", "", name, flags=re.I)
            if 2 <= len(name) <= 60 and name[:1].isupper() and not TOTALS.match(name):
                names.append(name)
        if len(names) >= 2:
            return [Segment(n, source="10-K text") for n in dict.fromkeys(names)]
    return []


def describe(segments: list[Segment], text: str, limit: int = 700) -> None:
    """Give each segment the passage of the business section that describes it: the text under a heading
    that is the segment's name, else the sentences that name it."""
    if not text:
        return
    for s in segments:
        if s.description:
            continue
        head = re.search(rf"(?m)^\s*{re.escape(s.name)}(?: segment)?\s*$", text, re.I)
        if head:
            s.description = re.sub(r"\s+", " ", text[head.end() : head.end() + limit]).strip()
            continue
        hits = [
            x for x in re.split(r"(?<=[.!?])\s+", text) if re.search(rf"\b{re.escape(s.name)}\b", x, re.I)
        ]
        s.description = re.sub(r"\s+", " ", " ".join(hits[:4]))[:limit].strip()


# ------------------------------------------------------------------ scoring
def _word_hits(words: tuple[str, ...], text: str) -> list[str]:
    low = text.lower()
    return [w for w in words if re.search(rf"(?<![a-z]){re.escape(w)}(?:s|es)?(?![a-z])", low)]


def _module_measures(module_id: str) -> set[str]:
    """Measure keys that belong to a module: its own measures, and the vocabulary's families tagged
    with it (not the any-industry ones)."""
    mod = lib.module_by_id(module_id)
    own = {str(x["key"]) for x in (mod.measures if mod else ()) if str(x["key"]).startswith(("kpi.", "fin."))}
    fams = {f.key for f in kv.all_families() if module_id in f.industries}
    return own | fams


def _measure_modules(key: str) -> tuple[str, ...]:
    fam = kv.family_of(key)
    if fam is None or kv.ANY in fam.industries:
        return ()
    return fam.industries


def _reported(measures: list[Any]) -> list[Any]:
    return [
        m
        for m in measures or []
        if getattr(m, "status", "") == "reported" and m.key.startswith(("kpi.", "fin."))
    ]


# one-word segment words that are everyday words too (besides kpi_templates.COMMON_WORDS)
EVERYDAY = frozenset(
    "office production search social memory property properties claims license licenses compute networking "
    "graphics analog drug store stores platform subscription applications productivity cars trucks "
    "vehicle vehicles".split()
)


def _common(word: str) -> bool:
    from erw.ingest.kpi_templates import COMMON_WORDS

    return " " not in word and "-" not in word and (word in COMMON_WORDS or word in EVERYDAY)


def _score(
    seg: Segment, mod: lib.Module, reported: list[Any], sic_module: str, only_segment: bool
) -> tuple[float, list[str]]:
    why: list[str] = []
    score = 0.0
    name_hits = _word_hits(mod.segment_words, seg.name) if seg.name else []
    if name_hits:
        # one everyday word alone ("Cloud", "Production", "Office") does not name an industry: it
        # counts like a description word and needs other evidence to assign the module
        strong = len(name_hits) >= 2 or any(not _common(w) for w in name_hits)
        score += NAME_POINTS if strong else DESC_POINTS
        shown = ", ".join(repr(w) for w in name_hits[:3])
        why.append(f"its name says {shown}" + ("" if strong else " (a common word: weak on its own)"))
    desc_hits = _word_hits(mod.segment_words, seg.description) if seg.description else []
    desc_hits = [w for w in desc_hits if w not in name_hits]
    if desc_hits:
        pts = min(len(desc_hits), 3) * DESC_POINTS
        score += pts
        why.append(f"its description mentions {', '.join(desc_hits[:4])}")
    keys = _module_measures(mod.id)
    seg_measures: list[str] = []
    co_measures: list[str] = []
    for m in reported:
        fam = kv.family_of(m.key)
        if m.key not in keys and not (fam and fam.key in keys):
            continue
        tied = seg.name and (
            getattr(m, "segment", "") == seg.name or re.search(rf"\b{re.escape(seg.name)}\b", m.label, re.I)
        )
        (seg_measures if tied else co_measures).append(m.label)
    if seg_measures:
        score += min(len(seg_measures), 3) * SEG_MEASURE_POINTS
        why.append(f"the segment reports {', '.join(dict.fromkeys(seg_measures))}")
    if co_measures and (name_hits or desc_hits or only_segment):
        score += min(len(co_measures), 3) * CO_MEASURE_POINTS
        why.append(f"the company reports {', '.join(list(dict.fromkeys(co_measures))[:4])}")
    if mod.id == sic_module:
        score += SIC_POINTS
        why.append("the company's SIC code is in this industry")
    return score, why


def _best(seg: Segment, reported: list[Any], sic_module: str, only_segment: bool) -> Match:
    scored = []
    for mod in lib.modules():
        if mod.id == lib.GENERIC_ID:
            continue
        score, why = _score(seg, mod, reported, sic_module, only_segment)
        if score > 0:
            scored.append((score, mod, why))
    scored.sort(key=lambda x: -x[0])
    if not scored or scored[0][0] < THRESHOLD:
        near = f"closest: {scored[0][1].label} ({scored[0][0]:g} of {THRESHOLD:g} points)" if scored else ""
        why = ["no module's words or measures match this segment"] + ([near] if near else [])
        return Match(seg.name, "", "", scored[0][0] if scored else 0.0, seg.share, why)
    score, mod, why = scored[0]
    runner = scored[1][1].label if len(scored) > 1 and scored[1][0] >= THRESHOLD else ""
    return Match(seg.name, mod.id, mod.label, score, seg.share, why, runner_up=runner)


# ------------------------------------------------------------------ the fit
def fit(
    segments: list[Segment],
    measures: list[Any] | None = None,
    sic: str = "",
    business_text: str = "",
    chosen: list[dict[str, Any]] | None = None,
) -> Fit:
    """Match a module to each segment (and to the company as a whole when it reports none), and check
    the fit. ``measures``: the company's measure set; ``chosen``: modules the analyst set by hand
    (``[{segment, module_id}]``), kept as they are."""
    reported = _reported(measures or [])
    sic_mod = lib.module_for_sic(sic)
    sic_module = sic_mod.id if sic_mod else ""
    out = Fit(sic=(sic or "").split(" ")[0], sic_module=sic_module)
    segs = [Segment(**asdict(s)) for s in segments]
    describe(segs, business_text)
    out.segments_from = segs[0].source if segs else "none"
    by_hand = {
        str(c.get("segment") or ""): str(c.get("module_id") or "")
        for c in chosen or []
        if c.get("chosen_by") == "analyst"
    }
    if not segs:
        whole = Segment(WHOLE, description=business_text[:4000])
        segs = [whole]
    only = len(segs) == 1
    for seg in segs:
        if seg.name in by_hand:
            mod = lib.module_by_id(by_hand[seg.name])
            out.modules.append(
                Match(
                    seg.name,
                    mod.id if mod else "",
                    mod.label if mod else "",
                    0.0,
                    seg.share,
                    ["set by you"],
                    "analyst",
                )
            )
            continue
        match = _best(seg, reported, sic_module, only)
        if not match.module_id and only and sic_module:
            # one business and nothing else to go on: the SIC code decides
            match = Match(
                seg.name,
                sic_module,
                lib.labels()[sic_module],
                SIC_POINTS,
                seg.share,
                ["the company's SIC code (no other evidence)"],
            )
        out.modules.append(match)
    ranked = sorted((m for m in out.modules if m.module_id), key=lambda m: -(m.revenue_share or 0))
    out.primary = ranked[0].module_id if ranked else ""
    _check(out, reported)
    return out


def _check(out: Fit, reported: list[Any]) -> None:
    assigned = out.module_ids()
    labels = lib.labels()
    reported_keys = {m.key for m in reported}
    out.measures_known = len(reported_keys)
    reported_fams = {f.key for f in (kv.family_of(k) for k in reported_keys) if f}
    for mid in assigned:
        known = sorted(k for k in _module_measures(mid) if k.startswith("kpi."))
        got = sorted(k for k in known if k in reported_keys or k in reported_fams)
        out.coverage[mid] = {
            "module": labels.get(mid, mid),
            "known": len(known),
            "reported": len(got),
            "share": round(len(got) / len(known), 2) if known else None,
            "reported_measures": got,
        }
    other: dict[str, list[str]] = {}
    for m in reported:
        if not m.key.startswith("kpi."):
            continue
        mods = _measure_modules(m.key)
        fam = kv.family_of(m.key)
        if fam is not None and (kv.ANY in fam.industries or set(mods) & set(assigned)):
            continue
        if mods:
            for mid in mods:
                other.setdefault(mid, []).append(m.label)
        else:
            out.uncovered.append({"key": m.key, "label": m.label})
    for cov in out.coverage.values():
        rivals = {o: ls for o, ls in other.items() if o not in assigned and len(ls) >= 2}
        if cov["known"] >= 3 and cov["reported"] == 0 and rivals:
            rival, labs = max(rivals.items(), key=lambda kvp: len(kvp[1]))
            out.flags.append(
                {
                    "kind": "pack_may_not_fit",
                    "text": f"{cov['module']} may not fit: the company reports none of its {cov['known']} "
                    f"usual measures, but reports {', '.join(dict.fromkeys(labs))}, which are "
                    f"{labels.get(rival, rival)} measures.",
                }
            )
    if out.uncovered:
        names = ", ".join(u["label"] for u in out.uncovered[:6])
        out.flags.append(
            {
                "kind": "uncovered_measures",
                "text": f"The company reports measures no module covers: {names}. They are used anyway "
                "(what the company reports always applies) and are candidates for a new module.",
            }
        )
    if out.sic_module and assigned and out.sic_module not in assigned:
        out.flags.append(
            {
                "kind": "sic_disagrees",
                "text": f"The SIC code ({out.sic}) says {labels.get(out.sic_module, out.sic_module)}, but no "
                "segment matches it: the code may be out of date.",
            }
        )
    elif out.sic_module and len(assigned) > 1:
        share = sum(m.revenue_share or 0 for m in out.modules if m.module_id == out.sic_module)
        known_shares = any(m.revenue_share is not None for m in out.modules)
        if known_shares and share < 0.5:
            sic_label = labels.get(out.sic_module, out.sic_module)
            out.flags.append(
                {
                    "kind": "sic_disagrees",
                    "text": f"The SIC code ({out.sic}) says {sic_label}, which is only {share:.0%} of "
                    "segment revenue: one industry for the whole company would mislead.",
                }
            )
    unmatched = [m.segment for m in out.modules if not m.module_id and m.segment]
    if unmatched:
        out.flags.append(
            {
                "kind": "no_module",
                "text": f"No module fits {', '.join(unmatched)}: "
                + ("these segments use" if len(unmatched) > 1 else "this segment uses")
                + " only what the company reports, not a template.",
            }
        )


# ------------------------------------------------------------------ for a run
def for_parts(
    parts: dict[str, dict[str, Any]],
    measures: list[Any] | None = None,
    business_text: str = "",
    sic: str = "",
) -> Fit:
    """The fit from a run's stage payloads ({brief, business, history}); ``business_text``: Item 1 of the
    10-K when the caller has it (segment descriptions, and segment names before Stage 3 has run)."""
    business = parts.get("business") or {}
    facts = (parts.get("history") or {}).get("facts") or []
    segs = segments_from_facts(facts) or segments_from_text(business_text)
    if not sic:
        text = str(
            (business.get("business_map") or {}).get("industry_sic") or business.get("industry_sic") or ""
        )
        sic = text.split(" ")[0] if text else ""
    chosen = (business.get("industry_fit") or {}).get("modules") or []
    return fit(segs, measures, sic, business_text, chosen)


def modules_for(business: dict[str, Any] | None, segment: str | None = None) -> list[str]:
    """The module ids assigned in a Stage 2 payload (``industry_fit.modules``): all of them, or a
    segment's (matched on its name, any case). Every item is one module id.

    With an accepted fit, a segment it does not list (or lists with no module) gives ``[]``: nothing
    is known about that segment. Without an accepted fit, the run's single industry
    (``industry_pack_id``, else the SIC code's module) is the answer for the company and any segment."""
    rows = ((business or {}).get("industry_fit") or {}).get("modules") or []
    want = None if segment is None else segment.strip().lower()
    ids = [
        str(r.get("module_id"))
        for r in rows
        if r.get("module_id") and (want is None or str(r.get("segment") or "").strip().lower() == want)
    ]
    if ids or any(r.get("module_id") for r in rows):
        return list(dict.fromkeys(ids))
    single = kv.industry_of(business or {})  # no fit rows: one id, never the "+"-joined form
    return [i for i in single.split("+") if i and i != lib.GENERIC_ID]


__all__ = [
    "Fit",
    "Match",
    "Segment",
    "fit",
    "for_parts",
    "modules_for",
    "segments_from_facts",
    "segments_from_text",
]
