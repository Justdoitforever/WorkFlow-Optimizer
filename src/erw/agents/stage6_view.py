"""Stage 6 agent: a complete first draft of the report, proposed piece by piece, from approved data.

Deterministic, no AI (erw.services.report_draft writes the draft). Everything is proposed as an AI draft
for the analyst to accept, edit or reject; nothing is approved automatically.

* ``draft_sections[]``: one proposal per section of the report's template (sell-side note, CFA Research
  Challenge layout or buy-side memo) that the report does not have yet or has without real text. Each
  carries its labelled sentences (``_claims``: claim type and evidence per sentence); accepting merges the
  section and its claims into the report (``ViewStage.prepare``). Opinion sections (summary, thesis,
  variant view, debates) are marked "draft for your judgment".
* ``report_title``, ``price_target``, ``fair_value_range``, ``rating_or_conviction``, ``market_view``,
  ``variant_view``, ``thesis_breaks[]`` (and the buy-side ``kpis_to_monitor[]``, ``premortem``): only
  fields the report leaves empty. The price target is always the approved Stage 5 target.
* ``key_question_answers[]``: the approved facts for the question's stage and a drafted conclusion.
* ``catalysts[]``: dated forward events from the filings and documents ("date not found" when none is
  stated; risk factors are not catalysts).
* ``risks[]``: company-specific risks from the 10-K and the brokers, each with probability and impact (the
  risk matrix's settings), mitigation and its link to the downside case; Stage 3 flags as before.
* ``exhibits[]``: the default exhibit set, placed in the drafted sections; the risk matrix comes with the
  drafted ratings.

A source that cannot be read (SEC EDGAR, an uploaded document) is named in the agent's notes and nothing
is drafted from it.
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext, register
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.domain.stages.stage2_business import has_financials
from erw.domain.stages.stage6_templates import report_template
from erw.domain.stages.stage6_view import norm_question
from erw.exhibits import data as exdata
from erw.exhibits import report as exr
from erw.services import scorecard as sc

AGENT = "view-drafter"


def _money(v: float | None) -> str:
    return f"${v:,.2f}" if isinstance(v, (int, float)) else "n/a"


def _pct(v: float | None) -> str:
    return f"{v:+.1%}" if isinstance(v, (int, float)) else "n/a"


def refs(ctx: AgentContext) -> dict[int, str]:
    """Stage number -> ``stageN:<output id>`` per approved upstream output (parents are in stage order)."""
    stages = [s for s in StageId if s < ctx.stage]
    return {int(s): f"stage{int(s)}:{oid}" for s, oid in zip(stages, ctx.parent_output_ids, strict=False)}


def stage_evidence(r: dict[int, str], stage: int, locator: str = "") -> list[Evidence]:
    """Evidence pointing at an approved upstream output (``stageN:<id>``: the panel opens that stage)."""
    return [Evidence(source_type="stage_output", ref=r[stage], locator=locator)] if stage in r else []


def valuation_facts(inh: dict[str, Any]) -> dict[str, Any]:
    val = inh.get(StageId.VALUATION.key) or {}
    fc = inh.get(StageId.FORECAST.key) or {}
    price = sc.share_price(val)
    weighted = sc.weighted_value(val, fc)
    target = sc.price_target(val)
    return {
        "price": price,
        "weighted": weighted,
        "upside": (weighted / price - 1) if price and weighted else None,
        "target": target,
        "target_label": sc.price_target_label(val),
        "target_upside": (target / price - 1) if price and target else None,
        "cases": {c: sc.case_value(val, c) for c in ("base", "upside", "downside")},
        "rdcf_growth": sc.reverse_dcf_first_year_growth(val),
        "tv_share": sc.terminal_value_share(val),
        "weights": fc.get("case_weights") or {},
    }


def stage_summary(stage: int, inh: dict[str, Any]) -> tuple[str, ClaimType]:
    """A factual summary of the approved output of ``stage`` and the claim type it carries."""
    if stage == 5:
        v = valuation_facts(inh)
        cases = ", ".join(f"{c} {_money(x)}" for c, x in v["cases"].items() if x is not None)
        text = (
            f"Probability-weighted value {_money(v['weighted'])} per share vs a {_money(v['price'])} price "
            f"({_pct(v['upside'])}); cases: {cases or 'n/a'}."
        )
        val = inh.get(StageId.VALUATION.key) or {}
        dcf = sc.dcf_used(val)
        if v["target"] is not None:
            head = (
                f"Price target {_money(v['target'])} ({v['target_label'] or 'primary method'}) vs a "
                f"{_money(v['price'])} price ({_pct(v['target_upside'])})."
            )
            if dcf:
                text = f"{head} DCF cross-check: " + text[0].lower() + text[1:]
            else:  # the DCF was left out (a bank): the target's own cases, not DCF values
                tc = {c: sc.target_case_value(val, c) for c in ("base", "upside", "downside")}
                cases = ", ".join(f"{c} {_money(x)}" for c, x in tc.items() if x is not None)
                text = f"{head} Cases on the same method: {cases or 'n/a'}."
        if v["rdcf_growth"] is not None and dcf:
            text += f" The reverse DCF implies first-year growth of {v['rdcf_growth']:.1%}."
        return text, ClaimType.ANALYST_ASSUMPTION
    if stage == 4:
        fc = inh.get(StageId.FORECAST.key) or {}
        w = fc.get("case_weights") or {}
        n = len(fc.get("assumptions") or [])
        return (
            f"Approved forecast: {n} assumption sets; case weights "
            + ", ".join(f"{k} {v:.0%}" for k, v in w.items() if isinstance(v, (int, float)))
            + ".",
            ClaimType.ANALYST_ASSUMPTION,
        )
    if stage == 3:
        h = inh.get(StageId.HISTORY.key) or {}
        facts = [f for f in h.get("facts") or [] if isinstance(f, dict) and f.get("status") == "approved"]
        flags = [f for f in h.get("flags") or [] if isinstance(f, dict)]
        hi = [f.get("title", "") for f in flags if f.get("severity") == "high"]
        text = f"{len(facts)} approved reported facts; {len(flags)} flags"
        text += f", high: {'; '.join(t[:90] for t in hi)}." if hi else "."
        if h.get("statements_tie"):
            text += " Balance sheet ties."
        return text, ClaimType.REPORTED_FACT
    if stage == 2:
        b = inh.get(StageId.BUSINESS.key) or {}
        peers = [
            str(p.get("ticker") or p.get("name") or "")
            for p in b.get("peers") or []
            if isinstance(p, dict) and (p.get("ticker") or p.get("name"))
        ]
        kpis = [k.get("name", "") for k in b.get("kpis") or [] if isinstance(k, dict)]
        no_data = [
            str(p.get("name") or "")
            for p in b.get("peers") or []
            if isinstance(p, dict) and p.get("name") and not has_financials(p)
        ]
        few = str(b.get("peer_set_reason") or "").strip()
        peer_notes = (f" No public financial data for: {', '.join(no_data)}." if no_data else "") + (
            f" Why public peers are few: {few.rstrip('.')}." if few else ""
        )
        return (
            f"Peers: {', '.join(peers) or 'none'}.{peer_notes} KPIs to track: "
            f"{', '.join(kpis[:6]) or 'none'}. "
            f"Moat: {str(b.get('moat') or 'not stated')[:200]}",
            ClaimType.REPORTED_FACT,
        )
    return "", ClaimType.ANALYST_JUDGMENT


EXHIBIT_STAGES = {"financials": (3, 4), "valuation": (5,), "summary": (3, 5), "street": (4,), "risk": ()}


def exhibit_proposals(
    ctx: AgentContext,
    view: dict[str, Any],
    planned: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
    risk_matrix: str = "",
) -> list[Proposal]:
    """One ``exhibits[]`` proposal per exhibit of the default set that is not in the report yet, placed
    in the section the reference reports put it in. ``planned``: the report as it will be once the
    drafted sections (and risks) proposed in the same run are accepted, so exhibits land in those
    sections; without it, the report's sections, else the template's outline. ``risk_matrix``: the
    drafted ratings for the risk matrix's settings ("risk | probability | impact" lines)."""
    inh = ctx.input.inherited
    brief = inh.get(StageId.BRIEF.key) or {}
    target = dict(planned or view)
    if not target.get("sections"):
        from erw.services import report_doc as rd

        target = rd.ensure_sections(target, "", report_template(view, inh).section_titles())
    ticker = str((brief.get("company") or {}).get("ticker") or "")
    if context is None:
        context = exdata.load_context(ticker, ctx.run_id) if ticker else {}
    d = exdata.gather(inh, target, **context)
    r = refs(ctx)
    out = []
    taken = {e["id"] for e in exr.exhibits(view)}
    items = list(exr.default_set(d, target))
    have = {e["chart"] for e in exr.exhibits(view)}
    if risk_matrix and "risk_matrix" not in have and not any(i["chart"] == "risk_matrix" for i in items):
        # the matrix is not in the default set; with drafted ratings it belongs in the risk section
        sec = next(
            (
                x
                for x in target.get("sections") or []
                if isinstance(x, dict) and "risk" in str(x.get("title", "")).lower() and x.get("id")
            ),
            None,
        )
        if sec is not None:
            items.append(
                {
                    "chart": "risk_matrix",
                    "section_id": str(sec["id"]),
                    "section_title": str(sec.get("title") or ""),
                    "reason": "the drafted risks are rated for probability and impact",
                }
            )
    for item in items:
        from erw.exhibits import catalog

        c = catalog.get(item["chart"])
        if c is None:
            continue
        eid = exr.new_id(taken, seed=c.key)
        taken.add(eid)
        settings = risk_matrix if c.key == "risk_matrix" else ""
        out.append(
            Proposal(
                agent_id=AGENT,
                target_path="exhibits[]",
                proposed_value={
                    "id": eid,
                    "chart": c.key,
                    "section_id": item["section_id"],
                    "title": "",
                    "caption": "",
                    "settings": settings,
                },
                rationale=f"Exhibit “{c.name}” in “{item['section_title']}”: {item['reason']}."
                + (
                    " Ratings drafted by rule from the filings, brokers and model: check them."
                    if settings
                    else ""
                ),
                confidence=0.6,
                claim_type=ClaimType.AI_GENERATED,
                evidence=[e for n in EXHIBIT_STAGES.get(c.family, ()) for e in stage_evidence(r, n)],
            )
        )
    return out


def edgar_allowed() -> bool:
    """SEC EDGAR is read only with a contact in ERW_SEC_USER_AGENT: SEC refuses archive pages without one."""
    from erw.config import DEFAULT_SEC_USER_AGENT, settings

    ua = settings().sec_user_agent
    return bool(ua) and ua != DEFAULT_SEC_USER_AGENT and "@" in ua


def _evidence(refs_: list[str], urls: list[str], docs: list[str], r: dict[int, str]) -> list[Evidence]:
    """Proposal evidence: approved stage outputs, filing links (with text fragments), document pages."""
    out: list[Evidence] = []
    for ref in dict.fromkeys(refs_):
        if ref.startswith("stage"):
            out.append(Evidence(source_type="stage_output", ref=ref))
    for u in list(dict.fromkeys(urls))[:6]:
        out.append(Evidence(source_type="sec_filing", ref=u.split("#")[0], locator=u))
    for dref in list(dict.fromkeys(docs))[:6]:
        doc_id, _, page = dref.partition(" p.")
        out.append(Evidence(source_type="upload", doc_id=doc_id, ref=doc_id, page=page or None))
    return out


def _claim_evidence(claims: list[dict[str, Any]], r: dict[int, str]) -> list[Evidence]:
    refs_ = [x for c in claims for x in c.get("object_refs") or []]
    ev = [x for c in claims for x in c.get("evidence_ids") or []]
    return _evidence(
        refs_, [x for x in ev if x.startswith("http")], [x for x in ev if not x.startswith("http")], r
    )


def _mix(claims: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for c in claims:
        counts[str(c.get("claim_type"))] = counts.get(str(c.get("claim_type")), 0) + 1
    names = {
        "reported_fact": "reported fact",
        "consensus": "consensus",
        "guidance": "guidance",
        "analyst_assumption": "model assumption",
        "analyst_judgment": "judgment",
    }
    return ", ".join(f"{n} {names.get(k, k)}" for k, n in sorted(counts.items(), key=lambda kv: -kv[1]))


class ViewAgent:
    """Drafts the report (erw.services.report_draft) and proposes it piece by piece."""

    agent_id = AGENT
    stage = StageId.VIEW
    # how a re-run recognises an item it proposed before (erw.services.agent_runs.item_key)
    item_keys = {
        "exhibits": ("chart",),
        "draft_sections": ("title",),
        "key_question_answers": ("question",),
        "catalysts": ("event",),
    }
    generated_fields = {"exhibits": ("id",)}  # a new exhibit id each run

    def __init__(self, client: Any = None, edgar: bool | None = None) -> None:
        self.client = client  # a SecClient (tests pass a stub)
        self.edgar = edgar  # None: read EDGAR when a contact is configured (or a client is given)

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        from erw.domain.stages.stage6_templates import substantive
        from erw.services import report_doc as rd
        from erw.services import report_draft as rdft
        from erw.services.report_draft import stale

        inh = ctx.input.inherited
        brief = inh.get(StageId.BRIEF.key) or {}
        hist = inh.get(StageId.HISTORY.key) or {}
        view = ctx.current_payload or {}
        r = refs(ctx)
        template = report_template(view, inh)
        out: list[Proposal] = []
        ticker = str((brief.get("company") or {}).get("ticker") or "")
        context = exdata.load_context(ticker, ctx.run_id) if ticker else {}

        draft = None
        earlier: list[Any] = []  # what the engine wrote on the inputs the report was last written on
        moved: set[str] = set()  # report fields that are the engine's, not the analyst's
        try:
            edgar = self.edgar if self.edgar is not None else (self.client is not None or edgar_allowed())
            earlier = self._earlier(ctx, view, context) if view.get("sections") else []
            moved = {
                k
                for k in stale.FIELDS
                if view.get(k) not in (None, "", []) and any(stale.field(d, k) == view[k] for d in earlier)
            }
            # those fields are written again from the approved stages, and the sentences follow them; a
            # value of the analyst's own stays, in the field and in the sentences
            basis = {**view, **dict.fromkeys(moved)}
            src = rdft.load(
                ctx.run_id, inh, basis, refs=rdft.Refs(r), context=context, client=self.client, edgar=edgar
            )
            if not edgar:
                src.problems = [
                    p.replace(
                        "SEC EDGAR was not asked (offline)",
                        "SEC EDGAR was not asked: set ERW_SEC_USER_AGENT to your name and email so SEC "
                        "serves filings",
                    )
                    for p in src.problems
                ]
            draft = rdft.draft(src, template, basis, exhibit_marks=True)
        except Exception as exc:  # noqa: BLE001 - the drafting engine must never block the other proposals
            ctx.notes.append(f"Report draft not written: {type(exc).__name__}: {exc}")
        if draft is not None:
            for p in draft.problems:
                ctx.notes.append(f"Not drafted from {p}.")

        # ---- key questions: the approved facts plus a drafted conclusion (judgment)
        answered = {
            norm_question(a.get("question", ""))
            for a in view.get("key_question_answers") or []
            if isinstance(a, dict) and str(a.get("answer", "")).strip()
        }
        for q in brief.get("key_questions") or []:
            text = str((q or {}).get("question", "")).strip()
            if not text or norm_question(text) in answered:
                continue
            stage = int((q or {}).get("stage") or 6)
            ref = [r[stage]] if stage in r else []
            if draft is not None:
                # its own answer: the drafted sentences that bear on this question (none shared)
                ans = draft.answer(text)
                refs_ = list(dict.fromkeys(x for c in ans.claims for x in c.get("object_refs") or []))
                ev_ids = list(dict.fromkeys(x for c in ans.claims for x in c.get("evidence_ids") or []))
                out.append(
                    Proposal(
                        agent_id=AGENT,
                        target_path="key_question_answers[]",
                        proposed_value={
                            "question": text,
                            "answer": ans.text,
                            "claim_type": ans.claim_type,
                            "evidence_ids": ev_ids,
                            "object_refs": refs_ or ref,
                        },
                        rationale=(
                            f"Answer to “{text[:80]}” from {len(ans.claims)} drafted sentence"
                            f"{'s' if len(ans.claims) != 1 else ''} that bear on it ({_mix(ans.claims)}); "
                            "draft for your judgment."
                            if ans.found
                            else f"Nothing in the draft bears on “{text[:80]}”: answer it yourself."
                        ),
                        confidence=0.5 if ans.found else 0.2,
                        claim_type=ClaimType.AI_GENERATED,
                        evidence=_claim_evidence(ans.claims, r) or stage_evidence(r, stage),
                    )
                )
                continue
            summary, ctype = stage_summary(stage, inh)
            out.append(
                Proposal(
                    agent_id=AGENT,
                    target_path="key_question_answers[]",
                    proposed_value={
                        "question": text,
                        "answer": summary,
                        "claim_type": ctype.value if summary else ClaimType.ANALYST_JUDGMENT.value,
                        "evidence_ids": [],
                        "object_refs": ref,
                    },
                    rationale=f"Answer to “{text[:80]}” from the approved Stage {stage} output.",
                    confidence=0.5,
                    claim_type=ClaimType.AI_GENERATED,
                    evidence=stage_evidence(r, stage),
                )
            )

        planned = dict(view)
        if draft is not None:
            # ---- title, fields
            if not str(view.get("report_title") or "").strip() and draft.title:
                out.append(
                    Proposal(
                        agent_id=AGENT,
                        target_path="report_title",
                        proposed_value=draft.title,
                        rationale="Report title from the approved target, share price and drafted rating.",
                        confidence=0.5,
                        claim_type=ClaimType.AI_GENERATED,
                        evidence=stage_evidence(r, 5),
                    )
                )
            out += self._fields(view, draft, r, template)
            out += self._moved_fields(view, draft, r, moved)
            # ---- sections: only those the report does not have yet, or has without real text
            have = {
                rd._key(s.get("title", "")): substantive(str(s.get("body") or ""))
                for s in view.get("sections") or []
                if isinstance(s, dict)
            }
            if not view.get("sections") and substantive(str(view.get("report_doc") or "")):
                have = {"__report_doc__": "x"}  # an older report written as one document: leave it alone
            drafts = []
            in_report = {str(e.get("chart")): str(e["id"]) for e in exr.exhibits(view)}
            for sec in draft.sections:
                if have.get("__report_doc__"):
                    continue
                if have.get(rd._key(sec.title)):
                    # the section has its text: propose a redraft only of drafted sentences whose figures
                    # changed since (never the analyst's own sentences, never without showing the change)
                    current = next(
                        s
                        for s in view.get("sections") or []
                        if isinstance(s, dict) and rd._key(s.get("title", "")) == rd._key(sec.title)
                    )
                    new = rdft.link_section(sec.proposal_value(), in_report)
                    st = stale.find(
                        view,
                        current,
                        new["_claims"],
                        new["body"],
                        [
                            s.body
                            for d in earlier
                            for s in d.sections
                            if rd._key(s.title) == rd._key(sec.title)
                        ],
                    )
                    if st.review():
                        ctx.notes.append(f"“{sec.title}”: {st.review()}")
                    if st:
                        value = stale.proposal_value(current, st)
                        drafts.append(value)
                        out.append(
                            Proposal(
                                agent_id=AGENT,
                                target_path="draft_sections[]",
                                proposed_value=value,
                                rationale=stale.summary(sec.title, st)
                                + " Accepting replaces only these passages; your own edits stay.",
                                confidence=0.6,
                                claim_type=ClaimType.AI_GENERATED,
                                evidence=_claim_evidence(st.claims, r),
                            )
                        )
                    continue
                existing = next(
                    (
                        s
                        for s in view.get("sections") or []
                        if rd._key(s.get("title", "")) == rd._key(sec.title)
                    ),
                    None,
                )
                value = sec.proposal_value()
                if existing is not None:
                    value["id"] = existing.get("id")
                drafts.append(value)
                out.append(
                    Proposal(
                        agent_id=AGENT,
                        target_path="draft_sections[]",
                        proposed_value=value,
                        rationale=(
                            f"Drafted “{sec.title}”: {len(sec.claims)} labelled sentences "
                            f"({_mix(sec.claims)}). "
                        )
                        + sec.label,
                        confidence=0.4 if sec.opinion else 0.6,
                        claim_type=ClaimType.AI_GENERATED,
                        evidence=_claim_evidence(sec.claims, r),
                    )
                )
            if drafts:
                planned = rd.merge_drafts({**view, "draft_sections": drafts})
            have_risk = {str(x).lower() for x in view.get("risks") or []}
            if not have_risk:
                planned["risks"] = [x.name for x in draft.risks]

            # ---- catalysts: dated forward events (never Stage 2 risk factors)
            have_cat = {
                str(c.get("event", "")).lower() for c in view.get("catalysts") or [] if isinstance(c, dict)
            }
            for cat in draft.catalysts:
                if cat.event.lower() in have_cat:
                    continue
                out.append(
                    Proposal(
                        agent_id=AGENT,
                        target_path="catalysts[]",
                        proposed_value=cat.field_value(),
                        rationale=f"{cat.event}: {cat.when}. Source: {cat.basis}."
                        + ("" if cat.date else " No date was found; none is invented."),
                        confidence=0.6 if cat.exact else 0.4,
                        claim_type=ClaimType.AI_GENERATED,
                        evidence=_evidence(
                            [],
                            [s for s in cat.sources if s.startswith("http")],
                            [s for s in cat.sources if not s.startswith("http")],
                            r,
                        ),
                    )
                )
            # ---- risks: company-specific, rated, with mitigation and downside link
            for risk in draft.risks:
                if risk.name.lower() in have_risk:
                    continue
                out.append(
                    Proposal(
                        agent_id=AGENT,
                        target_path="risks[]",
                        proposed_value=risk.name,
                        rationale=f"{risk.description} Probability {risk.probability}/5, "
                        f"impact {risk.impact}/5 ({risk.why_rated}; drafted by rule, for your judgment)."
                        + (f" Mitigation: {risk.mitigation}" if risk.mitigation else "")
                        + (f" Downside case: {risk.downside}." if risk.downside else ""),
                        confidence=0.5,
                        claim_type=ClaimType.AI_GENERATED,
                        evidence=_evidence(
                            [r[2]] if 2 in r else [],
                            [s for s in risk.sources if s.startswith("http")],
                            [s for s in risk.sources if not s.startswith("http")]
                            + [q.doc_ref for q in risk.quotes],
                            r,
                        ),
                    )
                )
        # Stage 3 accounting flags stay risks of their own
        have_risk = {str(x).lower() for x in [*(view.get("risks") or []), *(planned.get("risks") or [])]}
        for f in hist.get("flags") or []:
            if isinstance(f, dict) and f.get("severity") in ("high", "medium"):
                title = str(f.get("title", ""))
                if title and title.lower() not in have_risk:
                    out.append(
                        Proposal(
                            agent_id=AGENT,
                            target_path="risks[]",
                            proposed_value=title,
                            rationale=(
                                "Approved Stage 3 flag (rated in the risk matrix from its severity: high "
                                "3/4, medium 2/3)."
                            ),
                            confidence=0.5,
                            claim_type=ClaimType.AI_GENERATED,
                            evidence=stage_evidence(r, 3, title[:120]),
                        )
                    )
        matrix = draft.matrix_settings if draft else ""
        flagged = [
            p.proposed_value
            for p in out
            if p.target_path == "risks[]"
            and p.rationale.startswith("Approved Stage 3 flag")
            and isinstance(p.proposed_value, str)
        ]
        if matrix and flagged:
            # Stage 3 flags in the matrix too, rated from the flag's severity (stated in the rationale)
            sev = {
                str(f.get("title", "")): f.get("severity")
                for f in hist.get("flags") or []
                if isinstance(f, dict)
            }
            matrix += "".join(
                f"\n{t} | {3 if sev.get(t) == 'high' else 2} | {4 if sev.get(t) == 'high' else 3}"
                for t in flagged
            )
        if matrix:
            # the brokers' risks the document agent proposes (same selection), rated by its rule
            from erw.agents.doc_agents_flow import BROKER_RISK_RATING, broker_risks
            from erw.services import research_docs

            try:
                named = broker_risks(research_docs.own_documents(ctx.run_id, with_text=False), view)
            except Exception:  # noqa: BLE001 - the matrix keeps the drafted ratings
                named = []
            matrix += "".join(
                f"\n{t} | {BROKER_RISK_RATING[0]} | {BROKER_RISK_RATING[1]}" for t, _, _ in named
            )
        try:
            out += exhibit_proposals(ctx, view, planned, context, matrix)
        except Exception as e:  # noqa: BLE001 - exhibits are optional; never block the text proposals
            ctx.notes.append(f"Exhibits not proposed: {type(e).__name__}: {e}")
        # drafted text cites the exhibits that show its figures: those in the report, else those proposed
        chart_ids = {str(e.get("chart")): str(e["id"]) for e in exr.exhibits(view)}
        for prop in out:
            v = prop.proposed_value
            if prop.target_path == "exhibits[]" and isinstance(v, dict):
                chart_ids.setdefault(str(v.get("chart")), str(v.get("id")))
        for prop in out:
            if prop.target_path == "draft_sections[]" and isinstance(prop.proposed_value, dict):
                prop.proposed_value = rdft.link_section(prop.proposed_value, chart_ids)
        if not inh.get(StageId.VALUATION.key):
            ctx.notes.append(
                "No approved valuation: the target, upside and valuation sections are not drafted."
            )
        return out

    def _earlier(self, ctx: AgentContext, view: dict[str, Any], context: dict[str, Any]) -> list[Any]:
        """The draft on each earlier set of approved inputs (no filing is read again for it): a report
        field or a table equal to it is the engine's own, so it may be written again. [] when the inputs
        cannot be read back: then every field and table counts as the analyst's."""
        import copy

        from erw.services import figures
        from erw.services import report_draft as rdft
        from erw.services.report_draft import stale

        out = []
        blank = {**view, **dict.fromkeys(stale.FIELDS)}
        for inh in ctx.previous():
            try:
                src = rdft.load(ctx.run_id, inh, blank, context=context, client=self.client, edgar=False)
                d = rdft.draft(src, report_template(view, inh), blank)
                out.append(d)
                # the report's linked figures have moved to today's values since: so does this copy, or an
                # engine table and field would no longer be recognised as the engine's
                then, now = figures.approved(inh), figures.approved(ctx.input.inherited)
                follow = lambda t: figures.follow_text(t, then, now) if isinstance(t, str) else t  # noqa: E731,B023
                moved = copy.copy(d)
                moved.sections = [copy.copy(s) for s in d.sections]
                for s in moved.sections:
                    s.body = follow(s.body)
                moved.title = follow(d.title)
                moved.fields = {k: follow(v) for k, v in d.fields.items()}
                out.append(moved)
            except Exception as exc:  # noqa: BLE001 - said; the comparison is then left out
                ctx.notes.append(
                    f"The report's earlier inputs could not be read back ({type(exc).__name__}: {exc}): "
                    "report fields and tables are not checked for old figures."
                )
        return out

    def _moved_fields(
        self, view: dict[str, Any], draft: Any, r: dict[int, str], moved: set[str]
    ) -> list[Proposal]:
        """Report fields still holding what the engine wrote before the approved stages changed."""
        from erw.services.report_draft import stale

        out = []
        for key, name in stale.FIELDS.items():
            value = stale.field(draft, key)
            if key not in moved or value in (None, "", []) or value == view[key]:
                continue
            out.append(
                Proposal(
                    agent_id=AGENT,
                    target_path=key,
                    proposed_value=value,
                    rationale=f"{name} no longer matches the approved stages. Was: {stale.shown(view[key])} "
                    f"Now: {stale.shown(value)} Accept it with the redrafted sections, which use it.",
                    confidence=0.6,
                    claim_type=ClaimType.AI_GENERATED,
                    evidence=stage_evidence(r, 5),
                )
            )
        return out

    def _fields(self, view: dict[str, Any], draft: Any, r: dict[int, str], template: Any) -> list[Proposal]:
        """Report fields the view leaves empty: price target and range (approved Stage 5), rating, market
        view, variant view, what would change the view (drafted: for your judgment)."""
        out = []
        why = {
            "price_target": ("The approved Stage 5 price target.", 5, False),
            "fair_value_range": ("Downside and upside case values from the approved valuation.", 5, False),
            "rating_or_conviction": (
                "Suggested by rule from the upside to the target (sell-side: Buy above +15%, Sell below "
                "-10%; "
                "buy-side: own above +15%, avoid below -5%). Draft for your judgment.",
                5,
                True,
            ),
            "market_view": ("Street figures, broker targets and what the share price implies.", 4, False),
            "variant_view": (
                "Where the model differs from consensus and the brokers, and why. Draft for your judgment.",
                4,
                True,
            ),
            "premortem": (
                "The rated risks and the largest gap to the Street. Draft for your judgment.",
                4,
                True,
            ),
        }
        for key, (text, stage, _opinion) in why.items():
            value = draft.fields.get(key)
            cur = view.get(key)
            if value in (None, "", []) or cur not in (None, "", [], 0):
                continue
            out.append(
                Proposal(
                    agent_id=AGENT,
                    target_path=key,
                    proposed_value=value,
                    rationale=text,
                    confidence=0.5,
                    claim_type=ClaimType.AI_GENERATED,
                    evidence=stage_evidence(r, stage),
                )
            )
        for key, text in (
            (
                "thesis_breaks",
                "What would prove the view wrong: the base case against the downside case. Draft for your "
                "judgment.",
            ),
            ("kpis_to_monitor", "The KPIs approved in Stage 2."),
        ):
            if view.get(key):
                continue
            for item in draft.fields.get(key) or []:
                out.append(
                    Proposal(
                        agent_id=AGENT,
                        target_path=f"{key}[]",
                        proposed_value=item,
                        rationale=text,
                        confidence=0.4,
                        claim_type=ClaimType.AI_GENERATED,
                        evidence=stage_evidence(r, 4),
                    )
                )
        return out


register(ViewAgent())
