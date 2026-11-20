"""Ranked candidate drivers for a run (the evidence behind each), and the analyst's confirmation.

Gathers what :mod:`erw.engine.driver_rank` scores: the brokers' forecast lines and their old / new
estimates and thesis sentences (:mod:`erw.services.research_docs`), the segments of the Stage 4 base year,
and the model itself for value sensitivity (Stage 4 payload, Stage 5 inputs). The result is stored in
the Stage 4 payload at ``schedules.driver_rank`` (``{ranked_at, candidates, excluded, brokers, step,
weights, confirmed, rejected}``) so the analyst's choices travel with the forecast; the revenue build
(:mod:`erw.engine.driver_tree`) and Stage 5 can read ``confirmed``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from erw.engine import driver_rank as dr
from erw.ingest import kpi_vocab as kv
from erw.ingest.research_extract import segment_slug
from erw.services import research_docs as docs

KEY = "driver_rank"


def _texts(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for rec in recs:
        if rec.get("doc_type") != "broker_report":
            continue
        broker = rec.get("broker") or rec.get("filename", "")
        for p in rec.get("points") or []:
            out.append({**p, "doc_id": rec["doc_id"], "broker": broker})
        v = rec.get("view") or {}
        for kind, field in (("rating", "rating_quote"), ("valuation", "quote")):
            if v.get(field):
                out.append(
                    {
                        "text": v[field],
                        "page": v.get("page"),
                        "doc_id": rec["doc_id"],
                        "broker": broker,
                        "kind": kind,
                    }
                )
    return out


def _company_drivers(payload: dict[str, Any]) -> list[str]:
    drivers = {str(a.get("driver")) for a in payload.get("assumptions") or []}
    out = []
    if "revenue_growth" in drivers or any(d.startswith("seg:") for d in drivers):
        out.append("revenue_growth")
    if "gross_margin" in drivers:
        out.append("gross_margin")
    if drivers & {"ebit_margin", "gross_margin"}:
        out.append("operating_margin")
    for d in ("capex_pct", "tax_rate"):
        if d in drivers:
            out.append(d)
    return out


def _label(key: str, cov: dict[str, Any], shares: dict[str, Any]) -> str:
    if key in dr.LABELS:
        return dr.LABELS[key]
    if key in shares:
        return str(shares[key]["label"])
    labels = (cov.get(key) or {}).get("labels") or []
    fam = kv.family_of(key)
    if fam and fam.key == key:
        return fam.label
    if labels:
        return str(labels[0])
    return key.split(".", 1)[-1].replace("_", " ").capitalize()


def rank(
    run_id: str | None,
    payload: dict[str, Any],
    inputs: dict[str, Any] | None = None,
    industry: str | None = None,
    base: Path | None = None,
    measure: bool = True,
) -> dict[str, Any]:
    """Ranked candidates for the run's company. ``payload``: the Stage 4 payload; ``inputs``: the Stage 5
    inputs (defaults when None); ``industry``: the Stage 2 pack id (measures of other industries are
    left out); ``measure``: compute value sensitivity (the slow part)."""
    lines = docs.forecast_lines(run_id, base, industry=industry)
    cov, n_brokers = dr.coverage(lines)
    recs = docs.own_documents(run_id, base, with_text=False)
    values = [
        {**v, "doc_id": rec["doc_id"]}
        for rec in recs
        if rec.get("doc_type") == "broker_report"
        for v in rec.get("values") or []
    ]
    rel = docs.relevance(run_id, industry, base) if industry is not None else {}
    revs = {
        k: r
        for k, r in dr.revisions(values).items()
        if not k.startswith(("kpi.", "fin.")) or (rel.get(k) is None or rel[k].applies)
    }
    texts = _texts(recs)
    sched = payload.get("schedules") or {}
    base_year = sched.get("base") or {}
    shares = dr.revenue_shares(base_year, segment_slug)
    keys = list(dict.fromkeys([*_company_drivers(payload), *shares, *cov, *revs]))
    fc, inp = dr.prepare(payload, inputs) if measure and base_year else ({}, {})
    out = []
    for key in keys:
        label = _label(key, cov, shares)
        drivers, via = dr.model_drivers(key, fc or payload, shares)
        share: float | None = None
        if key in dr.COMPANY_WIDE:
            share = 1.0
        elif key in shares:
            share = shares[key]["share"]
        elif drivers and drivers[0].startswith("seg:"):
            seg = next((s for s in shares.values() if f"seg:{s['line_id']}" == drivers[0]), None)
            share = seg["share"] if seg else None
        extra = list((cov.get(key) or {}).get("labels") or [])
        ev: dict[str, Any] = {
            "brokers": (cov.get(key) or {}).get("brokers", []),
            "revisions": revs.get(key) or {},
            "mentions": dr.mentions(texts, key, label, extra)[:6],
            "share": share,
        }
        if measure and fc:
            sens = dr.sensitivity(fc, inp, drivers)
            if sens:
                ev["sensitivity"] = sens
        out.append(
            dr.Candidate(
                key,
                label,
                dr.kind_of(key),
                (cov.get(key) or {}).get("unit", ""),
                evidence=ev,
                model_drivers=drivers,
                via=via,
            )
        )
    ranked = dr.score(out, n_brokers)
    excluded = [
        {
            "metric": line["metric"],
            "label": line.get("label", ""),
            "reason": "an outcome of the model, not a driver",
        }
        for line in lines
        if not dr.candidate_key(str(line.get("metric") or ""))
        and not str(line.get("metric") or "").startswith("multiple.")
    ]
    prev = sched.get(KEY) or {}
    return {
        "ranked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "brokers": n_brokers,
        "step": dr.STEP,
        "weights": dr.WEIGHTS,
        "candidates": [c.to_dict() for c in ranked],
        "excluded": excluded,
        "confirmed": [k for k in prev.get("confirmed") or [] if k in keys],
        "rejected": [k for k in prev.get("rejected") or [] if k in keys],
    }


def store(payload: dict[str, Any], ranking: dict[str, Any]) -> dict[str, Any]:
    """Payload with the ranking stored at ``schedules.driver_rank``."""
    out = dict(payload)
    out["schedules"] = {**(payload.get("schedules") or {}), KEY: ranking}
    return out


def confirm(payload: dict[str, Any], confirmed: list[str]) -> dict[str, Any]:
    """Payload with the analyst's confirmed drivers (the rest of the ranked candidates are rejected)."""
    sched = payload.get("schedules") or {}
    r = dict(sched.get(KEY) or {})
    keys = [c["key"] for c in r.get("candidates") or []]
    r["confirmed"] = [k for k in keys if k in set(confirmed)]
    r["rejected"] = [k for k in keys if k not in set(confirmed)]
    return store(payload, r)


def confirmed(payload: dict[str, Any]) -> list[str]:
    return list(((payload.get("schedules") or {}).get(KEY) or {}).get("confirmed") or [])


__all__ = ["KEY", "confirm", "confirmed", "rank", "store"]
