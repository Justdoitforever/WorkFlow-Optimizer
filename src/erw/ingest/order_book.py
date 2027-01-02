"""Orders and backlog as a filing tags them: the share of the remaining performance obligation (the filed
backlog) the company expects to deliver within a stated number of months.

US GAAP filers disclose "we expect to recognise about X% of this in the next N months" beside the remaining
performance obligation. The percentage is a numeric fact; the period is a duration ("P12M", "P1Y") in the
same context. Both are read from the filing's instance, and a share is returned only when one percentage
and one period stand together for a date: a filing with several timing bands is not summed or guessed.
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

PERCENT = "RevenueRemainingPerformanceObligationPercentage"
PERIOD = "RevenueRemainingPerformanceObligationExpectedTimingOfSatisfactionPeriod1"
_DURATION = re.compile(r"^P(?:(\d+)Y)?(?:(\d+)M)?(?:(\d+)D)?$")


@dataclass(frozen=True)
class Timing:
    end: str  # the balance-sheet date
    share: float  # of the remaining performance obligation
    months: int  # delivered within this many months


def months_of(duration: str) -> int | None:
    """Months in an ISO-8601 duration as filings write it (P12M, P1Y, P365D); None when it is not one."""
    m = _DURATION.match((duration or "").strip().upper())
    if not m or not any(m.groups()):
        return None
    y, mo, d = (int(g) if g else 0 for g in m.groups())
    total = y * 12 + mo + round(d / 30.4)
    return total or None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def timing(instance_xml: bytes) -> list[Timing]:
    """The delivery share of the remaining performance obligation at each date the filing gives exactly one
    percentage with one period. Dates with several bands (or a percentage without a period) are left out."""
    root = ET.parse(io.BytesIO(instance_xml)).getroot()
    ends: dict[str, str] = {}
    for el in root:
        if _local(el.tag) == "context":
            for sub in el.iter():
                if _local(sub.tag) in ("instant", "endDate"):
                    ends[el.get("id", "")] = (sub.text or "").strip()
    shares: dict[str, list[tuple[str, float]]] = {}  # end -> [(context, share)]
    periods: dict[str, int] = {}  # context -> months
    for el in root:
        name, ref = _local(el.tag), el.get("contextRef") or ""
        if ref not in ends:
            continue
        if name == PERCENT:
            try:
                v = float((el.text or "").strip())
            except ValueError:
                continue
            if 0 < v <= 1:
                shares.setdefault(ends[ref], []).append((ref, v))
        elif name == PERIOD:
            mo = months_of(el.text or "")
            if mo:
                periods[ref] = mo
    out: list[Timing] = []
    for end, rows in sorted(shares.items()):
        distinct = {(ref, v) for ref, v in rows}
        if len(distinct) != 1:
            continue
        ref, v = next(iter(distinct))
        if ref in periods:
            out.append(Timing(end, v, periods[ref]))
    return out


__all__ = ["Timing", "months_of", "timing"]
