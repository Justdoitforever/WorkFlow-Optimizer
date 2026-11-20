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

from erw.agents.base import AgentContext, register
from erw.agents.stage2_packs import EXTERNAL_SCAN, INTERNAL_SCAN, Pack, PackItem, pack_by_id, pack_for_sic
from erw.agents.stage2_reports import analyze, pack_names
from erw.agents.stage2_sources import (
    LOCATORS,
    UserDoc,
    clauses,
    count_mentions,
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
from erw.ingest.company import CompanyProfile, lookup
from erw.ingest.sec import SecClient, SecError, default_client

# Hook: callable(text, company_name) -> list[Proposal]. None = deterministic extraction only.
LLM_EXTRACTOR: Callable[[str, str], list[Proposal]] | None = None

MAX_PEERS = 15
MAX_CANDIDATES = 30
STOP = {
    # technology words and acronyms that happen to be tickers ("IP" = International Paper)
    "ip",
    "api",
    "apis",
    "soc",
    "socs",
    "dpu",
    "dpus",
    "nic",
    "nics",
    "ssd",
    "pc",
    "pcs",
    "os",
    "it",
    "ar",
    "vr",
    "infiniband",
    "ethernet",
    "fibre",
    "channel",
    "arm-based",
    "x86",
    "patents",
    "proprietary",
    "rights",
    "trademarks",
    "license",
    "licenses",
    "edge",
    "networking",
    "solutions",
    "platforms",
    "devices",
    "a",
    "an",
    "and",
    "as",
    "at",
    "by",
    "for",
    "from",
    "in",
    "into",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
    # question words and speaker labels that start transcript lines
    "how",
    "what",
    "why",
    "when",
    "where",
    "who",
    "which",
    "can",
    "could",
    "would",
    "will",
    "do",
    "does",
    "did",
    "is",
    "are",
    "so",
    "but",
    "if",
    "then",
    "now",
    "next",
    "ceo",
    "cfo",
    "coo",
    "cto",
    "ir",
    "operator",
    "moderator",
    "speaker",
    "participant",
    "host",
    "our",
    "we",
    "us",
    "these",
    "those",
    "this",
    "that",
    "they",
    "their",
    "some",
    "many",
    "other",
    "others",
    "such",
    "certain",
    "including",
    "include",
    "includes",
    "also",
    "while",
    "although",
    "however",
    "in addition",
    "competition",
    "competitors",
    "competitor",
    "company",
    "companies",
    "inc",
    "inc.",
    "corp",
    "corp.",
    "corporation",
    "ltd",
    "llc",
    "plc",
    "co",
    "co.",
    "item",
    "part",
    "table",
    "contents",
    "united",
    "states",
    "u.s.",
    "china",
    "europe",
    "asia",
    "taiwan",
    "japan",
    "korea",
    "india",
    "america",
    "north",
    "south",
    "data",
    "center",
    "centers",
    "cloud",
    "ai",
    "gpu",
    "gpus",
    "cpu",
    "cpus",
    "asic",
    "asics",
    "fpga",
    "software",
    "hardware",
    "systems",
    "products",
    "services",
    "markets",
    "market",
    "industry",
    "customers",
    "question",
    "analyst",
    "thank",
    "thanks",
    "yes",
    "okay",
    "good",
    "great",
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "first",
    "second",
    "third",
    "fourth",
    "fiscal",
    "quarter",
    "year",
    "annual",
    "report",
    "form",
    "sec",
}
PEER_CUES = (
    "compet",
    "peer",
    "rival",
    "versus",
    " vs",
    "comparable",
    "market share",
    "alternative",
    "share gain",
)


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
def candidate_names(text: str) -> list[str]:
    """Capitalised names (and tickers) in ``text``: 'Advanced Micro Devices', 'AMD', 'Alphabet'."""
    found: list[str] = []
    for m in re.finditer(
        r"\b[A-Z][A-Za-z0-9&'\-]*(?:\.(?=\s|,|$))?(?:\s+(?:&\s+)?[A-Z][A-Za-z0-9&'\-]*)*", text
    ):
        name = re.sub(r"\s+(Inc|Corp|Corporation|Ltd|LLC|plc|Co)\.?$", "", m.group(0).strip(" .,'"))
        words = name.split()
        while words and words[0].lower() in STOP:
            words = words[1:]
        name = " ".join(words)
        if len(name) < 2 or name.lower() in STOP or all(w.lower() in STOP for w in words):
            continue
        if name not in found:
            found.append(name)
    return found


# A supplier or customer is not a valuation peer: comps should share the business model and economics.
# These phrases, near a name, say how the company relates to it ("TSMC, our foundry partner").
SUPPLY_CHAIN = re.compile(
    r"\bour\s+(?:[\w\-]+\s+){0,2}(?:suppliers?|foundr(?:y|ies)|vendors?|(?:contract\s+)?manufacturers?"
    r"|partners?|customers?|clients?|distributors?|landlords?)\b"
    r"|\b(?:we|the\s+company)\s+(?:rely|relies|depend|depends)\s+on\b"
    r"|\b(?:manufactured|fabricated|supplied|produced|packaged|assembled)\s+(?:\w+\s+)?by\b"
    r"|\b(?:purchase[sd]?|buys?|bought|sourced?|sources)\s+(?:[\w\-]+\s+){0,4}from\b"
    r"|\bfoundr(?:y|ies)\b|\bsupplier\s+(?:to|for|of)\s+(?:us|our)\b|\bcustomers?\s+(?:such\s+as|like|including)\b",
    re.I,
)
COMPETE = re.compile(r"\bcompet\w*|\brivals?\b", re.I)


def supply_chain_role(sentence: str, cand: str, span: int = 60) -> bool:
    """Whether ``sentence`` describes ``cand`` as a supplier or customer rather than a competitor.

    Looks ``span`` characters either side of the name. A name the text also calls a competitor
    ("customers such as Microsoft also compete with us") stays a peer.
    """
    i = sentence.find(cand)
    if i < 0:
        return False
    window = sentence[max(0, i - span) : i] + " " + sentence[i + len(cand) : i + len(cand) + span]
    return bool(SUPPLY_CHAIN.search(window)) and not COMPETE.search(window)


def cue_sentences(text: str) -> list[str]:
    return [s for s in clauses(text) if any(c in s.lower() for c in PEER_CUES)]


@dataclass
class PeerHit:
    ticker: str
    name: str
    sources: list[SourceRef] = field(default_factory=list)


NAME_SUFFIXES = {
    "inc",
    "corp",
    "corporation",
    "co",
    "com",
    "company",
    "ltd",
    "llc",
    "plc",
    "holdings",
    "group",
    "the",
    "sa",
    "ag",
    "nv",
}


def _words(text: str) -> list[str]:
    return [w for w in (re.sub(r"[^a-z0-9&]", "", x) for x in text.lower().split()) if w]


def common_words(*texts: str) -> set[str]:
    """Words the text also uses in lower case ("new", "consumers"): ordinary words, not names."""
    return {w for t in texts for w in re.findall(r"\b[a-z][a-z'\-]+\b", t)}


def name_matches(cand: str, name: str, ticker: str, common: AbstractSet[str] = frozenset()) -> bool:
    """Whether ``cand`` (a capitalised phrase from the text) names the company ``name`` / ``ticker``.

    * A ticker only counts when written in capitals ("AMD"), so "Sam" (Sam's Club) is not SAM.
    * The whole first word must match ("How" must not match "Howmet").
    * If that word is an ordinary word the text also uses in lower case ("New competitors",
      "Consumers may..."), the candidate must name the company fully: every word of a multi-word
      candidate is in the name, or a one-word candidate is the whole name less "Inc", "Corp" etc.
    """
    if cand.isupper() and ticker.upper() == cand:
        return True
    cw, nw = _words(cand), _words(name)
    if not cw or not nw or len(cw[0]) < 3 or cw[0] != nw[0]:
        return False
    if cw[0] not in common:
        return True
    if len(cw) > 1:
        return set(cw) <= set(nw)
    return cw == [w for w in nw if w not in NAME_SUFFIXES]


def resolve_peer(
    client: SecClient,
    cand: str,
    self_cik: str,
    common: AbstractSet[str] = frozenset(),
) -> tuple[str, str] | None:
    try:
        matches = client.search(cand)
    except SecError:
        return None
    for m in matches[:5]:
        if not m.ticker or m.cik == self_cik:
            continue
        if name_matches(cand, m.name, m.ticker, common):
            return m.ticker.upper(), m.name
    return None


def suggest_peers(client: SecClient | None, c: Corpus, pack: Pack, have: set[str]) -> list[Proposal]:
    hits: dict[str, PeerHit] = {}
    passages: list[tuple[str, Callable[[str], SourceRef]]] = []
    comp = c.parts.get("competition", "")
    for s in clauses(comp):
        passages.append((s, partial(filing_source, c, "competition")))
    for doc in c.docs:
        for s in cue_sentences(doc.text):
            passages.append((s, partial(doc_source, doc)))
    own = {t.upper() for t in c.tickers}
    common = common_words(*c.parts.values(), *(d.text for d in c.docs))
    if client is not None:
        seen: dict[str, tuple[str, str] | None] = {}
        for sentence, make in passages:
            for cand in candidate_names(sentence):
                if cand.lower() in (c.company.lower(), *c.company.lower().split()[:1]):
                    continue
                if supply_chain_role(sentence, cand):
                    continue  # a supplier or customer here, not a comparable company
                if cand not in seen:
                    if len(seen) >= MAX_CANDIDATES:
                        continue
                    seen[cand] = resolve_peer(client, cand, c.cik, common)
                res = seen[cand]
                if res is None or res[0] in have or res[0] in own:
                    continue
                hit = hits.setdefault(res[0], PeerHit(res[0], res[1]))
                if not any(src.quote == sentence for src in hit.sources):
                    hit.sources.append(make(sentence))
    ranked = sorted(hits.values(), key=lambda h: (-len(h.sources), h.ticker))[:MAX_PEERS]
    out = []
    for h in ranked:
        kinds = sorted({s.source_type for s in h.sources})
        where = ", ".join({"10-K": "the 10-K competition section"}.get(k, k.replace("_", " ")) for k in kinds)
        peer = Peer(
            ticker=h.ticker,
            name=h.name,
            origin="suggested",
            reason=f"Named as a competitor in {where}.",
            sources=h.sources,
        )
        claim = ClaimType.REPORTED_FACT if "10-K" in kinds else doc_claim_for(h.sources)
        out.append(proposal("peers[]", peer, peer.reason, claim, 0.8 if "10-K" in kinds else 0.6))
    if not out:
        for t in pack.sample_peers:
            if t in have or t in own:
                continue
            peer = Peer(
                ticker=t,
                origin="suggested",
                reason=f"Typical peer in the {pack.name} industry pack.",
                sources=[pack_source(pack, "Starter peer list")],
            )
            out.append(proposal("peers[]", peer, peer.reason, ClaimType.ANALYST_ASSUMPTION, 0.4))
    return out


def doc_claim_for(sources: list[SourceRef]) -> ClaimType:
    return sources[0].claim_type if sources else ClaimType.AI_GENERATED


# ------------------------------------------------------------------ drivers, KPIs, factors
def company_evidence(c: Corpus, keywords: tuple[str, ...], parts: tuple[str, ...]) -> list[SourceRef]:
    refs = []
    for part in parts:
        q = find_sentence(c.parts.get(part, ""), list(keywords), prefer_numbers=True)
        if q:
            refs.append(filing_source(c, part, q))
            break
    for doc in c.docs:
        q = find_sentence(doc.text, list(keywords), prefer_numbers=True)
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
        quote = find_sentence(risk, list(it.keywords))
        in_pack = it in pack.external
        if not quote and not in_pack:
            continue
        sources = ([pack_source(pack, "industry external factor")] if in_pack else []) + (
            [filing_source(c, "risk", quote)] if quote else []
        )
        sources += [doc_source(d, q) for d in c.docs if (q := find_sentence(d.text, list(it.keywords)))]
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
        for part in ("business", "mdna", "risk"):
            q = find_sentence(c.parts.get(part, ""), list(it.keywords), prefer_numbers=True)
            if q:
                sources.append(filing_source(c, part, q))
                break
        sources += [doc_source(d, q) for d in c.docs if (q := find_sentence(d.text, list(it.keywords)))]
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
        props += suggest_peers(client, c, pack, {t.upper() for t in have["peers"]})
        props += suggest_items(c, pack, have)
        props += suggest_from_research(c, pack, have, notes)
        if LLM_EXTRACTOR is not None:
            props += LLM_EXTRACTOR("\n\n".join(c.parts.values()), c.company)
        return AgentResult(props, notes, pack.pack_id)

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        return self.run(ctx).proposals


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
