"""Which fiscal years have 53 weeks, past and ahead, and what the extra week is worth.

Retailers, restaurants and many manufacturers close their year on a weekday ("the Saturday nearest
January 31", "the last Saturday of August"), so a year is 52 weeks and every fifth or sixth one 53. The
extra week is about 1.9% of sales: read as growth it flatters the long year and then looks like a decline
in the next one. This module says which years are long, so a forecast can take the week out and put it
back where it belongs.

The rule is inferred from the year ends the company has reported, not looked up: the closing weekday must
be the same every year, and one of the two rules in use (nearest to a month's end; last in the month) must
reproduce every reported end. When neither does, or the company closes on a calendar date, no later year
is called long, and the reason is given.
"""

from __future__ import annotations

import calendar
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MIN_ENDS = 3  # year ends needed before a rule is believed


@dataclass(frozen=True)
class Rule:
    kind: str  # "nearest" | "last" | "calendar" | ""
    weekday: int = -1
    month: int = 0  # the month whose end the year closes at
    why: str = ""

    @property
    def text(self) -> str:
        if self.kind == "nearest":
            return f"the {DAYS[self.weekday]} nearest the end of {calendar.month_name[self.month]}"
        if self.kind == "last":
            return f"the last {DAYS[self.weekday]} of {calendar.month_name[self.month]}"
        return "the same calendar date every year" if self.kind == "calendar" else ""


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _end(rule: Rule, year: int) -> date:
    """The year end of ``rule`` for the month end in calendar year ``year``."""
    target = _month_end(year, rule.month)
    back = (target.weekday() - rule.weekday) % 7
    if rule.kind == "last" or back <= 3:
        return target - timedelta(days=back)
    return target + timedelta(days=7 - back)


def _year_of(rule: Rule, end: date) -> int:
    """The calendar year of the month end that ``end`` belongs to (a year end can fall a few days over)."""
    return min(
        (end.year - 1, end.year, end.year + 1), key=lambda y: abs((_month_end(y, rule.month) - end).days)
    )


def infer(fy_ends: Iterable[str]) -> Rule:
    """The year-end rule the reported fiscal year ends follow."""
    ends = sorted({date.fromisoformat(str(e)[:10]) for e in fy_ends})
    if len(ends) < MIN_ENDS:
        return Rule("", why=f"only {len(ends)} fiscal year ends are known, too few to tell the rule")
    last = {calendar.monthrange(e.year, e.month)[1] == e.day for e in ends}
    if last == {True} or len({(e.month, e.day) for e in ends}) == 1:
        return Rule("calendar", month=ends[-1].month)
    days = {e.weekday() for e in ends}
    if len(days) != 1:
        return Rule("", why="the reported years do not end on the same weekday, so no rule was found")
    wd = days.pop()
    fits = []
    for month in sorted({e.month for e in ends} | {(e.month - 2) % 12 + 1 for e in ends}):
        for kind in ("nearest", "last"):
            rule = Rule(kind, wd, month)
            if all(_end(rule, _year_of(rule, e)) == e for e in ends):
                fits.append(rule)
    if len(fits) == 1:
        return fits[0]
    if not fits:
        return Rule("", why="no closing rule in use reproduces every reported year end")
    return Rule("", why="the reported year ends fit more than one closing rule")


def weeks_between(prev: str, end: str) -> int | None:
    """52 or 53 for a year of whole weeks, None for any other length (a calendar year, a transition)."""
    n = (date.fromisoformat(end[:10]) - date.fromisoformat(prev[:10])).days
    return n // 7 if n in (364, 371) else None


@dataclass(frozen=True)
class Calendar:
    rule: Rule
    weeks: dict[str, int]  # reported year end -> 52 / 53, for years of whole weeks
    ahead: tuple[tuple[str, int], ...]  # (year end, weeks) of the forecast years; () when not known

    def long(self, end: str) -> bool:
        return self.weeks.get(end) == 53


def build(fy_ends: Iterable[str], ahead: int = 5) -> Calendar:
    ends = sorted({str(e)[:10] for e in fy_ends})
    weeks = {b: w for a, b in zip(ends, ends[1:], strict=False) if (w := weeks_between(a, b))}
    rule = infer(ends)
    if rule.kind not in ("nearest", "last"):
        return Calendar(rule, weeks, ())
    last = date.fromisoformat(ends[-1])
    y = _year_of(rule, last)
    out = []
    prev = last
    for i in range(1, ahead + 1):
        nxt = _end(rule, y + i)
        out.append((nxt.isoformat(), (nxt - prev).days // 7))
        prev = nxt
    return Calendar(rule, weeks, tuple(out))


def week_share(cal: Calendar, end: str, sales: float | None, disclosed: float | None) -> tuple[float, str]:
    """(the extra week as a share of the year's other 52 weeks, where the number comes from); 0 for a year
    of 52 weeks. The company's own figure when it gave one, else one week in 52."""
    if not cal.long(end):
        return 0.0, ""
    if disclosed and sales and 0.005 < disclosed / (sales - disclosed) < 0.04:
        return disclosed / (sales - disclosed), "the company's figure for the extra week"
    return 1 / 52, "one week in 52 (the company's figure for the extra week was not found)"


__all__ = ["Calendar", "Rule", "build", "infer", "week_share", "weeks_between"]
