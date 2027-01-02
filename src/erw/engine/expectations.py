"""Price-implied expectations: what a share price (or a price target) needs the business to deliver.

The arithmetic is the shareholder-value model of Rappaport and Mauboussin's *Expectations Investing*
(chapters 2, 3, 5 and 6), written here from the method, not copied from the book:

* value drivers: sales growth, operating profit margin, cash tax rate, the fixed-capital and working-capital
  investment needed per dollar of added sales, the cost of capital, and the forecast period;
* NOPAT = sales x margin x (1 - cash tax rate); free cash flow = NOPAT - investment in the added sales;
* continuing value capitalises the last year's NOPAT (not its free cash flow: investment after the forecast
  period is assumed to earn exactly the cost of capital, so it adds nothing), in one of four ways
  (:class:`Continuing`);
* shareholder value = present value of the forecast-period cash flows + present value of the continuing
  value + non-operating assets - debt and other claims.

Reading a price runs the same sum backwards: hold the drivers and lengthen the forecast period a year at a
time until value per share reaches the price (:func:`implied_period`), or hold the period and solve one
driver (:func:`solve_driver`). Neither has a unique answer: the result says which inputs were held.

Nothing here reads a document, a filing or a price: callers pass numbers and get numbers back. Financial
companies need the equity cash flow method instead; this module is the enterprise method only.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

MAX_YEARS = 30  # the longest forecast period the search tries (the book's range ends at thirty years)
CONTINUING_METHODS = ("perpetuity", "inflation", "partial_inflation", "decline")
CONTINUING_LABEL = {
    "perpetuity": "Perpetuity (profit flat in money terms)",
    "inflation": "Perpetuity with inflation (profit flat in real terms)",
    "partial_inflation": "Perpetuity with partial inflation (some pricing power)",
    "decline": "Perpetuity with decline (shrinking business)",
}


@dataclass(frozen=True)
class Continuing:
    """How profit behaves after the forecast period. ``rate`` is the growth of NOPAT it implies."""

    method: str = "partial_inflation"
    inflation: float = 0.02
    share: float = 0.5  # the part of inflation the company can pass on (partial inflation)
    decline: float = 0.0  # yearly shrinkage as a positive fraction (decline)

    @property
    def rate(self) -> float:
        if self.method == "inflation":
            return self.inflation
        if self.method == "partial_inflation":
            return self.inflation * self.share
        if self.method == "decline":
            return -abs(self.decline)
        return 0.0

    def factor(self, cost_of_capital: float) -> float | None:
        """Continuing value per dollar of final-year NOPAT, at the end of that year. None when the cost of
        capital does not exceed the growth rate (the sum does not converge)."""
        g = self.rate
        if cost_of_capital - g <= 1e-9:
            return None
        return (1 + g) / (cost_of_capital - g)


@dataclass(frozen=True)
class Drivers:
    """The value drivers. ``growth`` and ``margin`` are by forecast year; the last entry repeats for every
    later year, so a single number is a constant driver."""

    sales0: float  # the last reported year's sales
    growth: Sequence[float]
    margin: Sequence[float]
    cash_tax: float
    fixed_rate: float  # (capital spending - depreciation) per dollar of added sales
    wc_rate: float  # added operating working capital per dollar of added sales
    cost_of_capital: float
    base_margin: float | None = None  # the last reported year's margin (value with no forecast period)
    continuing: Continuing = field(default_factory=Continuing)
    nonoperating: float = 0.0  # excess cash and investments
    debt: float = 0.0  # debt, preferred stock, underfunded pensions
    shares: float | None = None

    def growth_in(self, year: int) -> float:
        return _at(self.growth, year)

    def margin_in(self, year: int) -> float:
        return _at(self.margin, year)

    @property
    def investment_rate(self) -> float:
        return self.fixed_rate + self.wc_rate

    @property
    def nopat0(self) -> float:
        m = self.base_margin if self.base_margin is not None else self.margin_in(1)
        return self.sales0 * m * (1 - self.cash_tax)


def _at(seq: Sequence[float], year: int) -> float:
    if not seq:
        raise ValueError("a driver needs at least one value")
    return seq[min(max(year, 1), len(seq)) - 1]


@dataclass(frozen=True)
class Year:
    year: int
    sales: float
    growth: float
    margin: float
    operating_profit: float
    cash_taxes: float
    nopat: float
    fixed_investment: float
    wc_investment: float
    fcf: float
    pv_fcf: float
    cumulative_pv: float
    continuing_value: float  # at the end of this year
    pv_continuing: float
    corporate_value: float  # if the forecast period ended this year
    shareholder_value: float
    per_share: float | None


@dataclass(frozen=True)
class Valuation:
    years: int
    rows: tuple[Year, ...]
    cumulative_pv: float
    pv_continuing: float
    corporate_value: float
    shareholder_value: float
    per_share: float | None


def _per_share(value: float, shares: float | None) -> float | None:
    return value / shares if shares else None


def schedule(d: Drivers, years: int = MAX_YEARS) -> list[Year]:
    """Every year up to ``years``, each with the value the company would have if the forecast period ended
    there. Raises ValueError when the cost of capital does not exceed the continuing growth rate."""
    f = d.continuing.factor(d.cost_of_capital)
    if f is None:
        raise ValueError(
            f"cost of capital {d.cost_of_capital:.2%} must exceed continuing growth {d.continuing.rate:.2%}"
        )
    rows: list[Year] = []
    sales, cum = d.sales0, 0.0
    for n in range(1, years + 1):
        g, m = d.growth_in(n), d.margin_in(n)
        new_sales = sales * (1 + g)
        added = new_sales - sales
        op = new_sales * m
        tax = op * d.cash_tax
        nopat = op - tax
        fixed, wc = added * d.fixed_rate, added * d.wc_rate
        fcf = nopat - fixed - wc
        disc = (1 + d.cost_of_capital) ** n
        pv = fcf / disc
        cum += pv
        cv = nopat * f
        pv_cv = cv / disc
        corp = cum + pv_cv
        sv = corp + d.nonoperating - d.debt
        rows.append(
            Year(
                n,
                new_sales,
                g,
                m,
                op,
                tax,
                nopat,
                fixed,
                wc,
                fcf,
                pv,
                cum,
                cv,
                pv_cv,
                corp,
                sv,
                _per_share(sv, d.shares),
            )
        )
        sales = new_sales
    return rows


def no_growth_value(d: Drivers) -> float:
    """Shareholder value with no forecast period at all: last year's NOPAT capitalised."""
    f = d.continuing.factor(d.cost_of_capital)
    if f is None:
        raise ValueError("cost of capital must exceed continuing growth")
    return d.nopat0 * f + d.nonoperating - d.debt


def value(d: Drivers, years: int) -> Valuation:
    """Shareholder value for a forecast period of ``years`` (0 = :func:`no_growth_value`)."""
    if years <= 0:
        sv = no_growth_value(d)
        corp = sv - d.nonoperating + d.debt
        return Valuation(0, (), 0.0, corp, corp, sv, _per_share(sv, d.shares))
    rows = schedule(d, years)
    last = rows[-1]
    return Valuation(
        years,
        tuple(rows),
        last.cumulative_pv,
        last.pv_continuing,
        last.corporate_value,
        last.shareholder_value,
        last.per_share,
    )


def values_by_period(d: Drivers, max_years: int = MAX_YEARS) -> list[float]:
    """Shareholder value (total, not per share) for forecast periods 0..max_years."""
    return [no_growth_value(d), *[r.shareholder_value for r in schedule(d, max_years)]]


# statuses of a solve
OK = "ok"
BELOW_NO_GROWTH = "below_no_growth"  # the price is under the value with no forecast period
BEYOND_MAX = "beyond_max"  # no forecast period up to the limit reaches the price
NO_SOLUTION = "no_solution"  # a driver solve found no value in its range
NOT_COMPUTABLE = "not_computable"


@dataclass(frozen=True)
class Period:
    """The forecast period a target value implies with the drivers held."""

    status: str
    years: float | None  # fractional, by straight-line interpolation inside the crossing year
    whole_years: int | None  # the first whole year whose value reaches the target
    target: float  # shareholder value looked for (total)
    no_growth: float  # value with no forecast period
    at_max: float  # value at the longest period tried
    max_years: int
    rising: bool  # value rises as the period lengthens (growth creates value)
    note: str = ""


def implied_period(d: Drivers, target_value: float, max_years: int = MAX_YEARS) -> Period:
    """How many years of the held drivers it takes for shareholder value to equal ``target_value`` (total
    value, same units as ``sales0``). The book's market-implied forecast period when the target is the
    market value of the equity."""
    try:
        vals = values_by_period(d, max_years)
    except ValueError as exc:
        return Period(NOT_COMPUTABLE, None, None, target_value, 0.0, 0.0, max_years, False, str(exc))
    v0, vmax = vals[0], vals[-1]
    rising = vmax >= v0
    for n in range(1, len(vals)):
        a, b = vals[n - 1], vals[n]
        if (a - target_value) * (b - target_value) <= 0 and a != b:
            frac = (target_value - a) / (b - a)
            return Period(OK, n - 1 + frac, n, target_value, v0, vmax, max_years, rising)
    if abs(v0 - target_value) < 1e-9:
        return Period(OK, 0.0, 0, target_value, v0, vmax, max_years, rising)
    if rising and target_value < v0:
        note = (
            "The value of last year's profit continued with no further value creation is already above "
            "this price: it implies profit falls, not a number of years of growth."
        )
        return Period(BELOW_NO_GROWTH, None, None, target_value, v0, vmax, max_years, rising, note)
    if not rising and target_value > v0:
        note = (
            "At these drivers growth lowers value (the margin is under the threshold margin), and the "
            "price is above the value with no growth: no forecast period reproduces it."
        )
        return Period(NO_SOLUTION, None, None, target_value, v0, vmax, max_years, rising, note)
    note = (
        f"No forecast period up to {max_years} years reaches this price with the drivers held: "
        "it needs better drivers, not more years."
        if rising
        else f"Value is still above this price after {max_years} years of the held drivers."
    )
    return Period(BEYOND_MAX, None, None, target_value, v0, vmax, max_years, rising, note)


SOLVABLE = ("growth", "margin", "investment")
DRIVER_RANGE = {"growth": (-0.5, 1.0), "margin": (-0.5, 0.95), "investment": (-2.0, 5.0)}


def with_driver(d: Drivers, driver: str, x: float) -> Drivers:
    """``d`` with one driver set to the constant ``x`` for every forecast year. ``investment`` keeps the
    split between fixed and working capital (all fixed when both are zero)."""
    if driver == "growth":
        return replace(d, growth=(x,))
    if driver == "margin":
        return replace(d, margin=(x,))
    if driver == "investment":
        total = d.investment_rate
        share = d.fixed_rate / total if abs(total) > 1e-12 else 1.0
        return replace(d, fixed_rate=x * share, wc_rate=x * (1 - share))
    raise ValueError(f"unknown driver {driver!r}")


@dataclass(frozen=True)
class Solved:
    status: str
    driver: str
    value: float | None
    years: int
    target: float
    low_value: float | None = None  # shareholder value at the bottom of the range tried
    high_value: float | None = None
    note: str = ""


def solve_driver(d: Drivers, driver: str, target_value: float, years: int) -> Solved:
    """The constant level of one driver, over a fixed forecast period, at which shareholder value equals
    ``target_value``. The other drivers are held. No answer inside the range tried is reported as such."""
    lo, hi = DRIVER_RANGE[driver]

    def f(x: float) -> float | None:
        try:
            return value(with_driver(d, driver, x), years).shareholder_value - target_value
        except ValueError:
            return None

    steps = 300
    xs = [lo + (hi - lo) * i / steps for i in range(steps + 1)]
    fs = [f(x) for x in xs]
    if any(v is None for v in fs):
        return Solved(NOT_COMPUTABLE, driver, None, years, target_value, note="cost of capital too low")
    vals = [v for v in fs if v is not None]
    # the crossing nearest today's level of the driver (a driver can cross twice: growth below the
    # threshold margin lowers value)
    now = {"growth": d.growth_in(1), "margin": d.margin_in(1), "investment": d.investment_rate}[driver]
    crossings = [i for i in range(1, len(xs)) if vals[i - 1] * vals[i] <= 0 and vals[i - 1] != vals[i]]
    if not crossings:
        return Solved(
            NO_SOLUTION,
            driver,
            None,
            years,
            target_value,
            vals[0] + target_value,
            vals[-1] + target_value,
            f"No {driver} between {lo:.0%} and {hi:.0%} gives this value over {years} years.",
        )
    i = min(crossings, key=lambda j: abs((xs[j - 1] + xs[j]) / 2 - now))
    a, b = xs[i - 1], xs[i]
    fa = vals[i - 1]
    for _ in range(80):
        mid = (a + b) / 2
        fm = f(mid)
        if fm is None:
            break
        if fa * fm <= 0:
            b = mid
        else:
            a, fa = mid, fm
    return Solved(
        OK, driver, (a + b) / 2, years, target_value, vals[0] + target_value, vals[-1] + target_value
    )


def threshold_margin(d: Drivers, year: int = 1) -> float | None:
    """The operating margin at which the year's sales growth adds no value: below it growth destroys
    value, well above it growth is what matters. For ``year`` 1 the comparison is with last year's NOPAT
    capitalised; later years compare with the year before at the drivers' own margin."""
    f = d.continuing.factor(d.cost_of_capital)
    if f is None:
        return None
    if year <= 1:
        prev_sales, prev_nopat = d.sales0, d.nopat0
    else:
        prev = schedule(d, year - 1)[-1]
        prev_sales, prev_nopat = prev.sales, prev.nopat
    sales = prev_sales * (1 + d.growth_in(year))
    added = sales - prev_sales
    denom = sales * (1 - d.cash_tax) * (1 + f)
    if abs(denom) < 1e-12:
        return None
    return (prev_nopat * f * (1 + d.cost_of_capital) + added * d.investment_rate) / denom


def value_added(d: Drivers, year: int = 1) -> float:
    """Shareholder value added by one more forecast year (year 1: against the no-growth value)."""
    vals = values_by_period(d, year)
    return vals[year] - vals[year - 1]


TRIGGER_LABEL = {"growth": "Sales", "margin": "Operating costs", "investment": "Investment"}


@dataclass(frozen=True)
class Trigger:
    driver: str
    low: float
    high: float
    low_value: float
    high_value: float

    @property
    def spread(self) -> float:
        return abs(self.high_value - self.low_value)


def triggers(d: Drivers, years: int, ranges: dict[str, tuple[float, float]]) -> list[Trigger]:
    """Shareholder value at the low and high end of each driver's plausible range, the widest first. The
    first entry is the turbo trigger: the driver whose plausible range moves value most."""
    out: list[Trigger] = []
    for driver, (lo, hi) in ranges.items():
        if driver not in SOLVABLE:
            continue
        try:
            lv = value(with_driver(d, driver, lo), years).shareholder_value
            hv = value(with_driver(d, driver, hi), years).shareholder_value
        except ValueError:
            continue
        out.append(Trigger(driver, lo, hi, lv, hv))
    return sorted(out, key=lambda t: -t.spread)


def as_dict(obj: Any) -> dict[str, Any]:
    from dataclasses import asdict

    return asdict(obj)
