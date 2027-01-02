"""Fiscal quarters: the current year from reported quarters plus guidance, and the next four quarters.

A broker never forecasts a year that is three quarters reported as if nothing were known: the current year
is *year-to-date actual + the remaining quarters*, taken from the company's guidance where it gave one, else
from the same quarters last year grown at the year-to-date rate. This module

* reads quarterly revenue from approved Stage 3 facts (``3M start..end`` periods from the 10-Qs, or
  ``Q3 FY2026`` labels from documents), maps each to its fiscal quarter with the company's own fiscal year
  ends, and derives Q4 as the year less Q1-Q3 when the 10-K gives only the year;
* builds ``schedules.current_year`` (proposed by the Stage 4 agent as reported facts): the current fiscal
  year, its reported quarters and the quarters of the prior year;
* estimates the current year per case (:func:`estimate`) from that block and the accepted guidance
  (``guidance_track``): base = guidance midpoint, upside / downside = the top / bottom of the range;
  without guidance, last year's quarter x (1 + year-to-date growth), +-2% for the cases;
* lays out the next four quarters (:func:`next_quarters`) from the model's annual revenue and the last full
  year's seasonality, with guidance beside each quarter.

Nothing here invents a figure: without reported quarters for the current year there is no block, and
without last year's quarters or guidance a remaining quarter has no estimate (the year is then left to the
annual drivers, and the reason is given).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, timedelta
from statistics import median
from typing import Any

QUARTER_LABEL = re.compile(r"^Q([1-4])\s*FY\s?(\d{4}|\d{2})$", re.I)
THREE_MONTHS = re.compile(r"^3M\s+(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")
AT_DATE = re.compile(r"^at\s+(\d{4}-\d{2}-\d{2})$")
FULL_YEAR = re.compile(r"^FY\s+(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")
CASE_SPREAD = {"base": 0.0, "upside": 0.02, "downside": -0.02}  # on the remaining quarters, no guidance
# how the quarters still to come are set when nothing guides them, by line (``block["rule"]``). None: last
# year's quarter x the year-to-date growth, else the latest quarter (company revenue)
RUN_RATE = "run_rate"  # the latest reported quarter
AVERAGE = "average"  # the average of the reported quarters
MEDIAN_GROWTH = "median_growth"  # last year's quarter x the median growth of the reported quarters
ONE_OFF_GAP = 0.15  # a quarter growing this much faster or slower than the median is named as a one-off
TOLERANCE_DAYS = 12  # 52/53-week years end on a weekday near the nominal date


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _d(s: str) -> date:
    return date.fromisoformat(s[:10])


def qlabel(q: int, fy: int) -> str:
    return f"Q{q} FY{fy}"


def qkey(label: str) -> tuple[int, int]:
    """Sort key for 'Q3 FY2026': (2026, 3)."""
    m = QUARTER_LABEL.match(label.strip())
    if not m:
        return (0, 0)
    y = int(m.group(2))
    return (y + 2000 if y < 100 else y, int(m.group(1)))


def fiscal_quarter(end: str, fy_ends: list[str]) -> tuple[int, int] | None:
    """(fiscal year, quarter) of a quarter ending on ``end``, from the company's fiscal year ends (ISO
    dates, a fiscal year named for the calendar year it ends in, as Stage 3 does). Years after the last known
    end repeat its month and day."""
    if not fy_ends:
        return None
    e = _d(end)
    last = _d(max(fy_ends))
    known = sorted({_d(x) for x in fy_ends})
    ends = [*known, *[_safe(last, last.year + k) for k in range(1, 4)]]
    for i, f in enumerate(ends):
        if e <= f + timedelta(days=TOLERANCE_DAYS):
            prev = ends[i - 1] if i > 0 else _safe(f, f.year - 1)
            q = round((e - prev).days / 91.3)
            if 1 <= q <= 4:
                return f.year, q
            return None
    return None


def _safe(d: date, year: int) -> date:
    try:
        return d.replace(year=year)
    except ValueError:  # 29 February
        return d.replace(year=year, day=28)


def _millions(fact: dict[str, Any]) -> float | None:
    from erw.engine.history import _millions as m

    return m(fact)


def line_facts(facts: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """Approved rows of one model line, one per period: the line's own rows, and where a period has none the
    sum of the company's lines tagged with the key (a bank's net interest income is its own line, its
    interest-bearing deposits may be two). A period where one of several tagged lines is missing between
    its other values is left out: a gap is not a zero (the rule of ``history._fill_from_tagged``)."""
    from erw.engine.statements import item_key
    from erw.ingest.model_tags import line_model_key

    own: dict[str, dict[str, Any]] = {}
    tagged: dict[str, dict[str, tuple[float, str]]] = {}
    for f in facts:
        if f.get("status", "approved") != "approved" or (v := _millions(f)) is None:
            continue
        raw, period = str(f.get("line_item") or ""), str(f.get("period") or "").strip()
        if item_key(raw) == item_key(key):
            own[period] = {**f, "line_item": key}
            continue
        mk = str(f.get("model_key") or "") or (
            line_model_key(raw, str(f.get("line_label") or "")) if raw.startswith("co.") else ""
        )
        if mk == key:
            tagged.setdefault(raw, {})[period] = (v, str(f.get("source") or ""))
    out = dict(own)
    dates = {line: sorted(p[-10:] for p in v) for line, v in tagged.items()}
    for period in {p for v in tagged.values() for p in v} - set(own):
        used = [line for line in tagged if period in tagged[line]]
        if any(line not in used and dates[line][0] < period[-10:] < dates[line][-1] for line in tagged):
            continue
        sources = [tagged[line][period][1] for line in used]
        out[period] = {
            "line_item": key,
            "period": period,
            "value": sum(tagged[line][period][0] for line in used),
            "scale": 1_000_000,
            "unit": "USD",
            "status": "approved",
            # several lines: the sum is no single concept, so the quarters are checked against the year
            "source": sources[0] if len(used) == 1 else "sum of " + ", ".join(sorted(used)),
        }
    return list(out.values())


def balances_at(facts: list[dict[str, Any]], key: str, fy_ends: list[str]) -> dict[str, float]:
    """Balances of one line at fiscal quarter ends: {"Q3 FY2026": value}."""
    out: dict[str, float] = {}
    for f in facts:
        m = AT_DATE.match(str(f.get("period") or "").strip())
        v = _millions(f)
        fq = fiscal_quarter(m.group(1), fy_ends) if m else None
        if fq and v is not None and str(f.get("line_item")) == key:
            out[qlabel(fq[1], fq[0])] = round(v, 4)
    return out


def quarterly(facts: list[dict[str, Any]], item: str, fy_ends: list[str]) -> dict[str, dict[str, Any]]:
    """Quarterly values of one Stage 3 line (approved facts only): {"Q3 FY2026": {value, source}}. Q4 is
    derived as the fiscal year less Q1-Q3 when the year is reported and Q4 is not."""
    from erw.engine.statements import item_key

    out: dict[str, dict[str, Any]] = {}
    years: dict[int, tuple[float, str]] = {}
    for f in facts:
        if f.get("status", "approved") != "approved" or item_key(str(f.get("line_item") or "")) != item:
            continue
        v = _millions(f)
        if v is None:
            continue
        period = str(f.get("period") or "").strip()
        src = str(f.get("source") or "")
        c = concept(src)
        if m := THREE_MONTHS.match(period):
            fq = fiscal_quarter(m.group(2), fy_ends)
            if fq:
                out.setdefault(qlabel(fq[1], fq[0]), {"value": round(v, 4), "source": src, "concept": c})
        elif m := QUARTER_LABEL.match(period):
            y = int(m.group(2))
            out.setdefault(
                qlabel(int(m.group(1)), y + 2000 if y < 100 else y), {"value": v, "source": src, "concept": c}
            )
        elif m := FULL_YEAR.match(period):
            years[_d(m.group(2)).year] = (v, src)
    for y, (total, src) in years.items():
        parts = [out.get(qlabel(q, y)) for q in (1, 2, 3)]
        same = all(p and _same_concept(p.get("concept", ""), concept(src)) for p in parts)
        if qlabel(4, y) not in out and all(parts) and same:
            out[qlabel(4, y)] = {
                "value": round(total - sum(p["value"] for p in parts if p), 4),
                "source": f"derived: FY{y} less Q1-Q3 ({src.split(';')[0]})",
                "derived": True,
            }
    for y, (total, src) in years.items():  # a tag changed during the year: see _q4_share
        q123 = [out.get(qlabel(q, y)) for q in (1, 2, 3)]
        if qlabel(4, y) in out or not all(q123):
            continue
        rest = total - sum(p["value"] for p in q123 if p)
        if _q4_share(out, years, y, rest / total if total else 0.0):
            out[qlabel(4, y)] = {
                "value": round(rest, 4),
                "source": f"derived: FY{y} less Q1-Q3 ({src.split(';')[0]}; the tag changed during the year, "
                "and the quarter's share of it matches the year next to it)",
                "derived": True,
            }
    return dict(sorted(out.items(), key=lambda kv: qkey(kv[0])))


SHARE_TIE = 0.05  # a fourth quarter's share of its year may differ this much (of itself) from a neighbour's


def _q4_share(
    out: dict[str, dict[str, Any]], years: dict[int, tuple[float, str]], y: int, share: float
) -> bool:
    """Whether FY``y`` less its first three quarters can be its fourth although they are filed under different
    XBRL concepts (a company that changed its revenue tag between two filings). Two measures of revenue
    differ by what one leaves out, and that whole year's difference would land in this one quarter; so it is
    accepted only when the quarter's share of the year is that of the year before or after."""
    for near in (y - 1, y + 1):
        q4 = out.get(qlabel(4, near))
        if q4 and near in years and years[near][0] > 0 and share > 0:
            want = q4["value"] / years[near][0]
            if abs(share / want - 1) <= SHARE_TIE if want > 0 else False:
                return True
    return False


CONCEPT = re.compile(r"\b(us-gaap|dei|[a-z]{2,6}):([A-Za-z0-9]+)")


def concept(source: str) -> str:
    """The XBRL concept a Stage 3 source names ('us-gaap:Revenues'), '' when it names none."""
    m = CONCEPT.search(source or "")
    return f"{m.group(1)}:{m.group(2)}" if m and m.group(1) != "https" else ""


def _same_concept(a: str, b: str) -> bool:
    """Same measure as far as the sources tell: equal concepts, or one side untagged (hand-entered)."""
    return not a or not b or a == b


def basis_check(facts: list[dict[str, Any]], item: str, fy_ends: list[str]) -> str:
    """'' when the quarters and the fiscal years of ``item`` are the same measure; else why they cannot be
    added together. Different XBRL concepts (a bank's quarters as revenue net of interest expense, its years
    as revenues) are the same measure only when four reported quarters add up to a reported year (1%)."""
    from erw.engine.statements import item_key

    q = quarterly(facts, item, fy_ends)
    q_concepts = {str(v["concept"]) for v in q.values() if not v.get("derived") and v.get("concept")}
    y_concepts: dict[int, tuple[str, float]] = {}
    for f in facts:
        if f.get("status", "approved") != "approved" or item_key(str(f.get("line_item") or "")) != item:
            continue
        m = FULL_YEAR.match(str(f.get("period") or "").strip())
        v = _millions(f)
        if m and v is not None:
            y_concepts[_d(m.group(2)).year] = (concept(str(f.get("source") or "")), v)
    a_concepts = {c for c, _ in y_concepts.values() if c}
    if not q_concepts or not a_concepts or q_concepts == a_concepts:
        return ""
    for y, (_c, total) in y_concepts.items():
        parts = [q.get(qlabel(i, y)) for i in range(1, 5)]
        if all(p and not p.get("derived") for p in parts) and total:
            if abs(sum(p["value"] for p in parts if p) / total - 1) <= 0.01:
                return ""
    return (
        f"the quarters are reported as {', '.join(sorted(q_concepts))} and the years as "
        f"{', '.join(sorted(a_concepts))}, and no full year of quarters shows they are the same measure"
    )


def current_year_block(
    facts: list[dict[str, Any]],
    base: dict[str, Any],
    fy_ends: list[str],
    guidance: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """``schedules.current_year``: the first forecast year's reported quarters (revenue) and last year's,
    or {"fy": ..., "quarters": {}, "reason": ...} when the current year has no reported quarter yet.

    A year with no reported quarter that the company has guided (accepted full-year revenue guidance in
    ``guidance``, e.g. the targets in the release that closed the year before) is set from that guidance:
    the block comes back with ``guided`` and ``apply`` on, and :func:`estimate` gives the guided year."""
    periods = list(base.get("periods") or [])
    if not periods:
        return {}
    fy = int(periods[0][2:6])
    if base.get("template") == "bank":
        return _bank_block(facts, base, fy_ends, fy)
    q = quarterly(facts, "revenue", fy_ends)
    this = {k: v for k, v in q.items() if qkey(k)[0] == fy and qkey(k)[1] < 4}
    prior = {k: v for k, v in q.items() if qkey(k)[0] == fy - 1}
    older = {k: v for k, v in q.items() if qkey(k)[0] < fy - 1}
    done = sorted(qkey(k)[1] for k in this)
    block: dict[str, Any] = {
        "fy": f"FY{fy}",
        "period": periods[0],
        "line": "revenue",
        "quarters": {k: v["value"] for k, v in this.items()},
        "prior": {k: v["value"] for k, v in prior.items()},
        "older": {k: v["value"] for k, v in older.items()},
        "sources": {k: v.get("source", "") for k, v in {**this, **prior}.items()},
        "apply": True,
    }
    mismatch = basis_check(facts, "revenue", fy_ends)
    if this and mismatch:
        block["reason"] = (
            f"FY{fy} year-to-date is not added to the annual figures: {mismatch}. The year is set by the "
            "annual drivers."
        )
        block["apply"] = False
    elif not this:
        g = _guidance(guidance or [], f"FY{fy}")
        if g is not None and g.get("mid") is not None:
            block["guided"] = True
            block["reason"] = (
                f"No quarter of FY{fy} is reported in Stage 3 yet: the year is set from the company's "
                f"FY{fy} revenue guidance {_rng(g)} ({g['source']})."
            )
        else:
            block["reason"] = (
                f"No quarter of FY{fy} is reported in Stage 3 yet: the year is set by the annual drivers."
            )
            block["apply"] = False
    elif done != list(range(1, len(done) + 1)):
        block["reason"] = (
            f"FY{fy} quarters reported out of sequence ({', '.join(sorted(this))}): year-to-date cannot be "
            "added up, so the year is set by the annual drivers."
        )
        block["apply"] = False
    from erw.engine import year_in_progress

    profit = year_in_progress.lines(facts, base, fy_ends, block)
    if profit:
        block["profit"] = profit  # the lines below revenue, for the general model
    return block


def _bank_block(
    facts: list[dict[str, Any]], base: dict[str, Any], fy_ends: list[str], fy: int
) -> dict[str, Any]:
    """The block for the bank template (``erw.engine.bank_year``): its revenue is net interest income plus
    fees, each with its own quarters (``parts``), and ``bank`` holds the other lines and the balances."""
    from erw.engine import bank_year

    got = bank_year.current_year(facts, base, fy_ends)
    parts = got.pop("parts")
    revenue = quarterly(facts, "revenue", fy_ends)
    block: dict[str, Any] = {"fy": f"FY{fy}", "period": f"FY{fy}E", "line": "revenue", "bank": got}
    if parts:
        block |= {
            "parts": parts,
            "quarters": bank_year.revenue_quarters(parts, "quarters"),
            "prior": bank_year.revenue_quarters(parts, "prior"),
            "older": bank_year.revenue_quarters(parts, "older"),
            "sources": {
                k: f"net interest income + noninterest income; {v}"
                for k, v in next(iter(parts.values()))["sources"].items()
            },
            "apply": True,
        }
        return block
    # half of a bank's revenue is not a year: say which line is missing, keep the quarters for the check
    this = {k: v for k, v in revenue.items() if qkey(k)[0] == fy and qkey(k)[1] < 4}
    prior = {k: v for k, v in revenue.items() if qkey(k)[0] == fy - 1}
    lines = [m for m in got["missing"] if m.startswith(("Net interest income", "Noninterest income"))]
    return block | {
        "quarters": {k: v["value"] for k, v in this.items()},
        "prior": {k: v["value"] for k, v in prior.items()},
        "older": {k: v["value"] for k, v in revenue.items() if qkey(k)[0] < fy - 1},
        "sources": {k: v.get("source", "") for k, v in {**this, **prior}.items()},
        "apply": False,
        "reason": (
            f"FY{fy} year-to-date is not used: a bank's year is set from net interest income and noninterest "
            f"income by quarter, and these cannot be read: {'; '.join(lines)}. The year is set by the annual "
            "drivers."
            if this
            else f"No quarter of FY{fy} is reported in Stage 3 yet: the year is set by the annual drivers."
        ),
    }


YEAR_GAP = 0.15  # rest-of-year quarters this far from the reported ones get a warning


RETIRED = "current_year_retired"


def rolled_periods(facts: list[dict[str, Any]], periods: list[str]) -> list[str]:
    """``periods`` (forecast year labels) moved on when Stage 3 already holds a reported year at or past
    the first of them: the same number of years starting after the latest reported fiscal year. Unchanged
    when the first forecast year is not reported (or the labels cannot be read)."""
    from erw.engine.statements import item_key

    ends = [
        _d(m.group(2)).year
        for f in facts
        if f.get("status", "approved") == "approved"
        and item_key(str(f.get("line_item") or "")) == "revenue"
        and (m := FULL_YEAR.match(str(f.get("period") or "").strip()))
    ]
    try:
        first = int(str(periods[0])[2:6])
    except (IndexError, ValueError):
        return periods
    if not ends or max(ends) < first:
        return periods
    return [f"FY{max(ends) + i}E" for i in range(1, len(periods) + 1)]


def block_year(block: dict[str, Any] | None) -> str:
    """The fiscal year a ``schedules.current_year`` block is for ("FY2026"), "" when it names none."""
    b = block or {}
    return str(b.get("period") or b.get("fy") or "")[:6]


def same_year(block: dict[str, Any] | None, base: dict[str, Any] | None) -> bool:
    """Whether ``block`` is for the first forecast year of ``base``. A block that names no year, or a base
    with no forecast years, cannot be told apart and counts as the same."""
    periods = list((base or {}).get("periods") or [])
    year = block_year(block)
    return not block or not periods or not year or year == str(periods[0])[:6]


def retire_stale(payload: dict[str, Any]) -> dict[str, Any]:
    """``payload`` with a ``schedules.current_year`` block for another year than the first forecast year
    taken out, and ``schedules.current_year_retired`` saying so.

    The block holds one fiscal year's reported quarters (or guidance) and sets that year's revenue. When
    the base year moves on (the 10-K or the earnings release closed the year, an earnings update rolled
    the model forward) the block describes a year that is now history. Applied to the new first forecast
    year it would set that year to last year's estimate, so it is never applied: the year is left to the
    annual drivers until the Stage 4 agents propose the new year's block, and the page says why."""
    schedules = payload.get("schedules") or {}
    base = schedules.get("base") or {}
    block = schedules.get("current_year") or {}
    periods = list(base.get("periods") or [])
    first = str(periods[0]) if periods else ""
    note = schedules.get(RETIRED) or {}
    if same_year(block, base):
        # the note goes once a block for the year is in place, or the forecast years moved again
        if note and (block or note.get("first") != first):
            return {**payload, "schedules": {k: v for k, v in schedules.items() if k != RETIRED}}
        return payload
    was = block_year(block)
    what = "reported quarters" if block.get("quarters") or block.get("bank") else "guidance"
    sched = {k: v for k, v in schedules.items() if k not in ("current_year", "quarters")}
    sched[RETIRED] = {
        "fy": was,
        "first": first,
        "reason": (
            f"The year-in-progress figures held here were {was}'s ({what}), and the first forecast year "
            f"is now {first}. They are not applied to {first}: its revenue comes from the annual drivers "
            f"until the Stage 4 agents propose {first[:6]}'s own quarters or guidance. Run the Stage 4 "
            "agents again to get them."
        ),
    }
    return {**payload, "schedules": sched}


def year_check(block: dict[str, Any], annual: dict[str, float]) -> str:
    """A warning when the current year's reported quarters are not added to the forecast (another revenue
    measure, out of sequence, switched off) and the annual forecast implies quarters far from them: the
    rest of the year per quarter against the reported average. "" when there is nothing to warn about.
    A check for the analyst, not a figure: the quarters may be a different measure, and the text says so.
    (Dress rehearsal 2, JPM: FY2026E 197.4bn implied about 40bn for Q4 against about 52bn a quarter.)"""
    qs = {k: float(v) for k, v in (block.get("quarters") or {}).items() if isinstance(v, (int, float))}
    period = str(block.get("period") or "")
    total = annual.get(period)
    if not qs or block.get("apply") or total is None:
        return ""
    left = 4 - len(qs)
    ytd = sum(qs.values())
    avg = ytd / len(qs)
    if left <= 0 or avg <= 0:
        return ""
    implied = (total - ytd) / left
    gap = implied / avg - 1
    if abs(gap) < YEAR_GAP:
        return ""
    # the cause from the reason ("... annual figures: <cause>. The year is set by ..."), not its preamble
    reason = str(block.get("reason") or "")
    why = re.split(r"\. The year|, so the year", reason.split(": ", 1)[-1])[0].strip().rstrip(".")
    return (
        f"{period} revenue of {total:,.0f} less the {len(qs)} reported quarter(s) of {block.get('fy')} "
        f"({ytd:,.0f}) leaves {implied:,.0f} a quarter for the rest of the year, against {avg:,.0f} a "
        f"quarter so far ({gap:+.0%})."
        + (f" The quarters are not added to the year ({why}), so this is a rough check." if why else "")
        + f" Check the {period} drivers."
    )


def _guidance(guidance: list[dict[str, Any]], period: str, metric: str = "revenue") -> dict[str, Any] | None:
    """The accepted guidance row for (metric, period), latest report first; None when there is none."""
    rows = [
        g
        for g in guidance or []
        if str(g.get("metric") or "") == metric
        and str(g.get("period") or "").replace(" ", "") == period.replace(" ", "")
        and (
            _f(g.get("value")) is not None or (_f(g.get("low")) is not None and _f(g.get("high")) is not None)
        )
        and str(g.get("unit") or "usd_m") in ("usd_m", "")
    ]
    if not rows:
        return None
    g = sorted(rows, key=lambda r: str(r.get("report_date") or ""), reverse=True)[0]
    lo, hi = _f(g.get("low")), _f(g.get("high"))
    mid = _f(g.get("value"))
    if mid is None and lo is not None and hi is not None:
        mid = (lo + hi) / 2
    who = g.get("cited_by") or g.get("doc_title") or "accepted guidance"
    return {
        "mid": mid,
        "low": lo if lo is not None else mid,
        "high": hi if hi is not None else mid,
        "source": who,
    }


def estimate(
    block: dict[str, Any], guidance: list[dict[str, Any]] | None, case: str = "base"
) -> dict[str, Any] | None:
    """The current year for one case: {total, ytd, remaining {quarter: value}, methods {quarter: text},
    method}. None when the block is off; ``total`` None with a ``reason`` when a remaining quarter has no
    basis (no guidance and last year's quarter not reported): nothing is guessed."""
    if not block or not block.get("apply"):
        return None
    if not block.get("quarters"):
        return _guided_year(block, guidance, case) if block.get("guided") else None
    fy = int(str(block["fy"])[2:6])
    if block.get("parts"):
        return _from_parts(block, guidance, case)
    reported = {k: float(v) for k, v in block["quarters"].items()}
    prior = {k: float(v) for k, v in (block.get("prior") or {}).items()}
    ytd = sum(reported.values())
    done = max(qkey(k)[1] for k in reported)
    metric = str(block.get("line") or "revenue")
    rule = _rule(block, reported, prior)
    remaining = [qlabel(q, fy) for q in range(done + 1, 5)]
    pick = {"base": "mid", "upside": "high", "downside": "low"}.get(case, "mid")
    out_rem: dict[str, float] = {}
    methods: dict[str, str] = {}
    # full-year guidance takes precedence: the remainder is the guided year less year-to-date
    fy_g = _guidance(guidance or [], f"FY{fy}", metric)
    if fy_g and fy_g.get(pick) is not None and remaining:
        rest = float(fy_g[pick]) - ytd
        q_g = [_guidance(guidance or [], q, metric) for q in remaining]
        if len(remaining) == 1:
            out_rem[remaining[0]] = rest
        else:
            weights = [prior.get(qlabel(qkey(q)[1], fy - 1)) for q in remaining]
            if any(w is None for w in weights):
                weights = [1.0] * len(remaining)
            tot_w = sum(w for w in weights if w)
            for q, w in zip(remaining, weights, strict=True):
                out_rem[q] = rest * float(w or 0) / tot_w
        for q, g in zip(remaining, q_g, strict=True):
            methods[q] = f"FY{fy} guidance {_rng(fy_g)} ({fy_g['source']}) less year-to-date" + (
                f"; quarter guided {_rng(g)}" if g else ""
            )
        how = f"FY{fy} guidance {_rng(fy_g)} ({fy_g['source']})"
    else:
        ytd_prior = [prior.get(qlabel(qkey(k)[1], fy - 1)) for k in reported]
        prior_sum = sum(v for v in ytd_prior if v is not None)
        g_ytd = (ytd / prior_sum - 1) if all(v is not None for v in ytd_prior) and prior_sum else None
        for q in remaining:
            g = _guidance(guidance or [], q, metric)
            if g and g.get(pick) is not None:
                out_rem[q] = float(g[pick])
                methods[q] = f"Guidance {_rng(g)} ({g['source']})" + (
                    "" if case == "base" else f", {'top' if case == 'upside' else 'bottom'} of the range"
                )
                continue
            last = prior.get(qlabel(qkey(q)[1], fy - 1))
            k = 1 + CASE_SPREAD.get(case, 0.0)
            spread = f" {'+' if k > 1 else '-'}2% ({case})" if k != 1 else ""
            if rule is not None:
                value, how_q = rule(q)
                out_rem[q] = value * k
                methods[q] = how_q + spread
                continue
            if last is not None and g_ytd is not None:
                out_rem[q] = last * (1 + g_ytd) * k
                methods[q] = (
                    f"{qlabel(qkey(q)[1], fy - 1)} {last:,.0f} x (1 + year-to-date growth {g_ytd:+.1%})"
                    + spread
                )
                continue
            # no guidance and no matching quarter last year: hold the latest reported quarter (run-rate)
            latest = max(reported, key=qkey)
            out_rem[q] = reported[latest] * k
            missing = qlabel(qkey(q)[1], fy - 1) if last is None else "last year's matching quarters"
            methods[q] = (
                f"held at {latest} {reported[latest]:,.0f} (run-rate: no accepted guidance for {q} and "
                f"{missing} not reported in Stage 3)" + spread
            )
        how = "; ".join(f"{q}: {m}" for q, m in methods.items())
    total = ytd + sum(out_rem.values())
    span = f"Q1-Q{done}" if done > 1 else "Q1"
    return {
        "fy": block["fy"],
        "period": block.get("period"),
        "ytd": round(ytd, 4),
        "done": done,
        "reported": reported,
        "remaining": {q: round(v, 4) for q, v in out_rem.items()},
        "methods": methods,
        "total": round(total, 4),
        **({"underlying": u} if (u := underlying_growth(block)) is not None else {}),
        **({"one_offs": o} if (o := one_offs(block)) else {}),
        "method": (
            f"{block['fy']}E = {span} reported {ytd:,.0f}"
            + (f" + {', '.join(remaining)} {sum(out_rem.values()):,.0f} ({how})" if remaining else "")
        ),
    }


def _growths(reported: dict[str, float], prior: dict[str, float]) -> dict[str, float]:
    """Growth of each reported quarter on the same quarter a year earlier, where both are positive."""
    out = {}
    for q, v in reported.items():
        fy, n = qkey(q)
        last = prior.get(qlabel(n, fy - 1))
        if last is not None and last > 0 and v > 0:
            out[q] = v / last - 1
    return out


def underlying_growth(block: dict[str, Any]) -> float | None:
    """The median growth of the reported quarters, for a line set by :data:`MEDIAN_GROWTH`; else None."""
    if block.get("rule") != MEDIAN_GROWTH:
        return None
    g = _growths(block.get("quarters") or {}, block.get("prior") or {})
    return round(median(g.values()), 6) if g and len(g) == len(block.get("quarters") or {}) else None


def one_offs(block: dict[str, Any]) -> list[dict[str, Any]]:
    """Reported quarters of a :data:`MEDIAN_GROWTH` line that stand apart from the others: growth more than
    :data:`ONE_OFF_GAP` from the median of three or two others, with the amount above or below it. The app
    cannot say what it was; the amount is in the year, and later years grow from it."""
    mid = underlying_growth(block)
    reported, prior = block.get("quarters") or {}, block.get("prior") or {}
    if mid is None or len(reported) < 3:
        return []
    out = []
    for q, g in _growths(reported, prior).items():
        if abs(g - mid) > ONE_OFF_GAP:
            last = float(prior[qlabel(qkey(q)[1], qkey(q)[0] - 1)])
            out.append(
                {
                    "quarter": q,
                    "value": reported[q],
                    "growth": round(g, 6),
                    "median": mid,
                    "excess": round(float(reported[q]) - last * (1 + mid), 4),
                }
            )
    return out


def _rule(
    block: dict[str, Any], reported: dict[str, float], prior: dict[str, float]
) -> Callable[[str], tuple[float, str]] | None:
    """How a remaining quarter without guidance is set, for a line with its own rule."""
    name = block.get("rule")
    if not name:
        return None
    latest = max(reported, key=qkey)
    if name == RUN_RATE:
        return lambda q: (reported[latest], f"held at {latest} {reported[latest]:,.0f} (run-rate)")
    avg = sum(reported.values()) / len(reported)
    if name == AVERAGE:
        return lambda q: (avg, f"the average of the quarters reported so far, {avg:,.0f}")
    mid = underlying_growth(block)

    def grown(q: str) -> tuple[float, str]:
        fy, n = qkey(q)
        last = prior.get(qlabel(n, fy - 1))
        if last is None or last <= 0 or mid is None:
            return avg, (
                f"the average of the quarters reported so far, {avg:,.0f} (last year's quarters are not all "
                "reported in Stage 3)"
            )
        return last * (1 + mid), (
            f"{qlabel(n, fy - 1)} {last:,.0f} grown {mid:+.1%}, the median of the reported quarters"
        )

    return grown


def _from_parts(
    block: dict[str, Any], guidance: list[dict[str, Any]] | None, case: str
) -> dict[str, Any] | None:
    """The year as the sum of its parts' estimates (a bank: net interest income + fees). Accepted full-year
    guidance for the total wins: the parts' remaining quarters are scaled to it."""
    parts = {k: estimate({**b, "apply": True}, guidance, case) for k, b in block["parts"].items()}
    if any(e is None for e in parts.values()):
        return None
    got: dict[str, dict[str, Any]] = {k: e for k, e in parts.items() if e is not None}
    fy = int(str(block["fy"])[2:6])
    g = _guidance(guidance or [], f"FY{fy}")
    pick = {"base": "mid", "upside": "high", "downside": "low"}.get(case, "mid")
    ytd = sum(e["ytd"] for e in got.values())
    rest = sum(sum(e["remaining"].values()) for e in got.values())
    note = ""
    if g is not None and g.get(pick) is not None and rest > 0:
        k = (float(g[pick]) - ytd) / rest
        note = f"scaled to FY{fy} guidance {_rng(g)} ({g['source']})"
        for e in got.values():
            e["remaining"] = {q: round(v * k, 4) for q, v in e["remaining"].items()}
            e["total"] = round(e["ytd"] + sum(e["remaining"].values()), 4)
            e["method"] = f"{e['method']}, {note}"
    first = next(iter(got.values()))
    labels = {k: str(b.get("label") or k) for k, b in block["parts"].items()}
    remaining = {q: round(sum(e["remaining"][q] for e in got.values()), 4) for q in first["remaining"]}
    how = "; ".join(
        f"{labels[k]} {sum(e['remaining'].values()):,.0f}: " + ", ".join(dict.fromkeys(e["methods"].values()))
        for k, e in got.items()
    )
    done = first["done"]
    span = f"Q1-Q{done}" if done > 1 else "Q1"
    return {
        "fy": block["fy"],
        "period": block.get("period"),
        "ytd": round(ytd, 4),
        "done": done,
        "reported": {k: float(v) for k, v in block["quarters"].items()},
        "remaining": remaining,
        "methods": {
            q: "; ".join(f"{labels[k]}: {e['methods'][q]}" for k, e in got.items()) for q in remaining
        },
        "total": round(sum(e["total"] for e in got.values()), 4),
        "parts": got,
        "method": (
            f"{block['fy']}E = {span} reported {ytd:,.0f} + {', '.join(remaining)} "
            f"{sum(remaining.values()):,.0f} ({how}{'; ' + note if note else ''})"
        ),
    }


def _guided_year(
    block: dict[str, Any], guidance: list[dict[str, Any]] | None, case: str
) -> dict[str, Any] | None:
    """A year with no reported quarter, from the company's full-year revenue guidance: base = the midpoint,
    upside / downside = the top / bottom of the range, the quarters split like last year's. None when the
    guidance is no longer among the accepted rows: nothing is guessed in its place."""
    fy = int(str(block["fy"])[2:6])
    g = _guidance(guidance or [], f"FY{fy}")
    pick = {"base": "mid", "upside": "high", "downside": "low"}.get(case, "mid")
    if g is None or g.get(pick) is None:
        return None
    total = float(g[pick])
    prior = {k: float(v) for k, v in (block.get("prior") or {}).items()}
    labels = [qlabel(q, fy) for q in range(1, 5)]
    weights = [prior.get(qlabel(q, fy - 1)) for q in range(1, 5)]
    remaining: dict[str, float] = {}
    tot_w = sum(float(w or 0.0) for w in weights)
    if all(w is not None for w in weights) and tot_w:
        remaining = {
            q: round(total * float(w or 0.0) / tot_w, 4) for q, w in zip(labels, weights, strict=True)
        }
    where = {"base": "the midpoint", "upside": "the top of the range", "downside": "the bottom of the range"}
    how = f"company guidance {_rng(g)} ({g['source']}), {where.get(case, 'the midpoint')}"
    return {
        "fy": block["fy"],
        "period": block.get("period"),
        "ytd": 0.0,
        "done": 0,
        "reported": {},
        "remaining": remaining,
        "methods": {q: f"FY{fy} {how}, split like FY{fy - 1}'s quarters" for q in remaining},
        "total": round(total, 4),
        "method": f"{block['fy']}E = {how}; no quarter of the year is reported yet",
    }


def _rng(g: dict[str, Any] | None) -> str:
    if not g:
        return ""
    lo, hi = g.get("low"), g.get("high")
    if lo is not None and hi is not None and abs(float(hi) - float(lo)) > 1e-9:
        return f"{float(lo):,.0f}-{float(hi):,.0f}"
    return f"{float(g['mid']):,.0f}"


def seasonality(block: dict[str, Any]) -> tuple[dict[int, float], str]:
    """Share of the year by fiscal quarter from the last complete year (prior, else older), else even."""
    for src in ("prior", "older"):
        q = block.get(src) or {}
        years = sorted({qkey(k)[0] for k in q}, reverse=True)
        for y in years:
            vals = [q.get(qlabel(i, y)) for i in range(1, 5)]
            if all(v is not None for v in vals) and sum(vals):  # type: ignore[arg-type]
                tot = sum(vals)  # type: ignore[arg-type]
                return {i: float(vals[i - 1]) / tot for i in range(1, 5)}, f"FY{y} quarterly mix"  # type: ignore[arg-type]
    return {i: 0.25 for i in range(1, 5)}, "even split (no full year of quarters reported)"


def next_quarters(
    block: dict[str, Any],
    annual: dict[str, float],
    guidance: list[dict[str, Any]] | None = None,
    n: int = 4,
) -> dict[str, Any]:
    """The next ``n`` fiscal quarters after the last reported one: our revenue (the model's annual revenue
    split by seasonality; the current year's remaining quarters take what is left after year-to-date) with
    the accepted guidance beside it. ``annual``: {"FY2026E": revenue}."""
    if not block or not block.get("fy"):
        return {}
    fy = int(str(block["fy"])[2:6])
    reported = {k: float(v) for k, v in (block.get("quarters") or {}).items()}
    done = max((qkey(k)[1] for k in reported), default=0)
    shares, how = seasonality(block)
    by_fy = {int(str(p)[2:6]): v for p, v in annual.items() if re.match(r"^FY\d{4}", str(p))}
    rows = []
    y, q = fy, done
    for _ in range(n):
        q += 1
        if q > 4:
            y, q = y + 1, 1
        total = by_fy.get(y)
        if total is None:
            break
        if y == fy and done:
            rest = [i for i in range(done + 1, 5)]
            left = total - sum(reported.values())
            w = sum(shares[i] for i in rest)
            value = left * shares[q] / w if w else None
            method = (
                f"{block['fy']}E {total:,.0f} less year-to-date {sum(reported.values()):,.0f}, split by {how}"
            )
        else:
            value = total * shares[q]
            method = f"FY{y}E {total:,.0f} x {shares[q]:.1%} ({how})"
        label = qlabel(q, y)
        g = _guidance(guidance or [], label)
        rows.append(
            {
                "quarter": label,
                "revenue": None if value is None else round(value, 2),
                "method": method,
                "guidance": g,
            }
        )
    return {"rows": rows, "seasonality": how, "last_reported": qlabel(done, fy) if done else None}
