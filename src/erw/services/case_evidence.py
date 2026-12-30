"""Evidence for the upside and downside cases (Stage 4): how bad, or good, a year has been for this company,
its industry and in the brokers' eyes, and the cases built from it (erw.engine.shocks).

Sources, each named in the text shown next to the size it gives:

* the company's own filings: every fiscal year in SEC XBRL company facts (from about 2007), read with the
  same us-gaap concepts as the industry benchmarks. When they cannot be read, the approved Stage 3 years
  stand in and the text says so, with the error;
* the industry's middle half for the SIC code (erw.ingest.industry_benchmarks);
* the lowest and highest uploaded broker estimate (no download).

A source that cannot be read gives no size and is named. Nothing here falls back to a made-up number: a
risk nothing can size is listed as left out, and a case with no sized risk keeps the earlier spreads.
"""

from __future__ import annotations

import copy
from datetime import date
from typing import Any

from erw.engine import driver_tree, shocks
from erw.ingest import industry_library as lib

INSTANT = "instant"


# ------------------------------------------------------------------ the company's own years
def _items() -> dict[str, dict[str, Any]]:
    return dict((lib._raw().get("benchmarks") or {}).get("items") or {})  # noqa: SLF001


def _revenue_item(module_id: str) -> str:
    m = (lib._raw().get("benchmarks") or {}).get("revenue_item") or {}  # noqa: SLF001
    return str(m.get(module_id) or m.get("default") or "revenue")


def _variants(cf: dict[str, Any], name: str, depth: int = 0) -> list[tuple[str, dict[str, float]]]:
    """[(concept, {fiscal year end: value})] for a benchmarks item, in order of preference."""
    from erw.ingest.industry_benchmarks import _concepts
    from erw.ingest.peer_fundamentals import _annual

    item = _items().get(name) or {}
    out = []
    for tag in _concepts(item):
        got = _annual(cf, name, (tag,), not item.get(INSTANT), "USD")
        if got:
            out.append((tag, {end: v for end, (v, _) in got.items()}))
    for how in ("sum", "else_minus"):
        parts = [_merged(_variants(cf, str(p), depth + 1)) for p in item.get(how) or []] if depth < 3 else []
        if len(parts) >= 2 and all(parts):
            ends = set(parts[0]).intersection(*parts[1:])
            sign = 1 if how == "sum" else -1
            vals = {e: parts[0][e] + sign * sum(x[e] for x in parts[1:]) for e in ends}
            out.append((f" {'+' if sign > 0 else '-'} ".join(str(p) for p in item[how]), vals))
    return out


def _merged(variants: list[tuple[str, dict[str, float]]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for _, vals in variants:
        for end, v in vals.items():
            out.setdefault(end, v)
    return out


def _label(end: str) -> str:
    """The fiscal year a year end belongs to. A 52/53-week year can end in the first days of January: it is
    the year before's, or two year ends would carry one label and a year would be lost."""
    d = date.fromisoformat(end)
    return f"FY{d.year - 1 if (d.month, d.day) < (1, 8) else d.year}"


def own_years(cf: dict[str, Any], measure: dict[str, Any], module_id: str) -> tuple[dict[str, float], str]:
    """({FY: value}, what was read) of a measure over the company's whole XBRL history.

    Growth compares two years on the same concept only: a company that moved from one revenue tag to another
    would otherwise show the change of definition as growth. A margin beyond 100% of revenue either way (a
    company with next to no sales) says nothing about a bad year and is left out."""
    revenue = _revenue_item(module_id)
    name = lambda x: revenue if x == "@revenue" else str(x)  # noqa: E731
    out: dict[str, float] = {}
    used: list[str] = []
    if measure.get("growth"):
        variants = _variants(cf, name(measure["growth"]))
        ends = sorted(_merged(variants))
        for a, b in zip(ends, ends[1:], strict=False):
            if not 350 <= (date.fromisoformat(b) - date.fromisoformat(a)).days <= 380:
                continue
            for tag, vals in variants:
                if vals.get(a, 0) > 0 and b in vals:
                    out[_label(b)] = round(vals[b] / vals[a] - 1, 6)
                    used.append(tag)
                    break
        return out, ", ".join(dict.fromkeys(used))
    den = _merged(_variants(cf, name(measure.get("den"))))
    for item in measure.get("num") or []:
        num = _variants(cf, name(item))
        for end, v in sorted(_merged(num).items()):
            if den.get(end, 0) > 0 and abs(v / den[end]) <= 1:
                out[_label(end)] = round(v / den[end], 6)
        if out:
            return out, ", ".join(tag for tag, _ in num)
    return out, ""


def _own(
    cf: dict[str, Any] | None, error: str, measure: dict[str, Any], module_id: str, rates: dict[str, Any]
) -> dict[str, Any]:
    if cf is not None:
        years, concepts = own_years(cf, measure, module_id)
        if years:
            return {"years": years, "source": f"SEC XBRL company facts: {concepts}"}
        error = "SEC XBRL company facts hold no yearly figures for it"
    for key in measure.get("rates") or []:
        by_year = {str(k): v for k, v in ((rates.get(key) or {}).get("by_year") or {}).items()}
        if by_year:
            return {
                "years": by_year,
                "source": f"the approved Stage 3 years ({key})",
                "error": f"{error}: the approved Stage 3 years are used instead",
            }
    return {"years": {}, "source": "", "error": error}


# ------------------------------------------------------------------ the industry and the brokers
def _industry(bench: Any, error: str, key: str) -> dict[str, Any]:
    if not key:
        return {}
    if bench is None:
        return {"unavailable": error or "industry benchmarks are not loaded"}
    m = bench.metrics.get(key)
    if m is None:
        why = next(
            (str(u.get("reason")) for u in [*bench.unavailable, *bench.excluded] if u["key"] == key), ""
        )
        return {"unavailable": why or " ".join(bench.problems) or "the industry benchmark has no such figure"}
    return {
        **{k: getattr(m, k) for k in ("median", "p25", "p75", "n", "scope", "year")},
        "source": "SEC EDGAR XBRL frames",
    }


def _street(
    rows: list[dict[str, Any]], periods: list[str], lands: int, revenue: float | None
) -> dict[str, Any]:
    """The brokers' revenue growth range for the year the shock lands in ({} with fewer than two brokers)."""
    from erw.engine.consensus import consensus

    c = consensus("growth_y1", rows, periods[lands:], base_revenue=revenue if lands == 0 else None)
    if c.kind != "consensus" or len({e.broker for e in c.estimates}) < 2:
        return {}
    return {
        "low": c.low,
        "high": c.high,
        "median": c.median,
        "n": len(c.estimates),
        "period": c.period,
        "source": ", ".join(dict.fromkeys(e.broker for e in c.estimates)),
    }


def read_sources(company: dict[str, Any], client: Any = None, benchmarks: Any = None) -> dict[str, Any]:
    """{facts, facts_error, bench, bench_error} for a company; never raises. Without SEC access
    (switched off) nothing is read and the errors say so. Tests pass stubs."""
    from erw.agents.stage2_data import enabled

    out: dict[str, Any] = {"facts": None, "facts_error": "", "bench": None, "bench_error": ""}
    query = str(company.get("cik") or company.get("ticker") or "").strip()
    if not query or not (enabled() or client is not None):
        why = "no ticker or CIK in the brief" if not query else "SEC EDGAR reading is switched off"
        return {**out, "facts_error": why, "bench_error": why}
    try:
        if client is None:
            from erw.ingest.sec import default_client

            client = default_client()
        match = client.resolve(query)
        if match is None:
            raise LookupError(f"no EDGAR company matches {query!r}")
    except Exception as exc:  # noqa: BLE001 - named in the evidence; the Stage 3 years stand in
        why = f"the company could not be looked up on SEC EDGAR ({type(exc).__name__}: {exc})"
        return {**out, "facts_error": why, "bench_error": why}
    try:
        out["facts"] = client.companyfacts(match.cik)
    except Exception as exc:  # noqa: BLE001 - as above
        out["facts_error"] = f"SEC company facts could not be read ({type(exc).__name__}: {exc})"
    try:
        sic = str(client.submissions(match.cik).get("sic") or "")
        if benchmarks is None:
            from erw.ingest.industry_benchmarks import industry_benchmarks

            out["bench"] = industry_benchmarks(sic, client=client)
        else:
            out["bench"] = benchmarks(sic, client)
    except Exception as exc:  # noqa: BLE001 - named in the evidence
        out["bench_error"] = f"industry benchmarks could not be read ({type(exc).__name__}: {exc})"
    return out


# ------------------------------------------------------------------ the block for a forecast
def _own_rows(
    payload: dict[str, Any], defaults: list[dict[str, Any]]
) -> dict[str, dict[str, dict[str, float]]]:
    """Case -> driver -> values of the stored rows that are still the program's own defaults: what the risks
    may replace. Any other row is the analyst's. A buyback price differs with the day's share price alone, so
    it counts as unchanged when every year moved by the same factor."""
    from erw.engine.forecast import recalc

    sched = {k: v for k, v in (payload.get("schedules") or {}).items() if k != "case_shocks"}
    if isinstance(sched.get("driver_trees"), dict):
        sched["driver_trees"] = {k: v for k, v in sched["driver_trees"].items() if k != driver_tree.COMPILED}
    fresh = recalc({**payload, "schedules": copy.deepcopy(sched), "assumptions": copy.deepcopy(defaults)})
    want = {(a["case"], a["driver"]): a.get("values") or {} for a in fresh["assumptions"]}
    base = {
        a["driver"]: a.get("values") or {} for a in payload["assumptions"] if a.get("case", "base") == "base"
    }
    out: dict[str, dict[str, dict[str, float]]] = {c: {} for c in shocks.CASES}
    for a in payload["assumptions"]:
        case, d, has = a.get("case", "base"), a["driver"], a.get("values") or {}
        if case not in out or str(a.get("method") or "").startswith("Analyst"):
            continue
        ref = want.get((case, d)) or {}
        same = shocks.same(has, ref, 2e-6) or shocks.same(has, base.get(d) or {}, 2e-6)
        if not same and d == "buyback_price" and ref and all(ref.values()) and set(ref) == set(has):
            k = [has[p] / ref[p] for p in ref]
            same = max(k) - min(k) < 1e-3 * max(k)
        if same:
            out[case][d] = dict(has)
    return out


def propose_block(
    payload: dict[str, Any],
    module_id: str,
    company: dict[str, Any],
    defaults: list[dict[str, Any]],
    *,
    street_rows: list[dict[str, Any]] | None = None,
    sources: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The ``case_shocks`` block for a Stage 4 payload (``schedules`` with base, rates and current year; base
    rows, and any stored case rows), or None when no risk can be sized for either case. ``defaults``: the
    template's default rows for every case. ``sources``: :func:`read_sources`' result (read when absent)."""
    from erw.engine.forecast import recalc

    sched = {k: v for k, v in (payload.get("schedules") or {}).items() if k != "case_shocks"}
    base = sched.get("base") or {}
    periods = list(base.get("periods") or [])
    library, from_id = lib.case_shocks(module_id)
    only_base = [a for a in payload.get("assumptions") or [] if a.get("case", "base") == "base"]
    if not periods or not library or not only_base:
        return None
    done = recalc({**payload, "schedules": copy.deepcopy(sched), "assumptions": copy.deepcopy(only_base)})
    estimate = driver_tree.current_estimates(done, ["base"]).get("base")
    lands = min(shocks.landing(shocks.reported_share(done["schedules"], periods, estimate)), len(periods) - 1)
    rows = {str(a["driver"]): dict(a["values"]) for a in done["assumptions"]}
    growth = _statement_growth(done, periods[lands])
    if growth is None:
        growth = shocks.base_growth(rows, base, periods[lands])
    src = sources if sources is not None else read_sources(company)
    rates = sched.get("base_rates") or {}
    measures = lib.case_shock_measures()
    evidence = {}
    for key in dict.fromkeys(str(e["measure"]) for s in library for e in s.get("effects") or []):
        m = measures[key]
        own = _own(src.get("facts"), str(src.get("facts_error") or ""), m, module_id, rates)
        own["industry"] = _industry(
            src.get("bench"), str(src.get("bench_error") or ""), str(m.get("benchmark") or "")
        )
        if m.get("street") == "revenue" and street_rows:
            own["street"] = _street(street_rows, periods, lands, base.get("revenue"))
        evidence[key] = own
    nodes = {
        str(n["key"]): str(n.get("label") or n["key"]).lower()
        for t in driver_tree.trees_of(sched)
        if driver_tree.usable(t, base)
        for n in t.get("nodes") or []
        if n.get("role", "input") == "input"
    }
    growths: dict[str, float | None] = dict.fromkeys(measures, growth)
    growths["fee_growth"] = _fee_growth(done, periods[lands])
    blk = shocks.build(
        library, measures, base, rows, evidence, growths, payload.get("case_weights") or {}, nodes=nodes
    )
    blk["library"] = from_id
    if not any(shocks.active(blk, c) for c in shocks.CASES):
        return None
    if any(a.get("case", "base") != "base" for a in payload["assumptions"]):
        blk["written"] = _own_rows(payload, defaults)
    return blk


def _line_growth(payload: dict[str, Any], line: str, period: str) -> float | None:
    st = (payload.get("statements") or {}).get("base") or {}
    cols, vals = list(st.get("periods") or []), list((st.get("income_statement") or {}).get(line) or [])
    i = cols.index(period) if period in cols else 0
    if i < 1 or i >= len(vals) or not vals[i - 1] or vals[i] is None or vals[i - 1] <= 0:
        return None
    return float(vals[i] / vals[i - 1] - 1)


def _statement_growth(payload: dict[str, Any], period: str) -> float | None:
    return _line_growth(payload, "revenue", period)


def _fee_growth(payload: dict[str, Any], period: str) -> float | None:
    return _line_growth(payload, "fee_income", period)


__all__ = ["own_years", "propose_block", "read_sources"]
