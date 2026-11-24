"""Agents that read the run's uploaded research documents (``erw.services.research_docs``).

They run after each stage's main agent (registered with :func:`erw.agents.base.register_extra`) and only
propose; nothing enters a payload until the analyst accepts it in the agent panel.

* **Stage 3** (:class:`DocKpiAgent`): segment and KPI lines the company reports outside its XBRL (any
  industry: ARR for software, comparable sales for a retailer, net interest margin for a bank, deliveries
  for a carmaker...) as Stage 3 facts on the Segments & KPIs tab, in the same fact shape as the spreadsheet
  import. Values come from earnings-call transcripts first, then the "actual" columns of broker tables.
  Measures that belong to other industries are left out unless the company reports them (the run
  history notes say which, and why). Claim type ``reported_fact``.

Only documents about the run's company are read for numbers; documents about a related company are
context for Stage 2, and documents about neither are left out (the upload list shows why, and the analyst
can include them).
* **Stage 4** (:class:`StreetForecastAgent`): which lines the brokers forecast and each broker's numbers by
  year, one proposal per line into ``street_estimates[]`` (claim type ``consensus``), set against your own
  growth and margin inputs; and company guidance into ``guidance_track[]`` (claim type ``guidance``).
* **Stage 5** (:class:`BrokerValuationAgent`): each broker's rating, price target, valuation method,
  multiple and basis, WACC and terminal growth, one proposal per broker into ``street_views[]`` (claim
  type ``consensus``; the broker's opinion, not a fact).
"""

from __future__ import annotations

import re
from typing import Any

from erw.agents.base import AgentContext, register_extra
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.ingest import kpi_vocab as kv
from erw.ingest.research_extract import segment_slug
from erw.services import research_docs as docs
from erw.services.scorecard import share_price

PCT = {"pct"}


def _evidence(src: dict[str, Any]) -> Evidence:
    page = src.get("page")
    return Evidence(
        doc_id=src.get("doc_id"),
        source_type="upload",
        ref=src.get("doc_title") or src.get("filename") or "",
        page=str(page) if page else None,
        locator=f"p.{page}" if page else "",
        quote=str(src.get("quote") or "")[:240],
    )


def _fmt(v: float | None, unit: str) -> str:
    if v is None:
        return "n/a"
    if unit in PCT:
        return f"{v:.1%}"
    if unit == "usd":
        return f"${v:,.2f}"
    if unit == "x":
        return f"{v:.1f}x"
    if unit == "usd_m":
        return f"${v:,.0f}m"
    return f"{v:,.0f}"


def _label(metric: str, label: str) -> str:
    names = {
        "revenue": "Revenue",
        "revenue_growth": "Revenue growth",
        "gross_margin": "Gross margin",
        "operating_margin": "Operating margin",
        "operating_income": "Operating income",
        "eps": "EPS",
        "fcf": "Free cash flow",
        "capex": "Capex",
        "net_income": "Net income",
        "ebitda": "EBITDA",
        "tax_rate": "Tax rate",
        "kpi.arr": "Total ending ARR",
        "kpi.net_new_arr": "Net new ARR",
        "kpi.rpo": "RPO",
    }
    return names.get(metric, label or metric)


def _industry(ctx: AgentContext) -> str:
    """The run's industry pack id from Stage 2 ("" when Stage 2 has not set one)."""
    try:
        return kv.industry_of(ctx.input.effective().get("business") or {})
    except Exception:  # noqa: BLE001 - an unreadable Stage 2 payload means "industry unknown"
        return ""


def _filed_measures(facts: list[dict[str, Any]]) -> set[str]:
    """Measures the company's own filings already give (Stage 3 facts), as seg./kpi./fin. keys."""
    from erw.services import company_measures as cm

    return cm.reported_keys(cm.build(facts))


def _doc_notes(ctx: AgentContext, industry: str, reported: set[str] | None = None) -> None:
    """Run-history notes: documents not used, and measures left out for industry fit."""
    for rec in docs.documents(ctx.run_id, with_text=False):
        state, why = docs.status(rec)
        if state != "used":
            what = "context only" if state == "related" else "not used"
            ctx.notes.append(f"Upload {rec.get('filename', '')}: {what} ({why}).")
    for m in docs.excluded_measures(ctx.run_id, industry, reported=reported)[:12]:
        ctx.notes.append(f"Left out {m.get('label') or m['metric']}: {m['reason']}.")


def _read_filing_kpis(ctx: AgentContext) -> None:
    """Refresh what the company's own filings name as its measures (10-K / 10-Q MD&A, earnings
    releases), so every stage's readers know what the company reports. Leaves a run-history note."""
    from erw.services import company_measures as cm

    company = (ctx.input.effective().get("brief") or {}).get("company") or {}
    if not (company.get("cik") or company.get("ticker")):
        return
    found, note = cm.refresh_filings(company)
    if note:
        ctx.notes.append(note)
        return
    named = list(dict.fromkeys(f.label for f in found if f.kind == "named"))
    other = len({f.key for f in found} - {f.key for f in found if f.kind == "named"})
    if found:
        ctx.notes.append(
            "The company's own filings (MD&A and earnings releases)"
            + (f" name these key metrics: {', '.join(named[:8])}" if named else " name no key metrics")
            + (f"; {other} more operating measure(s) appear in their tables and text" if other else "")
            + ". Measures the company reports are used whatever its industry."
        )


# ------------------------------------------------------------------ Stage 3
class DocKpiAgent:
    agent_id = "doc-extract"
    stage = StageId.HISTORY

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        from erw.ingest.user_import import Line, Table, import_proposals
        from erw.ingest.user_import import Period as UPeriod

        current = list((ctx.current_payload or {}).get("facts") or [])
        industry = _industry(ctx)
        _read_filing_kpis(ctx)
        filed = _filed_measures(current)
        rows = docs.reported_kpis(ctx.run_id, industry=industry, reported=filed)
        if docs.documents(ctx.run_id, with_text=False):
            _doc_notes(ctx, industry, filed)
        if not rows:
            return []
        have_segments = {
            segment_slug(str(f.get("line_label") or ""))
            for f in current
            if f.get("statement") == "segments" and f.get("line_label")
        }
        by_doc: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            if r["metric"].startswith("seg.") and _covered(r["metric"][4:], have_segments):
                continue  # the filing's own segment line is already there
            if _base(r["metric"]) == "seg.total":
                continue  # the total of a breakdown: the same figure as the line it totals
            by_doc.setdefault(r["doc_title"], []).append(r)
        names = _line_names([r for items in by_doc.values() for r in items])
        proposals: list[Proposal] = []
        for title, items in by_doc.items():
            periods: list[UPeriod] = []
            index: dict[str, int] = {}
            for r in items:
                if r["period"] not in index:
                    q = int(r["period"][1]) if r["period"].startswith("Q") else 0
                    fy = int(r["period"][-4:])
                    index[r["period"]] = len(periods)
                    periods.append(UPeriod(r["period"], "Q" if q else "FY", fy, q))
            lines: dict[str, Line] = {}
            for r in items:
                slug = r["metric"].split(".", 1)[1]
                key = f"doc.segments.{slug}"
                # a growth rate is its own line ("RPO growth"), a ratio never a dollar amount
                growth = r["metric"].endswith("_growth")
                unit = (
                    "pure"
                    if growth or r["unit"] == "pct"
                    else {"usd_m": "USD", "usd": "USD/shares"}.get(r["unit"], "count")
                )
                ln = lines.setdefault(key, Line(names[r["metric"]], "segments", key, False, 0, "", unit))
                k = index[r["period"]]
                ln.values[k] = r["value"]  # $ millions (the table's scale) or the unit as stated
                ln.cells[k] = f"p.{r['page']}" + (
                    f" (cited by {r['source']})" if r["source"] != "company" else ""
                )
            table = Table(title, 1_000_000, "USD", periods, list(lines.values()))
            props, notes = import_proposals([table], current, title)
            src_by_line = {f"doc.segments.{r['metric'].split('.', 1)[1]}": r for r in items}
            for p in props:
                p.agent_id = self.agent_id
                key = (p.proposed_value or [{}])[0].get("line_item", "")
                src = src_by_line.get(key)
                if src:
                    r = src
                    p.evidence = [_evidence(r)]
                    p.rationale = (
                        f"{names[r['metric']]} from your upload {title} (p.{r['page']}). "
                        + p.rationale.split(": ", 1)[-1]
                        + " No line from the SEC filings in this run matches it; shown on the Segments & KPIs"
                        + " tab."
                    )
                    if r["source"] != "company":
                        p.rationale += f" Figure as quoted by {r['source']}, not the company's own document."
            proposals += props
            ctx.notes += [n for n in notes if "already in the run" in n]
        return proposals


def _base(metric: str) -> str:
    return metric[: -len("_growth")] if metric.endswith("_growth") else metric


LEAD_IN = re.compile(
    r"^(?:(?:the|our|total|ending|year[- ]over[- ]year|yoy|sequential|increase in|growth in|decline in|"
    r"change in)\s+)+",
    re.I,
)


def _line_names(rows: list[dict[str, Any]]) -> dict[str, str]:
    """One name per line, whatever each document calls it: "Customer Group subscription revenue" in one
    call and "customer group subscription revenue" in the next are one line with one label. A growth
    rate is named after its measure ("RPO growth"), so it is never read as the measure's level."""
    known = {
        "kpi.arr": "Total ending ARR",
        "kpi.net_new_arr": "Net new ARR",
        "kpi.rpo": "RPO",
    }
    base_names: dict[str, str] = {}
    # a level's own wording first, then a growth row's wording for measures seen only as growth
    for r in sorted(rows, key=lambda r: r["metric"].endswith("_growth")):
        base = _base(r["metric"])
        if base in base_names:
            continue
        fam = kv.family_of(base)
        if base in known:
            name = known[base]
        elif fam is not None and fam.key == base:
            name = fam.label
        else:
            text = LEAD_IN.sub("", str(r.get("label") or "").strip()).strip() or base.split(".", 1)[1]
            text = re.sub(r"\bAl(?=[- ]first)", "AI", text)  # OCR reads "AI" as "Al"
            name = text[:1].upper() + text[1:]
        base_names[base] = name
    return {
        r["metric"]: base_names[_base(r["metric"])] + (" growth" if r["metric"].endswith("_growth") else "")
        for r in rows
    }


def _covered(slug: str, have: set[str]) -> bool:
    return any(slug == h or (len(h) > 5 and (slug in h or h in slug)) for h in have)


# ------------------------------------------------------------------ Stage 4
def _own_inputs(payload: dict[str, Any]) -> dict[str, dict[str, float]]:
    """Base-case driver values the analyst has (driver -> {period: value})."""
    out: dict[str, dict[str, float]] = {}
    for a in payload.get("assumptions") or []:
        if a.get("case", "base") == "base":
            out[str(a.get("driver"))] = dict(a.get("values") or {})
    return out


DRIVER_OF = {
    "revenue_growth": "revenue_growth",
    "gross_margin": "gross_margin",
    "operating_margin": "ebit_margin",
}


def _year_of(period: str) -> str:
    return period.replace("FY", "")


class StreetForecastAgent:
    agent_id = "doc-street"
    stage = StageId.FORECAST

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        industry = _industry(ctx)
        hist = (ctx.input.effective().get("history") or {}).get("facts") or []
        filed = _filed_measures(list(hist))
        lines = docs.forecast_lines(ctx.run_id, industry=industry, reported=filed)
        guide = docs.guidance(ctx.run_id)
        if docs.documents(ctx.run_id, with_text=False):
            _doc_notes(ctx, industry, filed)
        if not lines and not guide:
            return []
        payload = ctx.current_payload or {}
        have = {(s.get("metric"), s.get("basis", "")) for s in payload.get("street_estimates") or []}
        mine = _own_inputs(payload)
        proposals: list[Proposal] = []
        for line in lines:
            if (line["metric"], line["basis"]) in have:
                continue
            fy = {
                b: {p: v for p, v in per.items() if p.startswith("FY")} for b, per in line["brokers"].items()
            }
            fy = {b: per for b, per in fy.items() if per}
            if not fy:
                continue
            years = sorted({p for per in fy.values() for p in per})
            parts = [
                f"{b}: " + ", ".join(f"{_year_of(p)} {_fmt(per[p], line['unit'])}" for p in years if p in per)
                for b, per in fy.items()
            ]
            name = _label(line["metric"], line["label"])
            basis = f" ({line['basis_label']})" if line.get("basis_label") else ""
            light = [
                f"{s['broker']} ({dp_label(s.get('note_type', ''))})"
                for s in line["sources"]
                if s.get("note_type") in ("read_through", "industry_deep_dive")
            ]
            vs = ""
            driver = DRIVER_OF.get(line["metric"])
            if driver and driver in mine:
                pairs = []
                for p in years:
                    yv = [per[p] for per in fy.values() if p in per]
                    mv = next((v for k, v in mine[driver].items() if p[2:] in k), None)
                    if yv and mv is not None:
                        avg = sum(yv) / len(yv)
                        pairs.append(
                            f"{_year_of(p)} yours {mv:.1%} vs brokers {avg:.1%} ({(mv - avg) * 100:+.1f}pp)"
                        )
                if pairs:
                    vs = " Against your base case: " + "; ".join(pairs) + "."
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="street_estimates[]",
                    proposed_value={
                        "metric": line["metric"],
                        "basis": line["basis"],
                        "basis_label": line.get("basis_label", ""),
                        "label": name + basis,
                        "unit": line["unit"],
                        "brokers": fy,
                        "sources": line["sources"],
                    },
                    rationale=(
                        f"{name}{basis} is forecast by {len(fy)} broker(s) in your uploads. "
                        + "; ".join(parts)
                        + "."
                        + vs
                        + (f" Lower weight: {', '.join(light)}." if light else "")
                        + (f" {line['basis_note']}" if line.get("basis_note") else "")
                    ),
                    evidence=[_evidence(s) for s in line["sources"]],
                    claim_type=ClaimType.CONSENSUS,
                    confidence=0.7,
                )
            )
        tracked = {(g.get("metric"), g.get("period")) for g in payload.get("guidance_track") or []}
        seen: set[tuple[str, str]] = set()
        for g in guide:
            key = (g["metric"], g["period"])
            if key in tracked or key in seen:
                continue
            seen.add(key)
            rng = (
                f"{_fmt(g['low'], g['unit'])} to {_fmt(g['high'], g['unit'])}"
                if g.get("low") is not None and g.get("high") is not None and g["low"] != g["high"]
                else _fmt(g["value"], g["unit"])
            )
            who = f" (as quoted by {g['cited_by']})" if g.get("cited_by") else ""
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="guidance_track[]",
                    proposed_value={
                        k: g.get(k)
                        for k in (
                            "metric",
                            "basis",
                            "label",
                            "period",
                            "value",
                            "unit",
                            "low",
                            "high",
                            "report_date",
                            "doc_title",
                            "page",
                            "cited_by",
                        )
                    },
                    rationale=f"Company guidance{who}: {_label(g['metric'], g['label'])} {g['period']} {rng}.",  # noqa: E501
                    evidence=[_evidence(g)],
                    claim_type=ClaimType.GUIDANCE,
                    confidence=0.8 if not g.get("cited_by") else 0.65,
                )
            )
        return proposals


# ------------------------------------------------------------------ Stage 5
class BrokerValuationAgent:
    agent_id = "doc-valuation"
    stage = StageId.VALUATION

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        all_views = docs.broker_views(ctx.run_id)
        views = []
        seen_brokers: set[str] = set()
        for v in all_views:  # newest first: each broker's latest call, with its history
            if v["broker"] not in seen_brokers:
                seen_brokers.add(v["broker"])
                views.append(v)
        if docs.documents(ctx.run_id, with_text=False):
            _doc_notes(ctx, _industry(ctx))
        payload = ctx.current_payload or {}
        have = {(v.get("broker"), v.get("report_date")) for v in payload.get("street_views") or []}
        price = share_price(
            {"share_price": (payload.get("inputs") or {}).get("share_price")}
        )  # {"value": ...}
        proposals = []
        for v in views:
            if (v["broker"], v["report_date"]) in have:
                continue
            rating = v.get("rating") or "rating not found"
            if v.get("rating_action") in ("upgrade", "downgrade") and v.get("prior_rating"):
                rating = f"{v['rating_action'].capitalize()}d to {rating} from {v['prior_rating']}"
            elif v.get("rating_action") == "initiate":
                rating = f"Initiated at {rating}"
            bits = [f"{v['broker']} ({v['report_date'] or 'undated'}): {rating}"]
            if v.get("price_target"):
                pt = f"PT ${v['price_target']:,.0f}"
                if v.get("prior_price_target"):
                    pt += f" (from ${v['prior_price_target']:,.0f})"
                if isinstance(price, (int, float)) and price > 0:
                    pt += f", {v['price_target'] / price - 1:+.0%} vs your share price"
                bits.append(pt)
            method = v.get("valuation_method") or ""
            if method:
                m = method
                if v.get("multiple"):
                    m += f" {v['multiple']:g}x"
                if v.get("multiple_basis"):
                    m += f" on {v['multiple_basis']}"
                bits.append(m)
            if v.get("wacc"):
                bits.append(f"WACC {v['wacc']:.1%}")
            if v.get("terminal_growth"):
                bits.append(f"terminal growth {v['terminal_growth']:.1%}")
            missing = [k for k in ("price_target", "valuation_method") if not v.get(k)]
            note = f" Not found in the text: {', '.join(missing).replace('_', ' ')}." if missing else ""
            if method and not v.get("multiple") and "DCF" not in method:
                note += " The multiple itself was not readable (check the page)."
            hist = v.get("history") or []
            if len(hist) > 1:
                note += (
                    " History: "
                    + "; ".join(
                        f"{h['report_date'] or 'undated'} {h.get('rating') or ''} "
                        + (f"${h['price_target']:,.0f}" if h.get("price_target") else "")
                        for h in hist
                    ).replace("  ", " ")
                    + "."
                )
            if v.get("stale"):
                note += f" Possibly stale: {v['stale_reason']}."
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="street_views[]",
                    proposed_value={
                        k: v.get(k)
                        for k in (
                            "broker",
                            "report_date",
                            "doc_id",
                            "doc_title",
                            "rating",
                            "rating_norm",
                            "price_target",
                            "prior_price_target",
                            "valuation_method",
                            "multiple",
                            "multiple_basis",
                            "wacc",
                            "terminal_growth",
                            "exit_multiple",
                            "page",
                            "quote",
                            "risks",
                            "prior_rating",
                            "rating_action",
                            "pt_action",
                            "note_type",
                            "weight",
                            "age_days",
                            "stale",
                            "stale_reason",
                            "history",
                        )
                    },
                    rationale="; ".join(bits) + "." + note,
                    evidence=[_evidence(v)],
                    claim_type=ClaimType.CONSENSUS,
                    confidence=(0.75 if not missing else 0.5) * (0.8 if v.get("stale") else 1.0),
                )
            )
        return proposals


def dp_label(note_type: str) -> str:
    from erw.ingest.doc_profile import NOTE_TYPES

    return NOTE_TYPES.get(note_type, note_type).lower()


register_extra(DocKpiAgent())
register_extra(StreetForecastAgent())
register_extra(BrokerValuationAgent())
