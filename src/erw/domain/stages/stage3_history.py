"""Stage 3: Analyze historical results. Blueprint 1.1, 2.4, 6.4, 6.5."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from erw.domain.models import StageId
from erw.domain.stages.base import RuleCheck, StageSpec


class FactRef(BaseModel):
    """A fact used by this stage. Full fact rows arrive with Issue #2 / #5."""

    line_item: str
    period: str
    value: float | None = None
    unit: str = "USD"
    scale: int = 1
    source: str = ""  # evidence id or filing locator
    status: Literal["proposed", "approved", "rejected"] = "proposed"
    # the value it replaced (from the filing or an earlier import) and why; required together
    reported_value: float | None = None
    adjustment: dict[str, Any] | None = None
    # a company line (not one of the standard rows) describes itself: erw.engine.statements.Layout
    line_label: str | None = None
    statement: Literal["income", "balance", "cash_flow", "segments"] | None = None
    parent: str | None = None
    kind: Literal["flow", "stock"] | None = None
    style: str | None = None


class Line(BaseModel):
    """The analyst's change to a statement line: rename, move, hide or add (erw.engine.statements.Layout)."""

    line_id: str
    label: str | None = None
    statement: Literal["income", "balance", "cash_flow", "segments"] | None = None
    parent: str | None = None
    hidden: bool = False
    style: str | None = None
    kind: Literal["flow", "stock"] | None = None
    status: Literal["proposed", "approved", "rejected"] = "approved"
    note: str = ""
    # the company's own statement layout (from its filing): position, indent, XBRL concept, display sign
    order: float | None = None
    depth: int = 0
    concept: str = ""
    sign: int = 1


class Flag(BaseModel):
    title: str
    severity: Literal["low", "medium", "high"] = "medium"
    status: Literal["open", "resolved", "accepted"] = "open"
    source: str = ""


class HistoryView(BaseModel):
    facts: list[FactRef] = Field(default_factory=list)
    lines: list[Line] = Field(default_factory=list)  # analyst line changes on top of the template
    adjustments: list[dict[str, Any]] = Field(default_factory=list)
    derived: list[dict[str, Any]] = Field(default_factory=list)  # derived Q4, calendarized
    ratios: dict[str, Any] = Field(default_factory=dict)
    flags: list[Flag] = Field(default_factory=list)
    trend_notes: list[str] = Field(default_factory=list)
    statements_tie: bool = False  # assets = liabilities + equity, cash roll-forward
    # FinBERT tone of the quarter's earnings call (erw.nlp.finbert summary), optionally with the change
    # vs a previous call; added through accepted proposals in earnings-update runs; AI-generated
    earnings_call_sentiment: list[dict[str, Any]] = Field(default_factory=list)
    # stock splits, reverse splits and stock dividends confirmed by the filings (erw.ingest.share_splits):
    # {"splits": [...], "unclear": [...], "restated": n, "undated": [...]}. Every share and per-share fact
    # filed before a split is restated to today's basis when the stage is saved (HistoryStage.prepare).
    share_basis: dict[str, Any] = Field(default_factory=dict)
    # a retailer's operating figures read from its annual reports and year-end releases
    # (erw.services.store_history): {"rows": [{key, scope, end, value, unit, quote, source}], "fy_ends",
    # "documents", "left_out", "problems", "leases", "sic"}. Stage 4's retail template reads it.
    store_data: dict[str, Any] = Field(default_factory=dict)


class HistoryStage(StageSpec):
    id = StageId.HISTORY
    title = "3. Historical results"
    summary = "Reconciled history with filing links and flags. No data enters the model until approved."
    fields_in = "Stage 2 output, filings"
    approval_rule = "No open High flags; every fact entering the model is approved; statements tie."
    payload_model = HistoryView
    checks = (
        RuleCheck("No High flag is still open", ("high flag",)),
        RuleCheck("Every fact is approved or rejected", ("not yet approved",)),
        RuleCheck("Every adjusted value has a reason", ("adjusted value",)),
        RuleCheck("The statements tie", ("statements do not tie",)),
    )

    def prepare(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Share counts and per-share figures on one basis: those filed before a confirmed split are
        restated (the filed value stays on the fact). Without a split on the payload nothing changes."""
        from erw.ingest import share_splits as ss

        basis = payload.get("share_basis")
        facts = payload.get("facts") or []
        splits = ss.splits_of(basis)
        if not splits and not any((f.get("adjustment") or {}).get("kind") == ss.KIND for f in facts):
            return payload
        rows, info = ss.restate_rows(list(facts), splits)
        out = {**payload, "facts": rows}
        if isinstance(basis, dict) and splits:
            out["share_basis"] = {
                **basis,
                "restated": info["restated"],
                "undated": info["undated"][:40],
                "analyst_adjusted": info["analyst"],
            }
        return out

    def rule_issues(self, model: HistoryView) -> list[str]:
        issues = [
            f"High flag still open: {f.title}"
            for f in model.flags
            if f.severity == "high" and f.status == "open"
        ]
        pending = [f for f in model.facts if f.status == "proposed"]
        if pending:
            issues.append(f"{len(pending)} fact(s) not yet approved or rejected")
        unexplained = [
            f"{f.line_item} {f.period}"
            for f in model.facts
            if f.status == "approved"
            and f.reported_value is not None
            and not (f.adjustment or {}).get("reason")
        ]
        if unexplained:
            issues.append(
                f"{len(unexplained)} adjusted value(s) without a reason: {', '.join(unexplained[:3])}"
            )
        if model.facts and not model.statements_tie:
            issues.append(
                "statements do not tie, or no balance sheet date could be checked (assets = liabilities + "
                "equity): see the statements_tie suggestion and the agent's notes"
            )
        return issues
