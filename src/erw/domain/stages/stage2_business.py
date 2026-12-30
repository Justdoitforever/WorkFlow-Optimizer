"""Stage 2: Understand the business and industry. Blueprint 1.1, 2.4."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from erw.domain.models import ClaimType, StageId, new_id
from erw.domain.stages.base import RuleCheck, StageSpec


def _item_id() -> str:
    return new_id("s2")


class SourceRef(BaseModel):
    """Where one Stage 2 item came from (blueprint 6.1 lineage, per item not per section).

    ``url`` opens the original (filing page, web page); ``locator`` and ``quote`` say where in it.
    User uploads have no URL: ``ref`` names the upload and ``quote`` holds the passage used."""

    source_id: str = Field(default_factory=lambda: new_id("src"))
    source_type: str = ""  # 10-K | 8-K | earnings_call | analyst_report | user_upload | url | industry_pack
    title: str = ""
    url: str = ""
    ref: str = ""  # accession number, upload name, pack id
    locator: str = ""  # e.g. "Item 1. Business > Competition"
    quote: str = ""
    published: str = ""  # filing / publication date
    claim_type: ClaimType = ClaimType.REPORTED_FACT


class Peer(BaseModel):
    ticker: str
    reason: str = ""
    name: str = ""
    origin: str = "user"  # suggested (agent, accepted) | user (added by the analyst)
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)
    # Who names it (erw.agents.stage2_peers). Empty on peers saved before the ranking existed: read
    # those with ``stage2_peers.stored_tier``, which works from ``sources``.
    tier: str = ""  # management | analyst | document | sub_industry | pack | user
    named_by: list[str] = Field(default_factory=list)  # "10-K Item 1 Competition", "UBS (2026-09-10)"
    relation: str = ""  # competitor | valuation_comp | both
    listed: bool = True  # False: private or not SEC-listed, so no valuation multiple (ticker is empty)
    # How the company was recognised when the analyst added it (erw.services.peer_data.lookup):
    # data (SEC filer with annual reports) | no_data (known, but no financial statements with the SEC) |
    # unrecognized (nothing matched; kept as typed). "" on peers saved before this existed.
    cik: str = ""
    recognition: str = ""
    recognition_note: str = ""
    priority: int = 0  # the agent's rank within the run that suggested it (1 = first)
    # erw.services.peer_quality: a peer that is not common stock of a US-listed operating company of a
    # comparable size is kept as a named competitor and left out of every multiple, with the reason. The
    # analyst can put it back (quality_override), and it is then not marked again.
    context_only: bool = False
    context_reason: str = ""
    quality_override: bool = False


class Kpi(BaseModel):
    name: str
    definition: str = ""
    source: str = ""
    unit: str = ""
    why: str = ""  # why it matters for this company / industry
    level: str = "company"  # industry | company
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)


class Driver(BaseModel):
    name: str
    definition: str = ""
    source: str = ""
    children: list[Driver] = Field(default_factory=list)
    kind: str = ""  # revenue | cost
    level: str = "industry"  # industry | company
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)


class ExternalFactor(BaseModel):
    factor: str
    sensitivity: str = ""
    direction: str = ""  # + / - / mixed
    category: str = ""  # macro | regulation | supply chain | competition | demand | ...
    # a factor measured by a public data series (erw.agents.stage2_data): the reading's numbers, series
    # id, observation date, URL and the Stage 4 driver it is a reference point for; {} otherwise
    series: dict[str, Any] = Field(default_factory=dict)
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)


class InternalFactor(BaseModel):
    """Company-controlled factors: strategy, capacity, concentration, management, capital allocation."""

    factor: str
    detail: str = ""
    category: str = ""
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)


class EsgItem(BaseModel):
    """One ESG or governance fact about the company, from its own filings, with its source.

    ``pillar``: E, S or G. ``topic``: an ``esg_topics`` key of the industry library, or a governance key
    (board_independence, board_leadership, say_on_pay, pay_ratio, ...). ``material``: whether the topic
    is material to the company's industry (the industry library's ``esg_material``; governance always
    is), with ``why``. ``value`` and ``extra`` keep the number and the structured detail the report's
    assessment uses (vote counts, the auditor's first year)."""

    name: str
    pillar: str = "G"  # E | S | G
    topic: str = ""
    topic_label: str = ""  # the topic as the report names it ("Data privacy and security")
    detail: str = ""  # the fact, one or two sentences
    material: bool = True
    why: str = ""
    value: float | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
    item_id: str = Field(default_factory=_item_id)
    sources: list[SourceRef] = Field(default_factory=list)


PILLAR_NAMES = {"E": "Environmental", "S": "Social", "G": "Governance"}


def esg_summary(payload: dict[str, Any]) -> dict[str, Any]:
    """Stage 2's material ESG factors and governance notes: what the analyst typed in ``esg_material``
    and ``mgmt_governance``, else what the accepted ``esg_items`` say (the material topics' names, and
    the governance facts in a sentence each)."""
    items = [i for i in payload.get("esg_items") or [] if isinstance(i, dict)]
    material = [str(x) for x in payload.get("esg_material") or [] if str(x).strip()]
    if not material:
        seen: dict[str, None] = {}
        for i in items:
            if i.get("material", True) and i.get("pillar") in ("E", "S"):
                seen.setdefault(str(i.get("topic_label") or i.get("name") or ""), None)
        material = [k for k in seen if k]
    gov = str(payload.get("mgmt_governance") or "").strip()
    if not gov:
        gov = " ".join(
            str(i.get("detail") or "").strip() for i in items if i.get("pillar") == "G" and i.get("detail")
        )
    return {"esg_material": material, "mgmt_governance": gov}


class BusinessView(BaseModel):
    business_map: dict[str, Any] = Field(default_factory=dict)
    segments: list[dict[str, Any]] = Field(default_factory=list)
    peers: list[Peer] = Field(default_factory=list)
    peer_set_reason: str = ""  # optional: why there are few public peers (carried into the report)
    driver_tree: list[Driver] = Field(default_factory=list)
    kpis: list[Kpi] = Field(default_factory=list)
    external_factors: list[ExternalFactor] = Field(default_factory=list)
    internal_factors: list[InternalFactor] = Field(default_factory=list)
    industry_pack_id: str = ""
    # the industry modules matched to each segment and the fit check (erw.services.industry_fit.Fit as a
    # dict: modules [{segment, module_id, module, revenue_share, why, chosen_by}], coverage, flags)
    industry_fit: dict[str, Any] = Field(default_factory=dict)
    pack_overrides: list[dict[str, Any]] = Field(default_factory=list)
    moat: str = ""
    mgmt_governance: str = ""
    esg_material: list[str] = Field(default_factory=list)
    # ESG and governance facts from the proxy statement, the 8-K vote results, the 10-K and XBRL
    # (erw.agents.stage2_esg), each labelled E, S or G and marked material for the industry or not
    esg_items: list[EsgItem] = Field(default_factory=list)
    # FinBERT tone summaries of earnings calls (erw.nlp.finbert.TranscriptSentiment.summary), added
    # through accepted proposals; AI-generated, so read as context, never as reported fact
    earnings_call_sentiment: list[dict[str, Any]] = Field(default_factory=list)


def _walk(drivers: list[Driver]) -> list[Driver]:
    out = []
    for d in drivers:
        out.append(d)
        out.extend(_walk(d.children))
    return out


MIN_PEERS_FOR_COMPS = 3  # fewer public peers than this: Stage 5 shows them but takes no median


def has_financials(peer: dict[str, Any]) -> bool:
    """A peer can give a valuation multiple only if it is public with SEC filings: it has a ticker and
    is not marked unlisted. (Same test as ``erw.agents.stage2_peers.usable_for_multiples``.)"""
    return bool(str(peer.get("ticker") or "").strip()) and peer.get("listed", True) is not False


def peer_note(payload: dict[str, Any]) -> str | None:
    """One information line for the approval checklist when the peer set is thin. Never blocks approval:
    a company's real competitors may be private, with no public data. None with 3 or more public peers."""
    peers = [p for p in payload.get("peers") or [] if isinstance(p, dict)]
    public = sum(1 for p in peers if has_financials(p))
    if public >= MIN_PEERS_FOR_COMPS:
        return None
    named = len(peers) - public
    extra = (
        f" ({named} more named competitor{'s' if named != 1 else ''} with no public financial data)"
        if named
        else ""
    )
    if public == 0:
        text = (
            f"No public peers{extra}: Stage 5 will have no peer comps, so the valuation rests on the "
            "DCF and the stock's own history."
        )
    else:
        text = (
            f"{public} public peer{'s' if public != 1 else ''}{extra}: comps in Stage 5 will be limited "
            f"(no peer median with fewer than {MIN_PEERS_FOR_COMPS})."
        )
    reason = str(payload.get("peer_set_reason") or "").strip()
    return text + (f" Your reason: {reason.rstrip('.')}." if reason else "")


class BusinessStage(StageSpec):
    id = StageId.BUSINESS
    title = "2. Business & industry"
    summary = "Business map, peers, driver tree, KPIs, external factors and the industry pack."
    fields_in = "Brief, uploaded docs, URLs"
    approval_rule = (
        "Every driver and KPI has a definition and a data source. Any number of peers, including none: "
        "competitors may be private."
    )
    payload_model = BusinessView
    checks = (
        RuleCheck("Every driver has a definition and a data source", ("driver '",)),
        RuleCheck("Every KPI has a definition and a data source", ("kpi '",)),
    )

    def rule_issues(self, model: BusinessView) -> list[str]:
        issues = []
        for d in _walk(model.driver_tree):
            if not d.definition or not d.source:
                issues.append(f"driver '{d.name}' needs a definition and a source")
        for k in model.kpis:
            if not k.definition or not k.source:
                issues.append(f"KPI '{k.name}' needs a definition and a source")
        return issues
