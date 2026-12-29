"""The latest earnings call for a run's company, found and scored without the analyst doing anything.

**Where the text comes from**, in this order:

1. A transcript the analyst uploaded to the run (the newest by call date). This is the only source with
   the full call, Q&A included.
2. SEC EDGAR: the company's most recent 8-K Item 2.02 and its EX-99 exhibits
   (:mod:`erw.ingest.earnings_release`). Free and available for every US company that reports results,
   but it is the press release (plus the CFO's commentary where the company furnishes one), **not** the
   call. The result is labelled so, and the analyst is asked to upload the transcript for the Q&A.

3. Alpha Vantage, when the owner's key is set (``ERW_ALPHA_VANTAGE_KEY``): the full transcript of the
   latest release's call, same fiscal quarter, dated by the filing (:mod:`erw.ingest.alpha_vantage`).
   Read from its cache only: transcripts are fetched when the analyst confirms "Fetch from Alpha Vantage".

No transcript website is read: the free ones forbid automated collection in their terms of use (see
``docs/design/earnings-call-auto.md``).

**What happens** (:func:`run_job`, started in the background by :func:`ensure` when a run is opened and
again when a new transcript is uploaded or a newer 8-K appears):

* each call is scored once and cached per company and call under ``data/cache/call_sentiment/<TICKER>/``
  (:func:`erw.nlp.call_analysis.score`); earlier releases are scored too, for the change in tone;
* the release is added to the run's document store, so every stage's agent can read and cite it;
* the summary is offered as a Stage 2 proposal (target ``earnings_call_sentiment``, claim type
  ``ai_generated``) when Stage 2 has an open draft. Nothing is written into a stage's output.

Readers (:func:`view`) group the cached scores by the run's own topics each time they are drawn, so a
driver added in Stage 2 shows up as a topic without scoring again.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from erw.domain.models import ClaimType, Evidence, Proposal, StageId, Status
from erw.ingest import earnings_release as er
from erw.nlp import call_analysis as ca
from erw.nlp import finbert

TARGET = "earnings_call_sentiment"
AGENT_ID = "finbert-auto"
SERIES = 4  # results releases scored for the trend (the latest and three before it)
RECHECK_S = 30 * 60  # a run that stays open is checked for a newer call this often
# Word-level reasons for the strongest sentences (integrated gradients) cost about as much as scoring a
# whole release each, so the automatic job leaves them out unless ERW_CALL_EXPLAIN is set to a count.
EXPLAIN_TOP = int(os.environ.get("ERW_CALL_EXPLAIN") or 0)
UNLOAD_AFTER_S = 15 * 60  # the model stays in memory this long after a job, for the next company
FEW_SENTENCES = 30  # below this the reading is flagged as thin
SAME_CALL_DAYS = 10  # a transcript dated within this many days of the release is that quarter's call
UPLOAD_HINT = (
    "This is the company's written release, not the call: there is no Q&A and no analyst questions. "
    "Upload the call transcript (Add inputs, any stage) and it is scored automatically, Q&A included."
)


# ------------------------------------------------------------------ cache (per company and call)
def cache_root(base: Path | None = None) -> Path:
    if base is not None:
        return base
    from erw.config import settings

    return settings().cache_dir / "call_sentiment"


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", text) or "none"


def _record_path(ticker: str, key: str, base: Path | None = None) -> Path:
    return cache_root(base) / _safe(ticker.upper()) / f"{_safe(key)}.json"


def load_record(ticker: str, key: str, base: Path | None = None) -> dict[str, Any] | None:
    path = _record_path(ticker, key, base)
    try:
        rec: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return rec if rec.get("version") == ca.VERSION else None


def save_record(ticker: str, record: dict[str, Any], base: Path | None = None) -> None:
    path = _record_path(ticker, record["call_key"], base)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def records(ticker: str, base: Path | None = None) -> list[dict[str, Any]]:
    """Every cached call of a company, newest call first."""
    folder = cache_root(base) / _safe(ticker.upper())
    out = []
    for path in folder.glob("*.json") if folder.is_dir() else []:
        rec = load_record(ticker, path.stem, base)
        if rec:
            out.append(rec)
    return sorted(out, key=lambda r: r["meta"].get("call_date", ""), reverse=True)


def _marker_path(run_id: str, base: Path | None = None) -> Path:
    return cache_root(base) / "_runs" / f"{_safe(run_id)}.json"


def marker(run_id: str, base: Path | None = None) -> dict[str, Any]:
    """What the last check found for a run: its primary call, the series, notes and what was proposed."""
    try:
        data: dict[str, Any] = json.loads(_marker_path(run_id, base).read_text(encoding="utf-8"))
        return data
    except (OSError, json.JSONDecodeError):
        return {}


def _save_marker(run_id: str, data: dict[str, Any], base: Path | None = None) -> None:
    path = _marker_path(run_id, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ------------------------------------------------------------------ the run's company and topics
@dataclass
class RunContext:
    run_id: str
    ticker: str = ""
    cik: str = ""
    company: str = ""
    sic: str = ""
    business: dict[str, Any] = field(default_factory=dict)

    def module_ids(self) -> list[str]:
        """The run's industry templates: the accepted Stage 2 industry fit, else the SIC code's."""
        from erw.ingest import industry_library as lib
        from erw.services import industry_fit

        try:
            ids = industry_fit.modules_for(self.business)
        except Exception:  # noqa: BLE001 - an odd payload means "no fit yet"
            ids = []
        if not ids and self.sic:
            mod = lib.module_for_sic(self.sic)
            ids = [mod.id] if mod else []
        return ids

    def topics(self) -> list[ca.Topic]:
        return ca.topics_for(self.business, self.module_ids())


def context(session_factory: Any, run_id: str, sec: Any = False, base: Path | None = None) -> RunContext:
    """The run's company. ``sec=False`` reads only the database (page draws); the background job passes
    a client so the CIK and SIC code come from EDGAR when the brief does not have them."""
    from erw.ingest import company_identity as ci
    from erw.services import company_context

    parts = company_context.run_payloads(session_factory, run_id)
    ident = company_context.identity_from_payloads(parts, sec)
    seen = marker(run_id, base)
    return RunContext(
        run_id=run_id,
        ticker=(ident.ticker or "").upper(),
        cik=ident.cik or str(seen.get("cik") or ""),
        company=ci.clean_name(ident.name) or (ident.ticker or "").upper(),
        sic=ident.sic or str(seen.get("sic") or ""),
        business=parts.get("business") or {},
    )


# ------------------------------------------------------------------ sourcing
def _doc_date(rec: dict[str, Any]) -> str:
    return str(rec.get("report_date") or "")[:10] or str(rec.get("added_at") or "")[:10]


def uploaded(run_id: str, company: str = "", docs_base: Path | None = None) -> list[er.Material]:
    """Earnings-call transcripts the analyst added to the run, newest call first."""
    from erw.services import research_docs as docs

    out = []
    for rec in docs.documents(run_id, docs_base):
        if rec.get("doc_type") != "earnings_call" or rec.get("auto_source") or not docs.used(rec):
            continue
        text = "\n".join(rec.get("text") or [])
        if len(text.split()) < 120:
            continue
        when = _doc_date(rec)
        period = er.period_of(text)
        out.append(
            er.Material(
                kind=er.TRANSCRIPT,
                call_date=when,
                source=f"{company or rec.get('company') or 'Company'} {period + ' ' if period else ''}"
                f"earnings call transcript, {when} (uploaded: {rec.get('filename', 'file')})",
                parts=[er.Part("Call transcript", er.TRANSCRIPT, text)],
                period=period,
                doc_id=str(rec["doc_id"]),
                origin="upload",
            )
        )
    return sorted(out, key=lambda m: m.call_date, reverse=True)


def _days_before(day: str, n: int) -> str:
    try:
        return (date.fromisoformat(day) - timedelta(days=n)).isoformat()
    except ValueError:
        return day


@dataclass
class Found:
    primary: er.Material | None = None
    others: list[er.Material] = field(default_factory=list)  # earlier calls and the release series
    notes: list[str] = field(default_factory=list)
    release: er.Material | None = None  # the latest SEC release, when a transcript of its call replaced it


def _av_call(av: Any, ctx: RunContext, release: er.Material, notes: list[str]) -> er.Material | None:
    """Alpha Vantage's transcript of the call of ``release`` (same fiscal quarter, dated by the filing)."""
    from erw.ingest import alpha_vantage as avm

    quarter = avm.quarter_of(release.period)
    if not quarter or not ctx.ticker:
        return None
    try:
        entries = av.transcript(ctx.ticker.upper(), quarter)
    except avm.AvError as exc:
        if exc.pending:
            notes.append(
                f"The full transcript of the {release.period} call (Q&A included) may be on Alpha Vantage: "
                "press "
                f"“{avm.FETCH_LABEL}” on the Stage 2 competitor card to fetch it."
            )
        else:
            notes.append(f"Alpha Vantage could not be asked for the {release.period} call ({exc}).")
        return None
    if not entries:
        return None
    return avm.material(ctx.ticker.upper(), quarter, entries, release.call_date, ctx.company)


def find(ctx: RunContext, client: Any = None, docs_base: Path | None = None, av: Any = None) -> Found:
    """The run's latest call and the earlier material to compare it with. Never raises: what could not
    be reached is said in ``notes``. With ``av`` (an Alpha Vantage client), the latest release's call
    transcript replaces the release when Alpha Vantage has it."""
    found = Found()
    ups = uploaded(ctx.run_id, ctx.company, docs_base)
    releases: list[er.Material] = []
    if client is not None and (ctx.cik or ctx.ticker):
        try:
            cik = ctx.cik
            if not cik:
                match = client.resolve(ctx.ticker)
                cik = match.cik if match else ""
            if cik:
                ctx.cik = cik
                sub = client.submissions(cik)
                ctx.sic = ctx.sic or str(sub.get("sic") or "")
                releases = er.latest(client, cik, sub, n=SERIES, company=ctx.company)
                if not releases:
                    found.notes.append(
                        "No earnings release found on SEC EDGAR: the company has furnished no 8-K "
                        "Item 2.02 with a readable exhibit recently (a new listing, a foreign filer "
                        "that reports on Form 6-K, or a company that no longer reports results)."
                    )
            else:
                found.notes.append(f"{ctx.ticker} was not found on SEC EDGAR.")
        except Exception as exc:  # noqa: BLE001 - offline or EDGAR refused: uploads still work
            found.notes.append(f"SEC EDGAR could not be read ({exc}).")
    elif not ctx.ticker and not ctx.cik:
        found.notes.append("The run has no company yet: fill in the Stage 1 brief.")

    if ups and (not releases or ups[0].call_date >= _days_before(releases[0].call_date, SAME_CALL_DAYS)):
        found.primary = ups[0]
        found.others = [*ups[1:], *releases]
    elif releases and av is not None and (call := _av_call(av, ctx, releases[0], found.notes)) is not None:
        found.primary = call
        found.release = releases[0]
        found.others = [*releases[1:], *ups]
    elif releases:
        found.primary = releases[0]
        found.others = [*releases[1:], *ups]
        if ups:
            found.notes.append(
                f"Your uploaded transcript is dated {ups[0].call_date}, before the latest results "
                f"({releases[0].call_date}). The latest release is shown; upload that quarter's "
                "transcript to replace it."
            )
    if found.primary is not None and not found.primary.complete:
        found.notes.insert(0, UPLOAD_HINT)
    elif found.primary is not None and found.primary.origin == "upload":
        text = found.primary.text
        if not re.search(r"question[- ]and[- ]answer|first question", text, re.I):
            found.notes.append("No Q&A section was found in the uploaded transcript; it is read as remarks.")
    return found


# ------------------------------------------------------------------ feeding the workflow
def register_release(
    ctx: RunContext, mat: er.Material, session_factory: Any = None, docs_base: Path | None = None
) -> str:
    """Add an EDGAR release to the run's document store (once), so every stage's agent reads it as a
    company document. Returns its doc id ("" when it could not be stored)."""
    from erw.services import research_docs as docs

    name = f"{ctx.ticker or 'company'} earnings release {mat.call_date} (SEC 8-K {mat.accession}).txt"
    for rec in docs.documents(ctx.run_id, docs_base, with_text=False):
        if (rec.get("auto_source") or {}).get("accession") == mat.accession:
            return str(rec["doc_id"])
    head = f"{mat.source}\nSource: {mat.url}\n\n"
    body = "\n\n".join(f"{p.label}\n\n{p.text}" for p in mat.parts)
    try:
        identity = None
        if session_factory is not None:
            from erw.services import company_context

            identity = company_context.identity_for_run(session_factory, ctx.run_id, False)
        rec = docs.add_document(
            ctx.run_id,
            name,
            (head + body).encode("utf-8"),
            company=ctx.company if ctx.company.upper() != ctx.ticker else "",
            ticker=ctx.ticker,
            report_date=mat.call_date,
            doc_type="company_presentation",
            base=docs_base,
            identity=identity,
        )
    except Exception:  # noqa: BLE001 - the tone analysis does not depend on the store
        return ""
    doc_id = str(rec.get("duplicate_of") or rec["doc_id"])
    if rec.get("duplicate"):
        return doc_id  # the analyst already added this release: theirs is kept as it is
    path = docs._dir(ctx.run_id, docs_base) / f"{doc_id}.json"
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        stored["auto_source"] = {
            "origin": "edgar",
            "accession": mat.accession,
            "url": mat.url,
            "kind": mat.kind,
        }
        stored["notes"] = [
            *(stored.get("notes") or []),
            "Fetched automatically from SEC EDGAR (8-K Item 2.02): the earnings press release"
            + (" and prepared remarks" if mat.kind == er.REMARKS else "")
            + ", not the call transcript.",
        ]
        path.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
    except (OSError, json.JSONDecodeError):
        pass
    return doc_id


def proposal(summary: dict[str, Any], existing: list[Any], delta: dict[str, Any] | None = None) -> Proposal:
    """A Stage 2 proposal that appends the call's tone summary to ``earnings_call_sentiment``."""
    record = {k: v for k, v in summary.items() if k != "topics_not_discussed"}
    vs = ""
    if delta:
        changes = {r["metric"]: r["change"] for r in delta.get("metrics") or []}
        record["compared_with"] = {
            "source": delta.get("source", ""),
            "run_date": delta.get("call_date", ""),
            "changes": changes,
            "topics": (delta.get("topics") or [])[:8],
        }
        if changes.get("Net tone") is not None:
            vs = f"; {changes['Net tone']:+.2f} vs {delta.get('source') or 'the previous call'}"
    kind = summary.get("kind_label") or "Call"
    caveat = "" if summary.get("complete") else " This is the written release, not the call (no Q&A)."
    topics = ", ".join(f"{t['name']} {t['tone']:+.2f}" for t in (summary.get("by_topic") or [])[:4])
    quote = (summary.get("most_negative") or summary.get("most_positive") or [{}])[0]
    return Proposal(
        agent_id=AGENT_ID,
        target_path=TARGET,
        proposed_value=[*existing, record],
        rationale=(
            f"{kind}: FinBERT tone {summary['tone']:+.2f} over {summary['sentences']} sentences of "
            f"{summary.get('source') or 'the latest call'}{vs}."
            + (f" By topic: {topics}." if topics else "")
            + caveat
            + " Tone of wording only, not a check of the facts."
        ),
        evidence=[
            Evidence(
                doc_id=summary.get("doc_id") or None,
                source_type="transcript" if summary.get("complete") else "8-K",
                ref=summary.get("accession") or summary.get("source") or "earnings call",
                locator=quote.get("location")
                or f"{summary['sentences']} sentences scored by {summary['model']}",
                quote=quote.get("text", ""),
            )
        ],
        claim_type=ClaimType.AI_GENERATED,
    )


def already_offered(out: Any, key: str) -> bool:
    """Whether a stage version already holds this call (accepted, or as a proposal of any status)."""
    if out is None:
        return False
    held = list(out.payload.get(TARGET) or [])
    for p in out.proposals:
        if p.target_path == TARGET and isinstance(p.proposed_value, list):
            held += p.proposed_value
    return any(isinstance(s, dict) and s.get("call_key") == key for s in held)


def offer(session_factory: Any, run_id: str, summary: dict[str, Any], delta: dict[str, Any] | None) -> str:
    """Add the Stage 2 proposal when the stage has an open draft that does not hold this call yet.
    An approved stage is left alone (a proposal would open a new draft of it): the analyst sends it
    from the page instead. Returns the proposal id, or ""."""
    from erw.services.approvals import StageWorkflow

    wf = StageWorkflow(session_factory)
    current = wf.current(run_id, StageId.BUSINESS)
    if current is None or current.status != Status.DRAFT or already_offered(current, summary["call_key"]):
        return ""
    prop = proposal(summary, list(current.payload.get(TARGET) or []), delta)
    wf.add_proposals(run_id, StageId.BUSINESS, [prop])
    return prop.proposal_id


# ------------------------------------------------------------------ the job
_STATE: dict[str, dict[str, Any]] = {}
_THREADS: dict[str, threading.Thread] = {}
_CHECKED: dict[str, tuple[float, str]] = {}  # run -> (when, document signature)
_GUARD = threading.Lock()
_WORK = threading.Lock()  # one scoring job at a time: the model and the CPU are shared


def state(run_id: str | None) -> dict[str, Any]:
    """{status: none | working | done | failed, msg, version}. ``version`` grows each time a job ends."""
    if not run_id:
        return {"status": "none", "msg": "", "version": 0}
    with _GUARD:
        return dict(_STATE.get(run_id) or {"status": "none", "msg": "", "version": 0})


def _set(run_id: str, status: str, msg: str) -> None:
    with _GUARD:
        old = _STATE.get(run_id) or {}
        version = int(old.get("version") or 0) + (1 if status in ("done", "failed") else 0)
        _STATE[run_id] = {"status": status, "msg": msg, "version": version}


_LAST_USE = [0.0]


def _unload_later(engine: Any) -> None:
    """Give the model's memory back once no job has used it for a while. Loading it is the slow part
    on a machine short of memory, so it is kept for the next company opened soon after."""
    _LAST_USE[0] = stamp = time.monotonic()

    def drop() -> None:
        if _LAST_USE[0] == stamp and _WORK.acquire(blocking=False):
            try:
                engine.unload()
            finally:
                _WORK.release()

    timer = threading.Timer(UNLOAD_AFTER_S, drop)
    timer.daemon = True
    timer.start()


def _label(mat: er.Material) -> str:
    what = er.KIND_LABEL.get(mat.kind, "call").lower()
    return f"{mat.period + ' ' if mat.period else ''}{what} of {mat.call_date}"


def run_job(
    run_id: str,
    session_factory: Any,
    *,
    client: Any = None,
    backend: finbert.SentimentBackend | None = None,
    docs_base: Path | None = None,
    cache_base: Path | None = None,
    propose: bool = True,
    av: Any = None,
) -> dict[str, Any]:
    """Find the run's latest call, score what is not cached, register it and offer the proposal.
    Synchronous; :func:`ensure` runs it on a background thread. Returns the final state."""
    _set(run_id, "working", "Looking for the latest earnings call…")
    seen = marker(run_id, cache_base)
    try:
        ctx = context(session_factory, run_id, client if client is not None else False, cache_base)
        found = find(ctx, client, docs_base, av)
        data: dict[str, Any] = {
            **seen,
            "ticker": ctx.ticker,
            "cik": ctx.cik,
            "sic": ctx.sic,
            "notes": found.notes,
            "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "error": "",
        }
        if found.primary is None:
            data.update(primary="", series=[])
            _save_marker(run_id, data, cache_base)
            msg = " ".join(found.notes) or "No earnings call found."
            _set(run_id, "done", f"Earnings call: none found. {msg}")
            return state(run_id)

        todo = [found.primary, *found.others]
        keys = [ca.call_key(m) for m in todo]
        missing = [
            m for m, k in zip(todo, keys, strict=True) if load_record(ctx.ticker, k, cache_base) is None
        ]
        scored_now = 0
        if missing:
            if backend is None and not finbert.available():
                raise RuntimeError("FinBERT is not installed: run `uv sync` in the repo.")
            with _WORK:
                engine = backend or finbert.default_backend()
                loaded_here = getattr(engine, "_pipe", object()) is None
                try:
                    for n, mat in enumerate(missing, 1):
                        head = f"Scoring the {_label(mat)} ({n} of {len(missing)})"
                        _set(run_id, "working", head + "…")

                        def tick(done: int, total: int, head: str = head) -> None:
                            _set(run_id, "working", f"{head}: {done} of {total} sentences")

                        try:
                            record = ca.score(
                                mat, engine, progress=tick, explain_top=EXPLAIN_TOP if n == 1 else 0
                            )
                        except ValueError:
                            continue  # nothing scorable in this one; the others still count
                        save_record(ctx.ticker, record, cache_base)
                        scored_now += 1
                finally:
                    if loaded_here and hasattr(engine, "unload"):
                        _unload_later(engine)

        primary_key = keys[0]
        if load_record(ctx.ticker, primary_key, cache_base) is None:
            raise RuntimeError(f"The {_label(found.primary)} has no sentences that can be scored.")
        registered = dict(seen.get("registered") or {})
        latest_release = found.release or next((m for m in todo if m.origin == "edgar"), None)
        if latest_release is not None and ca.call_key(latest_release) not in registered:
            # once per release: a document the analyst later removes from the run is not put back
            doc_id = register_release(ctx, latest_release, session_factory, docs_base)
            if doc_id:
                registered[ca.call_key(latest_release)] = doc_id
        data.update(
            primary=primary_key,
            series=[k for k in keys if load_record(ctx.ticker, k, cache_base) is not None],
            registered=registered,
        )
        _save_marker(run_id, data, cache_base)

        offered = ""
        if propose:
            shown = view(session_factory, run_id, cache_base=cache_base)
            if shown and shown.get("summary"):
                try:
                    offered = offer(session_factory, run_id, shown["summary"], shown.get("change"))
                except Exception:  # noqa: BLE001 - the analysis stands; the page offers a button
                    offered = ""
                if offered:
                    data["proposed"] = [*(seen.get("proposed") or []), primary_key]
                    _save_marker(run_id, data, cache_base)
        what = _label(found.primary)
        tail = " A Stage 2 proposal was added." if offered else ""
        fresh = f"scored {scored_now} document(s)" if scored_now else "already scored"
        _set(run_id, "done", f"Earnings call: {what} ({fresh}).{tail}")
    except Exception as exc:  # noqa: BLE001 - shown to the analyst; the page keeps working
        _save_marker(run_id, {**seen, "error": str(exc)}, cache_base)
        _set(run_id, "failed", f"Earnings call analysis failed: {exc}")
    return state(run_id)


def _doc_signature(run_id: str) -> str:
    """Changes when a document is added to or removed from the run (file names only: no parsing)."""
    from erw.services import research_docs as docs

    folder = docs._dir(run_id)
    return ",".join(sorted(p.name for p in folder.glob("doc_*.json"))) if folder.is_dir() else ""


def ensure(run_id: str | None, session_factory: Any, force: bool = False) -> dict[str, Any]:
    """Start the background job for a run when it is due, and return the current state at once.

    Due: the run has not been checked by this process, a document was added to it since the last check,
    or the last check is older than :data:`RECHECK_S` (EDGAR's filing list is cached for six hours by
    the SEC client, so a recheck is cheap). Calls already scored are read from the cache."""
    if not run_id:
        return state(None)
    signature = _doc_signature(run_id)
    with _GUARD:
        thread = _THREADS.get(run_id)
        if thread is not None and thread.is_alive():
            return dict(_STATE.get(run_id) or {})
        last = _CHECKED.get(run_id)
        due = force or last is None or last[1] != signature or time.monotonic() - last[0] > RECHECK_S
        if not due:
            return dict(_STATE.get(run_id) or {"status": "none", "msg": "", "version": 0})
        _CHECKED[run_id] = (time.monotonic(), signature)
        old = _STATE.get(run_id) or {}
        _STATE[run_id] = {
            "status": "working",
            "msg": "Looking for the latest earnings call…",
            "version": int(old.get("version") or 0),
        }

        def work() -> None:
            from erw.ingest import alpha_vantage
            from erw.ingest.sec import default_client

            run_job(run_id, session_factory, client=default_client(), av=alpha_vantage.default_client())
            # The job itself may have added the release to the store: that file counts as checked. A
            # transcript the analyst uploaded while the job ran was not read, so it must make the next
            # call due (taking the store as it is now would leave it unscored until the recheck).
            own = {f"{d}.json" for d in (marker(run_id).get("registered") or {}).values()}
            seen = set(filter(None, signature.split(",")))
            now = set(filter(None, _doc_signature(run_id).split(",")))
            with _GUARD:
                _CHECKED[run_id] = (time.monotonic(), ",".join(sorted(seen | (now & own))))

        thread = threading.Thread(target=work, name=f"call-auto-{run_id}", daemon=True)
        _THREADS[run_id] = thread
        thread.start()
        return dict(_STATE[run_id])


# ------------------------------------------------------------------ reading (no network, no model)
def _point(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "call_date": summary.get("call_date", ""),
        "period": summary.get("period", ""),
        "kind": summary.get("kind", ""),
        "kind_label": summary.get("kind_label", ""),
        "source": summary.get("source", ""),
        "sentences": summary.get("sentences", 0),
        "tone": summary.get("tone"),
        "outlook_tone": summary.get("outlook_tone"),
        "negative_share": (summary.get("shares") or {}).get("negative"),
        "call_key": summary.get("call_key", ""),
    }


def view(
    session_factory: Any, run_id: str | None, *, cache_base: Path | None = None
) -> dict[str, Any] | None:
    """What the pages show for a run: the latest call's summary by the run's topics, the change from
    the previous call of the same kind, the trend, guidance quotes and notes. None before any check."""
    if not run_id:
        return None
    seen = marker(run_id, cache_base)
    if not seen:
        return None
    out: dict[str, Any] = {
        "notes": list(seen.get("notes") or []),
        "error": str(seen.get("error") or ""),
        "checked_at": seen.get("checked_at", ""),
        "summary": None,
        "change": None,
        "trend": [],
        "outlook_quotes": {"negative": [], "positive": []},
        "proposed": bool(seen.get("primary") and seen.get("primary") in (seen.get("proposed") or [])),
    }
    ticker, key = str(seen.get("ticker") or ""), str(seen.get("primary") or "")
    record = load_record(ticker, key, cache_base) if ticker and key else None
    if record is None:
        return out
    ctx = context(session_factory, run_id, False, cache_base)
    topics = ctx.topics()
    summary = ca.summarize(record, topics)
    registered = (seen.get("registered") or {}).get(key)
    if registered and not summary.get("doc_id"):
        summary["doc_id"] = registered
    out["summary"] = summary
    if summary["sentences"] < FEW_SENTENCES:
        out["notes"].append(
            f"Only {summary['sentences']} sentences could be scored: too few for the topic and section "
            "figures to mean much. Read the quotes, and upload the call transcript for a fuller reading."
        )
    out["outlook_quotes"] = ca.outlook_quotes(record)
    earlier = []
    for other in seen.get("series") or []:
        rec = load_record(ticker, other, cache_base) if other != key else None
        if rec is not None and rec["meta"].get("call_date", "") <= summary.get("call_date", ""):
            earlier.append(ca.summarize(rec, topics, quotes=0))
    earlier.sort(key=lambda s: s.get("call_date", ""), reverse=True)
    same = next((s for s in earlier if s.get("kind") == summary.get("kind")), None)
    if same is not None:
        out["change"] = ca.change(summary, same)
    out["trend"] = [_point(s) for s in [summary, *earlier]]
    return out


def latest_for_ticker(session_factory: Any, ticker: str) -> dict[str, Any] | None:
    """The automatic reading of a company's latest call, from its most recent run (Coverage)."""
    from erw.services.runs import RunService

    want = (ticker or "").upper()
    if not want:
        return None
    for run in sorted(RunService(session_factory).list(), key=lambda r: r.created_at, reverse=True):
        seen = marker(run.run_id)
        if str(seen.get("ticker") or "").upper() == want and seen.get("primary"):
            shown = view(session_factory, run.run_id)
            if shown and shown.get("summary"):
                return shown
    return None


__all__ = [
    "AGENT_ID",
    "TARGET",
    "UPLOAD_HINT",
    "Found",
    "RunContext",
    "already_offered",
    "context",
    "ensure",
    "find",
    "latest_for_ticker",
    "load_record",
    "marker",
    "offer",
    "proposal",
    "records",
    "register_release",
    "run_job",
    "save_record",
    "state",
    "uploaded",
    "view",
]
