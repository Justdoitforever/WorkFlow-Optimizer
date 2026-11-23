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
LEVEL_KINDS = {"arr", "subscribers", "stores", "balance", "market"}
FLOW_KINDS = {"net_new_arr", "units", "gmv"}


def _quarterly(facts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Quarterly values of approved Stage 3 lines that are not the filing's segment lines (KPIs from
    calls and decks often come by quarter only): line key -> {label, quarters {"Q3 FY2026": v}, source}."""
    from erw.engine.statements import item_key

    out: dict[str, dict[str, Any]] = {}
    for f in facts:
        raw = str(f.get("line_item") or "")
        m = QUARTER_RE.match(str(f.get("period") or "").strip())
        v = _millions(f)
        if not m or v is None or raw.startswith(SEGMENT_PREFIX) or f.get("status", "approved") != "approved":
            continue
        year = int(m.group(2)) + (2000 if len(m.group(2)) == 2 else 0)
        row = out.setdefault(
            item_key(raw), {"label": f.get("line_label") or raw, "quarters": {}, "source": f.get("source")}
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
    for k in dict.fromkeys([*t.lines, *quarterly]):
        if k.startswith(SEGMENT_PREFIX):
            continue
        ln, q = t.lines.get(k) or {}, quarterly.get(k) or {}
        label = str(ln.get("label") or q.get("label") or k)
        kind = dt.classify_kpi(label)
        annual = t.flows.get(k) or t.stocks.get(k) or {}
        quarters = dict(q.get("quarters") or {})
        if not kind or not (annual or quarters):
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
    if run_id:
        try:
            from erw.services import research_docs as docs

            rows = docs.reported_kpis(run_id, industry=industry or None)
        except Exception:  # noqa: BLE001 - uploads are optional
            rows = []
        by_metric: dict[str, dict[str, Any]] = {}
        for r in rows:
            # kpi.* operating measures and fin.* family lines (a bank's loans, deposits)
            if not str(r.get("metric", "")).startswith(("kpi.", "fin.")) or not re.fullmatch(
                r"FY\d{4}", str(r.get("period"))
            ):
                continue
            kind = dt.classify_kpi(str(r.get("label") or "")) or dt.classify_kpi(
                str(r["metric"]).split(".", 1)[1].replace("_", " ")
            )
            if not kind or dt.node_key(str(r.get("label") or "")) in seen:
                continue
            item = by_metric.setdefault(
                r["metric"],
                {
                    "label": r.get("label") or r["metric"],
                    "kind": kind,
                    "values": {},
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
                item["values"][str(r["period"])] = v
        out += [v for v in by_metric.values() if v["values"]]
    return out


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
def _street_lines(run_id: str | None, industry: str = "") -> dict[str, list[str]]:
    """metric -> brokers that forecast it (uploaded reports)."""
    if not run_id:
        return {}
    try:
        from erw.services import research_docs as docs

        lines = docs.forecast_lines(run_id, industry=industry or None)
    except Exception:  # noqa: BLE001
        return {}
    return {str(ln["metric"]): sorted(ln.get("brokers") or {}) for ln in lines}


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
}


class DriverTreeAgent:
    agent_id = "engine-driver-trees"
    stage = StageId.FORECAST

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        effective = ctx.input.effective()
        facts = (effective.get("history") or {}).get("facts") or []
        t = history_table(facts)
        current = ctx.current_payload or {}
        base = (current.get("schedules") or {}).get("base") or base_year(t)
        if not base or not base.get("periods"):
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
        segs = [s for s in base.get("segments") or [] if dt._f(s.get("value")) is not None]
        try:
            from erw.ingest.kpi_vocab import industry_of

            industry = industry_of(effective.get("business") or {})
        except Exception:  # noqa: BLE001
            industry = ""
        kpis = _kpis(t, ctx.run_id, industry, facts)
        hints = _hints(effective)
        street = _street_lines(ctx.run_id, industry)
        gross = base.get("gross_profit") is not None
        proposals: list[Proposal] = []
        targets: list[tuple[str, str, str, float, dict[str, Any] | None]] = []
        if segs:
            for s in segs:
                targets.append(
                    (
                        dt.tree_key(s["line_id"], s.get("label") or ""),
                        f"{dt.SEG_PREFIX}{s['line_id']}",
                        s.get("label") or s["line_id"],
                        float(s["value"]),
                        s,
                    )
                )
        else:
            targets.append(("total_revenue", dt.TOTAL_TARGET, "Total revenue", float(base["revenue"]), None))
        unused = sorted({k["label"] for k in kpis if segs and _assign(k, segs) is None})
        if unused:
            ctx.notes.append(
                "Company-wide KPIs not matched to one segment (not used in a driver tree): "
                + ", ".join(unused)
                + ". Name the segment in the line's label on the Segments & KPIs tab to use it."
            )
        for order, (key, target, label, value, seg) in enumerate(targets):
            if key in have:
                continue
            rev = _by_fy(t.flows.get(seg["line_id"] if seg else "revenue") or {})
            rev.setdefault(base_fy, value)
            series: dict[str, dt.Series] = {
                "revenue": dt.Series(
                    "revenue",
                    label,
                    "usd_m",
                    rev,
                    source=seg["line_id"] if seg else "revenue",
                    street_metric=f"seg.{_slug(label)}" if seg else "revenue",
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
            mine = [k for k in kpis if (_assign(k, segs) == (seg or {}).get("line_id"))] if segs else kpis
            for k in sorted(mine, key=_kpi_order):
                name = k["kind"]
                if name in series:
                    continue
                series[name] = dt.Series(
                    name,
                    k["label"],
                    "usd_m" if name in ("arr", "net_new_arr", "balance", "gmv", "market") else "count",
                    k["values"],
                    source=k["source"],
                    street_metric=k["street_metric"],
                    quarters=k.get("quarters") or {},
                )
                evidence.append(k["evidence"])
            tree = dt.new_tree(key, target, label, base_fy, value, series, order)
            options = dt.applicable(tree)
            # choose: the data-backed operating pattern ranked first, else components, else growth
            chosen, why = "growth", ""
            data_patterns = [p for p in options if p not in ("growth", "custom", "components")]
            ranked = sorted(
                data_patterns,
                key=lambda p: min(
                    (
                        dt.KIND_RANK.index(k)
                        for k, v in dt.PATTERN_FOR_KIND.items()
                        if v == p and k in dt.KIND_RANK
                    ),
                    default=99,
                ),
            )
            if ranked:
                chosen = ranked[0]
                kind_series = [s for s in series.values() if dt.PATTERN_FOR_KIND.get(s.name) == chosen]
                src = kind_series[0] if kind_series else None
                years = sorted(src.values) if src else []
                why = (
                    f"{dt.PATTERNS[chosen].label} applies: {src.label if src else 'the KPI'} is reported "
                    f"{years[0]}-{years[-1]} ({src.source if src else ''}), so revenue is built from it and "
                    "the "
                    "implied rate is read from history."
                    if years
                    else f"{dt.PATTERNS[chosen].label} applies."
                )
            elif "components" in options:
                chosen = "components"
                parts = [s.label for n, s in series.items() if n.startswith("component:")]
                why = (
                    f"The segment reports its revenue in parts ({' + '.join(parts)}) that add up to its "
                    f"{base_fy} revenue, so each part gets its own growth."
                )
            tree = dt.build(tree, chosen, periods)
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
                    + " (no units, subscribers, ARR, stores, balances, volumes or market data in Stage 3 or "
                    "the uploads), so revenue grows at a rate" + growth_txt
                )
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
                    alternatives.append({"pattern": p, "reason": "The data for it is there too."})
            covered = [
                m
                for m in [series["revenue"].street_metric, *[s.street_metric for s in series.values()]]
                if m in street
            ]
            if covered:
                brokers = sorted({b for m in covered for b in street[m]})
                why += f" Street values shown from {', '.join(brokers)}."
            tree["reason"] = why.strip()
            tree["alternatives"] = alternatives
            tree["evidence"] = [e.model_dump(mode="json") for e in evidence]
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path=f"schedules.driver_trees.{key}",
                    proposed_value=tree,
                    rationale=f"Revenue build for {label}: {dt.PATTERNS[chosen].label}. {why}".strip(),
                    evidence=evidence,
                    claim_type=ClaimType.ANALYST_ASSUMPTION,
                    confidence=0.6 if chosen != "growth" else 0.4,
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
