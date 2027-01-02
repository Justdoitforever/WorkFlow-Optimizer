"""Reverse-engineering a broker's price target (the "target decoder").

For each uploaded sell-side report, two layers:

1. **The analyst's arithmetic** (:mod:`.arithmetic`): the method the report states (a multiple on an
   estimate, a blend, a DCF, a sum of the parts), rebuilt from the report's own figures and checked against
   the printed target.
2. **Implied expectations** (:mod:`.implied`): what the target needs the business to deliver, in the value
   drivers and forecast period of *Expectations Investing* (:mod:`erw.engine.expectations`), beside the
   same reading of today's share price, the company's filed history and, where a research run exists, the
   user's own model.

It needs no research run: the report, SEC filings and a share price are enough (:mod:`.company`). Every
figure carries its origin (:mod:`.labels`): stated by the analyst with page and quote, from filings, market
data, implied by the calculation, or typed by the user. Flags, not a verdict: no buy or sell call.

A report whose target, method or estimates cannot be read is reported as such, with what was read and what
was not; the user can type the missing piece (:func:`save_overrides`), and it is marked as theirs.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from erw.ingest import target_method as tm
from erw.services import research_docs as rd
from erw.services.target_decoder import arithmetic as ar
from erw.services.target_decoder import implied as im
from erw.services.target_decoder.company import CompanyData, Fetchers, load
from erw.services.target_decoder.labels import STATED, fig

__all__ = [
    "CompanyData",
    "Fetchers",
    "decode",
    "decode_document",
    "load",
    "load_overrides",
    "reports",
    "save_overrides",
    "side_by_side",
    "store_id",
    "tm",
]

STORE_PREFIX = (
    "tgt_"  # documents uploaded on the decoder page, with no research run: data/documents/tgt_<TICKER>
)
# inputs the user may type, with the unit the page shows them in
OVERRIDE_KEYS: dict[str, tuple[str, str]] = {
    "target": ("Price target", "usd"),
    "share_price": ("Share price", "usd"),
    "cost_of_capital": ("Cost of capital", "pct"),
    "growth": ("Sales growth, every year", "pct"),
    "margin": ("Operating margin, every year", "pct"),
    "cash_tax": ("Cash tax rate", "pct"),
    "fixed_rate": ("Fixed-capital investment per $ of added sales", "pct"),
    "wc_rate": ("Working-capital investment per $ of added sales", "pct"),
    "inflation": ("Long-run inflation", "pct"),
    "inflation_share": ("Share of inflation passed on", "pct"),
    "fixed_years": ("Fixed period for the growth needed (years)", "number"),
    "horizon_months": ("Target horizon (months)", "number"),
    "shares": ("Diluted shares (millions)", "number"),
    "net_cash": ("Net cash, $ millions (debt if negative)", "number"),
    "dcf.wacc": ("The report's DCF discount rate", "pct"),
    "dcf.terminal_growth": ("The report's DCF terminal growth", "pct"),
}
TYPED_ARITHMETIC = ("shares", "net_cash", "target")
METHOD_KEY = re.compile(r"^(multiple|estimate)\.[A-Z/]+$")


def store_id(ticker: str) -> str:
    """The document folder for reports uploaded without a research run."""
    return STORE_PREFIX + re.sub(r"[^A-Za-z0-9]", "", ticker.upper())


# ------------------------------------------------------------------------------------------ overrides
def _override_path(run_id: str, doc_id: str, base: Path | None = None) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", doc_id)
    return rd._dir(run_id, base) / f"decode_{safe}.json"


def load_overrides(run_id: str, doc_id: str, base: Path | None = None) -> dict[str, Any]:
    try:
        data = json.loads(_override_path(run_id, doc_id, base).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {k: v for k, v in data.items() if valid_key(k)} if isinstance(data, dict) else {}


def valid_key(key: str) -> bool:
    return key in OVERRIDE_KEYS or key == "cv_method" or bool(METHOD_KEY.match(key))


def save_overrides(
    run_id: str, doc_id: str, values: dict[str, Any], base: Path | None = None
) -> dict[str, Any]:
    """Store the user's typed inputs for one report (None or "" removes one). Returns what is stored."""
    cur = load_overrides(run_id, doc_id, base)
    for k, v in values.items():
        if not valid_key(k):
            continue
        if v is None or v == "":
            cur.pop(k, None)
        elif k == "cv_method":
            cur[k] = str(v)
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            cur[k] = float(v)
    path = _override_path(run_id, doc_id, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cur, indent=1), encoding="utf-8")
    return cur


# ------------------------------------------------------------------------------------------ the reports
def reports(base: Path | None = None) -> dict[str, list[dict[str, Any]]]:
    """Every uploaded broker report, by ticker, newest first: those of research runs and those uploaded
    on the decoder page. The same report in two runs is listed once (the newest upload)."""
    root = base or rd.root()
    out: dict[str, list[dict[str, Any]]] = {}
    if not root.exists():
        return out
    seen: set[tuple[str, str]] = set()
    rows: list[dict[str, Any]] = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        for rec in rd.documents(folder.name, base, with_text=False):
            if rec.get("doc_type") != "broker_report":
                continue
            ticker = str(rec.get("ticker") or "").upper()
            if not ticker:
                continue
            view = rec.get("view") or {}
            rows.append(
                {
                    "ticker": ticker,
                    "company": str(rec.get("company") or ""),
                    "run_id": folder.name,
                    "has_run": not folder.name.startswith(STORE_PREFIX),
                    "doc_id": str(rec.get("doc_id") or ""),
                    "sha256": str(rec.get("sha256") or ""),
                    "broker": str(rec.get("broker") or "") or "Broker not named",
                    "report_date": str(rec.get("report_date") or ""),
                    "title": str(rec.get("title") or rec.get("filename") or ""),
                    "filename": str(rec.get("filename") or ""),
                    "price_target": view.get("price_target"),
                    "rating": str(view.get("rating") or ""),
                    "scope": str(rec.get("scope") or ""),
                    "added_at": str(rec.get("added_at") or ""),
                }
            )
    for r in sorted(rows, key=lambda r: (r["has_run"], r["added_at"]), reverse=True):
        key = (r["ticker"], r["sha256"] or r["doc_id"])
        if key in seen:
            continue
        seen.add(key)
        out.setdefault(r["ticker"], []).append(r)
    for rs in out.values():
        rs.sort(key=lambda r: (r["report_date"], r["broker"]), reverse=True)
    return dict(sorted(out.items()))


def document(run_id: str, doc_id: str, base: Path | None = None) -> dict[str, Any] | None:
    return next((r for r in rd.documents(run_id, base) if r.get("doc_id") == doc_id), None)


# ------------------------------------------------------------------------------------------ the decode
def _months_to(when: str, today: date) -> float:
    try:
        d = date.fromisoformat(when)
    except ValueError:
        return 12.0
    return max(0.0, (d - today).days / 30.44)


def decode(
    doc: dict[str, Any], co: CompanyData, overrides: dict[str, Any] | None = None, today: date | None = None
) -> dict[str, Any]:
    """One report decoded. ``doc`` is a stored document record (with its page text); ``co`` the company
    side (:func:`load`)."""
    ov = dict(overrides or {})
    today = today or date.today()
    view = doc.get("view") or {}
    pages = [str(p or "") for p in doc.get("text") or []]
    rec = tm.read(
        pages,
        view,
        company=str(doc.get("company") or ""),
        ticker=str(doc.get("ticker") or ""),
        sector=doc.get("scope") == "sector",
    )
    a = ar.rebuild(rec, doc, co, ov)
    target = a["target"]["value"]
    months = _months_to(a["target_date"], today) if a["target_date"] else 12.0
    e = im.expectations(doc, co, ov, target, months)
    if rec.kind == "unknown" and target is not None:
        a["implied"] = ar.implied_multiples(rec, doc, co, a)
    fl = im.flags(a, e, co, rec.wacc.value)

    read = []
    pq, pp = view.get("field_quotes") or {}, view.get("field_pages") or {}
    if rec.target:
        read.append(
            fig("Price target", rec.target.value, "usd", STATED, "", rec.target.page, rec.target.quote)
        )
    if isinstance(view.get("prior_price_target"), (int, float)):
        read.append(
            fig(
                "Prior price target",
                view["prior_price_target"],
                "usd",
                STATED,
                "",
                pp.get("price_target"),
                pq.get("price_target", ""),
            )
        )
    if view.get("rating"):
        read.append(
            fig(
                "Rating",
                str(view["rating"]),
                "text",
                STATED,
                "",
                view.get("page"),
                str(view.get("rating_quote") or ""),
            )
        )
    if rec.target_date:
        read.append(fig("Target date", rec.target_date, "text", STATED, "", rec.target.page, ""))
    if rec.horizon_months:
        read.append(
            fig(
                "Target horizon",
                f"{rec.horizon_months.value:g} months",
                "text",
                STATED,
                "",
                rec.horizon_months.page,
                rec.horizon_months.quote,
            )
        )
    read.append(
        fig(
            "Valuation method",
            ar.KIND_LABEL.get(rec.kind, rec.kind),
            "text",
            STATED,
            "",
            rec.sentences[0]["page"] if rec.sentences else None,
            rec.sentences[0]["quote"] if rec.sentences else "",
        )
    )
    for c in rec.trading_multiples:
        read.append(
            fig(
                f"Where the report says the shares trade: {c.method}"
                + (f" on {c.period_text}" if c.period_text else ""),
                c.multiple.value,
                "x",
                STATED,
                "not the multiple behind the target",
                c.page,
                c.quote,
            )
        )

    if target is None:
        status = "not_decoded"
        headline = "Not decoded: no price target could be read from this report."
    elif rec.kind == "unknown":
        status = "not_decoded"
        headline = (
            f"Not decoded: the report gives a ${target:,.2f} target but no readable sentence says how it "
            "was set."
        )
    elif a["reproduced"]:
        status = "decoded"
        headline = a["verdict"]
        typed = [k for k in ov if k.startswith(("multiple.", "estimate.", "dcf.")) or k in TYPED_ARITHMETIC]
        if typed:
            headline += " This uses a figure you typed, not one read from the report."
    else:
        status = "partial"
        headline = a["verdict"]
    return {
        "doc": {
            "doc_id": doc.get("doc_id"),
            "run_id": doc.get("run_id"),
            "broker": str(doc.get("broker") or "") or "Broker not named",
            "report_date": str(doc.get("report_date") or ""),
            "title": str(doc.get("title") or doc.get("filename") or ""),
            "filename": str(doc.get("filename") or ""),
            "rating": str(view.get("rating") or ""),
            "scope": str(doc.get("scope") or ""),
            "pages": len(pages),
        },
        "company": {
            "ticker": co.ticker,
            "name": co.name,
            "industry": f"{co.sic} {co.sic_description}".strip(),
            "profile": co.profile,
            "run_id": co.run_id,
            "history_source": co.history_source,
            "problems": list(co.problems),
            "notes": list(co.notes),
            "years": [
                {
                    "label": y.label,
                    "revenue": y.revenue,
                    "growth": y.growth,
                    "margin": y.margin,
                    "gaap_margin": y.gaap_margin,
                }
                for y in co.years
            ],
            "rates": dict(co.rates) if co.rates_ok else {},
            "rate_sources": dict(co.rate_sources),
        },
        "as_of": today.isoformat(),
        "status": status,
        "headline": headline,
        "read": read,
        "sentences": rec.sentences,
        "unread": list(rec.unread),
        "reader_notes": list(rec.notes),
        "arithmetic": a,
        "expectations": e,
        "flags": fl,
        "missing": [*a["missing"], *e.get("missing", [])],
        "overrides": ov,
    }


def decode_document(
    run_id: str,
    doc_id: str,
    fetch: Fetchers | None = None,
    base: Path | None = None,
    co: CompanyData | None = None,
) -> dict[str, Any] | None:
    """Decode one stored report. The company side uses the run's approved work when ``run_id`` is a
    research run, else filings and market data only."""
    doc = document(run_id, doc_id, base)
    if doc is None:
        return None
    fetch = fetch or Fetchers()
    if co is None:
        real_run = "" if run_id.startswith(STORE_PREFIX) else run_id
        co = load(str(doc.get("ticker") or ""), real_run, fetch)
    return decode(doc, co, load_overrides(run_id, doc_id, base), fetch.today)


def side_by_side(decodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per report: what each broker's target implies, for the same company."""
    rows = []
    for d in decodes:
        a, e = d["arithmetic"], d["expectations"]
        at, ap = e.get("at_target") or {}, e.get("at_price") or {}
        method = a["kind_label"]
        comps = [c for c in a["components"] if c.get("method") and c.get("method") != "SOTP"]
        if comps:
            method = " + ".join(
                (f"{c['multiple']['value']:g}x " if c["multiple"]["value"] is not None else "")
                + c["method"]
                + (f" {c['period']}" if c.get("period") else "")
                for c in comps
            ) + (" + DCF" if a.get("dcf") else "")
        price = (e.get("price_fig") or {}).get("value")
        target = a["target"]["value"]
        rows.append(
            {
                "doc_id": d["doc"]["doc_id"],
                "run_id": d["doc"]["run_id"],
                "broker": d["doc"]["broker"],
                "report_date": d["doc"]["report_date"],
                "rating": d["doc"]["rating"],
                "target": target,
                "upside": target / price - 1 if target and price else None,
                "method": method,
                "status": d["status"],
                "reproduced": a["reproduced"],
                "rebuilt": a["value"],
                "diff_pct": a["diff_pct"],
                "implied_multiple": next(
                    (i["value"] for i in a["implied"] if i.get("key") == "implied_multiple"), None
                )
                if a["kind"] != "unknown"
                else None,
                "implied_estimate": next(
                    (i for i in a["implied"] if i.get("key") == "implied_estimate"), None
                ),
                "period_target": (at.get("period") or {}).get("years"),
                "period_target_status": (at.get("period") or {}).get("status"),
                "period_price": (ap.get("period") or {}).get("years"),
                "period_price_status": (ap.get("period") or {}).get("status"),
                "growth_target": (at.get("growth") or {}).get("value"),
                "growth_price": (ap.get("growth") or {}).get("value"),
                "fixed_years": e.get("fixed_years"),
                "applies": bool(e.get("applies")),
                "flags": len(d["flags"]),
            }
        )
    return rows
