"""Stage 3: a retailer's operating figures (comparable sales, stores, selling space, other income).

Called by the SEC history agent. For a company whose industry has ``store_tables`` in the library, it reads
the annual reports and year-end releases (:mod:`erw.services.store_history`) and proposes one list,
``store_data``: every figure with the document it came from and its words. Stage 4's retail template reads
it. A document that cannot be read is named in the note, and nothing stands in for its figures."""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.ingest import industry_library

COMPARE = ("rows", "fy_ends", "problems", "leases", "sic")


def store_proposals(
    agent_id: str, ctx: AgentContext, client: Any, companyfacts: dict[str, Any]
) -> list[Proposal]:
    from erw.services import store_history

    effective = ctx.input.effective()
    pack = str((effective.get(StageId.BUSINESS.key) or {}).get("industry_pack_id") or "")
    if not industry_library.store_tables(pack):
        return []
    company = (effective.get(StageId.BRIEF.key) or {}).get("company") or {}
    name = str(company.get("name") or company.get("company_name") or companyfacts.get("entityName") or "")
    got = store_history.payload(client, companyfacts, pack, name)
    for p in got.get("problems") or []:
        ctx.notes.append(f"Store figures: {p}.")
    rows = got.get("rows") or []
    if not rows:
        if not got.get("problems"):
            ctx.notes.append(
                "Store figures: the annual reports and year-end releases were read and give no comparable "
                "sales, store count or selling space in a form this reader knows. The forecast uses the "
                "general model."
            )
        return []
    have = (ctx.current_payload or {}).get("store_data") or {}
    if have and all(have.get(k) == got.get(k) for k in COMPARE):
        return []
    shown = list(dict.fromkeys(store_history.label(r["key"]).lower() for r in rows))
    left = got.get("left_out") or []
    return [
        Proposal(
            agent_id=agent_id,
            target_path="store_data",
            proposed_value=got,
            rationale=f"{len(rows)} store figures for whole fiscal years, read from {len(got['documents'])} "
            f"annual reports and year-end releases: {', '.join(shown)}. Each keeps its source and wording."
            + (f" Seen but not used ({len(left)}): {'; '.join(left[:3])}." if left else ""),
            evidence=[
                Evidence(source_type="sec", ref=str(d["url"]), locator=f"{d['form']} filed {d['filed']}")
                for d in got["documents"][:6]
            ],
            claim_type=ClaimType.REPORTED_FACT,
            confidence=0.8,
        )
    ]


__all__ = ["store_proposals"]
