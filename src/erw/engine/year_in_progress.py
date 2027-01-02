"""The profit of a year in progress: reported quarters plus an estimate for the rest of the year.

``erw.engine.quarters`` sets the first forecast year's *revenue* from the quarters already reported. This
module does the same for what is below it, for a company on the general model: margins, interest and other
items, tax, net income, shares and EPS. Before it, those came from an annual average applied to the whole
year, so the quarters still to come had to absorb the difference (rehearsal: Delta's last quarter needed
EPS of $3.93 after $1.15 in the one before).

**The rule for a quarter still to come.** Its margin is a *level* plus a *season*:

* level: the median of the latest four quarters' margins, each with its season taken out. A median, so a
  quarter with a one-off (a charge, a gain) is not carried into the rest of the year. The one-off stays in
  the year's total, because it was reported, and the quarter is named for the analyst;
* season: how far that quarter stood from its year's margin in *both* of the last two years, the smaller of
  the two, zero when they disagree in sign. A holiday quarter repeats; a one-off in last year's fourth
  quarter does not. With only one full year of quarters, half of that year's distance, and the text says so.

It was chosen on SEC history (51 companies, 2016-2025, docs/year-in-progress.md) against holding the annual
average, the latest quarter, the year to date, or last year's quarter plus this year's change; the last of
these, the obvious one, was among the least accurate.

Company guidance wins where it is on the reported (GAAP) basis. Guidance on another basis, or whose basis
the release does not state, never sets a reported figure: it is shown beside ours.

Nothing is estimated for a line whose quarters are not all reported: it is listed in ``missing`` and its
drivers keep the annual default. The module only needs rows of Stage 3 facts and names of lines, so an
industry template can call :func:`lines`, :func:`rest_of_year` and :func:`estimate` for its own build.
"""

from __future__ import annotations

import copy
from statistics import median
from typing import Any

from erw.engine import model3, quarters

METHOD = "Year in progress"  # method prefix of the rows this module sets
RECORD = "year_in_progress_rows"  # schedules: what was written, so an analyst's edit is recognised
SUMMARY = "year_in_progress"  # schedules: the result, for the page, the checks and the report
OTHER = "other_income"
PROFIT, PRETAX, TAX, NI = "operating_income", "pretax_income", "income_tax", "net_income"
INTEREST, SHARES, GROSS = "interest_expense", "diluted_shares", "gross_profit"
LABELS = {
    GROSS: "Gross profit",
    "rd": "R&D",
    "sga": "SG&A",
    PROFIT: "Operating income",
    PRETAX: "Pre-tax income",
    TAX: "Income tax",
    NI: "Net income",
    INTEREST: "Interest expense",
    SHARES: "Diluted shares",
}
MARGINS = (GROSS, "rd", "sga", PROFIT)  # lines read as a % of revenue
ONE_OFF_REL, ONE_OFF_MIN = 0.35, 0.01  # a quarter this far from the level (share of it, points) is named
WIDE = 0.1  # an implied quarter outside the last quarters' range by this share of the range is flagged
TAX_MAX = 0.5  # an effective rate above this, or below zero, is not a rate to apply
RATE_MAX = 0.15


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _prev(q: str, years: int = 1) -> str:
    fy, n = quarters.qkey(q)
    return quarters.qlabel(n, fy - years)


# ------------------------------------------------------------------ reading the quarters
def _split(values: dict[str, float], fy: int) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {"quarters": {}, "prior": {}, "older": {}}
    for q, v in values.items():
        y, n = quarters.qkey(q)
        if y == fy and n < 4:
            out["quarters"][q] = v
        elif y == fy - 1:
            out["prior"][q] = v
        elif y == fy - 2:
            out["older"][q] = v
    return out


def _values(facts: list[dict[str, Any]], key: str, fy_ends: list[str]) -> tuple[dict[str, float], str]:
    """({quarter: value}, why not) for one line; the quarters must be the same measure as the years."""
    rows = quarters.line_facts(facts, key)
    if not rows:
        return {}, "not reported by quarter in Stage 3"
    why = quarters.basis_check(rows, key, fy_ends)
    if why:
        return {}, why
    return {q: float(v["value"]) for q, v in quarters.quarterly(rows, key, fy_ends).items()}, ""


def _shares(facts: list[dict[str, Any]], fy_ends: list[str]) -> dict[str, float]:
    """Diluted shares by reported quarter. Never the derived fourth quarter: averages do not subtract."""
    got = quarters.quarterly(quarters.line_facts(facts, SHARES), SHARES, fy_ends)
    return {q: float(v["value"]) for q, v in got.items() if not v.get("derived")}


def lines(
    facts: list[dict[str, Any]], base: dict[str, Any], fy_ends: list[str], block: dict[str, Any]
) -> dict[str, Any]:
    """``block["profit"]`` for a ``schedules.current_year`` block: each line's quarters for this year, last
    year and the year before, and ``missing`` (line and reason). ``{}`` when no quarter of the year is used
    for revenue either, or for a template that sets its own year."""
    if (
        not block.get("apply")
        or not block.get("quarters")
        or base.get("template") not in (None, "", "retail")
    ):
        return {}
    fy = int(str(block["fy"])[2:6])
    done = sorted(block["quarters"], key=quarters.qkey)
    missing: list[str] = []
    out: dict[str, dict[str, dict[str, float]]] = {}
    revenue, _ = _values(facts, "revenue", fy_ends)
    out["revenue"] = _split(revenue, fy)
    for key in (GROSS, "rd", "sga", PROFIT, PRETAX, TAX, NI, INTEREST):
        if _f(base.get(key)) is None:
            continue  # not a line of this company: nothing is missing
        values, why = _values(facts, key, fy_ends)
        if not values and key == GROSS:
            cost, why_cost = _values(facts, "cogs", fy_ends)
            values = {q: revenue[q] - v for q, v in cost.items() if q in revenue}
            why = why if not values else ""
            why = why or why_cost if not values else ""
        if key == PROFIT and not values and _derived_ebit(base):
            # the same EBIT Stage 4 derives for the years: pre-tax income with interest added back
            pre, a = _values(facts, PRETAX, fy_ends)
            interest, b = _values(facts, INTEREST, fy_ends)
            values = {q: v + interest[q] for q, v in pre.items() if q in interest}
            why = "" if values else (a or b)
        if key == PRETAX and values:
            values = _with_pretax(values, facts, base, fy_ends)
        if not why:
            gap = [q for q in done if q not in values]
            why = f"not reported for {', '.join(gap)}" if gap else ""
        if why:
            missing.append(f"{LABELS[key]} ({why})")
            continue
        out[key] = _split(values, fy)
    shares = {q: v for q, v in _shares(facts, fy_ends).items() if quarters.qkey(q)[0] in (fy, fy - 1)}
    now = {q: v for q, v in shares.items() if q in done}
    last = _f(base.get(SHARES))
    if last:
        if len(now) < len(done):
            missing.append(f"{LABELS[SHARES]} (not reported for every quarter so far)")
        elif any(not 0.5 < v / last < 2 for v in now.values()):
            missing.append(
                f"{LABELS[SHARES]} (this year's counts are on another share basis than last year's)"
            )
        else:
            out[SHARES] = _split(shares, fy)
    if PROFIT not in out:
        return {"lines": {}, "missing": missing, "apply": False} if missing else {}
    return {"lines": out, "missing": missing, "apply": True}


def _with_pretax(
    values: dict[str, float], facts: list[dict[str, Any]], base: dict[str, Any], fy_ends: list[str]
) -> dict[str, float]:
    """``values`` with the quarters whose pre-tax line is not filed under a tag we read filled with net income
    plus tax. Only for a company where the two are the same in the base year and in every quarter that has
    all three lines (nothing goes to minority holders or discontinued businesses)."""
    tax, ni = (_values(facts, k, fy_ends)[0] for k in (TAX, NI))
    year = [v for k in (PRETAX, TAX, NI) if (v := _f(base.get(k))) is not None]
    known = [(v, tax[q], ni[q]) for q, v in values.items() if q in tax and q in ni]
    if len(year) < 3 or not known:
        return values
    if any(abs(a - b - c) > 0.002 * abs(a) for a, b, c in [(year[0], year[1], year[2]), *known]):
        return values
    return {**{q: v + tax[q] for q, v in ni.items() if q in tax}, **values}


def _derived_ebit(base: dict[str, Any]) -> bool:
    from erw.engine.history import EBIT_SOURCE

    return str((base.get("sources") or {}).get(PROFIT) or "") == EBIT_SOURCE


# ------------------------------------------------------------------ the rest of the year
def _ratios(num: dict[str, float], den: dict[str, float]) -> dict[str, float]:
    return {q: v / den[q] for q, v in num.items() if den.get(q, 0.0) > 0}


def _year_gap(num: dict[str, float], den: dict[str, float]) -> dict[int, float]:
    """Each quarter's ratio less the year's, for a year with all four quarters; else {}."""
    r = _ratios(num, den)
    if len(r) < 4:
        return {}
    whole = sum(num[q] for q in r) / sum(den[q] for q in r)
    return {quarters.qkey(q)[1]: v - whole for q, v in r.items()}


def season(line: dict[str, Any], revenue: dict[str, Any]) -> tuple[dict[int, float], str]:
    """({quarter number: distance from the year's margin}, how) from the last two full years."""
    one = _year_gap(line.get("prior") or {}, revenue.get("prior") or {})
    two = _year_gap(line.get("older") or {}, revenue.get("older") or {})
    if one and two:
        out = {
            n: (min(a, two[n], key=abs) if a * two[n] > 0 else 0.0) for n, a in one.items()
        }  # what both years show
        return out, "the seasonal pattern the last two years share"
    if one:
        return {n: a / 2 for n, a in one.items()}, (
            "half of last year's seasonal pattern (only one full year of quarters to read it from)"
        )
    return {}, ""


def rest_of_year(
    line: dict[str, Any], revenue: dict[str, Any], remaining: list[str]
) -> dict[str, Any] | None:
    """The ratio to revenue of each quarter still to come (module text), with the level, the season and the
    reported quarters that stand apart. None without last year's four quarters: a season cannot be told from
    a trend, so nothing is estimated."""
    gap, how = season(line, revenue)
    if not gap or not remaining:
        return None
    this = _ratios(line.get("quarters") or {}, revenue.get("quarters") or {})
    last = _ratios(line.get("prior") or {}, revenue.get("prior") or {})
    done = {quarters.qkey(q)[1] for q in this}
    four = {**this, **{q: v for q, v in last.items() if quarters.qkey(q)[1] not in done}}
    flat = {q: v - gap[quarters.qkey(q)[1]] for q, v in four.items()}
    level = median(flat.values())
    limit = max(ONE_OFF_REL * abs(level), ONE_OFF_MIN)
    apart = [
        {"quarter": q, "ratio": four[q], "gap": round(v - level, 6)}
        for q, v in sorted(flat.items(), key=lambda kv: quarters.qkey(kv[0]))
        if abs(v - level) > limit
    ]
    return {
        "rest": {q: level + gap[quarters.qkey(q)[1]] for q in remaining},
        "level": round(level, 6),
        "season": {q: round(gap[quarters.qkey(q)[1]], 6) for q in remaining},
        "how": f"the median margin of the latest four quarters ({level:.1%}) with {how}",
        "apart": apart,
    }


def _median4(line: dict[str, Any]) -> float | None:
    """The median of the latest four quarters of an amount or a rate that has no season."""
    vals = {**(line.get("prior") or {}), **(line.get("quarters") or {})}
    keys = sorted(vals, key=quarters.qkey)[-4:]
    return median(vals[q] for q in keys) if len(keys) == 4 else None


def _combine(a: dict[str, Any], b: dict[str, Any], op: Any) -> dict[str, dict[str, float]]:
    return {
        part: {
            q: op(v, (b.get(part) or {})[q])
            for q, v in (a.get(part) or {}).items()
            if q in (b.get(part) or {})
        }
        for part in ("quarters", "prior", "older")
    }


def guided(guidance: list[dict[str, Any]] | None, metric: str, period: str) -> dict[str, Any] | None:
    """The latest accepted guidance for a metric and period: {mid, low, high, basis, source}."""
    rows = [
        g
        for g in guidance or []
        if g.get("metric") == metric
        and str(g.get("period") or "").replace(" ", "") == period.replace(" ", "")
        and (_f(g.get("value")) is not None or None not in (_f(g.get("low")), _f(g.get("high"))))
    ]
    if not rows:
        return None
    g = max(rows, key=lambda r: str(r.get("report_date") or ""))
    lo, hi, mid = _f(g.get("low")), _f(g.get("high")), _f(g.get("value"))
    mid = mid if mid is not None else (lo + hi) / 2  # type: ignore[operator]
    return {
        "mid": mid,
        "low": lo if lo is not None else mid,
        "high": hi if hi is not None else mid,
        "basis": str(g.get("basis") or ""),
        "source": g.get("cited_by") or g.get("doc_title") or "accepted guidance",
    }


def _pct_range(g: dict[str, Any]) -> str:
    return f"{g['low']:.1%}-{g['high']:.1%}" if g["high"] - g["low"] > 1e-9 else f"{g['mid']:.1%}"


def estimate(
    profit: dict[str, Any], year: dict[str, Any], guidance: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    """The year's profit lines. ``year``: :func:`quarters.estimate` for revenue. Returns ``{"lines": {key:
    {ytd, rest {quarter: amount}, total, how, apart}}, "used": [...]}``; a line that cannot be estimated is in
    ``not_set`` with the reason. None when the operating margin cannot be."""
    got = profit.get("lines") or {}
    remaining = {q: float(v) for q, v in (year.get("remaining") or {}).items()}
    if not profit.get("apply") or PROFIT not in got or not remaining or not year.get("done"):
        return None
    rev = got["revenue"]
    fy = str(year["fy"])
    qs = list(remaining)
    out: dict[str, dict[str, Any]] = {}
    not_set: list[str] = []
    for key in MARGINS:
        if key not in got:
            continue
        r = rest_of_year(got[key], rev, qs)
        if r is None:
            not_set.append(f"{LABELS[key]} (last year's four quarters are not all reported)")
            continue
        rest = {q: r["rest"][q] * remaining[q] for q in qs}
        how = r["how"]
        ytd = sum(got[key]["quarters"].values())
        if key in (PROFIT, GROSS):
            metric = "operating_margin" if key == PROFIT else "gross_margin"
            whole = guided(guidance, metric, fy)
            if whole and whole["basis"] == "gaap":
                left = whole["mid"] * float(year["total"]) - ytd
                rest = {q: left * v / sum(remaining.values()) for q, v in remaining.items()}
                how = f"{fy} guidance {_pct_range(whole)} ({whole['source']}) less the year to date"
            else:
                for q in qs:
                    g = guided(guidance, metric, q)
                    if g and g["basis"] == "gaap":
                        rest[q] = g["mid"] * remaining[q]
                        how = f"{q} guidance {_pct_range(g)} ({g['source']})"
        out[key] = {
            "ytd": ytd,
            "rest": rest,
            "total": ytd + sum(rest.values()),
            "how": how,
            "apart": r["apart"],
        }
    if PROFIT not in out:
        return None
    _below(got, out, qs, fy, guidance, not_set)
    if SHARES in got:
        now = got[SHARES]["quarters"]
        latest = now[max(now, key=quarters.qkey)]
        out[SHARES] = {
            "ytd": sum(now.values()) / len(now),
            "rest": dict.fromkeys(qs, latest),
            "total": (sum(now.values()) + latest * len(qs)) / (len(now) + len(qs)),
            "how": "the latest quarter's diluted count for the rest of the year",
            "apart": [],
        }
    return {"lines": out, "not_set": not_set, "fy": fy, "period": year.get("period"), "quarters": qs}


def _below(
    got: dict[str, Any],
    out: dict[str, dict[str, Any]],
    qs: list[str],
    fy: str,
    guidance: list[dict[str, Any]] | None,
    not_set: list[str],
) -> None:
    """Interest and other items, tax and net income, all or none: part of them is not a net income."""
    need = [k for k in (PRETAX, TAX, NI) if k not in got]
    if INTEREST in got and (m := _median4(got[INTEREST])) is not None:
        ytd = sum(got[INTEREST]["quarters"].values())
        out[INTEREST] = _amount(ytd, dict.fromkeys(qs, m))
    if need:
        not_set.append("Net income (" + ", ".join(LABELS[k].lower() for k in need) + " not read by quarter)")
        return
    gap = _combine(got[PRETAX], got[PROFIT], lambda a, b: a - b)
    after = _combine(got[PRETAX], got[TAX], lambda a, b: a - b)
    leak = _combine(got[NI], after, lambda a, b: a - b)
    rates = {
        part: {
            q: v / got[PRETAX][part][q]
            for q, v in got[TAX][part].items()
            if got[PRETAX][part].get(q, 0.0) > 0 and 0 <= v / got[PRETAX][part][q] <= TAX_MAX
        }
        for part in ("quarters", "prior")
    }
    other, outside = _median4(gap), _median4(leak)
    usable = list({**rates["prior"], **rates["quarters"]}.items())
    recent = [v for _, v in sorted(usable, key=lambda kv: quarters.qkey(kv[0]))[-4:]]
    if other is None or outside is None or not recent:
        not_set.append("Net income (the latest four quarters of pre-tax income and tax are not all reported)")
        return
    rate, how_tax = median(recent), "the median tax rate of the latest quarters"
    g = guided(guidance, "tax_rate", fy)
    op = out[PROFIT]["rest"]
    pre = {q: op[q] + other for q in qs}
    ytd_pre, ytd_tax = (sum(got[k]["quarters"].values()) for k in (PRETAX, TAX))
    if g and g["basis"] == "gaap" and sum(pre.values()) > 0:
        rate = (g["mid"] * (ytd_pre + sum(pre.values())) - ytd_tax) / sum(pre.values())
        how_tax = f"{fy} guidance {_pct_range(g)} ({g['source']}) for the year"
    tax = {q: max(v, 0.0) * rate for q, v in pre.items()}
    out[PRETAX] = _amount(
        ytd_pre,
        pre,
        f"operating income and {other:,.0f} a quarter of interest and other items, the median of "
        "the latest four quarters",
    )
    out[TAX] = _amount(ytd_tax, tax, f"{how_tax} ({rate:.1%})")
    out[NI] = _amount(
        sum(got[NI]["quarters"].values()),
        {q: pre[q] - tax[q] + outside for q in qs},
        "pre-tax income less tax"
        + (
            f" and {-outside:,.0f} a quarter for minority interests and the like"
            if abs(outside) > 0.5
            else ""
        ),
    )


def _amount(ytd: float, rest: dict[str, float], how: str = "") -> dict[str, Any]:
    how = how or "the median of the latest four quarters"
    return {"ytd": ytd, "rest": rest, "total": ytd + sum(rest.values()), "how": how, "apart": []}


# ------------------------------------------------------------------ into the drivers
Target = dict[str, tuple[float, str]]  # driver -> (first-year value, how)


def targets(
    base: dict[str, Any], rows: dict[str, dict[str, float]], est: dict[str, Any], total: float, settings: Any
) -> Target:
    """The base case's first-year driver values that make the model give ``est`` on revenue of ``total``."""
    p = base["periods"][0]
    got = est["lines"]
    out: Target = {}
    d = {k: dict(v) for k, v in rows.items()}

    def put(driver: str, value: float, how: str) -> None:
        out[driver] = (round(value, 8), how)
        d.setdefault(driver, {})[p] = out[driver][0]

    def text(key: str) -> str:
        e = got[key]
        return (
            f"{LABELS[key].lower()} {e['ytd']:,.0f} so far + {sum(e['rest'].values()):,.0f} from {e['how']}"
        )

    margin = got[PROFIT]["total"] / total
    if "gross_margin" in d:
        for key, driver in ((GROSS, "gross_margin"), ("rd", "rd_pct"), ("sga", "sga_pct")):
            if key in got and driver in d:
                put(driver, got[key]["total"] / total, text(key))
        left = d["gross_margin"].get(p, 0.0) - margin
        if "rd_pct" in d or "sga_pct" in d:
            rest = left - d.get("rd_pct", {}).get(p, 0.0) - d.get("sga_pct", {}).get(p, 0.0)
            put("other_opex_pct", rest, f"what is left of the costs for {text(PROFIT)}")
        else:
            put("opex_pct", left, text(PROFIT))
    else:
        put("ebit_margin", margin, text(PROFIT))
    debt = model3.opening(base)["debt"]
    if INTEREST in got and debt > 0 and "debt_rate" in d and not base.get("interest_in_operations"):
        rate = got[INTEREST]["total"] / debt
        if 0 <= rate <= RATE_MAX:
            put("debt_rate", rate, f"{text(INTEREST)}, over opening debt of {debt:,.0f}")
    if NI not in got:
        return out
    pre, tax, ni = (got[k]["total"] for k in (PRETAX, TAX, NI))
    if pre > 0 and 0 <= tax / pre <= TAX_MAX:
        put("tax_rate", tax / pre, text(TAX))
    rate = d.get("tax_rate", {}).get(p, 0.0)
    want = ni / (1 - rate) if ni > 0 else ni  # the model's pre-tax income that leaves this net income
    d[OTHER] = {p: 0.0}
    first = model3.project({**base, "periods": [p]}, d, settings)["income_statement"]
    put(
        OTHER,
        want - first[PRETAX][1],
        f"what net income of {ni:,.0f} needs beside operating income, interest and tax: {text(NI)}",
    )
    if SHARES in got:
        s0 = _f(base.get("basic_shares")) or _f(base.get(SHARES))
        st = model3.project({**base, "periods": [p]}, d, settings)
        bought = -float((st["schedules"]["shares"].get("repurchased") or [0, 0])[1] or 0.0)
        if s0 and "dilution_pct" in d:
            close = 2 * got[SHARES]["total"] - s0  # the model's year is the average of opening and closing
            put(
                "dilution_pct",
                (close + bought) / s0 - 1,
                f"an average of {got[SHARES]['total']:,.1f}m diluted shares in the year, from "
                f"{got[SHARES]['how']} (after the buybacks above; below zero when the company bought more)",
            )
    return out


def _released(a: dict[str, Any], was: dict[str, Any] | None, tree: dict[str, Any] | None, p: str) -> bool:
    """The analyst set this row's first year: theirs is kept."""
    now = _f((a.get("values") or {}).get(p))
    if was is not None and now is not None and abs(now - float(was["value"])) < 1e-7:
        return False
    if tree is not None and now is not None and abs(now - (_f(tree.get(p)) or 0.0)) < 1e-7:
        return False  # the revenue build wrote it again
    return was is not None or str(a.get("method") or "").startswith("Analyst")


def apply(
    payload: dict[str, Any], estimates: dict[str, dict[str, Any]], settings: dict[str, Any]
) -> dict[str, Any]:
    """Copy of a Stage 4 payload with the first forecast year's profit drivers set from the reported quarters
    (``schedules.current_year.profit``). Later years are not touched. Each case keeps its distance from the
    base case on the part of the year still to come: what is reported is the same in every case. A first
    year the analyst changed is left as they set it. Switched off (or with the quarters gone), the values
    that stood there before come back. Running it twice changes nothing."""
    from erw.engine import driver_tree

    sched = payload.get("schedules") or {}
    base, block = sched.get("base") or {}, sched.get("current_year") or {}
    profit = block.get("profit") or {}
    record: dict[str, Any] = copy.deepcopy(sched.get(RECORD) or {})
    periods = list(base.get("periods") or [])
    if not periods or (not profit and not record):
        return payload
    p = periods[0]
    if record.get("period") != p:
        record = {}
    year = estimates.get("base")
    on = bool(block.get("apply") and profit.get("apply") and year and year.get("period") == p)
    est = estimate(profit, year, payload.get("guidance_track")) if on and year else None
    assumptions = [dict(a) for a in payload.get("assumptions") or []]
    compiled = copy.deepcopy((sched.get("driver_trees") or {}).get(driver_tree.COMPILED) or {})
    written: dict[str, Any] = {"period": p, "cases": {}}
    cases = list(dict.fromkeys(a.get("case", "base") for a in assumptions))
    released: list[str] = []
    index = {(a.get("case", "base"), a["driver"]): a for a in assumptions}

    def before(case: str, a: dict[str, Any]) -> float | None:
        was = ((record.get("cases") or {}).get(case) or {}).get(a["driver"])
        now = _f((a.get("values") or {}).get(p))
        tree = (compiled.get(case) or {}).get(a["driver"])
        if was and now is not None and abs(now - float(was["value"])) < 1e-7:
            return _f(was.get("before"))
        return now if tree is None or now is None else _f(tree.get(p))

    plain = {
        case: {
            a["driver"]: {**(a.get("values") or {}), **({p: b} if (b := before(case, a)) is not None else {})}
            for a in assumptions
            if a.get("case", "base") == case and a["driver"] != OTHER
        }
        for case in cases
    }
    goal: Target = {}
    if est and year and "base" in plain:
        for key, driver in ((GROSS, "gross_margin"), ("rd", "rd_pct"), ("sga", "sga_pct")):
            if driver not in plain["base"]:
                est["lines"].pop(key, None)  # this build has no such driver: the line sets nothing
        own = plain["base"]
        if base.get("template") == "retail":  # its sales build, as the growth rate the statements read
            from erw.engine import retail_model

            own = retail_model.to_general(base, own)[0]
        goal = targets(base, own, est, float(year["total"]), settings)
    left = 0.0  # the share of the year still to come
    if goal and year:
        left = sum(float(v) for v in year["remaining"].values()) / float(year["total"])
    for case in cases:
        mine = written["cases"].setdefault(case, {})
        old = (record.get("cases") or {}).get(case) or {}
        for driver in dict.fromkeys([*goal, *old]):
            a = index.get((case, driver))
            tree = (compiled.get(case) or {}).get(driver)
            if a is not None and _released(a, old.get(driver), tree, p):
                released.append(driver)
                if driver in old:
                    mine[driver] = old[driver]  # still recognised as the analyst's next time
                continue
            if driver not in goal:  # switched off, or no longer estimated: back to what stood there
                b = _f(old[driver].get("before"))
                if a is not None and driver == OTHER:
                    assumptions = [x for x in assumptions if x is not a]
                elif a is not None and b is not None:
                    a["values"] = {**a["values"], p: b}
                    a["method"] = old[driver].get("method") or a.get("method")
                    a["outlier_justification"] = old[driver].get("justification") or ""
                continue
            value, how = goal[driver]
            b0, b1 = (_f((plain.get(c) or {}).get(driver, {}).get(p)) for c in ("base", case))
            if case != "base" and b0 is not None and b1 is not None and driver != "debt_rate":
                value = round(value + (b1 - b0) * left, 8)
            if a is None:
                if driver != OTHER:
                    continue
                a = {
                    "driver": driver,
                    "case": case,
                    "values": dict.fromkeys(periods, 0.0),
                    "rationale": "Other income and expense of the year in progress; none after it.",
                    "method": "",
                    "evidence_ids": [],
                    "is_outlier": False,
                    "outlier_justification": "",
                }
                assumptions.append(a)
            first_time = driver not in old
            method = a.get("method") or "" if first_time else old[driver].get("method") or ""
            just = (
                a.get("outlier_justification") or "" if first_time else old[driver].get("justification") or ""
            )
            mine[driver] = {"value": value, "before": b1, "method": method, "justification": just}
            a["values"] = {**a["values"], p: value}
            a["method"] = f"{METHOD}: {p} from the reported quarters" + (
                f"; later years: {method}" if method else ""
            )
            now = f"{p}: {how}."
            a["outlier_justification"] = f"{just.rstrip('.')}. {now}" if just else now
            if tree is not None:
                compiled[case][driver] = {**tree, p: value}
    out = {**payload, "assumptions": assumptions}
    new = {k: v for k, v in sched.items() if k not in (RECORD, SUMMARY)}
    if any(written["cases"].values()):
        new[RECORD] = written
    if compiled:
        new["driver_trees"] = {**(sched.get("driver_trees") or {}), driver_tree.COMPILED: compiled}
    if est:
        new[SUMMARY] = {**est, "released": sorted(set(released))}
    out["schedules"] = new
    return out


# ------------------------------------------------------------------ what the forecast leaves for the rest
def implied(schedules: dict[str, Any], statement: dict[str, Any], guidance: Any = None) -> dict[str, Any]:
    """What the base case leaves for the quarters still to come: margin, net income and EPS a quarter, beside
    the latest quarters and the company's guidance, with a flag where it is outside what the company has
    done. It reads the finished forecast, so it also catches an edit, guidance or a switched-off estimate."""
    block = schedules.get("current_year") or {}
    profit = block.get("profit") or {}
    got, p = profit.get("lines") or {}, str(block.get("period") or "")
    cols = list(statement.get("periods") or [])
    if PROFIT not in got or p not in cols:
        return {}
    i, inc = cols.index(p), statement.get("income_statement") or {}
    year = {
        k: _f((inc.get(k) or [None] * (i + 1))[i]) for k in ("revenue", PROFIT, NI, SHARES, "eps_diluted")
    }
    done = sorted(got["revenue"]["quarters"], key=quarters.qkey)
    left = 4 - len(done)
    if left <= 0 or year["revenue"] is None:
        return {}
    fy = int(p[2:6])
    names = [quarters.qlabel(n, fy) for n in range(len(done) + 1, 5)]
    rev_left = year["revenue"] - sum(got["revenue"]["quarters"].values())
    rows: list[dict[str, Any]] = []

    def row(key: str, label: str, unit: str, value: float | None, past: dict[str, float], guide: Any) -> None:
        if value is None or not past:
            return
        recent = {q: past[q] for q in sorted(past, key=quarters.qkey)}
        lo, hi = min(recent.values()), max(recent.values())
        room = max(WIDE * (hi - lo), 0.02 * max(abs(lo), abs(hi)))
        side = "above" if value > hi + room else "below" if value < lo - room else ""
        rows.append(
            {
                "key": key,
                "label": label,
                "unit": unit,
                "value": round(value, 6),
                "latest": list(recent.items())[-1],
                "low": round(lo, 6),
                "high": round(hi, 6),
                "history": recent,
                "side": side,
                "guidance": guide,
            }
        )

    def guide(metric: str) -> dict[str, Any] | None:
        return guided(guidance, metric, names[0]) if left == 1 else None

    def both(key: str) -> dict[str, float]:
        x = got.get(key) or {}
        return {**(x.get("older") or {}), **(x.get("prior") or {}), **(x.get("quarters") or {})}

    if rev_left > 0 and year[PROFIT] is not None:
        value = (year[PROFIT] - sum(got[PROFIT]["quarters"].values())) / rev_left  # type: ignore[operator]
        row(
            "margin",
            "Operating margin",
            "pct",
            value,
            _ratios(both(PROFIT), both("revenue")),
            guide("operating_margin"),
        )
    if NI in got and year[NI] is not None:
        ni_left = year[NI] - sum(got[NI]["quarters"].values())  # type: ignore[operator]
        row("net_income", "Net income a quarter", "usd_m", ni_left / left, both(NI), guide("net_income"))
        counts = both(SHARES)
        latest = counts[max(counts, key=quarters.qkey)] if counts else None
        if latest and year["eps_diluted"] is not None and SHARES in got:
            eps = {
                q: v / (counts.get(q) or latest) for q, v in both(NI).items() if quarters.qkey(q)[0] >= fy - 1
            }
            so_far = sum(eps[q] for q in done)
            row("eps", "EPS a quarter", "usd", (year["eps_diluted"] - so_far) / left, eps, guide("eps"))
    return {"quarters": names, "rows": rows, "fy": block.get("fy"), "period": p}


def switch(payload: dict[str, Any], on: bool) -> dict[str, Any] | None:
    """Copy with the profit estimate on or off; None when there is none or nothing changes."""
    block = (payload.get("schedules") or {}).get("current_year") or {}
    profit = block.get("profit") or {}
    if not profit.get("lines") or bool(profit.get("apply")) == bool(on):
        return None
    out = copy.deepcopy(payload)
    out["schedules"]["current_year"]["profit"]["apply"] = bool(on)
    return out


__all__ = [
    "LABELS",
    "METHOD",
    "RECORD",
    "SUMMARY",
    "apply",
    "estimate",
    "guided",
    "implied",
    "lines",
    "rest_of_year",
    "season",
    "switch",
    "targets",
]
