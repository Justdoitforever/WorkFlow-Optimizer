"""Uploaded-document agents for the stages at either end: Stage 1 (Brief) and Stage 6 (Report).

Stages 2 to 5 read the run's documents in :mod:`erw.agents.stage2_research` and
:mod:`erw.agents.doc_agents`; these two complete the chain, so a document added at any stage informs every
stage. Rules only, no AI service; every proposal cites the document, page and sentence, and only documents
about the run's company are read (a related company's note is never the company's evidence).

* **Stage 1** (:class:`DocBriefAgent`): ``key_questions[]`` from what the documents argue about: how the
  uploaded brokers split on the stock (to Stage 5), the debates and risks they name (to the stage where the
  answer is worked out: forecast language to Stage 4, valuation language to Stage 5, otherwise Stage 2)
  and the company's own guidance from a call (to Stage 4). Claim type ``analyst_judgment``: a question to
  research, not a finding.
* **Stage 6** (:class:`DocReportAgent`): ``market_view`` (the uploaded brokers' consensus: ratings, median
  and range of targets, against the approved share price), ``claims[]`` (each broker's latest call as a
  cited consensus claim) and ``risks[]`` (risks the brokers name, with broker and page). Claim type
  ``consensus``: the brokers' opinions, not facts.
"""

from __future__ import annotations

import re
import statistics
from typing import Any

from erw.agents.base import AgentContext, register_extra
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.services import research_docs as docs

MAX_QUESTIONS = 5
MAX_RISKS = 6
FORECAST_WORDS = re.compile(
    r"\b(growth|grow|margin|revenue|sales|guidance|guide|estimates?|eps|earnings|demand|pricing|volume|"
    r"comps?|bookings|net new|arr|units|deliveries|loan|deposit|occupancy|production)\b",
    re.I,
)
VALUE_WORDS = re.compile(
    r"\b(valuation|multiple|p/?e|ev/|price target|pt\b|discount|premium|re-?rat|de-?rat|wacc|dcf|"
    r"upside|downside|fair value)\b",
    re.I,
)


def _short(text: str, n: int = 200) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def _who(rec: dict[str, Any]) -> str:
    who = rec.get("broker") or docs.DOC_TYPE_LABEL.get(rec.get("doc_type", ""), "Document")
    return f"{who} ({rec['report_date']})" if rec.get("report_date") else str(who)


def _ev(rec: dict[str, Any], page: Any, quote: str) -> Evidence:
    where = rec.get("added_stage")
    return Evidence(
        doc_id=rec["doc_id"],
        source_type="upload",
        ref=str(rec.get("filename") or rec["doc_id"]),
        page=str(page) if page else None,
        locator=(f"p.{page}" if page else "")
        + (f" · uploaded at Stage {where}" if where else "")
        + (f" · {docs.note_label(rec)}" if docs.note_label(rec) else ""),
        quote=_short(quote, 240),
    )


def latest_views(run_id: str) -> list[dict[str, Any]]:
    """Each broker's latest call among the run's own documents (newest first)."""
    seen: set[str] = set()
    out = []
    for v in docs.broker_views(run_id):
        key = str(v.get("broker") or v.get("doc_id") or "")
        if key in seen:
            continue
        seen.add(key)
        out.append(v)
    return out


def _view_ev(v: dict[str, Any], recs: dict[str, dict[str, Any]]) -> Evidence:
    rec = recs.get(v.get("doc_id", ""), {"doc_id": v.get("doc_id", ""), "filename": v.get("doc_title", "")})
    pages = v.get("field_pages") or {}
    quotes = v.get("field_quotes") or {}
    page = pages.get("price_target") or pages.get("rating") or v.get("page")
    quote = quotes.get("price_target") or v.get("rating_quote") or v.get("quote") or ""
    return _ev(rec, page, quote)


def split_sentence(views: list[dict[str, Any]], price: float | None = None) -> str:
    """'3 uploaded broker reports: 2 Buy, 1 Hold; targets $480-$560 (median $520), +12% vs $465.'"""
    counts: dict[str, int] = {}
    for v in views:
        r = (v.get("rating_norm") or "").capitalize() or "Unrated"
        counts[r] = counts.get(r, 0) + 1
    order = ["Buy", "Hold", "Sell", "Unrated"]
    split = ", ".join(f"{counts[k]} {k}" for k in order if counts.get(k))
    pts = sorted(float(v["price_target"]) for v in views if isinstance(v.get("price_target"), (int, float)))
    n = len(views)
    out = f"{n} uploaded broker report{'s' if n != 1 else ''} (latest per broker): {split}"
    if pts:
        med = statistics.median(pts)
        rng = f"${pts[0]:,.0f}" + (f"-${pts[-1]:,.0f}" if pts[-1] != pts[0] else "")
        out += f"; target{'s' if len(pts) > 1 else ''} {rng}" + (
            f" (median ${med:,.0f})" if len(pts) > 2 else ""
        )
        if price and price > 0:
            out += f", {med / price - 1:+.0%} vs the ${price:,.2f} share price"
    return out + "."


# ------------------------------------------------------------------ Stage 1
class DocBriefAgent:
    agent_id = "doc-brief"
    stage = StageId.BRIEF

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        recs = docs.own_documents(ctx.run_id, with_text=False)
        if not recs:
            return []
        by_id = {r["doc_id"]: r for r in recs}
        payload = ctx.current_payload or {}
        have = {
            _norm(q.get("question", "")) for q in payload.get("key_questions") or [] if isinstance(q, dict)
        }
        out: list[Proposal] = []

        def add(question: str, stage: int, why: str, evidence: list[Evidence], conf: float) -> None:
            if _norm(question) in have or len(out) >= MAX_QUESTIONS:
                return
            have.add(_norm(question))
            out.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="key_questions[]",
                    proposed_value={"question": question, "stage": stage, "why": why},
                    rationale=why,
                    evidence=evidence,
                    claim_type=ClaimType.ANALYST_JUDGMENT,
                    confidence=conf,
                )
            )

        views = latest_views(ctx.run_id)
        if views:
            add(
                "Where does our valuation differ from the Street's, and why? " + split_sentence(views),
                5,
                "The uploaded brokers' ratings and targets are the market view a variant view is measured "
                "against.",
                [_view_ev(v, by_id) for v in views[:6]],
                0.7,
            )
        for rec in recs:
            if rec.get("doc_type") not in ("earnings_call", "conference_transcript", "company_presentation"):
                continue
            g = next((s for s in rec.get("statements") or [] if s.get("kind") == "guidance"), None)
            if g:
                add(
                    f"Can the company deliver its {g.get('period', '')} guidance for "
                    f"{str(g.get('label') or g.get('metric') or 'its outlook').lower()}?".replace("  ", " "),
                    4,
                    "Management's own guidance from an uploaded call; the forecast should say whether it is "
                    "beatable, in line or at risk.",
                    [_ev(rec, g.get("page"), g.get("quote", ""))],
                    0.6,
                )
                break
        # the analyst's own report or notes are not a third party's view to test (doc_type "own_report")
        points = [
            (rec, p)
            for rec in recs
            if rec.get("doc_type") != "own_report"
            for p in rec.get("points") or []
            if p.get("text")
        ]
        for kind in ("debate", "risk"):
            for rec, p in [(r, p) for r, p in points if p.get("kind") == kind][:2]:
                text = _short(p["text"], 180)
                stage = 5 if VALUE_WORDS.search(text) else 4 if FORECAST_WORDS.search(text) else 2
                q = (
                    f'Do we agree with {_who(rec)}: "{text}"?'
                    if kind == "debate"
                    else f'How likely and how costly is the risk {_who(rec)} names: "{text}"?'
                )
                why = (
                    f"A {'debate' if kind == 'debate' else 'risk'} raised in an uploaded "
                    f"{docs.note_label(rec) or 'document'}; answering it is part of the thesis."
                )
                add(q, stage, why, [_ev(rec, p.get("page"), p["text"])], 0.55)
        return out


# ------------------------------------------------------------------ Stage 6
def _share_price(ctx: AgentContext) -> float | None:
    """The approved Stage 5 share price. Stage 5 stores it as ``{"value", "date", "source"}``; a bare
    number (older drafts) is read too."""
    from erw.services.scorecard import share_price

    val = ctx.input.effective().get(StageId.VALUATION.key) or {}
    return share_price({"share_price": (val.get("inputs") or {}).get("share_price")}) or share_price(val)


BROKER_RISK_RATING = (3, 3)  # probability, impact for a risk only a broker names (no filing or model check)
# not a risk to the view: the brokers' upside list, a survey or disclosure line
_NOT_A_RISK = re.compile(r"^\W*upside risks?\b|\bupside risks? (?:include|are)\b", re.I)


def broker_risks(
    recs: list[dict[str, Any]], payload: dict[str, Any]
) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """The risks the uploaded brokers name, as Stage 6 ``risks[]`` texts with their record and point: not
    already in the view, not the analyst's own memo, never an upside list, survey question or disclosure
    text. Shared with the Stage 6 agent, which rates the same items in the risk matrix."""
    from erw.services.report_draft import text as tx

    have = {_norm(r) for r in payload.get("risks") or [] if isinstance(r, str)}
    out: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for rec in recs:
        if rec.get("doc_type") == "own_report":  # your own memo is not a broker's risk
            continue
        for pt in rec.get("points") or []:
            if pt.get("kind") != "risk" or len(out) >= MAX_RISKS:
                continue
            raw = str(pt.get("text") or "")
            if not raw.strip() or _NOT_A_RISK.search(raw) or tx.boilerplate(raw):
                continue
            text = f"{_short(raw, 220)} ({_who(rec)}, p.{pt.get('page')})"
            if _norm(text) in have or _norm(_short(raw, 220)) in have:
                continue
            have.add(_norm(text))
            out.append((text, rec, pt))
    return out


class DocReportAgent:
    agent_id = "doc-report"
    stage = StageId.VIEW
    item_keys = {"claims": ("text",)}  # see erw.services.agent_runs.item_key
    generated_fields = {"claims": ("evidence_ids",)}  # a new evidence id each run

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        recs = docs.own_documents(ctx.run_id, with_text=False)
        if not recs:
            return []
        by_id = {r["doc_id"]: r for r in recs}
        payload = ctx.current_payload or {}
        out: list[Proposal] = []
        views = latest_views(ctx.run_id)
        price = _share_price(ctx)
        if views and not str(payload.get("market_view") or "").strip():
            out.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="market_view",
                    proposed_value=split_sentence(views, price),
                    rationale="The market view from the uploaded broker reports (each broker's latest call)."
                    + ("" if price else " No approved share price yet, so no upside is shown."),
                    evidence=[_view_ev(v, by_id) for v in views[:8]],
                    claim_type=ClaimType.CONSENSUS,
                    confidence=0.75,
                )
            )
        have_claims = {_norm(c.get("text", "")) for c in payload.get("claims") or [] if isinstance(c, dict)}
        for v in views:
            bits = [
                f"{v.get('broker') or 'A broker'} ({v.get('report_date') or 'undated'}) rates the stock "
                f"{v.get('rating') or 'without a stated rating'}"
            ]
            if isinstance(v.get("price_target"), (int, float)):
                bits.append(f"with a ${v['price_target']:,.0f} price target")
            if v.get("valuation_method"):
                m = str(v["valuation_method"])
                if v.get("multiple"):
                    m += f" at {v['multiple']:g}x" + (
                        f" {v['multiple_basis']}" if v.get("multiple_basis") else ""
                    )
                bits.append(f"based on {m}")
            text = " ".join(bits) + "."
            if _norm(text) in have_claims:
                continue
            ev = _view_ev(v, by_id)
            out.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="claims[]",
                    proposed_value={
                        "text": text,
                        "claim_type": ClaimType.CONSENSUS.value,
                        "evidence_ids": [ev.evidence_id],
                        "object_refs": [],
                        "section_id": "",
                    },
                    rationale="A broker's call, cited to its page: consensus, not a fact.",
                    evidence=[ev],
                    claim_type=ClaimType.CONSENSUS,
                    confidence=0.8,
                )
            )
        for text, rec, pt in broker_risks(recs, payload):
            out.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="risks[]",
                    proposed_value=text,
                    rationale="A risk named in an uploaded report; keep it if it belongs in your view. "
                    f"Rated in the risk matrix by rule: {BROKER_RISK_RATING[0]}/5 probability (a broker "
                    "raises it), "
                    f"impact {BROKER_RISK_RATING[1]}/5.",
                    evidence=[_ev(rec, pt.get("page"), pt["text"])],
                    claim_type=ClaimType.ANALYST_JUDGMENT,
                    confidence=0.55,
                )
            )
        return out


register_extra(DocBriefAgent())
register_extra(DocReportAgent())
