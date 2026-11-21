"""How the run's uploaded documents flow through the six stages.

One store per run (:mod:`erw.services.research_docs`) is filled from any stage's upload box. This module
answers the questions that cut across stages:

* :func:`stages_for`: which stages a document can inform, from what was read in it (any used document:
  Stage 1 key questions, Stage 2 drivers and talking points, Stage 6 claims; reported figures: Stage 3;
  broker forecasts or company guidance: Stage 4; a rating, target or valuation method: Stage 5). A related
  company's note is context for Stage 2 only; a document that is not about the company informs nothing.
* :func:`used_by`: which stages actually cited each document in a proposal (from the evidence the agents
  attached), so the list shows use, not just presence.
* :func:`new_since` / :func:`pending`: documents added after a stage's agent last ran (or after its
  current version was made, when no agent ran) that the stage can use: the "N new documents since this
  version, re-run agent" notice.
* :func:`cite_pages`: fills the page number and the doc id on evidence that quotes a stored document but
  came without them (the Stage 2 reader reads joined page text), so every citation opens the right page.
* :func:`sheet_tables`: the tables in an uploaded spreadsheet, for the Stage 3 importer.

**A new document flags stages; it never marks them STALE.** Stale propagation
(:mod:`erw.services.stale`) means "an approved input this version was built on has changed", and forces
re-approval down the chain. A new document changes no approved data: it is new evidence the analyst may
or may not act on. So approved versions stay approved and unchanged; the agent panel of each affected stage
says how many new documents arrived since its version and suggests re-running the agent, whose proposals
go through review as usual.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from erw.domain.models import Proposal, StageId
from erw.services import research_docs as docs

STAGE_NAMES = {
    1: "Brief",
    2: "Industry & business",
    3: "Statements",
    4: "Forecast",
    5: "Valuation",
    6: "Report",
}


def _has_reported(rec: dict[str, Any]) -> bool:
    if any(s.get("kind") == "reported" for s in rec.get("statements") or []):
        return True
    if any(v.get("role") == "actual" or v.get("estimate") is False for v in rec.get("values") or []):
        return True
    return bool(rec.get("sheets"))


def _has_forecast(rec: dict[str, Any]) -> bool:
    if any(s.get("kind") == "guidance" for s in rec.get("statements") or []):
        return True
    return any(v.get("role") != "actual" and v.get("estimate", True) for v in rec.get("values") or [])


def _has_view(rec: dict[str, Any]) -> bool:
    v = rec.get("view") or {}
    return any(v.get(k) for k in ("rating", "price_target", "valuation_method", "wacc", "multiple"))


def stages_for(rec: dict[str, Any]) -> list[int]:
    """The stages this document can inform, from what was read in it (see the module docstring)."""
    if rec.get("routed"):  # a Capital IQ / terminal export: read by the Street chips (Stages 4 and 5)
        return [4, 5]
    state = docs.status(rec)[0]
    if state == "excluded":
        return []
    if state == "related":
        return [2]
    out = {1, 2, 6}
    if _has_reported(rec):
        out.add(3)
    if _has_forecast(rec):
        out.add(4)
    if _has_view(rec):
        out.add(5)
    return sorted(out)


def _utc(t: Any) -> datetime | None:
    if isinstance(t, str):
        try:
            t = datetime.fromisoformat(t)
        except ValueError:
            return None
    if not isinstance(t, datetime):
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def new_since(
    run_id: str, stage: int, since: Any, base: Path | None = None, recs: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Documents added after ``since`` (a datetime or ISO string) that ``stage`` can use."""
    when = _utc(since)
    if when is None:
        return []
    recs = recs if recs is not None else docs.documents(run_id, base, with_text=False)
    out = []
    for rec in recs:
        added = _utc(rec.get("added_at"))
        if added is not None and added > when and stage in stages_for(rec):
            out.append(rec)
    return out


def last_seen(wf: Any, run_id: str, stage: StageId) -> datetime | None:
    """When the stage last looked at the documents: its agent's last run, else its current version's
    creation (``None`` when the stage has no version yet: its first agent run reads everything)."""
    from erw.services import agent_runs as ar

    info = ar.last_run(wf, run_id, stage)
    cur = wf.current(run_id, stage)
    if cur is None:
        return None
    times = [t for t in (_utc(info.ran_at) if info else None, _utc(cur.created_at)) if t is not None]
    return max(times) if times else None


def pending(
    wf: Any, run_id: str, base: Path | None = None, recs: list[dict[str, Any]] | None = None
) -> dict[int, list[dict[str, Any]]]:
    """{stage: documents added since that stage last looked}, for stages that have a version."""
    recs = recs if recs is not None else docs.documents(run_id, base, with_text=False)
    out: dict[int, list[dict[str, Any]]] = {}
    for stage in StageId:
        seen = last_seen(wf, run_id, stage)
        if seen is None:
            continue
        new = new_since(run_id, int(stage), seen, base, recs)
        if new:
            out[int(stage)] = new
    return out


def notice(new: list[dict[str, Any]]) -> str:
    """The agent panel's line for a stage with new documents ("" when none)."""
    if not new:
        return ""
    names = ", ".join(str(r.get("filename") or r["doc_id"]) for r in new[:3])
    more = f" and {len(new) - 3} more" if len(new) > 3 else ""
    n = len(new)
    return (
        f"{n} new document{'s' if n != 1 else ''} since this version ({names}{more}): re-run the agent to "
        "use them. Approved data is not changed until you accept a proposal."
    )


def used_by(wf: Any, run_id: str) -> dict[str, list[int]]:
    """{doc_id: [stages whose proposals cite it]} for the run (proposals of every version)."""
    from sqlalchemy import select

    from erw.db.tables import EvidenceRow, ProposalRow, StageOutputRow

    with wf.Session() as s:
        rows = s.execute(
            select(StageOutputRow.stage, ProposalRow.evidence_ids)
            .join(ProposalRow, ProposalRow.output_id == StageOutputRow.output_id)
            .where(StageOutputRow.run_id == run_id)
        ).all()
        stage_of: dict[str, int] = {}
        for stage, ids in rows:
            for eid in ids or []:
                stage_of[eid] = int(stage)
        if not stage_of:
            return {}
        out: dict[str, set[int]] = {}
        ids = list(stage_of)
        for i in range(0, len(ids), 500):
            for eid, doc_id, ref in s.execute(
                select(EvidenceRow.evidence_id, EvidenceRow.doc_id, EvidenceRow.ref).where(
                    EvidenceRow.evidence_id.in_(ids[i : i + 500])
                )
            ):
                key = doc_id or (ref if str(ref or "").startswith("doc_") else "")
                if key:
                    out.setdefault(key, set()).add(stage_of[eid])
    return {k: sorted(v) for k, v in out.items()}


# ------------------------------------------------------------------ citations
def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def page_of(rec: dict[str, Any], quote: str) -> int | None:
    """The page of a stored document (with text) that contains ``quote`` (first ~60 characters)."""
    probe = _norm(quote)[:60]
    if len(probe) < 12:
        return None
    for n, text in enumerate(rec.get("text") or [], 1):
        if probe in _norm(text):
            return n
    return None


def cite_pages(run_id: str, proposals: list[Proposal], base: Path | None = None) -> int:
    """Give evidence that quotes a stored document its doc id, page and where it was uploaded. Returns
    how many citations were completed."""
    recs: dict[str, dict[str, Any]] | None = None
    done = 0
    for p in proposals:
        for ev in p.evidence:
            key = ev.doc_id or (ev.ref if str(ev.ref or "").startswith("doc_") else "")
            if not key:
                continue
            if recs is None:
                recs = {r["doc_id"]: r for r in docs.documents(run_id, base)}
            rec = recs.get(key)
            if rec is None:
                continue
            changed = False
            if not ev.doc_id:
                ev.doc_id = key
                changed = True
            if ev.ref == key:  # show the file, not the store's id
                ev.ref = str(rec.get("filename") or key)
                changed = True
            if not ev.page and ev.quote:
                page = page_of(rec, ev.quote)
                if page:
                    ev.page = str(page)
                    changed = True
            where = rec.get("added_stage")
            if ev.locator.startswith("Your Stage 2 input") or not ev.locator:
                ev.locator = (f"p.{ev.page} · " if ev.page else "") + (
                    f"uploaded at Stage {where}" if where else "uploaded document"
                )
                changed = True
            done += int(changed)
    return done


# ------------------------------------------------------------------ spreadsheets
def sheet_tables(rec: dict[str, Any]) -> list[Any]:
    """Import tables (:mod:`erw.ingest.user_import`) from a stored spreadsheet's rows: broker models in
    the Bloomberg layout, or any sheet with periods across a header row and lines down the first column."""
    from erw.ingest import bloomberg_model
    from erw.ingest.user_import import _section, read_rows

    name = str(rec.get("filename") or "spreadsheet")
    out = []
    for sheet, rows in (rec.get("sheets") or {}).items():
        grid: list[list[Any]] = [list(r) for r in rows]
        if bloomberg_model.is_model(grid):
            model = bloomberg_model.read(grid, f"{name} / {sheet}")
            if model:
                out.append(model)
                continue
        title = " ".join(str(v) for r in grid[:6] for v in r if isinstance(v, str))
        t = read_rows(grid, f"{name} / {sheet}", _section(sheet) or _section(title))
        if t:
            out.append(t)
    return out


__all__ = [
    "STAGE_NAMES",
    "cite_pages",
    "last_seen",
    "new_since",
    "notice",
    "page_of",
    "pending",
    "sheet_tables",
    "stages_for",
    "used_by",
]
