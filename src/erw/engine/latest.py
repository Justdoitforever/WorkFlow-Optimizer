"""The latest reported twelve months: where a ratio default starts.

A broker does not hold a cost ratio at last fiscal year's level when three quarters of the current year are
already reported at a different one (SaaS rehearsal, ADBE: G&A held at FY2025's 6.6% of revenue against 7.4%
reported since). For every forecast template the rule is the same:

* a ratio of two flows (a margin, a cost % of revenue, a tax rate, a payout) starts from the **latest twelve
  months**: the last fiscal year + the current year's reported quarters - the same quarters a year earlier,
  line by line, from approved Stage 3 facts;
* a ratio that uses a balance (days, deferred revenue % revenue, deposits mix) or an opening balance
  (depreciation rate, yields on average balances) stays at the **last fiscal year end**: quarter-end
  balances are seasonal, and an average over nine months is not a year's average;
* growth rates are not read here: the current year's growth comes from the reported quarters
  (``erw.engine.quarters``), and later years glide from it (``erw.engine.calibration``).

Nothing is estimated: a line without all the quarters (this year's and last year's) has no latest twelve
months, and its drivers keep the last fiscal year, which the method text says.

The trick that keeps this general: the twelve months are written as one more "fiscal year" of facts, so each
template's own history function (``history.base_rates``, ``saas_model.saas_rates``,
``bank_model.bank_rates``) computes the ratios exactly as it does for a reported year.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from erw.engine.history import FY_RE, _millions, fy_label
from erw.engine.quarters import THREE_MONTHS
from erw.engine.statements import YTD_DATED

LATEST = "latest"  # key of the block added to a ``base_rates`` entry


def _d(s: str) -> date:
    return date.fromisoformat(s)


def ttm_facts(
    facts: list[dict[str, Any]], fy_ends: list[str]
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """(facts with the last fiscal year replaced by the latest twelve months, what that period is), or None
    when no quarter after the last fiscal year is reported, the quarters are not consecutive from its end,
    or last year's matching quarters are missing for revenue.

    Only dollar flows are rolled forward (share counts and per-share figures do not add up over quarters).
    Balances need nothing: the quarter-end balance sheet is already among the facts."""
    from erw.engine.statements import item_key

    if not fy_ends:
        return None
    base_end = fy_ends[-1]
    approved = [f for f in facts if f.get("status", "approved") == "approved"]
    rev_q: dict[str, str] = {}  # quarter end -> start
    for f in approved:
        if item_key(str(f.get("line_item") or "")) != "revenue":
            continue
        if m := THREE_MONTHS.match(str(f.get("period") or "").strip()):
            rev_q[m.group(2)] = m.group(1)
    this = sorted(e for e in rev_q if e > base_end)
    if not this or len(this) > 3:
        return None
    # consecutive from the fiscal year end: Q1 starts the day after it, each quarter the day after the last
    prev_end = base_end
    for e in this:
        if abs((_d(rev_q[e]) - _d(prev_end)).days - 1) > 12:
            return None
        prev_end = e
    k = len(this)
    year_before = [e for e in sorted(rev_q) if e <= base_end and (_d(base_end) - _d(e)).days > 80]
    # the same k quarters one year earlier: those ending about a year before each of this year's
    prior: list[str] = []
    for e in this:
        match = [p for p in year_before if abs((_d(e) - _d(p)).days - 365) <= 12]
        if not match:
            return None
        prior.append(match[0])
    end = this[-1]
    start = (_d(prior[-1]) + timedelta(days=1)).isoformat()
    by_item: dict[str, dict[str, Any]] = {}
    for f in approved:
        if str(f.get("unit") or "USD") != "USD":
            continue
        period = str(f.get("period") or "").strip()
        v = _millions(f)
        if v is None:
            continue
        row = by_item.setdefault(str(f.get("line_item") or ""), {"fy": None, "this": {}, "prior": {}})
        if (m := FY_RE.match(period)) and m.group(2) == base_end:
            row["fy"] = (v, f)
        elif m := THREE_MONTHS.match(period):
            if m.group(2) in this:
                row["this"][m.group(2)] = v
            elif m.group(2) in prior:
                row["prior"][m.group(2)] = v
        elif (m := YTD_DATED.match(period)) and int(m.group(1)) == 3 * k:
            # 10-Q cash flows are year to date: the six or nine months stand for the quarters
            if m.group(3) == this[-1]:
                row["ytd_this"] = v
            elif m.group(3) == prior[-1]:
                row["ytd_prior"] = v
    out = [
        f
        for f in approved
        if not ((m := FY_RE.match(str(f.get("period") or "").strip())) and m.group(2) == base_end)
    ]
    rolled = 0
    for item, row in by_item.items():
        if row["fy"] is None:
            continue
        total, src = row["fy"]
        # each side from its quarters when all are there, else from the year-to-date figure (a 10-Q gives
        # this year's nine months, and last year's quarters come from last year's 10-Qs)
        now = sum(row["this"].values()) if len(row["this"]) == k else row.get("ytd_this")
        then = sum(row["prior"].values()) if len(row["prior"]) == k else row.get("ytd_prior")
        if now is None or then is None:
            continue
        value = total + now - then
        out.append(
            {
                **src,
                "line_item": item,
                "period": f"FY {start}..{end}",
                "value": round(value, 6),
                "scale": 1_000_000,
                "source": f"derived: twelve months to {end} ({fy_label(base_end)} + {k} reported "
                f"quarter{'s' if k > 1 else ''} - the same quarter{'s' if k > 1 else ''} a year earlier)",
            }
        )
        rolled += 1
    if not rolled:
        return None
    info = {
        "end": end,
        "start": start,
        "label": fy_label(end),
        "quarters": k,
        "base": fy_label(base_end),
        "period": f"twelve months to {end}",
        "lines": rolled,
    }
    return out, info


def attach(
    rates: dict[str, dict[str, Any]],
    ttm_rates: dict[str, dict[str, Any]],
    info: dict[str, Any],
    drivers: frozenset[str] | set[str],
) -> list[str]:
    """Write the latest-twelve-months value of each of ``drivers`` into its ``rates`` entry (``latest``:
    {value, period, end}) and widen the entry's min / max to include it (it is reported history). Returns
    the drivers that got one."""
    done: list[str] = []
    for d in sorted(drivers):
        hist, new = rates.get(d), ttm_rates.get(d)
        if not hist or not new:
            continue
        v = (new.get("by_year") or {}).get(info["label"])
        if not isinstance(v, (int, float)):
            continue
        hist[LATEST] = {
            "value": round(float(v), 6),
            "period": info["period"],
            "end": info["end"],
            "quarters": info["quarters"],
        }
        hist["min"], hist["max"] = min(hist["min"], float(v)), max(hist["max"], float(v))
        done.append(d)
    return done


def value(hist: dict[str, Any] | None) -> float | None:
    """The latest-twelve-months value of a rates entry, None when it has none."""
    lt = (hist or {}).get(LATEST) or {}
    v = lt.get("value")
    return float(v) if isinstance(v, (int, float)) else None


def year_fraction(hist: dict[str, Any] | None) -> float:
    """How far the first forecast year's middle is from the latest reported level, in years: 1.0 from a
    fiscal year (its middle to the next year's), 1 - quarters/4 from the latest twelve months (with three
    quarters reported, the twelve months end a quarter of a year before the forecast year does). A path
    that moves by a step a year takes this much of the step in the first forecast year."""
    lt = (hist or {}).get(LATEST) or {}
    k = lt.get("quarters")
    return 1.0 - float(k) / 4 if isinstance(k, (int, float)) and 0 < k < 4 else 1.0


def level(hist: dict[str, Any], key: str) -> tuple[float, str]:
    """(starting level, how it was set) of a ratio default from its history entry. ``key`` is the
    template's choice for the driver: ``last`` (the run-rate) or ``avg3`` (a three-period average). With a
    latest twelve months the run-rate is that period, and the average is taken over the latest three
    periods (the two last fiscal years and the latest twelve months); without one, the last fiscal year and
    the three-year average, as before."""
    years = list(hist.get("years") or [])
    by_year = hist.get("by_year") or {}
    last_label = list(by_year)[-1] if by_year else (years[-1] if years else "")
    lt = value(hist)
    if lt is None:
        span = f"{years[0]}-{years[-1]}" if len(years) > 1 else (years[0] if years else "")
        if key == "avg3":
            return float(hist["avg3"]), f"3-yr average ({span})"
        return float(hist["last"]), f"Last year ({last_label})"
    period = str(hist[LATEST].get("period") or "latest twelve months")
    if key == "avg3":
        prev = [float(by_year[y]) for y in list(by_year)[-2:]]
        vals = [*prev, lt]
        names = ", ".join(list(by_year)[-2:])
        return (
            sum(vals) / len(vals),
            f"Average of {names} and the {period}" if prev else f"Latest {period}",
        )
    return lt, f"Latest {period} ({last_label}: {float(hist['last']):.1%})"


__all__ = ["LATEST", "attach", "level", "ttm_facts", "value", "year_fraction"]
