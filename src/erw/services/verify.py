"""Check proposed figures against SEC XBRL company facts, and bulk-accept the ones that match.

How matching works (``check_fact``). A figure is a fact row as the Stage 3 agents write it::

    {"line_item": "revenue", "period": "3M 2024-01-29..2024-04-28", "value": 26044.0, "unit": "USD",
     "scale": 1000000, "source": "10-Q 0001045810-25-000116 filed 2025-05-28; us-gaap:Revenues; https://..."}

1. The concept (``us-gaap:Revenues``), the filing (accession) and the company (CIK, from the EDGAR URL) are
   read from the row's ``source``; the period start / end and whether it is a duration or a balance-sheet
   date from ``period``.
2. In SEC's companyfacts JSON (``data.sec.gov/api/xbrl/companyfacts``, fetched again here, not taken from
   the agent) we look up that concept, that unit and exactly that period: same end date, and for a
   duration the same start date (a balance has no start). Only 10-K / 10-Q / 20-F / 40-F filings count.
3. The figure matches when ``value x scale`` equals the value the cited filing reports **and** the value
   in the most recent filing for that period (so a figure a later filing restated does not pass), within
   rounding: half a unit of the last decimal the proposal shows (``26044.0`` $m -> +-$0.5m, ``0.17`` EPS ->
   +-0.005).

A proposal is **verified** only when it is a ``reported_fact`` and every figure in it matches. Anything
else stays for the analyst, with the reason: a figure differs (both values and the difference are shown),
SEC has no value for that concept / period, the concept is a company extension (``nvda:...``) or a
segment member (companyfacts holds only undimensioned consolidated values), or the proposal is not a
figure at all (a layout, a flag, a check).

What this does not catch: a wrong *choice* of concept (the agent mapping "Revenue" to the wrong tag) is
outside a value check; the check confirms the number was carried over from the filing faithfully.

``accept_verified`` records each acceptance through ``StageWorkflow.decide_proposal`` (feedback log and
review events as for a click) with the note ``VERIFIED_NOTE``; ``review_status`` counts those apart from
the analyst's own decisions.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select

from erw.db.tables import FeedbackLogRow
from erw.domain.models import ClaimType, Decision, Proposal, StageId, StageOutput
from erw.services.bounded import Bounded
from erw.services.stale import WorkflowError

VERIFIED_NOTE = "bulk-accepted: matched SEC XBRL"
FILING_FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "40-F", "20-F/A", "40-F/A")

_SOURCE = re.compile(
    r"^\s*(?P<form>[\w/-]+)\s+(?P<accn>\d{10}-\d{2}-\d{6})(?:\s+filed\s+(?P<filed>[\d-]+))?\s*;"
    r"\s*(?P<concept>[A-Za-z][\w.-]*:[A-Za-z_][\w]*)"
)
_PERIOD = re.compile(
    r"^\s*(?:(?P<at>at)\s+(?P<date>\d{4}-\d{2}-\d{2})|(?:FY|\d+M)\s+(?P<s>[\d-]{10})\.\.(?P<e>[\d-]{10}))"
)
_CIK = re.compile(r"/edgar/data/0*(\d+)/")


# ------------------------------------------------------------------ parsing
@dataclass(frozen=True)
class Cited:
    form: str
    accession: str
    concept: str


def parse_source(source: Any) -> Cited | None:
    m = _SOURCE.match(str(source or ""))
    return Cited(m["form"], m["accn"], m["concept"]) if m else None


def parse_period(label: Any) -> tuple[str | None, str] | None:
    """(start or None for a balance date, end) from ``FY s..e`` / ``3M s..e`` / ``6M`` / ``9M`` / ``at d``."""
    m = _PERIOD.match(str(label or ""))
    if not m:
        return None
    return (None, m["date"]) if m["at"] else (m["s"], m["e"])


def is_fact_row(row: Any) -> bool:
    return isinstance(row, dict) and "period" in row and "value" in row and "line_item" in row


def fact_rows(value: Any) -> list[dict[str, Any]]:
    """The figures in a proposed value: a list of fact rows, or one fact row; [] when it is not figures."""
    if is_fact_row(value):
        return [value]
    if isinstance(value, list) and value and all(is_fact_row(r) for r in value):
        return list(value)
    return []


def cik_of(rows: list[dict[str, Any]]) -> str | None:
    """The CIK the rows' filings are under. After a change of registrant (:mod:`erw.ingest.successor`) the
    older filings are under the predecessor's: the latest filing names the company as it is now, whose
    facts include the predecessor's."""
    best: tuple[str, str] | None = None
    for r in rows:
        source = str(r.get("source") or "")
        m = _CIK.search(source)
        if m:
            filed = re.search(r"\bfiled (\d{4}-\d\d-\d\d)", source)
            found = (filed.group(1) if filed else "", m.group(1).zfill(10))
            if best is None or found[0] > best[0]:
                best = found
    return best[1] if best else None


def tolerance(value: float, scale: float) -> float:
    """Half a unit of the last decimal the proposed value shows, in raw units (``value x scale``)."""
    try:
        exp = Decimal(repr(float(value))).normalize().as_tuple().exponent
    except (InvalidOperation, ValueError):
        exp = 0
    decimals = min(max(-int(exp), 0), 6) if isinstance(exp, int) else 0
    return 0.5 * 10.0 ** (-decimals) * abs(scale) + 1e-9 * abs(value * scale)


# ------------------------------------------------------------------ checking
def num(x: float, sign: bool = False) -> str:
    """26,044 · 0.17 · -100: whole numbers with separators, small values with up to 4 significant digits."""
    plus = "+" if sign else ""
    if float(x).is_integer() or abs(x) >= 1000:
        return f"{x:{plus},.0f}"
    return f"{x:{plus},.4g}"


@dataclass
class FactCheck:
    line_item: str
    period: str
    value: float | None
    scale: float
    status: str  # match | differs | missing | unchecked
    detail: str = ""
    sec_value: float | None = None  # in the proposal's scale

    @property
    def diff(self) -> float | None:
        if self.value is None or self.sec_value is None:
            return None
        return self.value - self.sec_value

    def sentence(self) -> str:
        value, sec, diff = self.value, self.sec_value, self.diff
        if self.status == "differs" and value is not None and sec is not None and diff is not None:
            pct = f", {diff / sec:+.1%}" if sec else ""
            return (
                f"{self.line_item} {self.period}: proposed {num(value)} vs SEC {num(sec)} "
                f"({num(diff, sign=True)}{pct}){' · ' + self.detail if self.detail else ''}"
            )
        return f"{self.line_item} {self.period}: {self.detail}"


@dataclass
class ProposalCheck:
    proposal_id: str
    status: str  # verified | differs | partial | unchecked
    facts: list[FactCheck] = field(default_factory=list)
    reason: str = ""

    @property
    def verified(self) -> bool:
        return self.status == "verified"

    @property
    def matched(self) -> int:
        return sum(1 for f in self.facts if f.status == "match")

    @property
    def problems(self) -> list[FactCheck]:
        return [f for f in self.facts if f.status != "match"]

    def summary(self) -> str:
        n = len(self.facts)
        if self.status == "verified":
            return f"All {n} figure{'s' if n != 1 else ''} match SEC XBRL"
        if self.status == "unchecked" and not self.facts:
            return self.reason
        differs = sum(1 for f in self.facts if f.status == "differs")
        bits = [f"{self.matched} of {n} match SEC XBRL"]
        if differs:
            bits.append(f"{differs} differ")
        other = len(self.problems) - differs
        if other:
            bits.append(f"{other} not checkable")
        return " · ".join(bits) + (f" ({self.reason})" if self.reason else "")


def _units(companyfacts: dict[str, Any], concept: str) -> dict[str, Any] | None:
    tax, _, name = concept.partition(":")
    node = (companyfacts.get("facts") or {}).get(tax, {}).get(name)
    return None if node is None else node.get("units") or {}


def check_fact(row: dict[str, Any], companyfacts: dict[str, Any] | None) -> FactCheck:
    value = row.get("value")
    scale = float(row.get("scale") or 1)
    item = str(row.get("line_item") or "")
    period = str(row.get("period") or "")
    fc = FactCheck(
        item, period, float(value) if isinstance(value, (int, float)) else None, scale, "unchecked"
    )
    if fc.value is None:
        fc.detail = "no number to check"
        return fc
    # segment and face-statement member figures (Subscription under Revenue) are dimensional: companyfacts
    # holds only the consolidated total, so they can't be checked there. A consolidated measure filed in
    # XBRL and shown on the Segments & KPIs tab (RPO, ``co.segments.filed.*``) can.
    if (
        row.get("dims")
        or row.get("member")
        or row.get("axis")
        or (item.startswith("co.segments") and not item.startswith("co.segments.filed."))
        or (row.get("statement") == "segments" and not item.startswith("co.segments.filed."))
    ):
        fc.detail = "segment figure: SEC companyfacts holds only consolidated values"
        return fc
    cited = parse_source(row.get("source"))
    if cited is None:
        fc.detail = "no XBRL concept and filing cited"
        return fc
    when = parse_period(period)
    if when is None:
        fc.detail = f"period '{period}' not understood"
        return fc
    if companyfacts is None:
        fc.detail = "SEC companyfacts not available"
        return fc
    units = _units(companyfacts, cited.concept)
    if units is None:
        tax = cited.concept.split(":")[0]
        fc.detail = (
            f"{cited.concept} is a company extension: not in SEC companyfacts"
            if tax not in ("us-gaap", "dei", "ifrs-full", "srt")
            else f"SEC has no {cited.concept} for this company"
        )
        return fc
    unit = str(row.get("unit") or "")
    start, end = when
    rows = [
        r
        for r in units.get(unit, [])
        if r.get("end") == end and r.get("start") == start and r.get("form") in FILING_FORMS
    ]
    if not rows:
        fc.status, fc.detail = "missing", f"SEC has no {cited.concept} ({unit}) for {period}"
        return fc
    raw, tol = fc.value * scale, tolerance(fc.value, scale)
    latest = max(rows, key=lambda r: (str(r.get("filed", "")), str(r.get("accn", ""))))
    in_cited = [r for r in rows if r.get("accn") == cited.accession]
    ref = in_cited[0] if in_cited else latest
    if in_cited and not any(abs(float(r["val"]) - raw) <= tol for r in in_cited):
        fc.status, fc.sec_value = "differs", float(ref["val"]) / scale
        fc.detail = f"as filed in {cited.accession}"
        return fc
    if abs(float(latest["val"]) - raw) > tol:
        fc.status, fc.sec_value = "differs", float(latest["val"]) / scale
        fc.detail = f"latest filing {latest.get('accn')} ({latest.get('filed')}) reports this"
        return fc
    fc.status, fc.sec_value = "match", float(latest["val"]) / scale
    fc.detail = "" if in_cited else f"cited filing {cited.accession} not in companyfacts; matches latest"
    return fc


def check_proposal(p: Proposal, companyfacts: dict[str, Any] | None) -> ProposalCheck:
    rows = fact_rows(p.proposed_value)
    if not rows:
        return ProposalCheck(p.proposal_id, "unchecked", reason="Not a figure: review it yourself")
    facts = [check_fact(r, companyfacts) for r in rows]
    matched = sum(1 for f in facts if f.status == "match")
    differs = any(f.status == "differs" for f in facts)
    if matched == len(facts):
        if p.claim_type == ClaimType.REPORTED_FACT:
            return ProposalCheck(p.proposal_id, "verified", facts)
        return ProposalCheck(
            p.proposal_id, "partial", facts, f"claimed as {p.claim_type.value}, not a reported fact"
        )
    status = "differs" if differs else ("partial" if matched else "unchecked")
    reason = "" if matched or differs else (facts[0].detail if facts else "")
    return ProposalCheck(p.proposal_id, status, facts, reason)


# ------------------------------------------------------------------ companyfacts (cached)
# One company's companyfacts is tens of MB as Python objects: only the last few are kept.
_CF_MEMO: Bounded[str, tuple[float, dict[str, Any] | None]] = Bounded(3)
_CF_TTL_S = 600.0


def companyfacts_for(cik: str | None, client: Any = None) -> dict[str, Any] | None:
    """SEC companyfacts for ``cik`` (disk cache in ``data/cache/sec``, plus 10 minutes in memory); None
    when there is no CIK or SEC can't be reached."""
    if not cik:
        return None
    hit = _CF_MEMO.get(cik)
    if hit and time.monotonic() - hit[0] < _CF_TTL_S and client is None:
        return hit[1]
    try:
        from erw.ingest.sec import default_client

        data: dict[str, Any] | None = (client or default_client()).companyfacts(cik)
    except Exception:  # network, SEC errors, missing user agent: nothing is verified, all stays manual
        data = None
    _CF_MEMO[cik] = (time.monotonic(), data)
    return data


def check_all(
    proposals: list[Proposal], companyfacts: dict[str, Any] | None = None
) -> dict[str, ProposalCheck]:
    """Check every proposal; companyfacts is fetched for the CIK the figures cite unless given."""
    if companyfacts is None:
        rows = [r for p in proposals for r in fact_rows(p.proposed_value)]
        companyfacts = companyfacts_for(cik_of(rows)) if rows else None
    return {p.proposal_id: check_proposal(p, companyfacts) for p in proposals}


def verified_pending(current: StageOutput | None, checks: dict[str, ProposalCheck]) -> list[Proposal]:
    if current is None:
        return []
    return [
        p
        for p in current.proposals
        if p.decision is None and checks.get(p.proposal_id) is not None and checks[p.proposal_id].verified
    ]


def accept_verified(
    wf: Any, run_id: str, stage: StageId, proposal_ids: list[str], companyfacts: dict[str, Any] | None = None
) -> tuple[int, list[str]]:
    """Accept the given proposals that still verify now (re-checked here, not trusted from the preview).
    Returns (accepted, ids skipped because they no longer verify or were decided meanwhile)."""
    cur = wf.current(run_id, stage)
    if cur is None:
        raise WorkflowError("No draft for this stage.")
    wanted = set(proposal_ids)
    props = [p for p in cur.proposals if p.proposal_id in wanted]
    checks = check_all(props, companyfacts)
    accepted, skipped = 0, [i for i in proposal_ids if i not in {p.proposal_id for p in props}]
    notes: dict[str, str] = {}
    for p in props:
        chk = checks[p.proposal_id]
        if p.decision is not None or not chk.verified:
            skipped.append(p.proposal_id)
            continue
        n = len(chk.facts)
        figures = f"{n} figure{'s' if n != 1 else ''}"
        notes[p.proposal_id] = f"{VERIFIED_NOTE} ({figures} equal SEC companyfacts, within rounding)"
        accepted += 1
    if notes:  # one transaction; each acceptance keeps its own feedback row, note and review event
        wf.decide_proposals(run_id, stage, list(notes), Decision.ACCEPTED, notes=notes)
    return accepted, skipped


# ------------------------------------------------------------------ status at a glance
@dataclass
class ReviewStatus:
    total: int = 0
    pending: int = 0
    verified: int = 0  # bulk-accepted because every figure matched SEC XBRL
    reviewed: int = 0  # decided by the analyst one by one (accept, edit, reject, or bulk on a filter)

    @property
    def done(self) -> int:
        return self.verified + self.reviewed

    def label(self) -> str:
        return f"{self.done}/{self.total}" if self.total else ""

    def sentence(self) -> str:
        if not self.total:
            return "No proposals yet."
        return (
            f"{self.done} of {self.total} proposals done: {self.verified} verified against SEC XBRL, "
            f"{self.reviewed} reviewed by you · {self.pending} waiting"
        )


def review_status(wf: Any, current: StageOutput | None) -> ReviewStatus:
    if current is None or not current.proposals:
        return ReviewStatus()
    decided = [p.proposal_id for p in current.proposals if p.decision is not None]
    verified: set[str] = set()
    if decided:
        with wf.Session() as s:
            q = select(FeedbackLogRow.proposal_id).where(
                FeedbackLogRow.output_id == current.output_id,
                FeedbackLogRow.proposal_id.in_(decided),
                FeedbackLogRow.note.startswith(VERIFIED_NOTE),
            )
            verified = {x for x in s.execute(q).scalars() if x}
    return ReviewStatus(
        total=len(current.proposals),
        pending=len(current.proposals) - len(decided),
        verified=len(verified),
        reviewed=len(decided) - len(verified),
    )
