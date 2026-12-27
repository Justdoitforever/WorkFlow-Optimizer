"""Benchmark ranges the reasonableness check compares a forecast with (erw.engine.sanity).

One shape for every benchmark, wherever it comes from: the industry (SEC XBRL frames, built by
erw.services.industry_benchmarks when that module is present), the run's Stage 2 peers, or the company's
own history. A benchmark that could not be built carries ``unavailable`` with the reason, and its numbers
are None: the check then reports "benchmark unavailable" and flags nothing, never a guess.

All measures are annual fractions (0.12 = 12%).
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from typing import Any

MEASURES = (
    "revenue_growth",
    "gross_margin",
    "operating_margin",
    "net_margin",
    "capex_pct_revenue",
    "rd_pct_revenue",
    "sm_pct_revenue",
    "sbc_pct_revenue",
)
LABELS = {
    "revenue_growth": "Revenue growth",
    "gross_margin": "Gross margin",
    "operating_margin": "Operating margin",
    "net_margin": "Net margin",
    "capex_pct_revenue": "Capex % of revenue",
    "rd_pct_revenue": "R&D % of revenue",
    "sm_pct_revenue": "Sales & marketing % of revenue",
    "sbc_pct_revenue": "Stock-based compensation % of revenue",
}
MIN_PEERS = 3  # fewer companies than this is not a range


@dataclass(frozen=True)
class BenchmarkRange:
    measure: str
    low: float | None = None  # lower end of the normal range
    median: float | None = None
    high: float | None = None  # upper end of the normal range
    n: int = 0  # companies (or years) behind it
    period: str = ""  # e.g. "FY2025"
    basis: str = ""  # what low / high are, e.g. "lowest to highest of 6 peers"
    source: str = ""  # where the numbers come from, in words the analyst can check
    url: str | None = None
    unavailable: str | None = None  # why there is no benchmark; low / median / high are then None

    @property
    def ok(self) -> bool:
        return self.unavailable is None and self.low is not None and self.high is not None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BenchmarkRange:
        """From a stored or foreign dict (unknown keys ignored, so another module's richer record works)."""
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        known.setdefault("measure", "")
        return cls(**known)


def unavailable(measure: str, reason: str, source: str = "") -> BenchmarkRange:
    return BenchmarkRange(measure=measure, source=source, unavailable=reason)


def _finite(values: Iterable[Any]) -> list[float]:
    out = []
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        f = float(v)
        if f == f and abs(f) != float("inf"):
            out.append(f)
    return out


def percentile(values: list[float], q: float) -> float:
    """Linear-interpolated percentile (q in 0..1) of a non-empty list."""
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    pos = q * (len(xs) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def from_values(
    measure: str,
    values: Iterable[Any],
    *,
    source: str,
    period: str = "",
    what: str = "peers",
    minimum: int = MIN_PEERS,
    url: str | None = None,
) -> BenchmarkRange:
    """The range of a handful of companies: lowest to highest, with the median. Below ``minimum`` values
    there is no range to compare with, and the result says so."""
    given = list(values)
    xs = _finite(given)
    if len(xs) < minimum:
        return unavailable(
            measure,
            f"a figure is held for only {len(xs)} of the {len(given)} {what} (at least {minimum} needed)",
            source,
        )
    return BenchmarkRange(
        measure=measure,
        low=min(xs),
        median=statistics.median(xs),
        high=max(xs),
        n=len(xs),
        period=period,
        basis=f"lowest to highest of {len(xs)} {what}",
        source=source,
        url=url,
    )


def first_available(*candidates: BenchmarkRange | None) -> BenchmarkRange | None:
    """The first benchmark that has numbers; if none has, the first one given (it carries the reason)."""
    given = [c for c in candidates if c is not None]
    for c in given:
        if c.ok:
            return c
    return given[0] if given else None
