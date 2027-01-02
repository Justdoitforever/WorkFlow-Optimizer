"""Upside and downside cases built from named risks (Stage 4; pure: no database, no network).

A case is not "the base case a bit lower". It is one to three identified things that could go wrong (or
right), each put through the model's own drivers, so revenue, margins, cash flow and value all move. Which
risks an industry has, and which drivers each acts on, is data: ``case_shocks`` per module and
``case_shock_measures`` in ``industry_library.json``. Adding an industry needs entries there, not code.

**Size** (:func:`size`). Always from evidence, never a fixed number, and each candidate is kept with its
source:

1. the company's own reported years (SEC filings, usually 10 to 18 of them). The case carries a
   probability (25% by default), so its size is the middle of the worst years that make up that share:
   the median of the worst quarter. A single freak year (an airline's 2020) does not set the size.
   For growth: how far the base case is above those years' growth, or the share of its growth the
   company lost in its worst slowdowns, whichever is larger. For a margin or a cost ratio: the change
   from one year to the next, so a company that has outgrown its early margins is not sent back to them.
2. with fewer than ``MIN_MOVES`` observations, or no such year in them: the industry's range (from the
   median to the lower or upper quartile of its SEC filers), and the text says why;
3. the lowest (highest) broker estimate against the brokers' median, when it is further out.

Nothing readable: no size, and the risk is left out with the reason. Each case is sized on its own side
of the record (see :func:`size`): the upside is not held at the downside's size.

**Shape** (:func:`gap_path`). The shock lands in the first year that is mostly still ahead; a year partly
reported takes only its unreported share. ``recovers`` (a cycle): one bad year, then growth resumes from
the lower level and margins return in equal steps (in the upside a margin gain is kept: :func:`recovers`).
Otherwise (a lasting problem): the growth gap closes in
equal steps by the last year, the lost level is not regained, and the margin loss stays.

**Ownership.** The cases are derived from the base case on every recalculation, after the current year is
set from the reported quarters, so an edit to the base carries to both. What was written is recorded
(``written``); a row or a driver-tree node the analyst then changes is theirs and is never overwritten.

Stored in ``schedules.case_shocks``:
``{version, cases: {downside: [shock], upside: [shock]}, skipped, written, nodes, released}`` with
``shock = {id, label, risk, words, on, effects: [effect]}`` and
``effect = {measure, label, drivers, driver_label, size, unit, recovers, basis, source, evidence, note}``
(``size`` is positive: how far the case moves against the base in its full year).
"""

from __future__ import annotations

import copy
import math
import statistics
from typing import Any

from erw.engine import calibration, driver_tree, model3

CASES = ("downside", "upside")
NAMES = {"downside": "Downside", "upside": "Upside"}
MIN_MOVES = 4  # fewer yearly observations than this are not a record of bad years
DEFAULT_PROBABILITY = 0.25
MAX_SHOCKS = 3
OWN, INDUSTRY, BROKERS, ANALYST = "own_history", "industry", "brokers", "analyst"
BASIS_NAME = {
    OWN: "the company's own record",
    INDUSTRY: "the industry's range",
    BROKERS: "the brokers' range",
    ANALYST: "the analyst's own size",
}
METHOD = "Case risk"  # method prefix of the rows this module writes
GROWTH, FEES = "@growth", "@fees"
NEW_YEAR = 0.75  # a year with at least this share unreported takes the full-year shock itself
# how far ahead of revenue a software build's driver moves: revenue is earned on the average of opening
# and closing ARR (half a year), and on the contracts held at the start of the year (a full year)
LEADS = {"arr_nrr": 0.5, "new_logo_pct": 0.5, "arr_growth": 0.5, "crpo_growth": 1.0}


def _f(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
        return None
    return float(v)


def _pct(v: float, digits: int = 1) -> str:
    return f"{v * 100:.{digits}f}%"


def _pp(v: float) -> str:
    x = abs(v) * 100
    return f"{x:.2f} points" if x < 0.95 else f"{x:.1f} points"


def block(payload_or_schedules: dict[str, Any] | None) -> dict[str, Any]:
    """``schedules.case_shocks`` ({} when the cases are not built from risks)."""
    p = payload_or_schedules or {}
    got = (p.get("schedules", p) or {}).get("case_shocks")
    return got if isinstance(got, dict) else {}


def active(blk: dict[str, Any], case: str) -> list[dict[str, Any]]:
    """The shocks switched on for a case, each with at least one sized effect."""
    return [
        s
        for s in (blk.get("cases") or {}).get(case) or []
        if isinstance(s, dict)
        and s.get("on", True)
        and any(_f(e.get("size")) and e.get("drivers") for e in s.get("effects") or [])
    ]


# ------------------------------------------------------------------ size, from evidence
def _tail(values: dict[str, float], share: float, low: bool) -> tuple[float, list[str]]:
    """(median, years) of the lowest (or highest) ``share`` of the observations, at least one."""
    k = max(1, math.ceil(len(values) * min(max(share, 0.05), 0.5) - 1e-9))
    years = sorted(values, key=lambda y: (values[y] if low else -values[y], y))[:k]
    return statistics.median(values[y] for y in years), sorted(years)


def _moves(values: dict[str, float]) -> dict[str, float]:
    """Year-on-year change of a series, for consecutive fiscal years only."""
    ys = sorted(values, key=_year)
    return {b: values[b] - values[a] for a, b in zip(ys, ys[1:], strict=False) if _year(b) - _year(a) == 1}


def _year(label: str) -> int:
    digits = "".join(ch for ch in str(label) if ch.isdigit())[:4]
    return int(digits) if digits else 0


def _list(values: dict[str, float], years: list[str]) -> str:
    return ", ".join(f"{y} {values[y] * 100:+.1f}%" for y in years[:6])


def _own_growth(
    years: dict[str, float], base: float | None, down: bool, share: float
) -> tuple[float | None, str]:
    """(size, how) of a growth shock from the company's own reported growth rates."""
    level, yrs = _tail(years, share, low=down)
    span = f"{min(years, key=_year)}-{max(years, key=_year)}"
    side = "weakest" if down else "strongest"
    text = (
        f"the {side} {len(yrs)} of {len(years)} reported years ({span}: {_list(years, yrs)}), "
        f"median {_pct(level)}"
    )
    if base is None:
        return None, text
    gap = (base - level) if down else (level - base)
    if down:
        ys = sorted(years, key=_year)
        lost = {
            b: 1 - years[b] / years[a]
            for a, b in zip(ys, ys[1:], strict=False)
            if _year(b) - _year(a) == 1 and years[a] > 0 and years[b] > 0
        }
        if len(lost) >= MIN_MOVES and base > 0:
            part, lyrs = _tail(lost, share, low=False)
            slow = part * base
            if part > 0 and slow > gap:
                return slow, (
                    f"growth slowdowns: in its worst {len(lyrs)} of {len(lost)} ({', '.join(lyrs)}) the "
                    f"company lost {part:.0%} of the year before's growth (median), applied to the base "
                    f"case's {_pct(base)}"
                )
        return (gap if gap > 0 else None), f"{text}, against {_pct(base)} in the base case"
    ups = _moves(years)
    if len(ups) < MIN_MOVES:
        # the strongest years alone may be ones the company has outgrown: without enough yearly changes
        # to tell a pick-up from an old growth rate, the record sizes no upside
        return None, (
            f"{text}; only {len(ups)} yearly change{'' if len(ups) == 1 else 's'} in growth, too few to "
            f"tell a pick-up from a growth rate the company has outgrown ({MIN_MOVES} needed)"
        )
    rise, ryrs = _tail(ups, share, low=False)
    if rise < gap:
        return (rise if rise > 0 else None), (
            f"growth pick-ups: the best {len(ryrs)} of {len(ups)} yearly changes in growth "
            f"({', '.join(ryrs)}), median {rise * 100:+.1f} points"
        )
    return (gap if gap > 0 else None), f"{text}, against {_pct(base)} in the base case"


def _own_ratio(
    years: dict[str, float], worse_down: bool, down: bool, share: float
) -> tuple[float | None, str]:
    """(size, how) of a margin or cost-ratio shock: the largest yearly moves in the case's direction."""
    mv = _moves(years)
    low = worse_down == down  # the direction of the move that hurts (or, for the upside, helps)
    mid, yrs = _tail(mv, share, low=low)
    amount = -mid if low else mid
    span = f"{min(years, key=_year)}-{max(years, key=_year)}"
    text = (
        f"the {'worst' if down else 'best'} {len(yrs)} of {len(mv)} yearly changes ({span}: "
        + ", ".join(f"{y} {mv[y] * 100:+.2f}" for y in yrs[:6])
        + f" points), median {mid * 100:+.2f} points"
    )
    return (amount if amount > 0 else None), text


def size(
    measure: dict[str, Any],
    evidence: dict[str, Any],
    case: str,
    base: float | None = None,
    probability: float = DEFAULT_PROBABILITY,
) -> dict[str, Any]:
    """The size of one effect with its source: ``{size, basis, source, evidence: [{kind, text, size}]}``;
    ``size`` None with ``why`` when no source gives one.

    ``measure``: ``{key, label, kind: growth | ratio, worse: down | up}``. ``evidence``:
    ``{years: {FY: value}, source, error, industry: {median, p25, p75, n, scope, source} |
    {unavailable}, street: {low, high, median, n, period, source}}``. ``base``: the base case's value in the
    year the shock lands (growth).

    Each case is sized on its own evidence: the downside on the worst of the record, the upside on the best
    of it. The upside was once held at the downside's size; the back-test (docs/backtest.md) showed reported
    figures above the upside in 33 to 48% of forecasts against the 25% a case stands for, and 26 to 42%
    without the hold, so the hold is gone. The record itself keeps the upside within what the company has
    done before."""
    down = case == "downside"
    worse_down = str(measure.get("worse") or "down") == "down"
    growth = measure.get("kind") == "growth"
    years = {str(k): float(v) for k, v in (evidence.get("years") or {}).items() if _f(v) is not None}
    src = str(evidence.get("source") or "the company's reported history")
    items: list[dict[str, Any]] = []
    why_not_own = ""
    own: float | None = None
    n = len(years) if growth else len(_moves(years))
    if evidence.get("error"):
        items.append({"kind": OWN, "text": str(evidence["error"]), "size": None})
    if n < MIN_MOVES:
        why_not_own = (
            f"only {n} yearly observation{'' if n == 1 else 's'} of {measure['label'].lower()} "
            f"({src}; {MIN_MOVES} needed)"
        )
        items.append({"kind": OWN, "text": f"Too little history: {why_not_own}", "size": None})
    else:
        own, how = (
            _own_growth(years, base, down, probability)
            if growth
            else _own_ratio(years, worse_down, down, probability)
        )
        if own is None:
            what = (
                "too few yearly changes in growth to size an upside"
                if growth and not down and len(_moves(years)) < MIN_MOVES
                else f"no year of growth {'below' if down else 'above'} the base case's {_pct(base or 0.0)}"
                if growth
                else f"no typical {'bad' if down else 'good'} year: the measure mostly "
                f"{'improved' if down else 'worsened'}"
            )
            why_not_own = f"the company's own {n} observations hold {what}"
        items.append({"kind": OWN, "text": f"{how[:1].upper()}{how[1:]} ({src})", "size": own})
    ind = evidence.get("industry") or {}
    ind_size: float | None = None
    med, q = _f(ind.get("median")), _f(ind.get("p25" if (worse_down == down) else "p75"))
    if med is not None and q is not None:
        ind_size = abs(med - q) or None
        items.append(
            {
                "kind": INDUSTRY,
                "text": f"From the industry's median {_pct(med)} to its "
                f"{'lower' if worse_down == down else 'upper'} quartile {_pct(q)} "
                f"({ind.get('n')} filers, {ind.get('scope')}, {ind.get('year')}; {ind.get('source')})",
                "size": ind_size,
            }
        )
    elif ind.get("unavailable"):
        items.append({"kind": INDUSTRY, "text": f"Not available: {ind['unavailable']}", "size": None})
    st = evidence.get("street") or {}
    st_size: float | None = None
    s_med, s_edge = _f(st.get("median")), _f(st.get("low" if (worse_down == down) else "high"))
    if s_med is not None and s_edge is not None and int(st.get("n") or 0) >= 2:
        st_size = abs(s_med - s_edge) or None
        items.append(
            {
                "kind": BROKERS,
                "text": f"{'Lowest' if worse_down == down else 'Highest'} of {st['n']} broker estimates for "
                f"{st.get('period')}: {_pct(s_edge)} against a median of {_pct(s_med)} ({st.get('source')})",
                "size": st_size,
            }
        )
    value, basis = (own, OWN) if own else (ind_size, INDUSTRY)
    if st_size and (value is None or (down and st_size > value)):
        value, basis = st_size, BROKERS
    if value is None:
        reasons = "; ".join(str(x["text"]) for x in items if x["size"] is None)
        return {
            "size": None,
            "basis": "",
            "source": "",
            "evidence": items,
            "why": reasons or "no source for a size could be read",
        }
    text = next(str(x["text"]) for x in items if x["kind"] == basis and x["size"] is not None)
    if basis == INDUSTRY and why_not_own:
        text += f". Used because {why_not_own}"
    if basis == BROKERS and own:
        text += f". Wider than the company's own record ({_pp(own)})"
    return {"size": round(value, 6), "basis": basis, "source": text, "evidence": items}


# ------------------------------------------------------------------ which drivers a shock acts on
def _growth_parts(base: dict[str, Any], have: set[str]) -> list[tuple[str, float]]:
    """The revenue build's growth drivers with the value at which each adds no growth."""
    from erw.engine import bank_model, retail_model, saas_model

    if retail_model.is_retail(base):
        return [(d, 0.0) for d in retail_model.comp_drivers(base) if d in have]
    if bank_model.is_bank(base):
        names = ("loan_growth", "deposit_growth", "other_growth", "lt_debt_growth")
        return [(d, 0.0) for d in names if d in have]
    if saas_model.is_saas(base) and (base.get("saas") or {}).get("revenue_mode") != "total":
        mode = base["saas"]["revenue_mode"]
        if mode == "arr":
            parts = [("arr_nrr", 1.0), ("new_logo_pct", 0.0)] if "arr_nrr" in have else [("arr_growth", 0.0)]
        elif mode == "crpo":
            parts = [("crpo_growth", 0.0)]
        else:
            parts = list(saas_model.GROWTH_PARTS.get(mode, ()))
        return [(d, z) for d, z in parts if d in have]
    segs = sorted(d for d in have if d.startswith(model3.SEG_PREFIX))
    return [(d, 0.0) for d in (*segs, "revenue_growth") if d in have]


def resolve(
    through: list[str], base: dict[str, Any], have: set[str], wants: str = ""
) -> tuple[list[str], str, str]:
    """(drivers, what they are called, note) for an effect: the first entry of ``through`` this company's
    model has. ``wants`` names the driver the risk really acts on; when the model has no such driver the
    note says which one stands in for it. ([], "", why) when none fits."""
    for i, name in enumerate(through):
        if name == GROWTH:
            drivers = [d for d, _ in _growth_parts(base, have)]
            label = "the revenue build's growth drivers" if len(drivers) > 1 else ""
        elif name == FEES:
            drivers = sorted(d for d in have if d == "fee_growth" or d.startswith("fee:"))
            label = "every fee line's growth" if len(drivers) > 1 else ""
        else:
            drivers, label = ([name] if name in have else []), ""
        if not drivers:
            continue
        label = label or model3.spec(drivers[0], base).label
        note = ""
        if wants:
            note = (
                f"This model has no driver for {wants}: the risk acts through {_lc(label)}, the nearest one."
            )
        elif i and through[0] not in (GROWTH, FEES):
            note = (
                f"This model has no {_lc(model3.spec(through[0], base).label)}: the risk acts through "
                f"{_lc(label)}, the nearest driver."
            )
        return drivers, label, note
    return [], "", "none of the drivers this risk acts on is in this company's model"


def _lc(t: str) -> str:
    return t if len(t) < 2 or t[1].isupper() or t[1].isdigit() else t[0].lower() + t[1:]


# ------------------------------------------------------------------ the year a shock lands in
def reported_share(schedules: dict[str, Any], periods: list[str], estimate: dict[str, Any] | None) -> float:
    """The share of the first forecast year already reported (0 to 1): revenue to date over the year's
    estimate, or the number of reported quarters when the year is not estimated from them."""
    blk = schedules.get("current_year") or {}
    if not periods or blk.get("period") not in (None, periods[0]):
        return 0.0
    total, ytd = _f((estimate or {}).get("total")), _f((estimate or {}).get("ytd"))
    if total and ytd is not None:
        return min(max(ytd / total, 0.0), 1.0)
    return min(len(blk.get("quarters") or {}) / 4, 1.0)


def landing(reported: float) -> int:
    """Index of the first forecast year that takes the whole shock."""
    return 0 if 1 - reported >= NEW_YEAR else 1


def recovers(marked: bool, kind: str, case: str) -> bool:
    """Whether an effect the library marks as recovering does so in this case.

    A margin or cost ratio recovers after a bad year and keeps a good one. Measured on the back-test's 50
    companies (docs/backtest.md): after the worst quarter of a company's yearly margin moves, the median
    company had regained 42% a year later, 85% after three years and 96% after four; after the best quarter
    it had given back 5% a year later and nothing by the fourth year. So a recovering ratio fades in the
    downside and is held in the upside. A growth shock that recovers is one year of different growth in
    either case: the level it leaves stays."""
    return marked and not (case == "upside" and kind != "growth")


def gap_path(n: int, reported: float, growth: bool, recovers: bool) -> list[float]:
    """The share of the full shock in each forecast year (1 = all of it)."""
    s = min(landing(reported), n - 1)
    out = [0.0] * n
    left = n - 1 - s
    for i in range(s, n):
        fading = 1.0 if i == s else (1 - (i - s) / left if left else 0.0)
        if growth:
            out[i] = (1.0 if i == s else 0.0) if recovers else fading
        else:
            out[i] = fading if recovers else 1.0
    out[0] = (1 - reported) * (out[0] if s == 0 else 1.0)
    return [round(x, 6) for x in out]


# ------------------------------------------------------------------ building the block
def base_growth(rows: dict[str, dict[str, float]], base: dict[str, Any], period: str) -> float | None:
    """Growth of the base case's build in ``period`` when no statement gives it (sum of the parts)."""
    parts = _growth_parts(base, set(rows))
    if not parts:
        return None
    if parts[0][0].startswith(model3.SEG_PREFIX) and "revenue_growth" in rows:
        return _f(rows["revenue_growth"].get(period))
    if parts[0][0] == "loan_growth":
        return _f(rows["loan_growth"].get(period))
    vals = [(_f(rows[d].get(period)), z) for d, z in parts]
    return sum(v - z for v, z in vals if v is not None) if any(v is not None for v, _ in vals) else None


def build(
    library: list[dict[str, Any]],
    measures: dict[str, dict[str, Any]],
    base: dict[str, Any],
    rows: dict[str, dict[str, float]],
    evidence: dict[str, dict[str, Any]],
    growth: dict[str, float | None],
    probabilities: dict[str, float] | None = None,
    nodes: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The ``case_shocks`` block for a company.

    ``library``: the industry's risks in order of importance (``case_shocks``); ``rows``: the base case's
    drivers; ``evidence`` per measure key (:func:`size`); ``growth`` per growth measure: the base case's own
    in the year the shock lands; ``nodes``: input-node key -> label of the active revenue trees.

    A measure is moved once per case: two risks sized on the same record would count it twice. At most
    :data:`MAX_SHOCKS`. A risk whose drivers are not in the model, or whose size no source gives, goes to
    ``skipped`` with the reason."""
    have = set(rows)
    probs = probabilities or {}
    cases: dict[str, list[dict[str, Any]]] = {c: [] for c in CASES}
    skipped: list[dict[str, str]] = []
    for case in CASES:
        side = "down" if case == "downside" else "up"
        moved: dict[str, str] = {}  # driver or measure -> the risk that already moves it
        for s in library:
            words = s.get(side) or {}
            if not words or len(cases[case]) >= MAX_SHOCKS:
                continue
            effects: list[dict[str, Any]] = []
            why: list[str] = []
            for e in s.get("effects") or []:
                m = measures.get(str(e.get("measure"))) or {}
                if not m:
                    continue
                m = {**m, "key": e["measure"]}
                own = next((n for n in e.get("nodes") or [] if n in (nodes or {})), "")
                drivers, label, note = resolve(
                    [str(x) for x in e.get("through") or []],
                    base,
                    have,
                    "" if own else str(e.get("wants") or ""),
                )
                if own and drivers:
                    label = f"{(nodes or {})[own]} in the revenue build"
                if not drivers:
                    why.append(f"{m['label']}: {note}")
                    continue
                taken = next((moved[d] for d in (m["key"], *drivers) if d in moved), "")
                if taken:
                    why.append(f"{m['label']}: {_lc(label)} already carries “{taken}”, and is moved once")
                    continue
                got = size(
                    m,
                    evidence.get(m["key"]) or {},
                    case,
                    base=growth.get(m["key"]) if m.get("kind") == "growth" else None,
                    probability=probs.get(case) or DEFAULT_PROBABILITY,
                )
                if got["size"] is None:
                    why.append(f"{m['label']}: {got['why']}")
                    continue
                effects.append(
                    {
                        "measure": m["key"],
                        "label": m["label"],
                        "kind": m.get("kind") or "ratio",
                        "worse": str(m.get("worse") or "down"),
                        "drivers": drivers,
                        "driver_label": label,
                        "size": got["size"],
                        "unit": "pct",
                        "recovers": recovers(bool(e.get("recovers")), str(m.get("kind") or "ratio"), case),
                        "basis": got["basis"],
                        "source": got["source"],
                        "evidence": got["evidence"],
                        "note": note,
                        "nodes": [str(x) for x in e.get("nodes") or []],
                    }
                )
            if not effects:
                skipped.append(
                    {
                        "case": case,
                        "id": str(s.get("id")),
                        "label": str(words.get("label") or s.get("id")),
                        "why": "; ".join(why),
                    }
                )
                continue
            for e in effects:
                for d in (e["measure"], *e["drivers"]):
                    moved[d] = str(words.get("label"))
            cases[case].append(
                {
                    "id": str(s.get("id")),
                    "label": str(words.get("label") or s.get("id")),
                    "risk": str(words.get("risk") or ""),
                    "words": [str(w) for w in s.get("words") or []],
                    "on": True,
                    "effects": effects,
                    "left_out": why,
                }
            )
    return {"version": 1, "cases": cases, "skipped": skipped, "written": {}, "nodes": {}, "released": {}}


# ------------------------------------------------------------------ the case's drivers
def _share_growth(
    base: dict[str, Any],
    rows: dict[str, dict[str, float]],
    parts: list[tuple[str, float]],
    delta: dict[str, float],
    periods: list[str],
    rates: dict[str, Any],
) -> dict[str, dict[str, float]]:
    """A build's growth drivers moved by ``delta`` (points of growth a year) in their own proportions
    (``calibration.share``). Net revenue retention stays inside its range (``calibration.case_range``);
    what it cannot take goes to new business, which does not go below zero."""
    from erw.engine import saas_model
    from erw.ingest import industry_library

    out: dict[str, dict[str, float]] = {d: dict(rows[d]) for d, _ in parts}
    for i, p in enumerate(periods):
        got = {}
        for d, z in parts:
            v = _f(rows[d].get(p))
            if v is None:
                break
            got[d] = v - z
        else:
            nxt = periods[i + 1] if i + 1 < len(periods) else p
            lead = max((LEADS.get(d, 0.0) for d, _ in parts), default=0.0)
            dv = (1 - lead) * delta[p] + lead * delta[nxt]
            if not dv:
                continue
            new = calibration.share(got, sum(got.values()) + dv)
            for d, z in parts:
                out[d][p] = round(z + new[d], 6)
    ret = next((d for d, _ in parts if d in saas_model.RETENTION), None)
    other = next((d for d, _ in parts if d != ret), None)
    if ret and other:
        rng = calibration.case_range(
            rates.get(ret),
            "rate",
            industry_library.driver_ranges(base.get("template_from")).get(ret),
            label="net revenue retention",
        )
        ps = [p for p in periods if _f(out[ret].get(p)) is not None and _f(out[other].get(p)) is not None]
        held, _ = calibration.hold([out[ret][p] for p in ps], [rows[ret][p] for p in ps], rng, strict=True)
        for p, v in zip(ps, held, strict=True):
            out[other][p] = round(max(out[other][p] + out[ret][p] - v, 0.0), 6)
            out[ret][p] = v
    return out


def case_values(
    blk: dict[str, Any],
    case: str,
    base: dict[str, Any],
    rows: dict[str, dict[str, float]],
    reported: float,
    rates: dict[str, Any] | None = None,
    worse_up: frozenset[str] | set[str] = frozenset(),
) -> tuple[dict[str, dict[str, float]], dict[str, str], dict[str, float]]:
    """(driver values, method per driver moved, revenue-growth change per year) for one case, from the
    base case's ``rows``. ``worse_up``: drivers where a higher value is worse (costs, losses)."""
    periods = list(base.get("periods") or [])
    out = {d: dict(v) for d, v in rows.items()}
    why: dict[str, str] = {}
    growth_delta = dict.fromkeys(periods, 0.0)
    sign = -1.0 if case == "downside" else 1.0
    if not periods:
        return out, why, growth_delta
    for s in active(blk, case):
        for e in s.get("effects") or []:
            amount = _f(e.get("size"))
            drivers = [d for d in e.get("drivers") or [] if d in rows]
            if not amount or not drivers:
                continue
            is_growth = e.get("kind") == "growth"
            path = gap_path(len(periods), reported, is_growth, bool(e.get("recovers")))
            text = f"{METHOD}: {s.get('label')} ({effect_text(e, case, periods, reported)})"
            parts = _growth_parts(base, set(rows))
            if is_growth and {d for d, _ in parts} == set(drivers):
                delta = {p: sign * amount * k for p, k in zip(periods, path, strict=True)}
                for p in periods:
                    growth_delta[p] += delta[p]
                from erw.engine import bank_model, saas_model

                own_build = saas_model.is_saas(base) and base["saas"].get("revenue_mode") != "total"
                if own_build and not bank_model.is_bank(base):
                    out.update(_share_growth(base, out, parts, delta, periods, rates or {}))
                    why.update(dict.fromkeys(drivers, text))
                    continue
                for d in drivers:
                    for p in periods:
                        if (v := _f(out[d].get(p))) is not None:
                            out[d][p] = round(v + delta[p], 6)
                    why[d] = text
                continue
            for d in drivers:
                step = -sign if d in worse_up else sign
                for p, k in zip(periods, path, strict=True):
                    v = _f(out[d].get(p))
                    if v is None:
                        continue
                    new = v + step * amount * k
                    out[d][p] = round(max(new, 0.0) if d in worse_up and v >= 0 else new, 6)
                why[d] = text
    return out, why, growth_delta


def effect_text(e: dict[str, Any], case: str, periods: list[str], reported: float = 0.0) -> str:
    """One effect in words: "revenue growth 7.1 points lower in FY2027E, the gap closing by FY2030E"."""
    amount = _f(e.get("size")) or 0.0
    down = case == "downside"
    worse_up = str(e.get("worse") or "") == "up"
    word = ("higher" if down else "lower") if worse_up else ("lower" if down else "higher")
    s = min(landing(reported), max(len(periods) - 1, 0))
    year = periods[s] if periods else "the first full year"
    last = periods[-1] if periods else "the last year"
    one = len(periods) - 1 <= s
    if one:
        tail = ""
    elif e.get("kind") == "growth":
        tail = (
            ", then back to the base case's growth from that level"
            if e.get("recovers")
            else f", the gap closing by {last}"
        )
    else:
        tail = f", back to the base case by {last}" if e.get("recovers") else f" and through {last}"
    return f"{_lc(str(e.get('label') or ''))} {_pp(amount)} {word} in {year}{tail}"


# ------------------------------------------------------------------ driver trees follow their case
def _tree_case(
    tree: dict[str, Any], case: str, periods: list[str], target: dict[str, float], prefer: list[str]
) -> dict[str, dict[str, float]] | None:
    """The input nodes' values for ``case`` that make a revenue tree give ``target`` revenue per year:
    the base case's values with one node moved (the first of ``prefer`` the tree has, else the pattern's
    lever). None when the tree cannot reach it. Every pattern's revenue is linear in one node of the
    year, so each year is solved from two evaluations."""
    t = copy.deepcopy(tree)
    inputs = [n for n in t.get("nodes") or [] if n.get("role", "input") == "input"]
    p0 = driver_tree.PATTERNS.get(str(t.get("pattern") or ""))
    levers = {s.key for s in (p0.nodes if p0 else ()) if s.lever}
    keys = [n["key"] for n in inputs]
    pick = next((k for k in prefer if k in keys), None) or next(
        (k for k in keys if k in levers or k.endswith("_growth")), keys[0] if keys else None
    )
    if pick is None:
        return None
    for n in inputs:
        vals = n.setdefault("values", {})
        b = vals.get("base") or {}
        vals[case] = {
            p: v
            for p in periods
            if (v := driver_tree._value(n, "base", p, periods)) is not None  # noqa: SLF001
        } or dict(b)
    node = next(n for n in inputs if n["key"] == pick)
    anchor = t.get("anchor") or {}
    for p in periods:
        want = target.get(p)
        if want is None:
            return None
        if anchor and p == anchor.get("period"):
            anchor.setdefault("revenue", {})[case] = round(want, 4)
            continue
        v0 = _f(node["values"][case].get(p))
        r0 = driver_tree.run(t, case, periods).revenue.get(p)
        if v0 is None or r0 is None:
            return None
        if abs(r0 - want) <= 1e-9 * max(abs(want), 1.0):
            continue
        h = 0.01 if node.get("unit") == "pct" else (abs(v0) * 0.01 or 1.0)
        node["values"][case][p] = v0 + h
        r1 = driver_tree.run(t, case, periods).revenue.get(p)
        if r1 is None or abs(r1 - r0) < 1e-12:
            return None
        node["values"][case][p] = round(v0 + h * (want - r0) / (r1 - r0), 8)
    return {n["key"]: dict(n["values"][case]) for n in inputs}


def _tree_edited(node: dict[str, Any], case: str, written: dict[str, Any] | None) -> bool:
    """The analyst set this node's value for the case (Revenue build panel)."""
    if not str(node.get("method") or "").startswith("Analyst"):
        return False
    vals = (node.get("values") or {}).get(case) or {}
    if not vals or same(vals, (node.get("values") or {}).get("base") or {}):
        return False
    return written is None or not same(vals, written)


def same(a: dict[str, Any], b: dict[str, Any], tol: float = 5e-7) -> bool:
    """Equal on the years both hold (years added later copy the last value)."""
    common = set(a) & set(b)
    return bool(common) and all(abs((_f(a[k]) or 0.0) - (_f(b[k]) or 0.0)) < tol for k in common)


# ------------------------------------------------------------------ into the forecast
def detach(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, dict[str, Any]]]]:
    """(the payload without the rows of the cases built from risks, those rows by case and driver). The
    base case is compiled and calibrated on its own; :func:`apply` then derives the cases from it."""
    blk = block(payload)
    cases = [c for c in CASES if active(blk, c)]
    if not cases:
        return payload, {}
    held: dict[str, dict[str, dict[str, Any]]] = {c: {} for c in cases}
    keep = []
    for a in payload.get("assumptions") or []:
        if a.get("case") in held:
            held[a["case"]][str(a.get("driver"))] = a
        else:
            keep.append(a)
    if not any(a.get("case", "base") == "base" for a in keep):
        return payload, {}  # no base case to derive from: the rows stay as they are
    return {**payload, "assumptions": keep}, held


def apply(
    payload: dict[str, Any],
    held: dict[str, dict[str, dict[str, Any]]],
    estimate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The payload with the risk-built cases derived from its finished base case (see the module text).
    ``held``: the case rows :func:`detach` took out. Idempotent."""
    if not held:
        return payload
    from erw.engine import saas_model
    from erw.ingest import industry_library

    out = dict(payload)
    sched = dict(out.get("schedules") or {})
    base = sched.get("base") or {}
    periods = list(base.get("periods") or [])
    rates = sched.get("base_rates") or {}
    blk = copy.deepcopy(block(payload))
    base_rows = [a for a in out.get("assumptions") or [] if a.get("case", "base") == "base"]
    rows = {str(a["driver"]): dict(a.get("values") or {}) for a in base_rows}
    worse_up = industry_library.higher_is_worse()
    reported = reported_share(sched, periods, estimate)
    trees = copy.deepcopy(sched.get("driver_trees")) if sched.get("driver_trees") else None
    written_all = blk.setdefault("written", {})
    nodes_all = blk.setdefault("nodes", {})
    released: dict[str, list[str]] = {}
    derived: list[dict[str, Any]] = []
    for case, old in held.items():
        vals, why, delta = case_values(blk, case, base, rows, reported, rates, worse_up)
        prefer = [k for s in active(blk, case) for e in s["effects"] for k in e.get("nodes") or []]
        theirs = _apply_trees(trees, base, case, rows, delta, prefer, nodes_all, periods) if trees else {}
        written = written_all.get(case) or {}
        mine: dict[str, dict[str, float]] = {}
        gone: list[str] = []
        for a in base_rows:
            d = str(a["driver"])
            new = vals[d]
            if d in theirs:
                new = {**new, **theirs[d]}
            was = old.get(d)
            if was is not None:
                has = was.get("values") or {}
                if not (d in written and same(has, written[d])) and not same(has, new):
                    derived.append(was)  # changed by the analyst: theirs
                    gone.append(d)
                    continue
            mine[d] = new
            text = why.get(d)
            row = {
                **a,
                "case": case,
                "values": dict(new),
                "method": (text or f"Same as the base case ({a.get('method') or 'base case'})")[:600],
                "rationale": _row_why(blk, case, d) if text else str(a.get("rationale") or ""),
            }
            if d in theirs:
                row["method"] = "Set in the revenue build for this case (analyst input)"
            if text:
                note = str(a.get("outlier_justification") or "").strip()
                row["outlier_justification"] = (
                    f"{note.rstrip('.')}. {row['rationale']}" if note else row["rationale"]
                )
            if was is not None and was.get("outlier_justification") and not text:
                row["outlier_justification"] = was["outlier_justification"]
            derived.append(row)
        derived += [r for d, r in old.items() if d not in rows]  # a driver only this case has
        written_all[case] = {d: dict(v) for d, v in mine.items()}
        if gone:
            released[case] = gone
        if set(held) == set(CASES) and saas_model.is_saas(base) and case == CASES[-1] and not released:
            fixed = saas_model._keep_order(base, [*base_rows, *derived])  # noqa: SLF001
            derived = [r for r in fixed if r.get("case") != "base"]
            for r in derived:
                written_all.setdefault(r["case"], {})[str(r["driver"])] = dict(r.get("values") or {})
    blk["released"] = released
    blk["reported_share"] = round(reported, 4)
    blk["lands"] = periods[min(landing(reported), len(periods) - 1)] if periods else ""
    others = [a for a in out.get("assumptions") or [] if a.get("case", "base") not in held]
    order = {"base": 0, "upside": 1, "downside": 2}
    out["assumptions"] = sorted([*others, *derived], key=lambda a: order.get(a.get("case", "base"), 3))
    sched["case_shocks"] = blk
    if trees is not None:
        rec = trees.get(driver_tree.COMPILED) if isinstance(trees, dict) else None
        for case in held:  # what the trees last wrote for the case is what the risks give now
            if isinstance(rec, dict) and case in rec:
                now = written_all.get(case) or {}
                rec[case] = {d: dict(now[d]) for d in rec[case] if d in now}
        sched["driver_trees"] = trees
    out["schedules"] = sched
    return out


def _apply_trees(
    trees: Any,
    base: dict[str, Any],
    case: str,
    rows: dict[str, dict[str, float]],
    delta: dict[str, float],
    prefer: list[str],
    nodes_all: dict[str, Any],
    periods: list[str],
) -> dict[str, dict[str, float]]:
    """Write the case's node values into the active revenue trees so the Revenue build panel shows what
    the case assumes. Returns {driver: growth} for the trees whose case values the analyst set: those
    segments follow the tree, not the risks."""
    theirs: dict[str, dict[str, float]] = {}
    items = trees.values() if isinstance(trees, dict) else trees
    for t in items:
        if not isinstance(t, dict) or not t.get("target") or not driver_tree.usable(t, base):
            continue
        key = str(t.get("key"))
        rec = (nodes_all.get(case) or {}).get(key) or {}
        inputs = [n for n in t.get("nodes") or [] if n.get("role", "input") == "input"]
        segs = driver_tree.segments_of(t)
        targets = [f"{driver_tree.SEG_PREFIX}{s}" for s in segs] or [driver_tree.TOTAL_TARGET]
        r = driver_tree.run(t, "base", periods)
        if not r.complete:
            continue
        if any(_tree_edited(n, case, rec.get(n["key"])) for n in inputs):
            got = driver_tree.run(t, case, periods)
            g = driver_tree.growth_path(got, t.get("base_label") or "base", periods) if got.complete else None
            if g is not None and len(targets) == 1:
                theirs[targets[0]] = g
            continue
        want: dict[str, float] = {}
        k = 1.0
        for p in periods:
            g0 = _f((rows.get(targets[0]) or rows.get("revenue_growth") or {}).get(p))
            rb = r.revenue.get(p)
            if g0 is None or rb is None or 1 + g0 <= 0:
                break
            k *= (1 + g0 + delta[p]) / (1 + g0)
            want[p] = rb * k
        else:
            vals = _tree_case(t, case, periods, want, prefer)
            if vals is None:
                continue
            for n in inputs:
                n.setdefault("values", {})[case] = vals[n["key"]]
            anchor = t.get("anchor") or {}
            if anchor.get("period") in want:
                anchor.setdefault("revenue", {})[case] = round(want[anchor["period"]], 4)
            nodes_all.setdefault(case, {})[key] = copy.deepcopy(vals)
    return theirs


def _row_why(blk: dict[str, Any], case: str, driver: str) -> str:
    for s in active(blk, case):
        for e in s.get("effects") or []:
            if driver in (e.get("drivers") or []):
                note = f" {e['note']}" if e.get("note") else ""
                basis = BASIS_NAME.get(str(e.get("basis")), "evidence")
                return f"{NAMES[case]}: {s.get('label')}. Size from {basis}: {e.get('source')}.{note}"
    return ""


# ------------------------------------------------------------------ the analyst's edits
def edit(
    blk: dict[str, Any],
    case: str,
    shock_id: str,
    *,
    on: bool | None = None,
    measure: str = "",
    amount: float | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Copy of the block with one risk switched on or off, or one effect's size set by the analyst. The
    evidence stays; the basis becomes the analyst's, with the reason given."""
    out = copy.deepcopy(blk)
    for s in (out.get("cases") or {}).get(case) or []:
        if s.get("id") != shock_id:
            continue
        if on is not None:
            s["on"] = bool(on)
        for e in s.get("effects") or []:
            if measure and e.get("measure") == measure and amount is not None:
                if abs(float(amount) - (_f(e.get("size")) or 0.0)) < 1e-9 and not reason:
                    continue
                if e.get("basis") != ANALYST:
                    e["proposed"] = {k: e.get(k) for k in ("size", "basis", "source")}
                was = e["proposed"]
                e["size"], e["basis"] = round(abs(float(amount)), 6), ANALYST
                e["source"] = (reason.strip().rstrip(".") or "no reason written") + (
                    f" (proposed: {_pp(_f(was.get('size')) or 0.0)}, from "
                    f"{BASIS_NAME.get(str(was.get('basis')), 'evidence')})"
                )
    return out


def take_back(payload: dict[str, Any], case: str) -> dict[str, Any]:
    """Copy of the payload whose hand-edited rows of ``case`` follow the case's risks again."""
    out = copy.deepcopy(payload)
    blk = block(out)
    written = blk.setdefault("written", {}).setdefault(case, {})
    for a in out.get("assumptions") or []:
        if a.get("case") == case:
            written[str(a["driver"])] = dict(a.get("values") or {})
    return out


# ------------------------------------------------------------------ for the later stages
def summary(forecast: dict[str, Any] | None, case: str) -> list[dict[str, Any]]:
    """The case's risks for Stage 5, the report and Excel: ``[{id, label, risk, words, effects: [{label,
    text, size, basis, source, note, measure}]}]``; [] when the case is not built from risks."""
    blk = block(forecast)
    base = ((forecast or {}).get("schedules") or {}).get("base") or {}
    periods = list(base.get("periods") or [])
    reported = _f(blk.get("reported_share")) or 0.0
    out = []
    for s in active(blk, case):
        out.append(
            {
                "id": s.get("id"),
                "label": s.get("label"),
                "risk": s.get("risk"),
                "words": list(s.get("words") or []),
                "effects": [
                    {
                        "measure": e.get("measure"),
                        "label": e.get("label"),
                        "text": effect_text(e, case, periods, reported),
                        "size": e.get("size"),
                        "driver": e.get("driver_label"),
                        "basis": e.get("basis"),
                        "basis_name": BASIS_NAME.get(str(e.get("basis")), "evidence"),
                        "source": e.get("source"),
                        "note": e.get("note") or "",
                    }
                    for e in s.get("effects") or []
                    if _f(e.get("size"))
                ],
            }
        )
    return out


__all__ = [
    "CASES",
    "METHOD",
    "MIN_MOVES",
    "active",
    "apply",
    "block",
    "build",
    "case_values",
    "detach",
    "edit",
    "effect_text",
    "gap_path",
    "resolve",
    "same",
    "size",
    "summary",
    "take_back",
]
