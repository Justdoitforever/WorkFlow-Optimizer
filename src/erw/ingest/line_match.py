"""Layer 1 of reading a research document: the company's own filing lines.

A broker row (or a figure the company states on its call) maps to one of the company's XBRL lines in
Stage 3 (standard keys such as ``revenue``, its ``co.*`` statement lines and its segment members):

* by **label**: the row names the line (the company's name, filler words and plurals aside);
* by **figures**: the row's reported (actual) values equal the line's for every fiscal year they share
  (0.5%), the rule :func:`erw.ingest.user_import.reconcile_lines` uses for imported spreadsheets.

Each match says how it was made and compares every shared year, so reported actuals reconcile with the
filings (or show where they differ). Rows that match nothing stay on the template / generic layers.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from erw.engine.history import SEGMENT_PREFIX, fy_label, history_table
from erw.ingest import research_extract as rx

TOLERANCE = 0.005
# research-document key -> Stage 3 standard key
STANDARD = {
    "revenue": "revenue",
    "gross_profit": "gross_profit",
    "operating_income": "operating_income",
    "net_income": "net_income",
    "eps": "eps_diluted",
    "capex": "capex",
    "cfo": "cfo",
    "da": "da",
    "diluted_shares": "diluted_shares",
    "fin.sg_a": "sga",
    "fin.r_d": "rd",
}


@dataclass
class FilingLine:
    key: str  # Stage 3 line id (standard key or co.* id)
    label: str
    values: dict[str, float]  # "FY2025" -> value (USD millions; per share for EPS)
    stock: bool = False
    segment: bool = False


@dataclass
class LineMatch:
    metric: str
    label: str
    line_key: str
    line_label: str
    how: str  # standard | label | figures
    compared: dict[str, dict[str, float]] = field(default_factory=dict)  # FY -> {doc, filing, diff}
    reconciles: bool | None = None  # every shared year within tolerance; None when no year to compare

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def filing_lines(facts: list[dict[str, Any]]) -> list[FilingLine]:
    """The company's own lines from Stage 3 facts, by fiscal year."""
    t = history_table(facts)
    out: list[FilingLine] = []
    for store, stock in ((t.flows, False), (t.stocks, True)):
        for key, by_end in store.items():
            label = str((t.lines.get(key) or {}).get("label") or key.replace("_", " "))
            vals = {fy_label(end): float(v) for end, v in by_end.items()}
            out.append(FilingLine(key, label, vals, stock, key.startswith(SEGMENT_PREFIX)))
    return out


def _words(text: str) -> str:
    """A label's words without the company's name, filler words, plurals and units."""
    t = rx.norm(rx.drop_company(re.sub(r"\(.*?\)|\[.*?\]", " ", text)))
    t = re.sub(r"\b(?:total|net|reported|the|and|of|for|segment|member|revenues?|sales)\b", " ", t)
    return " ".join(rx.singular(w) for w in re.findall(r"[a-z0-9]+", t))


def _compare(doc: dict[str, float], line: FilingLine) -> tuple[dict[str, dict[str, float]], bool | None]:
    shared = [p for p in doc if p in line.values and abs(line.values[p]) >= 1e-9]
    out = {}
    ok = True
    for p in sorted(shared):
        d, f = doc[p], line.values[p]
        diff = (d - f) / abs(f)
        out[p] = {"doc": round(d, 6), "filing": round(f, 6), "diff": round(diff, 5)}
        if abs(diff) > TOLERANCE and abs(d - f) > 0.5:
            ok = False
    return out, (ok if shared else None)


def match(values: list[dict[str, Any]], lines: list[FilingLine]) -> list[LineMatch]:
    """One match per document line (metric + label) that maps to a filing line. ``values`` are the stored
    research-document values (``research_docs`` records); only reported (actual) figures are compared."""
    rows: dict[tuple[str, str], dict[str, float]] = {}
    for v in values:
        metric = str(v.get("metric") or "")
        if not metric or metric.endswith("_growth") or metric.startswith("multiple."):
            continue
        if v.get("unit") not in ("usd_m", "usd") or not re.fullmatch(r"FY20\d\d", str(v.get("period"))):
            continue
        row = rows.setdefault((metric, str(v.get("label") or "")), {})
        if v.get("role") == "actual" or v.get("kind") == "reported":
            row.setdefault(str(v["period"]), float(v["value"]))
    by_key = {ln.key: ln for ln in lines}
    out: list[LineMatch] = []
    taken: set[str] = set()
    for (metric, label), doc in rows.items():
        best: tuple[tuple[int, int, float], FilingLine, str] | None = None
        std = STANDARD.get(metric)
        if std and std in by_key:
            best = ((3, 0, 0.0), by_key[std], "standard")
        else:
            words = set(_words(label).split())
            for ln in lines:
                if ln.key in taken or ln.key in STANDARD.values():
                    continue
                theirs = set(_words(ln.label).split())
                same_name = bool(words) and words == theirs
                compared, ok = _compare(doc, ln)
                if not same_name and not ok:
                    continue  # figures must agree when the names differ
                overlap = len(words & theirs) / max(len(words | theirs), 1)
                score = (2 if same_name else 1, len(compared), overlap)
                if best is None or score > best[0]:
                    best = (score, ln, "label" if same_name else "figures")
        if best is None:
            continue
        _, ln, how = best
        compared, ok = _compare(doc, ln)
        taken.add(ln.key)
        out.append(LineMatch(metric, label, ln.key, ln.label, how, compared, ok))
    return out


__all__ = ["STANDARD", "FilingLine", "LineMatch", "filing_lines", "match"]
