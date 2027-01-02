"""Values of an industry's measures, read from a company's own filing or earnings release.

``erw.ingest.filing_kpis`` finds which measures a company *names*; this module reads what they *were*.
Which measures to look for, and how companies word them, comes from the industry library
(``industry_library.json``: the module's ``measures`` with their ``wordings``, ``unit`` and ``kind``), so the
same code reads ARR and net revenue retention for a software company, net interest margin and the CET1
ratio for a bank, comparable sales and the warehouse count for a retailer, production and the realized
price for an oil producer. Nothing here is written for one company or one sector.

Every value carries the period it belongs to (a fiscal-year end and a quarter end are kept apart), its
unit, and the sentence or table row it was read from. The rules err on the side of reading nothing:

* A sentence is read only when the measure's own wording is followed (or preceded) by a figure in the
  measure's unit through a plain link ("was", "of", "grew 27% year-over-year to", "as of <date> was").
* A wording with a qualifier in front that is not a plain lead-in ("AI-first ARR", "Card Services net
  charge-offs", "Digital Media ARR") is a part of the measure, not the measure, and is left out. The
  company's own name is read past ("Total Adobe ARR").
* Sentences about what the company expects (guidance, targets, outlook) are not results; the guidance
  reader (``erw.ingest.release_guidance``) reads those.
* A flow whose sentence does not say whether it is for the quarter or the year, in a document that reports
  both, is left out and listed.
* Two different figures for the same measure and period leave both out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from erw.ingest import release_tables as rt
from erw.ingest.kpi_templates import Measure, Template

__all__ = ["Doc", "Read", "Value", "period_string", "read", "read_sentence", "read_text", "sentences"]


@dataclass(frozen=True)
class Value:
    key: str  # the library measure, e.g. "kpi.arr"
    label: str  # the library's label
    value: float  # usd_m: $ millions; pct: a fraction (0.27); usd: dollars; count: the number
    unit: str  # the library unit: usd_m | pct | usd | count
    kind: str  # "I" (at a date) | "Q" | "FY"
    end: str  # the period end, ISO
    period: str  # the Stage 3 period string: "at 2026-10-31", "3M 2026-08-01..2026-10-31", "FY a..b"
    quote: str  # the sentence, or the table row
    where: str  # "text" | "table"
    wording: str = ""  # what the company called it


@dataclass
class Doc:
    """What the reader needs to know about the document: the period it reports and the company's name."""

    default: rt.Period | None  # the period the document reports (a quarter or a fiscal year)
    closes_year: bool = False  # it also reports the fiscal year ending on the same date
    calendar: rt.Calendar | None = None
    company_words: frozenset[str] = frozenset()
    parts: tuple[str, ...] = ()  # the company's segments by name: a figure under one is not the company's


@dataclass
class Read:
    values: list[Value] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ text
FORWARD = re.compile(
    r"\b(?:expects?|expected|expecting|guidance|outlook|targets?|targeting|anticipates?|forecasts?|will|"
    r"plans?\s+to|intends?\s+to|projected|projects|goal|aims?\s+to|should)\b",
    re.I,
)
PRIOR = re.compile(
    r"\b(?:prior[- ]year|year[- ]ago|a\s+year\s+ago|last\s+year|prior\s+quarter|"
    r"previous\s+(?:year|quarter))\b",
    re.I,
)
_SPLIT = re.compile(r"(?<=[a-z0-9)%”\"’'])[.;]\s+(?=[A-Z“\"$(])")
_SCALE = {
    "trillion": 1e12,
    "billion": 1e9,
    "bn": 1e9,
    "b": 1e9,
    "million": 1e6,
    "mm": 1e6,
    "m": 1e6,
    "thousand": 1e3,
    "k": 1e3,
}
MONEY = re.compile(
    r"\$\s?(\d[\d,]*(?:\.\d+)?)(?:\s*(trillion|billion|million|thousand|bn|mm|m|b|k)(?![A-Za-z]))?", re.I
)
CENTS = re.compile(r"(?<![\d.,$])(\d+(?:\.\d+)?)\s?(?:cents|¢)", re.I)
PCT = re.compile(r"(?<![\d.,$])(\d+(?:\.\d+)?)\s?(?:%|percent\b)", re.I)
COUNT = re.compile(
    r"(?<![\d.,$A-Za-z])(\d[\d,]*(?:\.\d+)?)(?:\s+(billion|million|thousand)\b)?(?!\s?(?:%|percent|cents|¢)|[\d,.]*\d)",
    re.I,
)
_DATE_TOKEN = re.compile(r"\bDATE(\d+)\b")

# words that may stand in front of a measure without changing what it is
LEAD_IN = frozenset(
    "the our its their a an of in and with total ending reported average period end period-end eop "
    "company companywide consolidated firmwide overall record strong for to was were is are that which "
    "had has have by on at as from while including includes include delivered delivering generated "
    "posted achieved reporting reported quarter year fiscal first second third fourth this net-new "
    "saw driving drove grew growing increased ended exited exiting quarter-end year-end annual "
    "worldwide global standardized firm firm's company's".split()
)
_LINK = (
    r"(?:was|were|is|are|of|totaled|totalled|reached|reaches|stood\s+at|came\s+in\s+at|"
    r"ended\s+(?:the\s+(?:quarter|year|period)\s+)?at|equaled|:)"
)
_WHEN = (
    r"(?:,?\s*(?:exiting|ending|at\s+the\s+end\s+of|as\s+of|at|for|in|during)\s+(?:the\s+)?"
    r"(?:(?:first|second|third|fourth)\s+)?(?:fiscal\s+)?"
    r"(?:quarter[- ]end|year[- ]end|quarter|year|period|DATE\d+|"
    r"Q[1-4]|20\d\d)(?:\s+(?:of\s+)?(?:fiscal\s+)?(?:year\s+)?(?:20\d\d|FY\s?\d{2,4}))?(?:\s+ended\s+DATE\d+)?\s*,?)"
)
_CHANGE_UP = r"(?:grew|increased|rose|improved|expanded|was\s+up|were\s+up|up)"
_CHANGE_DOWN = r"(?:decreased|declined|fell|contracted|was\s+down|were\s+down|down)"
_HOW = (
    r"(?:\s+(?:year[- ]over[- ]year|year[- ]on[- ]year|sequentially|yoy|y/y|quarter[- ]over[- ]quarter|"
    r"from\s+(?:the\s+)?(?:prior|last)\s+(?:year|quarter)|over\s+(?:the\s+)?(?:prior|last)\s+year|"
    r"in\s+constant\s+currency|as\s+reported|on\s+a\s+reported\s+basis)){0,3}"
)
_APPROX = r"(?:approximately\s+|about\s+|nearly\s+|roughly\s+|over\s+|more\s+than\s+|a\s+record\s+)?"
_PAREN = r"(?:\s*\([^)]{0,40}\))?"
# between a wording and its figure: "... was", "... as of DATE was", "... grew 27% year-over-year to"
AFTER = re.compile(
    rf"^{_PAREN}{_WHEN}?\s*(?:{_LINK}|(?:{_CHANGE_UP}|{_CHANGE_DOWN})\s+(?:by\s+)?{_APPROX}"
    rf"\d+(?:\.\d+)?\s?(?:%|percent|basis\s+points|bps){_HOW}\s*,?\s+to){_WHEN}?\s+{_APPROX}$",
    re.I,
)
# for a measure that is itself a change (comparable sales): "... increased 6.4%"
AFTER_CHANGE = re.compile(
    rf"^{_PAREN}{_WHEN}?\s*(?:(?P<up>{_CHANGE_UP}|{_LINK})|(?P<down>{_CHANGE_DOWN}))\s+(?:by\s+)?{_APPROX}$",
    re.I,
)
# between a figure and the wording that follows it: "$419.2 million was net new ARR", "951 warehouses".
# Not "of": "$5.6 billion of loans were realigned" is a part of the loan book that moved, not the book.
BEFORE = re.compile(r"^\s+(?:(?:was|were)\s+)?(?:total\s+|ending\s+)?$", re.I)
# a sentence that says what a measure means, or counts as of "today", states no period's figure
NOT_A_RESULT = re.compile(
    r"\b(?:is\s+calculated|are\s+calculated|is\s+defined|are\s+defined|we\s+define|defined\s+as|"
    r"calculated\s+(?:as|by)|represents?\s+the|compares\s+(?:its|our|the)|currently|as\s+of\s+today|to\s+date)\b",
    re.I,
)
HAS = re.compile(
    r"(?:\boperate[sd]?|\boperating|\bha[sd]|\bhave|\bwith|\btotal(?:ed|led|ing)|\bemploy(?:s|ed)?|\bserve[sd]?|"
    rf"\bended\s+(?:the\s+)?(?:quarter|year|period)\s+with)\s+{_APPROX}$",
    re.I,
)
YEAR_CUE = re.compile(
    r"\b(?:fiscal\s+year|full[- ]year|for\s+the\s+year|twelve\s+months|12\s+months|52\s+weeks|53\s+weeks|"
    r"(?:fiscal|FY)\s?(?:20)?\d\d(?!\s*(?:first|second|third|fourth|Q[1-4])))\b",
    re.I,
)
QUARTER_CUE = re.compile(
    r"\b(?:quarter|three\s+months|1[2346]\s+weeks|[1-4]Q\s?\d\d|Q[1-4])\b",
    re.I,
)


def sentences(text: str) -> list[str]:
    out = []
    for block in text.splitlines():
        block = re.sub(r"\s+", " ", block).strip()
        if block:
            out += [s.strip() for s in _SPLIT.split(block) if s.strip()]
    return out


def _wording_regex(w: str) -> tuple[re.Pattern[str], bool]:
    """(pattern, short): a short one-word wording ("arr", "nim", "cet1") is an abbreviation and must be
    printed with a capital ("ARR", "cRPO"), so "arr" in running text or "nim" in a name is not it."""
    w = w.strip().lower()
    body = re.escape(w).replace(r"\ ", r"[\s-]+").replace(r"\-", r"[\s-]?")
    short = " " not in w and len(re.sub(r"[^a-z0-9]", "", w)) <= 4
    return re.compile(rf"(?<![A-Za-z0-9&-]){body}(?![A-Za-z0-9&])", re.I), short


@dataclass(frozen=True)
class _Mention:
    start: int
    end: int
    measure: Measure
    text: str


def _mentions(s: str, tpl: Template) -> list[_Mention]:
    found: list[_Mention] = []
    for m in tpl.measures:
        for w in {x.lower() for x in (*m.wordings, m.label)}:
            pat, short = _wording_regex(w)
            for hit in pat.finditer(s):
                if short and hit.group(0) == hit.group(0).lower():
                    continue
                found.append(_Mention(hit.start(), hit.end(), m, hit.group(0)))
    found.sort(key=lambda x: (-(x.end - x.start), x.start))
    kept: list[_Mention] = []
    for f in found:
        if all(f.end <= k.start or f.start >= k.end for k in kept):
            kept.append(f)
    kept.sort(key=lambda x: x.start)
    # 'Annualized Recurring Revenue ("ARR")': the abbreviation in brackets belongs to the name before it
    out: list[_Mention] = []
    for f in kept:
        prev = out[-1] if out else None
        if (
            prev is not None
            and prev.measure.key == f.measure.key
            and re.fullmatch(r"\s*\(\s*[“\"'‘]?", s[prev.end : f.start])
            and (tail := re.match(r"[”\"'’]?\s*\)", s[f.end :]))
        ):
            out[-1] = _Mention(prev.start, f.end + tail.end(), prev.measure, prev.text)
        else:
            out.append(f)
    return out


def _plain_lead_in(s: str, start: int, own: frozenset[str]) -> bool:
    """Whether the words in front of a wording leave it the whole measure (see the module text)."""
    before = s[:start].rstrip()
    if not before or before[-1] in ",;:(—–":
        return True
    tokens = re.findall(r"[A-Za-z0-9&'’.$%-]+", before)
    while tokens:
        t = tokens[-1].strip(".").lower()
        if t in own and len(tokens) > 0:
            tokens.pop()
            continue
        break
    if not tokens:
        return True
    last = tokens[-1].strip(".")
    return last.lower() in LEAD_IN or bool(re.fullmatch(r"[\d.,%$]+", last))


def _money(m: re.Match[str], unit: str) -> float | None:
    v = float(m.group(1).replace(",", ""))
    word = (m.group(2) or "").lower()
    if unit == "usd_m":
        return v * _SCALE[word] / 1e6 if word else None  # "$6.26 billion", never a bare "$6.26"
    return v if not word else None  # a per-unit price: dollars as printed


def _figure(text: str, unit: str, pos: int = 0, anchored: bool = False) -> tuple[float, int, int] | None:
    """The first figure in ``unit`` at or after ``pos``: (value, start, end)."""
    pats: list[tuple[re.Pattern[str], str]]
    if unit in ("usd_m", "usd"):
        pats = [(MONEY, "money")] + ([(CENTS, "cents")] if unit == "usd" else [])
    elif unit == "pct":
        pats = [(PCT, "pct")]
    else:
        pats = [(COUNT, "count")]
    best: tuple[float, int, int] | None = None
    for pat, how in pats:
        m = pat.match(text, pos) if anchored else pat.search(text, pos)
        if not m:
            continue
        if how == "money":
            v = _money(m, unit)
        elif how == "cents":
            v = float(m.group(1)) / 100
        elif how == "pct":
            v = float(m.group(1)) / 100
        else:
            raw = m.group(1).replace(",", "")
            if re.fullmatch(r"(?:19|20)\d\d", raw) and not m.group(2):
                v = None  # a year, not a count
            else:
                v = float(raw) * _SCALE.get((m.group(2) or "").lower(), 1)
        if v is not None and (best is None or m.start() < best[1]):
            best = (v, m.start(), m.end())
    return best


def _last_figure(text: str, unit: str) -> tuple[float, int, int] | None:
    """The last figure in ``unit`` in ``text`` that ends where the text ends (bar spaces)."""
    pos, last = 0, None
    while (got := _figure(text, unit, pos)) is not None:
        last = got
        pos = got[2]
    if last is not None and not text[last[2] :].strip():
        return last
    return None


def period_string(kind: str, end: str, cal: rt.Calendar | None) -> str:
    if kind == "I":
        return f"at {end}"
    e = date.fromisoformat(end)
    ends = sorted({*(cal.fy_ends if cal else ()), *(cal.quarter_ends if cal else ())})
    if kind == "FY":
        prev = [x for x in (cal.fy_ends if cal else ()) if 350 <= (e - date.fromisoformat(x)).days <= 380]
        start = date.fromisoformat(prev[-1]) + timedelta(days=1) if prev else e - timedelta(days=364)
        return f"FY {start.isoformat()}..{end}"
    prev = [x for x in ends if 75 <= (e - date.fromisoformat(x)).days <= 120]
    start = date.fromisoformat(prev[-1]) + timedelta(days=1) if prev else e - timedelta(days=90)
    return f"3M {start.isoformat()}..{end}"


def _when(
    s: str, dates: list[str], m: _Mention, fig_start: int, doc: Doc
) -> tuple[tuple[str, str] | None, str]:
    """((kind, end) | None, why not) for the figure of mention ``m`` in sentence ``s``."""
    measure = m.measure
    default = doc.default
    cal = doc.calendar
    lo, hi = min(m.start, fig_start), max(m.end, fig_start)
    if PRIOR.search(s[:lo]):
        return None, "the sentence is about an earlier period"
    # an explicit date: the one between the wording and the figure, else the only one in the sentence
    between = [int(x.group(1)) for x in _DATE_TOKEN.finditer(s[lo:hi])]
    every = [int(x.group(1)) for x in _DATE_TOKEN.finditer(s)]
    explicit = dates[between[0]] if between else dates[every[0]] if len(set(every)) == 1 else ""
    if len(set(every)) > 1 and not between:
        return None, "the sentence names several dates"
    year_cue, quarter_cue = bool(YEAR_CUE.search(s)), bool(QUARTER_CUE.search(s))
    if measure.kind == "stock" or (measure.kind == "rate" and explicit):
        end = explicit or (default.end if default else "")
        if not end:
            return None, "no period: the document's period could not be read"
        return ("I", end), ""
    if default is None:
        return None, "no period: the document's period could not be read"
    if explicit and explicit != default.end:
        if cal and explicit in cal.quarter_ends and not year_cue:
            return ("Q", explicit), ""
        if cal and cal.is_fy_end(explicit) and year_cue:
            return ("FY", explicit), ""
        return None, "the date in the sentence is not the period the document reports"
    if default.kind == "FY":
        if quarter_cue and not year_cue:
            return None, "a quarter's figure in an annual report: which quarter is not read"
        return ("FY", default.end), ""
    if doc.closes_year:
        if year_cue and not quarter_cue:
            return ("FY", default.end), ""
        if quarter_cue and not year_cue:
            return ("Q", default.end), ""
        if measure.kind == "rate" and not year_cue:
            return ("Q", default.end), ""
        return None, "the sentence does not say whether the figure is for the quarter or the year"
    if year_cue and not quarter_cue:
        return None, "a full-year figure in a quarterly document"
    return ("Q", default.end), ""


def _sane(v: float, measure: Measure) -> bool:
    if measure.unit == "pct":
        return -1.0 <= v <= 10.0
    return v > 0


def read_sentence(sentence: str, tpl: Template, doc: Doc) -> tuple[list[Value], list[str]]:
    """Values the sentence states for the template's measures, and what was left out and why."""
    if FORWARD.search(sentence) or NOT_A_RESULT.search(sentence):
        return [], []
    dates: list[str] = []

    def keep(m: re.Match[str]) -> str:
        try:
            dates.append(rt.iso(m.group(1), m.group(2), m.group(3)))
        except ValueError:
            return m.group(0)
        return f"DATE{len(dates) - 1}"

    s = rt.DATE.sub(keep, sentence)
    mentions = _mentions(s, tpl)
    if not mentions:
        return [], []
    out: list[Value] = []
    left: list[str] = []
    used: list[tuple[int, int]] = []
    quote = sentence[:300]

    def free(a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y in used)

    def add(m: _Mention, v: float, a: int, b: int) -> None:
        if not _sane(v, m.measure):
            return
        when, why = _when(s, dates, m, a, doc)
        used.append((a, b))
        if when is None:
            left.append(f"{m.measure.label}: {why} (“{quote[:140]}”)")
            return
        kind, end = when
        out.append(
            Value(
                m.measure.key,
                m.measure.label,
                round(v, 6),
                m.measure.unit,
                kind,
                end,
                period_string(kind, end, doc.calendar),
                quote,
                "text",
                m.text,
            )
        )

    done: set[int] = set()
    for i, m in enumerate(mentions):
        if not _plain_lead_in(s, m.start, doc.company_words):
            done.add(i)  # a part of the measure: neither pattern may read it
            continue
        nxt = mentions[i + 1].start if i + 1 < len(mentions) else len(s)
        got = _figure(s, m.measure.unit, m.end)
        if got is None or got[1] >= nxt:
            continue
        v, a, b = got
        between = s[m.end : a]
        change = _is_change(m.measure)
        hit = AFTER_CHANGE.match(between) if change else None
        if hit is not None:
            v = -v if hit.group("down") else v
        elif not AFTER.match(between):
            continue
        if free(a, b):
            add(m, v, a, b)
            done.add(i)
    for i, m in enumerate(mentions):
        if i in done:
            continue
        prev = mentions[i - 1].end if i else 0
        head = s[prev : m.start]
        # the figure must end right before the wording (bar a plain link)
        cut = re.search(r"(?:\s+(?:(?:was|were|of)\s+)?(?:total\s+|ending\s+)?)$", head)
        body = head[: cut.start()] if cut else head
        got = _last_figure(body, m.measure.unit)
        if got is None or not BEFORE.match(head[got[2] :] or " "):
            continue
        v, a, b = got[0], prev + got[1], prev + got[2]
        if m.measure.unit == "count" and not HAS.search(s[:a]):
            continue  # "300 customers attended" is not the customer count
        if _is_change(m.measure):
            continue
        if free(a, b):
            add(m, v, a, b)
    return out, left


def _is_change(m: Measure) -> bool:
    """A measure that is itself a growth rate (comparable sales): "increased 6.4%" is its value."""
    return m.unit == "pct" and m.kind == "rate" and bool(STATED_AS_CHANGE.search(m.label))


STATED_AS_CHANGE = re.compile(r"comparable|same[- ]store|traffic|ticket|organic", re.I)


# ------------------------------------------------------------------ tables
_UNIT_NOTE = re.compile(r"\(([^)]*)\)\s*$")
TOTAL_ROW = re.compile(r"^(?:total(?:\s+company)?|consolidated|company|worldwide|composite|firmwide)$", re.I)
ADJUSTED = re.compile(r"\b(?:adjusted|non[- ]gaap|pro\s+forma|excluding)\b", re.I)
VARIANT = re.compile(r"\b(?:excluding|ex[- ]|adjusted|constant\s+currency|without)\b", re.I)


def _label_scale(label: str) -> tuple[str, float | None, str]:
    """("Available seat miles", 1e6, "millions") from "Available seat miles (millions)": the label without
    its notes in brackets ("(MBoed) (D)"), the scale they give, and the notes."""
    base, notes = label.strip(), []
    while m := _UNIT_NOTE.search(base):
        notes.append(m.group(1))
        base = base[: m.start()].strip()
    note = " ".join(notes)
    low = note.lower()
    scale: float | None = None
    if re.search(r"\bbillions?\b|\bbn\b", low):
        scale = 1e9
    elif re.search(r"\bmillions?\b|\bmm\b", low) or re.search(r"\bMM(?:Boe|cfe?d?)\b", note):
        scale = 1e6
    elif re.search(r"\bthousands?\b|\b000s?\b", low) or re.search(r"\bM(?:Boe?d|Bbld|Bod|Boe)\b", note):
        scale = 1e3
    elif re.search(r"cents|¢", low):
        scale = 0.01
    return base, scale, low


def _table_value(
    v: float, measure: Measure, scale: float | None, table_scale: int, pct: bool
) -> float | None:
    if measure.unit == "pct":
        return v / 100 if (pct or abs(v) > 1.5) else None  # "11.0%"; a bare 0.11 could be either
    if measure.unit == "usd_m":
        s = scale if scale and scale >= 1 else float(table_scale or 0)
        return v * s / 1e6 if s else None  # no printed scale: not read
    if measure.unit == "usd":
        return v * scale if scale and scale < 1 else v
    return v * scale if scale and scale >= 1 else v


def _column_when(p: rt.Period, measure: Measure) -> tuple[str, str] | None:
    if measure.kind == "stock":
        return ("I", p.end)
    if p.kind in ("Q", "FY"):
        return (p.kind, p.end)
    if p.kind == "I" and measure.kind == "rate":
        return ("I", p.end)
    return None


def _simple_table(block: rt.Block, title: str) -> rt.FinTable | None:
    """A table without dated column heads ("12 Weeks | Total Company | 11.0%"): labels and figures only."""
    rows: list[rt.Row] = []
    headers: dict[int, str] = {}
    for raw in block.rows:
        cells = [c for c in rt.merged(raw) if c.text.strip()]
        if not cells:
            continue
        figures = [(k, rt.num(c.text)) for k, c in enumerate(cells)]
        if all(v is None for _k, v in figures):
            for k, c in enumerate(cells):  # heading cells, lined up from the right like the figures
                headers.setdefault(k - len(cells), c.text.strip())
            continue
        if figures[0][1] is not None:
            continue
        values = {k - len(cells): v for k, v in figures[1:] if v is not None}
        if values:
            pct = any("%" in c.text for c in cells[1:])
            usd = any("$" in c.text for c in cells[1:])
            rows.append(rt.Row(rt.clean_label(cells[0].text), "", values, pct, usd))  # type: ignore[arg-type]
    if not rows:
        return None
    width = max(len(r.values) for r in rows)
    cols = list(range(-width, 0))
    return rt.FinTable(
        title=title,
        statement="",
        scale=0,
        columns=[None] * width,
        headers=[headers.get(c, "") for c in cols],
        rows=[
            rt.Row(
                r.label, r.section, {cols.index(k): v for k, v in r.values.items() if k in cols}, r.pct, r.usd
            )
            for r in rows
        ],
        unaudited=False,
    )


def _read_table(t: rt.FinTable, lead: str, tpl: Template, doc: Doc) -> tuple[list[Value], list[str]]:
    out: list[Value] = []
    left: list[str] = []
    heads_text = " ".join(t.headers)
    # a table whose title is the measure ("Comparable sales for the periods were as follows:") and whose
    # rows are parts of the company: the total row is the measure
    title_measure: Measure | None = None
    first = re.split(r"[:.]", lead.strip(), maxsplit=1)[0] if lead else ""
    if first and not VARIANT.search(first):
        ms = [m for m in _mentions(first, tpl) if m.start <= 12]
        title_measure = ms[0].measure if ms else None
    cols = list(enumerate(t.columns))
    if not any(p for _i, p in cols) and doc.default is not None:
        # no dated header ("12 Weeks | 12 Weeks"): the first column is the period the document reports,
        # when its heading is a length that fits it
        heads = [h.lower() for h in t.headers]
        value_cols = sorted({i for r in t.rows for i in r.values})
        if value_cols:
            h = heads[value_cols[0]] if value_cols[0] < len(heads) else ""
            quarter = bool(re.search(r"\b(?:1[2346]\s+weeks|three\s+months|quarter)\b", h))
            if quarter and doc.default.kind == "Q":
                cols = [(value_cols[0], doc.default)]
    for r in t.rows:
        base, scale, note = _label_scale(rt.clean_label(r.label))
        measure = tpl.match(base)
        if measure is None and TOTAL_ROW.match(base.strip()):
            # "Total" under a heading that is the measure ("Crude Oil Equivalent Volumes (MBoed)")
            sec, sec_scale, sec_note = (
                _label_scale(rt.clean_label(r.section)) if r.section else ("", None, "")
            )
            measure = tpl.match(sec) if sec else None
            if measure is not None:
                scale, note = sec_scale, sec_note
            elif title_measure is not None:
                measure = title_measure
        if measure is None:
            continue
        if ADJUSTED.search(f"{heads_text} {lead}") and not ADJUSTED.search(measure.label):
            left.append(
                f"{measure.label}: “{r.label}” is in a table of adjusted figures, not read as reported"
            )
            continue
        if measure.unit == "pct" and (r.usd or "$" in note):
            # an average ticket of $58.96 is a level; the measure is its growth
            left.append(f"{measure.label}: the table row “{r.label}” is in dollars, not a percentage")
            continue
        pct = r.pct or "%" in note or "percent" in note
        for i, p in cols:
            if p is None or i not in r.values:
                continue
            when = _column_when(p, measure)
            if when is None:
                continue
            v = _table_value(r.values[i], measure, scale, t.scale, pct)
            if v is None:
                left.append(f"{measure.label}: the table row “{r.label}” prints no unit or scale")
                break
            if not _sane(v, measure) and not _is_change(measure):
                continue
            kind, end = when
            name = f"{r.section}: {r.label}" if r.section and TOTAL_ROW.match(base.strip()) else r.label
            out.append(
                Value(
                    measure.key,
                    measure.label,
                    round(v, 6),
                    measure.unit,
                    kind,
                    end,
                    period_string(kind, end, doc.calendar),
                    f"{(lead or t.title)[:120]} | {name}: {r.values[i]:,.2f}".strip(" |"),
                    "table",
                    name,
                )
            )
    return out, left


_ABBR = re.compile(r"\(([A-Z][A-Z&]{1,6})\)")
WHOLE = re.compile(r"\b(?:consolidated|firmwide|firm-wide|company[- ]wide|total\s+company)\b", re.I)


def _names_part(text: str, parts: tuple[frozenset[str], ...], abbrs: set[str]) -> bool:
    words = set(re.findall(r"[a-z]+", text.lower()))
    if any(p and p <= words for p in parts):
        return True
    return any(re.search(rf"(?<![A-Za-z]){re.escape(a)}(?![A-Za-z])", text) for a in abbrs)


def read(html: str, tpl: Template, doc: Doc, upto: str = "") -> Read:
    """Every value of the template's measures the document states: its text sentence by sentence, then its
    tables. ``upto`` drops periods after it (a target for next year is not a result)."""
    res = Read()
    cands: list[Value] = []
    lead = ""
    stop = {"and", "the", "of", "other", "all", "total"}
    parts = tuple(
        frozenset(w for w in re.findall(r"[a-z]+", p.lower()) if w not in stop)
        for p in doc.parts
        if p.strip()
    )
    parts = tuple(p for p in parts if p and not p <= doc.company_words)
    abbrs: set[str] = set()
    scoped = False  # under a heading that names one of the company's segments
    for b in rt.blocks(html):
        if b.kind == "text":
            text = b.text.strip()
            heading = bool(text) and len(text) <= 90 and not re.search(r"\d", text) and "." not in text[:-1]
            if heading and parts:
                words = set(re.findall(r"[a-z]+", text.lower()))
                if any(p <= words for p in parts):
                    scoped = True
                    abbrs.update(_ABBR.findall(text))
                elif WHOLE.search(text) or (words & doc.company_words):
                    scoped = False
            for s in sentences(b.text):
                if parts and (scoped or _names_part(s, parts, abbrs)):
                    continue
                vals, left = read_sentence(s, tpl, doc)
                cands += vals
                res.left_out += left
            if text:
                lead = text.splitlines()[-1]
            continue
        if FORWARD.search(lead) or (parts and (scoped or _names_part(lead, parts, abbrs))):
            lead = ""
            continue
        try:
            t = rt.fin_table(b, lead, doc.calendar)
        except (ValueError, IndexError):
            t = None
        if t is None or not any(t.columns):
            t = _simple_table(b, lead) or t
        if t is not None:
            vals, left = _read_table(t, lead, tpl, doc)
            cands += vals
            res.left_out += left
        lead = ""
    return _settle(res, cands, upto)


def read_text(text: str, tpl: Template, doc: Doc, upto: str = "") -> Read:
    """The same for plain text (a filing's MD&A without its tables): sentences only."""
    res = Read()
    cands: list[Value] = []
    for s in sentences(text):
        vals, left = read_sentence(s, tpl, doc)
        cands += vals
        res.left_out += left
    return _settle(res, cands, upto)


def _settle(res: Read, cands: list[Value], upto: str) -> Read:
    """One value per measure and period; two different figures for the same one leave both out."""
    by: dict[tuple[str, str, str], list[Value]] = {}
    for v in cands:
        if upto and v.end > upto:
            continue
        by.setdefault((v.key, v.kind, v.end), []).append(v)
    for vals in by.values():
        first = vals[0]
        tol = max(abs(first.value) * 0.006, 1e-9)
        if any(abs(v.value - first.value) > tol for v in vals):
            shown = ", ".join(sorted({f"{v.value:,.4g}" for v in vals}))
            res.left_out.append(
                f"{first.label} for {first.period}: the document gives different figures ({shown}); none used"
            )
            continue
        # the most precise statement of the same figure ("$6.26 billion" in text, 6,264.1 in a table)
        res.values.append(max(vals, key=lambda v: len(f"{v.value:.6f}".rstrip("0"))))
    res.left_out = list(dict.fromkeys(res.left_out))
    return res
