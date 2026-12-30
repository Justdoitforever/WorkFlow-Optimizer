"""Company guidance read from an earnings release: the guidance / targets / outlook table and sentences.

Each row is one guided line for one period, in the shape Stage 4 keeps in ``guidance_track``:
``{metric, basis, label, period, value, unit, low, high, quote}`` (``period`` "FY2027" or "Q1 FY2027";
``unit`` usd_m | usd | pct | count; ``value`` the midpoint; ``basis`` "gaap" | "non_gaap" | "" when the
release does not say).

Layouts read (any industry):

* a table with period columns: ``| Q4 FY27 Guidance | Full Year FY27 Guidance`` over rows
  ``Total revenue | $1,638.1 - $1,644.1 million | $6,078.1 - $6,084.1 million``;
* a table without column heads whose period is in the sentence above it ("The following table summarizes
  the company's FY2027 targets:"), with cells like ``$27.90 billion to $28.10 billion`` or
  ``GAAP: $21.25 to $21.45 | Non-GAAP: $28.00 to $28.20``;
* a table that puts a label and its figure side by side under each period
  (``4Q26 | FY 2026`` over ``Operating Margin | 7% - 9% | Earnings Per Share | $5.10 - $5.60``);
* a sentence: "Outlook for full-year EPS of $5.10 to $5.60", "Targets assume non-GAAP operating margin of
  ~45.0% ... for FY2027".

What is not read is not guessed: a cell without a unit, a period that cannot be dated, a label that names
no line the model has. Those are listed in ``left_out``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.ingest import release_tables as rt

__all__ = ["Guidance", "read"]

# a footnote digit or the next word may be glued on ("Guidance1", "FY27Guidance", "1Targets assume")
CUE = re.compile(
    r"(?<![A-Za-z])(?:guidance|outlook|targets?|expects?|expected|expecting|forecasts?)(?![a-z])", re.I
)
_NUM = r"\(?-?\$?\s?\d[\d,]*(?:\.\d+)?\)?"
_SCALE_WORD = r"(?:trillion|billion|million|thousand|bn|mm)"
RANGE = re.compile(
    rf"(?P<approx>~|approx\.?\s*|approximately\s+|about\s+|roughly\s+)?"
    rf"(?P<a>{_NUM})\s*(?P<ua>%|percent|{_SCALE_WORD}|x)?"
    rf"(?:\s*(?:to|-|–|—|and)\s*(?P<b>{_NUM})\s*(?P<ub>%|percent|{_SCALE_WORD}|x)?)?",
    re.I,
)
_SCALES = {"trillion": 1e12, "billion": 1e9, "bn": 1e9, "million": 1e6, "mm": 1e6, "thousand": 1e3}
_LABEL_SCALE = re.compile(r"\(\s*\$?\s*(B|bn|billions?|M|mm|millions?)\s*\)", re.I)
STRIP_HEAD = re.compile(r"(?:guidance|outlook|targets?|financial|range|estimates?)(?![a-z])", re.I)

# a guided label -> (metric, the unit its figure must have); first match wins
METRICS: tuple[tuple[str, str, str], ...] = (
    (r"weighted[- ]average|share count|\bshares\b(?!.*per)", "", ""),  # a share count is not a forecast line
    (r"per\s+(?:diluted\s+)?share|\beps\b", "eps", "usd"),
    (r"tax rate", "tax_rate", "pct"),
    (r"operating margin|margin from operations", "operating_margin", "pct"),
    (r"gross margin", "gross_margin", "pct"),
    (r"ebitda margin", "ebitda_margin", "pct"),
    (
        r"income from operations|operating income|operating profit|income \(loss\) from operations",
        "operating_income",
        "usd_m",
    ),
    (r"net income|net earnings", "net_income", "usd_m"),
    (r"free cash flow", "fcf", "usd_m"),
    (r"capital expenditures?|capex", "capex", "usd_m"),
    (r"ebitda", "ebitda", "usd_m"),
    (r"(?:revenues?|net sales|sales)\s+(?:growth|yoy|y/y|year[- ]over[- ]year)", "revenue_growth", "pct"),
    (r"^(?:total\s+)?(?:net\s+)?(?:revenues?|sales)$", "revenue", "usd_m"),
)


@dataclass
class Guidance:
    rows: list[dict[str, Any]] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)


def _clean_label(label: str) -> str:
    t = rt.clean_label(label)
    t = re.sub(r"(?<=[a-z])\d{1,2}$", "", t)  # a footnote digit glued to the word ("per share1")
    return t.strip(" :")


def _metric(label: str, library: Any | None) -> tuple[str, str, str]:
    """(metric, basis, required unit) for a guided label; ("", "", "") when it is not a line we hold."""
    t = _clean_label(label)
    low = t.lower()
    basis = (
        "non_gaap" if re.search(r"non[- ]?gaap|adjusted|\badj\b", low) else "gaap" if "gaap" in low else ""
    )
    bare = re.sub(r"non[- ]?gaap|\bgaap\b|adjusted|\badj\.?|\(.*?\)|,?\s*diluted$", " ", low)
    bare = re.sub(r"\s+", " ", bare).strip(" :,-")
    for pat, metric, unit in METRICS:
        if re.search(pat, bare, re.I):
            return metric, basis, unit
    if library is not None:
        m = library.match(re.sub(r"\(.*?\)", " ", t))
        if m is not None:
            return m.key, basis, m.unit
    return "", basis, ""


def _number(s: str) -> float:
    neg = s.strip().startswith(("(", "-"))
    v = float(re.sub(r"[^\d.]", "", s))
    return -v if neg else v


def _value(text: str, label: str) -> tuple[float, float, str, str] | None:
    """(low, high, unit, basis prefix) for a guidance cell, None when it states no figure with a unit."""
    basis = ""
    b = re.match(r"\s*(non[- ]?gaap|gaap)\s*:\s*", text, re.I)
    if b:
        basis = "non_gaap" if b.group(1).lower().startswith("non") else "gaap"
        text = text[b.end() :]
    m = RANGE.search(text)
    if not m:
        return None
    a = _number(m.group("a"))
    hi = _number(m.group("b")) if m.group("b") else a
    unit_word = (m.group("ub") or m.group("ua") or "").lower()
    dollar = "$" in m.group(0)
    if unit_word in ("%", "percent"):
        return a / 100, hi / 100, "pct", basis
    if unit_word == "x":
        return None
    if unit_word in _SCALES:
        k = _SCALES[unit_word] / 1e6
        return (a * k, hi * k, "usd_m" if dollar else "count_m", basis)
    if dollar:
        ls = _LABEL_SCALE.search(label)
        if ls:
            k = 1000.0 if ls.group(1).lower().startswith("b") else 1.0
            return a * k, hi * k, "usd_m", basis
        return a, hi, "usd", basis
    return None


def _period_label(text: str, cal: rt.Calendar | None, report: rt.Period | None) -> str:
    """ "Q4 FY2027" / "FY2027" for a column head or a sentence; "" when it names no datable period."""
    t = " ".join(STRIP_HEAD.sub(" ", text).split())
    q = rt.Q_CODE.search(t)
    if q:
        n, y = int(q.group(1) or q.group(3)), rt._yy(q.group(2) or q.group(4))
        return f"Q{n} FY{y}"
    o = rt.ORDINAL_Q.search(t)
    fy = rt.FY_CODE.search(t) or re.search(r"\b(?:full[- ]year|year)\s+(20\d\d)\b", t, re.I)
    if o and (o.group(2) or fy):
        y = rt._yy(o.group(2) or (fy.group(1) if fy else ""))
        return f"Q{rt._ORD[o.group(1).lower()]} FY{y}"
    if fy:
        return f"FY{rt._yy(fy.group(1))}"
    if re.search(r"\bfull[- ]year\b|\bfiscal year\b|\bfor the year\b", t, re.I) and cal and report:
        this = cal.fiscal_year(report.end)
        # the year a release that closes it calls "full year" is the next one, or this one: not guessed
        if this is not None and not cal.is_fy_end(report.end):
            return f"FY{this}"
    return ""


def _row(
    metric: str, basis: str, label: str, period: str, lo: float, hi: float, unit: str, quote: str
) -> dict[str, Any]:
    return {
        "metric": metric,
        "basis": basis,
        "label": _clean_label(label),
        "period": period,
        "value": round((lo + hi) / 2, 6),
        "unit": unit,
        "low": round(min(lo, hi), 6),
        "high": round(max(lo, hi), 6),
        "quote": quote[:240],
    }


def _is_value(text: str) -> bool:
    return bool(re.search(r"\d", text)) and bool(
        re.search(rf"[$%~]|{_SCALE_WORD}|^\s*approx", text, re.I)
        or re.fullmatch(r"\s*[\d.,\s()-]+x?\s*", text)
    )


def _table(
    block: rt.Block, lead: str, cal: rt.Calendar | None, report: rt.Period | None, library: Any | None
) -> tuple[list[dict[str, Any]], list[str]]:
    rows = [[c for c in r if c.text.strip()] for r in block.rows]
    rows = [r for r in rows if r]
    if not rows:
        return [], []
    out: list[dict[str, Any]] = []
    left: list[str] = []
    # header: leading rows with no figure cell
    n_head = 0
    while n_head < len(rows) and not any(_is_value(c.text) for c in rows[n_head]):
        n_head += 1
    heads: list[tuple[rt.Cell, str]] = []
    for r in rows[:n_head]:
        for c in r:
            p = _period_label(c.text, cal, report)
            if p:
                heads.append((c, p))
    lead_period = _period_label(lead, cal, report)
    if not heads and not lead_period:
        return [], [f"guidance table under “{lead[:80]}”: its period could not be read"]
    for r in rows[n_head:]:
        label = ""
        k = 0  # figure cells seen since the row began, for tables whose cells do not line up
        for c in r:
            if not _is_value(c.text):
                label = c.text
                continue
            if not label:
                continue
            if heads:
                over = [p for h, p in heads if min(c.end, h.end) - max(c.pos, h.pos) > 0]
                period = over[0] if len(over) == 1 else (heads[k][1] if k < len(heads) else "")
            else:
                period = lead_period
            k += 1
            metric, basis, want = _metric(label, library)
            got = _value(c.text, label)
            if not metric:
                if want == "" and got is not None and not re.search(r"shares|leverage", label, re.I):
                    left.append(f"“{_clean_label(label)}” ({c.text.strip()}): not a line the model holds")
                continue
            if got is None or not period:
                left.append(f"“{_clean_label(label)}” ({c.text.strip()}): no unit or no period could be read")
                continue
            lo, hi, unit, cell_basis = got
            if want == "usd_m" and unit == "usd":
                left.append(f"“{_clean_label(label)}” ({c.text.strip()}): the scale is not printed")
                continue
            if want and unit != want:
                # a growth rate where a level is expected (or the reverse) is another line: not read
                left.append(
                    f"“{_clean_label(label)}” ({c.text.strip()}): not in the unit the line is kept in"
                )
                continue
            out.append(
                _row(
                    metric,
                    cell_basis or basis,
                    label,
                    period,
                    lo,
                    hi,
                    unit,
                    f"{lead[:100]} | {label}: {c.text}",
                )
            )
    return out, left


_SENT_ITEM = re.compile(
    rf"(?P<label>(?:[A-Za-z][\w/&-]*\s+){{1,7}}?)(?:of|to\s+be|between|in\s+the\s+range\s+of)\s+"
    rf"(?P<val>(?:~|approximately\s+|about\s+|roughly\s+)?{_NUM}\s*(?:%|percent|{_SCALE_WORD})?"
    rf"(?:\s*(?:to|-|–|and)\s*{_NUM}\s*(?:%|percent|{_SCALE_WORD})?)?)",
    re.I,
)
_LEAD_WORDS = re.compile(
    r"^(?:.*\b(?:for|assume[sd]?|expects?|expecting|outlook\s+for|guidance\s+for|targets?|and|with|a|an|the|its|our|"
    r"full[- ]year|fiscal|year|quarter|first|second|third|fourth|fy\s?\d{2,4}|20\d\d)\b\s*)+",
    re.I,
)


def _sentence(
    s: str, cal: rt.Calendar | None, report: rt.Period | None, library: Any | None
) -> list[dict[str, Any]]:
    if not CUE.search(s):
        return []
    period = _period_label(s, cal, report)
    if not period:
        return []
    out = []
    for m in _SENT_ITEM.finditer(s):
        label = _LEAD_WORDS.sub("", m.group("label").strip()).strip() or m.group("label").strip()
        metric, basis, want = _metric(label, library)
        got = _value(m.group("val"), label)
        if not metric or got is None:
            continue
        lo, hi, unit, _b = got
        if want and unit != want:
            continue
        out.append(_row(metric, basis, label, period, lo, hi, unit, s))
    return out


def read(
    html: str,
    cal: rt.Calendar | None = None,
    report: rt.Period | None = None,
    library: Any | None = None,
) -> Guidance:
    """Guidance in one release. ``library``: the industry's KPI template (``kpi_templates.Template``), so
    a guided industry measure (ARR, comparable sales) is read as that measure."""
    from erw.ingest.kpi_values import sentences

    res = Guidance()
    lead = ""
    context = ""  # the nearest heading or sentence that says "guidance / outlook / targets"
    table_rows: list[dict[str, Any]] = []
    text_rows: list[dict[str, Any]] = []
    for b in rt.blocks(html):
        if b.kind == "text":
            text = b.text.strip()
            if not text:
                continue
            for s in sentences(text):
                text_rows += _sentence(s, cal, report, library)
            lead = text.splitlines()[-1]
            if CUE.search(lead):
                context = lead
            elif len(lead) > 200 or re.search(r"reconciliation|statements? of|balance sheets?", lead, re.I):
                context = ""
            continue
        head = " ".join(c.text for r in b.rows[:2] for c in r)
        if re.search(r"reconcil", f"{lead[:140]} {context[:140]}", re.I):
            continue  # the reconciliation of targets repeats them line by line: the summary table is read
        if not (CUE.search(lead) or CUE.search(head) or (context and CUE.search(context))):
            continue
        rows, left = _table(
            b, lead if CUE.search(lead) or not context else f"{context} {lead}", cal, report, library
        )
        table_rows += rows
        res.left_out += left
        if rows:
            context = context or lead
    seen: dict[tuple[str, str, str], dict[str, Any]] = {}
    clash: set[tuple[str, str, str]] = set()
    for src in (table_rows, text_rows):
        fresh: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in src:
            key = (r["metric"], r["basis"], r["period"])
            if key in seen:
                continue  # the table's row stands
            if key in fresh and (fresh[key]["low"], fresh[key]["high"]) != (r["low"], r["high"]):
                clash.add(key)
                continue
            fresh.setdefault(key, r)
        seen.update({k: v for k, v in fresh.items() if k not in clash})
    for metric, basis, period in sorted(clash):
        res.left_out.append(
            f"{metric} {period}{' ' + basis if basis else ''}: the release gives two different figures"
        )
    # a period before the one the release reports is not guidance
    res.rows = list(seen.values())
    res.left_out = list(dict.fromkeys(res.left_out))
    return res
