"""The run's research documents: uploaded once (at any stage), parsed once, read by every stage's agent.

An upload (PDF or text) is read into pages (text layer, or OCR for scanned pages; see
:mod:`erw.ingest.pdf_pages`), classified and extracted (:mod:`erw.ingest.research_extract`), and stored as
one JSON file per document under ``data/documents/<run_id>/`` (git-ignored, on this computer only). The
original file is not copied; the store keeps the page text (so the Stage 2 reader and later re-extraction
can use it), the extracted numbers with page references, and short quotes.

Readers:

* :func:`documents` / :func:`user_docs`: the documents (Stage 2 reads their text for drivers and talking
  points);
* :func:`reported_kpis`: segment and KPI values the company reported (Stage 3);
* :func:`forecast_lines`, :func:`guidance`: which lines the brokers forecast and their numbers by year, and
  company guidance (Stage 4);
* :func:`broker_views`: each broker's rating, price target and valuation method (Stage 5);
* :func:`broker_estimates`: the same, in the shared shape :mod:`erw.engine.consensus` uses for the Street
  chips (found by :mod:`erw.services.street`).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from erw.ingest import research_extract as rx
from erw.ingest.pdf_pages import PdfRead, read_pdf, read_text

ROLE_KIND = {"own": "broker", "consensus": "aggregator", "guidance": "guidance"}
DOC_TYPE_LABEL = {
    "broker_report": "Broker report",
    "earnings_call": "Earnings call",
    "conference_transcript": "Conference transcript",
    "industry_report": "Industry report",
    "company_presentation": "Company presentation",
    "other": "Other",
}
# document type -> the Stage 2 reader's type (erw.agents.stage2_sources.UserDoc.doc_type)
STAGE2_TYPE = {
    "broker_report": "analyst_report",
    "industry_report": "industry_report",
    "earnings_call": "earnings_call",
    "conference_transcript": "earnings_call",
    "company_presentation": "user_upload",
    "other": "user_upload",
}
# file-name hints for the broker, used only when the text does not name one
FILENAME_BROKERS = {
    "db": "Deutsche Bank",
    "deutsche": "Deutsche Bank",
    "jp": "J.P. Morgan",
    "jpm": "J.P. Morgan",
    "jpmorgan": "J.P. Morgan",
    "ubs": "UBS",
    "wells": "Wells Fargo",
    "wf": "Wells Fargo",
    "ms": "Morgan Stanley",
    "gs": "Goldman Sachs",
    "goldman": "Goldman Sachs",
    "bofa": "BofA Securities",
    "baml": "BofA Securities",
    "citi": "Citi",
    "barclays": "Barclays",
    "jefferies": "Jefferies",
    "rbc": "RBC Capital Markets",
    "evercore": "Evercore ISI",
    "bernstein": "Bernstein",
    "piper": "Piper Sandler",
    "keybanc": "KeyBanc",
    "mizuho": "Mizuho",
    "bmo": "BMO Capital Markets",
    "wolfe": "Wolfe Research",
    "oppenheimer": "Oppenheimer",
    "cowen": "TD Cowen",
    "stifel": "Stifel",
}


def root() -> Path:
    from erw.config import settings

    return settings().cache_dir.parent / "documents"


def _dir(run_id: str, base: Path | None = None) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", run_id) or "none"
    return (base or root()) / safe


def broker_from_filename(name: str) -> str:
    for tok in re.split(r"[^a-z]+", name.lower()):
        if tok in FILENAME_BROKERS:
            return FILENAME_BROKERS[tok]
    return ""


# ------------------------------------------------------------------ write
def parse(data: bytes, filename: str, company: str = "", ticker: str = "") -> tuple[PdfRead, rx.Extraction]:
    if filename.lower().endswith(".pdf") or data[:5] == b"%PDF-":
        read = read_pdf(data)
    else:
        read = read_text(data.decode("utf-8", errors="replace"))
    return read, rx.extract(read.pages, filename, company, ticker)


def add_document(
    run_id: str,
    filename: str,
    data: bytes,
    *,
    company: str = "",
    ticker: str = "",
    stage: int | None = None,
    broker: str = "",
    report_date: str = "",
    doc_type: str = "",
    base: Path | None = None,
) -> dict[str, Any]:
    """Parse and store one upload for the run. The same file added twice is stored once (by content hash);
    ``broker`` / ``report_date`` / ``doc_type`` override what the reader detects."""
    sha = hashlib.sha256(data).hexdigest()
    folder = _dir(run_id, base)
    folder.mkdir(parents=True, exist_ok=True)
    doc_id = "doc_" + sha[:12]
    path = folder / f"{doc_id}.json"
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        old["duplicate"] = True
        return old
    read, ex = parse(data, filename, company, ticker)
    if not ex.broker and ex.doc_type in ("broker_report", "industry_report", "other"):
        ex.broker = broker_from_filename(filename)
        if ex.broker and ex.doc_type == "other":
            ex.doc_type = "broker_report"
    rec: dict[str, Any] = {
        "doc_id": doc_id,
        "run_id": run_id,
        "filename": filename,
        "sha256": sha,
        "added_at": datetime.now(UTC).isoformat(timespec="microseconds"),
        "seq": _next_seq(folder),
        "added_stage": stage,
        "company": company,
        "ticker": (ticker or "").upper(),
        "doc_type": doc_type or ex.doc_type,
        "scope": ex.scope,
        "broker": broker or ex.broker,
        "report_date": report_date or ex.report_date,
        "title": ex.title,
        "pages": len(read.pages),
        "ocr_engine": read.ocr_engine if read.ocr_pages else "",
        "ocr_pages": read.ocr_pages,
        "unreadable_pages": read.unreadable_pages,
        "content_pages": ex.content_pages,
        "text": [p.text for p in read.pages],
        "values": [asdict(v) for v in ex.values],
        "view": asdict(ex.view),
        "statements": [asdict(s) for s in ex.statements],
        "points": ex.points,
        "notes": ex.notes,
    }
    if read.unreadable_pages:
        rec["notes"].append(
            f"{len(read.unreadable_pages)} page(s) are images and no OCR engine is installed; they were not read."  # noqa: E501
        )
    path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    return rec


def _next_seq(folder: Path) -> int:
    """Upload order within the run: the clock can give two quick uploads the same timestamp on Windows."""
    seqs = []
    for p in folder.glob("doc_*.json"):
        try:
            seqs.append(int(json.loads(p.read_text(encoding="utf-8")).get("seq", 0)))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
    return max(seqs, default=0) + 1


def remove_document(run_id: str, doc_id: str, base: Path | None = None) -> bool:
    path = _dir(run_id, base) / f"{re.sub(r'[^A-Za-z0-9_]', '', doc_id)}.json"
    if path.exists():
        path.unlink()
        return True
    return False


# ------------------------------------------------------------------ read
def documents(run_id: str | None, base: Path | None = None, with_text: bool = True) -> list[dict[str, Any]]:
    """The run's documents, oldest first."""
    if not run_id:
        return []
    folder = _dir(run_id, base)
    if not folder.exists():
        return []
    out = []
    for path in folder.glob("doc_*.json"):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not with_text:
            rec.pop("text", None)
        out.append(rec)
    return sorted(out, key=lambda r: (r.get("added_at", ""), r.get("seq", 0)))


def _runs_for_ticker(ticker: str, base: Path | None = None) -> list[str]:
    folder = base or root()
    if not folder.exists():
        return []
    out = []
    for d in folder.iterdir():
        for path in d.glob("doc_*.json"):
            try:
                if json.loads(path.read_text(encoding="utf-8")).get("ticker") == ticker.upper():
                    out.append(d.name)
                    break
            except (OSError, json.JSONDecodeError):
                continue
    return out


def summary(rec: dict[str, Any]) -> str:
    """One line on what a document gave."""
    kind = DOC_TYPE_LABEL.get(rec.get("doc_type", ""), "Document")
    who = f" by {rec['broker']}" if rec.get("broker") else ""
    when = f", {rec['report_date']}" if rec.get("report_date") else ""
    bits = []
    v = rec.get("view") or {}
    if v.get("rating"):
        bits.append(v["rating"])
    if v.get("price_target"):
        bits.append(f"PT ${v['price_target']:,.0f}")
    own = [x for x in rec.get("values", []) if x.get("role") == "own"]
    if own:
        bits.append(f"{len({x['metric'] for x in own})} forecast lines")
    st = rec.get("statements", [])
    if st:
        g = sum(1 for s in st if s["kind"] == "guidance")
        r = len(st) - g
        bits.append(
            ", ".join(
                x for x in (f"{g} guidance item(s)" if g else "", f"{r} reported KPI(s)" if r else "") if x
            )
        )
    if rec.get("ocr_pages"):
        bits.append(f"OCR on {len(rec['ocr_pages'])} page(s)")
    return f"{kind}{who}{when}" + (": " + "; ".join(bits) if bits else "")


def user_docs(run_id: str | None, base: Path | None = None) -> list[Any]:
    """The documents as Stage 2 reader inputs (text tagged with page numbers)."""
    from erw.agents.stage2_sources import UserDoc

    out = []
    for rec in documents(run_id, base):
        pages = rec.get("text") or []
        keep = set(rec.get("content_pages") or range(1, len(pages) + 1))
        text = "\n\n".join(t for n, t in enumerate(pages, 1) if n in keep)
        title = rec.get("filename", "document")
        if rec.get("broker"):
            title = f"{rec['broker']} ({rec.get('report_date') or 'undated'}): {title}"
        out.append(
            UserDoc(
                rec["doc_id"],
                "document",
                title,
                text,
                "",
                STAGE2_TYPE.get(rec.get("doc_type", ""), "user_upload"),
            )
        )
    return out


def _source(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "doc_id": rec["doc_id"],
        "doc_title": rec.get("filename", ""),
        "report_date": rec.get("report_date", ""),
    }


def _is_company_doc(rec: dict[str, Any]) -> bool:
    return rec.get("doc_type") in ("earnings_call", "company_presentation")


def reported_kpis(run_id: str | None, base: Path | None = None) -> list[dict[str, Any]]:
    """Segment and KPI values reported by the company (``seg.*`` / ``kpi.*``): from earnings calls first,
    then the "actual" columns of broker tables. One row per metric and period (company source wins)."""
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    recs = documents(run_id, base, with_text=False)
    for rec in sorted(recs, key=lambda r: not _is_company_doc(r)):
        for s in rec.get("statements", []):
            if s["kind"] != "reported" or not s["metric"].startswith(("seg.", "kpi.")):
                continue
            rows.setdefault(
                (s["metric"], s["period"]),
                {
                    **_source(rec),
                    "metric": s["metric"],
                    "label": s["label"],
                    "period": s["period"],
                    "value": s["value"],
                    "unit": s["unit"],
                    "page": s["page"],
                    "quote": s["quote"],
                    "source": "company",
                },
            )
        for v in rec.get("values", []):
            if (
                v["role"] != "actual"
                or not v["metric"].startswith(("seg.", "kpi."))
                or v["metric"].endswith("_growth")
            ):
                continue
            rows.setdefault(
                (v["metric"], v["period"]),
                {
                    **_source(rec),
                    "metric": v["metric"],
                    "label": v["label"],
                    "period": v["period"],
                    "value": v["value"],
                    "unit": v["unit"],
                    "page": v["page"],
                    "quote": v["quote"],
                    "source": rec.get("broker") or "broker",
                },
            )
    return list(rows.values())


def guidance(run_id: str | None, base: Path | None = None) -> list[dict[str, Any]]:
    """Company guidance: from transcripts, and guidance columns quoted in broker tables (newest first)."""
    out = []
    for rec in documents(run_id, base, with_text=False):
        for s in rec.get("statements", []):
            if s["kind"] == "guidance":
                out.append(
                    {
                        **_source(rec),
                        **{
                            k: s[k]
                            for k in (
                                "metric",
                                "basis",
                                "label",
                                "period",
                                "value",
                                "unit",
                                "low",
                                "high",
                                "page",
                                "quote",
                            )
                        },
                        "cited_by": "",
                    }
                )
        for v in rec.get("values", []):
            if v["role"] == "guidance":
                out.append(
                    {
                        **_source(rec),
                        **{
                            k: v[k]
                            for k in (
                                "metric",
                                "basis",
                                "label",
                                "period",
                                "value",
                                "unit",
                                "low",
                                "high",
                                "page",
                                "quote",
                            )
                        },
                        "cited_by": rec.get("broker", ""),
                    }
                )
    return sorted(out, key=lambda r: r.get("report_date", ""), reverse=True)


def latest_per_broker(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    best: dict[str, dict[str, Any]] = {}
    for rec in recs:
        b = rec.get("broker") or rec["doc_id"]
        if b not in best or rec.get("report_date", "") > best[b].get("report_date", ""):
            best[b] = rec
    return list(best.values())


KEY_GROWTH = {"revenue_growth", "eps_growth", "fcf_growth"}  # other growth rows repeat their dollar lines


def forecast_lines(run_id: str | None, base: Path | None = None) -> list[dict[str, Any]]:
    """Which lines the brokers forecast, and each broker's numbers by year (latest report per broker).

    One entry per metric: ``{metric, label, unit, basis, brokers: {broker: {period: value}}, sources:
    [{broker, doc_id, doc_title, report_date, page, quote}]}``, most-covered lines first."""
    recs = latest_per_broker(
        [
            r
            for r in documents(run_id, base, with_text=False)
            if r.get("doc_type") == "broker_report"
            and any(v.get("role") == "own" for v in r.get("values", []))
        ]
    )  # each broker's latest report that has a model (a later sector note without numbers doesn't hide it)
    lines: dict[str, dict[str, Any]] = {}
    for rec in recs:
        broker = rec.get("broker") or rec.get("filename", "")
        for v in rec.get("values", []):
            if v["role"] != "own" or v["metric"].startswith("multiple.") or v["period"].startswith("CY"):
                continue
            if (
                v["metric"].endswith("_growth")
                and v["metric"] not in KEY_GROWTH
                and not v["metric"].startswith("kpi.")
            ):
                continue
            key = v["metric"] + (f"|{v['basis']}" if v["basis"] else "")
            line = lines.setdefault(
                key,
                {
                    "metric": v["metric"],
                    "basis": v["basis"],
                    "label": v["label"],
                    "unit": v["unit"],
                    "brokers": {},
                    "sources": [],
                },
            )
            line["brokers"].setdefault(broker, {}).setdefault(v["period"], v["value"])
            if not any(s["broker"] == broker for s in line["sources"]):
                line["sources"].append(
                    {"broker": broker, **_source(rec), "page": v["page"], "quote": v["quote"]}
                )
    return sorted(lines.values(), key=lambda line: (-len(line["brokers"]), line["metric"]))


def broker_views(run_id: str | None, base: Path | None = None) -> list[dict[str, Any]]:
    out = []
    for rec in documents(run_id, base, with_text=False):
        v = rec.get("view") or {}
        if rec.get("doc_type") != "broker_report" or not (v.get("rating") or v.get("price_target")):
            continue
        out.append(
            {
                **_source(rec),
                "broker": rec.get("broker", ""),
                **v,
                "risks": [p for p in rec.get("points", []) if p["kind"] in ("risk", "upside")][:4],
            }
        )
    return sorted(out, key=lambda r: r.get("report_date", ""), reverse=True)


# ------------------------------------------------------------------ the shared Street shape
UNIT = {"usd_m": "usd_m", "usd": "usd", "pct": "pct", "x": "x", "count": "count"}


def _fy_only(period: str) -> bool:
    return bool(re.fullmatch(r"FY20\d\d", period))


def broker_estimates(
    ticker: str, run_id: str | None = None, base: Path | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Rows and views in the shape :mod:`erw.engine.consensus` reads (fiscal-year periods only)."""
    run_ids = [run_id] if run_id else _runs_for_ticker(ticker, base)
    rows: list[dict[str, Any]] = []
    views: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    for rid in run_ids:
        for rec in documents(rid, base, with_text=False):
            if ticker and rec.get("ticker") and rec["ticker"] != ticker.upper():
                continue
            src = _source(rec)
            broker = rec.get("broker") or rec.get("filename", "")
            for v in rec.get("values", []):
                kind = ROLE_KIND.get(v["role"])
                if not kind or not _fy_only(v["period"]) or v["metric"].startswith("multiple."):
                    continue
                who = (
                    broker
                    if kind == "broker"
                    else f"{'Consensus' if kind == 'aggregator' else 'Company guidance'} (cited by {broker})"
                )
                key = (rec["doc_id"], who, v["metric"], v["basis"], v["period"])
                if key in seen:
                    continue
                seen.add(key)
                rows.append(
                    {
                        **src,
                        "broker": who,
                        "source_kind": kind,
                        "metric": v["metric"],
                        "period": v["period"],
                        "value": v["value"],
                        "unit": UNIT.get(v["unit"], v["unit"]),
                        "page": v["page"],
                        "quote": v["quote"],
                        "basis": v["basis"],
                        "low": v.get("low"),
                        "high": v.get("high"),
                        "rationale": "",
                    }
                )
            for s in rec.get("statements", []):
                if s["kind"] != "guidance" or not _fy_only(s["period"]):
                    continue
                key = (rec["doc_id"], "guidance", s["metric"], s["basis"], s["period"])
                if key in seen:
                    continue
                seen.add(key)
                rows.append(
                    {
                        **src,
                        "broker": "Company guidance",
                        "source_kind": "guidance",
                        "metric": s["metric"],
                        "period": s["period"],
                        "value": s["value"],
                        "unit": UNIT.get(s["unit"], s["unit"]),
                        "page": s["page"],
                        "quote": s["quote"],
                        "basis": s["basis"],
                        "low": s["low"],
                        "high": s["high"],
                        "rationale": "",
                    }
                )
            v = rec.get("view") or {}
            if rec.get("doc_type") == "broker_report" and (v.get("rating") or v.get("price_target")):
                rationale = next(
                    (p["text"] for p in rec.get("points", []) if p["kind"] in ("debate", "risk")), ""
                )
                views.append(
                    {
                        **src,
                        "broker": broker,
                        "page": v.get("page"),
                        "quote": v.get("quote") or v.get("rating_quote", ""),
                        "rating": v.get("rating", ""),
                        "price_target": v.get("price_target"),
                        "prior_price_target": v.get("prior_price_target"),
                        "valuation_method": v.get("valuation_method", ""),
                        "multiple": v.get("multiple"),
                        "multiple_basis": v.get("multiple_basis", ""),
                        "wacc": v.get("wacc"),
                        "terminal_growth": v.get("terminal_growth"),
                        "exit_multiple": v.get("exit_multiple"),
                        "rationale": rationale,
                    }
                )
    return rows, views


__all__ = [
    "add_document",
    "broker_estimates",
    "broker_views",
    "documents",
    "forecast_lines",
    "guidance",
    "remove_document",
    "reported_kpis",
    "summary",
    "user_docs",
]
