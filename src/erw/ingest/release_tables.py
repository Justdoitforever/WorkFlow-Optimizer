"""The figures in an earnings release (8-K Item 2.02, EX-99.*): its tables, read as reported periods.

A results release carries the new quarter (and, in the fourth quarter, the new fiscal year) weeks before
the 10-Q or 10-K is filed. Layouts differ by company and industry (full statements for most; a results
summary by quarter for a bank; comparable-sales tables for a retailer; operating statistics for an airline),
so nothing here is written for one layout:

* :func:`blocks` turns the exhibit into text blocks and tables in reading order, each table cell with its
  grid position (SEC HTML splits ``$``, ``)`` and ``%`` into cells of their own and spans headers);
* :func:`fin_tables` keeps the tables whose header names reporting periods ("Three Months Ended November 27,
  2026", "12 Weeks Ended", "3Q26", a balance date) and reads each row's figures by column;
* :func:`tie` decides which rows are used. **A row is used only when one of its comparative columns equals
  a figure the company has already filed** (the same quarter a year earlier, the prior year end): that is
  what says which line the row is, at which scale and sign. The row's new periods then become facts for
  that line. A row that ties to nothing, or to more than one line, is left out and listed. No label table
  maps release wording onto lines, so a bank's, a retailer's and a software company's releases are read by
  the same rule.

Every fact carries :data:`MARK` in its source, so the 10-K or 10-Q figure replaces it when filed
(:mod:`erw.agents.stage3_history`) and a difference between the two is flagged.
"""

from __future__ import annotations

import calendar as _cal
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import Any

MARK = "earnings release, unaudited"

_BLOCK_TAGS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "ul", "ol"}
_SKIP_TAGS = {"script", "style", "head", "title", "ix:header"}


# ------------------------------------------------------------------ the exhibit as blocks
@dataclass(frozen=True)
class Cell:
    pos: int  # first grid column
    span: int
    text: str

    @property
    def end(self) -> int:
        return self.pos + self.span


@dataclass
class Block:
    kind: str  # text | table
    text: str = ""
    rows: list[list[Cell]] = field(default_factory=list)


class _Blocks(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[Block] = []
        self._buf: list[str] = []
        self._depth = 0
        self._skip = 0
        self._hidden: list[str] = []
        self._rows: list[list[Cell]] = []
        self._row: list[Cell] | None = None
        self._cell: list[str] | None = None
        self._pos = 0
        self._span = 1

    def _flush(self) -> None:
        text = " ".join("".join(self._buf).split())
        self._buf.clear()
        if text and not self._depth:
            self.out.append(Block("text", text))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        a = dict(attrs)
        style = (a.get("style") or "").replace(" ", "").lower()
        if "display:none" in style and tag not in ("br", "img", "hr"):
            self._hidden.append(tag)
        if tag == "table":
            self._flush()
            self._depth += 1
            if self._depth == 1:
                self._rows = []
        elif tag == "tr" and self._depth == 1:
            self._row, self._pos = [], 0
        elif tag in ("td", "th") and self._depth == 1 and self._row is not None:
            self._cell = []
            try:
                self._span = max(int(a.get("colspan") or 1), 1)
            except ValueError:
                self._span = 1
        elif tag in _BLOCK_TAGS:
            if self._cell is not None:
                self._cell.append(" ")
            elif not self._depth:
                self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if tag in ("td", "th") and self._depth == 1 and self._cell is not None and self._row is not None:
            text = " ".join("".join(self._cell).replace("\xa0", " ").split())
            self._row.append(Cell(self._pos, self._span, text))
            self._pos += self._span
            self._cell = None
        elif tag == "tr" and self._depth == 1 and self._row is not None:
            if any(c.text for c in self._row):
                self._rows.append(self._row)
            self._row = None
        elif tag == "table" and self._depth:
            self._depth -= 1
            if not self._depth:
                self.out.append(Block("table", rows=self._rows))
                self._rows = []
        elif tag in _BLOCK_TAGS and not self._depth:
            self._flush()
        if self._hidden and self._hidden[-1] == tag:
            self._hidden.pop()

    def handle_data(self, data: str) -> None:
        if self._skip or self._hidden:
            return
        if self._cell is not None:
            self._cell.append(data)
        elif not self._depth:
            self._buf.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


def blocks(html: str) -> list[Block]:
    """The exhibit in reading order: text blocks and tables (nested tables are read as their outer one)."""
    p = _Blocks()
    p.feed(html)
    p.close()
    return p.out


# ------------------------------------------------------------------ numbers
_NUM = re.compile(r"^\(?\s*[-–]?\s*\$?\s*\(?\s*[\d,]*\.?\d+\s*\)?\s*%?\)?$")
_DASH = {"—", "–", "-", "--", "─", "$—", "$ —", "— %", "—%"}
_FOOT = re.compile(r"(?<=[A-Za-z)%])\s?(?:\(\d{1,2}\)|\d{1,2}|\*+)$")


def num(text: str) -> float | None:
    """A printed figure: "1,234", "(66)", "$ 4.80", "12.2%" (-> 12.2), a dash (-> 0). None for words."""
    c = text.replace("\xa0", " ").strip()
    if c in _DASH:
        return 0.0
    if not c or not _NUM.match(c):
        return None
    digits = re.sub(r"[^\d.]", "", c)
    if not digits or digits == ".":
        return None
    neg = "(" in c or c.lstrip("$ ").startswith(("-", "–"))
    return -float(digits) if neg else float(digits)


def clean_label(text: str) -> str:
    """A row label without its footnote mark ("Earnings per share1", "Total revenue (2)") or colon."""
    t = _FOOT.sub("", text.strip()).strip()
    return t.rstrip(":").strip()


def merged(row: list[Cell]) -> list[Cell]:
    """A row with the cells SEC HTML splits off put back: "$" before a figure, ")" and "%" after it."""
    out: list[Cell] = []
    carry = ""
    for c in row:
        t = c.text
        if t in ("$", "(", "$(", "$ ("):
            carry = "(" if "(" in t else ""
            continue
        if t in (")", "%", ")%", ") %", "pts", "bps", "x") and out:
            prev = out[-1]
            if num(prev.text) is not None or prev.text in _DASH:
                out[-1] = Cell(prev.pos, c.end - prev.pos, prev.text + (t if t in (")", "%", ")%") else ""))
            continue
        if not t:
            continue
        out.append(Cell(c.pos, c.span, carry + t if carry and num(carry + t) is not None else t))
        carry = ""
    return out


# ------------------------------------------------------------------ period columns
MONTHS = {
    m.lower(): i
    for i, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for m in names
}
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE = re.compile(rf"\b({_MONTH})\.?\s*(\d{{1,2}})\s*,?\s*(20\d\d)\b", re.I)
MONTH_DAY = re.compile(rf"\b({_MONTH})\.?\s*(\d{{1,2}})\b", re.I)
YEAR = re.compile(r"\b(20\d\d)\b")
_WORD_N = {
    "three": 3,
    "six": 6,
    "nine": 9,
    "twelve": 12,
    "thirteen": 13,
    "twenty-six": 26,
    "thirty-nine": 39,
    "fifty-two": 52,
    "fifty-three": 53,
    "twelve-week": 12,
    "sixteen": 16,
}
DURATION = re.compile(
    r"\b(?:(?P<n>\d{1,2}|three|six|nine|twelve|thirteen|sixteen|twenty-six|thirty-nine|fifty-two|fifty-three)"
    r"[\s-]+(?P<u>months?|weeks?)\s+ended|(?P<q>quarters?|three-month periods?)\s+ended|"
    r"(?P<y>(?:fiscal\s+)?years?|twelve-month periods?)\s+ended)",
    re.I,
)
# period codes without a date: "3Q26", "Q3 FY27", "Q3 2026", "FY2026", "Fiscal 2026", "Full Year FY27"
Q_CODE = re.compile(
    r"\b(?:([1-4])Q\s?'?(20\d\d|\d{2})|Q([1-4])\s*(?:FY|fiscal)?\s*'?(20\d\d|\d{2}))(?!\d)", re.I
)
FY_CODE = re.compile(r"\b(?:FY|fiscal(?:\s+year)?)\s*'?(20\d\d|\d{2})(?!\d)", re.I)
ORDINAL_Q = re.compile(
    r"\b(first|second|third|fourth)\s+quarter(?:\s*(?:of\s+)?(?:fiscal\s+|FY\s?)?(?:year\s+)?'?(20\d\d|\d{2})(?!\d))?",
    re.I,
)
_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4}
NTH_QTR = re.compile(r"\b([1-4])(?:st|nd|rd|th)\s+(?:qtr|quarter)\b", re.I)
# a column that is not a period: a change, a percentage of revenue, a low/high range
NOT_PERIOD = re.compile(
    r"\bchange\b|o/\(u\)|\bvariance\b|\bgrowth\b|y/y|yoy|q/q|\bvs\.?\b|% of|\bincrease\b|\bdecrease\b|"
    r"\blow\b|\bhigh\b|guidance|outlook|\btarget|\bbps\b|\bpoints?\b",
    re.I,
)


def _yy(s: str) -> int:
    return int(s) + 2000 if len(s) == 2 else int(s)


def iso(month: str, day: str | int, year: str | int) -> str:
    """ISO date from a printed month, day and year ("" when it is not a date)."""
    m = MONTHS.get(str(month).lower().rstrip("."))
    try:
        return date(int(year), m or 0, int(day)).isoformat()
    except ValueError:
        return ""


@dataclass(frozen=True)
class Calendar:
    """The company's fiscal calendar from what it has filed: fiscal year ends and quarter ends (ISO)."""

    fy_ends: tuple[str, ...] = ()
    quarter_ends: tuple[str, ...] = ()

    def fy_end(self, year: int) -> str:
        """The end of the fiscal year named ``year`` (the calendar year it ends in), "" when unknown.
        A year after the last filed one repeats its month and day (month-end companies only: a 52/53-week
        year's end moves, and those companies print the date)."""
        known = {int(e[:4]): e for e in self.fy_ends}
        if year in known:
            return known[year]
        if not known:
            return ""
        last = date.fromisoformat(max(self.fy_ends))
        return _shift(last, year - last.year)

    def fiscal_year(self, end: str) -> int | None:
        """The fiscal year a date falls in (None without a calendar)."""
        if not self.fy_ends:
            return None
        d = date.fromisoformat(end)
        last = date.fromisoformat(max(self.fy_ends))
        for k in range(-6, 7):
            fe = date.fromisoformat(self.fy_end(last.year + k) or last.isoformat())
            if d <= fe + timedelta(days=12):
                return fe.year
        return None

    def q_end(self, fy: int, q: int) -> str:
        """The end of fiscal quarter ``q`` of fiscal year ``fy``: the fiscal year end for Q4, else the same
        quarter of an earlier filed year moved forward (month-end companies), "" when unknown."""
        if q == 4:
            return self.fy_end(fy)
        from erw.engine.quarters import fiscal_quarter

        for e in sorted(self.quarter_ends, reverse=True):
            fq = fiscal_quarter(e, list(self.fy_ends))
            if fq and fq[1] == q and _month_end(date.fromisoformat(e)):
                return _shift(date.fromisoformat(e), fy - fq[0])
        return ""

    def is_fy_end(self, end: str) -> bool:
        """Whether a date is a fiscal year end: a filed one, or the next one on the same calendar."""
        if not end or not self.fy_ends:
            return False
        d = date.fromisoformat(end)
        if any(abs((d - date.fromisoformat(e)).days) <= 10 for e in self.fy_ends):
            return True
        last = date.fromisoformat(max(self.fy_ends))
        return any(abs((d - date.fromisoformat(_shift(last, k))).days) <= 10 for k in range(1, 4))


def _month_end(d: date) -> bool:
    return d.day == _cal.monthrange(d.year, d.month)[1]


def _shift(d: date, years: int) -> str:
    y = d.year + years
    day = _cal.monthrange(y, d.month)[1] if _month_end(d) else min(d.day, _cal.monthrange(y, d.month)[1])
    return date(y, d.month, day).isoformat()


@dataclass(frozen=True)
class Period:
    kind: str  # FY | Q | 6M | 9M | I
    end: str  # ISO
    label: str = ""  # the header as printed

    @property
    def key(self) -> tuple[str, str]:
        return (self.kind, self.end)


def _duration(text: str) -> str:
    m = DURATION.search(text)
    if not m:
        return ""
    if m.group("q"):
        return "Q"
    if m.group("y"):
        return "FY"
    raw = m.group("n").lower()
    n = int(raw) if raw.isdigit() else _WORD_N.get(raw, 0)
    if m.group("u").lower().startswith("week"):
        return (
            "Q"
            if 11 <= n <= 17
            else "6M"
            if 23 <= n <= 29
            else "9M"
            if 35 <= n <= 41
            else "FY"
            if n >= 51
            else ""
        )
    return {3: "Q", 6: "6M", 9: "9M", 12: "FY"}.get(n, "")


def period_of(text: str, cal: Calendar | None = None, instant: bool = False) -> Period | None:
    """The reporting period a column header names, or None when it names none (a change column, a range,
    a header that cannot be dated). ``instant``: a date without a duration is a balance date."""
    t = " ".join(text.split())
    if not t or NOT_PERIOD.search(t):
        return None
    dur = _duration(t)
    d = DATE.search(t)
    end = iso(d.group(1), d.group(2), d.group(3)) if d else ""
    if not end:
        md, yr = MONTH_DAY.search(t), YEAR.findall(t)
        if md and yr:
            end = iso(md.group(1), md.group(2), yr[-1])
    if end:
        if dur:
            return Period(dur, end, t)
        return Period("I", end, t) if instant else None
    if cal is None:
        return None
    q = Q_CODE.search(t)
    if q:
        n, y = int(q.group(1) or q.group(3)), _yy(q.group(2) or q.group(4))
        end = cal.q_end(y, n)
        return Period("Q", end, t) if end else None
    # a year over "1st Qtr | 2nd Qtr | 3rd Qtr | 4th Qtr | Year" (operating statistics by quarter)
    yr = YEAR.findall(t)
    nq = NTH_QTR.search(t)
    if nq and len(set(yr)) == 1:
        end = cal.q_end(int(yr[0]), int(nq.group(1)))
        return Period("Q", end, t) if end else None
    if len(set(yr)) == 1 and re.fullmatch(
        r"(?:20\d\d\s+(?:full\s+)?year|(?:full\s+)?year\s+20\d\d)", t, re.I
    ):
        end = cal.fy_end(int(yr[0]))
        return Period("FY", end, t) if end else None
    o = ORDINAL_Q.search(t)
    fy = FY_CODE.search(t)
    if o and (o.group(2) or fy):
        y = _yy(o.group(2) or (fy.group(1) if fy else ""))
        end = cal.q_end(y, _ORD[o.group(1).lower()])
        return Period("Q", end, t) if end else None
    if fy:
        end = cal.fy_end(_yy(fy.group(1)))
        return Period("FY", end, t) if end else None
    return None


# ------------------------------------------------------------------ tables with period columns
SCALE = re.compile(
    r"\(?\s*(?:\$|dollars|amounts|u\.s\. dollars|shares)?\s*(?:and shares\s+)?in\s+"
    r"(thousands|millions|billions)\b|"
    r"\(\s*\$?\s*(?:in\s+)?(thousands|millions|billions|000s|mm|m)\b",
    re.I,
)
_SCALES = {"thousands": 1_000, "000s": 1_000, "millions": 1_000_000, "mm": 1_000_000, "m": 1_000_000}
_SCALES["billions"] = 1_000_000_000
STATEMENT_TITLE = (
    ("cash_flow", re.compile(r"statements? of cash flows?|cash flows? statements?", re.I)),
    ("balance", re.compile(r"balance sheets?|statements? of financial (?:position|condition)", re.I)),
    (
        "income",
        re.compile(
            r"statements? of (?:consolidated )?(?:operations|income|earnings|comprehensive)|"
            r"income statements?",
            re.I,
        ),
    ),
)
NOT_A_STATEMENT = re.compile(r"reconcil|non[- ]gaap|supplement|segment|guidance|outlook|target", re.I)


@dataclass
class Row:
    label: str
    section: str  # the heading the row sits under ("Cost of revenue")
    values: dict[int, float]  # column index -> printed figure
    pct: bool = False
    usd: bool = False  # a figure of the row is printed with a dollar sign


@dataclass
class FinTable:
    title: str
    statement: str  # income | balance | cash_flow | "" (a summary, statistics or reconciliation table)
    scale: int  # 0 = not stated
    columns: list[Period | None]  # one per leaf column; None = not a period
    headers: list[str]
    rows: list[Row]
    unaudited: bool = False


def _header_like(cells: list[Cell]) -> bool:
    """A header row: nothing but periods, dates, years, captions and column words."""
    if not cells:
        return False
    for c in cells:
        t = c.text
        if re.fullmatch(r"(?:19|20)\d\d", t):
            continue
        if num(t) is not None:
            return False
        if not (
            DATE.search(t)
            or MONTH_DAY.search(t)
            or DURATION.search(t)
            or Q_CODE.search(t)
            or FY_CODE.search(t)
            or ORDINAL_Q.search(t)
            or NOT_PERIOD.search(t)
            or SCALE.search(t)
            or _QTR_OR_YEAR.search(t.strip())
            or re.search(
                r"^\(.*\)$|unaudited|\bended\b|\bas of\b|\bweeks\b|^results for\b|^\$ millions", t, re.I
            )
        ):
            return False
    return True


def _statement_of(title: str) -> str:
    if NOT_A_STATEMENT.search(title):
        return ""
    return next((name for name, pat in STATEMENT_TITLE if pat.search(title)), "")


_QTR_OR_YEAR = re.compile(r"^(?:[1-4](?:st|nd|rd|th)\s+(?:qtr|quarter)|(?:full\s+)?year)\.?$", re.I)


def _leaf_columns(header: list[list[Cell]]) -> tuple[list[Cell], list[str]]:
    """The leaf header cells (the last header row that names a year, a date or a period code) and, for
    each, the header text stacked above it (the spanning "Three Months Ended" over its date)."""
    leaf_i = -1
    for i, row in enumerate(header):
        if any(YEAR.search(c.text) or Q_CODE.search(c.text) or FY_CODE.search(c.text) for c in row):
            leaf_i = i
    if leaf_i < 0:
        return [], []
    # a year over "1st Qtr | 2nd Qtr | 3rd Qtr | 4th Qtr | Year": the quarter row is the leaf row
    by_year = False
    for i in range(leaf_i + 1, len(header)):
        if any(_QTR_OR_YEAR.search(c.text.strip()) for c in header[i]):
            leaf_i, by_year = i, True
    cand = [
        c
        for c in header[leaf_i]
        if not SCALE.search(c.text) or YEAR.search(c.text) or Q_CODE.search(c.text) or DURATION.search(c.text)
    ]
    # the first cell of a header row is often the caption over the labels: it is a column only when dated
    leaves = [
        c
        for j, c in enumerate(cand)
        if j or YEAR.search(c.text) or Q_CODE.search(c.text) or FY_CODE.search(c.text) or len(cand) == 1
    ]
    leaves = [c for c in leaves if not re.fullmatch(r"\(.*\)", c.text) or YEAR.search(c.text)]
    if by_year:
        leaves = [c for c in header[leaf_i] if _QTR_OR_YEAR.search(c.text.strip())]
    stacked: list[str] = []
    for n, leaf in enumerate(leaves):
        parts: list[str] = []
        for row in header[:leaf_i]:
            dated = [
                c
                for c in row
                if DURATION.search(c.text)
                or MONTH_DAY.search(c.text)
                or FY_CODE.search(c.text)
                or (by_year and re.fullmatch(r"20\d\d", c.text.strip()))
            ]
            best = max(
                dated,
                key=lambda c: min(c.end, leaf.end) - max(c.pos, leaf.pos),
                default=None,
            )
            if best is not None and min(best.end, leaf.end) - max(best.pos, leaf.pos) > 0:
                parts.append(best.text)
            elif dated and len(leaves) % len(dated) == 0 and all(c.span == 1 for c in row):
                parts.append(dated[n // (len(leaves) // len(dated))].text)  # no spans: split evenly
        stacked.append(" ".join([*parts, leaf.text]))
    return leaves, stacked


def fin_table(block: Block, title: str, cal: Calendar | None = None) -> FinTable | None:
    """One table read by period column, or None when its header names no period."""
    rows = [merged(r) for r in block.rows]
    rows = [r for r in rows if r]
    # a caption printed as the table's first row ("Volumes and Prices") belongs to the title
    while len(rows) > 2 and len(rows[0]) == 1 and not _header_like(rows[0]) and _header_like(rows[1]):
        title = f"{title} {rows[0][0].text}".strip()
        rows = rows[1:]
    n_head = 0
    while n_head < len(rows) and _header_like(rows[n_head]):
        n_head += 1
    if not n_head or n_head == len(rows):
        return None
    leaves, stacked = _leaf_columns(rows[:n_head])
    if not leaves:
        return None
    head_text = " ".join(c.text for r in rows[:n_head] for c in r)
    statement = _statement_of(title)
    cols = [
        None
        if NOT_PERIOD.search(leaf.text)
        else period_of(s, cal, instant=statement == "balance" or not DURATION.search(head_text))
        for leaf, s in zip(leaves, stacked, strict=True)
    ]
    if not any(cols):
        return None
    sm = SCALE.search(title) or SCALE.search(head_text)
    scale = _SCALES.get((sm.group(1) or sm.group(2)).lower(), 0) if sm else 0
    out: list[Row] = []
    section = ""
    for cells in rows[n_head:]:
        label_cells = [c for c in cells if num(c.text) is None]
        nums = [c for c in cells if num(c.text) is not None]
        if nums and label_cells and label_cells[0].pos > nums[0].pos:
            label_cells = []
        label = clean_label(label_cells[0].text) if label_cells else ""
        if not nums:
            if label:
                section = label
            continue
        if not label:
            continue
        values: dict[int, float] = {}
        placed = True
        for c in nums:
            hit = [i for i, leaf in enumerate(leaves) if min(c.end, leaf.end) - max(c.pos, leaf.pos) > 0]
            if len(hit) != 1 or hit[0] in values:
                placed = False
                break
            values[hit[0]] = num(c.text) or 0.0
        if not placed:
            if len(nums) != len(leaves):
                continue  # figures that cannot be put under a column: the row is not read
            values = {i: num(c.text) or 0.0 for i, c in enumerate(nums)}
        pct, usd = any(c.text.endswith("%") for c in nums), any("$" in c.text for c in nums)
        out.append(Row(label, section, values, pct, usd))
        if re.match(r"total\b", label, re.I):
            section = ""
    if not out:
        return None
    return FinTable(
        title=title,
        statement=statement,
        scale=scale,
        columns=cols,
        headers=stacked,
        rows=out,
        unaudited=bool(re.search(r"unaudited", f"{title} {head_text}", re.I)),
    )


def fin_tables(html: str, cal: Calendar | None = None) -> list[FinTable]:
    """Every table of the exhibit whose header names reporting periods, with the title printed above it."""
    out: list[FinTable] = []
    recent: list[str] = []
    for b in blocks(html):
        if b.kind == "text":
            if len(b.text) <= 160 and not re.fullmatch(r"\d{1,3}", b.text):
                recent = [*recent[-3:], b.text]
            else:
                recent = [] if len(b.text) > 400 else recent
            continue
        t = fin_table(b, " ".join(recent), cal)
        if t is not None:
            out.append(t)
        recent = []  # what stood above this table titles this table, not the next
    return out


def report_period(html: str, cal: Calendar) -> tuple[Period | None, bool]:
    """(the period the release reports, whether it also closes a fiscal year), from its opening sentence
    ("... results for its fourth quarter and FY2026 ended Nov. 27, 2026"), else the newest period in its
    tables. (None, False) when neither says."""
    head = " ".join(b.text for b in blocks(html)[:60] if b.kind == "text")[:6000]
    end = ""
    m = re.search(
        rf"\b(?:quarter|year|period|weeks|months|20\d\d)\b[^.;]{{0,120}}?\b(?:ended|ending)\s+(?:on\s+)?"
        rf"(({_MONTH})\.?\s*(\d{{1,2}})\s*,?\s*(20\d\d))",
        head,
        re.I,
    )
    if m:
        end = iso(m.group(2), m.group(3), m.group(4))
    if not end:
        ends = sorted({c.end for t in fin_tables(html, cal) for c in t.columns if c and c.kind != "I"})
        end = ends[-1] if ends else ""
    if not end:
        return None, False
    return Period("Q", end), cal.is_fy_end(end)


# ------------------------------------------------------------------ tying rows to filed figures
@dataclass
class Filed:
    """What the company has filed, by line and period: the yardstick every release row is held against."""

    cells: dict[tuple[str, str, str], float] = field(default_factory=dict)  # (line, kind, end) -> value
    info: dict[str, dict[str, Any]] = field(default_factory=dict)  # line -> unit, label, descriptive fields
    spans: dict[tuple[str, str], str] = field(default_factory=dict)  # (kind, end) -> the filed period string
    latest: str = ""  # the latest period end the run holds: later ends are the release's new periods

    def lines_at(self, kind: str, end: str) -> list[str]:
        return [ln for (ln, k, e) in self.cells if k == kind and e == end]


_PERIOD = re.compile(r"^(FY|3M|6M|9M)\s+(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")
_AT = re.compile(r"^at\s+(\d{4}-\d{2}-\d{2})$")
DESCRIPTIVE = ("line_label", "statement", "parent", "kind", "style", "sign", "model_key")
STANDARD_FIELDS = ("statement", "std_label", "concept")  # what the reader adds for itself: never stored


def filed(rows: list[dict[str, Any]], companyfacts: dict[str, Any] | None = None) -> Filed:
    """Index fact rows (Stage 3 shape: value in $ millions for money and shares, as stated otherwise) by
    line and period. Release rows already in the run are not a yardstick.

    ``companyfacts`` (SEC XBRL) adds the year-to-date figures of each line's own concept, which the
    statements do not keep for earlier years. The fourth quarter, which a 10-K never states, is the fiscal
    year less the nine months (or less the three quarters) when those are filed."""
    out = Filed()
    concepts: dict[str, str] = {}
    for r in rows:
        if r.get("status", "approved") == "rejected" or MARK in str(r.get("source") or ""):
            continue
        v = r.get("value")
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        period = str(r.get("period") or "").strip()
        line = str(r.get("line_item") or "")
        if m := _PERIOD.match(period):
            kind = {"3M": "Q"}.get(m.group(1), m.group(1))
            end = m.group(3)
        elif m := _AT.match(period):
            kind, end = "I", m.group(1)
        else:
            continue
        out.cells[(line, kind, end)] = float(v)
        out.spans.setdefault((kind, end), period)
        info = out.info.setdefault(line, {"unit": str(r.get("unit") or "USD")})
        for k in DESCRIPTIVE:
            if r.get(k) is not None:
                info.setdefault(k, r[k])
        c = _CONCEPT.search(str(r.get("source") or ""))
        if c:
            info.setdefault("concept", c.group(2))
            if kind != "I":
                concepts.setdefault(line, c.group(0))
        if "statement" not in info and line in _STANDARD:
            info["statement"], info["std_label"] = _STANDARD[line]
    out.latest = max((e for (_ln, _k, e) in out.cells), default="")
    if companyfacts:
        _add_year_to_date(out, concepts, companyfacts)
    fy_ends = sorted({e for (_ln, k, e) in out.cells if k == "FY"})
    snapshot = dict(out.cells)
    for (line, kind, end), total in snapshot.items():
        if kind != "FY" or (line, "Q", end) in snapshot or out.info[line]["unit"] != "USD":
            continue
        before = [e for e in fy_ends if e < end]
        start = before[-1] if before else (date.fromisoformat(end) - timedelta(days=380)).isoformat()
        if (date.fromisoformat(end) - date.fromisoformat(start)).days > 380:
            continue
        nine = [v for (ln, k, e), v in snapshot.items() if ln == line and k == "9M" and start < e < end]
        qs = [v for (ln, k, e), v in snapshot.items() if ln == line and k == "Q" and start < e < end]
        if len(nine) == 1:
            out.cells[(line, "Q", end)] = total - nine[0]
        elif len(qs) == 3:
            out.cells[(line, "Q", end)] = total - sum(qs)
    return out


_CONCEPT = re.compile(r"\b(us-gaap|srt|dei):([A-Za-z0-9]+)")


def _standard() -> dict[str, tuple[str, str]]:
    from erw.engine.statements import STATEMENTS

    return {r.key: (name, r.label) for name, (_title, rows) in STATEMENTS.items() for r in rows}


_STANDARD = _standard()  # standard line key -> (statement, label)


def _add_year_to_date(out: Filed, concepts: dict[str, str], companyfacts: dict[str, Any]) -> None:
    """Six- and nine-month figures (and quarters) of each line's concept, as filed, where the run has none."""
    facts = companyfacts.get("facts") or {}
    for line, concept in concepts.items():
        prefix, _, name = concept.partition(":")
        if out.info[line]["unit"] != "USD":
            continue
        units = ((facts.get(prefix) or {}).get(name) or {}).get("units") or {}
        best: dict[tuple[str, str], tuple[str, float]] = {}
        for row in units.get("USD") or []:
            if "start" not in row or not isinstance(row.get("val"), (int, float)):
                continue
            days = (date.fromisoformat(row["end"]) - date.fromisoformat(row["start"])).days
            kind = (
                "Q"
                if 80 <= days <= 115
                else "6M"
                if 160 <= days <= 200
                else "9M"
                if 240 <= days <= 290
                else "FY"
                if 340 <= days <= 380
                else ""
            )
            if not kind:
                continue
            key, filed_on = (kind, str(row["end"])), str(row.get("filed") or "")
            if key not in best or filed_on > best[key][0]:
                best[key] = (filed_on, float(row["val"]) / 1_000_000)
        # A company line may be one member of the concept (subscription revenue within Revenues), and
        # companyfacts holds only the undivided total: the concept speaks for the line only when its
        # figures equal the line's own wherever both exist. The run stores costs and outflows as positive
        # figures whatever the filing's sign: follow the run.
        agree: set[bool] = set()
        differ = False
        for (kind, end), (_f, v) in best.items():
            have = out.cells.get((line, kind, end))
            if have is None:
                continue
            if abs(abs(have) - abs(v)) > max(0.01, 0.0001 * abs(v)):
                differ = True
            elif abs(have) > 0:
                agree.add((have >= 0) == (v >= 0))
        if differ or len(agree) != 1:
            continue
        sign = 1.0 if agree.pop() else -1.0
        for (kind, end), (_f, v) in best.items():
            if kind != "FY":
                out.cells.setdefault((line, kind, end), v * sign)


def _words(text: str) -> set[str]:
    return {
        w for w in re.findall(r"[a-z]+", text.lower()) if w not in ("and", "of", "the", "net", "total", "for")
    }


def _display(v: float, unit: str, scale: int) -> list[float]:
    """A printed figure in the run's units, as it might be meant: money and shares in millions (shares
    are sometimes printed in thousands whatever the table's scale); per-share and ratios as printed."""
    if unit == "USD":
        return [v * scale / 1_000_000]
    if unit == "shares":
        return list(dict.fromkeys([v * scale / 1_000_000, v / 1_000, v]))
    return [v]


def _close(a: float, b: float, unit: str, scale: int) -> bool:
    if unit in ("USD", "shares"):
        tol = max(0.51 * scale / 1_000_000, 1e-6)  # half a unit of what the table prints, no more
    else:
        tol = 0.0051
    return abs(abs(a) - abs(b)) <= tol


@dataclass
class Tied:
    line: str
    label: str  # the release's wording
    statement: str
    unit: str
    values: dict[tuple[str, str], float]  # new (kind, end) -> value in the run's units and sign
    anchor: str  # the filed figure the row was tied to, in words
    info: dict[str, Any] = field(default_factory=dict)


@dataclass
class TieResult:
    tied: list[Tied] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)  # "Table title: row label (why)"
    tables: int = 0


def _match(
    row: Row, t: FinTable, scale: int, known: Filed
) -> tuple[list[tuple[str, float, float, int]], str]:
    """Lines whose filed figures equal the row's in every column both have (at least one, not zero):
    (line, factor from printed to the run's units, label similarity, shared columns)."""
    out = []
    anchor = ""
    cols = [(i, p) for i, p in enumerate(t.columns) if p is not None and i in row.values]
    seen: set[str] = set()
    for _i, p in cols:
        for line in known.lines_at(p.kind, p.end):
            if line in seen:
                continue
            seen.add(line)
            unit = known.info[line]["unit"]
            shared = [(i, q) for i, q in cols if (line, q.kind, q.end) in known.cells]
            factor = 0.0
            for f in _factors(unit, scale):
                signs = set()
                ok = bool(shared)
                real = 0
                for i, q in shared:
                    have, got = known.cells[(line, q.kind, q.end)], row.values[i] * f
                    if not _close(got, have, unit, scale if f != 1.0 or unit != "shares" else 1_000_000):
                        ok = False
                        break
                    if abs(have) >= (1.0 if unit in ("USD", "shares", "count") else 0.005):
                        real += 1
                        signs.add((have >= 0) == (got >= 0))
                if ok and real and len(signs) == 1:
                    factor = f * (1.0 if signs.pop() else -1.0)
                    break
            if not factor:
                continue
            info = known.info[line]
            theirs = _words(
                f"{info.get('line_label') or ''} {info.get('std_label') or ''} "
                + re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(info.get("concept") or ""))
            )
            mine = _words(row.label)
            if info.get("parent") or len(mine) <= 1:  # "Diluted" says what it is only under its heading
                mine |= _words(row.section)
            if any((a in mine and b in theirs and a not in theirs) for a, b in _OPPOSITES):
                continue
            sim = len(mine & theirs) / max(len(mine | theirs), 1)
            if t.statement and info.get("statement") == t.statement:
                sim += 0.5
            out.append((line, factor, sim, len(shared)))
            i0, q0 = shared[0]
            anchor = anchor or f"{q0.label or q0.end}: {row.values[i0]:,.2f}".rstrip("0").rstrip(".")
    return out, anchor


# a row that says one of these is never the line that says the other, whatever the figures
_OPPOSITES = (
    ("basic", "diluted"),
    ("diluted", "basic"),
    ("current", "noncurrent"),
    ("noncurrent", "current"),
)


def _factors(unit: str, scale: int) -> list[float]:
    if unit == "USD":
        return [scale / 1_000_000]
    if unit == "shares":
        return list(dict.fromkeys([scale / 1_000_000, 0.001, 1.0, 0.000001]))
    return [1.0]


def _group_sums(t: FinTable) -> list[Row]:
    """Rows that share a label within one table ("Debt" under current and under long-term liabilities),
    added up: the filed line may be their sum."""
    by: dict[str, list[Row]] = {}
    for r in t.rows:
        by.setdefault(r.label.lower(), []).append(r)
    out = []
    for rows in by.values():
        if len(rows) < 2:
            continue
        cols = set.intersection(*(set(r.values) for r in rows))
        if cols:
            out.append(Row(rows[0].label, "", {i: sum(r.values[i] for r in rows) for i in cols}, rows[0].pct))
    return out


def _pick(row: Row, t: FinTable, scale: int, known: Filed) -> tuple[tuple[str, float] | None, str, str]:
    """((line, factor) | None, the filed figure it was tied to, why not)."""
    matches, anchor = _match(row, t, scale, known)
    if not matches:
        return None, anchor, "no comparative column equals a figure as filed"
    ranked = sorted(matches, key=lambda m: -m[2])
    if len({m[0] for m in ranked}) > 1 and ranked[0][2] - ranked[1][2] < 0.2:
        return None, anchor, f"its comparative figure equals {len(ranked)} filed lines"
    line, factor, sim, shared = ranked[0]
    unit = known.info[line]["unit"]
    words = sim - (0.5 if t.statement and known.info[line].get("statement") == t.statement else 0.0)
    small = all(abs(v) < 20 for v in row.values.values())
    if unit == "pure" and words < 0.3:
        return None, anchor, "a ratio that equals a filed one by value only"
    if unit != "USD" and words <= 0:
        return None, anchor, "a per-share figure, share count or ratio that equals a filed one by value only"
    if small and shared < 2 and words <= 0:
        return None, anchor, "a small figure that equals a filed one in one period only"
    return (line, factor), anchor, ""


def tie(tables: list[FinTable], known: Filed, upto: str = "") -> TieResult:
    """Release rows as new figures for the lines they tie to (see the module text).

    Only periods later than everything the run holds are new (a prior-year quarter printed for comparison
    is not), and none later than ``upto`` (the period the release reports: its targets are not results).
    Rows with the same label in one table are tied one by one; when one of them cannot be (a current
    portion that was nil a year ago), their sum is tied instead, or all are left out."""
    res = TieResult(tables=len(tables))
    got: dict[tuple[str, str, str], float] = {}

    def is_new(p: Period | None) -> bool:
        return p is not None and p.end > known.latest and (not upto or p.end <= upto)

    for t in tables:
        if not any(is_new(p) for p in t.columns):
            continue
        scales = [t.scale] if t.scale else [1_000_000, 1_000, 1]
        scale, best_n = scales[0], -1
        if len(scales) > 1:  # scale not printed: the one that ties the most rows, three at least
            for s in scales:
                n = sum(1 for r in t.rows if _pick(r, t, s, known)[0] is not None)
                if n > best_n:
                    scale, best_n = s, n
            if best_n < 3:
                continue
        name = t.title[-70:].strip() or "table"
        labels: dict[str, int] = {}
        for r in t.rows:
            labels[r.label.lower()] = labels.get(r.label.lower(), 0) + 1
        picks = [(r, *_pick(r, t, scale, known)) for r in t.rows]
        untied_dupes = {
            r.label.lower() for r, hit, _a, _w in picks if hit is None and labels[r.label.lower()] > 1
        }
        use: list[tuple[Row, tuple[str, float], str]] = []
        for r, hit, anchor, why in picks:
            if r.label.lower() in untied_dupes:
                continue
            if hit is None:
                if t.statement and any(abs(v) >= 1 for i, v in r.values.items() if is_new(t.columns[i])):
                    res.left_out.append(f"{name}: {r.label} ({why})")
                continue
            use.append((r, hit, anchor))
        for r in _group_sums(t):
            if r.label.lower() not in untied_dupes:
                continue
            hit, anchor, why = _pick(r, t, scale, known)
            if hit is None:
                if t.statement:
                    res.left_out.append(
                        f"{name}: {r.label} (printed {labels[r.label.lower()]} times; neither each row nor "
                        "their sum equals a filed figure)"
                    )
                continue
            use.append((Row(f"{r.label} (rows of that name added up)", "", r.values, r.pct), hit, anchor))
        # two rows of one table tied to the same line with different figures: neither is used
        by_line: dict[str, list[Row]] = {}
        for row, (line, _f), _a in use:
            by_line.setdefault(line, []).append(row)
        twice = {
            ln
            for ln, rows in by_line.items()
            if len(rows) > 1 and any(r.values != rows[0].values for r in rows)
        }
        for ln in sorted(twice):
            res.left_out.append(
                f"{name}: {' / '.join(r.label for r in by_line[ln])} "
                "(both equal the filed figures of one line)"
            )
        for row, (line, factor), anchor in use:
            if line in twice:
                continue
            info = known.info[line]
            values: dict[tuple[str, str], float] = {}
            for i, p in enumerate(t.columns):
                if not is_new(p) or i not in row.values or p is None:
                    continue
                v = round(row.values[i] * factor, 6)
                key = (line, p.kind, p.end)
                if key in got:
                    if not _close(got[key], v, info["unit"], scale):
                        res.left_out.append(
                            f"{name}: {row.label} {p.end} ({v:,.2f} here, {got[key]:,.2f} in another table)"
                        )
                    continue
                got[key] = v
                values[(p.kind, p.end)] = v
            if values:
                res.tied.append(
                    Tied(
                        line,
                        row.label,
                        info.get("statement") or t.statement,
                        info["unit"],
                        values,
                        anchor,
                        info,
                    )
                )
    return res


def period_string(kind: str, end: str, known: Filed) -> str:
    """The Stage 3 period string for a new period, with the length of the same period a year earlier."""
    if kind == "I":
        return f"at {end}"
    e = date.fromisoformat(end)
    days = {"FY": 363, "Q": 90, "6M": 181, "9M": 272}[kind]
    if kind == "Q":  # a quarter starts the day after the filed period before it ends
        before = [x for (_k, x) in known.spans if 80 <= (e - date.fromisoformat(x)).days <= 100]
        if before:
            return f"3M {(date.fromisoformat(max(before)) + timedelta(days=1)).isoformat()}..{end}"
    for (k, old), span in known.spans.items():
        if k == kind and 350 <= (e - date.fromisoformat(old)).days <= 380:
            m = _PERIOD.match(span)
            if m:
                days = (date.fromisoformat(m.group(3)) - date.fromisoformat(m.group(2))).days
                if kind == "FY":  # a fiscal year starts the day after the one before it ends
                    days = (e - date.fromisoformat(old)).days - 1
            break
    return f"{'3M' if kind == 'Q' else kind} {(e - timedelta(days=days)).isoformat()}..{end}"


def fact_rows(res: TieResult, known: Filed, source: str, url: str = "") -> list[dict[str, Any]]:
    """Stage 3 fact rows for the tied figures, marked as release figures. A fiscal year the release gives
    only by quarter (cash flow in a fourth-quarter release) is the filed nine months plus that quarter."""
    out: list[dict[str, Any]] = []
    have: set[tuple[str, str, str]] = set()

    def add(t: Tied, kind: str, end: str, value: float, how: str) -> None:
        if (t.line, kind, end) in have:
            return
        have.add((t.line, kind, end))
        row: dict[str, Any] = {
            "line_item": t.line,
            "period": period_string(kind, end, known),
            "value": round(value, 4),
            "unit": t.unit,
            "scale": 1_000_000 if t.unit in ("USD", "shares") else 1,
            "source": f"{source}; {MARK}: {how}; {url}",
            "status": "approved",
        }
        if t.line not in _STANDARD:
            row.update({k: t.info[k] for k in DESCRIPTIVE if t.info.get(k) is not None})
        out.append(row)

    for t in res.tied:
        for (kind, end), v in t.values.items():
            add(t, kind, end, v, f"{t.label} (tied to {t.anchor})")
    fy_new = {end for t in res.tied for (kind, end) in t.values if kind == "FY"}
    for t in res.tied:
        if t.unit not in ("USD",):
            continue
        for (kind, end), v in t.values.items():
            if kind != "Q" or end not in fy_new or (t.line, "FY", end) in have:
                continue
            if (t.line, "FY", end) in known.cells:
                continue
            start = (date.fromisoformat(end) - timedelta(days=380)).isoformat()
            nine = [
                x for (ln, k, e), x in known.cells.items() if ln == t.line and k == "9M" and start < e < end
            ]
            if len(nine) == 1:
                add(
                    t,
                    "FY",
                    end,
                    nine[0] + v,
                    f"{t.label}: the filed nine months ({nine[0]:,.0f}) plus the release's fourth quarter "
                    f"({v:,.0f})",
                )
    return out


__all__ = [
    "MARK",
    "Block",
    "Calendar",
    "Cell",
    "Filed",
    "FinTable",
    "Period",
    "Row",
    "Tied",
    "TieResult",
    "blocks",
    "clean_label",
    "fact_rows",
    "filed",
    "fin_table",
    "fin_tables",
    "iso",
    "merged",
    "num",
    "period_of",
    "period_string",
    "report_period",
    "tie",
]
