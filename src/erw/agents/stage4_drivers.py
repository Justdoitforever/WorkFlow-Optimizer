"""Stage 4: propose a bottom-up driver tree per revenue segment (``schedules.driver_trees.<key>``).

For each segment of the base year (or total revenue when the company reports none) it looks at what the
company's own data supports and proposes one pattern from :mod:`erw.engine.driver_tree`, with a reason and
evidence:

* **Stage 3** - the segment's revenue history, its own revenue lines (net interest income + fees: "sum of
  revenue lines"), its cost / operating income lines (segment margin -> margin from mix), and KPI lines
  from the Segments & KPIs tab (units, subscribers, ARR, stores, balances, volumes, market size);
* **uploaded documents** - KPIs the company reports in transcripts or that brokers quote as actuals, and
  the lines brokers forecast (shown as Street values on the matching driver);
* **Stage 2 and the industry pack** - drivers named in words. They never invent numbers: a pattern they
  name without data behind it is listed as an alternative ("add units history to build it").

Nothing applies -> the growth-% pattern on the segment's own history (the same path as the default
assumptions), so nothing wrong is proposed. Claim type: ``analyst_assumption`` (a modelling choice with
history-anchored defaults); the analyst can switch the pattern, add or rename drivers and override values.
"""

from __future__ import annotations

import re
from typing import Any

from erw.agents.base import AgentContext, register_extra
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.engine import driver_tree as dt
from erw.engine import history as history_rules
from erw.engine.history import (
    SEGMENT_PREFIX,
    HistoryTable,
    _millions,
    base_year,
    fy_label,
    history_table,
    segment_cost_lines,
)

DOMINANT = 0.85
STOP = {
    "and",
    "the",
    "of",
    "for",
    "other",
    "total",
    "revenue",
    "revenues",
    "net",
    "sales",
    "segment",
    "member",
}
COMPONENT_EXCLUDE = re.compile(
    r"cost|grossprofit|operatingincome|netincome|incometax|beforeincometax|provision|expense(?!net)|"
    r"percentage|ratio|return|equity|assets|depreciation|amortization|expenditure|goodwill"
)


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 1 and w not in STOP}


def _by_fy(values: dict[str, float]) -> dict[str, float]:
    return {fy_label(end): round(v, 6) for end, v in sorted(values.items())}


def _axis(line_id: str) -> str:
    parts = line_id.split(".")
    return parts[2] if len(parts) > 2 else ""


def _concept(line_id: str) -> str:
    parts = line_id.split(".")
    return parts[3] if len(parts) > 3 else ""


def _slug(label: str) -> str:
    try:
        from erw.ingest.research_extract import segment_slug

        return segment_slug(label)
    except Exception:  # noqa: BLE001 - the slug only links Street values
        return dt.node_key(label)


# ------------------------------------------------------------------ series from Stage 3
def _margin_series(
    t: HistoryTable, seg: dict[str, Any], rev: dict[str, float], gross: bool
) -> dt.Series | None:
    lines = segment_cost_lines(t, _axis(seg["line_id"]), seg["label"], gross)
    if not lines:
        return None
    # prefer a profit line (gross profit / operating income) over a cost line
    lines.sort(key=lambda k: 0 if re.match(r"grossprofit|operatingincome", _concept(k)) else 1)
    k = lines[0]
    vals = t.flows.get(k) or {}
    out: dict[str, float] = {}
    for end, v in vals.items():
        r = rev.get(fy_label(end))
        if not r:
            continue
        c = _concept(k)
        out[fy_label(end)] = round((1 - v / r) if c.startswith("cost") else v / r, 6)
    if not out:
        return None
    name = "gross_margin" if gross else "op_margin"
    what = {
        True: "gross profit / revenue"
        if _concept(k).startswith("gross")
        else "1 - cost of revenue / revenue",
        False: "operating income / revenue"
        if _concept(k).startswith("operating")
        else "pre-tax income / revenue (no segment operating income reported)",
    }[gross]
    label = str(t.lines.get(k, {}).get("label") or seg["label"])
    return dt.Series(name, f"{label}: {what}", "pct", out, source=k)


def _components(t: HistoryTable, seg: dict[str, Any], base_fy_end: str) -> dict[str, dt.Series]:
    """The segment's own revenue lines (same axis and member, money lines that are not costs) when two or
    more of them add up to the segment's revenue in the base year (within 1%)."""
    axis, label = _axis(seg["line_id"]), seg["label"]
    total = float(seg["value"])
    cands = []
    for k, ln in t.lines.items():
        if k == seg["line_id"] or not k.startswith(f"{SEGMENT_PREFIX}{axis}.") or ln.get("label") != label:
            continue
        c = _concept(k)
        if COMPONENT_EXCLUDE.search(c) or not re.search(r"income|revenue|fees|sales", c):
            continue
        v = t.flow(k, base_fy_end)
        if v is not None:
            cands.append((k, v))
    if len(cands) < 2 or not total or abs(sum(v for _, v in cands) / total - 1) > 0.01:
        return {}
    out = {}
    for i, (k, _v) in enumerate(sorted(cands, key=lambda kv: -kv[1])):
        name = _component_label(_concept(k))
        out[f"component:{i}"] = dt.Series(
            f"component:{i}", name, "usd_m", _by_fy(t.flows.get(k) or {}), source=k
        )
    return out


def _component_label(concept: str) -> str:
    known = {
        "interestincomeexpensenet": "Net interest income",
        "interestincomeexpenseafterprovisionforloanloss": "Net interest income after provisions",
        "noninterestincome": "Non-interest income (fees)",
        "revenuefromcontractwithcustomerexcludingassessedtax": "Revenue from contracts with customers",
    }
    if concept in known:
        return known[concept]
    words = re.sub(r"(income|revenue|fees|sales|net|expense|non|interest)", r" \1 ", concept)
    return re.sub(r"\s+", " ", words).strip().capitalize()


def _canonical(label: str, fallback: str) -> str:
    """The uploaded-documents key for a measure (erw.ingest.kpi_vocab), so Street values line up."""
    try:
        from erw.ingest.kpi_vocab import canonical

        return canonical(label) or fallback
    except Exception:  # noqa: BLE001 - only links Street values
        return fallback


QUARTER_RE = re.compile(r"^Q([1-4])\s*FY\s?(\d{4}|\d{2})$", re.I)
# year-end levels take the fiscal Q4 figure as the year's value; flows take the sum of the four quarters
LEVEL_KINDS = {"arr", "subscribers", "stores", "balance", "market", "invested_assets", "rate_base"}
FLOW_KINDS = {"net_new_arr", "units", "gmv", "premiums", "investment_income", "net_flows"}
# a rate about a measure ("Net new ARR growth", "Loan yield", "Churn %") is not the measure: it cannot be
# a level or flow in a build (it is listed with the KPIs, not used)
RATIO_LABEL = re.compile(
    r"\bgrowth\b|%|\brates?\b|\bmargins?\b|\bratios?\b|\byields?\b|\bchurn\b|\bper\b", re.I
)


# figures the company files in XBRL for a measure of its industry (Stage 3's gap audit, the Segments & KPIs
# tab): KPIs like any other, though their key sits under the segments prefix
FILED_PREFIX = f"{SEGMENT_PREFIX}filed."
# balance-sheet lines of the company's own statement that are the level of an industry build
STATEMENT_PREFIX = "co.balance."


def _not_a_kpi(key: str) -> bool:
    """The filing's own segment lines: revenue by segment, not operating measures."""
    return key.startswith(SEGMENT_PREFIX) and not key.startswith(FILED_PREFIX)


def _line_label(key: str, label: str) -> str:
    """A statement line without a label of its own is named by its concept ('co.balance.us-gaap.investments'
    -> 'investments'), so the kinds that are balance-sheet levels (an insurer's investments) are found."""
    return key.rsplit(".", 1)[-1] if label == key and key.startswith(STATEMENT_PREFIX) else label


def _rate_values(kind: str, values: dict[str, float], units: set[str]) -> tuple[dict[str, float], str]:
    """(a rate line's values as fractions, why not) for a build. A combined ratio is unmistakable either
    way (0.9 or 90); any other rate is used only when its facts say the unit: 2.5 could be 2.5% or 250%,
    and a guess would put a wrong growth rate in the forecast."""
    if not values:
        return {}, ""
    pct = bool(units & {"%", "percent", "pct"})
    frac = bool(units & {"pure", "ratio", "fraction"})
    if kind == "combined_ratio":
        return {k: (v / 100 if abs(v) > 3 else v) for k, v in values.items()}, ""
    if pct and not frac:
        return {k: v / 100 for k, v in values.items()}, ""
    if frac and not pct:
        return dict(values), ""
    return {}, "its unit (per cent or a fraction) is not stated, so it is not used in a build"


def _is_ratio(label: str, fact: dict[str, Any] | None = None) -> bool:
    if fact is not None and (
        str(fact.get("style") or "") == "ratio"
        or str(fact.get("unit") or "").lower() in ("pure", "%", "percent")
    ):
        return True
    return bool(RATIO_LABEL.search(label or ""))


def _quarterly(facts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Quarterly values of approved Stage 3 lines that are not the filing's segment lines (KPIs from
    calls and decks often come by quarter only): line key -> {label, quarters {"Q3 FY2026": v}, source}."""
    from erw.engine.statements import item_key

    out: dict[str, dict[str, Any]] = {}
    for f in facts:
        raw = str(f.get("line_item") or "")
        m = QUARTER_RE.match(str(f.get("period") or "").strip())
        v = _millions(f)
        if not m or v is None or _not_a_kpi(raw) or f.get("status", "approved") != "approved":
            continue
        year = int(m.group(2)) + (2000 if len(m.group(2)) == 2 else 0)
        row = out.setdefault(
            item_key(raw),
            {
                "label": f.get("line_label") or raw,
                "quarters": {},
                "source": f.get("source"),
                "ratio": _is_ratio(str(f.get("line_label") or raw), f),
            },
        )
        row["quarters"][f"Q{m.group(1)} FY{year}"] = round(v, 6)
    return out


def _fy_from_quarters(kind: str, quarters: dict[str, float]) -> dict[str, float]:
    """Fiscal-year values the quarters give: Q4 for a year-end level, the four quarters summed for a flow."""
    out: dict[str, float] = {}
    for y in sorted({q.split(" ")[1] for q in quarters}):
        if kind in LEVEL_KINDS and f"Q4 {y}" in quarters:
            out[y] = quarters[f"Q4 {y}"]
        elif kind in FLOW_KINDS and all(f"Q{i} {y}" in quarters for i in range(1, 5)):
            out[y] = round(sum(quarters[f"Q{i} {y}"] for i in range(1, 5)), 6)
    return out


def quarter_span(quarters: dict[str, float]) -> str:
    """'Q2 FY2026 to Q3 FY2026' (or the one quarter)."""
    keys = sorted(quarters, key=lambda q: (q.split(" ")[1], q.split(" ")[0]))
    return keys[0] if len(keys) == 1 else f"{keys[0]} to {keys[-1]}"


def _kpis(
    t: HistoryTable, run_id: str | None, industry: str = "", facts: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """KPI series: Stage 3 lines that are not the filing's own segment lines (Segments & KPIs tab,
    spreadsheet import, uploaded-document KPIs), by year or by quarter, then KPIs in uploads not yet
    accepted into Stage 3."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    quarterly = _quarterly(facts or [])
    units: dict[str, set[str]] = {}
    for f in facts or []:
        units.setdefault(str(f.get("line_item") or ""), set()).add(str(f.get("unit") or "").lower())
    statement = [k for k in t.stocks if k.startswith(STATEMENT_PREFIX)]
    for k in dict.fromkeys([*t.lines, *quarterly, *statement]):
        if _not_a_kpi(k):
            continue
        ln, q = t.lines.get(k) or {}, quarterly.get(k) or {}
        label = _line_label(k, str(ln.get("label") or q.get("label") or k))
        kind = dt.classify_kpi(label)
        if k in statement and kind not in dt.STATEMENT_KINDS:
            continue  # a balance-sheet line is a build's level only for the kinds that say so
        annual = t.flows.get(k) or t.stocks.get(k) or {}
        quarters = dict(q.get("quarters") or {})
        if not kind or not (annual or quarters):
            continue
        if kind in dt.RATE_KINDS:
            annual, _why = _rate_values(kind, dict(annual), units.get(k) or set())
            quarters = {}
            if not annual:
                continue
        elif q.get("ratio") or ln.get("style") == "ratio":
            continue
        elif _is_ratio(label) and not (
            kind in dt.NAMED_LIKE_A_RATE and not (units.get(k) or set()) & {"%", "percent", "pct", "pure"}
        ):
            continue
        slug = k.split(".")[-1]
        out.append(
            {
                "label": label,
                "kind": kind,
                "values": {**_fy_from_quarters(kind, quarters), **_by_fy(annual)},
                "quarters": quarters,
                "source": f"Stage 3 line {label}",
                "street_metric": _canonical(label, f"kpi.{slug}"),
                "evidence": Evidence(
                    source_type="stage3",
                    ref=k,
                    locator=(
                        t.sources.get(f"{k}@{max(annual)}", "") if annual else str(q.get("source") or "")
                    )[:200],
                ),
            }
        )
        seen.add(dt.node_key(label))
        seen.add(out[-1]["street_metric"])
    if run_id:
        try:
            from erw.services import research_docs as docs

            rows = docs.reported_kpis(run_id, industry=industry or None)
        except Exception:  # noqa: BLE001 - uploads are optional
            rows = []
        by_metric: dict[str, dict[str, Any]] = {}
        for r in rows:
            # kpi.* operating measures and fin.* family lines (a bank's loans, deposits)
            period = str(r.get("period") or "").strip()
            if not str(r.get("metric", "")).startswith(("kpi.", "fin.")) or not (
                re.fullmatch(r"FY\d{4}", period) or QUARTER_RE.match(period)
            ):
                continue
            kind = dt.classify_kpi(str(r.get("label") or "")) or dt.classify_kpi(
                str(r["metric"]).split(".", 1)[1].replace("_", " ")
            )
            if (
                not kind
                or dt.node_key(str(r.get("label") or "")) in seen
                or str(r["metric"]) in seen
                or _is_ratio(f"{r.get('label') or ''} {str(r['metric']).replace('_', ' ')}")
            ):
                continue
            item = by_metric.setdefault(
                r["metric"],
                {
                    "label": r.get("label") or r["metric"],
                    "kind": kind,
                    "values": {},
                    "quarters": {},
                    "source": f"Upload {r.get('doc_title', '')}",
                    "street_metric": r["metric"],
                    "evidence": Evidence(
                        doc_id=r.get("doc_id"),
                        source_type="upload",
                        ref=str(r.get("doc_title") or ""),
                        page=str(r.get("page") or "") or None,
                        locator=f"p.{r.get('page')}" if r.get("page") else "",
                        quote=str(r.get("quote") or "")[:240],
                    ),
                },
            )
            v = dt._f(r.get("value"))
            if v is not None:
                if QUARTER_RE.match(period):
                    qm = QUARTER_RE.match(period)
                    y = int(qm.group(2)) + (2000 if len(qm.group(2)) == 2 else 0)  # type: ignore[union-attr]
                    item["quarters"][f"Q{qm.group(1)} FY{y}"] = v  # type: ignore[union-attr]
                else:
                    item["values"][period] = v
        for item in by_metric.values():
            item["values"] = {**_fy_from_quarters(item["kind"], item["quarters"]), **item["values"]}
        out += [v for v in by_metric.values() if v["values"] or v["quarters"]]
    return out


def kpi_inventory(t: HistoryTable, facts: list[dict[str, Any]], used: dict[str, str]) -> list[dict[str, Any]]:
    """Every KPI line approved in Stage 3 that is not a filing line (Segments & KPIs tab, spreadsheet
    import, uploaded documents), with what Stage 4 does with it: the build it drives, or why not."""
    quarterly = _quarterly(facts)
    rows = []
    for k in dict.fromkeys([*t.lines, *quarterly]):
        if _not_a_kpi(k) or "." not in k:  # filing lines and statement items are not KPIs
            continue
        ln, q = t.lines.get(k) or {}, quarterly.get(k) or {}
        label = str(ln.get("label") or q.get("label") or k)
        annual = _by_fy(t.flows.get(k) or t.stocks.get(k) or {})
        quarters = dict(q.get("quarters") or {})
        if not (annual or quarters):
            continue
        kind = dt.classify_kpi(label)
        if dt.PATTERN_FOR_KIND.get(kind) in dt.GUIDE_ONLY and dt.node_key(label) not in used:
            kind = ""  # a build of some industries only, and not this run's: a measure for reference
        ratio = bool(q.get("ratio") or ln.get("style") == "ratio" or _is_ratio(label))
        if dt.node_key(label) in used:
            how = used[dt.node_key(label)]
        elif ratio:
            how = "A rate about a measure, not the measure itself: shown for reference"
        elif not kind:
            how = (
                "Not an operating driver the builds use (units, subscribers, ARR, stores, balances, volumes, "
                "market size): shown for reference"
            )
        else:
            how = "Available to the builds; not chosen (see the Revenue build for each segment's reason)"
        rows.append(
            {
                "line": k,
                "label": label,
                "kind": "ratio" if ratio else (kind or "other"),
                "values": annual,
                "quarters": quarters,
                "used": how,
                **({"unit": "usd"} if ln.get("style") == "per_share" else {}),
            }
        )
    return rows


def _kpi_order(k: dict[str, Any]) -> tuple[int, int, int, float]:
    """Preferred kind first; within a kind, a base-year value, then the longest record, then the largest
    figure (a company's total ARR before the part of it from one product line)."""
    vals = [abs(v) for v in [*k["values"].values(), *(k.get("quarters") or {}).values()]]
    return (
        dt.KIND_RANK.index(k["kind"]) if k["kind"] in dt.KIND_RANK else 99,
        0 if k["values"] else 1,
        -len(vals),
        -max(vals, default=0.0),
    )


def _unanchored_text(s: dt.Series) -> str:
    """'Total ending ARR is reported for Q2 FY2026 to Q3 FY2026 only'."""
    when = sorted(s.values) or []
    if s.quarters and not when:
        return f"{s.label} is reported for {quarter_span(s.quarters)} only"
    return f"{s.label} is reported for {', '.join(when)} only"


def _assign(kpi: dict[str, Any], segs: list[dict[str, Any]]) -> str | None:
    """Segment line_id a KPI belongs to: one named in its label, else (company-wide KPI) the segment its
    kind describes, else a segment that is nearly the whole company (>= 85% of revenue); None when it
    fits none (a company-wide count such as members cannot drive one region's revenue)."""
    if not segs:
        return None
    toks = _tokens(kpi["label"])
    named = [s for s in segs if (st := _tokens(s["label"])) and st <= toks]
    if named:
        return str(max(named, key=lambda s: len(_tokens(s["label"])))["line_id"])
    rx = dt.KIND_AFFINITY.get(kpi["kind"])
    if rx:
        hits = [s for s in segs if re.search(rx, s["label"].lower())]
        if len(hits) == 1:
            return str(hits[0]["line_id"])
    total = sum(float(s["value"]) for s in segs)
    top = max(segs, key=lambda s: float(s["value"]))
    return str(top["line_id"]) if total and float(top["value"]) / total >= DOMINANT else None


# ------------------------------------------------------------------ hints from Stage 2 and the pack
def _hints(effective: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    business = effective.get("business") or {}

    def walk(items: list[dict[str, Any]]) -> None:
        for d in items or []:
            if (d.get("kind") or "revenue") != "cost":
                text = f"{d.get('name', '')} {d.get('definition', '')}"
                if p := dt.classify_text(text):
                    out.append({"pattern": p, "text": d.get("name", ""), "where": "Stage 2 driver"})
            walk(d.get("children") or [])

    walk(business.get("driver_tree") or [])
    for k in business.get("kpis") or []:
        if p := dt.classify_text(f"{k.get('name', '')} {k.get('definition', '')}"):
            out.append({"pattern": p, "text": k.get("name", ""), "where": "Stage 2 KPI"})
    return out


def _first_upper(text: str) -> str:
    """Capitalise the first letter only (str.capitalize would lowercase names like 'Stage 2', 'Banks')."""
    return text[:1].upper() + text[1:]


def segment_packs(business: dict[str, Any], label: str | None) -> tuple[list[str], bool]:
    """(pack ids whose revenue drivers suggest builds for this segment, whether they come from the Stage 2
    industry fit). With an accepted per-segment fit, a segment takes its own businesses' packs (a card
    lending segment inside a retailer gets the bank pack); a segment the fit does not list, or a company
    without a fit, takes the company's pack. ``label`` None: the company as a whole (all its businesses)."""
    rows = [r for r in ((business.get("industry_fit") or {}).get("modules") or []) if r.get("module_id")]
    if rows:
        mine = [
            str(r["module_id"])
            for r in rows
            if label is None or str(r.get("segment") or "").strip().lower() == label.strip().lower()
        ]
        if mine:
            return list(dict.fromkeys(mine)), True
    pack_id = str(business.get("industry_pack_id") or "")
    return ([pack_id] if pack_id else []), False


def _pack_hints(business: dict[str, Any], label: str | None) -> list[dict[str, Any]]:
    """Revenue-driver hints from the industry pack(s) that apply to one segment (see segment_packs)."""
    ids, from_fit = segment_packs(business, label)
    out: list[dict[str, Any]] = []
    try:
        from erw.agents.stage2_packs import pack_by_id
    except Exception:  # noqa: BLE001
        return out
    for pack_id in ids:
        pack = pack_by_id(pack_id)
        if pack.pack_id != pack_id:  # no pack for this industry (yet): nothing to suggest
            continue
        where = f"industry pack '{pack.name}'" + (" (this segment's industry in Stage 2)" if from_fit else "")
        for item in pack.revenue_drivers:
            if p := dt.classify_text(f"{item.name} {item.definition}"):
                out.append({"pattern": p, "text": item.name, "where": where, "segment_scoped": from_fit})
    return out


# ------------------------------------------------------------------ street (broker forecasts)
def _street_lines(run_id: str | None, industry: str = "") -> dict[str, dict[str, dict[str, float]]]:
    """metric -> broker -> period -> value (uploaded reports; iterating a metric gives its brokers).
    Empty when nothing can be read: no broker range is then used, and the spread notes say they come from
    the history alone."""
    if not run_id:
        return {}
    try:
        from erw.services import research_docs as docs

        lines = docs.forecast_lines(run_id, industry=industry or None)
    except Exception:  # noqa: BLE001
        return {}
    return {
        str(ln["metric"]): {
            str(b): {str(p): float(v) for p, v in (vals or {}).items() if dt._f(v) is not None}
            for b, vals in sorted((ln.get("brokers") or {}).items())
        }
        for ln in lines
    }


def street_range(
    street: dict[str, dict[str, dict[str, float]]], metric: str, label: str, periods: list[str]
) -> dict[str, Any] | None:
    """Half the range of the brokers' growth for ``metric`` in the first of ``periods`` that two or more
    brokers forecast along with the year before (their own growth, so different bases do not mix)."""
    vals = street.get(metric) or {}
    if len(vals) < 2:
        return None
    for p in periods:
        y = dt.fy(p)
        prev = f"FY{int(y[2:6]) - 1}" if re.match(r"^FY\d{4}$", y) else ""
        gs = {
            b: v[y] / v[prev] - 1
            for b, v in vals.items()
            if dt._f(v.get(y)) is not None and dt._f(v.get(prev)) and v[prev] > 0
        }
        if len(gs) >= 2:
            return {
                "metric": metric,
                "label": f"{label} growth",
                "period": p,
                "brokers": sorted(gs),
                "half_range": round((max(gs.values()) - min(gs.values())) / 2, 6),
            }
    return None


def street_range_rates(
    street: dict[str, dict[str, dict[str, float]]], periods: list[str]
) -> dict[str, Any] | None:
    """As street_range, from the brokers' revenue growth rates themselves (``revenue_growth``)."""
    vals = street.get("revenue_growth") or {}
    for p in periods:
        y = dt.fy(p)
        gs = {b: float(v[y]) for b, v in vals.items() if dt._f(v.get(y)) is not None}
        if len(gs) >= 2:
            return {
                "metric": "revenue_growth",
                "label": "revenue growth",
                "period": p,
                "brokers": sorted(gs),
                "half_range": round((max(gs.values()) - min(gs.values())) / 2, 6),
            }
    return None


def guided_levels(guidance: list[dict[str, Any]], metric: str) -> dict[str, dict[str, Any]]:
    """Accepted guidance for a level KPI's fiscal year end: "FY2026" -> {value, source}."""
    out: dict[str, dict[str, Any]] = {}
    for g in guidance or []:
        if not metric or g.get("metric") != metric or not re.match(r"^FY\d{4}$", str(g.get("period") or "")):
            continue
        v = dt._f(g.get("value"))
        if v is None:
            continue
        who = g.get("cited_by") or g.get("doc_title") or "accepted guidance"
        out[str(g["period"])] = {"value": v, "source": f"{g.get('label') or metric}, {who}"}
    return out


# ------------------------------------------------------------------ the agent
NEED_TEXT = {
    "market_share": "market size history (Segments & KPIs tab or an upload)",
    "units_price": "unit volumes (units shipped, deliveries, tons ...)",
    "subscribers_arpu": "subscriber / member / user counts",
    "arr": "ARR (annual recurring revenue)",
    "stores": "store / location counts",
    "balance_yield": "average balances (loans, deposits, AUM ...)",
    "base_rate": "volume through the platform (GMV, payment volume, bookings)",
    "components": "the segment's own revenue lines",
    "premiums_float": "net premiums earned, total investments and net investment income",
    "aum_flows": "assets under management and net flows",
    "rate_base": "the rate base",
    "production_decline": "production volumes",
    "property_noi": "same-property NOI growth",
}


WHOLE = re.compile(r"\b(?:total|company|firm|group|consolidated|overall|enterprise)\b", re.I)


def group_members(kpi: dict[str, Any], segs: list[dict[str, Any]]) -> list[str]:
    """Segments a company-wide KPI covers when no single segment owns it: every segment when its label says
    it is a total ("Total ending ARR", "Total loans") or its kind describes none of them (paid members of a
    retailer reporting by region), else the two or more segments its kind describes ("ARR" -> the digital
    / subscription segments). [] when the company has fewer than two segments."""
    if len(segs) < 2:
        return []
    ids = [str(s["line_id"]) for s in segs]
    if WHOLE.search(kpi["label"]):
        return ids
    rx = dt.KIND_AFFINITY.get(kpi["kind"])
    hits = [str(s["line_id"]) for s in segs if rx and re.search(rx, s["label"].lower())]
    return hits if len(hits) >= 2 else ids


def current_for(est: dict[str, dict[str, Any]], share: float) -> dict[str, Any] | None:
    """A tree's slice of the current-year estimate (erw.engine.quarters.estimate per case)."""
    base = est.get("base") or {}
    if dt._f(base.get("total")) is None:
        return None
    return {
        "fy": base["fy"],
        "period": base["period"],
        "revenue": {c: round(float(e["total"]) * share, 4) for c, e in est.items() if dt._f(e.get("total"))},
        "method": base["method"] + ("" if abs(share - 1) < 1e-9 else f", x {share:.1%} share of revenue"),
    }


class DriverTreeAgent:
    agent_id = "engine-driver-trees"
    stage = StageId.FORECAST

    @staticmethod
    def _bank(base: dict[str, Any], effective: dict[str, Any], t: Any) -> bool:
        """The run uses the bank template, or will once its base year is accepted (the industry module asks
        for it and Stage 3 has the lines): its tree is the template, not segment builds."""
        from erw.engine import bank_model
        from erw.ingest import industry_library

        if bank_model.is_bank(base):
            return True
        pack = str((effective.get(StageId.BUSINESS.key) or {}).get("industry_pack_id") or "")
        return industry_library.forecast_template(
            pack
        ) == bank_model.TEMPLATE and not bank_model.missing_lines(t)

    @staticmethod
    def _retail(ctx: AgentContext, base: dict[str, Any], effective: dict[str, Any], t: Any) -> bool:
        """Whether the run uses the retail template, or will once its base year is accepted."""
        from erw.agents.stage4_forecast import retail_block
        from erw.engine import retail_model
        from erw.ingest import industry_library

        if retail_model.is_retail(base):
            return True
        pack = str((effective.get(StageId.BUSINESS.key) or {}).get("industry_pack_id") or "")
        if industry_library.forecast_template(pack) != retail_model.TEMPLATE:
            return False
        return retail_block(ctx, t, effective.get("history") or {}, base, pack)[0] is not None

    @staticmethod
    def _saas_build(
        base: dict[str, Any], effective: dict[str, Any], t: Any, facts: list[dict[str, Any]]
    ) -> str:
        """The SaaS template's revenue build (its label) when the run uses it, or will once its base year is
        accepted, and revenue is built from a SaaS measure; "" when revenue is the general line (segment
        trees then still apply)."""
        from erw.engine import model3, saas_model
        from erw.ingest import industry_library

        sa = base.get("saas") if saas_model.is_saas(base) else None
        if sa is None:
            pack = str((effective.get(StageId.BUSINESS.key) or {}).get("industry_pack_id") or "")
            if industry_library.forecast_template(pack) != saas_model.TEMPLATE or not model3.is_detailed(
                base
            ):
                return ""
            name = str(((effective.get(StageId.BRIEF.key) or {}).get("company") or {}).get("name") or "")
            sa = saas_model.saas_base(t, facts, base, name)
        if (sa or {}).get("revenue_mode", "total") == "total":
            return ""
        return str(sa.get("mode_label") or saas_model.MODE_LABELS[sa["revenue_mode"]])

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        from erw.engine import quarters

        effective = ctx.input.effective()
        facts = (effective.get("history") or {}).get("facts") or []
        t = history_table(facts)
        current = ctx.current_payload or {}
        base = (current.get("schedules") or {}).get("base") or base_year(t)
        if not base or not base.get("periods"):
            return []
        if not base.get("current_year_rule"):  # the base year is still a proposal when both agents run once
            from erw.ingest import industry_library

            pack = str((effective.get(StageId.BUSINESS.key) or {}).get("industry_pack_id") or "")
            rule = industry_library.current_year_rule(pack)
            base = {**base, "current_year_rule": rule} if rule else base
            grow = industry_library.growth_default(pack)
            base = {**base, "growth_rule": grow} if grow and not base.get("growth_rule") else base
        if self._bank(base, effective, t):
            ctx.notes.append(
                "Bank: no segment revenue trees. The bank forecast template is the Stage 2 bank driver tree "
                "(interest income from yields on loans and other earning assets, interest expense from "
                "deposit and funding costs, fees by line, efficiency, credit): see the driver tree panel."
            )
            return []
        if self._retail(ctx, base, effective, t):
            ctx.notes.append(
                "Retail: no segment revenue trees. The retail forecast template builds sales from comparable "
                "sales, new stores and other income: see the Schedules tab."
            )
            return []
        saas_build = self._saas_build(base, effective, t, facts)
        if saas_build:
            ctx.notes.append(
                "SaaS: no segment revenue trees. The SaaS forecast template builds revenue "
                f"({saas_build}): see the Schedules tab."
            )
            return []
        fresh = base_year(t) or {}
        if not base.get("segments") and fresh.get("segments"):
            ctx.notes.append(
                "Stage 3 now has segment lines the accepted base year lacks: re-accept schedules.base to "
                "build revenue by segment."
            )
        have = set(((current.get("schedules") or {}).get("driver_trees") or {}).keys())
        periods: list[str] = list(base["periods"])
        base_fy = dt.fy(base.get("label") or "")
        base_end = base.get("fy_end") or ""
        rev0 = float(base["revenue"])
        segs = [s for s in base.get("segments") or [] if dt._f(s.get("value")) is not None]
        try:
            from erw.ingest.kpi_vocab import industry_of

            industry = industry_of(effective.get("business") or {})
        except Exception:  # noqa: BLE001
            industry = ""
        kpis = _kpis(t, ctx.run_id, industry, facts)
        from erw.engine import model_guide as mg

        guide = mg.resolve(effective.get("business") or {}, facts, current)
        guide_patterns = [str(p) for p in (guide.get("build") or {}).get("patterns") or []]
        # a measure whose build belongs to some industries only (backlog: the order book) drives a build
        # where the industry's guide names it; elsewhere it stays a KPI for reference
        kpis = [
            k
            for k in kpis
            if (kind_build := dt.PATTERN_FOR_KIND.get(k["kind"])) not in dt.GUIDE_ONLY
            or kind_build in guide_patterns
        ]
        from erw.ingest import industry_library as library

        book_rule = library.order_book_rule(str(guide.get("module") or ""))
        if said := mg.build_note(guide):
            ctx.notes.append(said)
        hints = _hints(effective)
        street = _street_lines(ctx.run_id, industry)
        gross = base.get("gross_profit") is not None
        # the current year from reported quarters + accepted guidance (what an anchored build starts from)
        block = (current.get("schedules") or {}).get("current_year") or quarters.current_year_block(
            facts, base, t.fy_ends, current.get("guidance_track") or []
        )
        est = {
            c: e
            for c in dt.CASES
            if (e := quarters.estimate(block, current.get("guidance_track") or [], c))
            and dt._f(e.get("total")) is not None
        }
        proposals: list[Proposal] = []
        # targets: (key, target, label, base revenue, segment or None, members, kpis)
        targets: list[
            tuple[str, str, str, float, dict[str, Any] | None, list[str], list[dict[str, Any]]]
        ] = []
        groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        if segs:
            for s in segs:
                mine = [k for k in kpis if _assign(k, segs) == s["line_id"]]
                targets.append(
                    (
                        dt.tree_key(s["line_id"], s.get("label") or ""),
                        f"{dt.SEG_PREFIX}{s['line_id']}",
                        s.get("label") or s["line_id"],
                        float(s["value"]),
                        s,
                        [],
                        mine,
                    )
                )
            for k in kpis:
                if _assign(k, segs) is None and (members := group_members(k, segs)):
                    groups.setdefault(tuple(members), []).append(k)
        else:
            targets.append(("total_revenue", dt.TOTAL_TARGET, "Total revenue", rev0, None, [], kpis))
        by_id = {str(s["line_id"]): s for s in segs}
        for member_ids, mine in groups.items():
            members = list(member_ids)
            label = (
                "All segments"
                if len(members) == len(segs)
                else " + ".join(str(by_id[m].get("label") or m) for m in members)
            )
            gkey = dt.tree_key("group:" + "+".join(members), f"group {label}")
            targets.append(
                (
                    gkey,
                    f"{dt.GROUP_PREFIX}{gkey}",
                    label,
                    sum(float(by_id[m]["value"]) for m in members),
                    None,
                    list(members),
                    mine,
                )
            )
        used: dict[str, str] = {}
        seg_chosen: dict[str, str] = {}
        group_trees: list[tuple[dict[str, Any], Proposal]] = []
        for order, (key, target, label, value, seg, members, mine) in enumerate(targets):
            is_group = bool(members)
            if is_group:
                hist: dict[str, float] = {}
                for end in t.fy_ends:
                    vals = [t.flow(m, end) for m in members]
                    if all(v is not None for v in vals):
                        hist[fy_label(end)] = round(sum(v for v in vals if v is not None), 6)
                rev = hist
            else:
                rev = _by_fy(t.flows.get(seg["line_id"] if seg else "revenue") or {})
            rev.setdefault(base_fy, value)
            whole = not seg and (not is_group or len(members) == len(segs))
            series: dict[str, dt.Series] = {
                "revenue": dt.Series(
                    "revenue",
                    label,
                    "usd_m",
                    rev,
                    source=seg["line_id"] if seg else ("revenue" if whole else "+".join(members)),
                    street_metric=f"seg.{_slug(label)}" if seg else ("revenue" if whole else ""),
                )
            }
            evidence = [
                Evidence(
                    source_type="stage3",
                    ref=seg["line_id"] if seg else "revenue",
                    locator=str((seg or {}).get("source") or (base.get("sources") or {}).get("revenue", ""))[
                        :200
                    ],
                )
            ]
            facts_used: list[str] = []
            if seg:
                m = _margin_series(t, seg, rev, gross)
                if m:
                    series[m.name] = m
                    facts_used.append(f"its {m.label.split(': ', 1)[-1]}")
                series |= _components(t, seg, base_end)
            for k in sorted(mine, key=_kpi_order):
                name = k["kind"]
                if name in series:
                    continue
                series[name] = dt.Series(
                    name,
                    k["label"],
                    "pct" if name in dt.RATE_KINDS else "usd_m" if name in dt.MONEY_KINDS else "count",
                    k["values"],
                    source=k["source"],
                    street_metric=k["street_metric"],
                    quarters=k.get("quarters") or {},
                    guided=guided_levels(current.get("guidance_track") or [], k["street_metric"])
                    if name in dt.LEVEL_SERIES.values()
                    else {},
                )
                evidence.append(k["evidence"])
            share = value / rev0 if rev0 else 0.0
            cur = current_for(est, share) if (not seg) else None
            tree = dt.new_tree(key, target, label, base_fy, value, series, order, members, cur)
            fwd = [p for p in periods if not est or p != (est.get("base") or {}).get("period")]
            rng = street_range(street, series["revenue"].street_metric, f"{label} revenue", fwd) or (
                street_range_rates(street, fwd) if whole else None
            )
            if rng:
                tree["street_range"] = rng
            if is_group:
                tree["order"] = -1  # the company-wide build first
            offer = [p for p in guide_patterns if p in dt.ENTER_ONLY and not dt.PATTERNS[p].needs]
            if offer:
                tree["offer"] = offer
            options = dt.applicable(tree)
            book_gap = dt.order_book_gap(tree, book_rule) if "order_book" in options else ""
            if book_gap:
                options = [p for p in options if p != "order_book"]
            # a build of the whole company's revenue (premiums plus investment income) fits no one segment
            total = not seg and abs(value - rev0) <= 0.02 * abs(rev0)
            options = [p for p in options if p not in dt.WHOLE_COMPANY or total]
            # choose: the data-backed operating pattern ranked first, else components, else growth; the
            # industry's own build (its model guide) comes before the general ones
            chosen, why = "growth", ""
            data_patterns = [
                p
                for p in options
                if p not in ("growth", "custom", "components")
                and p not in dt.ENTER_ONLY
                and p not in dt.ALTERNATIVE_ONLY
            ]
            ranked = sorted(
                data_patterns,
                key=lambda p: (
                    guide_patterns.index(p) if p in guide_patterns else 99,
                    min(
                        (
                            dt.KIND_RANK.index(k)
                            for k, v in dt.PATTERN_FOR_KIND.items()
                            if v == p and k in dt.KIND_RANK
                        ),
                        default=99,
                    ),
                ),
            )
            if ranked:
                chosen = ranked[0]
                kind_series = [s for s in series.values() if dt.PATTERN_FOR_KIND.get(s.name) == chosen]
                src = kind_series[0] if kind_series else None
                years = sorted(src.values) if src else []
                anchor = dt.quarter_anchor(tree, chosen) if src and base_fy not in src.values else None
                if anchor:
                    why = (
                        f"{dt.PATTERNS[chosen].label} applies: {src.label} is reported by quarter "  # type: ignore[union-attr]
                        f"({quarter_span(src.quarters)}, {src.source}), so the build starts from "  # type: ignore[union-attr]
                        f"{anchor['quarter']}: {anchor['fy']} year end {anchor['method']}, and "
                        f"{anchor['fy']}E "
                        f"revenue is {cur['method'] if cur else 'year-to-date + remaining quarters'}."
                    )
                else:
                    why = (
                        f"{dt.PATTERNS[chosen].label} applies: {src.label if src else 'the KPI'} is reported "
                        f"{years[0]}-{years[-1]} ({src.source if src else ''}), so revenue is built from it "
                        "and the implied rate is read from history."
                        if years
                        else f"{dt.PATTERNS[chosen].label} applies."
                    )
                if src:
                    used[dt.node_key(src.label)] = (
                        f"Drives the revenue build '{label}' ({dt.PATTERNS[chosen].label})"
                    )
            elif "components" in options:
                chosen = "components"
                parts = [s.label for n, s in series.items() if n.startswith("component:")]
                why = (
                    f"The segment reports its revenue in parts ({' + '.join(parts)}) that add up to its "
                    f"{base_fy} revenue, so each part gets its own growth."
                )
            if book_gap:
                ctx.notes.append(f"Order book not offered for {label}: {book_gap}.")
                if is_group and chosen == "growth":
                    continue
            elif "order_book" in options and "backlog" in series:
                ob = dt.order_book_history(rev, series["backlog"].values)
                b0 = ob["backlog"].get(base_fy) or 0.0
                ctx.notes.append(
                    f"Orders and backlog for {label}: {series['backlog'].label} {b0:,.0f} at {base_fy} "
                    f"({b0 / value:.0%} of the year's revenue), book-to-bill "
                    f"{ob['book_to_bill'][base_fy]:.2f} (orders = revenue plus the change in backlog). "
                    + (
                        "The order-book build is shown as a check, not used: with segments the build "
                        "would replace each segment's own."
                        if is_group
                        else "The order-book build is offered as an alternative in the Revenue build "
                        "panel, not the default: in the back-test it did not beat growth at the "
                        "through-cycle rate."
                    )
                )
                if is_group and chosen == "growth":
                    continue
            if is_group and chosen == "growth":
                # a company-wide KPI that cannot anchor a build: no group tree (the members keep theirs)
                ctx.notes.append(
                    f"Company-wide KPIs for {label} ("
                    + ", ".join(k["label"] for k in mine)
                    + ") cannot start a build yet: "
                    + "; ".join(_unanchored_text(s) for n, s in series.items() if n in dt.PATTERN_FOR_KIND)
                    + ". They are listed with the KPIs."
                )
                continue
            if key in have:
                if not is_group and seg:
                    seg_chosen[seg["line_id"]] = str(
                        (((current.get("schedules") or {}).get("driver_trees") or {}).get(key) or {}).get(
                            "pattern"
                        )
                        or "growth"
                    )
                continue
            from erw.ingest import industry_library

            deal_txt = ""
            level = dt.LEVEL_SERIES.get(chosen, chosen)  # the stores pattern's level is its own series
            # the report's figure is the company's: one segment takes it only when no other has this KPI
            holders = sum(any(k["kind"] == level for k in tg[6]) for tg in targets)
            if level in series and level in industry_library.acquired_series():
                added = (
                    history_rules.acquired_level(t, level, series[level].label, base_end)
                    if whole or holders == 1
                    else None
                )
                if added and added < (dt._f(series[level].values.get(base_fy)) or 0.0):
                    tree["acquired"] = {level: added}
                    deal_txt = (
                        f" {series[level].label} at {base_fy} includes {added:,.0f} added by acquisitions "
                        "(annual report): the default growth starts without them."
                    )
                elif history_rules.material_deals(t, base_end):
                    deal_txt = (
                        f" {base_fy} includes a material acquisition or divestiture, and the filings read do "
                        f"not say what it did to {series[level].label.lower()}: that growth is as reported."
                    )
            if dt.steps_only(base):
                tree["case_step"] = True
            if base.get("growth_rule"):
                tree["growth_rule"] = base["growth_rule"]  # an industry's default growth path (the cycle)
            tree = dt.build(tree, chosen, periods)
            for n in tree["nodes"]:
                # a driver with no series of its own (net new ARR in an ARR build): brokers' line by its name
                if not n.get("street_metric") and n["key"] in dt.PATTERN_FOR_KIND:
                    key_m = _canonical(n["label"], "")
                    n["street_metric"] = key_m if key_m.startswith(("kpi.", "fin.")) else ""
            g = dt.last_growth(rev, base_fy)
            # operating KPIs the company reports but with no base-year value (e.g. only quarters after it)
            unanchored = [
                s
                for n, s in series.items()
                if n in dt.PATTERN_FOR_KIND and dt._f(s.values.get(base_fy)) is None
            ]
            growth_txt = f": last year {g:.1%}, fading to {dt.TERMINAL_GROWTH:.0%}." if g is not None else "."
            if chosen == "growth" and unanchored:
                why = (
                    "; ".join(_unanchored_text(s) for s in unanchored)
                    + f", with no {base_fy} figure, so it cannot anchor a build from the {base_fy} base "
                    f"year yet (add its {base_fy} value on the Segments & KPIs tab, or rebuild once a full "
                    "year is reported); it is shown below for reference. Until then revenue grows at a rate"
                    + growth_txt
                )
            elif chosen == "growth":
                why = (
                    "No operating driver is reported for this "
                    + ("segment" if seg else "company")
                    + " on its own (no units, subscribers, ARR, stores, balances, volumes or market data for "
                    + ("it" if seg else "the company")
                    + " in Stage 3 or the uploads), so revenue grows at a rate"
                    + growth_txt
                )
            if seg:
                seg_chosen[seg["line_id"]] = chosen
            if any(n["key"] in dt.MARGIN_NODES for n in tree["nodes"]):
                mnode = next(n for n in tree["nodes"] if n["key"] in dt.MARGIN_NODES)
                why += (
                    f" Segment margin from {facts_used[0] if facts_used else 'its reported costs'} "
                    f"({mnode['base']:.1%} in {base_fy}) feeds the margin mix."
                    if dt._f(mnode.get("base")) is not None
                    else ""
                )
            alternatives: list[dict[str, str]] = []
            seg_hints = _pack_hints(effective.get("business") or {}, label if seg else None)
            for h in [*hints, *seg_hints]:
                if not h.get("segment_scoped") and not _hint_matches(h, label, [x[2] for x in targets]):
                    continue
                if h["pattern"] == chosen:
                    why += f" {_first_upper(h['where'])} '{h['text']}' names the same driver."
                    continue
                if any(a["pattern"] == h["pattern"] for a in alternatives):
                    continue
                ok = h["pattern"] in options
                alternatives.append(
                    {
                        "pattern": h["pattern"],
                        "reason": f"{_first_upper(h['where'])} '{h['text']}' suggests "
                        f"{dt.PATTERNS[h['pattern']].label.lower()}"
                        + (
                            "; the data is there: switch to it."
                            if ok
                            else next(
                                (
                                    f"; {_unanchored_text(s)}, with no {base_fy} figure yet."
                                    for s in unanchored
                                    if dt.PATTERN_FOR_KIND.get(s.name) == h["pattern"]
                                ),
                                f"; add {NEED_TEXT.get(h['pattern'], 'its history')} to build it.",
                            )
                        ),
                    }
                )
            for p in options:
                if p not in (chosen, "growth", "custom") and not any(a["pattern"] == p for a in alternatives):
                    alternatives.append(
                        {
                            "pattern": p,
                            "reason": f"Your inputs: {dt.PATTERNS[p].explain}"
                            if p in dt.ENTER_ONLY
                            else f"Offered, not the default: {dt.PATTERNS[p].explain}"
                            if p in dt.ALTERNATIVE_ONLY
                            else "The data for it is there too.",
                        }
                    )
            covered = [
                m
                for m in [series["revenue"].street_metric, *[s.street_metric for s in series.values()]]
                if m in street
            ]
            if covered:
                brokers = sorted({b for m in covered for b in street[m]})
                why += f" Street values shown from {', '.join(brokers)}."
            tree["reason"] = f"{why}{deal_txt}".strip()
            tree["alternatives"] = alternatives
            tree["evidence"] = [e.model_dump(mode="json") for e in evidence]
            prop = Proposal(
                agent_id=self.agent_id,
                target_path=f"schedules.driver_trees.{key}",
                proposed_value=tree,
                rationale=f"Revenue build for {label}: {dt.PATTERNS[chosen].label}. {why}{deal_txt}".strip(),
                evidence=evidence,
                claim_type=ClaimType.ANALYST_ASSUMPTION,
                confidence=0.6 if chosen != "growth" else 0.4,
            )
            if is_group:
                group_trees.append((tree, prop))
            else:
                proposals.append(prop)
        # a group build drives its members unless one of them has a better build of its own
        for tree, prop in group_trees:
            own = {m: seg_chosen.get(m, "growth") for m in tree.get("members") or []}
            better = [by_id[m].get("label") or m for m, pat in own.items() if pat != "growth"]
            if better:
                tree["active"] = False
                tree["reason"] += (
                    f" Proposed switched off: {', '.join(better)} already "
                    f"{'has' if len(better) == 1 else 'have'} a build from its own KPIs; switch this on to "
                    "use the company-wide build instead."
                )
            else:
                tree["reason"] += (
                    " It sets the growth of "
                    + ", ".join(str(by_id[m].get("label") or m) for m in tree.get("members") or [])
                    + "; their own builds below keep feeding the margin mix."
                )
            prop.rationale = (
                f"Revenue build for {tree['label']}: {dt.PATTERNS[tree['pattern']].label}. {tree['reason']}"
            )
            prop.proposed_value = tree
            proposals.insert(0, prop)
        # segments whose own reason would say "no KPI" while a group build covers them
        member_of = {
            m: tree["label"] for tree, _ in group_trees if tree.get("active", True) for m in tree["members"]
        }
        for prop in proposals:
            tv = prop.proposed_value
            sid = str(tv.get("target") or "").removeprefix(dt.SEG_PREFIX)
            if sid in member_of and tv.get("pattern") == "growth":
                tv["reason"] += (
                    f" The company-wide build '{member_of[sid]}' sets this segment's growth while it is on."
                )
                prop.rationale = (
                    f"Revenue build for {tv['label']}: {dt.PATTERNS['growth'].label}. {tv['reason']}"
                )
        inventory = kpi_inventory(t, facts, used)
        if inventory and (current.get("schedules") or {}).get("kpis") != inventory:
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="schedules.kpis",
                    proposed_value=inventory,
                    rationale=f"{len(inventory)} KPI line(s) approved in Stage 3, each with what the "
                    "forecast does with it: "
                    + "; ".join(f"{r['label']}: {r['used'].split(':')[0].lower()}" for r in inventory[:8])
                    + ("; ..." if len(inventory) > 8 else ""),
                    evidence=[Evidence(source_type="stage3", ref=r["line"]) for r in inventory[:10]],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.9,
                )
            )
        return proposals


def _hint_matches(h: dict[str, Any], label: str, labels: list[str]) -> bool:
    """A Stage 2 / pack hint naming a segment applies to that segment only; one naming none of them
    applies to every tree (it only ever becomes an alternative or a supporting note)."""
    words = _tokens(h["text"])
    named = [lb for lb in labels if _tokens(lb) & words]
    return not named or label in named


register_extra(DriverTreeAgent())
