"""Industry KPI templates, kept as data, chosen by the company's SEC SIC code.

The data is the ``measures`` of each module in the industry library (``industry_library.json``, read
through :mod:`erw.ingest.industry_library`), which also holds the Stage 2 packs and the KPI vocabulary's
families, so every reader gets the same industry for a SIC code.

The research-document reader recognises a line in three layers, most specific first:

1. the company's own filing lines (its XBRL segment / product members, then its reported figures:
   :mod:`erw.ingest.line_match`);
2. the template of the company's industry (this module): the measures brokers model for that industry,
   the wordings they print, the unit and whether it is a stock, a flow or a rate;
3. the generic reader: any other labelled row becomes a company line (unit read from its label), and
   rows that are not measures are listed as unmatched on the document, never dropped silently.

Industries no template covers use layer 1 and 3 only. To cover a new industry, add a module (or
measures to a module) in the library file (no code change).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from erw.ingest import industry_library as lib

DATA = lib.DATA  # the industry library (the templates were kpi_templates.json before)
UNITS = ("usd_m", "usd", "pct", "count", "x")
KINDS = ("stock", "flow", "rate")
# words a label carries in front of a measure without changing it ("Total ending ARR", "Adj. FFO")
PREFIX = r"(?:(?:total|ending|reported|average|avg|period[- ]end|eop|adjusted|adj|core|underlying)\.?\s+)*"
# one-word wordings too common to name a measure outside their own industry
COMMON_WORDS = frozenset(
    "members memberships units stores locations clubs restaurants premiums customers clients client cloud "
    "server mobile auto pc pcs gaming wireless embedded iot industrial throughput production reserves "
    "transactions traffic ticket provisions loans deposits upstream downstream chemical chemicals".split()
)


@dataclass(frozen=True)
class Measure:
    key: str
    label: str
    wordings: tuple[str, ...]
    unit: str
    kind: str
    breakdown_of: str = ""
    industry: str = ""

    def body(self) -> str:
        """The wordings as one regex, normalised the way labels are (so "e&p" matches "E&P", and
        "customers >$100k" matches "Customers >$100K")."""
        alts = sorted({_norm(w) for w in (*self.wordings, self.label) if _norm(w)}, key=len, reverse=True)
        return "|".join(re.escape(a).replace(r"\ ", r"\s+").replace(r"\-", "[- ]?") for a in alts)

    def pattern(self) -> re.Pattern[str]:
        return re.compile(rf"{PREFIX}(?:{self.body()})", re.I)

    def exact(self) -> re.Pattern[str]:
        """The wordings alone, without the usual prefixes ("Adjusted FFO" is AFFO, not FFO)."""
        return re.compile(rf"(?:{self.body()})", re.I)

    def distinctive(self) -> list[str]:
        """Wordings specific enough to name this measure in any company's document."""
        out = []
        for w in (*self.wordings, self.label.lower()):
            w = w.lower()
            if " " in w or "/" in w or (len(w) >= 3 and w not in COMMON_WORDS):
                out.append(w)
        return out


@dataclass(frozen=True)
class Template:
    id: str
    label: str
    sic: tuple[str, ...]
    measures: tuple[Measure, ...]

    def match(self, label: str) -> Measure | None:
        """The template measure a (normalised) label names, or None. The whole label must be the measure
        (after the usual prefixes): "Comparable sales" is, "Comparable sales ex gas, Canada" is not."""
        t = _norm(label)
        if not t:
            return None
        # a wording printed as it is wins over one reached by dropping a prefix ("Adjusted FFO" -> AFFO)
        for exact in (True, False):
            for m in self.measures:
                if _compiled(m.industry or self.id, m.key, exact).fullmatch(t):
                    return m
        return None

    def measure(self, key: str) -> Measure | None:
        base = re.sub(r"_growth$", "", key)
        return next((m for m in self.measures if m.key == base), None)


def _norm(label: str) -> str:
    t = label.lower().replace("’", "'").replace("&", " and ")
    t = re.sub(r"\((?:%|\$|x|#|\$m|\$mn|\$bn|\$b|mm|bn|m|k|000s?|bps|mboe/d|kboe/d)\)", " ", t)
    t = re.sub(r"[^a-z0-9%/.'&+ -]", " ", t)
    return re.sub(r"\s+", " ", t).strip(" .:-")


@lru_cache(maxsize=1)
def templates() -> tuple[Template, ...]:
    out = []
    for mod in lib.modules():
        if not mod.measures:
            continue  # a module nobody has written measures for has no template
        t: dict[str, Any] = {"id": mod.id, "label": mod.label, "sic": mod.sic, "measures": mod.measures}
        measures = tuple(
            Measure(
                key=str(m["key"]),
                label=str(m.get("label") or m["key"]),
                wordings=tuple(str(w) for w in m.get("wordings") or []),
                unit=str(m.get("unit") or "usd_m"),
                kind=str(m.get("kind") or "flow"),
                breakdown_of=str(m.get("breakdown_of") or ""),
                industry=str(t["id"]),
            )
            for m in t.get("measures") or []
        )
        out.append(
            Template(str(t["id"]), str(t.get("label") or t["id"]), tuple(t.get("sic") or ()), measures)
        )
    return tuple(out)


@lru_cache(maxsize=512)
def _compiled(template_id: str, key: str, exact: bool = False) -> re.Pattern[str]:
    tpl = template_by_id(template_id)
    m = tpl.measure(key) if tpl else None
    if m is None:
        return re.compile(r"$^")
    return m.exact() if exact else m.pattern()


def combine(parts: list[Template]) -> Template | None:
    """One template from several (a company in more than one industry), in order: the first template
    that has a key keeps it. Its id joins the parts' ids with "+"."""
    parts = list({t.id: t for t in parts if t}.values())
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    seen: set[str] = set()
    measures = []
    for t in parts:
        for m in t.measures:
            if m.key not in seen:
                seen.add(m.key)
                measures.append(m)
    return Template(
        "+".join(t.id for t in parts),
        " + ".join(t.label for t in parts),
        tuple(dict.fromkeys(s for t in parts for s in t.sic)),
        tuple(measures),
    )


def template_by_id(template_id: str) -> Template | None:
    return next((t for t in templates() if t.id == template_id), None)


def template_for_sic(sic: str) -> Template | None:
    """The template for an SEC SIC code: the longest matching prefix wins; None when no template covers
    the industry (the generic reader is used then)."""
    code = (sic or "").strip().split(" ")[0]
    if not code:
        return None
    best: tuple[int, Template] | None = None
    for t in templates():
        for p in t.sic:
            if code.startswith(p) and (best is None or len(p) > best[0]):
                best = (len(p), t)
    return best[1] if best else None


def industry_for_sic(sic: str) -> str:
    t = template_for_sic(sic)
    return t.id if t else ""


def measure_for_key(key: str) -> Measure | None:
    """The template measure with this line key in any industry (first template wins)."""
    base = re.sub(r"_growth$", "", key)
    for t in templates():
        for m in t.measures:
            if m.key == base:
                return m
    return None


def all_measures() -> list[Measure]:
    return [m for t in templates() for m in t.measures]


__all__ = [
    "KINDS",
    "UNITS",
    "Measure",
    "Template",
    "all_measures",
    "combine",
    "industry_for_sic",
    "measure_for_key",
    "template_by_id",
    "template_for_sic",
    "templates",
]
