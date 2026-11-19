"""Site Lab service (blueprint 1.3, 3.6): improvement backlog, feedback log review, versioned
methodology notes and agent quality metrics.

Reads ``feedback_log`` (written by erw.services.approvals); never writes it. All arithmetic is
plain Python here, not in the UI and not in an LLM.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from erw.db.tables import FeedbackLogRow
from erw.db.tables_site_lab import (
    AgentEvalRow,
    SiteLabBacklogItemRow,
    SiteLabFeedbackAnnotationRow,
    SiteLabMethodologyNoteRow,
)
from erw.domain.models import ReasonCode, new_id, utcnow
from erw.domain.site_lab import (
    BACKLOG_KINDS,
    BACKLOG_PRIORITIES,
    BACKLOG_STATUSES,
    EVAL_METRICS,
    OVERRIDE_ALERT_THRESHOLD,
    OVERRIDE_DECISIONS,
    SEED_BACKLOG,
    SEED_METHODOLOGY,
)

UNKNOWN_AGENT = "(unknown agent)"
GROUP_KEYS = ("agent", "stage", "month")
BACKLOG_FIELDS = ("title", "kind", "status", "priority", "stage", "github_issue", "notes")
_REASON_CODES = frozenset(r.value for r in ReasonCode)
_STATUS_ORDER = {"in_progress": 0, "open": 1, "done": 2, "wont_do": 3}


def _check(value: Any, allowed: Iterable[Any], field: str) -> None:
    allowed = list(allowed)
    if value not in allowed:
        raise ValueError(f"{field} must be one of {allowed}, got {value!r}")


def _iso(dt: datetime | None) -> str:
    return dt.isoformat(timespec="seconds") if dt else ""


def slugify(text: str) -> str:
    return "-".join(text.strip().lower().split())


# ------------------------------------------------------------------------- metrics (pure)
@dataclass(frozen=True)
class OverrideRate:
    group: dict[str, Any]
    proposals: int
    overrides: int
    minutes_lost: float

    @property
    def rate(self) -> float:
        return self.overrides / self.proposals if self.proposals else 0.0

    @property
    def alert(self) -> bool:
        return self.rate > OVERRIDE_ALERT_THRESHOLD

    def as_row(self) -> dict[str, Any]:
        return {
            **self.group,
            "proposals": self.proposals,
            "overrides": self.overrides,
            "override_rate": round(self.rate, 3),
            "minutes_lost": round(self.minutes_lost, 1),
            "alert": "yes" if self.alert else "",
        }


def override_rates(feedback: list[dict[str, Any]], by: Iterable[str] = ("agent",)) -> list[OverrideRate]:
    """Override rate = (edited + rejected + sent_back) / all decided proposals, grouped by any of
    agent, stage and month. Minutes lost counts only overrides."""
    keys = [k for k in GROUP_KEYS if k in set(by)] or ["agent"]
    buckets: dict[tuple[Any, ...], list[float]] = defaultdict(lambda: [0, 0, 0.0])
    for row in feedback:
        values = {
            "agent": row.get("agent_id") or UNKNOWN_AGENT,
            "stage": row.get("stage"),
            "month": (row.get("decided_at") or "")[:7],
        }
        b = buckets[tuple(values[k] for k in keys)]
        b[0] += 1
        if row.get("decision") in OVERRIDE_DECISIONS:
            b[1] += 1
            b[2] += float(row.get("minutes_spent") or 0)
    return [
        OverrideRate(dict(zip(keys, group, strict=True)), int(p), int(o), m)
        for group, (p, o, m) in sorted(buckets.items(), key=lambda kv: tuple(str(x) for x in kv[0]))
    ]


def reason_breakdown(feedback: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts = Counter(
        row.get("reason_code") or "untagged" for row in feedback if row.get("decision") in OVERRIDE_DECISIONS
    )
    return [{"reason_code": code, "count": n} for code, n in counts.most_common()]


def eval_scorecard(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Latest result per (agent, metric), compared with its MVP target."""
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for r in sorted(results, key=lambda r: r["run_at"]):
        latest[(r["agent_id"], r["metric"])] = r
    out = []
    for (agent, metric), r in sorted(latest.items()):
        spec = EVAL_METRICS[metric]
        value = float(r["value"])
        meets = value >= spec["target"] if spec["direction"] == "min" else value <= spec["target"]
        out.append(
            {
                "agent_id": agent,
                "metric": spec["label"],
                "value": round(value, 4),
                "target": spec["target"],
                "meets_target": "yes" if meets else "no",
                "prompt_version": r["prompt_version"],
                "model": r["model"],
                "run_at": r["run_at"],
            }
        )
    return out


# ------------------------------------------------------------------------- service
def _text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, default=str, sort_keys=True)


class SiteLabService:
    def __init__(self, session_factory: sessionmaker[Session], analyst: str = "analyst") -> None:
        self._sf = session_factory
        self.analyst = analyst

    # ---------------------------------------------------------------- backlog
    def add_backlog_item(
        self,
        title: str,
        kind: str = "idea",
        priority: str = "P2",
        stage: int | None = None,
        github_issue: str | None = None,
        notes: str = "",
    ) -> str:
        if not title or not title.strip():
            raise ValueError("title is required")
        _check(kind, BACKLOG_KINDS, "kind")
        _check(priority, BACKLOG_PRIORITIES, "priority")
        now = utcnow()
        row = SiteLabBacklogItemRow(
            item_id=new_id("bl"),
            title=title.strip(),
            kind=kind,
            status="open",
            priority=priority,
            stage=stage,
            github_issue=github_issue or None,
            notes=notes or "",
            created_at=now,
            updated_at=now,
        )
        with self._sf.begin() as s:
            s.add(row)
        return row.item_id

    def update_backlog_item(self, item_id: str, **fields: Any) -> None:
        unknown = set(fields) - set(BACKLOG_FIELDS)
        if unknown:
            raise ValueError(f"cannot update {sorted(unknown)}")
        if "kind" in fields:
            _check(fields["kind"], BACKLOG_KINDS, "kind")
        if "status" in fields:
            _check(fields["status"], BACKLOG_STATUSES, "status")
        if "priority" in fields:
            _check(fields["priority"], BACKLOG_PRIORITIES, "priority")
        if "title" in fields and not (fields["title"] or "").strip():
            raise ValueError("title is required")
        if "notes" in fields:
            fields["notes"] = fields["notes"] or ""
        with self._sf.begin() as s:
            row = s.get(SiteLabBacklogItemRow, item_id)
            if row is None:
                raise ValueError(f"no backlog item {item_id}")
            for k, v in fields.items():
                setattr(row, k, v)
            row.updated_at = utcnow()

    def list_backlog(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._sf() as s:
            q = select(SiteLabBacklogItemRow)
            if status:
                q = q.where(SiteLabBacklogItemRow.status == status)
            rows = s.scalars(q).all()
        rows = sorted(rows, key=lambda r: (_STATUS_ORDER.get(r.status, 9), r.priority, r.created_at))
        return [
            {
                "id": r.item_id,
                **{f: getattr(r, f) for f in BACKLOG_FIELDS},
                "updated_at": _iso(r.updated_at),
            }
            for r in rows
        ]

    # --------------------------------------------------------------- feedback
    def list_feedback(self, overrides_only: bool = False, limit: int | None = None) -> list[dict[str, Any]]:
        """feedback_log rows with the analyst's annotations applied (annotation wins over blanks
        in the log; the log's own reason code wins if it has one)."""
        with self._sf() as s:
            q = (
                select(FeedbackLogRow, SiteLabFeedbackAnnotationRow)
                .outerjoin(
                    SiteLabFeedbackAnnotationRow,
                    SiteLabFeedbackAnnotationRow.feedback_id == FeedbackLogRow.feedback_id,
                )
                .order_by(FeedbackLogRow.decided_at.desc())
            )
            if overrides_only:
                q = q.where(FeedbackLogRow.decision.in_(OVERRIDE_DECISIONS))
            if limit:
                q = q.limit(limit)
            pairs = s.execute(q).all()
        out = []
        for log, ann in pairs:
            out.append(
                {
                    "id": log.feedback_id,
                    "run_id": log.run_id,
                    "output_id": log.output_id,
                    "proposal_id": log.proposal_id,
                    "stage": log.stage,
                    "agent_id": log.agent_id,
                    "decision": log.decision,
                    "reason_code": log.reason_code or (ann.reason_code if ann else None),
                    "minutes_spent": (
                        log.minutes_spent
                        if log.minutes_spent is not None
                        else (ann.minutes_spent if ann else None)
                    ),
                    "note": log.note,
                    "decided_at": _iso(log.decided_at),
                }
            )
        return out

    def annotate_feedback(
        self, feedback_id: str, reason_code: str | None = None, minutes_spent: float | None = None
    ) -> None:
        """Tag a feedback_log row after the fact. feedback_log is append-only, so tags live in
        site_lab_feedback_annotation."""
        if reason_code is not None:
            _check(reason_code, _REASON_CODES, "reason_code")
        if minutes_spent is not None and minutes_spent < 0:
            raise ValueError("minutes cannot be negative")
        with self._sf.begin() as s:
            if s.get(FeedbackLogRow, feedback_id) is None:
                raise ValueError(f"no feedback_log row {feedback_id}")
            ann = s.get(SiteLabFeedbackAnnotationRow, feedback_id)
            if ann is None:
                ann = SiteLabFeedbackAnnotationRow(feedback_id=feedback_id)
                s.add(ann)
            ann.reason_code = reason_code
            ann.minutes_spent = minutes_spent
            ann.updated_at = utcnow()

    # ------------------------------------------------------------ methodology
    def save_methodology(self, slug: str, title: str, body: str, change_note: str = "") -> int:
        """Save the next version of a note and return its number. Saving unchanged text is a no-op."""
        slug = slugify(slug)
        if not slug or not title.strip() or not body.strip():
            raise ValueError("slug, title and body are required")
        with self._sf.begin() as s:
            latest = s.scalars(
                select(SiteLabMethodologyNoteRow)
                .where(SiteLabMethodologyNoteRow.slug == slug)
                .order_by(SiteLabMethodologyNoteRow.version.desc())
                .limit(1)
            ).first()
            if latest and latest.title == title.strip() and latest.body == body:
                return latest.version
            version = (latest.version if latest else 0) + 1
            s.add(
                SiteLabMethodologyNoteRow(
                    note_id=new_id("mn"),
                    slug=slug,
                    version=version,
                    title=title.strip(),
                    body=body,
                    change_note=change_note or "",
                    created_by=self.analyst,
                    created_at=utcnow(),
                )
            )
        return version

    def list_methodology(self) -> list[dict[str, Any]]:
        """Latest version of each note, by title."""
        with self._sf() as s:
            latest = (
                select(SiteLabMethodologyNoteRow.slug, func.max(SiteLabMethodologyNoteRow.version).label("v"))
                .group_by(SiteLabMethodologyNoteRow.slug)
                .subquery()
            )
            rows = s.scalars(
                select(SiteLabMethodologyNoteRow)
                .join(
                    latest,
                    (latest.c.slug == SiteLabMethodologyNoteRow.slug)
                    & (latest.c.v == SiteLabMethodologyNoteRow.version),
                )
                .order_by(SiteLabMethodologyNoteRow.title)
            ).all()
        return [self._note(r) for r in rows]

    def methodology_history(self, slug: str) -> list[dict[str, Any]]:
        with self._sf() as s:
            rows = s.scalars(
                select(SiteLabMethodologyNoteRow)
                .where(SiteLabMethodologyNoteRow.slug == slug)
                .order_by(SiteLabMethodologyNoteRow.version.desc())
            ).all()
        return [self._note(r) for r in rows]

    @staticmethod
    def _note(r: SiteLabMethodologyNoteRow) -> dict[str, Any]:
        return {
            "slug": r.slug,
            "version": r.version,
            "title": r.title,
            "body": r.body,
            "change_note": r.change_note,
            "created_by": r.created_by,
            "created_at": _iso(r.created_at),
        }

    # ------------------------------------------------------------ evaluations
    def record_eval(
        self,
        agent_id: str,
        metric: str,
        value: float,
        prompt_version: str = "",
        model: str = "",
        sample_size: int | None = None,
        note: str = "",
        run_at: datetime | None = None,
    ) -> str:
        if not agent_id or not agent_id.strip():
            raise ValueError("agent_id is required")
        _check(metric, EVAL_METRICS, "metric")
        row = AgentEvalRow(
            eval_id=new_id("ev"),
            agent_id=agent_id.strip(),
            prompt_version=prompt_version or "",
            model=model or "",
            metric=metric,
            value=float(value),
            sample_size=sample_size,
            note=note or "",
            run_at=run_at or utcnow(),
        )
        with self._sf.begin() as s:
            s.add(row)
        return row.eval_id

    def list_evals(self) -> list[dict[str, Any]]:
        with self._sf() as s:
            rows = s.scalars(select(AgentEvalRow).order_by(AgentEvalRow.run_at.desc())).all()
        return [
            {
                "eval_id": r.eval_id,
                "agent_id": r.agent_id,
                "prompt_version": r.prompt_version,
                "model": r.model,
                "metric": r.metric,
                "value": r.value,
                "sample_size": r.sample_size,
                "run_at": _iso(r.run_at),
            }
            for r in rows
        ]

    # ------------------------------------------------------------ dashboards
    def override_table(self, by: Iterable[str] = ("agent",)) -> list[dict[str, Any]]:
        return [r.as_row() for r in override_rates(self.list_feedback(), by)]

    def reason_table(self) -> list[dict[str, Any]]:
        return reason_breakdown(self.list_feedback())

    def eval_table(self) -> list[dict[str, Any]]:
        return eval_scorecard(self.list_evals())

    # ------------------------------------------------------------ seed
    def seed_if_empty(self) -> bool:
        """Load the starter methodology notes and backlog into an empty Site Lab."""
        seeded = False
        if not self.list_methodology():
            for note in SEED_METHODOLOGY:
                self.save_methodology(note["slug"], note["title"], note["body"], "Initial version")
            seeded = True
        if not self.list_backlog():
            for item in SEED_BACKLOG:
                self.add_backlog_item(
                    item["title"], item["kind"], item["priority"], notes=item.get("notes", "")
                )
            seeded = True
        return seeded
