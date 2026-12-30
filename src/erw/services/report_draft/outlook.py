"""KPI trends, the near-term outlook and the model's scenario checks, drafted from the approved Stage 4
forecast (gap 1's schedules, read through :mod:`erw.exhibits.outlook`).

* Business: the KPIs that drive the revenue build, with their reported history, our forecast and the
  brokers' figure for the same date; every other approved KPI is listed as context only.
* Financials / estimates: a KPI table (history and forecast) and the near-term outlook: the current
  year's reported quarters against a year earlier, the remaining quarters our year implies against the
  guidance accepted in Stage 4, and the next four quarters against guidance and the brokers. EPS always
  carries its basis (GAAP, non-GAAP or "basis not stated").
* Risks: a scenario check that warns (upside below base, for example) is stated, not hidden.

Missing data is said, and nothing is put in its place: no reported quarters, no guidance, no KPI, a
year-to-date that is a different measure from the annual figures, or broker figures that could not be
read.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from erw.exhibits import outlook as ol
from erw.services.report_draft.writer import (
    ASSUMPTION,
    CONSENSUS,
    FACT,
    GUIDANCE,
    SOURCE,
    Writer,
    join_names,
    money,
    musd,
    pct,
)

if TYPE_CHECKING:
    from erw.services.report_draft.sections import Ctx

sp = ol.short_period


def fmt(v: float | None, unit: str) -> str:
    """A KPI value in its unit; a value whose unit is not known is a plain number (no $ guessed)."""
    if v is None:
        return "n/a"
    if unit == "pct":
        return pct(v)
    if unit in ("usd_m", "musd"):
        return musd(v)
    if unit == "usd":  # revenue per seat mile is a few cents: the cents' decimals are the figure
        return f"${v:.4f}" if 0 < abs(v) < 1 else money(v)
    if abs(v) >= 100:
        return f"{v:,.0f}"
    return f"{v:,.2f}"


def _fc(c: Ctx) -> dict[str, Any]:
    return c.d.forecast or {}


def _lines(c: Ctx) -> list[dict[str, Any]]:
    return list(getattr(c.d, "quarter_lines", None) or [])


def _lines_error(c: Ctx) -> str:
    return str(getattr(c.d, "quarter_lines_error", "") or "")


def _builds(c: Ctx) -> str:
    """How the revenue forecast is built, in words: "Stage 4 builds for A and B (growth rates)"."""
    from erw.engine import driver_tree as dt

    names: list[str] = []
    hows: list[str] = []
    for t in dt.trees_of(_fc(c)):
        if not t.get("active", True):
            continue
        if t.get("label"):
            names.append(str(t["label"]))
        pat = str(t.get("pattern") or "")
        how = "growth rates" if pat == "growth" else (dt.PATTERNS[pat].label if pat in dt.PATTERNS else pat)
        if how and how.lower() not in [h.lower() for h in hows]:
            hows.append(how if how[:3].isupper() else how[0].lower() + how[1:])
    if not names:  # no driver tree: the words the business section uses, from the same model
        from erw.services.report_draft import build

        return build.revenue_build(_fc(c)) or "the growth rates in Stage 4"
    return f"the Stage 4 builds for {join_names(names[:4])}" + (f" ({', '.join(hows)})" if hows else "")


def _previous(k: ol.Kpi) -> tuple[str, float] | None:
    """The reported value before the latest one, of the same kind of period (a quarter for a quarter)."""
    p, _ = k.history[-1]
    quarterly = p.startswith("Q")
    for q, v in reversed(k.history[:-1]):
        if q.startswith("Q") == quarterly:
            return q, v
    return None


def vs(ours: float, ref: float) -> str:
    """ "in line with" (within 0.05%), else "+1.2% against"."""
    gap = ours / ref - 1
    return "in line with" if abs(gap) < 0.0005 else f"{pct(gap, 1, sign=True)} against"


def _gtext(g: dict[str, Any] | None) -> str:
    """Guidance in USD millions: its range, else its midpoint."""
    if not g:
        return ""
    lo, hi, mid = ol._f(g.get("low")), ol._f(g.get("high")), ol._f(g.get("mid"))
    if lo is not None and hi is not None:
        return span(lo, hi)
    return musd(mid if mid is not None else lo)


def span(lo: float, hi: float) -> str:
    """A range in USD millions that never prints as "$26.6bn to $26.6bn"."""
    if abs(hi - lo) < 1e-6:
        return musd(lo)
    a, b = musd(lo), musd(hi)
    return f"{a} to {b}" if a != b else f"${lo:,.0f}m to ${hi:,.0f}m"


# ------------------------------------------------------------------ business: the KPIs
def _named(ks: list[ol.Kpi] | None) -> tuple[list[ol.Kpi] | None, list[str]]:
    """(the KPIs whose label is a name, the labels that are not): a label lifted from the middle of a
    sentence ("inherently variable at our customers' discretion", "As of October") is never printed as a
    key metric (erw.ingest.name_check). The second list goes into a note, so the analyst can rename it."""
    from erw.ingest import name_check

    if not ks:
        return ks, []
    good = [k for k in ks if name_check.well_formed(k.label)]
    return good, [k.label for k in ks if not name_check.well_formed(k.label)]


def _unnamed_note(w: Writer, bad: list[str]) -> None:
    if bad:
        w.note(
            f"{len(bad)} approved KPI{'s' if len(bad) > 1 else ''} left out because the label is not a "
            "name (a piece of a sentence): "
            + "; ".join(f"“{b}”" for b in bad[:3])
            + ". Rename it in Stage 3 to use it here"
        )


def kpi_business(c: Ctx, w: Writer) -> None:
    """The KPIs that drive revenue (history, forecast, the Street) and the rest as context only."""
    ks, bad = _named(ol.kpis(_fc(c), list(c.d.kpis or [])))
    if not _fc(c):
        return
    w.lead("Key performance indicators")
    _unnamed_note(w, bad)
    if ks is None:
        w.note(
            "The approved forecast does not list the Stage 3 KPIs (it was approved before Stage 4 recorded "
            "how each KPI is used): re-run the Stage 4 agent to draft the KPI trends"
        )
        w.end()
        return
    if not ks:
        how = _builds(c)
        if how not in w.body():  # the section has just said how the model builds revenue
            w.say(f"Our revenue forecast is built from {how}", ASSUMPTION, c.r(4)).cite("revenue_build")
        if c.d.kpis:
            w.note(
                "The approved Stage 3 history has no KPI trend to draft; the KPI values read from the "
                "company's documents are context, which the forecast does not use"
            )
        else:
            w.note("No company KPI was approved in Stage 3, so no KPI trend is drafted")
        w.end()
        return
    drivers = [k for k in ks if k.drives]
    for k in drivers[:3]:
        p, v = k.history[-1]
        line = f"{k.label} was {fmt(v, k.unit)} in {sp(p)}"
        prev = _previous(k)
        if prev is not None:
            pp, pv = prev
            line += f", from {fmt(pv, k.unit)} in {sp(pp)}"
            if k.unit != "pct" and pv:
                line += f" ({pct(v / pv - 1, 1, sign=True)})"
        w.say(line, FACT, c.r(3))
        drive = f"It drives our build for “{k.build}”" + (f" ({k.build_how})" if k.build_how else "")
        if k.forecast:
            p0, f0 = k.forecast[0]
            at = "at the end of" if k.level else "in"
            drive += f": the base case has {fmt(f0, k.unit)} {at} {sp(p0)}"
            if len(k.forecast) > 1:
                pl, fl = k.forecast[1]
                drive += (
                    f" and {fmt(fl, k.unit)} at the end of {sp(pl)}"
                    if k.level
                    else f" and {fmt(fl, k.unit)} in {sp(pl)}"
                )
        w.say(drive, ASSUMPTION, c.r(4)).cite("kpi_drivers", "kpi")
        if k.forecast and k.level and k.street_metric:
            p0, f0 = k.forecast[0]
            fy = re.sub(r"[AE]$", "", p0)
            for q in ol.street_q(_lines(c), k.street_metric, f"Q4 {fy}"):
                w.say(
                    f"The brokers expect {fmt(q.median, k.unit)} at the end of {sp(q.quarter)} ({q.who}); "
                    f"our {fmt(f0, k.unit)} is {vs(f0, q.median)} that",
                    CONSENSUS,
                    c.r(4),
                    docs=q.docs,
                )
        w.end()
    context = [k for k in ks if not k.drives]
    if context:
        parts = [f"{k.label} {fmt(k.history[-1][1], k.unit)} ({sp(k.history[-1][0])})" for k in context[:5]]
        more = f", and {len(context) - 5} more" if len(context) > 5 else ""
        head = (
            "Other reported KPIs, which our forecast does not use: "
            if drivers
            else f"None of the reported KPIs drives our revenue forecast, which is built from {_builds(c)}; "
            "for context: "
        )
        w.say(head + "; ".join(parts) + more, FACT, c.r(3, 4))
        w.end()


# ------------------------------------------------------------------ financials: the KPI table
def kpi_table(c: Ctx, w: Writer) -> bool:
    """History and forecast of the KPIs the forecast uses, plus the latest context KPIs. False when the
    approved forecast lists no KPI (the caller keeps its own table)."""
    ks, _bad = _named(ol.kpis(_fc(c), list(c.d.kpis or [])))
    if not ks:
        return False
    years = []
    for k in ks:
        for p, _ in k.forecast:
            if p not in years:
                years.append(p)
    years = years[:2]
    rows = [["KPI", "Latest reported", "Period", *[sp(y) for y in years], "Use in the model"]]
    for k in [x for x in ks if x.kind != "ratio"][:8]:
        p, v = k.history[-1]
        fc = dict(k.forecast)
        use = (
            f"drives “{k.build}”" + (f" ({k.build_how})" if k.build_how else "")
            if k.drives
            else "context only"
        )
        rows.append(
            [k.label, fmt(v, k.unit), sp(p), *[fmt(fc[y], k.unit) if y in fc else "-" for y in years], use]
        )
    if len(rows) < 2:
        return False
    w.table(
        rows,
        "KPI values are those the company reported, approved in Stage 3; forecasts are the approved Stage 4 "
        "base case of the build each KPI drives",
        SOURCE,
        c.r(3, 4),
    )
    return True


# ------------------------------------------------------------------ financials: the near-term outlook
def _urls(sources: dict[str, str], keys: list[str]) -> list[str]:
    out: list[str] = []
    for k in keys:
        for u in re.findall(r"https?://\S+", sources.get(k, "")):
            u = u.rstrip(";,")
            if u not in out:
                out.append(u)
    return out[:3]


def _fy_revenue(c: Ctx, period: str) -> float | None:
    st = c.d.statement("base")
    periods = [str(p) for p in st.get("periods") or []]
    rev = (st.get("income_statement") or {}).get("revenue") or []
    if period in periods and periods.index(period) < len(rev):
        v = rev[periods.index(period)]
        return float(v) if isinstance(v, (int, float)) else None
    return None


def near_term(c: Ctx, w: Writer) -> None:
    """The current year to date against guidance, and the next four quarters against guidance and the
    Street."""
    fc = _fc(c)
    if not fc:
        return
    w.lead("Near-term outlook")
    cy = ol.current_year(fc)
    if cy is None:
        w.note(
            "The approved forecast has no reported quarter of the current fiscal year (Stage 4 found none in "
            "the Stage 3 history), so the year to date and the remaining quarters are not drafted"
        )
    else:
        qs = [q for q, _ in cy.reported]
        line = (
            f"In {sp(cy.fy)} to date ({join_names([sp(q).split()[0] for q in qs])}), {c.name} reported "
            "revenue "
            f"of {musd(cy.ytd)}"
        )
        if cy.prior_ytd:
            line += (
                f", {pct(cy.ytd / cy.prior_ytd - 1, 1, sign=True)} on the same quarters a year earlier "
                f"({musd(cy.prior_ytd)})"
            )
        w.say(line, FACT, c.r(3, 4), urls=_urls(cy.sources, qs + [q for q, _ in cy.prior]))
        if not cy.applied:
            w.note(
                "This year to date is not added to our annual forecast"
                + (f": {sp(cy.reason).rstrip('.')}" if cy.reason else "")
            )
        elif cy.remaining:
            _remaining(c, w, cy)
    w.end()
    _quarters(c, w)


def _guided_growth(c: Ctx, quarter: str) -> tuple[float, float] | None:
    """Revenue growth the company guides for ``quarter`` on the reported basis, low and high; None when it
    guides none, or guides an adjusted measure our revenue cannot be compared with."""
    for g in _fc(c).get("guidance_track") or []:
        if not isinstance(g, dict) or g.get("metric") != "revenue_growth" or g.get("unit") != "pct":
            continue
        about = f"{g.get('basis') or ''} {g.get('label') or ''}".lower()
        if sp(str(g.get("period") or "")) != sp(quarter) or re.search(
            r"adjust|non.?gaap|organic|constant", about
        ):
            continue
        lo, hi = g.get("low", g.get("value")), g.get("high", g.get("value"))
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
            return float(lo), float(hi)
    return None


def _remaining(c: Ctx, w: Writer, cy: ol.CurrentYear) -> None:
    fy_rev = _fy_revenue(c, cy.period)
    if fy_rev is None:
        return
    rest = fy_rev - cy.ytd
    names = join_names([sp(q) for q in cy.remaining])
    prior = ol.prior_quarters(_fc(c))
    year = int(re.search(r"(\d{4})", cy.fy).group(1))  # type: ignore[union-attr]
    before = [prior.get(re.sub(r"FY\d{4}", f"FY{year - 1}", q)) for q in cy.remaining]
    line = f"Our {sp(cy.period)} revenue of {musd(fy_rev)} (base case) implies {musd(rest)} for {names}"
    ours: float | None = None  # the growth our estimate leaves for the quarters still to come
    if before and all(v is not None for v in before):
        b = sum(v for v in before if v is not None)
        if b:
            ours = rest / b - 1
            line += f", {pct(rest / b - 1, 1, sign=True)} on the same period a year earlier ({musd(b)})"
    w.say(line, ASSUMPTION, c.r(4)).cite("quarterly_estimates")
    qt = ol.quarters(_fc(c), _lines(c))
    by_q = {r.quarter: r for r in (qt.rows if qt else [])}
    guided = [by_q[q].guidance for q in cy.remaining if q in by_q and by_q[q].guidance]
    if len(guided) != len(cy.remaining):
        rate = _guided_growth(c, cy.remaining[0]) if len(cy.remaining) == 1 else None
        if rate and ours is not None:
            lo, hi = rate
            text = f"{pct(lo)} to {pct(hi)}" if pct(lo) != pct(hi) else pct(lo)
            if round(lo, 3) <= round(ours, 3) <= round(hi, 3):
                side = "in line with it"
            else:
                side = "below it" if ours < lo else "above it"
            w.say(
                f"The company guides {names} revenue growth of {text}; the {pct(ours)} our estimate implies "
                f"is {side}",
                GUIDANCE,
                c.r(4),
            )
            return
        w.note(
            f"No company guidance for {names} revenue as an amount was accepted in Stage 4, so the "
            "year is not compared with guidance"
        )
        return
    lo = cy.ytd + sum(float(g.get("low", g.get("mid")) or 0) for g in guided if g)
    hi = cy.ytd + sum(float(g.get("high", g.get("mid")) or 0) for g in guided if g)
    src = join_names(sorted({str(g.get("source")) for g in guided if g and g.get("source")}))
    where = ol.in_range(fy_rev, {"low": lo, "high": hi})
    each = join_names([f"{_gtext(g)} for {sp(q)}" for q, g in zip(cy.remaining, guided, strict=False)])
    w.say(
        f"Company guidance of {each}"
        + (f" (as cited by {src})" if src else "")
        + f" plus the year to date puts {sp(cy.fy)} revenue at {span(lo, hi)}; our estimate is {where} that "
        "range",
        GUIDANCE,
        c.r(4),
    )


def _quarters(c: Ctx, w: Writer) -> None:
    qt = ol.quarters(_fc(c), _lines(c))
    if qt is None:
        w.note(
            "Stage 4 has no quarterly estimates (they need reported quarters in the Stage 3 history), so the "
            "next quarters are not drafted"
        )
        w.end()
        return
    if qt.withheld:
        cy = ol.current_year(_fc(c))
        w.note(
            "Our estimates by quarter are not drafted for the same reason: the quarter left in the year "
            "would be the annual forecast less a year to date of a different measure"
            if cy is not None and not cy.applied
            else f"Our estimates by quarter are not drafted: {sp(qt.withheld)}"
        )
        w.end()
        return
    rows = ol.quarter_rows(qt)
    w.table(
        rows,
        "Our quarters split the approved Stage 4 base-case revenue by "
        f"{sp(qt.seasonality) or 'the last full year'}; guidance is what Stage 4 accepted; the Street is the "
        "median of each broker's latest uploaded note",
        SOURCE,
        c.r(4),
    )
    nxt = qt.rows[0] if qt.rows else None
    if nxt is not None and nxt.revenue is not None:
        if nxt.guidance:
            where = ol.in_range(nxt.revenue, nxt.guidance)
            src = str(nxt.guidance.get("source") or "")
            w.say(
                f"For {sp(nxt.quarter)} our revenue estimate of {musd(nxt.revenue)} is {where} company "
                f"guidance of {_gtext(nxt.guidance)}" + (f" (as cited by {src})" if src else ""),
                GUIDANCE,
                c.r(4),
            )
        s = nxt.street_revenue
        if s is not None:
            w.say(
                f"Our {sp(nxt.quarter)} revenue is {vs(nxt.revenue, s.median)} the brokers at "
                f"{musd(s.median)} ({s.who})",
                CONSENSUS,
                c.r(4),
                docs=s.docs,
            )
        for e in nxt.street_eps:
            w.say(
                f"The brokers' {sp(nxt.quarter)} EPS is {money(e.median)} {e.basis_words} ({e.who}); we do "
                "not forecast EPS by quarter, so it is shown for reference",
                CONSENSUS,
                c.r(4),
                docs=e.docs,
            )
    if not any(r.street_revenue for r in qt.rows):
        err = _lines_error(c)
        w.note(
            f"The brokers' quarterly figures could not be read ({err}), so the quarters are not compared "
            "with the Street"
            if err
            else "No uploaded broker report gives revenue by quarter, so the quarters are not compared with "
            "the Street"
        )
    w.end()


# ------------------------------------------------------------------ risks: the scenario checks
def scenario_warnings(c: Ctx, w: Writer) -> None:
    checks = ol.scenario_checks(_fc(c))
    if not checks:
        return
    w.lead("Model check on the scenarios")
    for chk in checks:
        if chk.get("kind") == "spread":  # the revenue spread collapsed (erw.engine.forecast.spread_check)
            p = sp(str((chk.get("periods") or [""])[0]))
            w.say(
                f"In the approved forecast the upside and downside cases differ by only "
                f"{float(chk.get('spread') or 0):.1%} of base revenue in {p}, less than the company's own "
                f"history of growth implies ({float(chk.get('expected') or 0):.1%}), so the scenario values "
                "mostly reflect margin assumptions rather than revenue outcomes",
                ASSUMPTION,
                c.r(4, 5),
            )
            continue
        case = str(chk.get("case"))
        what = ol.LINE_LABEL.get(str(chk.get("line")), str(chk.get("line") or "a line"))
        wrong = "below" if case == "upside" else "above"
        periods = join_names([sp(str(p)) for p in chk.get("periods") or []])
        w.say(
            f"In the approved forecast the {case} case has {what} {wrong} the base case in {periods}, so the "
            f"{case} value does not bracket the base case as a scenario should; read the scenario values "
            "with this in mind until the forecast is corrected",
            ASSUMPTION,
            c.r(4, 5),
        )
    w.end()
