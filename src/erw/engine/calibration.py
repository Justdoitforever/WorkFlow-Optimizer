"""Rules every forecast template's default drivers follow (general, bank, SaaS and later ones).

Three rules, each a small pure function the templates call:

1. **No cliff after the current year** (:func:`glide`, :func:`share`). When the first forecast year is set
   from the reported quarters or guidance, the difference from the default is shared among the build's
   growth drivers in their own proportions, not put on one of them, and later years glide from the
   calibrated level back to the long-run default (the difference fades in a straight line to nothing by
   the last forecast year). SaaS rehearsal, SNOW: the whole year-to-date gap sat on new customers, 15.7% of
   last year's revenue in FY2027E and 3.4% the year after.
2. **A flag for any jump** (:func:`jumps`). A driver that moves more from one year to the next than it
   ever did in the company's reported history, and far more than in the rest of its own forecast path, is
   listed, whatever set it (a default, a calibration, an edit). A steady glide is not a jump.
   ``erw.engine.sanity`` shows the flags; they never block approval.
3. **Scenario values stay inside a range** (:func:`case_range`, :func:`hold`). An upside or downside value
   of a bounded driver (retention, a margin, a cost ratio) stays inside the company's own reported range
   widened by its largest year-on-year move, and inside the industry module's range for that driver when
   the library gives one (``industry_library.driver_ranges``). The base case is not moved; a case never
   crosses it. The text says what was held and why.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# the smallest year-on-year move a jump is measured against, by driver kind (a perfectly flat history
# would otherwise flag any change at all)
MIN_STEP = {"growth": 0.02, "margin": 0.01, "rate": 0.005, "payout": 0.10, "days": 5.0}
MIN_HISTORY_STEPS = 2  # year-on-year moves needed before "more than it ever moved" means anything
JUMP_FACTOR = 1.5  # a move this many times the largest reported one (and the path's typical one) is a jump
CLIFF_FACTOR = 3.0  # without enough history: this many times the path's typical move is a cliff


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ------------------------------------------------------------------ 1. calibration: share + glide
def glide(
    values: dict[str, float], periods: list[str], delta: float, carry: float | None = None
) -> dict[str, float]:
    """``values`` with the years after the first moved by ``delta`` fading in a straight line to nothing by
    the last forecast year (year 2 keeps (n-2)/(n-1) of it). The first year is left as it is: the caller
    sets it. With one or two forecast years there is nothing to glide over. ``carry`` (a cyclical
    industry's ``growth_default`` rule): each later year keeps that share of the year before's move
    instead (0.5: a half, a quarter, ...), so a cycle year's growth is not carried as a trend."""
    out = dict(values)
    n = len(periods)
    if n < 3 or abs(delta) < 1e-12:
        return out
    for i, p in enumerate(periods[1:], start=1):
        v = _f(out.get(p))
        if v is not None:
            keep = carry**i if carry is not None else (n - 1 - i) / (n - 1)
            out[p] = round(v + delta * keep, 6)
    return out


def share(parts: dict[str, float], total: float) -> dict[str, float]:
    """Split ``total`` (the growth the current year needs) among drivers in the proportions of ``parts``
    (what each contributes by default). All parts positive: each is scaled by the same factor, so the
    build keeps its own mix (retention against new business, customers against revenue per customer).
    Otherwise (a part at or below zero, or a total of another sign) the difference is added in equal
    amounts: there is no proportion to keep."""
    if not parts:
        return {}
    s = sum(parts.values())
    if all(v > 0 for v in parts.values()) and s > 0 and total > 0:
        k = total / s
        return {d: v * k for d, v in parts.items()}
    add = (total - s) / len(parts)
    return {d: v + add for d, v in parts.items()}


# ------------------------------------------------------------------ 2. jumps
def largest_step(by_year: dict[str, Any] | None, latest: float | None = None) -> tuple[float, int] | None:
    """(largest absolute year-on-year move, number of moves) of a reported series; the latest twelve
    months count as one more point. None with fewer than ``MIN_HISTORY_STEPS`` moves."""
    xs = [x for x in (_f(v) for v in (by_year or {}).values()) if x is not None]
    if latest is not None:
        xs.append(latest)
    steps = [abs(b - a) for a, b in zip(xs, xs[1:], strict=False)]
    if len(steps) < MIN_HISTORY_STEPS:
        return None
    return max(steps), len(steps)


def jumps(
    values: dict[str, float],
    periods: list[str],
    hist: dict[str, Any] | None,
    kind: str,
    base_label: str = "",
    first_reported: bool = False,
) -> dict[str, Any] | None:
    """The largest year-on-year move of one driver's forecast path when it is a jump. A move is a jump when
    it is both

    * set apart from the rest of the path: more than ``JUMP_FACTOR`` x the path's typical move (the median
      of its other year-on-year moves), so a steady glide is never one, however fast; and
    * more than ``JUMP_FACTOR`` x the largest move in the driver's reported history.

    With too short a history to say (``largest_step``), only an unmistakable cliff is listed:
    ``CLIFF_FACTOR`` x the path's typical move. Either way the move must exceed the kind's minimum step.
    The first forecast year is compared with the latest reported level, except with ``first_reported``:
    a first year set from reported quarters is a fact, not a jump. None when nothing jumps."""
    if kind not in MIN_STEP:
        return None
    hist = hist or {}
    lt = _f((hist.get("latest") or {}).get("value"))
    got = largest_step(hist.get("by_year"), lt)
    start = lt if lt is not None else _f(hist.get("last"))
    path: list[tuple[str, float]] = []
    if start is not None and not first_reported:
        path.append((base_label or "the latest reported period", start))
    path += [(p, v) for p in periods if (v := _f(values.get(p))) is not None]
    moves = [(v1 - v0, p0, v0, p1, v1) for (p0, v0), (p1, v1) in zip(path, path[1:], strict=False)]
    worst: tuple[float, str, float, str, float] | None = None
    typical = 0.0
    for i, mv in enumerate(moves):
        others = sorted(abs(m[0]) for j, m in enumerate(moves) if j != i)
        mid = len(others) // 2
        ref = 0.0 if not others else (others[mid] if len(others) % 2 else (others[mid - 1] + others[mid]) / 2)
        limit = max(ref * (JUMP_FACTOR if got else CLIFF_FACTOR), MIN_STEP[kind])
        if got:
            limit = max(limit, got[0] * JUMP_FACTOR)
        if abs(mv[0]) > limit + 1e-9 and (worst is None or abs(mv[0]) > abs(worst[0])):
            worst, typical = mv, ref
    if worst is None:
        return None
    d, p0, v0, p1, v1 = worst
    return {
        "move": d,
        "from": p0,
        "from_value": v0,
        "to": p1,
        "to_value": v1,
        "typical": typical,
        "largest": got[0] if got else None,
        "steps": got[1] if got else 0,
    }


# ------------------------------------------------------------------ 3. scenario ranges
@dataclass(frozen=True)
class Range:
    low: float
    high: float
    why: str  # what the range is, in words and numbers

    def clamp(self, v: float) -> float:
        return max(self.low, min(self.high, v))


def case_range(
    hist: dict[str, Any] | None,
    kind: str,
    industry: dict[str, Any] | None = None,
    label: str = "",
    pct: bool = True,
) -> Range | None:
    """The range an upside or downside value of a bounded driver stays inside: the company's own reported
    range widened by its largest year-on-year move (at least the kind's minimum step), cut to the industry
    range for the driver (``{low, high, source}``) where the company's own history is inside it. None when
    there is neither a history nor an industry range: nothing to hold to, and nothing is invented."""

    def f(v: float) -> str:
        return f"{v:.1%}" if pct else f"{v:,.1f}"

    lo = hi = None
    parts: list[str] = []
    got = largest_step((hist or {}).get("by_year"), _f(((hist or {}).get("latest") or {}).get("value")))
    # two reported periods are not a range: the company's own history holds a case only with three or more
    if hist and got is not None and _f(hist.get("min")) is not None and _f(hist.get("max")) is not None:
        step = max(got[0], MIN_STEP.get(kind, 0.0))
        lo, hi = float(hist["min"]) - step, float(hist["max"]) + step
        parts.append(
            f"its own reported range {f(float(hist['min']))} to {f(float(hist['max']))} widened by its "
            f"largest year-on-year move ({f(step)})"
        )
    if industry:
        i_lo, i_hi = _f(industry.get("low")), _f(industry.get("high"))
        src = str(industry.get("source") or "industry library")
        own_lo, own_hi = _f((hist or {}).get("min")), _f((hist or {}).get("max"))
        cut = []
        if i_lo is not None and (own_lo is None or own_lo >= i_lo):
            lo = i_lo if lo is None else max(lo, i_lo)
            cut.append(f"at least {f(i_lo)}")
        if i_hi is not None and (own_hi is None or own_hi <= i_hi):
            hi = i_hi if hi is None else min(hi, i_hi)
            cut.append(f"at most {f(i_hi)}")
        if cut:
            parts.append(f"the industry range ({' and '.join(cut)}: {src})")
    if lo is None or hi is None or not parts:
        return None
    return Range(lo, hi, f"{label + ': ' if label else ''}" + " and ".join(parts))


def hold(
    case: list[float], base: list[float], rng: Range | None, strict: bool = False
) -> tuple[list[float], list[int]]:
    """A case's path held inside ``rng`` without crossing the base case. Where the base value is inside the
    range, the case value is brought back to the range's edge. Where the base path itself is beyond the edge
    (by design, with its own reason: retention fading with growth, a cost ratio falling with scale), the
    case keeps its distance from the base, or with ``strict`` equals the base: use ``strict`` when another
    driver of the build takes what this one cannot (retention and new business), so nothing of the case is
    lost. Returns (path, indexes of the years that were held)."""
    if rng is None:
        return list(case), []
    out, held = [], []
    for i, (v, b) in enumerate(zip(case, base, strict=True)):
        w = v
        if v < rng.low and v < b:
            w = rng.low if b >= rng.low else (b if strict else v)
        elif v > rng.high and v > b:
            w = rng.high if b <= rng.high else (b if strict else v)
        if abs(w - v) > 1e-12:
            held.append(i)
        out.append(round(w, 6))
    return out, held


def held_note(periods: list[str], held: list[int], rng: Range | None) -> str:
    """'' or the sentence added to a row's method when some years were held."""
    if not held or rng is None:
        return ""
    years = periods[held[0]] if len(held) == 1 else f"{periods[held[0]]}-{periods[held[-1]]}"
    return f"; {years} held inside {rng.why}"


__all__ = ["Range", "case_range", "glide", "held_note", "hold", "jumps", "largest_step", "share"]
