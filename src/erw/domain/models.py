"""Shared stage hand-off contract (blueprint 2.4, 6.2, 6.3, 6.6).

Every stage output has the same envelope: run_id, stage, version, status, approved_by,
approved_at, parent_output_ids (the exact upstream versions it used) and evidence_ids.
Each stage adds its own ``payload`` schema in ``erw.domain.stages``.

Status lifecycle of one stage output version::

    draft --submit--> in_review --approve--> approved
      ^                   |
      +---- sent_back <---+            (send back with a note; a new draft follows)

    any live version  --(an upstream approved output it used is superseded)--> stale
    any version       --(a newer version of the same stage replaces it)------> superseded

``sent_back`` is an addition to the blueprint's status list so the gate's third action is
recorded explicitly.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import IntEnum, StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


class StageId(IntEnum):
    """Hand-off order. Stage N inherits the approved outputs of stages 1..N-1."""

    BRIEF = 1
    BUSINESS = 2
    HISTORY = 3
    FORECAST = 4
    VALUATION = 5
    VIEW = 6

    @property
    def key(self) -> str:
        """Key in ``StageInput.inherited``: brief, business, history, forecast, valuation, view."""
        return self.name.lower()

    @property
    def upstream(self) -> list[StageId]:
        return [s for s in StageId if s < self]

    @property
    def downstream(self) -> list[StageId]:
        return [s for s in StageId if s > self]


class Status(StrEnum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    SENT_BACK = "sent_back"
    APPROVED = "approved"
    STALE = "stale"
    SUPERSEDED = "superseded"


LIVE_STATUSES = frozenset({Status.DRAFT, Status.IN_REVIEW, Status.SENT_BACK, Status.APPROVED, Status.STALE})


class ClaimType(StrEnum):
    """Blueprint 6.2. Reports must keep these apart."""

    REPORTED_FACT = "reported_fact"
    GUIDANCE = "guidance"
    CONSENSUS = "consensus"
    ANALYST_ASSUMPTION = "analyst_assumption"
    ANALYST_JUDGMENT = "analyst_judgment"
    AI_GENERATED = "ai_generated"


class Decision(StrEnum):
    ACCEPTED = "accepted"
    EDITED = "edited"
    REJECTED = "rejected"


class ReasonCode(StrEnum):
    """Feedback-log reason codes (blueprint 1.3)."""

    WRONG_NUMBER = "wrong_number"
    MISSING_SOURCE = "missing_source"
    BAD_JUDGMENT = "bad_judgment"
    OFF_SCOPE = "off_scope"
    OTHER = "other"


class RunType(StrEnum):
    NEW_IDEA = "new_idea"
    EARNINGS_UPDATE = "earnings_update"
    PORTFOLIO_DECISION = "portfolio_decision"
    EVENT = "event"


class Framing(StrEnum):
    BUY_SIDE = "buy_side"
    SELL_SIDE = "sell_side"


class Evidence(BaseModel):
    """A pointer to the exact spot in a source (blueprint 6.6 ``evidence``).

    ``doc_id`` will reference ``source_document`` once Issue #4 adds the file store.
    """

    evidence_id: str = Field(default_factory=lambda: new_id("ev"))
    doc_id: str | None = None
    source_type: str = "document"  # 10-K | 10-Q | 8-K | upload | url | transcript | user_note | ...
    ref: str = ""  # accession number, URL, upload name
    page: str | None = None
    locator: str = ""  # xbrl_tag+context | table/cell | char_range
    quote: str = ""


class Proposal(BaseModel):
    """An agent's suggestion for one field of a stage payload (blueprint 6.6 ``proposal``).

    ``target_path`` is a dotted path into the payload, e.g. ``"peers"`` or ``"wacc_build.beta"``.
    Nothing enters the payload until the analyst accepts or edits it.
    """

    proposal_id: str = Field(default_factory=lambda: new_id("prop"))
    agent_id: str = "manual"
    target_path: str
    proposed_value: Any = None
    rationale: str = ""
    evidence: list[Evidence] = Field(default_factory=list)
    confidence: float | None = None
    claim_type: ClaimType = ClaimType.AI_GENERATED
    decision: Decision | None = None
    final_value: Any = None  # what went into the payload (proposed or edited value)
    reason_code: ReasonCode | None = None
    decided_at: datetime | None = None


class UserInput(BaseModel):
    """Extra input the analyst adds at any stage: chat, document, URL or manual data."""

    input_id: str = Field(default_factory=lambda: new_id("uin"))
    kind: str  # chat | document | url | manual
    content: Any
    created_at: datetime = Field(default_factory=utcnow)


class StageInput(BaseModel):
    """What a stage works from.

    ``inherited`` holds a copy of each upstream stage's approved payload keyed by stage key
    (Stage 4 sees brief, business, history). ``overrides`` are stage-local edits keyed the
    same way; they never change the upstream record. To change an upstream record, edit it
    at its own stage: that supersedes it and marks this stage STALE.
    """

    inherited: dict[str, Any] = Field(default_factory=dict)
    overrides: dict[str, Any] = Field(default_factory=dict)
    user_inputs: list[UserInput] = Field(default_factory=list)

    def effective(self) -> dict[str, Any]:
        merged = dict(self.inherited)
        merged.update(self.overrides)
        return merged


class StageOutput(BaseModel):
    """One version of one stage's output: the common envelope plus the stage payload."""

    output_id: str = Field(default_factory=lambda: new_id("out"))
    run_id: str
    stage: StageId
    version: int
    status: Status = Status.DRAFT
    payload: dict[str, Any] = Field(default_factory=dict)
    input: StageInput = Field(default_factory=StageInput)
    parent_output_ids: list[str] = Field(default_factory=list)  # approved upstream versions used
    evidence_ids: list[str] = Field(default_factory=list)
    proposals: list[Proposal] = Field(default_factory=list)
    author: str = "analyst"  # analyst | agent id
    note: str = ""  # change note / send-back note / stale reason
    approved_by: str | None = None
    approved_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class ResearchRun(BaseModel):
    """One pass through Stages 1-6 for one company and question (blueprint 6.6 ``research_run``)."""

    run_id: str = Field(default_factory=lambda: new_id("run"))
    title: str
    ticker: str = ""
    company_id: str | None = None
    run_type: RunType = RunType.NEW_IDEA
    framing: Framing = Framing.BUY_SIDE
    as_of_date: str | None = None
    deadline: str | None = None
    created_by: str = "analyst"
    created_at: datetime = Field(default_factory=utcnow)


class ReviewEvent(BaseModel):
    """Published on every analyst decision. Site Lab and metrics can subscribe."""

    run_id: str
    stage: StageId
    output_id: str
    action: str  # accepted | edited | rejected | approved | edited_after_approval | sent_back | reapproved
    proposal_id: str | None = None
    agent_id: str | None = None
    ai_value: Any = None
    analyst_value: Any = None
    reason_code: ReasonCode | None = None
    note: str = ""
    at: datetime = Field(default_factory=utcnow)
