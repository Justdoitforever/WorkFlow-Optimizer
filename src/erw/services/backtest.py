"""Back-test of the forecast: what would the workbench have forecast on a past date, and how far off was it?

No old forecast is needed. Every XBRL fact in SEC company facts carries the date its filing was filed, so
the facts as they stood on a cut-off date can be rebuilt (:func:`as_of`): rows filed after the date are
dropped, and of the rest the latest filing wins, as it would have then. The Stage 3 reader and the Stage 4
agents then run on that view exactly as they do today, with every proposal accepted, and the forecast is
scored against the figures the company reported afterwards, each as first filed (:func:`actuals`).

What this measures is the agent's defaults with nobody reviewing them: the base case, the revenue build
it chose, and whether the reported figure fell between downside and upside. Beside it stands the simplest
forecast there is (:func:`naive`: last year's growth and margin held), because an error means little
until it is compared with what no model at all would have given.

What it cannot see, said in every result (:data:`LIMITS`): the industry library was written with today's
knowledge; documents, broker notes, prices and the company's own statement layout are not read (no
filing date can be put on them here), so builds that need an uploaded figure do not start; the industry
is the company's SIC code today.

A source that cannot be read gives no score: no facts filed by the date, no base year, or no later year
reported each return a result with ``scored`` empty and ``why`` saying which. A fact without a filing
date is left out of the view, never assumed old enough.
"""

from __future__ import annotations

import statistics
from datetime import date
from typing import Any

LIMITS = (
    "Every proposal was accepted unreviewed: this scores the agent's defaults, not an analyst's model.",
    "Only SEC XBRL facts filed on or before the cut-off were read and, for a retailer, the store figures in "
    "annual reports and releases filed by then. Uploaded documents, other earnings-release figures, broker "
    "estimates, share prices and the company's own statement layout were not, so a build that needs "
    "a figure from them (production, rate base, assets under management) did not start.",
    "The industry library and the forecast rules are today's: they were written knowing later years, which "
    "flatters the result by an amount this test cannot measure.",
    "The industry is the company's SIC code as SEC shows it today.",
    "The reference forecast holds the last reported year's growth and margin. In a year already in "
    "progress at the cut-off the workbench also used the reported quarters and the reference did not.",
)

# metric -> (label, how the error is measured)
METRICS = {
    "revenue": ("Revenue", "pct"),
    "operating_income": ("Operating income", "pct"),
    "operating_margin": ("Operating margin", "points"),
    "net_income": ("Net income", "pct"),
    "eps_diluted": ("Diluted EPS", "pct"),
}
HORIZONS = 5
# the figures whose downside..upside range is checked against the reported figure
RANGED = ("revenue", "operating_income", "operating_margin", "net_income")


class LookAhead(RuntimeError):
    """A figure filed after the cut-off reached the forecast: the result is void."""


def _iso(day: str) -> str:
    return date.fromisoformat(str(day)[:10]).isoformat()


def as_of(companyfacts: dict[str, Any], cutoff: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(company facts as they stood at the end of ``cutoff``, counts). A row is kept when its filing was
    filed on or before the date; a row with no readable filing date is dropped and counted."""
    day = _iso(cutoff)
    kept = dropped = undated = 0
    last = ""
    out_facts: dict[str, Any] = {}
    for taxonomy, concepts in (companyfacts.get("facts") or {}).items():
        new_concepts: dict[str, Any] = {}
        for concept, body in (concepts or {}).items():
            units: dict[str, list[dict[str, Any]]] = {}
            for unit, rows in ((body or {}).get("units") or {}).items():
                keep = []
                for row in rows or []:
                    try:
                        filed = _iso(row["filed"])
                    except (KeyError, TypeError, ValueError):
                        undated += 1
                        continue
                    if filed <= day:
                        keep.append(row)
                        last = max(last, filed)
                    else:
                        dropped += 1
                if keep:
                    units[unit] = keep
                    kept += len(keep)
            if units:
                new_concepts[concept] = {**body, "units": units}
        out_facts[taxonomy] = new_concepts
    view = {k: v for k, v in companyfacts.items() if k != "facts"}
    view["facts"] = out_facts
    return view, {"kept": kept, "after_cutoff": dropped, "undated": undated, "latest_filing": last}


def _filed_dates(rows: list[dict[str, Any]]) -> list[str]:
    from erw.ingest import share_splits as ss

    return [d for d in (ss.filed_date(r.get("source")) for r in rows) if d]


def stage3_facts(view: dict[str, Any], module: str) -> list[dict[str, Any]]:
    """The Stage 3 fact rows the SEC reader gives for this view: the standard lines, and the measures of
    the industry the company files (as the gap audit proposes them)."""
    from erw.agents.stage3_history import _fact_row, _measure_proposal
    from erw.engine import gap_audit
    from erw.ingest.xbrl import calendar, extract

    rows: list[dict[str, Any]] = [dict(_fact_row(f)) for f in extract(view, years=5, quarters=8)]
    if module:
        fy_ends, quarter_ends = calendar(view, years=5, quarters=8)
        for m in gap_audit.filed_measures(view, rows, module, fy_ends, quarter_ends):
            rows += list(_measure_proposal("backtest", m).proposed_value)
    return rows


def forecast(
    rows: list[dict[str, Any]], module: str, view: dict[str, Any], store_data: dict[str, Any] | None = None
) -> tuple[dict[str, Any], list[str]]:
    """(the Stage 4 payload with every proposal accepted, the agents' notes). ``view`` sizes the upside
    and downside from the company's own history as of the cut-off; today's industry ranges are not read."""
    from erw.agents.base import AgentContext
    from erw.agents.stage4_drivers import DriverTreeAgent
    from erw.agents.stage4_forecast import ForecastAgent
    from erw.domain.models import StageId, StageInput
    from erw.engine.forecast import recalc
    from erw.services.approvals import set_path

    def sources(_company: dict[str, Any]) -> dict[str, Any]:
        return {
            "facts": view,
            "facts_error": "",
            "bench": None,
            "bench_error": "industry ranges are today's and are not read in a back-test",
        }

    business = {"industry_pack_id": module} if module else {}
    history = {"facts": rows, **({"store_data": store_data} if store_data else {})}
    inp = StageInput(inherited={"history": history, "business": business})
    notes: list[str] = []
    payload: dict[str, Any] = {}
    for agent in (ForecastAgent(case_sources=sources), DriverTreeAgent()):
        ctx = AgentContext(run_id="", stage=StageId.FORECAST, input=inp, current_payload=payload)
        for p in agent.propose(ctx):
            payload = set_path(payload, p.target_path, p.proposed_value)
        notes += ctx.notes
    if (payload.get("schedules") or {}).get("base"):
        payload = recalc(payload)
    return payload, notes


def _first_filed(companyfacts: dict[str, Any], end: str) -> str:
    """The date the fiscal year ending ``end`` was first reported in a filing ("" when none is dated)."""
    from erw.ingest.xbrl import FILING_FORMS, LINE_ITEMS, _period

    gaap = (companyfacts.get("facts") or {}).get("us-gaap") or {}
    dates = [
        str(r["filed"])
        for _key, _label, concepts, kind, unit in LINE_ITEMS
        if kind == "flow"
        for c in concepts
        for r in (gaap.get(c) or {}).get("units", {}).get(unit, [])
        if r.get("end") == end
        and r.get("filed")
        and r.get("form") in FILING_FORMS
        and (_period(r, kind) or ("",))[0] == "FY"
    ]
    return min(dates) if dates else ""


def actuals(companyfacts: dict[str, Any], after: str) -> dict[str, dict[str, Any]]:
    """{fiscal year label: {metric: value, "filed": date}} for fiscal years ending after ``after``, each
    figure as first filed (a later restatement is not what the forecast was aiming at). $ millions; EPS in
    dollars."""
    from dataclasses import replace

    from erw.agents.stage3_history import _fact_row
    from erw.engine.history import fy_label, history_table
    from erw.ingest.xbrl import extract

    found = [
        replace(f, value=f.restated_from) if f.restated_from is not None else f
        for f in extract(companyfacts, years=12, quarters=0)
    ]
    rows = [dict(_fact_row(f)) for f in found]
    t = history_table(rows)
    out: dict[str, dict[str, Any]] = {}
    for end in t.fy_ends:
        if end <= after:
            continue
        row: dict[str, Any] = {"fy_end": end}
        for key in ("revenue", "operating_income", "net_income", "eps_diluted"):
            v = t.flow(key, end)
            if v is not None:
                row[key] = v
        if row.get("revenue") and row.get("operating_income") is not None:
            row["operating_margin"] = row["operating_income"] / row["revenue"]
        row["filed"] = _first_filed(companyfacts, end)
        out[fy_label(end)] = row
    return out


def naive(base: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """The reference forecast: the last reported year's revenue growth and operating margin, held. {} when
    the year before the base year is not in the facts (no growth to hold: no reference, not a zero)."""
    from erw.engine.history import history_table

    t = history_table(rows)
    end = str(base.get("fy_end") or "")
    before = [e for e in t.fy_ends if e < end]
    rev, prev = t.flow("revenue", end), t.flow("revenue", before[-1]) if before else None
    if not rev or not prev or prev <= 0:
        return {}
    g = rev / prev - 1
    op = t.flow("operating_income", end)
    out: dict[str, dict[str, float]] = {}
    for i, p in enumerate(base.get("periods") or [], start=1):
        r = rev * (1 + g) ** i
        out[p[:6]] = {"revenue": r, **({"operating_income": r * op / rev} if op is not None else {})}
    return out


def _share_basis(
    report: Any, companyfacts: dict[str, Any], base: dict[str, Any], rows: list[dict[str, Any]], day: str
) -> tuple[list[Any], str]:
    """(splits after the cut-off, why EPS cannot be compared). A confirmed split after the
    cut-off puts EPS reported from then on on more shares than the forecast, by a
    known factor. One between the base
    year's report and the cut-off mixes both in the forecast, and a change that was never confirmed has no
    factor: neither is scored. What was settled before the base year's report is on one basis."""
    filed = _first_filed(companyfacts, str(base.get("fy_end") or "")) or str(base.get("fy_end") or "")
    start = min((str(r.get("period") or "")[-10:] for r in rows), default="")
    later = []
    for s in report.splits:
        if s.switch > day:
            later.append(s)
        elif s.switch > filed:
            return [], f"{s.label} from {s.switch}"
    dated = list(zip(report.unclear, report.open, strict=False)) if report.open else []
    if len(dated) < len(report.unclear):
        dated = [(u, "9999") for u in report.unclear]  # no date: it may be inside the years compared
    odd = [u for u, when in dated if when > start]
    return later, "; ".join(odd)[:200]


def _err(forecast_value: float | None, actual: float | None, how: str) -> float | None:
    if forecast_value is None or actual is None:
        return None
    if how == "points":
        return forecast_value - actual
    if actual == 0:
        return None
    # against the size of the actual: a loss forecast as a smaller loss is an error above zero
    return (forecast_value - actual) / abs(actual)


def _line(st: dict[str, Any], key: str) -> dict[str, float | None]:
    vals = (st.get("income_statement") or {}).get(key) or []
    return {
        str(p)[:6]: v for p, v in zip(st.get("periods") or [], vals, strict=False) if str(p).endswith("E")
    }


def _case(payload: dict[str, Any], case: str) -> dict[str, dict[str, float | None]]:
    st = (payload.get("statements") or {}).get(case) or {}
    out = {k: _line(st, k) for k in ("revenue", "operating_income", "net_income", "eps_diluted")}
    out["operating_margin"] = {
        p: (out["operating_income"].get(p) / r if r and out["operating_income"].get(p) is not None else None)  # type: ignore[operator]
        for p, r in out["revenue"].items()
    }
    return out


def _build(payload: dict[str, Any]) -> str:
    """The revenue build the forecast used: an industry template, else the total-revenue tree's pattern."""
    from erw.engine import model_guide

    base = (payload.get("schedules") or {}).get("base") or {}
    if base.get("template"):
        return f"{base['template']} template"
    active = model_guide.active_build(payload)
    return str(active.get("pattern") or "growth")


def run(
    companyfacts: dict[str, Any],
    cutoff: str,
    sic: str = "",
    name: str = "",
    ticker: str = "",
    store_reader: Any = None,
) -> dict[str, Any]:
    """One company at one cut-off date: the forecast as of the date and its errors. ``sic``: "6331" or
    "6331 Fire, marine & casualty insurance" ("" when it could not be read: the general build is used and
    the result says the industry is not known)."""
    from erw.engine import model_guide
    from erw.ingest import share_splits as ss

    day = _iso(cutoff)
    module, how = model_guide.module_of({"industry_sic": sic} if sic.strip() else {})
    out: dict[str, Any] = {
        "company": name or str(companyfacts.get("entityName") or ""),
        "ticker": ticker,
        "cik": str(companyfacts.get("cik") or ""),
        "cutoff": day,
        "industry": module,
        "industry_from": how,
        "scored": [],
        "why": "",
        "notes": [],
        "limits": list(LIMITS),
    }
    view, counts = as_of(companyfacts, day)
    out["facts"] = counts
    if not counts["kept"]:
        out["why"] = f"SEC company facts hold nothing filed on or before {day}: nothing to forecast from."
        return out
    rows = stage3_facts(view, module)
    late = [d for d in _filed_dates(rows) if d > day]
    if late:
        raise LookAhead(f"a figure filed {max(late)} reached a forecast as of {day}")
    store_data = store_reader(view, module, day) if store_reader else None
    late = [str(r["filed"]) for r in (store_data or {}).get("documents") or [] if str(r["filed"]) > day]
    if late:
        raise LookAhead(f"a document filed {max(late)} reached a forecast as of {day}")
    payload, notes = forecast(rows, module, view, store_data)
    out["notes"] = notes
    base = (payload.get("schedules") or {}).get("base") or {}
    if not base:
        out["why"] = "No forecast could be built from the facts filed by the date: " + " ".join(notes)[:400]
        return out
    out.update(
        base_year=str(base.get("label") or ""),
        base_fy_end=str(base.get("fy_end") or ""),
        build=_build(payload),
        year_in_progress=bool((payload.get("schedules") or {}).get("current_year")),
    )
    actual = actuals(companyfacts, str(base.get("fy_end") or day))
    if not actual:
        out["why"] = (
            f"No fiscal year after {out['base_year']} has been reported yet: nothing to score against."
        )
        return out
    splits, moved = _share_basis(ss.detect(companyfacts), companyfacts, base, rows, day)
    first = min((r["fy_end"] for r in actual.values()), default="")
    if moved:
        out["notes"].append(
            "Diluted EPS is not scored: the share basis changed or may have changed inside the years "
            f"compared ({moved}), so forecast and reported EPS may not be on the same shares."
        )
    elif splits:
        out["notes"].append(
            "Forecast EPS is put on the new shares for the years reported after a split: "
            + "; ".join(f"{s.label} from {s.switch}" for s in splits)
            + "."
        )
    cases = {c: _case(payload, c) for c in ("base", "upside", "downside")}
    ref = naive(base, rows)
    for i, p in enumerate((base.get("periods") or [])[:HORIZONS], start=1):
        label = str(p)[:6]
        a = actual.get(label)
        if not a or a["fy_end"] < first:
            continue
        row: dict[str, Any] = {"year": label, "horizon": i, "fy_end": a["fy_end"], "filed": a["filed"]}
        for metric, (_label, kind) in METRICS.items():
            if metric == "eps_diluted" and moved:
                continue
            f, act = cases["base"][metric].get(label), a.get(metric)
            scale = 1.0
            if metric == "eps_diluted" and f is not None:
                for s in splits:
                    scale *= s.factor if s.switch <= str(a["filed"]) else 1.0
                f = f / scale
            e = _err(f, act, kind)
            if e is None:
                continue
            row[metric] = {"forecast": f, "actual": act, "error": e}
            lo, hi = cases["downside"][metric].get(label), cases["upside"][metric].get(label)
            if lo is not None and hi is not None and metric in RANGED:
                lo, hi = lo / scale, hi / scale
                row[metric].update(downside=min(lo, hi), upside=max(lo, hi))
                row[metric]["in_range"] = min(lo, hi) <= act <= max(lo, hi)  # type: ignore[operator]
            n = (ref.get(label) or {}).get(metric)
            if metric == "operating_margin" and ref.get(label, {}).get("operating_income") is not None:
                n = ref[label]["operating_income"] / ref[label]["revenue"]
            ne = _err(n / scale if n is not None else None, act, kind)
            if ne is not None:
                row[metric]["reference_error"] = ne
        if len(row) > 4:
            out["scored"].append(row)
    if not out["scored"]:
        out["why"] = "The forecast years and the reported years could not be matched: nothing scored."
    return out


def _median(xs: list[float]) -> float | None:
    return statistics.median(xs) if xs else None


def summarize(results: list[dict[str, Any]], by: str = "") -> list[dict[str, Any]]:
    """Median absolute error by horizon and metric over ``results`` (grouped by a result field such as
    "build" or "industry" when ``by`` is given): the workbench, the reference, how often the workbench
    was closer, and how often the reported figure fell inside downside..upside."""
    groups: dict[tuple[str, int, str], list[dict[str, Any]]] = {}
    for r in results:
        for row in r.get("scored") or []:
            for metric in METRICS:
                if metric in row:
                    key = (str(r.get(by) or "(none)") if by else "all", int(row["horizon"]), metric)
                    groups.setdefault(key, []).append(row[metric])
    out = []
    for (group, horizon, metric), cells in sorted(groups.items()):
        both = [c for c in cells if "reference_error" in c]
        ranged = [c for c in cells if "in_range" in c]
        out.append(
            {
                "group": group,
                "horizon": horizon,
                "metric": metric,
                "n": len(cells),
                "median_abs_error": _median([abs(c["error"]) for c in cells]),
                "median_error": _median([c["error"] for c in cells]),
                "n_with_reference": len(both),
                "median_abs_error_same": _median([abs(c["error"]) for c in both]),
                "reference_median_abs_error": _median([abs(c["reference_error"]) for c in both]),
                "closer_than_reference": (
                    sum(abs(c["error"]) < abs(c["reference_error"]) for c in both) / len(both)
                    if both
                    else None
                ),
                "in_range": sum(bool(c["in_range"]) for c in ranged) / len(ranged) if ranged else None,
                "n_range": len(ranged),
            }
        )
    return out


def _fmt(v: float | None, kind: str = "pct") -> str:
    if v is None:
        return "–"
    return f"{v * 100:.1f} pts" if kind == "points" else f"{v * 100:.1f}%"


def _table(rows: list[dict[str, Any]], head: str) -> list[str]:
    out = [
        f"| {head} | Year ahead | Figure | Cases | Median abs. error | Median error (+ = too high) | "
        "Same cases: workbench | Reference | Workbench closer | Reported inside downside..upside |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in rows:
        label, kind = METRICS[s["metric"]]
        out.append(
            f"| {s['group']} | {s['horizon']} | {label} | {s['n']} | {_fmt(s['median_abs_error'], kind)} | "
            f"{_fmt(s['median_error'], kind)} | {_fmt(s['median_abs_error_same'], kind)} | "
            f"{_fmt(s['reference_median_abs_error'], kind)} | "
            + (
                f"{s['closer_than_reference'] * 100:.0f}% of {s['n_with_reference']}"
                if s["n_with_reference"]
                else "–"
            )
            + " | "
            + (f"{s['in_range'] * 100:.0f}% of {s['n_range']}" if s["n_range"] else "–")
            + " |"
        )
    return out


def report(
    results: list[dict[str, Any]],
    unread: list[dict[str, str]] | None = None,
    failed: list[dict[str, str]] | None = None,
) -> str:
    """The results as Markdown: the summary, the same by revenue build and by industry, every company's
    years, what was not scored and why, and the limits."""
    scored = [r for r in results if r.get("scored")]
    lines = [
        "# Forecast back-test",
        "",
        f"{len(scored)} of {len(results)} company and cut-off pairs scored"
        + (f"; {len(unread)} could not be read from SEC EDGAR" if unread else "")
        + (f"; {len(failed)} stopped with an error in the workbench" if failed else "")
        + ". Errors are the base case against the figure as first filed; the reference is last year's "
        "growth and margin held.",
        "",
        "## All",
        "",
        *_table(summarize(scored), "Group"),
        "",
        "## By revenue build",
        "",
        *_table([s for s in summarize(scored, "build") if s["metric"] == "revenue"], "Build"),
        "",
        "## By industry",
        "",
        *_table([s for s in summarize(scored, "industry") if s["metric"] == "revenue"], "Industry"),
        "",
        "## Each company",
        "",
        "| Company | As of | Base year | Industry | Build | Year | Revenue forecast | Reported | Error | "
        "Reference error | In range | Op. margin error | EPS error |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in scored:
        for row in r["scored"]:
            rev = row.get("revenue") or {}
            lines.append(
                f"| {r.get('ticker') or r['company']} | {r['cutoff']} | {r.get('base_year')}"
                f"{' (year in progress)' if r.get('year_in_progress') else ''} | "
                f"{r.get('industry') or 'not known'} | "
                f"{r.get('build')} | {row['year']} | "
                + (f"{rev['forecast']:,.0f} | {rev['actual']:,.0f}" if rev else "– | –")
                + f" | {_fmt(rev.get('error'))} | {_fmt(rev.get('reference_error'))} | "
                + ("–" if "in_range" not in rev else "yes" if rev["in_range"] else "no")
                + f" | {_fmt((row.get('operating_margin') or {}).get('error'), 'points')} | "
                f"{_fmt((row.get('eps_diluted') or {}).get('error'))} |"
            )
    skipped = [r for r in results if not r.get("scored")]
    if skipped or unread or failed:
        lines += ["", "## Not scored", ""]
        lines += [f"- {r.get('ticker') or r['company']} as of {r['cutoff']}: {r['why']}" for r in skipped]
        lines += [
            f"- {u['ticker']}: could not be read ({u['why']}). Nothing was scored for it."
            for u in unread or []
        ]
    lines += [
        f"- {u['ticker']}: the forecast stopped with an error ({u['why']}). This is a fault in the "
        "workbench, not in the company's filings; nothing was scored."
        for u in failed or []
    ]
    lines += ["", "## What this does not show", "", *[f"- {x}" for x in LIMITS], ""]
    return "\n".join(lines)


__all__ = [
    "LIMITS",
    "METRICS",
    "LookAhead",
    "actuals",
    "as_of",
    "forecast",
    "naive",
    "report",
    "run",
    "stage3_facts",
    "summarize",
]
