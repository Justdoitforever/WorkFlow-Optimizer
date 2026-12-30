"""Agent panel services: run an agent with history and suppression, override stats, filters, bulk decisions.

* ``run_agent``: builds the agent's context (incl. the approved upstream versions), calls the stage agent,
  drops values the analyst rejected before for the same company and field (noted in the rationale of the
  proposals that remain for that field, and in the run record), adds the rest as proposals and records an
  ``agent_run`` row: when, which agent, on which upstream versions, how many proposals, what was skipped.
* ``last_run`` / ``rerun_suggested``: the latest run and whether the upstream versions changed since.
* ``override_stats``: per agent and field, how often the analyst edited or rejected its proposals, and why
  (from feedback_log joined with the proposals), for the "learn from overrides" line in the panel.
* ``filter_proposals`` / ``bulk_decide``: the panel's filters and bulk accept / reject.

Decisions always go through ``StageWorkflow.decide_proposal`` so feedback_log and review events keep working.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select

from erw.agents.base import AGENTS, EXTRA_AGENTS, AgentContext
from erw.db.tables import FeedbackLogRow, ProposalRow, ResearchRunRow, StageOutputRow
from erw.db.tables_agents import AgentRunRow
from erw.domain.models import ClaimType, Decision, Proposal, ReasonCode, StageId, new_id, utcnow
from erw.services.approvals import StageWorkflow
from erw.services.repository import Repository
from erw.services.stale import WorkflowError, inherited_input

FACT_TYPES = {ClaimType.REPORTED_FACT.value, ClaimType.GUIDANCE.value, ClaimType.CONSENSUS.value}
REASON_LABELS = {
    "wrong_number": "wrong number",
    "missing_source": "missing source",
    "bad_judgment": "bad judgment",
    "off_scope": "off scope",
    "other": "other",
}


# Fields an agent generates afresh on every run: two proposals that differ only in these are the same.
_GENERATED = {"item_id", "source_id", "evidence_id", "priority"}


def _without_generated(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_generated(v) for k, v in value.items() if k not in _GENERATED}
    if isinstance(value, list):
        return [_without_generated(v) for v in value]
    return value


def value_key(value: Any) -> str:
    """Stable text form of a proposed value, for "rejected before" and "already waiting" comparisons.
    Generated ids are left out, so the same peer, driver or KPI proposed again is recognised."""
    return json.dumps(_without_generated(value), sort_keys=True, default=str)


def field_of(target_path: str) -> str:
    """Field a proposal writes to, without list-append markers: ``facts[]`` -> ``facts``."""
    return target_path.replace("[]", "")


def _agent(agent_id: str) -> Any:
    for a in AGENTS.values():
        if a.agent_id == agent_id:
            return a
    for extras in EXTRA_AGENTS.values():
        for a in extras:
            if a.agent_id == agent_id:
                return a
    return None


def _norm(v: Any) -> str:
    return " ".join(str(v if v is not None else "").lower().split())


def compare_key(p: Proposal) -> str:
    """Text form of a proposal's value for "same as before" checks: ``value_key`` without the fields the
    agent generates afresh each run (an agent lists them in ``generated_fields``, by field: an exhibit's
    new id, a claim's new evidence id)."""
    generated = getattr(_agent(p.agent_id), "generated_fields", None) or {}
    extra = set(generated.get(field_of(p.target_path), ()))
    v = p.proposed_value
    if extra and isinstance(v, dict):
        v = {k: x for k, x in v.items() if k not in extra}
    return value_key(v)


def item_key(p: Proposal) -> tuple[str, str, str]:
    """Which item a proposal is about, so a re-run recognises it even when its wording changed:
    (agent, field, identity). A single-value field is one item; a list item is identified by the fields
    its agent names in ``item_keys`` (an exhibit by its chart, a section by its title), a text item by its
    text, anything else by its whole value."""
    fld = field_of(p.target_path)
    if not p.target_path.endswith("[]"):
        return (p.agent_id, fld, "")
    keys = (getattr(_agent(p.agent_id), "item_keys", None) or {}).get(fld)
    v = p.proposed_value
    if keys and isinstance(v, dict):
        ident = [_norm(v.get(k)) for k in keys]
        if any(ident):
            return (p.agent_id, fld, json.dumps(ident))
    if isinstance(v, str):
        return (p.agent_id, fld, _norm(v))
    return (p.agent_id, fld, compare_key(p))


@dataclass
class Matched:
    """What a re-run found against the draft's proposals."""

    fresh: list[Proposal] = field(default_factory=list)  # new items, or changed since decided
    refresh: list[tuple[str, Proposal]] = field(default_factory=list)  # (pending id, newer content)
    waiting: int = 0  # the same content is already waiting for a decision
    decided: int = 0  # the same content was already accepted, edited or rejected


def match_existing(new: list[Proposal], existing: list[Proposal]) -> Matched:
    """Sort a re-run's proposals against the draft's: the same item with the same content (pending or
    decided) is not proposed again; the same item with changed content updates the one still pending, or
    is proposed afresh when the earlier one was decided (a rejected item comes back only when its content
    changed). Matching is by item (``item_key``), not by text alone."""
    out = Matched()
    pending: dict[tuple[str, str, str], list[Proposal]] = {}
    decided: dict[tuple[str, str, str], set[str]] = {}
    for e in existing:
        if e.decision is None:
            pending.setdefault(item_key(e), []).append(e)
        else:
            decided.setdefault(item_key(e), set()).add(compare_key(e))
    used: set[str] = set()
    for p in new:
        k, ck = item_key(p), compare_key(p)
        waiting = [e for e in pending.get(k, []) if e.proposal_id not in used]
        same = next((e for e in waiting if compare_key(e) == ck), None)
        if same is not None:
            used.add(same.proposal_id)
            out.waiting += 1
        elif ck in decided.get(k, set()):
            out.decided += 1
        elif waiting:
            used.add(waiting[0].proposal_id)
            out.refresh.append((waiting[0].proposal_id, p))
        else:
            out.fresh.append(p)
    return out


# ------------------------------------------------------------------ run history
@dataclass
class AgentRunInfo:
    agent_id: str
    ran_at: datetime
    upstream_output_ids: list[str]
    proposals: int
    suppressed: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _company_run_ids(s: Any, run_id: str) -> list[str]:
    """Runs for the same company as ``run_id`` (by run ticker), including itself."""
    run = s.get(ResearchRunRow, run_id)
    if run is None or not run.ticker:
        return [run_id]
    rows = s.execute(select(ResearchRunRow.run_id).where(ResearchRunRow.ticker == run.ticker)).scalars()
    return list(rows) or [run_id]


def rejected_before(wf: StageWorkflow, run_id: str, stage: StageId) -> dict[tuple[str, str, str], int]:
    """(agent_id, field, value key) -> times the analyst rejected that exact value for this company."""
    with wf.Session() as s:
        runs = _company_run_ids(s, run_id)
        q = (
            select(ProposalRow.agent_id, ProposalRow.target_path, ProposalRow.proposed_value)
            .join(StageOutputRow, StageOutputRow.output_id == ProposalRow.output_id)
            .where(StageOutputRow.run_id.in_(runs))
            .where(StageOutputRow.stage == int(stage))
            .where(ProposalRow.decision == Decision.REJECTED.value)
        )
        out: Counter[tuple[str, str, str]] = Counter()
        for agent_id, path, value in s.execute(q):
            ck = compare_key(Proposal(agent_id=agent_id, target_path=path, proposed_value=value))
            out[(agent_id, field_of(path), ck)] += 1
        return dict(out)


def suppress(
    proposals: list[Proposal], rejected: dict[tuple[str, str, str], int]
) -> tuple[list[Proposal], list[dict[str, Any]]]:
    """Drop proposals whose value was rejected before for the same agent and field; note it on the
    proposals kept for that field. Returns (kept, skipped summaries)."""
    kept, skipped = [], []
    for p in proposals:
        key = (p.agent_id, field_of(p.target_path), compare_key(p))
        if key in rejected:
            skipped.append(
                {"field": field_of(p.target_path), "value": p.proposed_value, "times": rejected[key]}
            )
        else:
            kept.append(p)
    by_field = Counter(s["field"] for s in skipped)
    for p in kept:
        n = by_field.get(field_of(p.target_path))
        if n:
            note = f"Skipped {n} value{'s' if n != 1 else ''} you rejected before for this company and field."
            p.rationale = f"{p.rationale} {note}".strip()
    return kept, skipped


PREVIOUS = 3  # earlier versions of a stage whose inputs an agent may read back


def run_agent(wf: StageWorkflow, run_id: str, stage: StageId) -> tuple[str, AgentRunInfo]:
    """Run the stage's agent on the working draft (created if needed). Returns (message, run info)."""
    agent = AGENTS.get(stage)
    if agent is None:
        raise WorkflowError("No agent for this stage yet. Enter the output by hand.")
    cur = wf.current(run_id, stage)
    if cur is None or cur.status.value != "draft":
        cur = wf.create_draft(run_id, stage, note="draft for agent run")
    version, parents = cur.version, list(cur.parent_output_ids)

    def previous() -> list[dict[str, Any]]:
        out, seen = [], [parents]
        for o in sorted(wf.history(run_id, stage, proposals=False), key=lambda o: -o.version):
            if o.version < version and list(o.parent_output_ids) not in seen:
                seen.append(list(o.parent_output_ids))
                out.append(dict(o.input.inherited))
        return out[:PREVIOUS]

    ctx = AgentContext(
        run_id, stage, cur.input, cur.payload, cur.note, parent_output_ids=parents, previous=previous
    )
    props = agent.propose(ctx)
    for extra in EXTRA_AGENTS.get(stage, []):
        try:
            props += extra.propose(ctx)
        except Exception as exc:  # noqa: BLE001 - an upload reader problem must not block the stage agent
            ctx.notes.append(f"Uploaded documents could not be read ({type(exc).__name__}: {exc}).")
    try:  # citations of the run's uploaded documents: doc id, page and where it was uploaded
        from erw.services import doc_flow

        doc_flow.cite_pages(run_id, props)
    except Exception:  # noqa: BLE001 - a citation detail must not block the agent run
        pass
    kept, skipped = suppress(props, rejected_before(wf, run_id, stage))
    m = match_existing(kept, list(cur.proposals))
    kept = m.fresh
    if kept:
        wf.add_proposals(run_id, stage, kept)
    refreshed = wf.refresh_proposals(run_id, stage, m.refresh)
    info = AgentRunInfo(
        agent_id=agent.agent_id,
        ran_at=utcnow(),
        upstream_output_ids=list(cur.parent_output_ids),
        proposals=len(kept),
        suppressed=skipped,
        notes=list(ctx.notes),
    )
    with wf.Session.begin() as s:
        s.add(
            AgentRunRow(
                agent_run_id=new_id("arun"),
                run_id=run_id,
                stage=int(stage),
                output_id=cur.output_id,
                agent_id=info.agent_id,
                upstream_output_ids=info.upstream_output_ids,
                proposals=info.proposals,
                suppressed=json.loads(json.dumps(skipped, default=str)),
                notes=info.notes,
                note="",
                ran_at=info.ran_at,
            )
        )
    msg = f"{len(kept)} proposal(s) added."
    if skipped:
        msg += f" {len(skipped)} skipped: you rejected the same value before."
    if refreshed:
        msg += f" {refreshed} waiting proposal(s) updated: their content changed."
    if m.waiting:
        msg += f" {m.waiting} already waiting for your decision."
    if m.decided:
        msg += f" {m.decided} unchanged since you decided them."
    if ctx.notes:
        msg += " " + " ".join(ctx.notes)
    return msg, info


def last_run(wf: StageWorkflow, run_id: str, stage: StageId) -> AgentRunInfo | None:
    with wf.Session() as s:
        row = s.execute(
            select(AgentRunRow)
            .where(AgentRunRow.run_id == run_id, AgentRunRow.stage == int(stage))
            .order_by(AgentRunRow.ran_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        if row is None:
            return None
        return AgentRunInfo(
            agent_id=row.agent_id,
            ran_at=row.ran_at,
            upstream_output_ids=list(row.upstream_output_ids or []),
            proposals=row.proposals,
            suppressed=list(row.suppressed or []),
            notes=list(row.notes or []),
        )


def current_upstream(wf: StageWorkflow, run_id: str, stage: StageId) -> list[str]:
    """The approved upstream versions this stage would build on now."""
    with wf.Session() as s:
        try:
            _, parents = inherited_input(Repository(s), run_id, stage)
        except WorkflowError:
            return []
        return list(parents)


def rerun_suggested(wf: StageWorkflow, run_id: str, stage: StageId, info: AgentRunInfo | None) -> bool:
    """True when an upstream stage was re-approved (new version) since the agent last ran."""
    if info is None:
        return False
    return sorted(info.upstream_output_ids) != sorted(current_upstream(wf, run_id, stage))


# ------------------------------------------------------------------ learn from overrides
@dataclass
class FieldStat:
    agent_id: str
    field: str
    decided: int
    rejected: int
    edited: int
    reasons: dict[str, int]

    @property
    def overridden(self) -> int:
        return self.rejected + self.edited

    @property
    def rate(self) -> float:
        return self.overridden / self.decided if self.decided else 0.0

    def sentence(self) -> str:
        top = ", ".join(
            f"{REASON_LABELS.get(r, r)} x{n}" for r, n in sorted(self.reasons.items(), key=lambda kv: -kv[1])
        )
        parts = []
        if self.rejected:
            parts.append(f"rejected {self.rejected}")
        if self.edited:
            parts.append(f"edited {self.edited}")
        return (
            f"{self.field}: you {' and '.join(parts)} of {self.decided} suggestion"
            f"{'s' if self.decided != 1 else ''}" + (f" ({top})" if top else "")
        )


def override_stats(wf: StageWorkflow, stage: StageId, agent_id: str | None = None) -> list[FieldStat]:
    """Per agent and field: decided, rejected, edited and the reasons, across all runs (newest data)."""
    with wf.Session() as s:
        q = (
            select(
                FeedbackLogRow.agent_id,
                ProposalRow.target_path,
                FeedbackLogRow.decision,
                FeedbackLogRow.reason_code,
            )
            .join(
                ProposalRow,
                (ProposalRow.proposal_id == FeedbackLogRow.proposal_id)
                & (ProposalRow.output_id == FeedbackLogRow.output_id),
            )
            .where(FeedbackLogRow.stage == int(stage))
            .where(FeedbackLogRow.decision.in_(("accepted", "edited", "rejected")))
        )
        if agent_id:
            q = q.where(FeedbackLogRow.agent_id == agent_id)
        acc: dict[tuple[str, str], FieldStat] = {}
        for agent, path, decision, reason in s.execute(q):
            key = (agent or "", field_of(path))
            st = acc.setdefault(key, FieldStat(key[0], key[1], 0, 0, 0, {}))
            st.decided += 1
            if decision == "rejected":
                st.rejected += 1
            elif decision == "edited":
                st.edited += 1
            if decision == "rejected" and reason:
                st.reasons[reason] = st.reasons.get(reason, 0) + 1
    return sorted(acc.values(), key=lambda f: (-f.overridden, -f.decided, f.field))


# ------------------------------------------------------------------ filters and bulk actions
@dataclass
class Filters:
    claim_type: str = "all"  # all | <ClaimType value> | facts (reported/guidance/consensus) | judgments
    field: str = "all"
    status: str = "pending"  # pending | decided | all
    missing_evidence: bool = False


def matches(p: Proposal, f: Filters) -> bool:
    ct = p.claim_type.value
    if f.claim_type == "facts" and ct not in FACT_TYPES:
        return False
    if f.claim_type == "judgments" and ct in FACT_TYPES:
        return False
    if f.claim_type not in ("all", "facts", "judgments") and ct != f.claim_type:
        return False
    if f.field not in ("all", "", None) and field_of(p.target_path) != f.field:
        return False
    if f.status == "pending" and p.decision is not None:
        return False
    if f.status == "decided" and p.decision is None:
        return False
    return not (f.missing_evidence and p.evidence)


def filter_proposals(proposals: list[Proposal], f: Filters) -> list[Proposal]:
    return [p for p in proposals if matches(p, f)]


def needs_confirmation(proposals: list[Proposal]) -> list[Proposal]:
    """Pending proposals in a bulk accept that are assumptions, judgments or AI drafts (not facts)."""
    return [p for p in proposals if p.decision is None and p.claim_type.value not in FACT_TYPES]


def bulk_decide(
    wf: StageWorkflow,
    run_id: str,
    stage: StageId,
    proposals: list[Proposal],
    decision: Decision,
    reason: ReasonCode | None = None,
    confirmed: bool = False,
) -> str:
    """Accept or reject every pending proposal in ``proposals``. Accepting assumptions / judgments /
    AI drafts in bulk needs ``confirmed`` (the panel's "I have reviewed them" tick)."""
    pending = [p for p in proposals if p.decision is None]
    if not pending:
        raise WorkflowError("No pending proposals match the filters.")
    if decision == Decision.ACCEPTED and not confirmed:
        risky = needs_confirmation(pending)
        if risky:
            raise WorkflowError(
                f"{len(risky)} of these are assumptions, judgments or AI drafts. Tick “I have reviewed "
                "them” to accept them in bulk, or filter to facts only."
            )
    # One transaction for the whole list (StageWorkflow.decide_proposals): a feedback row and a review
    # event per proposal, as before, without a full save and re-read of the stage for each of them.
    wf.decide_proposals(
        run_id,
        stage,
        [p.proposal_id for p in pending],
        decision,
        reason_code=reason if decision == Decision.REJECTED else None,
        note=f"bulk {decision.value}",
    )
    verb = "Accepted" if decision == Decision.ACCEPTED else "Rejected"
    return f"{verb} {len(pending)} proposal(s)."
