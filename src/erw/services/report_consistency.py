"""Does the report agree with itself? The report's own statements compared with each other.

``report_numbers`` compares each number with the approved model. A report can pass that and still
contradict itself: two exhibits built on two bases, "does not report ARR" next to a quoted ARR, growth
that "slows" to a higher number. The rules here read the text, the tables and the exhibits together:

* ``value``: one measure, period, case and basis given with two values;
* ``availability``: a measure called not reported / not available / not forecast that the report quotes,
  tabulates or tells the reader to watch; a watch list against a forecast path the model does not have;
* ``scenario`` and ``percent``: case values in order, probability weights that give the printed result,
  "$A is x% above $B" recomputed, the rating against the printed upside;
* ``direction``: "expands from A to B", "accelerates to X", "in line with", "within guidance";
* ``heading``: a debate or question about a measure whose answer never mentions it;
* ``table``: blended, "X less Y", growth, margin, change and total rows against the rows they are made of.

No rule knows a company or an industry: the measures are the statement vocabulary, the run's own line
names and its Stage 2 KPI names. Two values on a stated different basis (GAAP and non-GAAP, before and
after stock compensation, ours and a broker's, two dates) are never compared, and a sentence the rules
cannot read is left alone. Arithmetic that cannot hold is an error; wording is a warning. Nothing is ever
changed automatically: each finding shows both statements, where they are, and what to do.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Any

from erw.domain.models import StageId
from erw.services import report_numbers as rn
from erw.services import scorecard as sc

ERROR, WARNING, PASS = "error", "warning", "pass"


@dataclass(frozen=True)
class Place:
    where: str  # "Valuation", "Exhibit 3"
    target: str  # section id, "exhibits", "fields" or "questions"


@dataclass
class Statement:
    """One number the report states, with what it is a number of."""

    key: tuple[Any, ...]
    value: float
    tol: float
    text: str
    sentence: str
    place: Place
    start: int = -1
    end: int = -1
    label: str = ""
    matched: bool = False  # equals an approved model value


@dataclass
class Contradiction:
    rule: str
    level: str
    text: str
    place: Place
    found: str = ""
    expected: str = ""
    snippet: str = ""
    start: int = -1
    end: int = -1
    column: str = ""  # the table column a row fails in


@dataclass
class Text:
    place: Place
    text: str
    findings: list[rn.Finding] = field(default_factory=list)
    kind: str = "section"  # section | exhibit | field


@dataclass
class Table:
    place: Place
    head: list[str]
    rows: list[list[str]]
    offset: int = -1


@dataclass
class Result:
    items: list[Contradiction] = field(default_factory=list)
    compared: int = 0  # statements read with a measure and a period
    tables: int = 0
    skipped: list[str] = field(default_factory=list)


# ------------------------------------------------------------------------------------ shared readers
_CLAUSE = re.compile(
    r";|\.\s|,\s(?=(?:and|but|while|whereas|against|although)\b)|\s(?:while|whereas|against)\s"
)
_BASES = (
    ("unlevered", re.compile(r"\bunlevered\b|\bFCFF\b", re.I)),
    ("after SBC", re.compile(r"\b(?:after|less|net of|minus)\s+(?:SBC|stock|share)", re.I)),
    ("before SBC", re.compile(r"\bbefore\s+(?:SBC|stock|share)", re.I)),
    ("non-GAAP", re.compile(r"non-?GAAP|\badjusted\b|\badj\.|pro[- ]forma|\bunderlying\b", re.I)),
    ("organic", re.compile(r"\borganic", re.I)),
    ("constant currency", re.compile(r"constant[- ]currency|\bcc\b", re.I)),
    (
        "rolling",
        re.compile(
            r"\b(?:LTM|TTM|NTM|trailing|next[- ]twelve|12 months to|run[- ]rate|annuali[sz]ed)\b", re.I
        ),
    ),
    ("average", re.compile(r"\baverage\b|\bmedian\b|\bmean\b", re.I)),
    ("basic", re.compile(r"\bbasic\b", re.I)),
    (
        "as first reported",
        re.compile(r"\b(?:restated|as (?:first |originally )?reported|split-adjusted)\b", re.I),
    ),
)
_FLAT_KEYS = {"price_target", "wacc", "terminal_growth", "cost_of_equity", "beta"}


def _bases(text: str) -> frozenset[str]:
    return frozenset(name for name, rx in _BASES if rx.search(text))


def _clause(sentence: str, start: int, end: int) -> str:
    """The clause of ``sentence`` a number sits in."""
    lo, hi = 0, len(sentence)
    for m in _CLAUSE.finditer(sentence):
        if m.end() <= start:
            lo = m.end()
        elif m.start() >= end:
            hi = m.start()
            break
    return sentence[lo:hi]


def _short(text: str, n: int = 150) -> str:
    text = " ".join(text.replace("**", "").split())
    text = re.sub(r"\s*\(?\[\[ex_\w+\]\](?:, \[\[ex_\w+\]\])*\)?", "", text)
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _sentences(text: str) -> Iterable[tuple[int, str]]:
    """(offset, sentence) of the prose in ``text`` (table rows are left to the table rules)."""
    pos = 0
    for m in rn._SENTENCE.finditer(text):  # noqa: SLF001 - one definition of a sentence
        yield pos, text[pos : m.start()]
        pos = m.end()
    yield pos, text[pos:]


def _prose(text: str) -> Iterable[tuple[int, str]]:
    for off, s in _sentences(text):
        if s.strip() and not s.lstrip().startswith("|"):
            yield off, s


def _measures(text: str, refs: rn.Refs) -> list[tuple[int, int, str]]:
    return [(a, b, keys[0]) for a, b, keys in rn._mentions(text, refs)]  # noqa: SLF001


def _name(key: str, refs: rn.Refs) -> str:
    m = refs.metrics.get(key)
    return m.label if m else key


# measures that answer for each other: a debate on ARR growth is answered with ARR, or net new ARR
_FAMILY = {
    "arr_growth": "arr", "net_new_arr": "arr", "fcf_margin": "fcf", "fcf_less_sbc": "fcf",
    "eps_non_gaap": "eps_diluted", "operating_margin_non_gaap": "operating_margin",
    "operating_income": "operating_margin", "operating_income_non_gaap": "operating_margin",
    "ebitda_margin": "ebitda", "crpo": "rpo", "billings_growth": "billings", "gross_profit": "gross_margin",
    "net_income": "eps_diluted", "net_margin": "eps_diluted", "net_income_non_gaap": "eps_diluted",
}  # fmt: skip


def family(key: str) -> str:
    return _FAMILY.get(key, key)


# ------------------------------------------------------------------------------------ tables
_VALUE = re.compile(
    r"^\s*\*{0,2}(?P<open>\()?(?P<s1>[-−–+])?(?:US)?(?P<cur>\$)?\s?(?P<s2>[-−–])?(?P<num>\d[\d,]*(?:\.\d+)?)"
    r"\)?\s?(?P<unit>%|x|bn|mn|m|bps?|pts?)?\)?\*{0,2}\s*$"
)


@dataclass(frozen=True)
class Cell:
    value: float
    tol: float
    unit: str
    text: str


def cell(text: str) -> Cell | None:
    """The number in a table cell (percentages as fractions), or None."""
    m = _VALUE.match(text)
    if not m:
        return None
    raw = m["num"].replace(",", "")
    dec = len(raw.split(".")[1]) if "." in raw else 0
    unit = m["unit"] or ""
    by = 0.01 if unit == "%" else 1.0
    neg = (m["s1"] in ("-", "−", "–")) or bool(m["s2"]) or bool(m["open"])
    return Cell((-1 if neg else 1) * float(raw) * by, 0.5 * 10.0**-dec * by, unit, text.strip().strip("*"))


def tables_in(text: str, place: Place) -> list[Table]:
    out: list[Table] = []
    block: list[tuple[int, str]] = []
    pos = 0

    def flush() -> None:
        rows = [
            [c.strip() for c in ln.strip().strip("|").split("|")]
            for _, ln in block
            if not set(ln.strip()) <= set("|-: ")
        ]
        if len(rows) >= 2:
            out.append(Table(place, rows[0], rows[1:], block[0][0]))
        block.clear()

    for ln in text.splitlines(keepends=True):
        if rn._ROW.match(ln.rstrip("\n")):  # noqa: SLF001
            block.append((pos, ln.rstrip("\n")))
        elif block:
            flush()
        pos += len(ln)
    if block:
        flush()
    return out


def _years(head: list[str]) -> dict[int, int]:
    """Column -> fiscal year, for the annual columns of a table."""
    out = {}
    for i, h in enumerate(head):
        ps = rn.periods(h)
        if len(ps) == 1 and not rn._QUARTER.search(h):  # noqa: SLF001
            out[i] = ps[0].year
    return out


def _table_issue(
    t: Table, level: str, text: str, found: str, expected: str, row: list[str], column: str = ""
) -> Contradiction:
    snippet = " | ".join(row)[:240]
    return Contradiction("table", level, text, t.place, found, expected, snippet, column=column)


def _merged(items: list[Contradiction]) -> list[Contradiction]:
    """One finding per table row: the first column that fails, and the names of the others."""
    out: list[Contradiction] = []
    for c in items:
        first = next((o for o in out if (o.level, o.place, o.snippet) == (c.level, c.place, c.snippet)), None)
        if first is None or not c.column or not first.column:
            out.append(c)
        elif c.column not in first.column.split(", "):
            first.column += f", {c.column}"
    for c in out:
        rest = c.column.split(", ")[1:]
        if rest:
            c.text += f" The same holds for {_join(rest)}."
    return out


_BLEND = re.compile(r"\b(?:blended|weighted (?:average|value)|weighted$)", re.I)
_LESS = re.compile(r"^(?P<a>.+?)\s+(?:less|minus|net of|excluding)\s+(?P<b>.+)$", re.I)
_UNIT_NOTE = re.compile(r"\s*\([^)]*\)\s*$")


def _blend_rows(t: Table) -> list[Contradiction]:
    """A blended row lies between the rows it blends and equals their weighted sum."""
    out: list[Contradiction] = []
    w_col = next((i for i, h in enumerate(t.head) if re.search(r"\bweight", h, re.I)), None)
    if w_col is None:
        return out
    parts: list[tuple[float, list[str]]] = []
    for row in t.rows:
        weight = cell(row[w_col]) if w_col < len(row) else None
        if not _BLEND.search(row[0]):
            if weight is not None and weight.unit == "%":
                parts.append((weight.value, row))
            else:
                parts = []
            continue
        if len(parts) < 2 or abs(sum(w for w, _ in parts) - 1.0) > 0.011:
            continue
        for i in range(1, len(t.head)):
            got = cell(row[i]) if i < len(row) and i != w_col else None
            cells = [(w, cell(r[i]) if i < len(r) else None) for w, r in parts]
            if got is None or any(c is None for _, c in cells):
                continue
            want = sum(w * c.value for w, c in cells if c)
            spread = max(abs(c.value) for _, c in cells if c)
            tol = got.tol + sum(w * c.tol for w, c in cells if c) + 0.006 * spread  # weights are rounded too
            if abs(got.value - want) > tol:
                names = " and ".join(f"{_short(r[0], 40)} {r[i]}" for _, r in parts)
                out.append(
                    _table_issue(
                        t,
                        ERROR,
                        f"the “{_short(row[0], 60)}” row shows {got.text} for {t.head[i]}, but the rows it "
                        f"blends ({names}) give {want:,.2f}. Build the row from those rows, or give it a "
                        "label that says what it is.",
                        got.text,
                        f"{want:,.2f}",
                        row,
                        t.head[i],
                    )
                )
        parts = []
    return out


def _less_rows(t: Table, refs: rn.Refs) -> list[Contradiction]:
    """ "X less Y" differs from X by Y."""
    out = []
    labels = {_UNIT_NOTE.sub("", r[0]).strip("* ").lower(): r for r in t.rows}
    years = _years(t.head)
    alias = {"fcf": "free cash flow", "sbc": "stock-based compensation"}
    for row in t.rows:
        m = _LESS.match(_UNIT_NOTE.sub("", row[0]).strip("* "))
        if not m:
            continue
        a, b = (x.strip().lower() for x in (m["a"], m["b"]))
        base = labels.get(a) or labels.get(alias.get(a, ""))
        part = labels.get(b) or labels.get(alias.get(b, ""))
        if base is None:
            continue
        gaps = {}
        for i in range(1, min(len(t.head), len(row), len(base))):
            x, y = cell(base[i]), cell(row[i])
            if x and y:
                gaps[i] = (x, y, x.value - y.value)
        sizes = [abs(g) / abs(x.value) for x, _, g in gaps.values() if x.value]
        for i, (x, y, gap) in gaps.items():
            tol = x.tol + y.tol
            p = cell(part[i]) if part and i < len(part) else None
            if p is not None:
                bad, want = abs(gap - abs(p.value)) > tol + p.tol, f"{x.value - abs(p.value):,.1f}"
            else:
                # Y is not printed: it is positive (a cost), and it was visible in the other columns
                other = max((s for s in sizes), default=0.0)
                bad = gap < -tol or (abs(gap) <= max(2 * tol, 0.012 * abs(x.value)) and other > 0.05)
                want = f"less than {x.text}"
                year = years.get(i)
                held = [
                    abs(v)
                    for c in ("", "base")
                    for v in [refs.series.get("sbc", {}).get(c, {}).get(year or 0)]
                    if v is not None
                ]
                if not bad and held and b in ("sbc", "stock-based compensation", "stock compensation"):
                    scale = rn._unit_of(row[0], *t.head) or 1.0  # noqa: SLF001
                    bad = abs(gap * scale - held[0]) > 0.15 * held[0] + 2 * tol * scale
                    want = f"{x.value - held[0] / scale:,.1f}"
            if bad:
                out.append(
                    _table_issue(
                        t,
                        ERROR,
                        f"“{_short(row[0], 60)}” is {y.text} and “{_short(base[0], 60)}” {x.text} for "
                        f"{t.head[i]}, so the {m['b'].strip()} taken off cannot be read from the two rows: "
                        "they are on different bases. Show both on one basis, or label the basis of each.",
                        y.text,
                        want,
                        row,
                        t.head[i],
                    )
                )
    return out


def _ratio_rows(t: Table, refs: rn.Refs) -> list[Contradiction]:
    """Growth rows against the row they grow, margin rows against their numerator and revenue."""
    out: list[Contradiction] = []
    years = _years(t.head)
    if len(years) < 2:
        return out
    cols = sorted(years, key=lambda i: years[i])
    by_key: dict[str, list[str]] = {}
    for row in t.rows:
        label = _UNIT_NOTE.sub("", row[0]).strip("* ")
        ms = _measures(label, refs)
        whole = ms and ms[0][1] - ms[0][0] >= len(label) - 2
        if whole and not re.search(r"growth", label, re.I):
            by_key.setdefault(ms[0][2], row)
    prev: list[str] | None = None
    for row in t.rows:
        label = _UNIT_NOTE.sub("", row[0]).strip("* ")
        gm = re.search(r"\b(?:growth|yoy|y/y|change)\b", label, re.I)
        if gm and any(m[2] == "growth52" for m in _measures(label, refs)):
            continue  # a 53rd week is taken out of it, so it is not the growth of the revenue row
        if gm:
            named = _measures(label[: gm.start()], refs)
            src = by_key.get(named[0][2]) if named else prev if gm.start() == 0 else None
            for a, b in pairwise(cols) if src else []:
                if max(a, b) >= min(len(row), len(src or [])):
                    continue
                g, v0, v1 = cell(row[b]), cell(src[a]), cell(src[b])  # type: ignore[index]
                if g is None or g.unit != "%" or v0 is None or v1 is None or v0.value <= 0:
                    continue
                want = v1.value / v0.value - 1
                tol = g.tol + (v1.tol + v0.tol * abs(v1.value / v0.value)) / v0.value + 1e-6
                if years[b] - years[a] > 1:
                    if abs(g.value - want) <= tol:
                        out.append(
                            _table_issue(
                                t,
                                WARNING,
                                f"“{_short(row[0], 60)}” of {g.text} for {t.head[b]} is measured from "
                                f"{t.head[a]}, {years[b] - years[a]} years earlier, and reads as one year's "
                                "growth. Add the missing year, or leave the cell empty.",
                                g.text,
                                "",
                                row,
                                t.head[b],
                            )
                        )
                elif abs(g.value - want) > tol:
                    out.append(
                        _table_issue(
                            t,
                            ERROR,
                            f"“{_short(row[0], 60)}” shows {g.text} for {t.head[b]}, but the row "
                            f"“{_short(src[0], 60)}” goes from {v0.text} to {v1.text}, "  # type: ignore[index]
                            f"{want * 100:+.1f}%. Correct whichever is out of date.",
                            g.text,
                            f"{want * 100:.1f}%",
                            row,
                            t.head[b],
                        )
                    )
        else:
            prev = row
        ms = _measures(label, refs)
        key = ms[0][2] if ms and ms[0][1] - ms[0][0] >= len(label) - 2 else ""
        num, rev = by_key.get(rn.MARGINS.get(key, "-")), by_key.get("revenue")
        if num is None or rev is None:
            continue
        if rn._unit_of(num[0]) != rn._unit_of(rev[0]):  # noqa: SLF001 - rows in two units
            continue
        for i in cols:
            if i >= min(len(row), len(num), len(rev)):
                continue
            g, n, r = cell(row[i]), cell(num[i]), cell(rev[i])
            if g is None or g.unit != "%" or n is None or r is None or r.value <= 0:
                continue
            want = n.value / r.value
            tol = g.tol + (n.tol + r.tol * abs(want)) / r.value + 1e-6
            if abs(g.value - want) > tol:
                out.append(
                    _table_issue(
                        t,
                        ERROR,
                        f"“{_short(row[0], 60)}” shows {g.text} for {t.head[i]}, but “{_short(num[0], 40)}” "
                        f"{n.text} over revenue {r.text} is {want * 100:.1f}%. Correct whichever is out of "
                        "date.",
                        g.text,
                        f"{want * 100:.1f}%",
                        row,
                        t.head[i],
                    )
                )
    return out


def _change_rows(t: Table) -> list[Contradiction]:
    """A New / Previous / Change table: the change has the sign of new minus previous."""
    heads = [h.strip().lower() for h in t.head]

    def col(*names: str) -> int | None:
        return next((i for i, h in enumerate(heads) if h in names), None)

    new, old, chg = col("new", "current"), col("previous", "old", "prior"), col("change", "chg", "% change")
    if new is None or old is None or chg is None:
        return []
    out = []
    for row in t.rows:
        if max(new, old, chg) >= len(row):
            continue
        n, o, c = cell(row[new]), cell(row[old]), cell(row[chg])
        if n is None or o is None or c is None or abs(c.value) <= c.tol:
            continue
        if (n.value - o.value) * c.value < 0 and abs(n.value - o.value) > n.tol + o.tol:
            out.append(
                _table_issue(
                    t,
                    ERROR,
                    f"“{_short(row[0], 60)}” goes from {o.text} to {n.text}, a "
                    f"{'rise' if n.value > o.value else 'fall'}"
                    f", but the change column says {c.text}. A percentage change on a negative number has no "
                    "meaning: give the change in dollars.",
                    c.text,
                    f"{n.value - o.value:+,.2f}",
                    row,
                )
            )
    return out


def _total_rows(t: Table) -> list[Contradiction]:
    """A row called exactly "Total" is the sum of the rows above it."""
    out = []
    for k, row in enumerate(t.rows):
        if row[0].strip("* ").lower() != "total" or k < 2:
            continue
        above = t.rows[:k]
        for i in range(1, len(t.head)):
            got = cell(row[i]) if i < len(row) else None
            parts = [cell(r[i]) if i < len(r) else None for r in above]
            if got is None or any(p is None or p.unit != got.unit for p in parts):
                continue
            if re.search(r"growth|change|margin|yoy|y/y|cagr|return", t.head[i], re.I) or got.unit == "x":
                continue
            want = sum(p.value for p in parts if p)
            tol = got.tol + sum(p.tol for p in parts if p) + 1e-9
            if abs(got.value - want) > tol:
                out.append(
                    _table_issue(
                        t,
                        WARNING,
                        f"the Total row shows {got.text} for {t.head[i]}, but the rows above it add up to "
                        f"{want * (100 if got.unit == '%' else 1):,.1f}{got.unit}. Say what is left out, or "
                        "correct the row.",
                        got.text,
                        f"{want:,.1f}",
                        row,
                        t.head[i],
                    )
                )
    return out


def table_issues(t: Table, refs: rn.Refs) -> list[Contradiction]:
    return _merged(
        [*_blend_rows(t), *_less_rows(t, refs), *_ratio_rows(t, refs), *_change_rows(t), *_total_rows(t)]
    )


# ------------------------------------------------------------------------------------ same measure
_WAS = re.compile(
    r"\b(?:previous(?:ly)?|prior|earlier|old|formerly|initial(?:ly)?|last (?:note|update))\b", re.I
)


_COLUMNS = re.compile(r"\$\s?[\d,.]+\s+\$\s?[\d,.]+")  # "$4,294 $3,944": two columns, no words between
_AMOUNT = re.compile(r"\$\s?[-−]?\d")
_TABLE_AMOUNTS = 7  # a sentence that states three measures against last year has six or seven
_PLAIN_WAS = re.compile(r"[^(]\bwas\s+(?:US)?\$?\s?[-−]?$", re.I)  # "capex was $50m", not "(was $50m)"


def _case_near(t: Text, start: int) -> str:
    """The case the text around a number is about: its paragraph, else its heading."""
    para = t.text[max(t.text.rfind("\n\n", 0, start), 0) : start]
    hits = [c for _, _, c in rn.cases_in(para)] or [c for _, _, c in rn.cases_in(t.place.where)]
    return hits[-1] if hits else ""


def statements(texts: list[Text]) -> list[Statement]:
    out = []
    for t in texts:
        for f in t.findings:
            if f.external or f.value is None or not f.how or (f.status == rn.MISMATCH and f.strict):
                continue  # the Street's own figure, unread, or already reported against the model
            if _COLUMNS.search(f.sentence) or len(_AMOUNT.findall(f.sentence)) > _TABLE_AMOUNTS:
                continue  # a table pasted as one line: which column a figure belongs to is lost
            periodic = f.year is not None
            if periodic and not f.explicit or not periodic and f.metric not in _FLAT_KEYS:
                continue
            if _WAS.search(f.sentence) or (f.prior and not _PLAIN_WAS.search(t.text[: f.start][-24:])):
                continue  # "$26.6bn (from $25.9bn)": the earlier estimate of the same measure
            at = f.sentence.find(f.text)
            clause = (
                _clause(f.sentence, at, at + len(f.text)) if at >= 0 and "|" not in f.sentence else f.sentence
            )
            case = f.case
            if not case and f.ref_case not in ("", "base"):
                case = _case_near(t, f.start) or "base"
            if f.metric == "price_target" and case:
                continue  # case values of the target are compared in the scenario rules
            key = (f.metric, f.how, f.year, "" if case == "base" else case, _bases(clause))
            sec = t.kind == "section"
            out.append(
                Statement(
                    key,
                    f.value,
                    f.tol,
                    f.text,
                    f.sentence,
                    t.place,
                    f.start if sec else -1,
                    f.end if sec else -1,
                    f.label,
                    f.status == rn.MATCH,
                )
            )
    return out


def value_issues(sts: list[Statement]) -> list[Contradiction]:
    groups: dict[tuple[Any, ...], list[Statement]] = {}
    for s in sts:
        groups.setdefault(s.key, []).append(s)
    out = []
    for key, group in groups.items():
        flat = key[2] is None
        seen: list[Statement] = []
        for s in group:
            clash = next((o for o in seen if _differ(o, s) and not (flat and o.matched and s.matched)), None)
            if clash is None:
                seen.append(s)
                continue
            # the one that does not match the model is the one to change
            a, b = (clash, s) if clash.matched or not s.matched else (s, clash)
            what = a.label or b.label or "The same measure"
            out.append(
                Contradiction(
                    "value",
                    ERROR,
                    f"{what} is {b.text} here and {a.text} in {_at(a.place, b.place)}: "
                    f"“{_short(b.sentence)}” "
                    f"against “{_short(a.sentence)}”. Use one value, or say how the two differ (basis, date "
                    "or case).",
                    b.place,
                    b.text,
                    a.text,
                    b.sentence[:240],
                    b.start,
                    b.end,
                )
            )
    return out


def _at(other: Place, here: Place) -> str:
    return "the same section" if other == here else other.where


def _differ(a: Statement, b: Statement) -> bool:
    return abs(a.value - b.value) > (a.tol + b.tol) * 1.02 + 1e-9


# ------------------------------------------------------------------------------------ availability
_NEG = re.compile(
    r"\b(?:does|do|did) not (?:report|disclose|publish|provide|forecast|model)\b"
    r"|\b(?:is|are|was|were) not (?:reported|disclosed|published|available|forecast|modell?ed)\b"
    r"|\bnot (?:reported|disclosed|available)\b|\breports? (?:neither|none|no)\b|\bno longer reports?\b",
    re.I,
)
_NEG_USE = re.compile(r"\b(?:is|are) not used\b|\b(?:do|does) not use\b|\bnot (?:set|based) on\b", re.I)
_USES = re.compile(
    r"\b(?:rests on|using|based on|weights?|set (?:at|on|by)|value[sd]? (?:the shares )?on)\b", re.I
)
# "our model does not forecast RPO" says nothing about whether the company reports it
_NO_FORECAST = re.compile(r"\bnot (?:forecast|model|modell?ed)$", re.I)
_SCOPED = re.compile(
    r"\bby (?:quarter|segment|region|product|month|case|geograph\w+|customer)\b|\bquarterly\b|\bper quarter\b"
    r"|\bconsensus\b|\bseparately\b|\bbasis\b|\bbreak\w* (?:out|down)\b",
    re.I,
)
_WATCH = re.compile(r"\b(?:watch|track|monitor|follow)\b|\bagainst our\b[^.]{0,40}\bpath\b", re.I)
_PATH = re.compile(r"\b(?:base[- ]case|our)\b[^.;]{0,30}\b(?:path|line|forecast)\b", re.I)
_KPI_NONE = re.compile(
    r"\bno (?:company )?KPIs? (?:was|were|is|are) (?:approved|reported|available|found)\b", re.I
)


def _kpi_names(inherited: dict[str, Any]) -> list[str]:
    kpis = (inherited.get(StageId.BUSINESS.key) or {}).get("kpis") or []
    return [str(k["name"]) for k in kpis if isinstance(k, dict) and k.get("name")]


def _own_kpis(sentence: str, refs: rn.Refs, names: list[str]) -> list[tuple[int, int, str]]:
    """Stage 2 KPIs named in ``sentence`` that are not a line of the statement vocabulary."""
    out = []
    for n in names:
        at = sentence.lower().find(n.lower())
        if at >= 0 and not rn.measure_of(n, refs):
            out.append((at, at + len(n), n))
    return out


def _negated(sentence: str, refs: rn.Refs) -> list[str]:
    """The measures a sentence says are not reported, not available or not forecast."""
    out: list[str] = []
    listing = ""  # "Not shown, as the data is not reported: A; B": the statement covers the whole list
    for part in re.split(r";", sentence):
        m = _NEG.search(part)
        if m and part[m.end() :].lstrip().startswith(":"):
            listing, part = m.group(0), part[m.end() :]
        elif m is None and not listing:
            continue
        if m and re.search(r"=\s*$", part[: m.start()]):
            continue  # a glossary: "NA = Not Available"
        if m and _NO_FORECAST.search(m.group(0)):
            continue
        if _SCOPED.search(part) or rn.periods(part) or rn._EXTERNAL.search(part):  # noqa: SLF001
            continue  # one quarter, one year, one segment: not a statement about the measure
        if refs.external and refs.external.search(part):
            continue
        out += [k for _, _, k in _measures(part, refs) if refs.metrics[k].kind != rn.MULTIPLE]
    return list(dict.fromkeys(out))


def availability_issues(
    texts: list[Text], refs: rn.Refs, inherited: dict[str, Any], tables: list[Table]
) -> list[Contradiction]:
    out: list[Contradiction] = []
    denied: dict[str, tuple[Text, int, str]] = {}
    unused: dict[str, tuple[Text, int, str]] = {}
    for t in texts:
        for off, s in _prose(t.text):
            for k in _negated(s, refs):
                denied.setdefault(k, (t, off, s))
            m = _NEG_USE.search(s)
            if m:
                for a, _, k in _measures(s, refs):
                    if refs.metrics[k].kind == rn.MULTIPLE and a < m.end() + 40:
                        unused.setdefault(k, (t, off, s))
    quoted: dict[str, tuple[Text, str, str]] = {}  # measure -> where the report gives a number for it
    for t in texts:
        for f in t.findings:
            if f.metric in denied and f.how != "share" and f.metric not in quoted:
                if refs.external and refs.external.search(f.sentence):
                    continue  # a peer's figure
                if _NEG.search(f.sentence) and "|" not in f.sentence:
                    continue
                named = [k for _, _, k in _measures(f.sentence, refs)]
                if f.metric in named:
                    quoted[f.metric] = (t, f.sentence, f.text)
    names = _kpi_names(inherited)
    watched: dict[str, tuple[Text, int, str]] = {}
    for t in texts:
        for off, s in _prose(t.text):
            field_list = t.kind == "field" and t.place.where.startswith("KPIs to monitor")
            if not (_WATCH.search(s) or field_list):
                continue
            spans = _measures(s, refs)
            own = _own_kpis(s, refs, names)
            spans = [x for x in spans if not any(a < x[1] and x[0] < b for a, b, _ in own)]
            keys = [k for _, _, k in spans]
            for k in keys:
                watched.setdefault(k, (t, off, s))
            if _PATH.search(s) and not re.search(r"\bdoes not forecast\b|\bnot forecast\b", s, re.I):
                gone = [refs.metrics[k].label for k in dict.fromkeys(keys) if not refs.modelled(k)]
                gone += [n for _, _, n in own]
                if gone:
                    out.append(
                        Contradiction(
                            "availability",
                            WARNING,
                            f"the text measures {_join(gone)} against our forecast path, but the approved "
                            f"model has no forecast of {'it' if len(gone) == 1 else 'them'}: “{_short(s)}”. "
                            "Name measures the model forecasts, or say there is no path for these.",
                            t.place,
                            _join(gone),
                            "",
                            _short(s, 240),
                            off if t.kind == "section" else -1,
                            off + len(s) if t.kind == "section" else -1,
                        )
                    )
    for k, (t, off, s) in denied.items():
        name = _name(k, refs)
        for hit, how in (
            (quoted.get(k), "gives a figure for it"),
            (watched.get(k), "tells the reader to watch it"),
        ):
            if hit is None:
                continue
            other = hit[0]
            line = hit[1] if isinstance(hit[1], str) else str(hit[2])
            out.append(
                Contradiction(
                    "availability",
                    WARNING,
                    f"the text says {name} is not available (“{_short(s)}”), but {_at(other.place, t.place)} "
                    f"{how}: “{_short(line)}”. Say who does not give it and on what basis, or drop one of "
                    "the two.",
                    t.place,
                    name,
                    "",
                    _short(s, 240),
                    off if t.kind == "section" else -1,
                    off + len(s) if t.kind == "section" else -1,
                )
            )
    for k, (t, _off, s) in unused.items():
        for o in texts:
            use = next(
                (
                    x
                    for _, x in _prose(o.text)
                    if x is not s
                    and _USES.search(x)
                    and not _NEG_USE.search(x)
                    and not re.search(r"cross-check|trade at|peers?", x, re.I)
                    and k in [q for _, _, q in _measures(x, refs)]
                ),
                None,
            )
            if use:
                out.append(
                    Contradiction(
                        "availability",
                        WARNING,
                        f"{_name(k, refs)} is called not used (“{_short(s)}”), but "
                        f"{_at(o.place, t.place)} uses "
                        f"it: “{_short(use)}”. Keep the one that is true of the approved valuation.",
                        t.place,
                        _name(k, refs),
                        "",
                        _short(s, 240),
                    )
                )
                break
    none = next(((t, s) for t in texts for _, s in _prose(t.text) if _KPI_NONE.search(s)), None)
    shown = next((x for x in tables if x.head and x.head[0].strip().upper() == "KPI"), None)
    if none and shown:
        out.append(
            Contradiction(
                "availability",
                WARNING,
                f"the text says “{_short(none[1])}”, but "
                f"{_at(shown.place, none[0].place)} has a table of the "
                f"company's KPIs ({_short(', '.join(r[0] for r in shown.rows), 80)}). Say where those values "
                "come from, or drop the sentence.",
                none[0].place,
                "",
                "",
                _short(none[1], 240),
            )
        )
    return out


def _join(names: list[str]) -> str:
    names = list(dict.fromkeys(names))
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# ------------------------------------------------------------------------------------ percent gaps
_REL = re.compile(r"\b(above|below|higher than|lower than|against|from|vs\.?|versus|on)\b", re.I)
_UP_DOWN = {"above": 1, "higher than": 1, "below": -1, "lower than": -1}
_PRICE_WORD = re.compile(r"\b(?:the |our |a |current )*(?:share|stock|current) price\b", re.I)
_CHANGE_VERB = re.compile(r"\b(raise|lift|increase|cut|lower|reduce|trim)\w*\b", re.I)


def _money_like(t: rn.Token) -> bool:
    return t.kind == rn.MONEY and t.currency


def _real(t: rn.Token) -> tuple[float, float]:
    by = t.scale if t.scale is not None else 1.0
    return (-1 if t.negative else 1) * t.value * by, 0.5 * 10.0**-t.decimals * by


def percent_issues(texts: list[Text], price: float | None) -> list[Contradiction]:
    """ "$A, x% above $B": the percentage is the one the two amounts give, on the side the text says."""
    out: list[Contradiction] = []
    for t in texts:
        for off, s in _prose(t.text):
            toks = [k for k in rn.tokens(s) if not k.in_range]
            for i, p in enumerate(toks):
                if p.kind != rn.PCT or i == 0 or not _money_like(toks[i - 1]):
                    continue
                a = toks[i - 1]
                link = s[a.end : p.start].rstrip("+-−")
                if len(link) > 40 or not re.fullmatch(
                    r"[\s,(]*(?:(?:is|or|a|that is|which is|about)\s+)*", link
                ):
                    continue
                b = toks[i + 1] if i + 1 < len(toks) and _money_like(toks[i + 1]) else None
                tail = s[p.end : b.start] if b else s[p.end : p.end + 45]
                rel = _REL.search(tail[:30]) if not re.match(r"\s*(?:of|share|margin)\b", tail) else None
                if rel is None or rn._GROWTH.search(tail[: rel.start()]):  # noqa: SLF001
                    continue
                av, at = _real(a)
                if (pm := _PRICE_WORD.search(tail)) and (b is None or pm.end() < len(tail) - 8) and price:
                    bv, bt, bs = price, 0.005, f"the ${price:,.2f} share price"
                elif (
                    b is not None and (a.scale is None) == (b.scale is None) and re.fullmatch(r"[^;$]*", tail)
                ):
                    (bv, bt), bs = _real(b), b.text
                else:
                    continue
                if bv <= 0:
                    continue
                want = av / bv - 1
                tol = 0.005 * 10.0**-p.decimals + (at + bt * abs(av / bv)) / bv
                side = _UP_DOWN.get(rel.group(1).lower(), 0)
                said = p.value / 100 * (-1 if p.negative or (side < 0 and not p.negative) else 1)
                if abs(said - want) <= tol * 1.05 + 1e-9:
                    continue
                if (
                    side == 0
                    and s[max(0, p.start - 1) : p.start] != "+"
                    and not p.negative
                    and abs(said - abs(want)) <= tol * 1.05
                ):
                    continue  # no side given: only the size was stated
                out.append(
                    _percent(t, off, p, f"{a.text} against {bs} is {want * 100:+.{p.decimals}f}%", want, s)
                )
            out += _changes(t, off, s, toks)
    return out


def _percent(t: Text, off: int, p: rn.Token, why: str, want: float, s: str) -> Contradiction:
    sec = t.kind == "section"
    return Contradiction(
        "percent",
        ERROR,
        f"{p.text} does not follow from the two amounts in the same sentence: {why} (“{_short(s)}”). Correct "
        "the percentage or the amount that is out of date.",
        t.place,
        p.text,
        f"{want * 100:+.{p.decimals}f}%",
        _short(s, 240),
        off + p.start if sec else -1,
        off + p.end if sec else -1,
    )


def _changes(t: Text, off: int, s: str, toks: list[rn.Token]) -> list[Contradiction]:
    """ "We raise EPS 5% to $B (from $A)" goes up, and by 5%."""
    out = []
    for m in _CHANGE_VERB.finditer(s):
        up = m.group(1).lower() in ("raise", "lift", "increase")
        after = [k for k in toks if k.start >= m.end()]
        cut = re.search(r";|\.\s|,\s(?:and|but)\s", s[m.end() :])
        end = m.end() + cut.start() if cut else len(s)
        after = [k for k in after if k.start < end]
        new = next((k for k in after if re.search(r"\bto\s*$", s[max(0, k.start - 5) : k.start])), None)
        old = next((k for k in after if re.search(r"\bfrom\s*$", s[max(0, k.start - 7) : k.start])), None)
        if new is None or old is None or new.kind != old.kind:
            continue
        (nv, nt), (ov, ot) = _real(new), _real(old)
        if abs(nv - ov) <= nt + ot:
            continue
        if (nv > ov) != up:
            out.append(
                Contradiction(
                    "direction",
                    ERROR,
                    f"the text says “{m.group(0)}”, but {old.text} to {new.text} is a "
                    f"{'rise' if nv > ov else 'fall'} (“{_short(s)}”). Correct the verb or the figures.",
                    t.place,
                    m.group(0),
                    "raise" if nv > ov else "lower",
                    _short(s, 240),
                    off + m.start() if t.kind == "section" else -1,
                    off + m.end() if t.kind == "section" else -1,
                )
            )
            continue
        p = next(
            (k for k in after if k.kind == rn.PCT and k is not new and k is not old and k.end <= new.start),
            None,
        )
        if p is not None and ov > 0 and new.kind != rn.PCT:
            want = nv / ov - 1
            tol = 0.005 * 10.0**-p.decimals + (nt + ot * abs(nv / ov)) / ov
            if abs(p.value / 100 - abs(want)) > tol * 1.05:
                out.append(_percent(t, off, p, f"{old.text} to {new.text} is {want * 100:+.1f}%", want, s))
    return out


# ------------------------------------------------------------------------------------ scenarios, rating
_CASE_VALUE = re.compile(
    r"\b(downside|bear|base|upside|bull)(?:[- ]case)?(?:\s+(?:of|at|is|value|gives))?"
    r"\s+(?P<v>(?:US)?\$[-−]?[\d,]+(?:\.\d+)?)"
    r"(?!\s?(?:bn|mn|m\b|billion|million))(?:\s*\((?P<p>\d+(?:\.\d+)?)%(?: probability)?\))?",
    re.I,
)
_WEIGHTED = re.compile(r"\b[Ww]eighted by probability[^.$]{0,40}(?P<v>\$[-−]?[\d,]+(?:\.\d+)?)")
_ORDER = {"downside": 0, "bear": 0, "base": 1, "upside": 2, "bull": 2}
_BEYOND = re.compile(
    r"\bbeyond the bands\b|\bdespite\b|\bnot a judg?ment on the price\b|\boutside (?:the|our) bands\b", re.I
)


def _amount(text: str) -> float:
    neg = "-" in text or "−" in text
    return (-1 if neg else 1) * float(re.sub(r"[^\d.]", "", text))


def scenario_issues(texts: list[Text], view: dict[str, Any], price: float | None) -> list[Contradiction]:
    out: list[Contradiction] = []
    for t in texts:
        for off, s in _prose(t.text):
            got: dict[int, tuple[float, str]] = {}
            probs: dict[int, float] = {}
            for m in _CASE_VALUE.finditer(s):
                k = _ORDER[m.group(1).lower()]
                got.setdefault(k, (_amount(m["v"]), m["v"]))
                if m["p"]:
                    probs[k] = float(m["p"]) / 100
            if len(got) < 2:
                continue
            seq = [got[k] for k in sorted(got)]
            if any(a[0] > b[0] + 0.01 for a, b in pairwise(seq)):
                out.append(
                    Contradiction(
                        "scenario",
                        ERROR,
                        f"the case values are out of order (“{_short(s)}”): a downside case above the base "
                        "case, or a base case above the upside, is not what the names say. "
                        "Correct the values "
                        "or the case names.",
                        t.place,
                        ", ".join(v for _, v in seq),
                        "",
                        _short(s, 240),
                    )
                )
            if len(probs) == len(got) and len(got) == 3:
                total = sum(probs.values())
                if abs(total - 1) > 0.011:
                    out.append(
                        Contradiction(
                            "scenario",
                            ERROR,
                            f"the case probabilities add up to {total:.0%}, not 100% (“{_short(s)}”). "
                            "Correct "
                            "the weights.",
                            t.place,
                            f"{total:.0%}",
                            "100%",
                            _short(s, 240),
                        )
                    )
                    continue
                w = _WEIGHTED.search(t.text, off)
                if w and w.start() - off < len(s) + 200:
                    want = sum(probs[k] * got[k][0] for k in got)
                    if abs(_amount(w["v"]) - want) > 0.02 + 0.006 * max(abs(v) for v, _ in got.values()):
                        sec = t.kind == "section"
                        out.append(
                            Contradiction(
                                "scenario",
                                ERROR,
                                f"the case values and weights printed give ${want:,.2f}, not {w['v']} "
                                f"(“{_short(s)}”). Correct the weighted value, or say what else it includes.",
                                t.place,
                                w["v"],
                                f"${want:,.2f}",
                                _short(w.group(0), 240),
                                w.start("v") if sec else -1,
                                w.end("v") if sec else -1,
                            )
                        )
    target = sc._num(view.get("price_target"))  # noqa: SLF001
    rating = str(view.get("rating_or_conviction") or "").strip()
    word = rating.split()[0].lower() if rating else ""
    if target and price and not any(_BEYOND.search(t.text) for t in texts):
        up = target / price - 1
        high = word in ("buy", "own", "overweight", "outperform") and up < 0
        low = word in ("sell", "avoid", "underweight", "underperform") and up > 0.15
        if high or low:
            out.append(
                Contradiction(
                    "scenario",
                    WARNING,
                    f"the rating is {rating}, but the ${target:,.2f} target is {up * 100:+.0f}% from the "
                    f"${price:,.2f} share price. Change the rating or the target, or say in the "
                    "report why the "
                    "rating goes beyond its bands.",
                    Place("Rating field", "fields"),
                    rating,
                    "",
                )
            )
    return out


_DCF_ONE = re.compile(
    r"(?<!weighted )(?<!downside )(?<!upside )(?<!bear )(?<!bull )"
    r"\bDCF(?: value)?\s*(?:\(|(?:gives|of|at|is|value is)\s)"
    r"(?P<v>\$[-−]?[\d,]+(?:\.\d+)?)(?!\s?(?:bn|mn|m\b))"
)
_DCF_PARTS = re.compile(
    r"\bDCF (?P<m>perpetuity|exit multiple)(?: method)?\s+(?:of\s+|gives\s+)?(?P<v>\$[-−]?[\d,]+(?:\.\d+)?)"
)
_DCF_RANGE = re.compile(
    r"\bDCF value ranges from (?P<a>\$[-−]?[\d,]+(?:\.\d+)?) to (?P<b>\$[-−]?[\d,]+(?:\.\d+)?)"
)


def dcf_issues(texts: list[Text]) -> list[Contradiction]:
    """The DCF value the text states lies within its own methods and its own sensitivity range."""
    ones: list[tuple[float, str, Text, int, int, str]] = []
    spans: list[tuple[float, float, str, Text, str]] = []
    for t in texts:
        for off, s in _prose(t.text):
            for m in _DCF_ONE.finditer(s):
                ones.append((_amount(m["v"]), m["v"], t, off + m.start("v"), off + m.end("v"), s))
            parts = [(_amount(m["v"]), f"DCF {m['m']} {m['v']}") for m in _DCF_PARTS.finditer(s)]
            if len(parts) >= 2 and not re.search(r"\b(?:downside|upside|bull|bear)\b", s, re.I):
                vals = [v for v, _ in parts]
                spans.append((min(vals), max(vals), _join([x for _, x in parts]), t, s))
            for m in _DCF_RANGE.finditer(s):
                lo, hi = sorted((_amount(m["a"]), _amount(m["b"])))
                spans.append((lo, hi, f"a sensitivity range of {m['a']} to {m['b']}", t, s))
    out = []
    for lo, hi, what, t, s in spans:
        bad = next(
            (o for o in ones if not lo - 0.01 * abs(lo) - 0.01 <= o[0] <= hi + 0.01 * abs(hi) + 0.01), None
        )
        if bad is None:
            continue
        _, text, ot, a, b, os_ = bad
        sec = ot.kind == "section"
        out.append(
            Contradiction(
                "value",
                ERROR,
                f"the DCF value is given as {text} (“{_short(os_)}”), but "
                f"{_at(t.place, ot.place)} gives {what} "
                f"(“{_short(s)}”). They come from two DCFs: show the methods and the range of the one the "
                "target uses.",
                ot.place,
                text,
                what,
                _short(os_, 240),
                a if sec else -1,
                b if sec else -1,
            )
        )
    return out


# ------------------------------------------------------------------------------------ direction
_UP_V = r"expand\w*|ris(?:e|es|ing)|rose|grow(?:s|ing|n)?|grew|increas\w*|accelerat\w*|climb\w*|widen\w*"
_DN_V = (
    r"contract(?:s|ed|ing)?|fall(?:s|ing)?|fell|declin\w*|decreas\w*"
    r"|slow(?:s|ed|ing)?|decelerat\w*|narrow\w*|shrink\w*|drop\w*"
)
_FROM_TO = re.compile(rf"\b(?P<v>{_UP_V}|{_DN_V})\b(?P<gap>[^.;]{{0,40}}?)\bfrom\s+", re.I)
_PACE = re.compile(
    r"\bgrowth\s+(?:\w+\s+){0,2}?(?P<v>accelerat\w+|slow(?:s|ed|ing)?|decelerat\w*)\s+to\s+", re.I
)
_LINE = re.compile(r"\bin line with\b", re.I)
_WITHIN = re.compile(
    r"\bwithin\b[^.;]{0,50}?(?P<a>\$[\d,.]+\s?(?:bn|mn|m)?)\s+to\s+(?P<b>\$[\d,.]+\s?(?:bn|mn|m)?)", re.I
)
_WRONG_IF = re.compile(r"\bwrong if it (?P<v>slows|falls|drops|declines|rises|climbs)\b", re.I)


def _up(verb: str) -> bool:
    return bool(re.fullmatch(_UP_V, verb, re.I))


def direction_issues(texts: list[Text], sts: list[Statement], refs: rn.Refs) -> list[Contradiction]:
    out: list[Contradiction] = []
    growth: dict[int, Statement] = {}
    for st in sts:
        if st.key[0] == "revenue" and st.key[1] == "growth" and st.key[3] == "" and not st.key[4]:
            growth.setdefault(st.key[2], st)
    for t in texts:
        sec = t.kind == "section"

        def add(level: str, text: str, s: str, off: int, a: int, b: int, found: str, want: str = "") -> None:
            out.append(
                Contradiction(
                    "direction",
                    level,
                    text,
                    t.place,  # noqa: B023 - called inside this iteration only
                    found,
                    want,
                    _short(s, 240),
                    off + a if sec else -1,  # noqa: B023
                    off + b if sec else -1,  # noqa: B023
                )
            )

        for off, s in _prose(t.text):
            toks = rn.tokens(s)
            if not toks:
                continue
            if rn._EXTERNAL.search(s) and "“" in s:  # noqa: SLF001 - a quotation is the broker's wording
                continue
            for m in _FROM_TO.finditer(s):
                a = next((k for k in toks if k.start == m.end()), None)
                b = next(
                    (
                        k
                        for k in toks
                        if a
                        and k.start > a.end
                        and k.kind == a.kind
                        and re.search(r"\bto\s*$", s[a.end : k.start])
                        and not re.search(r"[.;]", s[a.end : k.start])
                    ),
                    None,
                )
                if a is None or b is None:
                    continue
                (av, at), (bv, bt) = _real(a), _real(b)
                if abs(av - bv) > at + bt and (bv > av) != _up(m["v"]):
                    add(
                        WARNING,
                        f"“{m['v']}” does not fit {a.text} to {b.text} (“{_short(s)}”). Correct the verb or "
                        "the figures.",
                        s,
                        off,
                        m.start(),
                        m.end(),
                        m["v"],
                    )
            for m in _PACE.finditer(s):
                k = next((x for x in toks if x.start == m.end() and x.kind == rn.PCT), None)
                ps = [p for p in rn.periods(s) if k and p.start >= k.end]
                if k is None or not ps:
                    continue
                year = ps[0].year
                was = growth.get(year - 1)
                prev, tol, text, place = None, 0.0, "", ""
                if was is not None:
                    prev, tol, text, place = was.value, was.tol, was.text, _at(was.place, t.place)
                else:
                    held = refs.values("revenue", year - 1, "", "growth")
                    held = [r for r in held if r.case in ("", "base")]
                    if held:
                        prev, text, place = (
                            held[0].value,
                            f"{held[0].value * 100:.1f}%",
                            "the approved history",
                        )
                if prev is None:
                    continue
                now = (-1 if k.negative else 1) * k.value / 100
                if abs(now - prev) > tol + 0.005 * 10.0**-k.decimals and (now > prev) != _up(m["v"]):
                    add(
                        WARNING,
                        f"the text says growth {m['v']} to {k.text} in FY{year % 100:02d}, but growth was "
                        f"{text} the year before ({place}), so it {'accelerates' if now > prev else 'slows'} "
                        f"(“{_short(s)}”). Correct the verb, or name the period it is compared with.",
                        s,
                        off,
                        m.start("v"),
                        m.end("v"),
                        m["v"],
                        "accelerates" if now > prev else "slows",
                    )
            for m in _LINE.finditer(s):
                before = [k for k in toks if k.end <= m.start() and _money_like(k)]
                after = [k for k in toks if k.start >= m.end() and _money_like(k)]
                if not before or not after:
                    continue
                a, b = before[-1], after[0]
                between = s[a.end : b.start]
                if re.search(r"[;.]\s|\bfrom\b", between) or (a.scale is None) != (b.scale is None):
                    continue
                if b.in_range or re.search(r"\(from\b", s[max(0, a.start - 7) : a.start]):
                    continue
                (av, _), (bv, _) = _real(a), _real(b)
                if bv and abs(av / bv - 1) > 0.05:
                    add(
                        WARNING,
                        f"{a.text} is called in line with {b.text}, but it is {(av / bv - 1) * 100:+.0f}% "
                        f"(“{_short(s)}”). State the gap instead.",
                        s,
                        off,
                        m.start(),
                        m.end(),
                        m.group(0),
                    )
            for m in _WITHIN.finditer(s):
                before = [k for k in toks if k.end <= m.start() and _money_like(k)]
                ends = [k for k in toks if m.start("a") <= k.start <= m.start("b")]
                if not before or len(ends) != 2 or re.search(r"\bnot\s*$", s[: m.start()]):
                    continue
                (v, tol), (lo, lt), (hi, ht) = _real(before[-1]), _real(ends[0]), _real(ends[1])
                if not lo - lt - tol <= v <= hi + ht + tol and 0.2 < v / (lo or 1) < 5:
                    add(
                        ERROR,
                        f"{before[-1].text} is said to be within {ends[0].text} to {ends[1].text}, and is "
                        f"not "
                        f"(“{_short(s)}”). Correct the figure or the wording.",
                        s,
                        off,
                        before[-1].start,
                        before[-1].end,
                        before[-1].text,
                    )
            for m in _WRONG_IF.finditer(s):
                good = [k for k in toks if k.end <= m.start()]
                bad = [k for k in toks if k.start >= m.end()]
                if good and bad and good[-1].kind == bad[0].kind:
                    (gv, gt), (xv, xt) = _real(good[-1]), _real(bad[0])
                    if abs(gv - xv) > gt + xt and (xv > gv) != _up(m["v"].replace("climbs", "rises")):
                        add(
                            WARNING,
                            f"“{m['v']}” does not fit {good[-1].text} going to {bad[0].text} "
                            f"(“{_short(s)}”). "
                            "The two cases may be swapped.",
                            s,
                            off,
                            m.start("v"),
                            m.end("v"),
                            m["v"],
                        )
    return out


# ------------------------------------------------------------------------------------ heading, answer
_DEBATE = re.compile(r"\*\*Debate \d+:\s*(?P<h>[^*\n]+?)\.?\*\*(?P<body>.*?)(?=\*\*Debate \d+:|\Z)", re.S)
_STAND = re.compile(r"\bWhere we stand:\s*(?P<a>[^\n]+)")
# "what does the current price imply" asks about growth, not about the price
_NOT_A_TOPIC = {"share_price", "upside", "value_per_share", "multiple", "market_cap", "enterprise_value",
                "probability", "price_target"}  # fmt: skip
_LEAN = re.compile(r"\bcloser to the (?P<side>bull|bear)\w*\b", re.I)


def heading_issues(
    texts: list[Text], refs: rn.Refs, view: dict[str, Any], questions: dict[str, str]
) -> list[Contradiction]:
    out: list[Contradiction] = []

    def judge(head: str, answer: str, place: Place, start: int, end: int, what: str) -> None:
        asked = [k for _, _, k in _measures(head, refs) if k not in _NOT_A_TOPIC]
        if not asked or re.match(r"\s*_?Nothing in the approved stages", answer):
            return
        said = {family(k) for _, _, k in _measures(answer, refs)}
        if not said & {family(k) for k in asked}:
            other = _join([_name(k, refs) for _, _, k in _measures(answer, refs)]) if said else "no measure"
            out.append(
                Contradiction(
                    "heading",
                    WARNING,
                    f"{what} is about {_name(asked[0], refs)}, but the answer speaks of {other}: "
                    f"“{_short(answer)}”. "
                    f"Answer with our view of {_name(asked[0], refs)}, or say the model does not "
                    "forecast it.",
                    place,
                    head,
                    "",
                    _short(answer, 240),
                    start,
                    end,
                )
            )

    for t in texts:
        if t.kind != "section":
            continue
        for d in _DEBATE.finditer(t.text):
            a = _STAND.search(d["body"])
            if a is None:
                continue
            at = d.start("body") + a.start("a")
            judge(d["h"], a["a"], t.place, at, at + len(a["a"]), f"“{d['h']}”")
            lean = _LEAN.search(a["a"])
            side = re.search(r"\b(above|below)\b", a["a"], re.I)
            if lean and side and (lean["side"].lower() == "bull") != (side.group(1).lower() == "above"):
                out.append(
                    Contradiction(
                        "direction",
                        WARNING,
                        f"our figure is {side.group(1).lower()} the comparison, yet the text puts us "
                        "closer to the "
                        f"{lean['side'].lower()} case: “{_short(a['a'])}”. Say why, or correct the side.",
                        t.place,
                        lean.group(0),
                        "",
                        _short(a["a"], 240),
                        at,
                        at + len(a["a"]),
                    )
                )
    for i, qa in enumerate(view.get("key_question_answers") or [], start=1):
        if not isinstance(qa, dict) or not str(qa.get("answer") or "").strip():
            continue
        q = str(qa.get("question") or questions.get(str(qa.get("question_id") or "")) or "")
        if q:
            judge(q, str(qa["answer"]), Place(f"Key question {i}", "questions"), -1, -1, f"“{_short(q, 80)}”")
    return out


# ------------------------------------------------------------------------------------ all rules
def _own_view(t: Text, refs: rn.Refs) -> None:
    """In "our FY27E revenue of $6.1bn is 3% below consensus of $6.3bn" the first figure is ours: read the
    words up to the Street's own mention as a sentence of their own."""
    if not any(f.external for f in t.findings):
        return
    extra: list[rn.Finding] = []
    for off, s in _prose(t.text):
        ext = rn._EXTERNAL.search(s)  # noqa: SLF001
        peer = refs.external.search(s) if refs.external else None
        cut = min((m.start() for m in (ext, peer) if m), default=None)
        if (
            cut is None
            or "“" in s[:cut]
            or not re.match(r"\W*(?:we (?:model|forecast|expect)|our)\b", s, re.I)
        ):
            continue
        own = s[:cut]
        stop = re.search(r"\b(?:is|against|compared)\b|,", own)
        own = own[: stop.start()] if stop else own
        extra += rn.scan_prose(own, refs, off)
    spans = {(f.start, f.end) for f in extra}
    t.findings = [f for f in t.findings if (f.start, f.end) not in spans] + extra


def check(
    texts: list[Text],
    refs: rn.Refs,
    view: dict[str, Any],
    inherited: dict[str, Any],
    exhibits: list[tuple[int, str, list[list[str]]]] | None = None,
) -> Result:
    """Every rule over the report's texts and exhibits. ``exhibits``: (number, title, table) as shown."""
    res = Result()
    texts = [replace(t, findings=list(t.findings)) for t in texts]
    tables = [tb for t in texts if t.kind != "exhibit" for tb in tables_in(t.text, t.place)]
    for n, title, rows in exhibits or []:
        place = Place(f"Exhibit {n}", "exhibits")
        md = "\n".join(["| " + " | ".join(str(c) for c in r) + " |" for r in rows])
        body = f"{title}\n\n{md}" if md else title
        texts.append(Text(place, body, rn.scan(body, refs), "exhibit"))
        if len(rows) >= 2:
            tables.append(Table(place, [str(c) for c in rows[0]], [[str(c) for c in r] for r in rows[1:]]))
    for t in texts:
        _own_view(t, refs)
    valuation = inherited.get(StageId.VALUATION.key) or {}
    price = sc.share_price(valuation)
    questions = {
        str(q.get("id") or q.get("question_id") or ""): str(q.get("question") or q.get("text") or "")
        for q in (inherited.get(StageId.BRIEF.key) or {}).get("key_questions") or []
        if isinstance(q, dict)
    }
    sts = statements(texts)
    res.compared, res.tables = len(sts), len(tables)
    found = value_issues(sts)
    for tb in tables:
        found += table_issues(tb, refs)
    found += availability_issues(texts, refs, inherited, tables)
    found += percent_issues(texts, price)
    found += scenario_issues(texts, view, price)
    found += dcf_issues(texts)
    found += direction_issues(texts, sts, refs)
    found += heading_issues(texts, refs, view, questions)
    seen = set()
    for c in found:  # the same sentence repeated in a second section is reported once per place
        k = (c.place, c.text)
        if k not in seen:
            seen.add(k)
            res.items.append(c)
    return res


def exhibit_tables(
    view: dict[str, Any], inherited: dict[str, Any], data: Any = None
) -> tuple[list[tuple[int, str, list[list[str]]]], str]:
    """The exhibits' titles and tables as the report shows them, and why some could not be read."""
    from erw.exhibits import data as exdata
    from erw.exhibits import report as exr

    if not exr.exhibits(view):
        return [], ""
    try:
        d = data if data is not None else exdata.gather(inherited, view)
    except Exception as exc:  # noqa: BLE001 - said, not guessed
        return [], f"The exhibits were not compared with the text ({type(exc).__name__}: {exc})."
    out, bad = [], []
    for n, e in exr.ordered(view):
        try:
            b = exr.built(d, e)
            out.append((n, exr.title(e, b), [[str(c) for c in r] for r in b.table or []]))
        except Exception:  # noqa: BLE001 - the exhibit checks report an exhibit without data
            bad.append(str(n))
    return out, f"Exhibits not compared with the text (no data): {', '.join(bad)}." if bad else ""
