"""Macro and industry series for a company's industry, each read into one sentence with its source.

The ``data_series`` table of the industry library says which series belong to which industry module
(airlines: jet fuel, passengers, air fares; banks: the yield curve, loan growth; retail: retail sales,
consumer sentiment) and holds a generic macro set for every company. This module reads a series from its
provider (:mod:`erw.ingest.sources`) and turns it into a :class:`Reading`: the current value, the change
from a year earlier, the trend over three months, the series id, the observation date and the URL.

    from erw.ingest.data_series import readings
    found, problems = readings(["airlines"])       # the generic set is always included
    found[0].factor, found[0].short, found[0].url  # "Jet fuel spot price", "$2.10 per gallon (...) ...", url

Nothing is guessed: a series that cannot be read (the provider is down, the id does not exist, the
provider needs a free key that is not set, or there is under a year of history to compare with) gives no
reading and one line in ``problems`` naming the source and the reason. A series lists its providers in
order of preference; the same series republished by FRED is read when the original provider needs a key
that is not set, and the reading names the provider actually used.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Any

from erw.ingest import industry_library as lib
from erw.ingest.sources import KEYS, NAMES, SERIES_PROVIDERS, Http, MissingKey, Series, SourceError, usable

HISTORY_DAYS = 3 * 366  # enough for the year-ago change now and three months before
FLAT_PCT = 0.01  # a level that moved under 1% in three months is flat
FLAT_POINTS = 0.10  # a rate that moved under 0.10 points in three months is flat
STEADY_POINTS = 0.3  # a growth rate within 0.3 points of three months before is steady
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


@dataclass(frozen=True)
class Spec:
    key: str
    factor: str
    label: str
    category: str
    direction: str
    show: str  # level | yoy
    fmt: str
    change: str  # pct | points
    sources: tuple[tuple[str, str], ...]  # (provider, series id) in order of preference
    anchor: str = ""
    definition: str = ""
    max_age_days: int = 0  # how old the latest observation may be; 0 = three steps plus 45 days


@dataclass(frozen=True)
class Reading:
    key: str
    factor: str
    label: str
    category: str
    direction: str
    provider: str
    series_id: str
    value: float  # the latest observation
    date: str  # its ISO date
    period: str  # the date as written: "18 Dec 2026", "Nov 2026", "Q3 2026"
    change_1y: float | None  # vs a year earlier: a fraction (0.05 = +5%), or points for a rate
    change_3m: float | None
    change_unit: str  # pct | points
    trend: str  # rising | falling | flat (level); accelerating | slowing | steady (growth); "" unknown
    short: str  # the reading without the series name
    text: str  # "<label>: <short>"
    url: str
    source: str
    anchor: str = ""
    definition: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _spec(key: str, d: dict[str, Any]) -> Spec:
    return Spec(
        key=key,
        factor=str(d["factor"]),
        label=str(d.get("label") or d["factor"]),
        category=str(d.get("category") or "macro"),
        direction=str(d.get("direction") or ""),
        show=str(d.get("show") or "level"),
        fmt=str(d.get("fmt") or "{v:,.2f}"),
        change=str(d.get("change") or "pct"),
        sources=tuple((str(s["provider"]), str(s["id"])) for s in d.get("sources") or ()),
        anchor=str(d.get("anchor") or ""),
        definition=str(d.get("definition") or ""),
        max_age_days=int(d.get("max_age_days") or 0),
    )


def _table() -> dict[str, Any]:
    return dict(lib._raw().get("data_series") or {})


def spec(key: str) -> Spec | None:
    d = (_table().get("series") or {}).get(key)
    return _spec(key, d) if d else None


def specs_for(module_ids: Sequence[str]) -> list[Spec]:
    """The series of the generic set and of each module, in that order, each once."""
    table = _table()
    series, by_module = table.get("series") or {}, table.get("modules") or {}
    keys: dict[str, None] = {}
    for mid in (lib.GENERIC_ID, *module_ids):
        for k in by_module.get(mid) or ():
            keys.setdefault(str(k), None)
    return [_spec(k, series[k]) for k in keys if k in series]


def company_data(module_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """The per-company sources that apply to any of the modules: {clinical_trials: {...}, ...}."""
    ids = set(module_ids) or {lib.GENERIC_ID}
    table = _table().get("company_data") or {}
    return {k: dict(v) for k, v in table.items() if ids & set(v.get("modules") or ())}


# ------------------------------------------------------------------ reading a series
def _at(series: Series, target: date, tolerance: int) -> float | None:
    """The observation nearest ``target``, within ``tolerance`` days."""
    best: tuple[int, float] | None = None
    for o in series.obs:
        gap = abs((date.fromisoformat(o.date) - target).days)
        if gap <= tolerance and (best is None or gap < best[0]):
            best = (gap, o.value)
    return best[1] if best else None


def _step_days(series: Series) -> int:
    """Typical days between observations (from the last few)."""
    dates = [date.fromisoformat(o.date) for o in series.obs[-6:]]
    gaps = sorted((b - a).days for a, b in zip(dates, dates[1:], strict=False))
    return gaps[len(gaps) // 2] if gaps else 1


def _fresh(series: Series, today: date, max_age_days: int = 0) -> None:
    """Refuse a series whose latest observation is too old to show as the current value (a provider's
    copy that stopped updating): older than three of its own steps plus 45 days for publication lag,
    or than the series' own ``max_age_days`` (a statistic published months in arrears)."""
    last = date.fromisoformat(series.obs[-1].date)
    limit = max_age_days or 3 * _step_days(series) + 45
    if (today - last).days > limit:
        raise SourceError(
            f"the latest observation is from {last.isoformat()}, more than {limit} days ago: too old to "
            "show as the current value"
        )


def _period(d: date, step: int) -> str:
    if step > 45:
        return f"Q{(d.month - 1) // 3 + 1} {d.year}"
    if step > 10:
        return f"{MONTHS[d.month - 1]} {d.year}"
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def _moved(delta: float, unit: str) -> str:
    """ "up 5.0%" / "down 0.25 points" / "unchanged"."""
    if unit == "points":
        return (
            "unchanged" if abs(delta) < 0.005 else f"{'up' if delta > 0 else 'down'} {abs(delta):.2f} points"
        )
    return "unchanged" if abs(delta) < 0.0005 else f"{'up' if delta > 0 else 'down'} {abs(delta):.1%}"


def _change(now: float, then: float | None, unit: str) -> float | None:
    if then is None:
        return None
    if unit == "points":
        return now - then
    return now / then - 1 if then > 0 else None


def reading_of(sp: Spec, series: Series) -> Reading:
    """One series as a reading. Raises SourceError when a growth series has under a year of history."""
    last = series.obs[-1]
    d = date.fromisoformat(last.date)
    step = _step_days(series)
    tol = 50 if step > 45 else 20
    year_ago, three_m = d - timedelta(days=365), d - timedelta(days=91)
    c1 = _change(last.value, _at(series, year_ago, tol), sp.change)
    c3 = _change(last.value, _at(series, three_m, tol), sp.change)
    period = _period(d, step)
    level = sp.fmt.format(v=last.value)
    if sp.show == "yoy":
        if c1 is None:
            raise SourceError(
                f"{series.series_id} has no observation a year before {last.date} to compare with"
            )
        before = _at(series, three_m, tol)
        before_base = _at(series, three_m - timedelta(days=365), tol)
        prior = before / before_base - 1 if before and before_base and before_base > 0 else None
        trend = ""
        if prior is not None:
            gap = (c1 - prior) * 100
            trend = "steady" if abs(gap) < STEADY_POINTS else "accelerating" if gap > 0 else "slowing"
        short = f"{_moved(c1, 'pct')} from a year earlier ({period}: {level})"
        if trend and prior is not None:
            short += f", against {prior:+.1%} three months before"
    else:
        flat = FLAT_POINTS if sp.change == "points" else FLAT_PCT
        trend = "" if c3 is None else "flat" if abs(c3) < flat else "rising" if c3 > 0 else "falling"
        when = f"week of {period}" if 5 < step <= 10 else period
        short = f"{level} ({when})"
        if c1 is not None:
            short += f", {_moved(c1, sp.change)} from a year earlier"
        if trend:
            short += f"; {trend} over three months"
    return Reading(
        key=sp.key,
        factor=sp.factor,
        label=sp.label,
        category=sp.category,
        direction=sp.direction,
        provider=series.provider,
        series_id=series.series_id,
        value=last.value,
        date=last.date,
        period=period,
        change_1y=c1,
        change_3m=c3,
        change_unit="pct" if sp.show == "yoy" else sp.change,
        trend=trend,
        short=short,
        text=f"{sp.label}: {short}",
        url=series.url,
        source=series.source,
        anchor=sp.anchor,
        definition=sp.definition,
    )


def read(sp: Spec, http: Http, today: date | None = None, down: dict[str, str] | None = None) -> Reading:
    """Read a series from its first usable provider. Raises SourceError (MissingKey when every provider
    of the series needs a key that is not set); when a usable provider fails, the next one is tried and
    the error names each that failed.

    ``down`` (provider -> error) is shared across the series of one run: a provider that could not be
    connected to is not asked again for the next series, so an outage costs one wait, not one per series."""
    today = today or date.today()
    start = today - timedelta(days=HISTORY_DAYS)
    errors: list[str] = []
    keyless_tried = False
    for provider, series_id in sp.sources:
        name = NAMES.get(provider, provider)
        if not usable(provider):
            var, where, _ = KEYS[provider]
            errors.append(f"{name} needs a free API key ({var}; sign up at {where})")
            continue
        keyless_tried = True
        if down is not None and provider in down:
            errors.append(f"{name} series {series_id}: not asked, {name} did not answer earlier in this run")
            continue
        try:
            series = SERIES_PROVIDERS[provider](series_id, start, http)
            _fresh(series, today, sp.max_age_days)
            return reading_of(sp, series)
        except SourceError as exc:
            errors.append(f"{name} series {series_id}: {exc}")
            if down is not None and str(exc).startswith("could not connect"):
                down[provider] = str(exc)
    kind = SourceError if keyless_tried else MissingKey
    raise kind("; ".join(errors) or "no provider is listed for the series")


def readings(
    module_ids: Sequence[str], http: Http | None = None, today: date | None = None
) -> tuple[list[Reading], list[str]]:
    """The readings for the generic set and the modules, and one line per series that could not be read."""
    from erw.ingest.sources import default_http

    http = http or default_http()
    found: list[Reading] = []
    problems: list[str] = []
    down: dict[str, str] = {}
    for sp in specs_for(module_ids):
        try:
            found.append(read(sp, http, today, down))
        except SourceError as exc:
            problems.append(f"{sp.factor}: not read ({exc}).")
    return found, problems


__all__ = ["Reading", "Spec", "company_data", "read", "reading_of", "readings", "spec", "specs_for"]
