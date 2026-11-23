"""Stage 6 agent: answer slots, catalysts, risks and a report skeleton from approved outputs only.

Deterministic, no AI. Everything it proposes is labelled AI draft (the proposal's claim type) until you
accept it; accepting adopts the text with the claim type shown inside it (reported fact for answers built
from approved numbers, analyst judgment otherwise), so edit before accepting when it is not your view.

* ``key_question_answers[]``: one per key question in the brief that has no answer yet, pre-filled with the
  approved numbers for the stage the question is assigned to, citing that stage's approved output
  (``object_refs`` like ``stage5:out_...``).
* ``catalysts[]``: external factors from Stage 2 (events you can watch).
* ``risks[]``: open or accepted Stage 3 flags (high / medium) and negative external factors from Stage 2.
* ``report_doc``: only while the report has no text and no editor sections, a Markdown skeleton under
  "## " headings named like the Stage 6 editor's default sections (it splits them on first open), with
  every number from the approved Stage 3-5 outputs and a TODO where your judgment goes.
* ``exhibits[]``: the default exhibit set (erw.exhibits.report.default_set): one proposal per chart or
  table that applies to this company, placed in the section the reference reports put it in, each with the
  reason it applies. Charts whose data is missing or does not fit the company are not proposed.
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext, register
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.domain.stages.stage2_business import has_financials
from erw.domain.stages.stage6_templates import framing_of, template_for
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
        if v["target"] is not None:
            text = (
                f"Price target {_money(v['target'])} ({v['target_label'] or 'primary method'}) vs a "
                f"{_money(v['price'])} price ({_pct(v['target_upside'])}). DCF cross-check: "
                + text[0].lower()
            ) + text[1:]
        if v["rdcf_growth"] is not None:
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


def report_skeleton(inh: dict[str, Any], company: str) -> str:
    v = valuation_facts(inh)
    rows = "\n".join(
        f"| {c} | {v['weights'].get(c, 0):.0%} | {_money(x)} |"
        for c, x in v["cases"].items()
        if x is not None and isinstance(v["weights"].get(c, 0), (int, float))
    )
    flags = [f for f in (inh.get(StageId.HISTORY.key) or {}).get("flags") or [] if isinstance(f, dict)]
    risk_lines = "\n".join(f"- {f.get('title', '')}" for f in flags[:6]) or "- TODO: risks"
    growth = v["rdcf_growth"]
    market = f"Reverse DCF first-year growth {growth:.1%}." if growth is not None else "TODO"
    lines = [
        f"# {company}: TODO view at {_money(v['price'])}; "
        + (f"target {_money(v['target'])}" if v["target"] is not None else f"value ~{_money(v['weighted'])}"),
        "",
        "## Summary & view",
        "",
        "TODO: your rating or conviction and why. "
        + (
            f"Price target {_money(v['target'])} ({v['target_label'] or 'primary method'}) is "
            f"{_pct(v['target_upside'])} from {_money(v['price'])}; the probability-weighted DCF value is "
            f"{_money(v['weighted'])}."
            if v["target"] is not None
            else f"Probability-weighted value {_money(v['weighted'])} is {_pct(v['upside'])} from "
            f"{_money(v['price'])}."
        ),
        "",
        "## Valuation",
        "",
        "| Case | Weight | Value per share |",
        "|---|---|---|",
        rows or "| base | - | n/a |",
        "",
        f"What the market prices in: {market}",
        "",
        "## Earnings quality",
        "",
        stage_summary(3, inh)[0],
        "",
        "## Risks & thesis breaks",
        "",
        risk_lines,
        "",
        "## Pre-mortem",
        "",
        "TODO: if this call is wrong in 12 months, why?",
        "",
    ]
    return "\n".join(lines)


EXHIBIT_STAGES = {"financials": (3, 4), "valuation": (5,), "summary": (3, 5), "street": (4,), "risk": ()}


def exhibit_proposals(
    ctx: AgentContext, view: dict[str, Any], skeleton: str = "", context: dict[str, Any] | None = None
) -> list[Proposal]:
    """One ``exhibits[]`` proposal per exhibit of the default set that is not in the report yet. When the
    report has no sections yet, exhibits are placed in the sections the editor will create: those of the
    skeleton proposed in the same run, else the framing template's outline."""
    inh = ctx.input.inherited
    brief = inh.get(StageId.BRIEF.key) or {}
    target = dict(view)
    if not target.get("sections"):
        from erw.services import report_doc as rd

        base = {**target, "report_doc": target.get("report_doc") or skeleton}
        target = rd.ensure_sections(base, "", template_for(framing_of(inh)).section_titles())
    ticker = str((brief.get("company") or {}).get("ticker") or "")
    if context is None:
        context = exdata.load_context(ticker, ctx.run_id) if ticker else {}
    d = exdata.gather(inh, target, **context)
    r = refs(ctx)
    out = []
    taken = {e["id"] for e in exr.exhibits(target)}
    for item in exr.default_set(d, target):
        from erw.exhibits import catalog

        c = catalog.get(item["chart"])
        if c is None:
            continue
        eid = exr.new_id(taken)
        taken.add(eid)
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
                    "settings": "",
                },
                rationale=f"Exhibit “{c.name}” in “{item['section_title']}”: {item['reason']}.",
                confidence=0.6,
                claim_type=ClaimType.AI_GENERATED,
                evidence=[e for n in EXHIBIT_STAGES.get(c.family, ()) for e in stage_evidence(r, n)],
            )
        )
    return out


class ViewAgent:
    agent_id = AGENT
    stage = StageId.VIEW

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        inh = ctx.input.inherited
        brief = inh.get(StageId.BRIEF.key) or {}
        biz = inh.get(StageId.BUSINESS.key) or {}
        hist = inh.get(StageId.HISTORY.key) or {}
        view = ctx.current_payload or {}
        r = refs(ctx)
        company = (
            (brief.get("company") or {}).get("name")
            or (brief.get("company") or {}).get("ticker")
            or "Company"
        )
        out: list[Proposal] = []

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
            summary, ctype = stage_summary(stage, inh)
            ref = [r[stage]] if stage in r else []
            out.append(
                Proposal(
                    agent_id=AGENT,
                    target_path="key_question_answers[]",
                    proposed_value={
                        "question": text,
                        "answer": (summary + " TODO: your conclusion.").strip()
                        if summary
                        else "TODO: answer.",
                        "claim_type": ctype.value if summary else ClaimType.ANALYST_JUDGMENT.value,
                        "evidence_ids": [],
                        "object_refs": ref,
                    },
                    rationale=f"Answer slot for “{text[:80]}”, pre-filled from the approved Stage "
                    f"{stage} output.",
                    confidence=0.5,
                    claim_type=ClaimType.AI_GENERATED,
                )
            )

        have_cat = {
            str(c.get("event", "")).lower() for c in view.get("catalysts") or [] if isinstance(c, dict)
        }
        for f in biz.get("external_factors") or []:
            name = str((f or {}).get("factor", "")).strip()
            if name and name.lower() not in have_cat:
                out.append(
                    Proposal(
                        agent_id=AGENT,
                        target_path="catalysts[]",
                        proposed_value={"event": name, "date": ""},
                        rationale="External factor from Stage 2 ("
                        f"{(f or {}).get('sensitivity') or 'sensitivity not stated'}).",
                        confidence=0.4,
                        claim_type=ClaimType.AI_GENERATED,
                        evidence=stage_evidence(r, 2, f"external_factors: {name}"),
                    )
                )

        have_risk = {str(x).lower() for x in view.get("risks") or []}
        risks = [
            (str(f.get("title", "")), 3, "Approved Stage 3 flag")
            for f in hist.get("flags") or []
            if isinstance(f, dict) and f.get("severity") in ("high", "medium")
        ] + [
            (str(f.get("factor", "")), 2, "Negative Stage 2 external factor")
            for f in biz.get("external_factors") or []
            if isinstance(f, dict) and str(f.get("direction", "")).strip() == "-"
        ]
        for risk, src_stage, why in risks:
            if risk and risk.lower() not in have_risk:
                out.append(
                    Proposal(
                        agent_id=AGENT,
                        target_path="risks[]",
                        proposed_value=risk,
                        rationale=f"{why}.",
                        confidence=0.5,
                        claim_type=ClaimType.AI_GENERATED,
                        evidence=stage_evidence(r, src_stage, risk[:120]),
                    )
                )

        # only when the report is empty: once the Stage 6 editor has sections it rebuilds report_doc
        # from them; the "## " headings match its default sections so it splits this cleanly
        skeleton = ""
        if not str(view.get("report_doc") or "").strip() and not view.get("sections"):
            skeleton = report_skeleton(inh, company)
            out.append(
                Proposal(
                    agent_id=AGENT,
                    target_path="report_doc",
                    proposed_value=skeleton,
                    rationale="Report skeleton: every number from the approved Stage 3-5 outputs; TODOs mark "
                    "where your judgment goes.",
                    confidence=0.5,
                    claim_type=ClaimType.AI_GENERATED,
                    evidence=[e for n in (3, 4, 5) for e in stage_evidence(r, n)],
                )
            )
        try:
            out += exhibit_proposals(ctx, view, skeleton)
        except Exception as e:  # noqa: BLE001 - exhibits are optional; never block the text proposals
            ctx.notes.append(f"Exhibits not proposed: {type(e).__name__}: {e}")
        if not inh.get(StageId.VALUATION.key):
            ctx.notes.append("No approved valuation: answers for Stage 5 questions stay empty.")
        return out


register(ViewAgent())
