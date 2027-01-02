"""Operating figures of a company that sells through stores, read from its annual report and year-end release:
comparable sales with traffic and ticket, the store roll-forward, selling space, what an extra week added,
the online share, capital spending by purpose, and each segment's sales, profit, stores and comparable sales.

Companies print these in tables no XBRL tag covers ("Comparable sales change | (3.7)% | 2.2% | 12.7%",
"Beginning store count / Opened / Closed / Ending store count", "Unit counts at period end"). Which rows
mean what is data: ``store_tables`` of the industry module in ``industry_library.json`` (row and sentence
patterns per measure). This file only knows how such tables are laid out, so another industry that runs
on locations needs an entry there, not code.

What keeps a wrong figure out:

* a table is read only when its columns can be dated, and only whole fiscal years are read from it. A year
  printed alone ("2023") is counted back from the document's own fiscal year end, because companies name
  years differently (a year ended January 2024 is "2024" at one retailer and "2023" at the next);
* a row needs as many cells as the header has columns; otherwise it is not read;
* openings and closings are kept only when opening count + opened - closed = closing count;
* capital spending by purpose is kept only when the parts add up to the total printed under them;
* two different figures for the same measure and year inside one document leave both out;
* an average ticket in dollars is not a change in the average ticket: a percentage measure is read only
  from a percentage.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from functools import lru_cache
from typing import Any

from erw.ingest import industry_library
from erw.ingest import release_tables as rt

COMPANY = ""  # the scope of a figure for the whole company
_DUR_FY = re.compile(
    r"\b(?:(?:twelve|12)\s+months|5[23]\s*-?\s*weeks|fiscal\s+years?|years?)\s+ended|full[- ]year|annual",
    re.I,
)
_DUR_OTHER = re.compile(
    r"\b(?:(?:three|six|nine|3|6|9)\s+months|1[2-7]\s*-?\s*weeks|2[46-8]\s*-?\s*weeks|3[69]\s*-?\s*weeks|"
    r"quarters?)\b",
    re.I,
)
_CHANGE = re.compile(r"\bchange\b|\bvs\.?\b|potential|% of|\bvariance\b|incr|decr", re.I)
_YEAR_CELL = re.compile(r"^(?:fiscal(?:\s+year)?\s+|FY\s?)?(20\d\d)(?:\s*\([a-z0-9]+\))?[,*]?$", re.I)
_EDGE = re.compile(r"^(?:beginning|(end(?:ing)?))$", re.I)
_NOTE = re.compile(r"(?:\(\s*[a-z0-9]{1,2}\s*\)|[*†‡]+)+\s*$", re.I)
_EMPTY = re.compile(r"^(?:n/?[am]\.?|nm|np|[—–-]+%?)$", re.I)
_ZERO = re.compile(r"^[—–-]+\s*%$")  # "—%": the company prints a change of nil
_INVISIBLE = dict.fromkeys(map(ord, "​‌‍﻿"), None)


@dataclass(frozen=True)
class Figure:
    key: str  # comp, traffic, ticket, stores, sqft, opened, closed, extra_week_sales, ...
    scope: str  # "" = the company, else the segment's name as printed
    end: str  # fiscal year end, ISO
    value: float  # pct: a fraction; usd_m: $ millions; count: the number; sqft: millions of square feet
    unit: str
    quote: str
    where: str = "table"


@dataclass
class Read:
    figures: list[Figure] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Row:
    key: str
    unit: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class _Spec:
    rows: tuple[_Row, ...]
    sentences: tuple[_Row, ...]
    capex: tuple[_Row, ...]
    capex_total: re.Pattern[str]
    groups: tuple[_Row, ...]  # column-group heads ("Number of Stores", "Retail Square Feet")
    sections: tuple[_Row, ...]  # a heading whose "Total" row is the measure
    segment_title: re.Pattern[str]
    not_segment: re.Pattern[str]


@lru_cache(maxsize=8)
def spec(module_id: str) -> _Spec | None:
    """The module's patterns, or None when the industry has no ``store_tables``."""
    raw = industry_library.store_tables(module_id)
    if not raw:
        return None

    def rows(name: str) -> tuple[_Row, ...]:
        return tuple(
            _Row(str(r["key"]), str(r.get("unit") or "count"), re.compile(str(r["pattern"]), re.I))
            for r in raw.get(name) or []
        )

    return _Spec(
        rows("rows"),
        rows("sentences"),
        rows("capex"),
        re.compile(str(raw.get("capex_total") or r"(?!)"), re.I),
        rows("groups"),
        rows("sections"),
        re.compile(str(raw.get("segment_title") or r"(?!)"), re.I),
        re.compile(str(raw.get("not_segment") or r"(?!)"), re.I),
    )


# ------------------------------------------------------------------ the columns
@dataclass(frozen=True)
class _Col:
    end: str  # "" = not a fiscal year this document covers
    group: str = ""  # measure key of the head above it, when the head names one


def _clean(text: str) -> str:
    return " ".join(text.translate(_INVISIBLE).split())


def _cells(row: list[rt.Cell]) -> list[str]:
    return [t for c in rt.merged(row) if (t := _clean(c.text))]


def _figure(text: str) -> float | None:
    return 0.0 if _ZERO.match(text) else rt.num(text.lstrip("+"))


def _is_data(cells: list[str]) -> bool:
    return (
        len(cells) > 1
        and _figure(cells[0]) is None
        and not _YEAR_CELL.match(cells[0])
        and any(_figure(c) is not None and not _YEAR_CELL.match(c) for c in cells[1:])
        and not all(_YEAR_CELL.match(c) or _CHANGE.search(c) for c in cells[1:])
        and not any(rt.DATE.search(c) for c in cells[1:])
    )


def _back(end: str, years: int, fy_ends: Iterable[str]) -> str:
    """The fiscal year end ``years`` before ``end``: one the company filed, else the nominal date."""
    d = date.fromisoformat(end)
    want = d - timedelta(days=round(365.25 * years))
    near = [x for x in fy_ends if abs((date.fromisoformat(x) - want).days) <= 10]
    return min(near, key=lambda x: abs((date.fromisoformat(x) - want).days)) if near else want.isoformat()


def _leaf(text: str, doc_end: str, top: int | None, fy_ends: tuple[str, ...]) -> str | None:
    """The fiscal year end a header cell names; "" for a dated or change column that is not one; None when
    the cell is not a column head."""
    if m := rt.DATE.search(text):
        try:
            end = rt.iso(m.group(1), m.group(2), m.group(3))
        except ValueError:
            return ""
        known = [x for x in (*fy_ends, doc_end) if abs(_gap(x, end)) <= 3]
        return known[0] if known else ""
    if edge := _EDGE.match(text):  # "Beginning | End" under a head that names the fiscal year
        return doc_end if edge.group(1) else _back(doc_end, 1, fy_ends)
    if (m := _YEAR_CELL.match(text)) and top is not None:
        back = top - int(m.group(1))
        return _back(doc_end, back, fy_ends) if 0 <= back <= 10 else ""
    return "" if _CHANGE.search(text) else None


def _gap(a: str, b: str) -> int:
    return (date.fromisoformat(a) - date.fromisoformat(b)).days


def _dated(head: list[list[str]]) -> list[list[str]]:
    """Header rows with a date printed over two rows put back together ("February 2, | February 3," over
    "2024 | 2023")."""
    out: list[list[str]] = []
    for row in head:
        years = [c for c in row if re.fullmatch(r"20\d\d", c)]
        if out and years and len(years) == len(row):
            days = [c for c in out[-1] if rt.MONTH_DAY.search(c) and not rt.YEAR.search(c)]
            if len(days) == len(years):
                out[-1] = [f"{d.rstrip(', ')}, {y}" for d, y in zip(days, years, strict=True)]
                continue
        out.append(row)
    return out


def _columns(head: list[list[str]], doc_end: str, fy_ends: tuple[str, ...], sp: _Spec) -> list[_Col]:
    head = _dated(head)
    years = [int(m.group(1)) for r in head for c in r if (m := _YEAR_CELL.match(c))]
    top = max(years) if years else None
    if not years and not re.search(
        r"\b(?:FY ?(?:20)?\d\d|fiscal|year)\b", " ".join(c for r in head for c in r), re.I
    ):
        head = [[c for c in r if not _EDGE.match(c)] for r in head]  # the quarter's opening count, perhaps
    best: list[str] = []
    best_i = -1
    for i, row in enumerate(head):
        got = [x for c in row if (x := _leaf(c, doc_end, top, fy_ends)) is not None]
        if sum(bool(x) for x in got) >= max(1, sum(bool(x) for x in best)) and len(got) >= len(best):
            best, best_i = got, i
    if not any(best):
        return []
    n = len(best)
    ends, groups = list(best), [""] * n
    for row in head[: best_i + 1]:
        durs = [c for c in row if _DUR_FY.search(c) or _DUR_OTHER.search(c)]
        if len(durs) > 1 and n % len(durs) == 0:  # "Three Months Ended | Twelve Months Ended"
            for k in range(n):
                head_k = durs[k // (n // len(durs))]
                if _DUR_OTHER.search(head_k) and not _DUR_FY.search(head_k):
                    ends[k] = ""
        elif len(durs) == 1 and _DUR_OTHER.search(durs[0]) and not _DUR_FY.search(durs[0]):
            ends = [""] * n
        named = [next((g.key for g in sp.groups if g.pattern.search(_label(c))), "") for c in row]
        named = [g for g in named if g]
        if named and n % len(named) == 0:
            groups = [named[k // (n // len(named))] for k in range(n)]
        elif named and len(named) == 1:
            groups = [named[0]] * n
    return [_Col(e, g) for e, g in zip(ends, groups, strict=True)]


# ------------------------------------------------------------------ values
SQFT_MAX = 1_300.0  # millions


def _value(text: str, v: float, unit: str, scale: int) -> float | None:
    if unit == "pct":
        # a change is printed as a percentage; "$58.96" is the ticket itself, not its change
        return None if "$" in text else v / 100
    if "%" in text:
        return None  # "Operating income | 5.2%": the margin, not the amount
    if unit == "usd_m":
        return v * scale / 1e6 if scale else None
    if unit == "sqft":  # millions of square feet: printed in full, in thousands or in millions
        x = abs(v)
        if x >= 5e3:
            return v / 1e6 if x >= 5e6 else v / 1e3
        if scale == 1_000:
            return v / 1e3
        # no retailer has more than about 1.2 billion square feet: a larger figure is in an unstated unit
        return v if x <= SQFT_MAX else None
    return v


def _sane(key: str, v: float, unit: str) -> bool:
    if unit == "pct":  # traffic and ticket move a few points a year; "60.35" is a ticket in dollars
        return abs(v) <= (0.35 if key in ("traffic", "ticket") else 0.8)
    if key in ("stores", "sqft", "stores_begin"):
        return v > 0
    return True


def _label(text: str) -> str:
    prev = None
    while prev != text:
        prev, text = text, _NOTE.sub("", text).strip().rstrip(":").strip()
    return text


def _scale(text: str) -> int:
    m = rt.SCALE.search(text)
    return rt._SCALES.get((m.group(1) or m.group(2)).lower(), 0) if m else 0


def _total_row(label: str, own: frozenset[str]) -> bool:
    words = [w for w in re.findall(r"[a-z]+", label.lower()) if w not in own]
    return words in ([], ["total"], ["total", "company"], ["company", "total"], ["consolidated"])


def _parts(rows: list[list[str]]) -> list[list[list[str]]]:
    """One printed table can hold several, each under its own dated heads ("Sales by Category", then
    "Store Activity | For the Year Ended | January 28, 2022"): a run of heads with a date or year in it,
    after figures, starts the next one."""
    cuts = [0]
    i = 0
    seen_data = False
    while i < len(rows):
        if _is_data(rows[i]):
            seen_data = True
            i += 1
            continue
        j = i
        while j < len(rows) and not _is_data(rows[j]):
            j += 1
        run = rows[i:j]
        dated = any(_YEAR_CELL.match(c) or rt.DATE.search(c) for r in run for c in r)
        if seen_data and dated and j < len(rows):
            cuts.append(i)
            seen_data = False
        i = j
    return [rows[a:b] for a, b in zip(cuts, [*cuts[1:], len(rows)], strict=True)]


def _heading_scope(rows: list[list[str]], title: str, sp: _Spec, own: frozenset[str]) -> str:
    """The segment a table is about: named by its heading ("Walmart U.S. Segment"), or a short heading over
    a table with a segment's sales, profit and comparable sales together ("Marmaxx")."""
    for text in (title, rows[0][0] if len(rows[0]) == 1 else ""):
        if m := sp.segment_title.search(text):
            return _clean(m.group(1))
    name = _label(title)
    if not name or len(name.split()) > 4 or len(name) > 40 or sp.not_segment.search(name):
        return COMPANY
    keys = {s.key for r in rows for s in sp.rows if s.pattern.search(_label(r[0]))}
    if not {"seg_sales", "seg_op_income", "comp"} <= keys:
        return COMPANY
    if not name.isupper():
        return name
    return " ".join(w if len(w) <= 3 or w.lower() in own else w.title() for w in name.split())


def _read_table(
    rows: list[list[str]], lead: str, title: str, doc: Doc, sp: _Spec, scale0: int
) -> tuple[list[Figure], list[str]]:
    n_head = next((i for i, r in enumerate(rows) if _is_data(r)), len(rows))
    if n_head == len(rows):
        return [], []
    # the first data row may stand under a heading row that belongs to the body ("Revenues:")
    cols = _columns(rows[:n_head], doc.end, doc.fy_ends, sp)
    if not cols:
        return [], []
    head_text = " ".join(c for r in rows[:n_head] for c in r)
    scale = _scale(f"{head_text} {lead}") or scale0
    scope = _heading_scope(rows, title, sp, doc.own)
    if not scope and any(re.match(r"segment\b", r[0], re.I) for r in rows[n_head:]):
        return [], []  # a segment's table whose heading does not name it: not the company's figures
    section = next((s for s in sp.sections if s.pattern.search(_label(rows[0][0]))), None)
    out: list[Figure] = []
    left: list[str] = []
    capex: dict[str, list[tuple[str, list[float | None]]]] = {"parts": [], "total": []}
    excluding = False
    for r in rows[n_head:]:
        label = _label(r[0])
        vals = r[1:]
        if len(r) == 1:
            excluding = bool(re.search(r"\bexclud|\bex[- ]", label, re.I))
            got = next((s for s in sp.sections if s.pattern.search(label)), None)
            section = got or section
            continue
        if excluding:
            continue  # "Excluding fuel": a second version of the rows above
        if len(vals) != len(cols):
            continue
        nums = [_figure(c) for c in vals]
        row = next((s for s in sp.rows if s.pattern.search(label)), None)
        hits: list[tuple[int, str, str]] = []  # column, key, unit
        if row is not None and not any(c.group and c.group != row.key for c in cols):
            hits = [(i, row.key, row.unit) for i in range(len(cols))]
        elif _total_row(label, doc.own):
            if any(c.group for c in cols):
                unit_of = {g.key: g.unit for g in sp.groups}
                hits = [(i, c.group, unit_of[c.group]) for i, c in enumerate(cols) if c.group]
            elif section is not None:
                hits = [(i, section.key, section.unit) for i in range(len(cols))]
        if not hits:
            for name, match in (
                ("total", sp.capex_total.search(label)),
                ("parts", next((c for c in sp.capex if c.pattern.search(label)), None)),
            ):
                if match:
                    key = match.key if isinstance(match, _Row) else "capex_total"
                    capex[name].append((key, nums))
                    break
            continue
        for i, key, unit in hits:
            v0 = nums[i]
            if v0 is None or not cols[i].end or _EMPTY.match(vals[i]) and not _ZERO.match(vals[i]):
                continue
            v = _value(vals[i], v0, unit, scale)
            if v is None and unit == "pct":
                left.append(f"{label}: printed as {vals[i]}, which is not a {unit.replace('_', ' ')} figure")
                break
            if v is None or not _sane(key, v, unit) or (key.startswith("seg_") and not scope):
                continue
            out.append(
                Figure(
                    key, scope, cols[i].end, round(v, 6), unit, f"{(title or lead)[:80]} | {label}: {vals[i]}"
                )
            )
    out += _capex(capex, cols, scale, left)
    return out, left


def _capex(
    found: dict[str, list[tuple[str, list[float | None]]]], cols: list[_Col], scale: int, left: list[str]
) -> list[Figure]:
    """Capital spending by purpose, for the years in which the parts add up to the printed total."""
    if not found["total"] or len(found["parts"]) < 2 or not scale:
        return []
    out = []
    _key, total = found["total"][-1]
    for i, c in enumerate(cols):
        t = total[i]
        parts = [(k, v[i] or 0.0) for k, v in found["parts"]]
        if not c.end or not t:
            continue
        if abs(sum(v for _k, v in parts) - t) > max(2.0, 0.005 * abs(t)):
            left.append(f"Capital spending by purpose for the year ended {c.end}: the parts do not add up")
            continue
        by: dict[str, float] = {}
        for k, v in parts:
            by[k] = by.get(k, 0.0) + v
        out += [
            Figure(
                k,
                COMPANY,
                c.end,
                round(v * scale / 1e6, 4),
                "usd_m",
                f"Capital spending: {v:,.0f} of {t:,.0f}",
            )
            for k, v in by.items()
        ]
    return out


# ------------------------------------------------------------------ text
def _sentences(text: str, doc: Doc, sp: _Spec) -> list[Figure]:
    out = []
    from erw.ingest import kpi_values as kvv

    for s in kvv.sentences(text):
        if kvv.FORWARD.search(s) or kvv.NOT_A_RESULT.search(s):
            continue
        said: set[str] = set()
        for row in sp.sentences:
            m = None if row.key in said else row.pattern.search(s)
            if not m:
                continue
            said.add(row.key)
            # a pattern with two word orders names its second figure v2/u2
            named = {
                k.rstrip("23"): v for k, v in sorted(m.groupdict().items(), reverse=True) if v is not None
            }
            # a date in the sentence must be the year end the document reports
            dates = [rt.iso(*d.groups()) for d in rt.DATE.finditer(s) if _valid(d)]
            if dates and not any(abs(_gap(doc.end, d)) <= 3 for d in dates):
                continue
            v = rt.num(str(named.get("v") or ""))
            if v is None:
                continue
            if named.get("down"):
                v = -abs(v)
            if row.unit == "pct":
                v /= 100
            elif row.unit == "usd_m":
                word = str(named.get("u") or "").lower()
                if word not in ("million", "billion"):
                    continue
                v *= 1000 if word == "billion" else 1
            elif row.unit == "sqft" and str(named.get("u") or "").lower() != "million":
                continue  # square feet are kept in millions
            end = doc.end
            if row.key == "extra_week_sales":
                end = _long_year(doc)  # the week belongs to the 53-week year, whichever year's report says so
            elif named.get("y") and (e := _named_year(named["y"], doc)) is not None:
                end = e
            elif named.get("prev"):  # "compared to 2020": the year after the one named
                end = _named_year(str(int(named["prev"]) + 1), doc) or ""
            if end and _sane(row.key, v, row.unit):
                out.append(Figure(row.key, COMPANY, end, round(v, 6), row.unit, s[:300], "text"))
    return out


def _long_year(doc: Doc) -> str:
    """The latest 53-week year among those the document covers, "" when there is none."""
    ends = sorted({*doc.fy_ends, doc.end})
    long = [
        b
        for a, b in zip(ends, ends[1:], strict=False)
        if _gap(b, a) == 371 and 0 <= _gap(doc.end, b) <= 3 * 371
    ]
    return long[-1] if long else ""


def _valid(m: re.Match[str]) -> bool:
    try:
        rt.iso(*m.groups())
    except ValueError:
        return False
    return True


def _named_year(text: str, doc: Doc) -> str | None:
    """The fiscal year end of a year named in a sentence, when the document says what it calls its own
    year; "" when it cannot be placed, None when no year is named."""
    y = int(text) if len(text) == 4 else 2000 + int(text)
    if doc.year_name is None:
        return ""
    back = doc.year_name - y
    return _back(doc.end, back, doc.fy_ends) if 0 <= back <= 4 else ""


# ------------------------------------------------------------------ the document
@dataclass(frozen=True)
class Doc:
    end: str  # the fiscal year end the document reports
    fy_ends: tuple[str, ...] = ()
    own: frozenset[str] = frozenset()  # words of the company's name ("TJX Total" is the company's total)
    year_name: int | None = None  # what the company calls the year ("fiscal 2023")


YEAR_NAME = re.compile(r"\b(?:fiscal(?:\s+year)?|full[- ]year)\s+(20\d\d)\b", re.I)


_YEAR = re.compile(r"\b(20\d\d)\b")


def year_name(text: str, end: str) -> int | None:
    """What the company calls the fiscal year ended ``end`` (the calendar year it ends in, or the one
    before), or None when the document does not settle it.

    The definition decides ("fiscal 2023, which ended on February 2, 2024"; "the fiscal year ended
    February 3, 2024 ("fiscal 2024")"). Without one, a name counts only when it is used four times as often
    as the other: an annual report also names the year ahead in its outlook."""
    y = int(end[:4])
    named_votes: list[int] = []
    votes: list[int] = []
    for d in rt.DATE.finditer(text):
        if not _valid(d) or abs(_gap(rt.iso(*d.groups()), end)) > 3:
            continue
        before, after = text[max(0, d.start() - 90) : d.start()], text[d.end() : d.end() + 40]
        if not re.search(r"\bend(?:ed|ing|s)?\b", before, re.I):
            continue
        named = re.search(r"^\s*\(\W?\s*(?:or |referred to as )?\W?fiscal(?: year)? (20\d\d)", after, re.I)
        prior = [int(m.group(1)) for m in _YEAR.finditer(re.split(r"[.;]\s", rt.DATE.sub(" ", before))[-1])]
        direct = re.search(r"\bfiscal(?: year)? (20\d\d)\b(?:(?!\b20\d\d\b)[^.;]){0,60}$", before, re.I)
        if m := named or direct:
            named_votes.append(int(m.group(1)))
        elif prior:
            votes.append(prior[0])
    for said in (named_votes, votes):
        said = [v for v in said if v in (y, y - 1)]
        if said:
            best = max(set(said), key=said.count)
            return best if said.count(best) > 0.7 * len(said) else None
    found = [int(x) for x in YEAR_NAME.findall(text)]
    n = {c: found.count(c) for c in (y, y - 1)}
    best = max(n, key=lambda c: n[c])
    return best if n[best] and n[best] >= 4 * n[2 * y - 1 - best] else None


def read(html: str, module_id: str, doc: Doc) -> Read:
    """Every ``store_tables`` figure the document gives for whole fiscal years (see the module text)."""
    sp = spec(module_id)
    res = Read()
    if sp is None or not doc.end:
        return res
    blocks = rt.blocks(html)
    if doc.year_name is None:
        text = " ".join(b.text for b in blocks if b.kind == "text")
        doc = replace(doc, year_name=year_name(text, doc.end))
    found: list[Figure] = []
    lead = title = ""
    for b in blocks:
        if b.kind == "text":
            t = _clean(b.text)
            if not t:
                continue
            found += _sentences(t, doc, sp)
            lead = t[-300:]
            if len(t) <= 90 and not t.endswith("."):
                title = t
            elif len(t) > 400:
                title = ""
            continue
        rows = [c for r in b.rows if (c := _cells(r))]
        if 2 <= len(rows) <= 80:
            scale = _scale(" ".join(c for r in rows[:6] for c in r) + " " + lead)
            for k, part in enumerate(_parts(rows)):
                got, left = _read_table(part, lead if not k else "", title if not k else "", doc, sp, scale)
                found += got
                res.left_out += left
        lead = title = ""
    return _settle(found, res)


TOLERANCE = {"pct": 0.00051, "count": 0.0}


def _settle(found: list[Figure], res: Read) -> Read:
    by: dict[tuple[str, str, str], list[Figure]] = {}
    for f in found:
        by.setdefault((f.key, f.scope, f.end), []).append(f)
    kept: dict[tuple[str, str, str], Figure] = {}
    for k, fs in by.items():
        tables = [f for f in fs if f.where == "table"]
        use = tables or fs  # a table row is the measure itself; a sentence may round it
        top = max(use, key=lambda f: abs(f.value))
        others = {f.value for f in use if f.value != top.value}
        if (
            use[0].unit in ("usd_m", "count")
            and len(others) > 1
            and abs(sum(others) - top.value) <= 0.002 * top.value
        ):
            kept[k] = top  # one table prints the total and its parts: the total is the company's
            continue
        if use[0].where == "text" and use[0].unit == "usd_m":
            # "$1.7 billion" and "$1,715 million" are one figure, printed rounded once
            near = [f for f in use if abs(f.value - top.value) <= 0.05 * abs(top.value)]
            if len(near) == len(use):
                kept[k] = max(use, key=lambda f: len(f"{f.value:g}".rstrip("0")))
                continue
        tol = TOLERANCE.get(use[0].unit, 0.006 * abs(use[0].value))
        if any(abs(f.value - use[0].value) > tol for f in use):
            shown = ", ".join(f"{x:,.4g}" for x in sorted({f.value for f in use}))
            res.left_out.append(f"{k[0]} for the year ended {k[2]}: different figures ({shown}); none used")
            continue
        kept[k] = use[0]
    # traffic and ticket make up the comparable sales change; a pair that does not is something else
    for (key, scope, end), f in list(kept.items()):
        a, b = kept.get(("traffic", scope, end)), kept.get(("ticket", scope, end))
        if key == "comp" and a and b and abs((1 + a.value) * (1 + b.value) - 1 - f.value) > 0.0125:
            res.left_out.append(
                f"Traffic and ticket for the year ended {end}: do not make up the comparable sales"
            )
            kept.pop(("traffic", scope, end))
            kept.pop(("ticket", scope, end))
    # the roll-forward must close, or the openings and closings are not for the whole chain
    for (key, scope, end), f in list(kept.items()):
        if key != "stores":
            continue
        parts = [kept.get((k, scope, end)) for k in ("stores_begin", "opened", "closed")]
        if parts[0] is not None and (parts[1] or parts[2]):
            opened = abs(parts[1].value) if parts[1] else 0.0
            closed = abs(parts[2].value) if parts[2] else 0.0
            if abs(parts[0].value + opened - closed - f.value) > 0.5:
                res.left_out.append(f"Stores opened and closed in the year ended {end}: do not add up")
                kept.pop(("opened", scope, end), None)
                kept.pop(("closed", scope, end), None)
    for k in [k for k in kept if k[0] in ("opened", "closed")]:
        kept[k] = replace(kept[k], value=abs(kept[k].value))
        if ("stores_begin", k[1], k[2]) not in kept or ("stores", k[1], k[2]) not in kept:
            kept.pop(k)
    res.figures = sorted(kept.values(), key=lambda f: (f.scope, f.key, f.end))
    done = {f.end for f in res.figures if f.key.startswith("capex_")}
    res.left_out = [
        x
        for x in dict.fromkeys(res.left_out)
        if not (x.startswith("Capital spending") and any(f"ended {e}:" in x for e in done))
    ]
    return res


def merge(reads: list[tuple[str, Read]]) -> dict[tuple[str, str, str], tuple[Figure, str]]:
    """{(key, scope, year end): (figure, source)} over several documents, given newest first: the latest
    statement of a figure is the company's own correction of an earlier one."""
    out: dict[tuple[str, str, str], tuple[Figure, str]] = {}
    for source, r in reads:
        for f in r.figures:
            out.setdefault((f.key, f.scope, f.end), (f, source))
    return _one_name(out)


def _one_name(
    found: dict[tuple[str, str, str], tuple[Figure, str]],
) -> dict[tuple[str, str, str], tuple[Figure, str]]:
    """Segments a company renamed without changing ("Sam's Club", then "Sam's Club U.S."): two names that
    print the same figures for the same years are one segment, under the newest name."""
    last: dict[str, str] = {}
    for _k, scope, end in found:
        last[scope] = max(last.get(scope, ""), end)
    names = sorted((s for s in last if s), key=lambda s: last[s], reverse=True)
    alias: dict[str, str] = {}
    for i, new in enumerate(names):
        for old in names[i + 1 :]:
            if old in alias or new in alias:
                continue
            shared = [(k, e) for k, s, e in found if s == old and (k, new, e) in found]
            same = [
                x
                for x in shared
                if abs(found[x[0], old, x[1]][0].value - found[x[0], new, x[1]][0].value) < 0.0006
            ]
            if len(same) >= 3 and len(same) >= 0.8 * len(shared):
                alias[old] = new
    out: dict[tuple[str, str, str], tuple[Figure, str]] = {}
    for (k, s, e), (f, src) in found.items():
        name = alias.get(s, s)
        if name == s or (k, name, e) not in found:
            out.setdefault((k, name, e), (replace(f, scope=name), src))
    return out


def as_rows(found: dict[tuple[str, str, str], tuple[Figure, str]]) -> list[dict[str, Any]]:
    """Plain rows, for storing and showing."""
    return [
        {
            "key": f.key,
            "scope": f.scope,
            "end": f.end,
            "value": f.value,
            "unit": f.unit,
            "quote": f.quote,
            "source": s,
        }
        for f, s in found.values()
    ]


__all__ = ["COMPANY", "Doc", "Figure", "Read", "as_rows", "merge", "read", "spec", "year_name"]
