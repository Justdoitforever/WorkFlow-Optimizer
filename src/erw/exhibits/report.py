"""Exhibits inside the Stage 6 report: placement, numbering, references and suggestions.

The payload keeps ``exhibits: [{id, chart, section_id, title, caption, settings}]`` (erw.domain.stages.
stage6_view.Exhibit). An exhibit sits at the end of its section, in list order. Numbers follow reading
order (section order, then list order), so they renumber themselves when sections or exhibits move.

Text refers to an exhibit with its tag, ``[[ex_1a2b]]``; every rendering (preview, Coverage, Markdown,
PDF) shows it as "Exhibit 4". A tag whose exhibit was removed shows as "Exhibit ?" and the checks panel
flags it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from erw.exhibits import catalog
from erw.exhibits.catalog import Built, ChartDef
from erw.exhibits.data import ReportData

REF = re.compile(r"\[\[(ex_[0-9a-z]{3,12})\]\]")
MAX_DEFAULT_PER_SECTION = 4


def new_id(taken: set[str] | None = None, seed: str = "") -> str:
    """A fresh exhibit id. With ``seed`` (a chart key) the id is the same every time it is free, so a
    drafted text that cites a proposed exhibit still finds it when the agent runs again."""
    taken = taken or set()
    if seed:
        eid = f"ex_{hashlib.sha1(seed.encode()).hexdigest()[:4]}"
        if eid not in taken:
            return eid
    while True:
        eid = f"ex_{uuid4().hex[:4]}"
        if eid not in taken:
            return eid


def exhibits(view: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in view.get("exhibits") or [] if isinstance(e, dict) and e.get("id") and e.get("chart")]


def ordered(view: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    """(number, exhibit) in reading order. Exhibits whose section is gone come last."""
    order = {s.get("id"): i for i, s in enumerate(view.get("sections") or [])}
    ex = exhibits(view)
    keyed = sorted(range(len(ex)), key=lambda i: (order.get(ex[i].get("section_id"), len(order)), i))
    return [(n, ex[i]) for n, i in enumerate(keyed, start=1)]


def numbers(view: dict[str, Any]) -> dict[str, int]:
    return {e["id"]: n for n, e in ordered(view)}


def in_section(view: dict[str, Any], section_id: str) -> list[tuple[int, dict[str, Any]]]:
    return [(n, e) for n, e in ordered(view) if e.get("section_id") == section_id]


def orphans(view: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    ids = {s.get("id") for s in view.get("sections") or []}
    return [(n, e) for n, e in ordered(view) if e.get("section_id") not in ids]


def resolve_refs(text: str, nums: dict[str, int]) -> str:
    """``[[ex_1a2b]]`` -> "Exhibit 4" ("Exhibit ?" when that exhibit is no longer in the report)."""
    return REF.sub(lambda m: f"Exhibit {nums.get(m.group(1), '?')}", text or "")


def broken_refs(view: dict[str, Any]) -> list[tuple[str, str]]:
    """(section title, tag) for every reference to an exhibit that is not in the report."""
    nums = numbers(view)
    out = []
    for s in view.get("sections") or []:
        for m in REF.finditer(s.get("body") or ""):
            if m.group(1) not in nums:
                out.append((str(s.get("title", "")), m.group(0)))
    return out


# ------------------------------------------------------------------ edits
def _with(view: dict[str, Any], ex: list[dict[str, Any]]) -> dict[str, Any]:
    out = dict(view)
    out["exhibits"] = ex
    return out


def add(view: dict[str, Any], chart: str, section_id: str, **fields: Any) -> tuple[dict[str, Any], str]:
    ex = exhibits(view)
    eid = new_id({e["id"] for e in ex})
    item = {"id": eid, "chart": chart, "section_id": section_id, "title": "", "caption": "", "settings": ""}
    item.update({k: v for k, v in fields.items() if k in item and v is not None})
    return _with(view, [*ex, item]), eid


def remove(view: dict[str, Any], eid: str) -> dict[str, Any]:
    return _with(view, [e for e in exhibits(view) if e["id"] != eid])


def update(view: dict[str, Any], eid: str, **fields: Any) -> dict[str, Any]:
    return _with(
        view,
        [
            {**e, **{k: v for k, v in fields.items() if k in ("title", "caption", "settings", "section_id")}}
            if e["id"] == eid
            else e
            for e in exhibits(view)
        ],
    )


def move(view: dict[str, Any], eid: str, delta: int) -> dict[str, Any]:
    """Move an exhibit up or down within reading order; past the first or last exhibit of its section it
    moves into the neighbouring section."""
    seq = [e for _, e in ordered(view)]
    idx = next((i for i, e in enumerate(seq) if e["id"] == eid), None)
    if idx is None:
        return view
    secs = [s.get("id") for s in view.get("sections") or []]
    me = dict(seq[idx])
    j = idx + delta
    if 0 <= j < len(seq) and seq[j].get("section_id") == me.get("section_id"):
        seq[idx], seq[j] = seq[j], me
    elif me.get("section_id") in secs:
        k = secs.index(me["section_id"]) + delta
        if 0 <= k < len(secs):
            me["section_id"] = secs[k]
            seq.pop(idx)
            # entering from below: last in the section above; from above: first in the section below
            same = [i for i, e in enumerate(seq) if e.get("section_id") == secs[k]]
            pos = (same[-1] + 1 if same else len(seq)) if delta < 0 else (same[0] if same else len(seq))
            seq.insert(pos, me)
    return _with(view, seq)


def remove_section_exhibits(view: dict[str, Any], section_id: str) -> dict[str, Any]:
    return _with(view, [e for e in exhibits(view) if e.get("section_id") != section_id])


# ------------------------------------------------------------------ suggestions
def section_for(c: ChartDef, sections: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The report section a chart belongs in: the first of its keywords that a section title contains."""
    secs = [s for s in sections if "disclos" not in str(s.get("title", "")).lower()]
    for kw in c.sections:
        for s in secs:
            if kw in str(s.get("title", "")).lower():
                return s
    return secs[0] if secs else None


@dataclass
class Suggestion:
    chart: ChartDef
    reason: str
    section_id: str
    section_title: str
    placed: int = 0  # how many times it is already in the report


def suggestions(d: ReportData, view: dict[str, Any]) -> list[Suggestion]:
    """Every exhibit that applies to this company, with the reason and the section it would go in."""
    sections = view.get("sections") or []
    used: dict[str, int] = {}
    for e in exhibits(view):
        used[e["chart"]] = used.get(e["chart"], 0) + 1
    out = []
    for c, why in catalog.available(d):
        s = section_for(c, sections)
        out.append(
            Suggestion(
                c, why, str((s or {}).get("id", "")), str((s or {}).get("title", "")), used.get(c.key, 0)
            )
        )
    return out


def default_set(d: ReportData, view: dict[str, Any]) -> list[dict[str, str]]:
    """The default exhibit set, following the reference reports: a front section with the price chart,
    key financials and valuation summary; the business and estimates sections with revenue, segment, margin
    and EPS charts; the valuation section with the football field, scenarios and a sensitivity grid; the
    risk section with the catalyst timeline. Only charts that apply and are not in the report yet; at most
    four per section."""
    per: dict[str, int] = {}
    out = []
    have = {e["chart"] for e in exhibits(view)}
    for e in exhibits(view):
        per[e.get("section_id", "")] = per.get(e.get("section_id", ""), 0) + 1
    sug = [s for s in suggestions(d, view) if s.chart.default and s.chart.key not in have and s.section_id]
    sug.sort(key=lambda s: (s.chart.front or 99, s.chart.order))
    # one revenue-split chart by default: the axis with the most lines (others stay in the suggestions)
    splits = {a.axis: len(a.members) for a in d.axes()}
    if not any(c.startswith("segments_") for c in have) and splits:
        best = max(splits, key=lambda k: (k != "geography", splits[k]))
        sug = [s for s in sug if not s.chart.key.startswith("segments_") or s.chart.key == f"segments_{best}"]
    for s in sug:
        if per.get(s.section_id, 0) >= MAX_DEFAULT_PER_SECTION:
            continue
        per[s.section_id] = per.get(s.section_id, 0) + 1
        out.append(
            {
                "chart": s.chart.key,
                "section_id": s.section_id,
                "section_title": s.section_title,
                "reason": s.reason,
            }
        )
    return out


# ------------------------------------------------------------------ building (memoised)
_CACHE: OrderedDict[str, Built] = OrderedDict()
_CACHE_SIZE = 64  # a built Plotly figure is 0.3 to 1 MB of objects: a few versions of one report
VIEW_KEYS = ("price_target", "risks", "catalysts")  # the view fields charts read


def data_key(d: ReportData) -> str:
    """Digest of everything a chart can read (so an edit to report text never rebuilds charts)."""
    blob = json.dumps(
        [
            d.ticker,
            d.as_of,
            d.hist.flows,
            d.hist.stocks,
            d.forecast,
            d.valuation,
            d.business.get("industry_pack_id"),
            {k: d.view.get(k) for k in VIEW_KEYS},
            d.street_rows,
            d.broker_views,
            d.broker_history,
            d.kpis,
            d.quarter_lines,
            d.quarter_lines_error,
            d.prices[-1:] + [len(d.prices)] if d.prices else [],  # type: ignore[operator]
        ],
        sort_keys=True,
        default=str,
    )
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


def built(d: ReportData, e: dict[str, Any], key: str | None = None) -> Built:
    """The exhibit's figure / table (memoised on the data digest, chart and settings)."""
    key = key or data_key(d)
    k = f"{key}|{e.get('chart')}|{e.get('settings', '')}"
    hit = _CACHE.get(k)
    if hit is not None:
        _CACHE.move_to_end(k)
        return hit
    b = catalog.build(str(e.get("chart")), d, {"settings": e.get("settings", "")})
    _CACHE[k] = b
    while len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)
    return b


def title(e: dict[str, Any], b: Built) -> str:
    """The exhibit's title: the analyst's takeaway if written, else the chart's computed one."""
    return str(e.get("title") or "").strip() or b.takeaway or (catalog.get(str(e.get("chart"))) or _NAME).name


class _Name:
    name = "Exhibit"


_NAME = _Name()


def chart_name(e: dict[str, Any]) -> str:
    return (catalog.get(str(e.get("chart"))) or _NAME).name


# ------------------------------------------------------------------ Markdown
def table_markdown(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    head, *body = rows
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in body]
    return "\n".join(lines)


def exhibit_markdown(n: int, e: dict[str, Any], b: Built, image: str = "") -> str:
    """One exhibit as Markdown: bold numbered title, units, the table or an image link, source, caption."""
    parts = [f"**Exhibit {n}: {title(e, b)}**"]
    if b.units:
        parts.append(f"*{b.units}*")
    if b.table:
        parts.append(table_markdown(b.table))
    elif image:
        parts.append(f"![Exhibit {n}]({image})")
    elif b.missing:
        parts.append(f"*({b.missing})*")
    else:
        name = (catalog.get(str(e.get("chart"))) or _NAME).name
        parts.append(f"*[Chart: {name}; see the PDF export]*")
    if b.note:
        parts.append(f"*{b.note}*")
    if b.source:
        parts.append(f"*{b.source}*")
    if (e.get("caption") or "").strip():
        parts.append(str(e["caption"]).strip())
    return "\n\n".join(parts)


def markdown(view: dict[str, Any], d: ReportData | None, images: dict[str, str] | None = None) -> str:
    """The report as Markdown with exhibits under their sections and references resolved."""
    nums = numbers(view)
    images = images or {}
    key = data_key(d) if d is not None else ""
    parts = []
    if (view.get("report_title") or "").strip():
        parts.append(f"# {view['report_title'].strip()}")
    for s in view.get("sections") or []:
        body = resolve_refs((s.get("body") or "").strip(), nums)
        exs = in_section(view, str(s.get("id")))
        if not body and not exs:
            continue
        chunk = [f"## {str(s.get('title', '')).strip()}"]
        if body:
            chunk.append(body)
        for n, e in exs:
            b = built(d, e, key) if d is not None else Built(missing="report data not loaded")
            chunk.append(exhibit_markdown(n, e, b, images.get(e["id"], "")))
        parts.append("\n\n".join(chunk))
    return "\n\n".join(parts).strip() + "\n"
