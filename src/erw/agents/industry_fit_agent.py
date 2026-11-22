"""Stage 2: which industry modules fit the company, segment by segment (:mod:`erw.services.industry_fit`).

Runs after Stage 2's main agent and proposes one item, ``industry_fit``: a row per segment (the module
its name, description and measures point to, its share of segment revenue, and why), the fit check
(how many of each module's usual measures the company reports, measures no module covers) and the flags
("this pack may not fit", "the SIC code disagrees with the segments"). When the largest segment's module
is not the pack in use, it also proposes that pack for ``industry_pack_id``, with the reason. For a
company whose segments are different businesses it proposes starter peers for each other segment's
module too (the main agent only knows the one pack in use), each tagged with its segment.

Nothing changes until the analyst accepts. To set a segment's module by hand, edit its row in the stage
output and set ``chosen_by`` to ``analyst``: the agent keeps such rows as they are.
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext, register_extra
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.ingest import industry_library as lib
from erw.services import industry_fit as fit


def _same(a: dict[str, Any] | None, b: dict[str, Any]) -> bool:
    """Whether an accepted fit says the same as a new one: same modules per segment, same flags, and
    the same answer to "are the company's measures known yet" and "are revenue shares known"."""
    if not a:
        return False

    def key(d: dict[str, Any]) -> tuple[Any, ...]:
        rows = sorted(
            (str(m.get("segment") or ""), str(m.get("module_id") or "")) for m in d.get("modules") or []
        )
        return (
            tuple(rows),
            tuple(sorted(f.get("kind", "") for f in d.get("flags") or [])),
            bool(d.get("measures_known")),
            str(d.get("segments_from") or ""),
        )

    return key(a) == key(b)


def describe(result: fit.Fit) -> str:
    """The fit in a few sentences (the proposal's rationale)."""
    parts = []
    for m in result.modules:
        who = m.segment or "The company as a whole"
        share = f" ({m.revenue_share:.0%} of segment revenue)" if m.revenue_share is not None else ""
        what = m.module or "no module"
        parts.append(f"{who}{share}: {what}, because {'; '.join(m.why) or 'nothing else is known'}.")
    for mid, cov in result.coverage.items():
        if cov.get("known") and result.measures_known:
            parts.append(
                f"The company reports {cov['reported']} of the {cov['known']} usual "
                f"{lib.labels().get(mid, mid)} measures."
            )
    parts += [f["text"] for f in result.flags]
    return " ".join(parts)


class IndustryFitAgent:
    agent_id = "industry-fit"
    stage = StageId.BUSINESS

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        from erw.services import company_measures as cm

        payload = dict(ctx.current_payload or {})
        brief = ctx.input.effective().get("brief") or {}
        text, sic, filing = _business_text(brief, payload)
        parts = cm._parts(ctx.run_id)  # the run's other stages (Stage 3 segments, when it has run)
        parts = {**parts, "business": payload, "brief": brief}
        measures = cm.for_run(ctx.run_id, facts=(parts.get("history") or {}).get("facts") or None)
        result = fit.for_parts(parts, measures, text, sic)
        value = result.to_dict()
        if not result.modules or _same(payload.get("industry_fit"), value):
            return []
        only_sic = all("SIC code" in w for m in result.modules if m.module_id for w in m.why)
        if result.segments_from == "none" and (not result.module_ids() or only_sic):
            # no segments yet and nothing beyond the SIC code: the main agent already proposes the
            # pack from that code, so there is nothing to add until Stage 3 or the 10-K is read
            return []
        if result.segments_from == "none":
            ctx.notes.append(
                "Industry fit: no segments found yet (they come from the filings in Stage 3, or the 10-K's "
                "wording), so the company is matched as a whole. Run this agent again after Stage 3."
            )
        evidence = (
            [
                Evidence(
                    source_type="sec_submissions",
                    ref=str(brief.get("company", {}).get("cik") or ""),
                    locator=f"SIC {result.sic}",
                )
            ]
            if result.sic
            else []
        )
        if filing:
            evidence.append(
                Evidence(source_type="10-K", ref=filing, locator="Item 1. Business; segment data")
            )
        props = [
            Proposal(
                agent_id=self.agent_id,
                target_path="industry_fit",
                proposed_value=value,
                rationale=describe(result),
                evidence=evidence,
                claim_type=ClaimType.ANALYST_ASSUMPTION,
                confidence=0.75 if result.segments_from == "filing" else 0.55,
            )
        ]
        current = str(payload.get("industry_pack_id") or "")
        primary = lib.module_by_id(result.primary) if result.primary else None
        if primary is not None and primary.pack is not None and current and current != primary.id:
            top = max(
                (m for m in result.modules if m.module_id == primary.id), key=lambda m: m.revenue_share or 0
            )
            share = f" ({top.revenue_share:.0%} of segment revenue)" if top.revenue_share is not None else ""
            props.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="industry_pack_id",
                    proposed_value=primary.id,
                    rationale=(
                        f"The largest segment, {top.segment or 'the company'}{share}, is {primary.label}: "
                        f"{'; '.join(top.why)}. The pack in use is "
                        f"{lib.labels().get(current, current)}. Other segments keep their own modules."
                    ),
                    evidence=evidence,
                    claim_type=ClaimType.ANALYST_ASSUMPTION,
                    confidence=0.6,
                )
            )
        return props + segment_peers(result, payload, brief)


def segment_peers(
    result: fit.Fit, payload: dict[str, Any], brief: dict[str, Any], per_module: int = 3
) -> list[Proposal]:
    """Starter peers for the segments whose module is not the pack in use: a company with a bank
    segment and a retail segment needs peers of both kinds. Each says which segment it is for."""
    from erw.agents.stage2_packs import pack_by_id
    from erw.agents.stage2_research import evidence, pack_source
    from erw.domain.stages.stage2_business import Peer

    in_use = str(payload.get("industry_pack_id") or result.primary or "")
    have = {str(p.get("ticker") or "").upper() for p in payload.get("peers") or []}
    have.add(str((brief.get("company") or {}).get("ticker") or "").upper())
    out: list[Proposal] = []
    seen: set[str] = set()
    for m in sorted(result.modules, key=lambda x: -(x.revenue_share or 0)):
        mod = lib.module_by_id(m.module_id) if m.module_id else None
        if mod is None or mod.pack is None or mod.id == in_use or mod.id in seen:
            continue
        seen.add(mod.id)
        pack = pack_by_id(mod.id)
        share = f", {m.revenue_share:.0%} of segment revenue" if m.revenue_share is not None else ""
        added = 0
        for ticker in pack.sample_peers:
            if ticker.upper() in have or added >= per_module:
                continue
            have.add(ticker.upper())
            added += 1
            peer = Peer(
                ticker=ticker,
                origin="suggested",
                reason=f"Typical {mod.label} peer, for the {m.segment or 'company'} segment{share}.",
                sources=[pack_source(pack, f"Starter peer list ({m.segment or 'company'})")],
                tier="pack",  # generic: ranked after peers management or analysts name (stage2_peers)
                named_by=[f"Industry pack: {pack.name}"],
            )
            out.append(
                Proposal(
                    agent_id=IndustryFitAgent.agent_id,
                    target_path="peers[]",
                    proposed_value=peer.model_dump(mode="json"),
                    rationale=peer.reason + " The pack in use covers a different segment.",
                    evidence=[evidence(s) for s in peer.sources],
                    claim_type=ClaimType.ANALYST_ASSUMPTION,
                    confidence=0.4,
                )
            )
    return out


def _business_text(brief: dict[str, Any], payload: dict[str, Any]) -> tuple[str, str, str]:
    """(Item 1 and MD&A of the latest 10-K, SIC code, filing reference), from what is already cached:
    Stage 2's main agent has just read the company's EDGAR profile and 10-K, so this agent makes no
    request of its own. Blanks when nothing is cached (the segments' names and the measures still count)."""
    sic_text = str(
        (payload.get("business_map") or {}).get("industry_sic") or payload.get("industry_sic") or ""
    )
    sic = sic_text.split(" ")[0] if sic_text else ""
    try:
        from dataclasses import replace

        from erw.agents.stage2_research import build_corpus
        from erw.ingest.sec import SecError, default_client

        def cached_only(url: str, _headers: dict[str, str]) -> bytes:
            raise SecError(f"not cached: {url}")

        client = replace(default_client(), fetch=cached_only)
        c, profile, _notes = build_corpus(client, brief, [], fetch_urls=False)
        text = "\n\n".join(t for t in (c.parts.get("business", ""), c.parts.get("mdna", "")) if t)
        return text, (profile.sic if profile and profile.sic else sic), c.filing_ref
    except Exception:  # noqa: BLE001 - offline: the segments' names and the measures still count
        return "", sic, ""


register_extra(IndustryFitAgent())
