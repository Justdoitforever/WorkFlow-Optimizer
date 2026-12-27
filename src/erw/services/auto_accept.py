"""What "Run all" may accept without the analyst, and the log that lets every such acceptance be undone.

**The rule** (:func:`assess`; shown to the analyst as :data:`RULE`). A pending proposal is accepted
automatically only when all of these hold:

1. it is a reported fact, and every figure in it equals what the company filed with the SEC: the value in
   the filing it cites **and** the value in the latest filing for that period, in SEC's XBRL companyfacts
   (:mod:`erw.services.verify`: the same check as "Accept verified", fetched from SEC again here);
2. no source disagrees: every SEC filing that reports that figure for that period gives the same value
   (a figure a later filing restated is left for the analyst), the draft does not already hold another
   value for the same line and period, and no other proposal on the draft (a broker model, a terminal
   export, an uploaded document) proposes another value for it;
3. the extraction is clean: the agent's own confidence is not low and every figure has a number, a period
   and a cited filing.

Anything else is left, with the reason. That always includes judgment: an assumption, an analyst
judgment or AI-drafted text is never a reported fact, so the thesis, the variant view, the valuation
method, the target multiple, the rating, scenario spreads and the peer set can never pass rule 1. A stage
is never approved here.

When SEC cannot be read nothing is accepted (rule 1 cannot be shown to hold), and the reason says so.

**The log.** Each acceptance is recorded twice: in ``feedback_log`` like any decision (note starting with
``verify.VERIFIED_NOTE``, so the existing "verified against SEC XBRL" counts include it), and in
``auto_accept_log`` with the reason, so the run page can list what was accepted for the analyst and
:func:`undo` can take any of it back (the proposal is pending again and its figures leave the draft).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from erw.db.tables_auto import AutoAcceptLogRow, RunAutoRow
from erw.domain.models import ClaimType, Decision, Proposal, StageId, StageOutput, new_id, utcnow
from erw.services import verify as vf

AUTO_NOTE = f"{vf.VERIFIED_NOTE} · auto-accepted by Run all"
MIN_CONFIDENCE = 0.8
RULE = (
    "Run all accepts a suggestion for you only when it is a reported figure that equals what the company "
    "filed with the SEC (the cited filing and the latest one), no other filing, document or figure already "
    "in the draft gives a different value for it, and the extraction is clean. Assumptions, judgments and "
    "drafted text (thesis, variant view, method, multiples, rating, scenarios, peers) are never accepted "
    "for you, and no stage is ever approved for you."
)
RULE_POINTS = (
    "It is a reported fact and every figure equals SEC XBRL: the filing it cites and the latest filing.",
    "No source disagrees: no restatement, no different value already in the draft, no other suggestion "
    "with a different value for the same line and period.",
    "The extraction is clean: confidence is not low, and every figure has a number, a period and a filing.",
)
NEVER = (
    "Never accepted for you: assumptions, judgments and drafted text (thesis, variant view, valuation "
    "method, target multiple, rating, scenario spreads, peer set), anything where sources disagree, and "
    "anything SEC could not confirm. Approving a stage is always your click."
)


@dataclass(frozen=True)
class Verdict:
    proposal_id: str
    safe: bool
    reason: str  # why it is safe, or why it is left for the analyst
    figures: int = 0
    label: str = ""


def _raw(row: dict[str, Any]) -> float | None:
    v = row.get("value")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) * float(row.get("scale") or 1)


def _cell(row: dict[str, Any]) -> tuple[str, str]:
    return (str(row.get("line_item") or ""), str(row.get("period") or ""))


def _differs(a: float, b: float, tol: float) -> bool:
    return abs(a - b) > tol


def restated(row: dict[str, Any], companyfacts: dict[str, Any] | None) -> bool:
    """Whether SEC filings report more than one value for this figure's concept, unit and period (a
    restatement, a reclassification, a stock split): the sources disagree, so a person decides."""
    cited = vf.parse_source(row.get("source"))
    when = vf.parse_period(row.get("period"))
    raw = _raw(row)
    if cited is None or when is None or raw is None or companyfacts is None:
        return False
    units = vf._units(companyfacts, cited.concept) or {}
    start, end = when
    tol = vf.tolerance(float(row["value"]), float(row.get("scale") or 1))
    return any(
        r.get("end") == end
        and r.get("start") == start
        and r.get("form") in vf.FILING_FORMS
        and _differs(float(r["val"]), raw, tol)
        for r in units.get(str(row.get("unit") or ""), [])
    )


def _held(payload: dict[str, Any], path: str) -> dict[tuple[str, str], float]:
    """Line and period -> raw value of the figures the draft already holds at a proposal's target."""
    node: Any = payload
    for key in path.replace("[]", "").split("."):
        node = node.get(key) if isinstance(node, dict) else None
    out: dict[tuple[str, str], float] = {}
    for r in node if isinstance(node, list) else []:
        if isinstance(r, dict) and r.get("status", "approved") != "rejected":
            raw = _raw(r)
            if raw is not None and r.get("line_item"):
                out[_cell(r)] = raw
    return out


def _label(p: Proposal, rows: list[dict[str, Any]]) -> str:
    names = list(dict.fromkeys(str(r.get("line_label") or r.get("line_item")) for r in rows))
    shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more lines" if len(names) > 3 else "")
    n = len(rows)
    return f"{shown}: {n} figure{'s' if n != 1 else ''}"


def assess(
    current: StageOutput | None,
    checks: dict[str, vf.ProposalCheck],
    companyfacts: dict[str, Any] | None,
) -> dict[str, Verdict]:
    """A verdict for every pending proposal of ``current``: safe to accept automatically, or the reason
    it is left. Pure: ``checks`` is ``verify.check_all`` on the same proposals and companyfacts."""
    out: dict[str, Verdict] = {}
    if current is None:
        return out
    # what every other suggestion on the draft says about each line and period (rejected ones are out)
    others: dict[tuple[str, str], list[tuple[str, float]]] = {}
    for p in current.proposals:
        if p.decision == Decision.REJECTED:
            continue
        for r in vf.fact_rows(p.final_value if p.decision is not None else p.proposed_value):
            raw = _raw(r)
            if raw is not None:
                others.setdefault(_cell(r), []).append((p.proposal_id, raw))
    for p in current.proposals:
        if p.decision is not None:
            continue
        rows = vf.fact_rows(p.proposed_value)
        label = _label(p, rows) if rows else p.target_path.replace("[]", "")

        def left(reason: str, pid: str = p.proposal_id, n: int = len(rows), label: str = label) -> Verdict:
            return Verdict(pid, False, reason, n, label)

        if p.claim_type != ClaimType.REPORTED_FACT:
            kind = p.claim_type.value.replace("_", " ")
            out[p.proposal_id] = left(f"needs your judgment: it is {kind}, not a reported fact")
            continue
        if not rows:
            out[p.proposal_id] = left("not a figure that can be compared with a filing: review it yourself")
            continue
        chk = checks.get(p.proposal_id)
        if chk is None or not chk.verified:
            why = chk.summary() if chk is not None else "not checked against SEC"
            if companyfacts is None:
                why = "SEC EDGAR could not be read, so nothing could be confirmed"
            out[p.proposal_id] = left(f"not confirmed by SEC: {why}")
            continue
        if p.confidence is not None and p.confidence < MIN_CONFIDENCE:
            out[p.proposal_id] = left(f"unclear extraction: the agent's confidence is {p.confidence:.0%}")
            continue
        held = _held(current.payload, p.target_path)
        problem = ""
        for r in rows:
            raw = _raw(r)
            if raw is None:
                problem = f"damaged extraction: {_cell(r)[0]} {_cell(r)[1]} has no number"
                break
            tol = vf.tolerance(float(r["value"]), float(r.get("scale") or 1))
            name = f"{r.get('line_label') or r.get('line_item')} {r.get('period')}"
            if restated(r, companyfacts):
                problem = f"sources disagree: SEC filings report more than one value for {name}"
                break
            have = held.get(_cell(r))
            if have is not None and _differs(have, raw, tol):
                problem = f"sources disagree: the draft already holds another value for {name}"
                break
            rival = next(
                (
                    pid
                    for pid, other in others.get(_cell(r), [])
                    if pid != p.proposal_id and _differs(other, raw, tol)
                ),
                None,
            )
            if rival is not None:
                problem = f"sources disagree: another suggestion gives a different value for {name}"
                break
        if problem:
            out[p.proposal_id] = left(problem)
            continue
        n = len(rows)
        out[p.proposal_id] = Verdict(
            p.proposal_id,
            True,
            f"{n} figure{'s' if n != 1 else ''} equal SEC XBRL (cited and latest filing), no other source "
            "disagrees",
            n,
            label,
        )
    return out


# ------------------------------------------------------------------ the per-run switch
def enabled(session_factory: Any, run_id: str) -> bool:
    """The run's auto-accept switch (on until the analyst turns it off for the run)."""
    with session_factory() as s:
        row = s.get(RunAutoRow, run_id)
        return True if row is None else bool(row.auto_accept)


def set_enabled(session_factory: Any, run_id: str, on: bool) -> None:
    with session_factory.begin() as s:
        row = s.get(RunAutoRow, run_id)
        if row is None:
            s.add(RunAutoRow(run_id=run_id, auto_accept=bool(on), job={}, updated_at=utcnow()))
        else:
            row.auto_accept = bool(on)
            row.updated_at = utcnow()


# ------------------------------------------------------------------ accepting, with a log
@dataclass
class Applied:
    accepted: list[Verdict] = field(default_factory=list)
    left: list[Verdict] = field(default_factory=list)
    sec_read: bool = True  # False: SEC companyfacts could not be read, so nothing was accepted

    @property
    def figures(self) -> int:
        return sum(v.figures for v in self.accepted)


def apply(wf: Any, run_id: str, stage: StageId, companyfacts: dict[str, Any] | None = None) -> Applied:
    """Accept every pending proposal of the stage's draft that passes the rule, and log each one.
    ``companyfacts``: SEC's facts for the company when the caller has them (tests); fetched otherwise."""
    cur = wf.current(run_id, stage)
    if cur is None or cur.status.value != "draft":
        return Applied()
    pending = [p for p in cur.proposals if p.decision is None]
    rows = [r for p in pending for r in vf.fact_rows(p.proposed_value)]
    if companyfacts is None and rows:
        companyfacts = vf.companyfacts_for(vf.cik_of(rows))
    checks = vf.check_all(pending, companyfacts) if companyfacts is not None else {}
    verdicts = assess(cur, checks, companyfacts)
    safe = [v for v in verdicts.values() if v.safe]
    out = Applied(safe, [v for v in verdicts.values() if not v.safe], companyfacts is not None or not rows)
    if not safe:
        return out
    by_id = {p.proposal_id: p for p in pending}
    notes = {v.proposal_id: f"{AUTO_NOTE} ({v.reason})" for v in safe}
    wf.decide_proposals(run_id, stage, list(notes), Decision.ACCEPTED, notes=notes)
    now = utcnow()
    with wf.Session.begin() as s:
        for v in safe:
            p = by_id[v.proposal_id]
            append = p.target_path.endswith("[]")
            s.add(
                AutoAcceptLogRow(
                    log_id=new_id("auto"),
                    run_id=run_id,
                    stage=int(stage),
                    output_id=cur.output_id,
                    proposal_id=v.proposal_id,
                    target_path=p.target_path,
                    label=v.label,
                    reason=v.reason,
                    figures=v.figures,
                    had_value=not append,
                    old_value=None if append else _value_at(cur.payload, p.target_path),
                    accepted_at=now,
                    undone_at=None,
                )
            )
    return out


def _value_at(payload: dict[str, Any], path: str) -> Any:
    node: Any = payload
    for key in path.split("."):
        node = node.get(key) if isinstance(node, dict) else None
    return node


# ------------------------------------------------------------------ the log, and undo
@dataclass(frozen=True)
class Logged:
    log_id: str
    stage: int
    proposal_id: str
    label: str
    reason: str
    figures: int
    accepted_at: Any
    undone: bool
    output_id: str


def log(session_factory: Any, run_id: str, *, include_undone: bool = False) -> list[Logged]:
    """What Run all accepted for this run, oldest first (those taken back are left out by default)."""
    q = select(AutoAcceptLogRow).where(AutoAcceptLogRow.run_id == run_id)
    if not include_undone:
        q = q.where(AutoAcceptLogRow.undone_at.is_(None))
    with session_factory() as s:
        return [
            Logged(
                r.log_id,
                r.stage,
                r.proposal_id,
                r.label,
                r.reason,
                r.figures,
                r.accepted_at,
                r.undone_at is not None,
                r.output_id,
            )
            for r in s.scalars(q.order_by(AutoAcceptLogRow.accepted_at, AutoAcceptLogRow.log_id))
        ]


def undo(wf: Any, run_id: str, log_ids: list[str]) -> int:
    """Take the given automatic acceptances back: each proposal is pending again and its figures leave
    the draft. Returns how many were undone. Raises ``WorkflowError`` (that stage is left unchanged)
    when the stage is no longer a draft, or the proposal was changed since."""
    with wf.Session() as s:
        rows = list(
            s.scalars(
                select(AutoAcceptLogRow).where(
                    AutoAcceptLogRow.run_id == run_id,
                    AutoAcceptLogRow.log_id.in_(log_ids),
                    AutoAcceptLogRow.undone_at.is_(None),
                )
            )
        )
        found = [(r.log_id, r.stage, r.output_id, r.proposal_id, r.had_value, r.old_value) for r in rows]
    done = 0
    for stage in sorted({f[1] for f in found}):
        mine = [f for f in found if f[1] == stage]
        # a newer draft of the stage carries the proposals over under the same ids, so the undo works on
        # it too; ``reopen_proposals`` refuses when the stage is no longer a draft or the proposal is
        # no longer accepted there
        wf.reopen_proposals(
            run_id,
            StageId(stage),
            [f[3] for f in mine],
            previous={f[3]: f[5] for f in mine if f[4]},
            note="undo of an automatic acceptance by Run all",
        )
        with wf.Session.begin() as s:
            for f in mine:
                row = s.get(AutoAcceptLogRow, f[0])
                if row is not None:
                    row.undone_at = utcnow()
        done += len(mine)
    return done
