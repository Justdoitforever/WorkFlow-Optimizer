"""Stage 2 research agent: suggested peers, revenue & cost drivers, KPIs, external and internal factors.

Every suggestion is a ``Proposal`` that appends one item (``peers[]``, ``driver_tree[]``, ``kpis[]``,
``external_factors[]``, ``internal_factors[]``). Nothing enters the stage output until the analyst
accepts or edits it. Each item carries its own ``sources`` (blueprint 6.1: lineage per item), and the
proposal carries the same passages as ``Evidence`` for the agent panel.

Sources, free only (blueprint 5):
* the company's latest 10-K on SEC EDGAR: Item 1 Business (incl. Competition), Item 1A Risk Factors,
  Item 7 MD&A;
* the analyst's own Stage 2 inputs: pasted earnings-call transcripts, analyst reports, notes and URLs
  (licensed transcripts and sell-side research are only used when the analyst supplies them);
* the built-in industry pack for the company's SIC code (methodology; claim type analyst_assumption).

Extraction is deterministic (keyword and pattern matching). ``LLM_EXTRACTOR`` is the hook for a language
model pass later; it is ``None`` until a provider is configured (ask the user before adding a paid key).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from erw.agents import stage2_peers as pm
from erw.agents.base import AgentContext, register
from erw.agents.stage2_packs import EXTERNAL_SCAN, INTERNAL_SCAN, Pack, PackItem, pack_by_id, pack_for_sic
from erw.agents.stage2_peers import (  # noqa: F401  (re-exported: the peer reader's text helpers)
    STOP,
    Named,
    Passage,
    candidate_names,
    common_words,
    name_matches,
    supply_chain_role,
)
from erw.agents.stage2_reports import analyze, pack_names
from erw.agents.stage2_sources import (
    LOCATORS,
    UserDoc,
    clauses,
    count_mentions,
    doc_sentences,
    filing_text,
    find_sentence,
    sections,
    user_documents,
)
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.domain.stages.stage2_business import (
    Driver,
    ExternalFactor,
    InternalFactor,
    Kpi,
    Peer,
    SourceRef,
)
from erw.ingest import industry_library as lib
from erw.ingest.company import CompanyProfile, lookup
from erw.ingest.sec import SecClient, SecError, default_client
from erw.services import peer_quality as pq
from erw.services.doc_screen import evidence_check, prose, screen_for, usable_sentences

# Hook: callable(text, company_name) -> list[Proposal]. None = deterministic extraction only.
LLM_EXTRACTOR: Callable[[str, str], list[Proposal]] | None = None

MAX_PEERS = 15


@dataclass
class AgentResult:
    proposals: list[Proposal] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    pack_id: str = ""


@dataclass
class Corpus:
    """Everything the agent reads, with where each piece came from."""

    company: str = ""
    cik: str = ""
    tickers: list[str] = field(default_factory=list)  # the company's own tickers, never a peer
    filing_url: str = ""
    filing_ref: str = ""  # "10-K filed 2026-02-25, accession ..."
    filing_date: str = ""
    accession: str = ""
    parts: dict[str, str] = field(default_factory=dict)  # business, risk, mdna, competition
    docs: list[UserDoc] = field(default_factory=list)


# ------------------------------------------------------------------ source refs
def filing_source(c: Corpus, part: str, quote: str) -> SourceRef:
    return SourceRef(
        source_type="10-K",
        title=f"{c.company} {c.filing_ref}".strip(),
        url=c.filing_url,
        ref=c.accession,
        locator=LOCATORS.get(part, part),
        quote=quote,
        published=c.filing_date,
        claim_type=ClaimType.REPORTED_FACT,
    )


def doc_claim(doc: UserDoc) -> ClaimType:
    # management on a call = company guidance/commentary; a third-party report = someone else's judgment
    return {
        "earnings_call": ClaimType.GUIDANCE,
        "analyst_report": ClaimType.ANALYST_JUDGMENT,
        "industry_report": ClaimType.ANALYST_JUDGMENT,
    }.get(doc.doc_type, ClaimType.REPORTED_FACT if doc.url else ClaimType.ANALYST_ASSUMPTION)


def doc_source(doc: UserDoc, quote: str) -> SourceRef:
    return SourceRef(
        source_type=doc.doc_type,
        title=doc.title,
        url=doc.url,
        ref=doc.input_id,
        locator="Your Stage 2 input" + (f" ({doc.kind})" if doc.kind else ""),
        quote=quote,
        claim_type=doc_claim(doc),
    )


def pack_source(pack: Pack, item: str) -> SourceRef:
    return SourceRef(
        source_type="industry_pack",
        title=f"Industry pack: {pack.name}",
        ref=pack.pack_id,
        locator=item,
        quote="Methodology: typical driver/KPI for this industry (blueprint 4.6).",
        claim_type=ClaimType.ANALYST_ASSUMPTION,
    )


def evidence(src: SourceRef) -> Evidence:
    # ``page`` holds the URL: the agent panel turns an http ``page`` into a link
    return Evidence(
        source_type=src.source_type,
        ref=src.ref or src.url,
        page=src.url or None,
        locator=src.locator,
        quote=src.quote[:500],
    )


def proposal(target: str, item: Any, rationale: str, claim: ClaimType, confidence: float) -> Proposal:
    return Proposal(
        agent_id=ResearchAgent.agent_id,
        target_path=target,
        proposed_value=item.model_dump(mode="json"),
        rationale=rationale,
        evidence=[evidence(s) for s in item.sources],
        claim_type=claim,
        confidence=confidence,
    )


# ------------------------------------------------------------------ peers
# Who names each peer decides its place: management first, then analysts, then the pack (stage2_peers).
def _relation_words(relation: str) -> str:
    return "named as a competitor" if relation == "competitor" else "used as a valuation comp"


def filing_peer_source(c: Corpus, part: str, quote: str, relation: str) -> SourceRef:
    return filing_source(c, part, quote)


def doc_peer_source(doc: UserDoc, page: int, quote: str, relation: str) -> SourceRef:
    src = doc_source(doc, quote)
    where = f"p. {page}" if page else src.locator
    return src.model_copy(
        update={"locator": f"{where} · {_relation_words(relation)}", "published": doc.published}
    )


def doc_role(doc: UserDoc) -> tuple[str, str]:
    """(management | analyst | document, the label shown as "named by") for one of the run's documents."""
    if doc.doc_type == "earnings_call" or doc.store_type == "company_presentation":
        kind = {
            "conference_transcript": "Conference transcript",
            "company_presentation": "Company presentation",
        }.get(doc.store_type, "Earnings call")
        return "management", f"{kind} {doc.published}".strip()
    if doc.doc_type == "analyst_report":
        return "analyst", doc.broker or doc.title[:40] or "Analyst report"
    if doc.doc_type == "industry_report":
        return "analyst", doc.broker or "Industry report"
    return "document", doc.title[:40] or "Your document"


FILING_PARTS = (
    ("business", "10-K Item 1 Business"),
    ("risk", "10-K Item 1A Risk Factors"),
    ("mdna", "10-K Item 7 MD&A"),
)


def competition_text(c: Corpus) -> str:
    return pm.competition_section(c.parts.get("business", "")) or c.parts.get("competition", "")


def peer_passages(c: Corpus) -> list[Passage]:
    """Every sentence that could name a competitor or a comp, with who is speaking and its weight."""
    out: list[Passage] = []
    seen: set[str] = set()
    for s, before in pm.split_passages(competition_text(c)):
        seen.add(s)
        out.append(
            Passage(
                s,
                partial(filing_peer_source, c, "competition"),
                "management",
                "10-K Item 1 Competition",
                3.0,
                before,
                section=True,
                published=c.filing_date,
            )
        )
    for part, label in FILING_PARTS:
        for s in clauses(c.parts.get(part, "")):
            if s in seen or not pm.COMPETE.search(s):
                continue
            seen.add(s)
            out.append(
                Passage(
                    s,
                    partial(filing_peer_source, c, part),
                    "management",
                    label,
                    2.0,
                    strict=True,
                    published=c.filing_date,
                )
            )
    newest = max((d.published for d in c.docs if d.published), default="")
    for doc in c.docs:
        who, label = doc_role(doc)
        fresh = pm.recency(doc.published, newest) if newest else 1.0
        writer = frozenset(w for w in (doc.broker.lower(), doc.broker.lower().split(" ")[0]) if len(w) >= 3)
        lead = ""
        for page, text in doc.pages or ((0, doc.text),):
            found = pm.split_passages(text, lead)
            lead = text
            for s, before in found:
                speaker, name, weight = who, label, fresh * (1.5 if who == "management" else 1.0)
                if who == "management" and s.rstrip().endswith("?"):
                    # a question on the call is the analyst asking, not management naming a rival
                    speaker, weight = "analyst", fresh
                    name = f"Analyst question, {label[:1].lower()}{label[1:]}"
                out.append(
                    Passage(
                        s,
                        partial(doc_peer_source, doc, page),
                        speaker,
                        name,
                        weight,
                        before,
                        strict=who == "management",
                        needs_company=doc.scope == "sector",
                        published=doc.published,
                        ignore=writer,
                    )
                )
    return out


def own_names(c: Corpus) -> set[str]:
    core = pm.core_words(c.company)
    return {n for n in (" ".join(core), core[0] if core else "") if len(n) >= 3}


def add_comp_tables(
    hits: dict[str, Named], c: Corpus, book: Any, common: AbstractSet[str], own: AbstractSet[str]
) -> None:
    """Companies in the comp tables of the analyst reports: valuation comps."""
    newest = max((d.published for d in c.docs if d.published), default="")
    names = sorted(own_names(c) | set(own))
    mine = re.compile("|".join(rf"\b{re.escape(n)}\b" for n in names), re.I) if names else None
    for doc in c.docs:
        who, label = doc_role(doc)
        if who != "analyst":
            continue
        weight = pm.recency(doc.published, newest) if newest else 1.0
        for page, text in doc.pages or ((0, doc.text),):
            # in a note on many companies a comp table counts only if this company is in it
            must = mine if doc.scope == "sector" else None
            for table in pm.comp_tables(text, lambda n: book.find(n, common, True), must):
                rows = [x for x in table["companies"] if x.cik != c.cik and x.ticker not in own]
                quote = f"{table['heading']}: " + ", ".join(x.name for x in rows[:8])
                for comp in rows:
                    hit = hits.setdefault(comp.key, Named(comp, seen=len(hits)))
                    hit.relations.add("valuation_comp")
                    if weight >= hit.analysts.get(label, (0.0, ""))[0]:
                        hit.analysts[label] = (weight, doc.published)
                    hit.sources.append((weight, doc_peer_source(doc, page, quote, "valuation_comp")))


def add_call_scan(hits: dict[str, Named], scan: dict[str, Any], c: Corpus, own: AbstractSet[str]) -> set[str]:
    """Competitors named on five years of earnings calls (:mod:`erw.services.competitor_scan`): each
    quote is a management source (an analyst's question counts as an analyst source), with the call date
    and the speaker. Returns the keys the scan names."""
    from erw.services import competitor_scan as cs

    keys: set[str] = set()
    for e in scan.get("competitors") or []:
        ticker = str(e.get("ticker") or "").upper()
        if (c.cik and e.get("cik") == c.cik) or (ticker and ticker in own):
            continue
        comp = pm.Company(ticker, str(e.get("name") or ""), str(e.get("cik") or ""), "scan")
        hit = hits.setdefault(comp.key, Named(comp, seen=len(hits)))
        hit.relations.add("competitor")
        keys.add(comp.key)
        for q in e.get("quotes") or []:
            w = float(q.get("weight") or 0.5) * cs.STAGE2_WEIGHT
            label = cs.call_label(q)
            if q.get("who") == "analyst":
                if w >= hit.analysts.get(label, (0.0, ""))[0]:
                    hit.analysts[label] = (w, str(q.get("date") or ""))
            else:
                hit.management[label] = max(hit.management.get(label, 0.0), w)
            ref = cs.source_ref(q)
            if not any(s.quote == ref.quote for _w, s in hit.sources):
                hit.sources.append((w, ref))
    return keys


RIVAL_WEIGHT = 0.9  # a rival's own 10-K naming the company: strong, but not the company's own words
RIVAL_LOCATOR = "Rival's own 10-K"  # a source's locator starts with this: Stage 6 tells these apart


def rival_label(row: dict[str, Any]) -> str:
    return f"{row.get('name') or 'A filer'}'s own 10-K ({str(row.get('filed') or '')[:10]})"


def add_rivals(
    hits: dict[str, Named], scan: dict[str, Any], c: Corpus, own: AbstractSet[str], company: str
) -> dict[str, dict[str, Any]]:
    """Companies whose own latest 10-K names the run's company as a competitor (the competitor scan's
    ``named_by_rivals``): the sentence read in that filing is the source. Returns key -> row."""
    found: dict[str, dict[str, Any]] = {}
    block = scan.get("named_by_rivals") or {}
    if block.get("status") != "ok":
        return found
    for row in block.get("competitors") or []:
        ticker = str(row.get("ticker") or "").upper()
        if (c.cik and row.get("cik") == c.cik) or (ticker and ticker in own) or not row.get("quotes"):
            continue
        comp = pm.Company(ticker, str(row.get("name") or ""), str(row.get("cik") or ""), "rival-10-K")
        hit = hits.setdefault(comp.key, Named(comp, seen=len(hits)))
        hit.relations.add("competitor")
        hit.documents[rival_label(row)] = RIVAL_WEIGHT
        quote = str(row["quotes"][0])
        hit.sources.append(
            (
                RIVAL_WEIGHT,
                SourceRef(
                    source_type="10-K",
                    title=f"{comp.name} 10-K, filed {row.get('filed', '')}",
                    url=str(row.get("url") or ""),
                    ref=str(row.get("url") or ""),
                    locator=f"{RIVAL_LOCATOR}: names {company or 'the company'} as a competitor",
                    quote=quote,
                    published=str(row.get("filed") or ""),
                ),
            )
        )
        found[comp.key] = row
    return found


def rival_reason(h: Named, row: dict[str, Any], company: str, why: str) -> str:
    """The peer's reason when its own 10-K names the run's company: said as that, not as "your documents"."""
    who = company or "the company"
    lab = rival_label(row)
    others = [d for d in h.documents if d != lab]
    if not h.management and not h.analysts and not others:
        text = (
            f"Named as a competitor in {lab}: that filing names {who} as a rival. {who} does not name it "
            "in the sources read."
        )
        if not h.company.ticker:
            text += " Not SEC-listed under that name: check it before using its multiples."
        return text
    return f"{why} Its own 10-K ({str(row.get('filed') or '')[:10]}) also names {who} as a competitor."


GROUP_TEXT = 60_000  # characters of the 10-K business description read to place the sub-industry


def group_why(group: dict[str, Any]) -> str:
    """Why the company is in this sub-industry group, in a sentence."""
    if group.get("how") == "listed":
        return "The company is itself one of the group's representative companies."
    hits = sorted((group.get("hits") or {}).items(), key=lambda kv: -kv[1])[:4]
    return "Its 10-K business description uses " + ", ".join(f"“{w}” ({n}x)" for w, n in hits) + "."


def _peer_key(p: dict[str, Any]) -> str:
    ticker = str(p.get("ticker") or "").strip().upper()
    return ticker or "name:" + str(p.get("name") or "").strip().lower()


def peer_notes(c: Corpus, order: list[Named], generic: int, existing: list[dict[str, Any]]) -> list[str]:
    """What the analyst should know about the list: who named how many, and what was not found."""
    mgmt = sum(1 for h in order if h.tier == "management")
    notes = [
        f"Peers: {mgmt} named by management, {len(order) - mgmt} by analysts or your documents, "
        f"{generic} generic from the industry pack. Management's come first, then analysts', then the pack."
    ]
    if not mgmt and c.parts.get("business"):
        if competition_text(c):
            notes.append(
                "The 10-K's Competition section describes kinds of competitor but names no company, and "
                "management names none elsewhere in the sources read."
            )
        else:
            notes.append("No Competition section was found in the 10-K, and management names no competitor.")
    if not any(doc_role(d)[0] == "analyst" for d in c.docs):
        notes.append("No broker report was read: add some to see which companies analysts name.")
    by_key = {h.company.key: h for h in order}
    for p in existing:
        if pm.stored_tier(p) not in pm.UNNAMED_TIERS:
            continue
        who = str(p.get("ticker") or p.get("name") or "")
        if _peer_key(p) in by_key:
            notes.append(
                f"{who} was in your peer set from the pack only; a source names it, so a suggestion with "
                "that evidence was added. Accepting it replaces the pack-only entry."
            )
        else:
            notes.append(
                f"{who} is in your peer set from the generic pack list only: no source read names it."
            )
    return notes


def suggest_peers(
    client: SecClient | None,
    c: Corpus,
    pack: Pack,
    have: set[str],
    existing: list[dict[str, Any]] | None = None,
    notes: list[str] | None = None,
    more_packs: tuple[Pack, ...] = (),
    call_scan: dict[str, Any] | None = None,
) -> list[Proposal]:
    """Peer suggestions in priority order: named by management, named by analysts, then the pack.

    ``call_scan`` is the cached five-year earnings-call competitor scan for the company, when there is
    one: the competitors management names on its calls join the management tier with their quotes.

    ``existing`` is the peer set already in the stage output. A peer there is not suggested again,
    unless it came from the pack only and a source now names it: then the suggestion carries that
    evidence (accepting it replaces the pack-only entry). The pack fills the list only while fewer
    than ``MIN_LISTED`` listed peers are named or already chosen."""
    existing = [p for p in existing or [] if isinstance(p, dict)]
    own = {t.upper() for t in c.tickers}
    have_keys = {t.upper() for t in have} | {_peer_key(p) for p in existing}
    pack_only = {_peer_key(p) for p in existing if pm.stored_tier(p) in pm.UNNAMED_TIERS}
    book = pm.book_for(client)
    hits: dict[str, Named] = {}
    if book is not None:
        common = common_words(*c.parts.values(), *(d.text for d in c.docs))
        hits = pm.collect(
            peer_passages(c),
            book,
            own_cik=c.cik,
            own_tickers=own,
            own_names=own_names(c),
            common=common,
            own_terms=pm.own_vocabulary(c.parts.get("business", "")),
        )
        add_comp_tables(hits, c, book, common, own)
    scanned: dict[str, dict[str, Any]] = {}
    rivals: dict[str, dict[str, Any]] = {}
    if call_scan:
        rivals = add_rivals(hits, call_scan, c, own, str(call_scan.get("company") or ""))
        add_call_scan(hits, call_scan, c, own)
        for e in call_scan.get("competitors") or []:
            comp = pm.Company(str(e.get("ticker") or "").upper(), str(e.get("name") or ""))
            scanned[comp.key] = e
    order = pm.ranked(hits)
    out: list[Proposal] = []
    set_aside: list[str] = []  # peers kept as context only, with the reason
    unread: list[str] = []  # peers whose SEC record could not be read: listing not checked

    def quality(ticker: str, name: str, cik: str) -> dict[str, Any]:
        """The peer-quality fields for a proposed peer (erw.services.peer_quality). Size is checked on the
        page and in Stage 5, once both companies' figures are loaded."""
        if not ticker:
            return {}
        prof = pq.profile(client, cik) if cik else None
        if prof is None:
            unread.append(ticker)
        got = pq.assess({"ticker": ticker, "name": name}, prof, own_module=pack.pack_id)
        return {"context_only": True, "context_reason": got["reason"]} if got["context_only"] else {}

    for h in order:
        key = h.company.key
        if (key in have_keys and key not in pack_only) or len(out) >= MAX_PEERS:
            continue
        sources = h.refs()
        why = pm.reason(h)
        if key in scanned:
            from erw.services.competitor_scan import reason_tail

            why = f"{why} {reason_tail(scanned[key])}"
        if key in rivals:
            why = rival_reason(h, rivals[key], str((call_scan or {}).get("company") or ""), why)
        peer = Peer(
            ticker=h.company.ticker,
            name=h.company.name,
            origin="suggested",
            reason=why,
            sources=sources,
            tier=h.tier,
            named_by=pm.named_by(h),
            relation=h.relation,
            listed=bool(h.company.ticker),
            priority=len(out) + 1,
            **quality(h.company.ticker, h.company.name, h.company.cik),
        )
        if peer.context_only:
            set_aside.append(f"{peer.ticker or peer.name} ({peer.context_reason})")
        filing = any(s.source_type == "10-K" for s in sources)
        claim = ClaimType.REPORTED_FACT if filing else doc_claim_for(sources)
        confidence = {
            "management": 0.85 if filing else 0.75,
            "analyst": min(0.75, 0.5 + 0.08 * len(h.analysts)),
        }.get(h.tier, 0.5)
        out.append(proposal("peers[]", peer, peer.reason, claim, confidence))
    # the pack: generic names, only to fill the list, ranked last
    listed = {h.company.key for h in order if h.company.ticker}
    listed |= {_peer_key(p) for p in existing if pm.usable_for_multiples(p)}
    need = max(pm.MIN_LISTED - len(listed), 0)
    generic = 0
    # the company's own sub-industry (industry library peer_groups): after every named competitor, before
    # the industry's generic list. Proposed only when SEC's company list confirms each ticker is listed.
    group = lib.match_peer_group(pack.pack_id, c.parts.get("business", "")[:GROUP_TEXT], own)
    sub = 0
    if group and need and not isinstance(book, pm.TickerBook):
        if notes is not None:
            notes.append(
                f"Sub-industry peers ({group['label']}) are not proposed: SEC's list of listed companies "
                "could not be read, so the library's tickers could not be confirmed."
            )
    elif group and need and isinstance(book, pm.TickerBook):
        for t in (str(x).upper() for x in group.get("tickers") or []):
            if sub >= need or len(out) >= MAX_PEERS:
                break
            if t in have_keys or t in own or t in listed:
                continue
            known = book.by_ticker.get(t)
            if known is None:
                continue  # no longer on SEC's list (acquired, delisted, renamed): not proposed
            q = quality(t, known.name, known.cik)
            if q:
                set_aside.append(f"{t} ({q['context_reason']})")
                continue  # a library name that fails the filter is not worth proposing at all
            listed.add(t)
            sub += 1
            peer = Peer(
                ticker=t,
                name=known.name,
                cik=known.cik,
                origin="suggested",
                reason=f"Same sub-industry ({group['label']}) in the industry library. {group_why(group)} "
                "No source read names it (not management, not an analyst report), so it ranks after the "
                "named competitors and before the industry's generic list; check it fits.",
                sources=[pack_source(pack, f"Sub-industry peer group: {group['label']}")],
                tier="sub_industry",
                named_by=[f"Industry library: {group['label']}"],
                priority=len(out) + 1,
            )
            out.append(proposal("peers[]", peer, peer.reason, ClaimType.ANALYST_ASSUMPTION, 0.4))
        need -= sub
    for source in (pack, *more_packs):
        for t in source.sample_peers:
            if generic >= need or len(out) >= MAX_PEERS:
                break
            if t in have_keys or t in own or t in listed:
                continue
            listed.add(t)
            generic += 1
            known = book.by_ticker.get(t) if isinstance(book, pm.TickerBook) else None
            peer = Peer(
                ticker=t,
                name=known.name if known else "",
                origin="suggested",
                reason=f"Generic: on the {source.name} industry pack's starter list. No source read names "
                "it (not management, not an analyst report), so it ranks last; check it fits.",
                sources=[pack_source(source, "Starter peer list")],
                tier="pack",
                named_by=[f"Industry pack: {source.name}"],
                priority=len(out) + 1,
            )
            out.append(proposal("peers[]", peer, peer.reason, ClaimType.ANALYST_ASSUMPTION, 0.3))
    if notes is not None:
        if isinstance(book, pm.SearchBook):
            notes.append(
                "Warning: SEC's list of listed companies could not be read (set ERW_SEC_USER_AGENT in "
                ".env to your name and email), so names were checked one by one on EDGAR instead. "
                "Private competitors are not listed, and some named companies may be missing; press "
                "Suggest from sources again once the list can be read."
            )
        notes += peer_notes(c, order, generic, existing)
        if group:
            notes.append(
                f"Sub-industry: {group['label']}. {group_why(group)} {sub} peer(s) proposed from that group."
            )
        elif lib.peer_groups(pack.pack_id):
            notes.append(
                "Sub-industry: the 10-K's business description does not clearly place the company in one "
                f"of the {pack.name} groups in the industry library, so no sub-industry peers are proposed."
            )
        if set_aside:
            notes.append(
                "Context only (kept as named competitors, not used for valuation multiples): "
                + "; ".join(dict.fromkeys(set_aside))
                + "."
            )
        if unread:
            notes.append(
                "Listing not checked for "
                + ", ".join(dict.fromkeys(unread))
                + ": their SEC records could not be read, so nothing is concluded about them."
            )
        proposed = [p.proposed_value for p in out if isinstance(p.proposed_value, dict)]
        notes += pq.readiness(
            [*existing, *proposed],
            needs_regression=bool(lib.valuation_stages(pack.pack_id)),
            group=group or lib.peer_group_of(pack.pack_id, next(iter(own), ""), listed),
            own_ticker=next(iter(own), ""),
        )
        if call_scan is not None:
            from erw.services.competitor_scan import stage2_notes

            notes += stage2_notes(call_scan)
        named = sum(1 for p in out if p.proposed_value.get("tier") not in pm.UNNAMED_TIERS)
        if len(order) > named + sum(1 for h in order if h.company.key in have_keys):
            notes.append(f"The sources name {len(order)} companies; the first {MAX_PEERS} are suggested.")
    return out


def doc_claim_for(sources: list[SourceRef]) -> ClaimType:
    return sources[0].claim_type if sources else ClaimType.AI_GENERATED


# ------------------------------------------------------------------ drivers, KPIs, factors
def company_evidence(c: Corpus, keywords: tuple[str, ...], parts: tuple[str, ...]) -> list[SourceRef]:
    refs = []
    for part in parts:
        q = find_sentence(c.parts.get(part, ""), list(keywords), prefer_numbers=True, ok=prose)
        if q:
            refs.append(filing_source(c, part, q))
            break
    for doc in c.docs:
        q = find_sentence(doc_sentences(doc), list(keywords), prefer_numbers=True)
        if q:
            refs.append(doc_source(doc, q))
    return refs


def _driver(c: Corpus, pack: Pack, item: PackItem, kind: str) -> Driver:
    found = company_evidence(c, item.keywords, ("mdna", "business"))
    level = "company" if found else "industry"
    where = f"; company: {found[0].locator}" if found else ""
    return Driver(
        name=item.name,
        definition=item.definition,
        kind=kind,
        level=level,
        source=f"Industry pack: {pack.name}{where}",
        sources=[pack_source(pack, f"{kind} driver"), *found],
    )


def _kpi(c: Corpus, pack: Pack, item: PackItem) -> Kpi:
    found = company_evidence(c, item.keywords, ("mdna", "business"))
    return Kpi(
        name=item.name,
        definition=item.definition,
        unit=item.unit,
        why=item.why,
        level="company" if found else "industry",
        source=f"Industry pack: {pack.name}" + (f"; company: {found[0].locator}" if found else ""),
        sources=[pack_source(pack, "KPI"), *found],
    )


def sensitivity(n: int) -> str:
    level = "High" if n >= 6 else "Medium" if n >= 3 else "Low"
    return f"{level}: named {n} time{'s' if n != 1 else ''} in Item 1A Risk Factors"


def suggest_items(c: Corpus, pack: Pack, have: dict[str, set[str]]) -> list[Proposal]:
    out: list[Proposal] = []
    for kind, items in (("revenue", pack.revenue_drivers), ("cost", pack.cost_drivers)):
        for it in items:
            if it.name.lower() in have["driver_tree"]:
                continue
            d = _driver(c, pack, it, kind)
            rationale = f"{kind.title()} driver for {pack.name}" + (
                "; the company's own filings use it." if d.level == "company" else "."
            )
            out.append(proposal("driver_tree[]", d, rationale, ClaimType.ANALYST_ASSUMPTION, 0.7))
    for it in pack.kpis:
        if it.name.lower() in have["kpis"]:
            continue
        k = _kpi(c, pack, it)
        out.append(proposal("kpis[]", k, f"KPI to track: {it.why}", ClaimType.ANALYST_ASSUMPTION, 0.7))

    risk = c.parts.get("risk", "")
    for it in (*pack.external, *EXTERNAL_SCAN):
        if it.name.lower() in have["external_factors"]:
            continue
        n = count_mentions(risk, list(it.keywords))
        check = evidence_check(it.name, it.keywords)  # the cited sentence must be about the factor
        quote = find_sentence(risk, list(it.keywords), ok=check)
        in_pack = it in pack.external
        if not quote and not in_pack:
            continue
        sources = ([pack_source(pack, "industry external factor")] if in_pack else []) + (
            [filing_source(c, "risk", quote)] if quote else []
        )
        sources += [
            doc_source(d, q)
            for d in c.docs
            if (q := find_sentence(doc_sentences(d), list(it.keywords), ok=check))
        ]
        f = ExternalFactor(
            factor=it.name,
            category=it.category,
            direction=it.direction,
            sensitivity=sensitivity(n) if risk else "Industry-level (pack); 10-K not read",
            sources=sources,
        )
        claim = ClaimType.REPORTED_FACT if quote else ClaimType.ANALYST_ASSUMPTION
        out.append(proposal("external_factors[]", f, it.definition, claim, 0.6 if quote else 0.4))
        have["external_factors"].add(it.name.lower())

    for it in INTERNAL_SCAN:
        if it.name.lower() in have["internal_factors"]:
            continue
        sources = []
        check = evidence_check(it.name, it.keywords)
        for part in ("business", "mdna", "risk"):
            q = find_sentence(c.parts.get(part, ""), list(it.keywords), prefer_numbers=True, ok=check)
            if q:
                sources.append(filing_source(c, part, q))
                break
        sources += [
            doc_source(d, q)
            for d in c.docs
            if (q := find_sentence(doc_sentences(d), list(it.keywords), ok=check))
        ]
        if not sources:
            continue
        f2 = InternalFactor(
            factor=it.name, category=it.category, detail=sources[0].quote[:300], sources=sources
        )
        out.append(proposal("internal_factors[]", f2, it.definition, sources[0].claim_type, 0.6))
    return out


# ------------------------------------------------------------------ research reports
def suggest_from_research(
    c: Corpus, pack: Pack, have: dict[str, set[str]], notes: list[str]
) -> list[Proposal]:
    """Drivers, KPIs and talking points from the sell-side and industry reports the analyst added."""
    skip = pack_names(pack) | have["driver_tree"] | have["kpis"]
    skip |= have["external_factors"] | have["internal_factors"]
    found = analyze(c.docs, pack, skip)
    if not found.reports:
        if c.docs:
            notes.append(
                "None of your inputs reads as a sell-side or industry report. Add reports with type "
                "'Sell-side report' or 'Industry report' to get their drivers, KPIs and talking points."
            )
        return []
    claim = ClaimType.ANALYST_JUDGMENT
    out = [proposal("driver_tree[]", d, found.rationale[d.name], claim, 0.6) for d in found.drivers]
    out += [proposal("kpis[]", k, found.rationale[k.name], claim, 0.6) for k in found.kpis]
    out += [proposal("external_factors[]", f, found.rationale[f.factor], claim, 0.5) for f in found.external]
    out += [proposal("internal_factors[]", g, found.rationale[g.factor], claim, 0.5) for g in found.internal]
    notes.append(
        f"Read {len(found.reports)} research report(s): {len(found.drivers)} driver(s), "
        f"{len(found.kpis)} KPI(s) and {len(found.external) + len(found.internal)} talking point(s) "
        "suggested from them."
    )
    return out


# ------------------------------------------------------------------ agent
def _names(payload: dict[str, Any], key: str, field_name: str) -> set[str]:
    return {str(x.get(field_name, "")).lower() for x in payload.get(key) or [] if isinstance(x, dict)}


def build_corpus(
    client: SecClient | None,
    brief: dict[str, Any],
    user_inputs: list[dict[str, Any]],
    fetch_urls: bool = True,
) -> tuple[Corpus, CompanyProfile | None, list[str]]:
    notes: list[str] = []
    company = brief.get("company") or {}
    c = Corpus(company=company.get("name") or company.get("ticker") or "", cik=company.get("cik") or "")
    if company.get("ticker"):
        c.tickers.append(str(company["ticker"]).upper())
    profile = None
    query = company.get("cik") or company.get("ticker") or company.get("name")
    if client is not None and query:
        try:
            profile = lookup(client, str(query))
        except SecError as exc:
            notes.append(f"EDGAR lookup failed: {exc}")
    if profile:
        c.company, c.cik = profile.name or c.company, profile.cik
        c.tickers += [t.upper() for t in profile.tickers if t.upper() not in c.tickers]
        tenk = profile.latest("10-K", "20-F", "40-F")
        if tenk:
            c.filing_url, c.accession, c.filing_date = tenk.url, tenk.accession, tenk.filed
            c.filing_ref = f"{tenk.form} filed {tenk.filed}"
            try:
                text = filing_text(client, tenk.url, f"doc_{tenk.accession}")  # type: ignore[arg-type]
                c.parts = sections(text)
                if not c.parts.get("business"):
                    notes.append(
                        "Could not find Item 1 in the 10-K text; peers and drivers use your inputs "
                        "and the pack."
                    )
            except SecError as exc:
                notes.append(
                    f"Could not read the 10-K text ({exc}). Set ERW_SEC_USER_AGENT in .env to your name and "
                    "email so SEC serves filing documents; until then suggestions use the industry pack and "
                    "your own documents."
                )
        else:
            notes.append("No 10-K on EDGAR for this company (foreign filers use 20-F/40-F).")
    elif query:
        notes.append("Company not found on EDGAR; using your own documents and the generic pack.")
    c.docs = user_documents(user_inputs, fetch=fetch_urls)
    if not c.docs:
        notes.append(
            "Tip: add earnings-call transcripts, analyst reports or URLs under Add inputs; the agent reads "
            "them for peers, drivers and factors. Licensed transcripts and research are used only if you "
            "add them."
        )
    return c, profile, notes


def screened_docs(c: Corpus) -> list[UserDoc]:
    """Every input through the document screen (:mod:`erw.services.doc_screen`): only sentences about the
    company that are its facts, guidance or a broker's view of it back a driver, KPI or factor. Documents
    from the run's store come screened; pasted text and fetched pages are screened here."""
    from dataclasses import replace

    from erw.ingest.company_identity import from_names

    ident = from_names(c.company, c.tickers[0] if c.tickers else "")
    if len(c.tickers) > 1:
        ident = replace(ident, tickers=tuple(c.tickers))
    out = []
    for d in c.docs:
        if d.usable is None:
            pages = d.pages or ((0, d.text),)
            store = d.store_type or {"earnings_call": "earnings_call"}.get(d.doc_type, "")
            screen = screen_for(ident, "sector" if d.scope == "sector" else "company", store, d.text)
            if screen.scope != "sector" and screen.many_companies and store not in ("earnings_call",):
                # pasted text that covers several companies (their tickers): read as a note on many
                screen = screen_for(ident, "sector", store, d.text)
            kept, _left = usable_sentences(screen, pages)
            d = replace(d, usable=tuple(s for _p, s in kept))
        out.append(d)
    return out


class ResearchAgent:
    agent_id = "stage2-research"
    stage = StageId.BUSINESS

    def __init__(self, client: SecClient | None = None, fetch_urls: bool = True) -> None:
        self.client = client
        self.fetch_urls = fetch_urls

    def run(self, ctx: AgentContext) -> AgentResult:
        brief = ctx.input.effective().get("brief", {})
        client = self.client
        if client is None:
            try:
                client = default_client()
            except Exception:  # noqa: BLE001 - no client means pack-only suggestions
                client = None
        user_inputs = [u.model_dump(mode="json") for u in ctx.input.user_inputs]
        c, profile, notes = build_corpus(client, brief, user_inputs, self.fetch_urls)
        try:  # documents uploaded to the run (any stage) are read here too
            from erw.services.research_docs import user_docs

            stored = user_docs(ctx.run_id)
        except Exception:  # noqa: BLE001 - the store is optional
            stored = []
        if stored:
            c.docs = [*c.docs, *stored]
            notes = [n for n in notes if not n.startswith("Tip: add earnings-call")]
        c.docs = screened_docs(c)
        payload = ctx.current_payload or {}
        pack = (
            pack_by_id(payload["industry_pack_id"])
            if payload.get("industry_pack_id")
            else pack_for_sic(profile.sic if profile else "")
        )
        props: list[Proposal] = []
        if not payload.get("industry_pack_id"):
            props.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="industry_pack_id",
                    proposed_value=pack.pack_id,
                    rationale=f"Industry pack '{pack.name}' from SIC {profile.sic if profile else 'unknown'}"
                    + (f" ({profile.sic_description})" if profile and profile.sic_description else ""),
                    evidence=[Evidence(source_type="sec_submissions", ref=c.cik, locator="SIC code")]
                    if profile
                    else [],
                    claim_type=ClaimType.ANALYST_ASSUMPTION,
                    confidence=0.7,
                )
            )
        have = {
            "peers": {t.upper() for t in _names(payload, "peers", "ticker")},
            "driver_tree": _names(payload, "driver_tree", "name"),
            "kpis": _names(payload, "kpis", "name"),
            "external_factors": _names(payload, "external_factors", "factor"),
            "internal_factors": _names(payload, "internal_factors", "factor"),
        }
        call_scan: dict[str, Any] | None = None
        try:  # the five-year earnings-call competitor scan, when it has run (no network here)
            from erw.services import competitor_scan

            ticker = next((t for t in c.tickers if t), "") if competitor_scan.enabled() else ""
            call_scan = competitor_scan.cached(ticker) if ticker else None
            if call_scan is None and ticker:
                notes += competitor_scan.stage2_notes(None, competitor_scan.state(ticker))
        except Exception:  # noqa: BLE001 - the scan is optional
            call_scan = None
        fit = (payload.get("industry_fit") or {}).get("modules") or []
        fit_packs = [pack_by_id(str(m.get("module_id") or "")) for m in fit if isinstance(m, dict)]
        more = tuple(dict.fromkeys(p for p in fit_packs if p.pack_id != pack.pack_id and p.sample_peers))
        props += suggest_peers(
            client,
            c,
            pack,
            {t.upper() for t in have["peers"] if t},
            existing=payload.get("peers") or [],
            notes=notes,
            more_packs=more,
            call_scan=call_scan,
        )
        props += suggest_items(c, pack, have)
        props += suggest_from_research(c, pack, have, notes)
        if LLM_EXTRACTOR is not None:
            props += LLM_EXTRACTOR("\n\n".join(c.parts.values()), c.company)
        return AgentResult(props, notes, pack.pack_id)

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        result = self.run(ctx)
        ctx.notes.extend(result.notes)  # the agent panel's run history shows them too
        return result.proposals


class CompositeBusinessAgent:
    """Stage 2's registered agent: the EDGAR profile agent plus the research agent."""

    agent_id = "stage2"
    stage = StageId.BUSINESS

    def __init__(self, *agents: Any) -> None:
        self.agents = agents

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        out: list[Proposal] = []
        for a in self.agents:
            out += a.propose(ctx)
        return out


def _register() -> None:
    from erw.agents.base import AGENTS

    profile_agent = AGENTS.get(StageId.BUSINESS)
    agents = [a for a in (profile_agent,) if a is not None and not isinstance(a, CompositeBusinessAgent)]
    register(CompositeBusinessAgent(*agents, ResearchAgent()))


_register()
