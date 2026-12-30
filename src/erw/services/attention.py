"""Needs your attention: one ordered list, across the six stages, of what is left for the analyst.

:func:`build` reads the run as it stands (no network, no model) and lists, stage by stage in hand-off
order, what a person has to decide and why:

* the stage's state when it waits for a decision of its own: approve it (everything is done), it is in
  review, it was sent back, it is out of date;
* every suggestion still pending, most important first (the order of :mod:`erw.services.triage`:
  judgment, then numbers to check, then low impact), each with why it was not accepted for the analyst
  (the reason :mod:`erw.services.auto_accept` gave, when Run all looked at it);
* every approval-checklist item that is not met, with the issue to fix (the same checks approval runs);
* missing inputs, each with a one-line fix: what the agents said they could not read or were not given
  (their run notes), and what a terminal export would add (:mod:`erw.ingest.terminal_guide`);
* reasonableness flags, when the sanity checks are installed (:data:`FLAG_SOURCES`).

Stages after the first one that is not approved cannot start, so the list ends there with one line
saying so: the next thing to do is always in the list, never behind it.

Each item names its stage and, for a suggestion, the proposal, so the page links straight to it.
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass
from typing import Any

from erw.domain.models import Proposal, StageId
from erw.domain.stages import STAGES
from erw.services import readiness as rd
from erw.services import triage as tr
from erw.services import verify as vf
from erw.services.approvals import StageWorkflow

APPROVE, DECIDE, CHECK, REVIEW, FIX, INPUT, FLAG, STATE, WAIT = (
    "approve",
    "decide",
    "check",
    "review",
    "fix",
    "input",
    "flag",
    "state",
    "wait",
)
KIND_LABEL = {
    APPROVE: "Approve",
    DECIDE: "Your judgment",
    CHECK: "Check the number",
    REVIEW: "Review",
    FIX: "Fix",
    INPUT: "Missing input",
    FLAG: "Looks off",
    STATE: "Decide",
    WAIT: "Waiting",
}
# where the page takes the analyst: the suggestion list, the work area, the checklist, the gate
TO_SUGGESTIONS, TO_WORK, TO_CHECKLIST, TO_GATE, TO_INPUTS = "agent", "work", "checklist", "gate", "inputs"
MAX_SUGGESTIONS = 8  # per stage; the rest are counted in one line
MAX_ISSUES = 6
MAX_INPUTS = 4

# Reasonableness flags from the sanity checks, when that module is installed: (module, function). The
# function takes (workflow, run_id) and returns the open flags as dicts or objects with ``stage``, a
# name (``label``, ``what`` or ``title``), the finding (``text`` or ``why``) and optionally ``benchmark``,
# ``source``, ``where`` or ``fix`` (where to change the number), ``severity`` and ``proposal_id``.
# :func:`erw.services.sanity.attention` is that function. A module that is not there, or that fails,
# adds nothing and never breaks the list.
FLAG_SOURCES: list[tuple[str, str]] = [
    ("erw.services.sanity", "attention"),
]
# the report's statements that contradict each other: added to the flags above, never instead of them
REPORT_SOURCE = ("erw.services.report_checks", "attention")

_ACTIONABLE = re.compile(
    r"\b(add |upload|set erw_|run (?:the|this) agent again|could not|cannot be read|not found|"
    r"no (?:share price|broker report|ticker|consensus))",
    re.I,
)
_FIX = re.compile(
    r"((?:Add|Upload|Set|Run|Approve|Re-accept|Import|Press)\b[^.]*(?:\.[^ ][^.]*)*\.)",
)


@dataclass(frozen=True)
class Item:
    stage: int
    kind: str
    what: str  # what to decide or do
    why: str = ""  # why it is here
    fix: str = ""  # the one-line fix, when there is one
    proposal_id: str = ""
    to: str = ""  # TO_*: where the link goes on the stage's page
    count: int = 1  # how many things this line stands for

    @property
    def label(self) -> str:
        return KIND_LABEL.get(self.kind, self.kind)


def _field(path: str) -> str:
    text = path.replace("[]", "").replace("_", " ").replace(".", " · ")
    return text[:1].upper() + text[1:]


def _short(value: Any, n: int = 110) -> str:
    if isinstance(value, dict):
        for key in ("title", "name", "event", "question", "label", "ticker", "driver", "chart"):
            if value.get(key):
                return str(value[key])[:n]
        return ""
    if isinstance(value, list):
        if value and isinstance(value[0], dict):
            names = list(
                dict.fromkeys(
                    str(v.get("line_label") or v.get("line_item") or v.get("name") or v.get("driver") or "")
                    for v in value
                    if isinstance(v, dict)
                )
            )
            names = [x for x in names if x]
            return (", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else ""))[:n]
        return ", ".join(str(v) for v in value[:3])[:n]
    text = str(value if value is not None else "")
    return text if len(text) <= n else text[: n - 1] + "…"


def _first_sentence(text: str, n: int = 200) -> str:
    text = " ".join(str(text or "").split())
    cut = re.split(r"(?<=[a-z0-9)%]{2}[.!?])\s+(?=[A-Z])", text, maxsplit=1)[0]
    return cut if len(cut) <= n else cut[: n - 1] + "…"


_WHY = {
    "reported_fact": "A reported fact Run all could not confirm against SEC for you",
    "guidance": "Management guidance: read it against what the company said",
    "consensus": "A Street figure from a broker report or an export: SEC filings cannot confirm it",
    "analyst_assumption": "An assumption: yours to decide",
    "analyst_judgment": "A judgment: yours to decide",
    "ai_generated": "Drafted text: yours to read and decide",
}


def _why(p: Proposal, risky: bool) -> str:
    return _WHY.get(p.claim_type.value, "Yours to decide" if risky else "Review it against its source")


def describe(p: Proposal) -> str:
    """A suggestion in one line: its field and what it proposes."""
    shown = _short(p.proposed_value)
    return f"{_field(p.target_path)}: {shown}" if shown else _field(p.target_path)


def _suggestions(stage: StageId, current: Any, reasons: dict[str, str]) -> list[Item]:
    grouped = tr.triage_all(list(current.proposals), current.payload or {}, {})
    order = [t for key in ("judgment", "check", "low", "verified") for t in grouped.get(key, [])]
    out: list[Item] = []
    for t in order[:MAX_SUGGESTIONS]:
        p = t.proposal
        risky = p.claim_type in tr.RISKY
        why = reasons.get(p.proposal_id) or _why(p, risky)
        said = _first_sentence(p.rationale)
        figure = bool(vf.fact_rows(p.proposed_value))
        out.append(
            Item(
                int(stage),
                DECIDE if risky or t.group == "judgment" else CHECK if figure else REVIEW,
                describe(p),
                why + (f". The agent: {said}" if said else ""),
                proposal_id=p.proposal_id,
                to=TO_SUGGESTIONS,
            )
        )
    rest = order[MAX_SUGGESTIONS:]
    if rest:
        judgment = sum(1 for t in rest if t.proposal.claim_type in tr.RISKY)
        parts = []
        if judgment:
            parts.append(f"{judgment} for your judgment")
        if len(rest) - judgment:
            parts.append(f"{len(rest) - judgment} figures or facts to check")
        out.append(
            Item(
                int(stage),
                DECIDE if judgment else CHECK,
                f"{len(rest)} more suggestions in Stage {int(stage)}",
                ", ".join(parts),
                to=TO_SUGGESTIONS,
                count=len(rest),
            )
        )
    return out


def note_fix(note: str) -> str:
    """The instruction inside an agent's note ("Add the price under Add inputs and run the agent
    again."), or "" when the note gives none."""
    found = _FIX.findall(note)
    return found[-1].strip() if found else ""


def _inputs(
    wf: StageWorkflow, run_id: str, stage: StageId, payloads: dict[int, dict[str, Any]]
) -> list[Item]:
    """Missing inputs for the stage being worked on: what its agents said they lacked, and what a
    terminal export would add."""
    from erw.services import agent_runs

    out: list[Item] = []
    info = agent_runs.last_run(wf, run_id, stage)
    for note in (info.notes if info else [])[:40]:
        if not _ACTIONABLE.search(note):
            continue
        fix = note_fix(note)
        what = note.replace(fix, "").strip() if fix else note
        out.append(Item(int(stage), INPUT, _first_sentence(what, 260) or note[:260], fix=fix, to=TO_INPUTS))
        if len(out) >= MAX_INPUTS:
            break
    if stage in (StageId.BUSINESS, StageId.VALUATION):
        out += _terminal(wf, run_id, stage, payloads)
    return out


def _terminal(
    wf: StageWorkflow, run_id: str, stage: StageId, payloads: dict[int, dict[str, Any]]
) -> list[Item]:
    """What a terminal export would add to this stage (peers' forward multiples, consensus for the
    model's years), each with its fix. Nothing when the run has no ticker."""
    try:
        from erw.ingest import terminal_guide as tg
        from erw.services import street
        from erw.services.repository import Repository

        with wf.Session() as s:
            ticker = str(Repository(s).get_run(run_id).ticker or "").upper()
        if not ticker:
            return []
        business = payloads.get(2) or {}
        peers = [
            str(p.get("ticker")).upper()
            for p in business.get("peers") or []
            if isinstance(p, dict) and p.get("ticker")
        ]
        snap = street.load_terminal(ticker)
        if snap is None:
            if stage == StageId.VALUATION or peers:
                return [
                    Item(
                        int(stage),
                        INPUT,
                        "No terminal export is loaded: peers' forward multiples and consensus are missing",
                        "Optional. Without it the comparison uses trailing figures from filings and the "
                        "Street figures read from your uploaded reports.",
                        "Upload a terminal export for forward peer multiples and consensus (Stage "
                        f"{int(stage)}, Terminal export).",
                        to=TO_INPUTS,
                    )
                ]
            return []
        rep = tg.report(snap, stage2_peers=peers or None)
        return [
            Item(int(stage), INPUT, str(what), "From the loaded terminal export.", str(fix), to=TO_INPUTS)
            for what, fix in rep.get("missing", [])[:2]
        ]
    except Exception:  # noqa: BLE001 - an optional hint must never break the list
        return []


def _get(obj: Any, key: str, default: Any = "") -> Any:
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _flag_why(f: Any) -> str:
    """Why a flag is raised: its text, then the benchmark it was held against and where that is from."""
    why = str(_get(f, "why") or _get(f, "text") or "").strip()
    bench, source = str(_get(f, "benchmark") or "").strip(), str(_get(f, "source") or "").strip()
    if bench and bench not in why:
        why = f"{why} Benchmark: {bench}".strip()
    if source and source not in why:
        why = f"{why} ({source})".strip()
    return why


def flags(wf: StageWorkflow, run_id: str) -> list[Item]:
    """Reasonableness flags from the sanity checks, as list items (none when no source is installed)."""
    order = {"high": 0, "medium": 1, "low": 2}
    out: list[tuple[int, Item]] = []
    answered = False
    for module, name in [*FLAG_SOURCES, REPORT_SOURCE]:
        if answered and (module, name) != REPORT_SOURCE:
            continue  # the first source that answers is the one in use
        try:
            found = getattr(importlib.import_module(module), name)(wf, run_id)
        except Exception:  # noqa: BLE001 - not installed, or failed: no flags from it
            continue
        for f in found or []:
            try:
                stage = int(_get(f, "stage", 0) or 0)
                what = str(_get(f, "what") or _get(f, "title") or _get(f, "label") or "").strip()
                if stage not in range(1, 7) or not what:
                    continue
                sev = str(_get(f, "severity", "medium") or "medium").lower()
                out.append(
                    (
                        order.get(sev, 1),
                        Item(
                            stage,
                            FLAG,
                            what,
                            _flag_why(f),
                            str(_get(f, "fix") or _get(f, "where") or "").strip(),
                            proposal_id=str(_get(f, "proposal_id") or ""),
                            to=TO_SUGGESTIONS if _get(f, "proposal_id") else TO_WORK,
                        ),
                    )
                )
            except Exception:  # noqa: BLE001 - one odd flag does not hide the others
                continue
        answered = True
    return [item for _sev, item in sorted(out, key=lambda x: (x[1].stage, x[0]))]


def left_reasons(job: dict[str, Any] | None) -> dict[int, dict[str, str]]:
    """Stage -> proposal id -> why Run all left it, from the run's last job."""
    out: dict[int, dict[str, str]] = {}
    for step in (job or {}).get("steps") or []:
        if isinstance(step, dict) and step.get("left_reasons"):
            out[int(step["stage"])] = dict(step["left_reasons"])
    return out


def build(wf: StageWorkflow, run_id: str | None, job: dict[str, Any] | None = None) -> list[Item]:
    """The list, in the order the analyst should work through it. ``job``: the run's last Run all job
    (:func:`erw.services.run_all.state`), for the reasons suggestions were left."""
    if not run_id:
        return []
    reasons = left_reasons(job)
    flagged = flags(wf, run_id)
    out: list[Item] = []
    payloads: dict[int, dict[str, Any]] = {}
    for stage in StageId:
        n = int(stage)
        current = wf.current(run_id, stage)
        r = rd.readiness(wf, run_id, stage, current, look_up=False)
        if current is not None:
            payloads[n] = current.payload or {}
        mine = [f for f in flagged if f.stage == n]
        if r.state == rd.APPROVED:
            out += mine
            continue
        if r.state == rd.BLOCKED:
            later = [int(s) for s in StageId if int(s) >= n]
            span = f"Stage {n}" if len(later) == 1 else f"Stages {later[0]} to {later[-1]}"
            out.append(
                Item(
                    n,
                    WAIT,
                    f"{span} start{'s' if len(later) == 1 else ''} once "
                    f"Stage {int(r.blocked_by or n - 1)} is approved",
                    "Each stage builds on the approved output of the ones before it.",
                    "After you approve, press Run all again to carry on.",
                    to=TO_GATE,
                )
            )
            break
        if r.state == rd.NOT_STARTED:
            out.append(
                Item(
                    n,
                    STATE,
                    f"Stage {n} ({STAGES[stage].title}) has no draft yet",
                    "Nothing has been proposed or entered for it.",
                    "Press Run all, or fill in the stage's work area.",
                    to=TO_WORK,
                )
            )
            out += mine
            continue
        if r.state == rd.STALE:
            out.append(
                Item(
                    n,
                    STATE,
                    f"Stage {n} is out of date: start a new draft on the new inputs, or re-approve it "
                    "unchanged",
                    r.note or "An earlier stage changed after this one was made.",
                    "Use New draft (then Run all) to redo it, or Re-approve unchanged with a note.",
                    to=TO_GATE,
                )
            )
            out += mine
            continue
        if r.state == rd.SENT_BACK:
            out.append(
                Item(
                    n, STATE, f"Stage {n} was sent back for rework", r.note, "Start a new draft.", to=TO_GATE
                )
            )
            continue
        if r.state == rd.IN_REVIEW:
            who = wf.reviewer if not wf.solo else "you"
            out.append(
                Item(
                    n,
                    APPROVE,
                    f"Stage {n} is in review: {who} approve{'s' if not wf.solo else ''} it or send"
                    f"{'s' if not wf.solo else ''} it back",
                    "It was submitted; later stages wait for the approval.",
                    to=TO_GATE,
                )
            )
            continue
        # a draft: suggestions, the checklist, missing inputs, then the approval itself
        if current is not None and r.pending_suggestions:
            out += _suggestions(stage, current, reasons.get(n, {}))
        for item in r.items:
            if item.done or item.key == "suggestions":
                continue
            if item.key == "upstream":
                out.append(
                    Item(
                        n,
                        FIX,
                        item.label,
                        "; ".join(item.detail),
                        "Start a new draft (New draft), or press Run all: it does that first.",
                        to=TO_GATE,
                    )
                )
                continue
            for issue in item.detail[:MAX_ISSUES]:
                out.append(Item(n, FIX, issue, f"Approval checklist: {item.label}", to=TO_CHECKLIST))
            if len(item.detail) > MAX_ISSUES:
                more = len(item.detail) - MAX_ISSUES
                out.append(
                    Item(
                        n,
                        FIX,
                        f"{more} more to fix under “{item.label}”",
                        "Approval checklist",
                        to=TO_CHECKLIST,
                        count=more,
                    )
                )
        out += mine
        out += _inputs(wf, run_id, stage, payloads)
        if r.state == rd.READY:
            verb = "Approve" if wf.solo else "Submit"
            out.append(
                Item(
                    n,
                    APPROVE,
                    f"{verb} Stage {n} ({STAGES[stage].title})",
                    "Every suggestion is decided and the checklist is met. Run all never approves a stage.",
                    "Read the stage, then press Approve stage."
                    + ("" if n == 6 else " Then press Run all to carry on."),
                    to=TO_GATE,
                )
            )
    return out


def counts(items: list[Item]) -> dict[str, int]:
    """How many things of each kind the list stands for (a grouped line counts for all it groups)."""
    out: dict[str, int] = {}
    for i in items:
        if i.kind != WAIT:
            out[i.kind] = out.get(i.kind, 0) + i.count
    return out
