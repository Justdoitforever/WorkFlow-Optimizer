"""The track record of the forecast method: how far forecasts built this way have been from what was
reported, by years ahead (from the back-test, ``erw.services.backtest``).

An internal check, not research output. Analysts publish base, upside and downside scenarios with a
probability each; they do not print an error band beside a forecast, and neither does this workbench.
The record is used in one place, the Stage 4 reasonableness panel: a table of past misses next to the
run's own cases, and a flag when the cases span less than the method has typically missed by. It changes
no number and is left out of the report and the Excel model.

The record is a file written by ``scripts/backtest.py --track-record`` (``track_record.json`` beside this
module). It measures the forecast agent's unreviewed defaults on the companies and dates it names, so it
is a loose guide for a reviewed model or an unusual company, and it says nothing where its sample is thin
(:data:`MIN_CASES`). No file, or one that cannot be read: no table and no flag, and the panel says so.
"""

from __future__ import annotations

import json
import statistics
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

PATH = Path(__file__).with_name("track_record.json")
VERSION = 1
ALL = "all"
MIN_CASES = 20  # forecasts behind a figure before it is shown
HORIZONS = 5
# metric -> (label, unit, statement line or "" for the margin)
METRICS: dict[str, tuple[str, str]] = {
    "revenue": ("Revenue", "pct"),
    "operating_margin": ("Operating margin", "pts"),
    "operating_income": ("Operating income", "pct"),
    "net_income": ("Net income", "pct"),
}
FLAGGED = ("revenue", "operating_margin")  # the two the cases are built on


def _f(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def miss(metric: str, forecast: Any, actual: Any) -> float | None:
    """How far the reported figure came in from the forecast: a share of the forecast (revenue, income) or
    points of margin. Measured from the forecast, so it compares with a case's distance from base."""
    f, a = _f(forecast), _f(actual)
    if f is None or a is None:
        return None
    if METRICS[metric][1] == "pts":
        return a - f
    return (a / f - 1) if f > 0 else None


def _cell(values: list[float]) -> dict[str, Any]:
    mags = sorted(abs(v) for v in values)
    return {
        "n": len(mags),
        "median": round(statistics.median(mags), 5),
        "p75": round(statistics.quantiles(mags, n=4, method="inclusive")[2], 5) if len(mags) > 1 else None,
        "above": round(sum(v > 0 for v in values) / len(values), 3),
    }


def build(results: Iterable[Mapping[str, Any]], run: str) -> dict[str, Any]:
    """The record from back-test results (``backtest.run`` dicts): per group ("all" and each industry of
    the library), metric and years ahead, the number of forecasts, the median and upper-quartile miss and
    the share where the reported figure was above the forecast. Every count is kept; :func:`cell` decides
    what is enough to show."""
    got: dict[str, dict[str, dict[int, list[float]]]] = {}
    companies: set[str] = set()
    cutoffs: set[str] = set()
    n = 0
    for r in results:
        rows = r.get("scored") or []
        if not rows:
            continue
        n += 1
        companies.add(str(r.get("ticker") or r.get("company") or ""))
        cutoffs.add(str(r.get("cutoff") or ""))
        for row in rows:
            h = int(row.get("horizon") or 0)
            for metric in METRICS:
                c = row.get(metric) or {}
                m = miss(metric, c.get("forecast"), c.get("actual"))
                if m is None or not 1 <= h <= HORIZONS:
                    continue
                for group in (ALL, str(r.get("industry") or "")):
                    if group:
                        got.setdefault(group, {}).setdefault(metric, {}).setdefault(h, []).append(m)
    return {
        "version": VERSION,
        "run": run,
        "companies": len(companies),
        "cutoffs": sorted(cutoffs),
        "forecasts": n,
        "basis": "the forecast agent's own proposals, accepted without review",
        "groups": {
            g: {m: {str(h): _cell(v) for h, v in sorted(hs.items())} for m, hs in ms.items()}
            for g, ms in sorted(got.items())
        },
    }


def read(path: Path) -> tuple[dict[str, Any] | None, str]:
    """(record, "") or (None, why it cannot be used)."""
    if not path.exists():
        return None, "no back-test has been saved as a track record yet"
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, f"the track record file could not be read ({type(e).__name__})"
    if not isinstance(rec, dict) or rec.get("version") != VERSION or not isinstance(rec.get("groups"), dict):
        return None, "the track record file is not in the format this version reads"
    return rec, ""


@lru_cache(maxsize=1)
def shipped() -> tuple[dict[str, Any] | None, str]:
    return read(PATH)


def cell(
    record: Mapping[str, Any], group: str, metric: str, horizon: int
) -> tuple[dict[str, Any] | None, str]:
    """(figures, the group they are from): the industry's own when it has :data:`MIN_CASES` forecasts at
    that distance, else all industries together, else nothing."""
    groups = record.get("groups") or {}
    for g in (group, ALL):
        c = ((groups.get(g) or {}).get(metric) or {}).get(str(horizon)) if g else None
        if c and int(c.get("n") or 0) >= MIN_CASES and _f(c.get("median")) is not None:
            return dict(c), g
    return None, ""


def _line(st: Mapping[str, Any], metric: str) -> list[float | None]:
    inc = st.get("income_statement") or {}
    if metric != "operating_margin":
        return [_f(v) for v in inc.get(metric) or []]
    rev, oi = inc.get("revenue") or [], inc.get("operating_income") or []
    return [
        (o / r if (o := _f(b)) is not None and (r := _f(a)) else None) for a, b in zip(rev, oi, strict=False)
    ]


def compare(forecast: Mapping[str, Any] | None, record: Mapping[str, Any], group: str = "") -> dict[str, Any]:
    """The run's cases next to the record: ``{rows: [{metric, label, unit, years: [{period, horizon,
    median, p75, n, from, down, up, half}]}], sample, group}``. ``down`` / ``up``: the case's distance from
    the base case in that year, in the unit of :func:`miss`; ``half``: half the distance between them.
    A year the record has no figure for, or a case that is not there, is left empty, never filled in."""
    st = (forecast or {}).get("statements") or {}
    base = st.get("base") or {}
    periods = [str(p) for p in (base.get("periods") or [])][1:]
    rows = []
    used: set[str] = set()
    for metric, (label, unit) in METRICS.items():
        b = _line(base, metric)[1:]
        lines = {c: _line(st.get(c) or {}, metric)[1:] for c in ("downside", "upside")}
        years = []
        for i, period in enumerate(periods[:HORIZONS]):
            c, src = cell(record, group, metric, i + 1)
            gaps: dict[str, float | None] = {}
            for case, vals in lines.items():
                gaps[case] = miss(metric, b[i], vals[i]) if i < len(b) and i < len(vals) else None
            down, up = gaps["downside"], gaps["upside"]
            half = (up - down) / 2 if down is not None and up is not None else None
            if c:
                used.add(src)
            years.append(
                {
                    "period": period,
                    "horizon": i + 1,
                    "median": (c or {}).get("median"),
                    "p75": (c or {}).get("p75"),
                    "n": (c or {}).get("n"),
                    "from": src,
                    "down": down,
                    "up": up,
                    "half": half,
                }
            )
        if any(y["median"] is not None for y in years):
            rows.append({"metric": metric, "label": label, "unit": unit, "years": years})
    return {"rows": rows, "sample": sample(record), "group": group, "used": sorted(used)}


def sample(record: Mapping[str, Any]) -> str:
    """Where the record comes from, in one line."""
    cuts = [str(c)[:4] for c in record.get("cutoffs") or [] if c]
    span = f"{min(cuts)} to {max(cuts)}" if cuts else "dates not recorded"
    return (
        f"Back-test run {record.get('run') or 'on an unrecorded date'}: {record.get('forecasts')} forecasts "
        f"of {record.get('companies')} companies as of year-ends {span}, scored against what was reported "
        f"afterwards. Measured on {record.get('basis') or 'unreviewed forecasts'}."
    )


def fmt(v: float | None, unit: str, signed: bool = False) -> str:
    if v is None:
        return "–"
    s = "+" if signed and v > 0 else ""
    return f"{s}{v * 100:.1f} pts" if unit == "pts" else f"{s}{v * 100:.0f}%"


__all__ = [
    "ALL",
    "FLAGGED",
    "METRICS",
    "MIN_CASES",
    "build",
    "cell",
    "compare",
    "fmt",
    "miss",
    "read",
    "sample",
    "shipped",
]
