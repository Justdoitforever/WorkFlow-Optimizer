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
  chips (found by :mod:`erw.services.street`);
* :func:`broker_history`: each broker's rating and price target over time (changes, staleness).

Every document also gets a profile (:mod:`erw.ingest.doc_profile`): note type and weight, the company it
is about, and whether it is the run company's own evidence (``used``), a related company's (``related``:
context only, its numbers are never read as the company's) or not about it (``excluded``, reason shown).
The analyst can include or exclude any document (:func:`set_include`). The same report uploaded under a
second file name (identical, or near-identical text) is stored once; the second name is linked to it.

Industry fit (:mod:`erw.ingest.kpi_vocab`): KPI and line-item readers take the run's industry (the Stage 2
industry pack) and leave out measures that belong to other industries unless the company reports them.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from erw.engine import basis as bs
from erw.ingest import company_identity as ci
from erw.ingest import doc_formats
from erw.ingest import doc_profile as dp
from erw.ingest import kpi_vocab as kv
from erw.ingest import research_extract as rx
from erw.ingest.pdf_pages import PdfRead, read_pdf

ROLE_KIND = {"own": "broker", "consensus": "aggregator", "guidance": "guidance"}
DOC_TYPE_LABEL = {
    "broker_report": "Broker report",
    "earnings_call": "Earnings call",
    "conference_transcript": "Conference transcript",
    "industry_report": "Industry report",
    "company_presentation": "Company presentation",
    "own_report": "Your own report or notes",
    "other": "Other",
}
# document type -> the Stage 2 reader's type (erw.agents.stage2_sources.UserDoc.doc_type)
STAGE2_TYPE = {
    "broker_report": "analyst_report",
    "industry_report": "industry_report",
    "earnings_call": "earnings_call",
    "conference_transcript": "earnings_call",
    "company_presentation": "user_upload",
    "own_report": "user_upload",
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
def parse(
    data: bytes,
    filename: str,
    company: str = "",
    ticker: str = "",
    identity: ci.CompanyIdentity | None = None,
) -> tuple[PdfRead, rx.Extraction]:
    if doc_formats.kind_of(filename, data) == "pdf":
        read = read_pdf(data)
    else:  # text, Word, spreadsheet: pages of text (erw.ingest.doc_formats); other types raise
        read = doc_formats.read_upload(data, filename)[0]
    return read, rx.extract(read.pages, filename, company, ticker, identity)


def no_text_message(read: PdfRead, filename: str) -> str:
    """Why an upload gave no text at all ("" when it has some)."""
    if any(p.text.strip() for p in read.pages):
        return ""
    if read.unreadable_pages:
        return (
            f"No text found in {filename}: its {len(read.unreadable_pages)} page(s) are images (a scan) and "
            "no OCR engine is installed. On Windows, `uv sync` installs the built-in OCR (winocr); or upload "
            "a text version."
        )
    return f"No text found in {filename}: the file is empty or has only images."


def identity_of(rec: dict[str, Any]) -> ci.CompanyIdentity:
    """The company identity a stored document was read with (its names, tickers, segment members)."""
    stored = rec.get("identity")
    if stored:
        return ci.CompanyIdentity.from_dict(stored)
    return ci.from_names(rec.get("company", ""), rec.get("ticker", ""))


def _refresh(rec: dict[str, Any]) -> bool:
    """Bring keys stored by an older reader up to date (segment keys are named from the stored labels, so
    "Widget Pros" and "Widget Professionals" from two reports are one line). True when anything changed."""
    if rec.get("extract_version") == rx.EXTRACT_VERSION:
        return False
    _rekey(rec)  # kpi. / fin. keys too: the reader's naming changed with the version
    token = rx._IDENTITY.set(identity_of(rec))
    try:
        for item in [*rec.get("values", []), *rec.get("statements", [])]:
            m = str(item.get("metric") or "")
            if not m.startswith("seg.") or m in ("seg.total", "seg.total_growth"):
                continue
            growth = m.endswith("_growth")
            label = re.sub(r"\s+growth$", "", str(item.get("label") or ""), flags=re.I)
            new = "seg." + rx.segment_slug(label)
            if new != "seg.line":
                item["metric"] = new + ("_growth" if growth else "")
    finally:
        rx._IDENTITY.reset(token)
    rec["extract_version"] = rx.EXTRACT_VERSION
    return True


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
    identity: ci.CompanyIdentity | None = None,
) -> dict[str, Any]:
    """Parse and store one upload for the run. The same file added twice is stored once (by content hash);
    ``broker`` / ``report_date`` / ``doc_type`` override what the reader detects. ``identity`` (SEC names,
    tickers, segment members; :mod:`erw.services.company_context`) names lines without the company's own
    name; without it one is made from ``company`` / ``ticker``."""
    identity = identity or ci.from_names(company, ticker)
    company = company or ci.clean_name(identity.name)
    ticker = ticker or identity.ticker
    sha = hashlib.sha256(data).hexdigest()
    folder = _dir(run_id, base)
    folder.mkdir(parents=True, exist_ok=True)
    doc_id = "doc_" + sha[:12]
    path = folder / f"{doc_id}.json"
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        _link_alias(path, old, filename, sha, 1.0)
        return {**old, "duplicate": True, "duplicate_of": doc_id, "similarity": 1.0}
    read, ex = parse(data, filename, company, ticker, identity)
    empty = no_text_message(read, filename)
    if empty:
        raise ValueError(empty)
    texts = [p.text for p in read.pages]
    sig = dp.text_sig(texts)
    # a spreadsheet is a duplicate only when it is the same file: two versions of one model share most
    # cells (labels, formats) but are different numbers
    others = [] if doc_formats.kind_of(filename, data) == "sheet" else documents(run_id, base)
    for other in others:
        sim = dp.sig_similarity(sig, other.get("text_sig") or dp.text_sig(other.get("text") or []))
        if sim >= dp.NEAR_DUPLICATE:  # the same report saved again (another file name, re-printed PDF)
            opath = folder / f"{other['doc_id']}.json"
            _link_alias(opath, json.loads(opath.read_text(encoding="utf-8")), filename, sha, sim)
            other.pop("text", None)
            return {**other, "duplicate": True, "duplicate_of": other["doc_id"], "similarity": round(sim, 3)}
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
        "identity": identity.to_dict(),
        "extract_version": rx.EXTRACT_VERSION,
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
        "text": texts,
        "text_sig": sig,
        "aliases": [],
        "include": None,  # the analyst's override: True / False, None = decided by the profile
        "values": [asdict(v) for v in ex.values],
        "view": asdict(ex.view),
        "statements": [asdict(s) for s in ex.statements],
        "points": ex.points,
        "notes": ex.notes,
        "industry": ex.industry,
        "unmatched": ex.unmatched,
        "checks": ex.checks,
        "file_kind": doc_formats.kind_of(filename, data),
    }
    if rec["file_kind"] == "sheet":  # the user's own export: rows kept for the spreadsheet importers
        rec["sheets"] = doc_formats.sheets_of(data, filename)
        # A spreadsheet is a model or an export, often the analyst's own: its forecasts are not a broker's
        # (they would show as "the Street"). Its tables go to Stage 3; its text still informs Stage 2.
        rec.update(doc_type="other", broker="", values=[], statements=[], view=asdict(rx.View()))
        rec["notes"].append(
            "Spreadsheet: its tables are offered in Stage 3 (Import financials, from documents); its "
            "forecasts are not read as a broker's, since it may be your own model."
        )
    if read.unreadable_pages:
        rec["notes"].append(
            f"{len(read.unreadable_pages)} page(s) are images and no OCR engine is installed; they were not read."  # noqa: E501
        )
    rec["profile"] = _profile(rec)
    rec["kpi_rules"] = kv.RULES_VERSION
    rec["view_rules"] = rx.VIEW_RULES
    path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    return rec


def _refresh_view(rec: dict[str, Any]) -> None:
    """Fill DCF inputs a stored broker view is missing (and where each was read) from the stored page
    text, after the reading rules improved. Values already there are kept. A stored "broker report"
    that nothing shows a broker published (the analyst's own report citing one) becomes an own report:
    kept as text, its rating, target and numbers no longer a broker's."""
    if rec.get("doc_type") == "broker_report" and rec.get("text"):
        from erw.ingest.pdf_pages import read_text as _read_text

        stored = _read_text("\f".join(rec["text"])).pages
        if not rx.published(stored, rec.get("filename", "")):
            rec["doc_type"], rec["broker"], rec["values"] = "own_report", "", []
            rec["view"] = asdict(rx.View())
            note = (
                "Read as your own report or notes: no broker's name heads it and it has no research-report "
                "disclosures. Used as text only, not as a broker's view."
            )
            rec["notes"] = [*(rec.get("notes") or []), note]
            rec["profile"] = _profile(rec)
    if rec.get("doc_type") == "broker_report" and rec.get("view") is not None:
        view = rx.View(**{k: val for k, val in rec["view"].items() if k in rx.View.__dataclass_fields__})
        pages = rec.get("text") or []
        keep = set(rec.get("content_pages") or range(1, len(pages) + 1))
        names = identity_of(rec).mention_pattern()
        sents = [
            (n, s)
            for n, t in enumerate(pages, 1)
            if n in keep
            for s in rx.sentences(t)
            if rec.get("scope") != "sector" or names.search(s)
        ]
        rx.dcf_inputs(view, sents, only_missing=True)
        if view.quote and "valuation_method" not in view.field_pages:
            head = view.quote[:60]
            page = next((n for n, t in enumerate(pages, 1) if head in " ".join(t.split())), None)
            if page:
                view.field_pages["valuation_method"] = page
                view.field_quotes["valuation_method"] = view.quote
        if view.price_target and "price_target" not in view.field_pages and view.page:
            view.field_pages["price_target"] = view.page
        rec["view"] = asdict(view)
    rec["view_rules"] = rx.VIEW_RULES


GROWTH_WORDS = re.compile(
    r"^(?:year[- ]over[- ]year |yoy |y/y |sequential )?(?:increase|growth|decrease|decline|change) in |"
    r"\s+(?:growth|y/y|yoy)$",
    re.I,
)


def rekey(metric: str, label: str, company: str = "", identity: ci.CompanyIdentity | None = None) -> str:
    """The ``kpi.`` / ``fin.`` key a printed label gets under the current naming rules ("" = not a
    measure). Other keys (standard lines, ``seg.``, ``multiple.``) are kept as they are. The company's
    names (``identity``, else ``company``) are not part of the key."""
    if not metric.startswith(("kpi.", "fin.")):
        return metric
    growth = metric.endswith("_growth")
    with rx.using(identity or ci.from_names(company)):
        base = GROWTH_WORDS.sub("", rx.drop_company(label)).strip()
        std, _ = rx.metric_of(base)
    key = std if std.startswith(("kpi.", "fin.")) and kv.family_of(std) else kv.canonical(base)
    if not key:
        return ""
    return key + ("_growth" if growth and not key.endswith("_growth") else "")


def _rekey(rec: dict[str, Any]) -> None:
    """Re-key a stored document's measures from their printed labels (the numbers are not re-read), so
    a fix to the naming rules reaches documents uploaded before it."""
    company = rec.get("company", "")
    ident = identity_of(rec)
    for field in ("values", "statements"):
        kept = []
        for item in rec.get(field) or []:
            item["metric"] = rekey(item.get("metric", ""), item.get("label", ""), company, ident)
            if item["metric"]:
                kept.append(item)
        rec[field] = kept
    rec["kpi_rules"] = kv.RULES_VERSION


def _profile(rec: dict[str, Any]) -> dict[str, Any]:
    return dp.profile(
        rec.get("text") or [],
        rec.get("doc_type", ""),
        rec.get("company", ""),
        rec.get("ticker", ""),
        rec.get("scope", ""),
    ).to_dict()


def _link_alias(path: Path, rec: dict[str, Any], filename: str, sha: str, similarity: float) -> None:
    """Record a second file name for a stored document (shown in the list; nothing is parsed twice)."""
    names = {rec.get("filename")} | {a.get("filename") for a in rec.get("aliases", [])}
    if filename in names:
        return
    rec.setdefault("aliases", []).append(
        {
            "filename": filename,
            "sha256": sha,
            "similarity": round(similarity, 3),
            "added_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
    )
    path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")


def set_routed(run_id: str, doc_id: str, routed: str, base: Path | None = None) -> bool:
    """Mark a spreadsheet that went to its own importer (a Capital IQ or terminal export): it is listed
    with the other documents but its numbers are not read again here (they would count twice)."""
    path = _dir(run_id, base) / f"{re.sub(r'[^A-Za-z0-9_]', '', doc_id)}.json"
    if not path.exists():
        return False
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec["routed"] = routed
    path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    return True


def set_include(run_id: str, doc_id: str, include: bool | None, base: Path | None = None) -> bool:
    """The analyst includes (True) or excludes (False) a document, or hands it back to the rules (None)."""
    path = _dir(run_id, base) / f"{re.sub(r'[^A-Za-z0-9_]', '', doc_id)}.json"
    if not path.exists():
        return False
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec["include"] = include
    path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    return True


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
        prof = rec.get("profile") or {}
        key = f"{rec.get('company', '')}|{rec.get('ticker', '')}".lower()
        if rec.get("kpi_rules") != kv.RULES_VERSION or rec.get("view_rules") != rx.VIEW_RULES:
            _rekey(rec)
            _refresh_view(rec)
            try:
                path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        if (
            prof.get("version") != dp.PROFILE_VERSION
            or prof.get("company_key") != key
            or "text_sig" not in rec
        ):
            # stored before this rule set (or the rules changed): profile it again from the stored text
            rec["profile"] = _profile(rec)
            rec.setdefault("text_sig", dp.text_sig(rec.get("text") or []))
            rec.setdefault("aliases", [])
            rec.setdefault("include", None)
            try:
                path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        if _refresh(rec):
            try:
                path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        _screen(rec)  # never written back: the stored extraction stays as read
        if not with_text:
            rec.pop("text", None)
            rec.pop("text_sig", None)
        out.append(rec)
    return sorted(out, key=lambda r: (r.get("added_at", ""), r.get("seq", 0)))


def _screen(rec: dict[str, Any]) -> None:
    """Every reader of the store gets the document after :mod:`erw.services.doc_screen`: table rows about
    other companies or from price-target, ratings and comp tables, statements and talking points about
    other companies, disclosure and survey wording, and a sector note's view read from a peer's passage
    are left out, each with the reason (``screened_out``, shown on the document)."""
    from erw.services import doc_screen

    res = doc_screen.screen_record(rec, identity_of(rec))
    rec["values"], rec["statements"], rec["points"] = res.values, res.statements, res.points
    if not res.view_ok:
        rec["view"] = {}
    rec["screened_out"] = res.left_out
    rec["usable"] = res.usable
    rec["notes"] = [*(rec.get("notes") or []), *res.notes]


def status(rec: dict[str, Any]) -> tuple[str, str]:
    """(used | related | excluded, why) for a document."""
    prof = rec.get("profile") or {}
    rel, why = prof.get("relation", "own"), prof.get("relation_reason", "")
    if rec.get("routed"):
        return "excluded", f"imported as {rec['routed']}; its numbers are read there, not again here"
    if rec.get("include") is True:
        return "used", "included by you" + (f" ({why})" if why and rel != "own" else "")
    if rec.get("include") is False:
        return "excluded", "excluded by you"
    if rel == "own":
        return "used", why
    if rel == "related":
        return "related", why
    return "excluded", why or "not about this company"


def used(rec: dict[str, Any]) -> bool:
    """The run company's own evidence: its numbers, rating and targets are read."""
    return status(rec)[0] == "used"


def own_documents(
    run_id: str | None, base: Path | None = None, with_text: bool = True
) -> list[dict[str, Any]]:
    return [r for r in documents(run_id, base, with_text) if used(r)]


def doc_weight(rec: dict[str, Any], today: date | None = None) -> float:
    """How much a document's numbers count: note type x recency (see :mod:`erw.ingest.doc_profile`)."""
    return dp.weight((rec.get("profile") or {}).get("note_type", "other"), rec.get("report_date", ""), today)


def note_label(rec: dict[str, Any]) -> str:
    return dp.NOTE_TYPES.get((rec.get("profile") or {}).get("note_type", ""), "")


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
    kind = note_label(rec) or DOC_TYPE_LABEL.get(rec.get("doc_type", ""), "Document")
    if rec.get("file_kind") == "sheet":
        n = len(rec.get("sheets") or {})
        kind = f"Spreadsheet ({n} sheet{'s' if n != 1 else ''})"
    who = f" by {rec['broker']}" if rec.get("broker") else ""
    when = f", {rec['report_date']}" if rec.get("report_date") else ""
    bits = []
    v = rec.get("view") or {}
    if v.get("rating"):
        was = f" (from {v['prior_rating']})" if v.get("prior_rating") else ""
        bits.append(v["rating"] + was)
    if v.get("price_target"):
        was = f" (from {v['prior_price_target']:,.0f})" if v.get("prior_price_target") else ""
        bits.append(f"PT {v['price_target']:,.0f}{was}")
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
        state, why = status(rec)
        if state == "excluded":
            continue
        pages = rec.get("text") or []
        keep = set(rec.get("content_pages") or range(1, len(pages) + 1))
        text = "\n\n".join(t for n, t in enumerate(pages, 1) if n in keep)
        title = rec.get("filename", "document")
        if rec.get("broker"):
            title = f"{rec['broker']} ({rec.get('report_date') or 'undated'}): {title}"
        if state == "related":
            title = f"Related company, context only ({why}): {title}"
        out.append(
            UserDoc(
                rec["doc_id"],
                "document",
                title,
                text,
                "",
                STAGE2_TYPE.get(rec.get("doc_type", ""), "user_upload"),
                broker=str(rec.get("broker") or ""),
                published=str(rec.get("report_date") or ""),
                scope="sector" if rec.get("scope") == "sector" or state == "related" else "",
                store_type=str(rec.get("doc_type") or ""),
                pages=tuple((n, t) for n, t in enumerate(pages, 1) if n in keep),
                usable=tuple(s for _p, s in rec.get("usable") or []),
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


def relevance(
    run_id: str | None, industry: str = "", base: Path | None = None, reported: set[str] | None = None
) -> dict[str, kv.Decision]:
    """For every ``kpi.`` / ``fin.`` measure in the run's own documents: does it apply to this company?

    ``industry``: the Stage 2 industry pack id ("" when unknown). Whether the company reports a measure
    comes from its measure set (:mod:`erw.services.company_measures`: its filings in Stage 3, and what it
    states on its calls and in its decks; a broker's "actual" column is not the company's word).
    ``reported``: measure keys the caller already knows the company files (an agent's Stage 3 facts);
    when not given, the run's Stage 3 facts are read from its stage outputs."""
    from erw.services import company_measures as cm

    recs = own_documents(run_id, base, with_text=False)
    facts = cm.stage3_facts(run_id) if reported is None and base is None else []
    found = cm.filing_found(run_id) if base is None else []
    measures = {m.key: m for m in cm.build(facts, recs, found)}
    company = {k for k, m in measures.items() if m.status == "reported"} | {
        cm.base_key(k) for k in reported or set()
    }
    families: dict[str, str] = {}  # family key -> a reported measure of that family
    for k in sorted(company):
        fam_k = kv.family_of(k)
        if fam_k:
            families.setdefault(fam_k.key, k)
    brokers: dict[str, set[str]] = {}
    seen: set[str] = set()
    for rec in recs:
        seen |= {cm.base_key(st["metric"]) for st in rec.get("statements", [])}
        for v in rec.get("values", []):
            m = cm.base_key(v["metric"])
            seen.add(m)
            if v["role"] == "own":
                brokers.setdefault(m, set()).add(rec.get("broker") or rec["doc_id"])
    out: dict[str, kv.Decision] = {}
    for m in seen:
        if not m.startswith(("kpi.", "fin.")):
            continue
        # the company reporting one measure of a family ("vehicle deliveries", "AI-first ARR") makes
        # the family's other wordings its own too ("deliveries", "ARR")
        fam = kv.family_of(m)
        via = m if m in company else (families.get(fam.key, "") if fam else "")
        d = kv.applies(m, industry, company_reports=bool(via), brokers=len(brokers.get(m, set())))
        if via and via in measures:
            what = "" if via == m else f" ({measures[via].label})"
            d = kv.Decision(True, f"the company reports it{what}: {measures[via].why()}")
        out[m] = d
    return out


def company_measures(
    run_id: str | None, base: Path | None = None, facts: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """The measures the company itself reports (key, label, status reported | mentioned, where seen):
    see :mod:`erw.services.company_measures`."""
    from erw.services import company_measures as cm

    if facts is None and base is not None:
        facts = []  # a store outside the app (tests, scripts): no run database to read
    return [m.to_dict() for m in cm.for_run(run_id, facts=facts, base=base)]


def _fits(metric: str, rel: dict[str, kv.Decision] | None) -> bool:
    if rel is None or not metric.startswith(("kpi.", "fin.")):
        return True
    d = rel.get(re.sub(r"_growth$", "", metric))
    return d is None or d.applies


def excluded_measures(
    run_id: str | None, industry: str = "", base: Path | None = None, reported: set[str] | None = None
) -> list[dict[str, str]]:
    """Measures found in the documents but left out, with the reason (shown in the agent's notes) and
    the name the document gave the measure (``label``), so the analyst never reads an internal key such as
    ``fin.crowdstrike_holdings_inc_ow`` (dress rehearsal 2)."""
    left = [(m, d) for m, d in sorted(relevance(run_id, industry, base, reported).items()) if not d.applies]
    if not left:
        return []
    names: dict[str, str] = {}
    for rec in own_documents(run_id, base, with_text=False):
        for row in [*(rec.get("statements") or []), *(rec.get("values") or [])]:
            if isinstance(row, dict) and row.get("metric") and str(row.get("label") or "").strip():
                names.setdefault(str(row["metric"]), " ".join(str(row["label"]).split()))
    return [{"metric": m, "label": names.get(m) or measure_name(m), "reason": d.reason} for m, d in left]


def measure_name(key: str) -> str:
    """A readable name for a measure key when no document names it: ``kpi.net_new_arr`` -> "Net new arr"."""
    text = key.split(".", 1)[-1].replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else key


def reported_kpis(
    run_id: str | None,
    base: Path | None = None,
    industry: str | None = None,
    reported: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Segment and KPI values reported by the company (``seg.*`` / ``kpi.*``): from earnings calls first,
    then the "actual" columns of broker tables. One row per metric and period (company source wins).
    With ``industry`` (a pack id, "" = unknown), measures that do not apply to the company are left out."""
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    rel = relevance(run_id, industry, base, reported) if industry is not None else None
    recs = [r for r in own_documents(run_id, base, with_text=False)]
    for rec in sorted(recs, key=lambda r: not _is_company_doc(r)):
        for s in rec.get("statements", []):
            if s["kind"] != "reported" or not s["metric"].startswith(("seg.", "kpi.", "fin.")):
                continue
            if not _fits(s["metric"], rel):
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
                or not _fits(v["metric"], rel)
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
    for rec in own_documents(run_id, base, with_text=False):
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


def unmatched_rows(run_id: str | None, base: Path | None = None) -> list[dict[str, Any]]:
    """Table rows the reader did not use as lines, per document (shown on each document)."""
    out = []
    for rec in own_documents(run_id, base, with_text=False):
        for u in rec.get("unmatched") or []:
            out.append({**_source(rec), "broker": rec.get("broker", ""), **u})
    return out


def breakdown_checks(run_id: str | None, base: Path | None = None) -> list[dict[str, Any]]:
    """Whether each document's segment breakdowns add up to their total (or the share they cover)."""
    out = []
    for rec in own_documents(run_id, base, with_text=False):
        for c in rec.get("checks") or []:
            out.append({**_source(rec), "broker": rec.get("broker", ""), **c})
    return out


def filing_matches(
    run_id: str | None, facts: list[dict[str, Any]], base: Path | None = None
) -> list[dict[str, Any]]:
    """Layer 1: document lines that are the company's own filing lines (Stage 3 ``facts``), by label or by
    figures, with every shared fiscal year compared (``reconciles``: the reported actuals agree with
    the filing within 0.5%). See :mod:`erw.ingest.line_match`."""
    from erw.ingest import line_match as lm

    lines = lm.filing_lines(facts)
    if not lines:
        return []
    out = []
    for rec in own_documents(run_id, base, with_text=False):
        items = [
            *rec.get("values", []),
            *[s for s in rec.get("statements", []) if s.get("kind") == "reported"],
        ]
        with rx.using(identity_of(rec)):
            found = lm.match(items, lines)
        for m in found:
            out.append({**_source(rec), "broker": rec.get("broker", ""), **m.to_dict()})
    return out


def latest_per_broker(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    best: dict[str, dict[str, Any]] = {}
    for rec in recs:
        b = rec.get("broker") or rec["doc_id"]
        if b not in best or rec.get("report_date", "") > best[b].get("report_date", ""):
            best[b] = rec
    return list(best.values())


KEY_GROWTH = {"revenue_growth", "eps_growth", "fcf_growth"}  # other growth rows repeat their dollar lines


def forecast_lines(
    run_id: str | None,
    base: Path | None = None,
    industry: str | None = None,
    reported: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Which lines the brokers forecast, and each broker's numbers by year (latest report per broker).

    One entry per metric: ``{metric, label, unit, basis, brokers: {broker: {period: value}}, sources:
    [{broker, doc_id, doc_title, report_date, page, quote, note_type, weight}]}``, most-covered lines
    first. ``fin.*`` lines (financial-statement lines with no standard name) are kept when two or more
    brokers forecast them. With ``industry``, measures that do not apply to the company are left out."""
    rel = relevance(run_id, industry, base, reported) if industry is not None else None
    recs = latest_per_broker(
        [
            r
            for r in own_documents(run_id, base, with_text=False)
            if r.get("doc_type") == "broker_report"
            and any(v.get("role") == "own" for v in r.get("values", []))
        ]
    )  # each broker's latest report that has a model (a later sector note without numbers doesn't hide it)
    lines: dict[str, dict[str, Any]] = {}
    # every broker's own figures, units normalised, basis tagged and repeats merged (erw.engine.basis)
    flat = bs.clean(
        [
            {**v, "doc_id": rec["doc_id"], "broker": rec.get("broker") or rec.get("filename", ""), "_rec": i}
            for i, rec in enumerate(recs)
            for v in rec.get("values", [])
            if v["role"] == "own"
        ]
    )
    for v in flat:
        rec = recs[v["_rec"]]
        broker = v["broker"]
        if v["metric"].startswith("multiple.") or v["period"].startswith("CY"):
            continue
        if (
            v["metric"].endswith("_growth")
            and v["metric"] not in KEY_GROWTH
            and not v["metric"].startswith("kpi.")
        ):
            continue
        if not _fits(v["metric"], rel):
            continue
        # one line per basis where the basis changes the figure; one line otherwise (revenue, FCF)
        sensitive = bs.is_sensitive(v["metric"])
        key = v["metric"] + (f"|{v['basis']}" if v["basis"] and sensitive else "")
        line = lines.setdefault(
            key,
            {
                "metric": v["metric"],
                "basis": v["basis"] if sensitive else "",
                "basis_label": bs.label(v["basis"]) if sensitive else "",
                "basis_note": v.get("basis_note", ""),
                "label": v["label"],
                "unit": v["unit"],
                "layer": v.get("layer", ""),
                "brokers": {},
                "sources": [],
            },
        )
        line["brokers"].setdefault(broker, {}).setdefault(v["period"], v["value"])
        if not any(s["broker"] == broker for s in line["sources"]):
            line["sources"].append(
                {
                    "broker": broker,
                    **_source(rec),
                    "page": v["page"],
                    "quote": v["quote"],
                    "note_type": (rec.get("profile") or {}).get("note_type", ""),
                    "weight": doc_weight(rec),
                }
            )
    keep = [
        line
        for line in lines.values()
        if not line["metric"].startswith("fin.") or len(line["brokers"]) >= 2 or kv.family_of(line["metric"])
    ]
    return sorted(keep, key=lambda line: (-len(line["brokers"]), line["metric"]))


def broker_history(
    run_id: str | None, base: Path | None = None, today: date | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Each broker's rating and price target over time, oldest first.

    Entry: ``{report_date, rating, rating_norm, prior_rating, rating_action (initiate | upgrade | downgrade
    | reiterate), price_target, prior_price_target, pt_action (raise | cut | maintain), prior_inferred,
    note_type, weight, doc_id, doc_title, page, quote}``. A prior rating or target the note does not state
    is taken from the broker's previous note (``prior_inferred``)."""
    hist: dict[str, list[dict[str, Any]]] = {}
    for rec in own_documents(run_id, base, with_text=False):
        v = rec.get("view") or {}
        if rec.get("doc_type") != "broker_report" or not (v.get("rating") or v.get("price_target")):
            continue
        hist.setdefault(rec.get("broker") or rec.get("filename", ""), []).append(
            {
                **_source(rec),
                "rating": v.get("rating", ""),
                "rating_norm": v.get("rating_norm", ""),
                "prior_rating": v.get("prior_rating", ""),
                "rating_action": v.get("rating_action", ""),
                "price_target": v.get("price_target"),
                "prior_price_target": v.get("prior_price_target"),
                "pt_action": v.get("pt_action", ""),
                "prior_inferred": False,
                "note_type": (rec.get("profile") or {}).get("note_type", ""),
                "weight": doc_weight(rec, today),
                "page": v.get("page"),
                "quote": v.get("rating_quote") or v.get("quote", ""),
            }
        )
    for entries in hist.values():
        entries.sort(key=lambda e: e.get("report_date", ""))
        for prev, cur in zip(entries, entries[1:], strict=False):
            if cur["prior_price_target"] is None and prev["price_target"] is not None:
                cur["prior_price_target"], cur["prior_inferred"] = prev["price_target"], True
            if not cur["prior_rating"] and prev["rating"]:
                cur["prior_rating"], cur["prior_inferred"] = prev["rating"], True
            if cur["price_target"] and cur["prior_price_target"] and not cur["pt_action"]:
                a, b = cur["price_target"], cur["prior_price_target"]
                cur["pt_action"] = "raise" if a > b else "cut" if a < b else "maintain"
            if not cur["rating_action"] and cur["rating_norm"] and prev["rating_norm"]:
                order = {"sell": 0, "hold": 1, "buy": 2}
                d = order.get(cur["rating_norm"], 1) - order.get(prev["rating_norm"], 1)
                cur["rating_action"] = "upgrade" if d > 0 else "downgrade" if d < 0 else "reiterate"
    return hist


def _staleness(rec: dict[str, Any], last_call: str, today: date | None) -> tuple[int | None, bool, str]:
    age = dp.age_days(rec.get("report_date", ""), today)
    if last_call and rec.get("report_date") and rec["report_date"] < last_call:
        return age, True, f"written before the latest earnings call ({last_call})"
    if age is not None and age > dp.STALE_DAYS:
        return age, True, f"{age} days old"
    return age, False, ""


def _last_call(recs: list[dict[str, Any]]) -> str:
    return max((r.get("report_date", "") for r in recs if r.get("doc_type") == "earnings_call"), default="")


def _view_extras(
    rec: dict[str, Any], hist: dict[str, list[dict[str, Any]]], last_call: str, today: date | None
) -> dict[str, Any]:
    age, stale, why = _staleness(rec, last_call, today)
    broker = rec.get("broker") or rec.get("filename", "")
    entry = next((e for e in hist.get(broker, []) if e["doc_id"] == rec["doc_id"]), {})
    return {
        "note_type": (rec.get("profile") or {}).get("note_type", ""),
        "weight": doc_weight(rec, today),
        "age_days": age,
        "stale": stale,
        "stale_reason": why,
        "prior_rating": entry.get("prior_rating", ""),
        "rating_action": entry.get("rating_action", ""),
        "pt_action": entry.get("pt_action", ""),
        "history": [
            {k: e[k] for k in ("report_date", "rating", "price_target", "doc_id")}
            for e in hist.get(broker, [])
        ],
    }


def broker_views(
    run_id: str | None, base: Path | None = None, today: date | None = None
) -> list[dict[str, Any]]:
    """Each broker report's call (newest first), with its history, weight and staleness."""
    recs = own_documents(run_id, base, with_text=False)
    hist = broker_history(run_id, base, today)
    last_call = _last_call(recs)
    out = []
    for rec in recs:
        v = rec.get("view") or {}
        if rec.get("doc_type") != "broker_report" or not (v.get("rating") or v.get("price_target")):
            continue
        out.append(
            {
                **_source(rec),
                "broker": rec.get("broker", ""),
                **v,
                **_view_extras(rec, hist, last_call, today),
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
        recs = own_documents(rid, base, with_text=False)
        hist = broker_history(rid, base)
        last_call = _last_call(recs)
        for rec in recs:
            if ticker and rec.get("ticker") and rec["ticker"] != ticker.upper():
                continue
            src = _source(rec)
            extra = {
                "note_type": (rec.get("profile") or {}).get("note_type", ""),
                "weight": doc_weight(rec),
            }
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
                        **extra,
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
                        **extra,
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
                        # where each input was read (the page / sentence to cite for that input)
                        "field_pages": v.get("field_pages") or {},
                        "field_quotes": v.get("field_quotes") or {},
                        **{
                            f"{k}_page": (v.get("field_pages") or {}).get(k)
                            for k in (
                                "price_target",
                                "valuation_method",
                                "wacc",
                                "terminal_growth",
                                "exit_multiple",
                            )
                        },
                        **_view_extras(rec, hist, last_call, None),
                    }
                )
    return rows, views


__all__ = [
    "add_document",
    "broker_estimates",
    "broker_history",
    "broker_views",
    "company_measures",
    "doc_weight",
    "documents",
    "breakdown_checks",
    "excluded_measures",
    "filing_matches",
    "identity_of",
    "forecast_lines",
    "guidance",
    "own_documents",
    "relevance",
    "remove_document",
    "reported_kpis",
    "set_include",
    "status",
    "summary",
    "unmatched_rows",
    "used",
    "user_docs",
]
