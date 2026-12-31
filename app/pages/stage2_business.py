"""Stage 2 work area: peer set, revenue & cost drivers, KPIs, external & internal factors.

Each section has an **Items** tab (accepted items, plus agent suggestions waiting for Accept / Reject)
and a **Sources** tab listing every source behind those items. A source entry offers:

* **Open original**: the filing or web page, scrolled to the quoted passage where the browser supports
  text fragments; for the analyst's own pasted documents, the passage itself;
* **Show in app**: switches to Items and highlights the exact peer, driver, KPI or factor it supports.

Suggestions come from ``erw.agents.stage2_research`` (latest 10-K on SEC EDGAR, the analyst's own
inputs, the industry pack) as proposals; nothing is approved automatically. The "Research reports & other
inputs" card sits directly under the peer set: sell-side and industry reports added there are read by
``erw.agents.stage2_reports`` for the drivers, KPIs and talking points behind their valuations, which are
suggested into the sections below it. Accept, reject, add and
remove save the Stage 2 draft straight away; Approve stays on the review-gate bar.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, MATCH, ClientsideFunction, Input, Output, State, ctx, dcc, html, no_update

from app.components import agent_panel, delta, terminal_panel
from app.components.industry_fit import fit_card
from app.components.stage_panel import gate_view, inputs_card, pid
from app.services import workflow
from erw.agents import stage2_research  # noqa: F401  (registers the Stage 2 research agent)
from erw.agents.base import AgentContext
from erw.agents.stage2_esg import EsgAgent
from erw.agents.stage2_peers import stored_tier, usable_for_multiples
from erw.agents.stage2_research import ResearchAgent
from erw.agents.stage2_sources import text_fragment_url
from erw.domain.models import ClaimType, Decision, ReasonCode, StageId
from erw.domain.stages.stage2_business import PILLAR_NAMES, Peer, SourceRef, peer_note
from erw.ingest.doc_formats import ACCEPT as DOC_ACCEPT
from erw.services import WorkflowError, peer_data

STAGE = StageId.BUSINESS
P = "s2"

# section key -> (title, icon, payload lists, name field, hint)
SECTIONS: dict[str, tuple[str, str, tuple[str, ...], str]] = {
    "peers": (
        "Peer set",
        "bi-people",
        ("peers",),
        "In order of who names them: the company's management first (10-K competition section, risk "
        "factors, earnings calls), then the broker reports you add (more brokers and newer reports "
        "first), then the industry pack's generic list, only to fill gaps. Each peer says whether it is "
        "a business competitor or a valuation comp. Add your own below by ticker or name: a public company's "
        "financials are loaded from SEC EDGAR; a private or foreign one is kept as a named competitor.",
    ),
    "drivers": (
        "Revenue & cost drivers",
        "bi-diagram-3",
        ("driver_tree",),
        "Industry-level drivers from the industry pack, marked company-level where the company's own "
        "filings use them, plus the drivers your research reports build their estimates on.",
    ),
    "kpis": (
        "KPIs to track",
        "bi-speedometer2",
        ("kpis",),
        "What to monitor each quarter, with the unit and why it matters; research reports add the metrics "
        "they value the stock on.",
    ),
    "factors": (
        "External & internal factors",
        "bi-globe2",
        ("external_factors", "internal_factors"),
        "External: from Item 1A Risk Factors and the pack, with how often the 10-K names them. Internal: "
        "strategy, capacity, concentration, management, capital allocation. Research talking points "
        "(thesis, risks, catalysts) are filed under the factor they are about.",
    ),
    "esg": (
        "ESG & governance",
        "bi-shield-check",
        ("esg_items",),
        "Facts from the company's own filings, each labelled E, S or G: the board, pay and ownership "
        "(proxy statement), the say-on-pay vote (8-K Item 5.07), pay versus performance (XBRL), headcount, "
        "the auditor, cybersecurity oversight, legal proceedings and the ESG topics the industry library "
        "holds material for this industry (10-K). Topics not material for the industry are left out; the "
        "agent's notes list them.",
    ),
}
LIST_SECTION = {lst: sec for sec, (_, _, lists, _) in SECTIONS.items() for lst in lists}
SOURCE_LABEL = {
    "10-K": "10-K",
    "earnings_call": "Earnings call",
    "analyst_report": "Sell-side report",
    "industry_report": "Industry report",
    "user_upload": "Your document",
    "url": "Web page",
    "industry_pack": "Industry pack",
    "analyst": "You",
    "DEF 14A": "Proxy statement",
    "8-K": "8-K",
    "xbrl": "XBRL",
    "public_data": "Public data",
}
CLAIM_SHORT = {
    ClaimType.REPORTED_FACT.value: "Fact",
    ClaimType.GUIDANCE.value: "Guidance",
    ClaimType.CONSENSUS.value: "Consensus",
    ClaimType.ANALYST_ASSUMPTION.value: "Assumption",
    ClaimType.ANALYST_JUDGMENT.value: "Judgment",
    ClaimType.AI_GENERATED.value: "AI draft",
}


def sid(name: str) -> str:
    return f"{P}-{name}"


def _open_url(s: dict[str, Any]) -> str:
    """Original source link; jumps to the quoted passage only when the quote is text from that page."""
    url = s.get("url", "")
    if s.get("source_type") in ("analyst", "industry_pack"):
        return url
    return text_fragment_url(url, s.get("quote", ""))


# ------------------------------------------------------------------ pure helpers (tested)
def item_name(lst: str, item: dict[str, Any]) -> str:
    if lst == "peers":
        if not item.get("ticker"):
            return str(item.get("name") or "")  # a private or unlisted competitor has no ticker
        return f"{item.get('ticker', '')} {('· ' + item['name']) if item.get('name') else ''}".strip()
    return str(item.get("factor") or item.get("name") or "")


# Peer order on the page: who names the peer decides (management, then analysts, then the pack).
PEER_ORDER = {"management": 0, "analyst": 1, "document": 2, "user": 2, "sub_industry": 3, "pack": 4}
TIER_BADGE = {
    "management": ("Management", "erw-s2-tier-mgmt"),
    "analyst": ("Analysts", "erw-s2-tier-analyst"),
    "document": ("Your document", "erw-s2-tier-analyst"),
    "user": ("Your pick", ""),
    "sub_industry": ("Sub-industry", "erw-s2-tier-pack"),
    "pack": ("Pack only", "erw-s2-tier-pack"),
}
UNNAMED_TIERS = ("sub_industry", "pack")  # from the industry library, named by no source read
RELATION_BADGE = {
    "competitor": "Business competitor",
    "valuation_comp": "Valuation comp",
    "both": "Competitor & valuation comp",
}
FEW_PEERS_OK = (
    "Stage 2 can be approved with any number of peers, including none: competitors may be private. "
    "Stage 5 takes a peer median only from 3 or more public peers."
)
PACK_ONLY_NOTE = (
    "Pack only: from the industry pack's generic list, not named by management or by an analyst in any "
    "source read. Remove it if it does not fit, or press Suggest from sources to check who names it."
)


def peer_sort_key(e: dict[str, Any]) -> tuple[int, int, int]:
    item = e["item"]
    return (
        0 if e["status"] == "accepted" else 1,
        PEER_ORDER.get(stored_tier(item), 2),
        int(item.get("priority") or 0),
    )


def _peer_key(item: dict[str, Any]) -> str:
    ticker = str(item.get("ticker") or "").strip().upper()
    return ticker or "name:" + str(item.get("name") or "").strip().lower()


def merge_duplicate_peers(payload: dict[str, Any]) -> dict[str, Any]:
    """One entry per company: when an accepted suggestion names a peer that was already in the set from
    the pack only, the newer entry (with its evidence) replaces the pack-only one."""
    peers = [p for p in payload.get("peers") or [] if isinstance(p, dict)]
    last = {_peer_key(p): i for i, p in enumerate(peers)}
    keep = [
        p
        for i, p in enumerate(peers)
        if last[_peer_key(p)] == i
        or stored_tier(p) not in UNNAMED_TIERS
        or stored_tier(peers[last[_peer_key(p)]]) in UNNAMED_TIERS
    ]
    return payload if len(keep) == len(peers) else {**payload, "peers": keep}


def use_in_comps(payload: dict[str, Any], item_id: str) -> dict[str, Any]:
    """The analyst puts a context-only peer back into the valuation comps (their override, kept)."""
    peers = [
        {**p, "context_only": False, "quality_override": True}
        if isinstance(p, dict) and p.get("item_id") == item_id
        else p
        for p in payload.get("peers") or []
    ]
    return {**payload, "peers": peers}


def stale_pack_proposals(proposals: list[dict[str, Any]]) -> list[str]:
    """Pending peer suggestions the research agent took from the pack's generic list: a new Suggest
    replaces them. Another agent's pack peers (the industry fit's peers for a segment) are left alone."""
    return [
        p["proposal_id"]
        for p in proposals
        if p.get("decision") is None
        and p.get("agent_id") == ResearchAgent.agent_id
        and _list_of(p.get("target_path", "")) == "peers"
        and isinstance(p.get("proposed_value"), dict)
        and stored_tier(p["proposed_value"]) in UNNAMED_TIERS
    ]


def _list_of(target_path: str) -> str:
    return target_path.removesuffix("[]")


def section_entries(
    payload: dict[str, Any], proposals: list[dict[str, Any]], sec: str
) -> list[dict[str, Any]]:
    """Accepted items and pending suggestions of one section, each with list key and status."""
    out = []
    for lst in SECTIONS[sec][2]:
        for item in payload.get(lst) or []:
            if isinstance(item, dict):
                out.append({"list": lst, "item": item, "status": "accepted", "proposal_id": ""})
    for p in proposals:
        lst = _list_of(p.get("target_path", ""))
        if (
            p.get("decision") is None
            and LIST_SECTION.get(lst) == sec
            and isinstance(p.get("proposed_value"), dict)
        ):
            out.append(
                {
                    "list": lst,
                    "item": p["proposed_value"],
                    "status": "pending",
                    "proposal_id": p["proposal_id"],
                    "rationale": p.get("rationale", ""),
                }
            )
    if sec == "peers":
        out.sort(key=peer_sort_key)  # stable: equal peers keep the order they were added in
    return out


def sources_index(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Unique sources of a section, each with the items it supports (lineage per item)."""
    index: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for e in entries:
        for s in e["item"].get("sources") or []:
            key = (s.get("url", ""), s.get("ref", ""), s.get("locator", ""), s.get("quote", ""))
            entry = index.setdefault(key, {"source": s, "items": []})
            entry["items"].append(
                {
                    "item_id": e["item"].get("item_id", ""),
                    "name": item_name(e["list"], e["item"]),
                    "status": e["status"],
                }
            )
    return sorted(
        index.values(),
        key=lambda x: (
            x["source"].get("source_type") != "10-K",
            x["source"].get("source_type", ""),
            x["source"].get("locator", ""),
        ),
    )


def remove_item(payload: dict[str, Any], item_id: str) -> dict[str, Any]:
    out = dict(payload)
    for lst in LIST_SECTION:
        if isinstance(out.get(lst), list):
            out[lst] = [x for x in out[lst] if not (isinstance(x, dict) and x.get("item_id") == item_id)]
    return out


def add_peer(
    payload: dict[str, Any], ticker: str, name: str, reason: str, sec_url: str = ""
) -> dict[str, Any]:
    """Add a listed company by its ticker (no lookup). The page uses ``add_found``."""
    ticker = ticker.strip().upper()
    if not ticker:
        raise WorkflowError("Enter a ticker to add a comparable.")
    return add_found(payload, peer_data.Lookup(ticker, peer_data.DATA, name.strip(), ticker), reason, sec_url)


def add_found(
    payload: dict[str, Any], found: peer_data.Lookup, reason: str = "", sec_url: str = ""
) -> dict[str, Any]:
    """Add the company ``found`` (``erw.services.peer_data.lookup``) to the peer set. A company with SEC
    financials goes in by its ticker. One without (private, listed only abroad, or not recognized) is
    kept by name as a business competitor: no ticker, ``listed`` False, so Stage 5 leaves it out of
    the multiples."""
    usable = found.usable and bool(found.ticker)
    ticker = found.ticker.upper() if usable else ""
    name = found.name.strip() or ("" if usable else found.query)
    for p in payload.get("peers") or []:
        if not isinstance(p, dict):
            continue
        same_company = bool(found.cik) and str(p.get("cik") or "") == found.cik
        same_ticker = bool(ticker) and str(p.get("ticker") or "").upper() == ticker
        same_name = not ticker and not p.get("ticker") and _peer_key(p) == "name:" + name.lower()
        if same_company or same_ticker or same_name:
            was = item_name("peers", p)
            raise WorkflowError(
                f"{ticker or name} is already in the peer set"
                + (f" as {was} (the same company)." if same_company and not same_ticker else ".")
            )
    if not sec_url and found.cik:
        sec_url = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={found.cik}"
    src = SourceRef(
        source_type="analyst",
        title="Added by you",
        url=sec_url,
        ref=ticker or name,
        locator="Your peer choice",
        quote=reason.strip() or "Comparable chosen by the analyst.",
        claim_type=ClaimType.ANALYST_JUDGMENT,
    )
    from erw.services import peer_quality

    # the same filter as for suggested peers, from the ticker and name alone (no request): the analyst sees
    # the reason on the row and can press Use in comps
    why = "; ".join(peer_quality.listing_reasons(ticker, name)) if usable else ""
    peer = Peer(
        ticker=ticker,
        name=name,
        reason=reason.strip() or "Chosen by the analyst.",
        origin="user",
        sources=[src],
        listed=usable,
        relation="" if usable else "competitor",
        cik=found.cik,
        recognition=found.recognition if found.note else "",
        recognition_note=found.note,
        context_only=bool(why),
        context_reason=why,
    )
    return {**payload, "peers": [*(payload.get("peers") or []), peer.model_dump(mode="json")]}


def dedupe_new(proposals: list[Any], existing: list[dict[str, Any]]) -> list[Any]:
    """Drop new proposals that repeat a pending one (same list and item name)."""
    seen = {
        (
            _list_of(p.get("target_path", "")),
            item_name(_list_of(p.get("target_path", "")), p.get("proposed_value") or {})
            if isinstance(p.get("proposed_value"), dict)
            else str(p.get("proposed_value")),
        )
        for p in existing
        if p.get("decision") is None
    }
    out = []
    for p in proposals:
        lst = _list_of(p.target_path)
        key = (
            lst,
            item_name(lst, p.proposed_value) if isinstance(p.proposed_value, dict) else str(p.proposed_value),
        )
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


# ------------------------------------------------------------------ rendering
def _badges(lst: str, item: dict[str, Any], status: str) -> list[Any]:
    out: list[Any] = []
    if status == "pending":
        out.append(html.Span("Suggested", className="erw-s2-badge erw-s2-pending"))
    if lst == "peers":
        label, cls = TIER_BADGE.get(stored_tier(item), ("Agent", ""))
        out.append(html.Span(label, className=f"erw-s2-badge {cls}".strip()))
        if item.get("relation") in RELATION_BADGE:
            out.append(html.Span(RELATION_BADGE[item["relation"]], className="erw-s2-badge"))
        if item.get("context_only") and not item.get("quality_override"):
            out.append(
                html.Span(
                    "Context only: not used in valuation comps",
                    className="erw-s2-badge erw-s2-tier-pack",
                    title=str(item.get("context_reason") or ""),
                )
            )
        elif not usable_for_multiples(item):
            out.append(
                html.Span(
                    "No financial data: not used in valuation comps",
                    className="erw-s2-badge erw-s2-tier-pack",
                    title="Private, listed only outside the US, or not recognized: it files no financial "
                    "statements with the SEC, so there is nothing here to build a valuation multiple "
                    "from. Kept as a named business competitor.",
                )
            )
            if item.get("recognition") == peer_data.UNRECOGNIZED:
                out.append(html.Span("Not recognized", className="erw-s2-badge erw-s2-pending"))
    if item.get("kind"):
        out.append(html.Span(item["kind"].title(), className="erw-s2-badge"))
    if item.get("level"):
        out.append(html.Span(f"{item['level'].title()}-level", className="erw-s2-badge"))
    if lst in ("external_factors", "internal_factors"):
        out.append(
            html.Span("External" if lst == "external_factors" else "Internal", className="erw-s2-badge")
        )
    if item.get("direction"):
        out.append(html.Span(f"Direction {item['direction']}", className="erw-s2-badge"))
    if lst == "esg_items":
        out.append(html.Span(PILLAR_NAMES.get(str(item.get("pillar")), "ESG"), className="erw-s2-badge"))
        out.append(
            html.Span(
                "Material" if item.get("material", True) else "Not material for the industry",
                className="erw-s2-badge" + ("" if item.get("material", True) else " erw-s2-tier-pack"),
                title=item.get("why", ""),
            )
        )
    return out


DATA_ICON = {
    "loaded": "bi-check-circle",
    "fetching": "bi-arrow-repeat erw-spin",
    "failed": "bi-exclamation-triangle",
    peer_data.NO_DATA: "bi-slash-circle",
}


def _data_line(state: dict[str, Any] | None) -> Any:
    """The peer's financial data as it stands: fetching, loaded (which years, what basis) or why not."""
    if not state or state.get("status") not in DATA_ICON:
        return None
    status = state["status"]
    return html.Div(
        [html.I(className=f"bi {DATA_ICON[status]} me-1"), state.get("text", "")],
        className=f"erw-s2-data erw-s2-data-{status}",
    )


def _detail(
    lst: str, item: dict[str, Any], status: str = "accepted", state: dict[str, Any] | None = None
) -> list[Any]:
    rows: list[Any] = []
    if lst == "peers":
        rows.append(item.get("reason", ""))
        if item.get("recognition_note"):
            rows.append(html.Div(item["recognition_note"], className="erw-muted erw-s2-recog"))
        if status == "accepted":
            rows.append(_data_line(state))
        if item.get("context_only") and not item.get("quality_override"):
            rows.append(
                html.Div(
                    [html.B("Context only: "), f"{item.get('context_reason') or 'not a usable comp'}."],
                    className="erw-s2-packnote",
                )
            )
        if item.get("named_by") and stored_tier(item) != "pack":
            rows.append(html.Div([html.B("Named by: "), "; ".join(item["named_by"])], className="erw-muted"))
        if status == "accepted" and stored_tier(item) == "pack":
            rows.append(html.Div(PACK_ONLY_NOTE, className="erw-s2-packnote"))
    elif lst == "kpis":
        rows.append(item.get("definition", ""))
        if item.get("unit") or item.get("why"):
            rows.append(
                html.Div(
                    [
                        html.B("Unit: "),
                        item.get("unit") or "-",
                        "  ·  ",
                        html.B("Why: "),
                        item.get("why") or "-",
                    ],
                    className="erw-muted",
                )
            )
    elif lst == "external_factors":
        rows.append(item.get("sensitivity", ""))
    elif lst == "internal_factors":
        rows.append(item.get("detail", ""))
    elif lst == "esg_items":
        rows.append(item.get("detail", ""))
        if item.get("why"):
            rows.append(html.Div([html.B("Why it matters: "), item["why"]], className="erw-muted"))
    else:
        rows.append(item.get("definition", ""))
    return [html.Div(r) if isinstance(r, str) else r for r in rows if r]


def _source_chips(item: dict[str, Any]) -> list[Any]:
    chips: list[Any] = []
    for i, s in enumerate(item.get("sources") or [], 1):
        label = f"[{i}] {SOURCE_LABEL.get(s.get('source_type', ''), s.get('source_type', ''))}"
        url = _open_url(s)
        chip = (
            html.A(
                label,
                href=url,
                target="_blank",
                rel="noopener",
                className="erw-s2-chip",
                title=s.get("locator", ""),
            )
            if url
            else html.Span(label, className="erw-s2-chip", title=s.get("quote", "")[:300])
        )
        chips.append(chip)
    return chips


def _item_row(sec: str, e: dict[str, Any], state: dict[str, Any] | None = None) -> html.Div:
    item, lst = e["item"], e["list"]
    actions: list[Any] = []
    if e["status"] == "pending":
        actions = [
            dbc.Button(
                [html.I(className="bi bi-check-lg"), "Accept"],
                size="sm",
                color="success",
                id={"type": sid("decide"), "proposal": e["proposal_id"], "d": "accepted"},
                n_clicks=0,
            ),
            dbc.Button(
                [html.I(className="bi bi-x-lg"), "Reject"],
                size="sm",
                color="outline-danger",
                id={"type": sid("decide"), "proposal": e["proposal_id"], "d": "rejected"},
                n_clicks=0,
            ),
        ]
    elif lst == "peers":
        if item.get("context_only") and not item.get("quality_override"):
            actions.append(
                dbc.Button(
                    "Use in comps",
                    size="sm",
                    color="outline-secondary",
                    title="Use this peer for valuation multiples despite the reason shown.",
                    id={"type": sid("usecomps"), "item": item.get("item_id", "")},
                    n_clicks=0,
                )
            )
        actions += [
            dbc.Button(
                [html.I(className="bi bi-trash"), "Remove"],
                size="sm",
                color="outline-secondary",
                id={"type": sid("remove"), "item": item.get("item_id", "")},
                n_clicks=0,
            )
        ]
    return html.Div(
        [
            html.Div(
                [
                    html.Div(item_name(lst, item), className="erw-s2-name"),
                    *_badges(lst, item, e["status"]),
                    html.Span(className="erw-spacer"),
                    # The buttons sit in a holder that app/assets/decide.js marks "saving" the moment one
                    # is clicked, so the row answers at once while the server records the decision.
                    *([html.Div(actions, className=ACTS_CLASS)] if actions else []),
                ],
                className="erw-s2-head",
            ),
            *_detail(lst, item, e["status"], state),
            html.Div(_source_chips(item), className="erw-s2-chips"),
        ],
        id=f"s2item-{item.get('item_id', '')}",
        className="erw-s2-item" + (" erw-s2-item-pending" if e["status"] == "pending" else ""),
    )


ACTS_CLASS = "erw-s2-acts"


def _source_row(sec: str, entry: dict[str, Any]) -> html.Div:
    s = entry["source"]
    url = _open_url(s)
    claim = s.get("claim_type", "")
    open_link = (
        html.A(
            [html.I(className="bi bi-box-arrow-up-right"), "Open original"],
            href=url,
            target="_blank",
            rel="noopener",
            className="btn btn-sm btn-outline-secondary",
        )
        if url
        else html.Span(
            [html.I(className="bi bi-file-earmark-text"), "Your input (passage below)"],
            className="erw-muted erw-s2-noorig",
        )
    )
    goto = [
        dbc.Button(
            [html.I(className="bi bi-crosshair"), f"Show in app: {it['name'] or 'item'}"],
            size="sm",
            color="link",
            className="erw-s2-goto",
            id={"type": sid("goto"), "section": sec, "item": it["item_id"]},
            n_clicks=0,
        )
        for it in entry["items"]
    ]
    return html.Div(
        [
            html.Div(
                [
                    html.Span(
                        SOURCE_LABEL.get(s.get("source_type", ""), s.get("source_type", "")),
                        className="erw-s2-badge erw-s2-srctype",
                    ),
                    html.Span(CLAIM_SHORT.get(claim, claim), className=f"erw-claim erw-claim-{claim}")
                    if claim
                    else None,
                    html.B(s.get("title") or s.get("ref") or "Source"),
                    html.Span(f" · {s['locator']}" if s.get("locator") else "", className="erw-muted"),
                    html.Span(f" · {s['published']}" if s.get("published") else "", className="erw-muted"),
                ],
                className="erw-s2-head",
            ),
            html.Blockquote(s.get("quote", "")[:600], className="erw-s2-quote") if s.get("quote") else None,
            html.Div([open_link, *goto], className="erw-s2-actions"),
        ],
        className="erw-s2-source",
    )


def render_sections(
    payload: dict[str, Any],
    proposals: list[dict[str, Any]],
    peer_states: dict[str, dict[str, Any]] | None = None,
) -> list[Any]:
    """``peer_states``: each accepted peer's data state by item id (``peer_data.states``); without it
    the rows say nothing about data (the pure form the tests use)."""
    states = peer_states or {}
    few = peer_note(payload)
    cards = []
    for sec, (title, icon, _lists, hint) in SECTIONS.items():
        entries = section_entries(payload, proposals, sec)
        srcs = sources_index(entries)
        pending = sum(1 for e in entries if e["status"] == "pending")
        items_body: list[Any] = [html.Small(hint, className="erw-hint d-block mb-2")]
        if not entries:
            items_body.append(
                html.Div(
                    "Nothing yet. Press Suggest from sources, or add your own.",
                    className="erw-muted erw-s2-empty",
                )
            )
        items_body += [_item_row(sec, e, states.get(str(e["item"].get("item_id") or ""))) for e in entries]
        if sec == "peers":
            items_body.append(
                html.Div(
                    [
                        html.Span("Add a company of your choosing", className="erw-label"),
                        dbc.Row(
                            [
                                dbc.Col(
                                    dbc.Input(
                                        id=sid("peer-ticker"),
                                        placeholder="Ticker or company name, e.g. AMD or Canva",
                                        size="sm",
                                    ),
                                    md=4,
                                ),
                                dbc.Col(
                                    dbc.Input(
                                        id=sid("peer-reason"), placeholder="Why it is comparable", size="sm"
                                    ),
                                    md=6,
                                ),
                                dbc.Col(
                                    dbc.Button(
                                        [html.I(className="bi bi-plus-lg"), "Add"],
                                        id=sid("peer-add"),
                                        n_clicks=0,
                                        size="sm",
                                        color="primary",
                                    ),
                                    md=2,
                                ),
                            ],
                            className="g-2",
                        ),
                        html.Small(
                            "The company is looked up on SEC EDGAR straight away. A public company's "
                            "financials load in the background; a private company, or one that does not "
                            "file with the SEC, is kept as a named competitor and left out of the comps.",
                            className="erw-hint d-block mt-1",
                        ),
                        html.Div(
                            [
                                html.Span(
                                    "Few public peers? Say why (optional; goes into the report)",
                                    className="erw-label",
                                ),
                                html.Div(few or FEW_PEERS_OK, className="erw-hint"),
                                *[
                                    html.Div(
                                        [html.I(className="bi bi-exclamation-triangle me-1"), line],
                                        className="erw-hint erw-s2-readiness",
                                    )
                                    for line in (states.get(WARNINGS) or {}).get("lines") or []
                                ],
                                dbc.Row(
                                    [
                                        dbc.Col(
                                            dbc.Input(
                                                id=sid("peer-set-reason"),
                                                value=str(payload.get("peer_set_reason") or ""),
                                                placeholder="e.g. The closest competitors are private",
                                                size="sm",
                                            ),
                                            md=10,
                                        ),
                                        dbc.Col(
                                            dbc.Button(
                                                "Save",
                                                id=sid("peer-set-reason-save"),
                                                n_clicks=0,
                                                size="sm",
                                                color="outline-primary",
                                            ),
                                            md=2,
                                        ),
                                    ],
                                    className="g-2",
                                ),
                            ],
                            className="erw-s2-fewpeers",
                        ),
                    ],
                    className="erw-s2-add",
                )
            )
        sources_body: list[Any] = (
            [_source_row(sec, e) for e in srcs]
            if srcs
            else [html.Div("No sources yet.", className="erw-muted")]
        )
        count = f"{len(entries) - pending} accepted" + (f" · {pending} to review" if pending else "")
        cards.append(
            html.Div(
                [
                    html.Div(
                        [html.I(className=f"bi {icon}"), title, html.Span(count, className="erw-count")],
                        className="erw-card-title",
                    ),
                    dbc.Tabs(
                        [
                            dbc.Tab(html.Div(items_body, className="pt-3"), label="Items", tab_id="items"),
                            dbc.Tab(
                                html.Div(sources_body, className="pt-3"),
                                label=f"Sources ({len(srcs)})",
                                tab_id="sources",
                            ),
                        ],
                        id={"type": sid("tabs"), "section": sec},
                        active_tab="items",
                    ),
                ],
                className="erw-s2-section",
            )
        )
    # The industry card (pack and fit, accepted or suggested) heads the page, with the peer set: the page
    # shows the first entry above the research inputs and the rest below them.
    fit = fit_card(payload, proposals)
    if fit and (payload.get("industry_pack_id") or (payload.get("business_map") or {}).get("industry_sic")):
        # how this industry is normally modelled and valued, as soon as the industry is known
        from app.components import model_guide as guide_panel
        from erw.engine import model_guide as mg

        fit = [*fit, guide_panel.panel(mg.resolve(payload, None))]
    return [html.Div([*fit, cards[0]]) if fit else cards[0], *cards[1:]]


# Stage 2 input kinds: research reports first (erw.agents.stage2_sources.KIND_DOC_TYPE)
INPUT_KINDS = (
    ("sell_side_report", "Sell-side report"),
    ("industry_report", "Industry / market report"),
    ("earnings_call", "Earnings call"),
    ("document", "Other document"),
    ("url", "URL"),
    ("chat", "Note"),
)


def research_inputs() -> html.Div:
    """Add-inputs card for Stage 2, placed directly under the peer set."""
    drop = html.Div(
        [
            dcc.Upload(
                id=sid("upload"),
                children=html.Div(
                    [
                        html.I(className="bi bi-file-earmark-arrow-up"),
                        html.Span(
                            " Drop a report, transcript, deck, Word file or spreadsheet "
                            "(.pdf, .docx, .txt, .md, .xlsx, .csv), or click to choose"
                        ),
                    ]
                ),
                accept=DOC_ACCEPT,
                className="erw-drop",
            ),
            html.Div(id=sid("upload-msg"), className="erw-hint"),
        ],
        className="mb-2",
    )
    return inputs_card(
        STAGE,
        title="Research reports & other inputs",
        kinds=INPUT_KINDS,
        placeholder="Paste a sell-side or industry report (or its URL), then Add. Pick the type above.",
        extra=[drop],
        doc_drop=False,
        hint="Drop sell-side research, earnings-call transcripts and industry research here. Each file is "
        "read once and kept for the whole run: Suggest from sources reads it for the drivers, KPIs and "
        "talking points below; Stages 3 to 5 read its KPIs, broker forecasts, guidance and valuations.",
    )


def decode_upload(contents: str, filename: str) -> str:
    """Text of an uploaded report: PDF pages via pypdf, else UTF-8 text. The file name is the first line,
    so the input is listed (and cited) by it."""
    data = base64.b64decode(contents.split(",", 1)[1])
    if filename.lower().endswith(".pdf"):
        from io import BytesIO

        from pypdf import PdfReader

        text = "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(data)).pages)
    else:
        text = data.decode("utf-8", errors="replace")
    return f"{filename}\n\n{text.strip()}"


def work_area() -> html.Div:
    return html.Div(
        [
            html.Div(
                [
                    dbc.Button(
                        [html.I(className="bi bi-stars"), "Suggest from sources"],
                        id=sid("suggest"),
                        n_clicks=0,
                        color="primary",
                        size="sm",
                    ),
                    html.Small(
                        "Reads the latest 10-K on SEC EDGAR (Business, Competition, Risk Factors, MD&A) "
                        "and the research reports, transcripts and URLs you add under the peer set. Licensed "
                        "transcripts and sell-side research are used only when you add them yourself.",
                        className="erw-hint",
                    ),
                ],
                className="erw-s2-toolbar",
            ),
            dcc.Loading(html.Div(id=sid("msg")), type="dot"),
            dcc.Store(id=sid("tick"), data=0),
            # Signatures of the two section lists the browser shows: a decision then sends only the rows
            # that changed (app/components/delta.py). None: the next redraw sends the lists whole.
            dcc.Store(id=sid("sent"), data=None),
            # Runs only while a peer's financials are loading in the background: each beat redraws the
            # peer rows (as a difference, so nothing is sent when nothing changed) until they are in.
            dcc.Interval(id=sid("peer-poll"), interval=POLL_MS, disabled=True),
            html.Div(id=sid("sections-peers"), children=render_sections({}, [])[:1]),
            terminal_panel.panel(
                "s2",
                "Peers' forward multiples and growth",
                "Optional: export the peers' forward P/E, EV/EBITDA, EV/Sales, P/B, growth and margins from "
                "Bloomberg RV <GO>, Capital IQ Comparable Companies or FactSet Comps, and upload it here. "
                "SEC filings give trailing figures only; these feed the Stage 5 comps.",
            ),
            research_inputs(),
            html.Div(id=sid("sections"), children=render_sections({}, [])[1:]),
        ],
        className="erw-s2",
    )


# ------------------------------------------------------------------ callbacks
def _payload(text: str | None) -> dict[str, Any] | None:
    try:
        data = json.loads(text) if text and text.strip() else {}
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _proposals(run_id: str | None) -> list[dict[str, Any]]:
    if not run_id:
        return []
    cur = workflow().current(run_id, STAGE)
    return [p.model_dump(mode="json") for p in cur.proposals] if cur else []


POLL_MS = 2000


WARNINGS = "__warnings__"  # key in the peer states holding the Stage 5 readiness lines


def peer_states(payload: dict[str, Any], run_id: str | None = None) -> tuple[dict[str, dict[str, Any]], bool]:
    """Each accepted peer's data state, after starting a background load for any public peer that has
    none yet. Second value: whether a load is still going (the page then keeps polling). With a run, the
    states also carry the early warnings that a Stage 5 method will lack peers (``WARNINGS``)."""
    peers = [p for p in payload.get("peers") or [] if isinstance(p, dict)]
    try:
        peer_data.ensure(peers)
        states = peer_data.states(peers)
    except Exception:  # noqa: BLE001 - the data line is extra: it must never break the page
        return {}, False
    loading = any(s.get("status") == "fetching" for s in states.values())
    if run_id:
        try:
            states[WARNINGS] = {"lines": peer_warnings(payload, _own_ticker(run_id))}
        except Exception:  # noqa: BLE001 - a warning is extra too
            pass
    return states, loading


def _own_ticker(run_id: str) -> str:
    cur = workflow().current(run_id, STAGE)
    brief = cur.input.effective().get("brief", {}) if cur else {}
    return str((brief.get("company") or {}).get("ticker") or "").strip().upper()


def _stored_row(ticker: str, cik: str = "") -> dict[str, Any] | None:
    """A company's latest annual figures from its stored SEC data file (no request is made)."""
    cik = cik or peer_data.cik_for(ticker, load=False)
    return peer_data.comps_row(peer_data.cached(cik)) if cik else None


def peer_warnings(payload: dict[str, Any], own_ticker: str = "") -> list[str]:
    """The early warnings for the peer card: which Stage 5 method will lack peers, and who could be added
    (erw.services.peer_quality.readiness), from the figures already loaded."""
    from erw.ingest import industry_library as lib
    from erw.services import peer_quality as pq

    peers = [p for p in payload.get("peers") or [] if isinstance(p, dict)]
    rows = {}
    for p in peers:
        t = str(p.get("ticker") or "").strip().upper()
        row = _stored_row(t, str(p.get("cik") or "")) if t else None
        if row:
            rows[t] = row
    own = None
    if own_ticker:
        peer_data.ensure([{"ticker": own_ticker, "listed": True}])  # its own figures, for size and stage
        own = _stored_row(own_ticker)
    module = str(payload.get("industry_pack_id") or "")
    return pq.readiness(
        peers,
        rows,
        own,
        needs_regression=bool(lib.valuation_stages(module)),
        group=lib.peer_group_of(
            module, own_ticker, rows.keys() | {str(p.get("ticker") or "") for p in peers}
        ),
        own_ticker=own_ticker,
    )


def options_alert(found: peer_data.Lookup) -> dbc.Alert:
    """Nothing was added: the close matches to choose from, and the choice to keep the name as typed."""
    picks = [
        dbc.Button(
            f"{peer_data.display_name(o.name)} ({o.ticker})" if o.ticker else peer_data.display_name(o.name),
            id={"type": sid("peer-pick"), "t": o.ticker, "n": o.name, "c": o.cik, "how": "pick"},
            n_clicks=0,
            size="sm",
            color="outline-primary",
            className="me-2 mb-1",
        )
        for o in found.options
    ]
    keep = dbc.Button(
        f"Keep “{found.query}” as typed (no financial data)",
        id={"type": sid("peer-pick"), "t": "", "n": found.query, "c": "", "how": "asis"},
        n_clicks=0,
        size="sm",
        color="outline-secondary",
        className="mb-1",
    )
    return dbc.Alert(
        [html.Div(found.note, className="mb-2"), html.Div([*picks, keep])],
        color="warning",
        dismissable=True,
        className="mt-2 mb-0",
    )


def _alert(text: str, color: str = "success") -> dbc.Alert:
    return dbc.Alert(text, color=color, dismissable=True, className="mt-2 mb-0")


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    payload_id = pid("payload", STAGE)

    @app.callback(
        Output(sid("sections-peers"), "children"),
        Output(sid("sections"), "children"),
        Output(sid("sent"), "data"),
        Output(sid("peer-poll"), "disabled"),
        Input(payload_id, "value"),
        Input(sid("tick"), "data"),
        Input(sid("peer-poll"), "n_intervals"),
        State("research-run", "value"),
        State(sid("sent"), "data"),
    )
    def _render(payload_text, _tick, _beat, run_id, sent):  # type: ignore[no-untyped-def]
        payload = _payload(payload_text) or {}
        states, loading = peer_states(payload, run_id) if run_id else ({}, False)
        cards = render_sections(payload, _proposals(run_id), states)
        sent = sent if isinstance(sent, dict) else {}
        peers, peers_sig = delta.changes(sent.get("peers"), cards[:1])
        if ctx.triggered_id == sid("peer-poll"):  # a beat: only the peer rows can have changed
            return peers, no_update, {"peers": peers_sig, "rest": sent.get("rest")}, not loading
        rest, rest_sig = delta.changes(sent.get("rest"), cards[1:])
        return peers, rest, {"peers": peers_sig, "rest": rest_sig}, not loading

    @app.callback(
        Output(pid("uin-text", STAGE), "value"),
        Output(pid("uin-kind", STAGE), "value"),
        Output(sid("upload-msg"), "children"),
        Output(pid("doc-tick", STAGE), "data", allow_duplicate=True),
        Input(sid("upload"), "contents"),
        State(sid("upload"), "filename"),
        State(pid("uin-kind", STAGE), "value"),
        State("research-run", "value"),
        State(pid("doc-tick", STAGE), "data"),
        prevent_initial_call=True,
    )
    def _upload(contents, filename, kind, run_id, tick):  # type: ignore[no-untyped-def]
        if not contents:
            return no_update, no_update, no_update, no_update
        if run_id:  # one store per run: every stage's agent reads it (no need to press Add)
            from app.components.doc_store import add_files

            msg = add_files(run_id, int(STAGE), [contents], [filename or "report.txt"])
            return no_update, no_update, msg, (tick or 0) + 1
        try:
            text = decode_upload(contents, filename or "report.txt")
        except Exception as exc:  # noqa: BLE001 - shown to the analyst
            return no_update, no_update, f"Could not read {filename}: {exc}", no_update
        if kind in ("url", "chat"):
            kind = "sell_side_report"
        msg = f"Loaded {filename} ({len(text):,} characters). Check the type, then press Add."
        return text, kind, msg, no_update

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Output(sid("msg"), "children"),
        Output(sid("tick"), "data"),
        Output(pid("proposals", STAGE), "children", allow_duplicate=True),
        Output(pid("gate", STAGE), "children", allow_duplicate=True),
        Output(pid("sent", STAGE), "data", allow_duplicate=True),
        Output(sid("sent"), "data", allow_duplicate=True),
        Output(sid("sections-peers"), "children", allow_duplicate=True),
        Output(sid("sections"), "children", allow_duplicate=True),
        Output(sid("peer-ticker"), "value"),
        Output(sid("peer-reason"), "value"),
        Input(sid("suggest"), "n_clicks"),
        Input({"type": sid("decide"), "proposal": ALL, "d": ALL}, "n_clicks"),
        Input({"type": sid("remove"), "item": ALL}, "n_clicks"),
        Input({"type": sid("usecomps"), "item": ALL}, "n_clicks"),
        Input(sid("peer-add"), "n_clicks"),
        Input({"type": sid("peer-pick"), "t": ALL, "n": ALL, "c": ALL, "how": ALL}, "n_clicks"),
        Input(sid("peer-set-reason-save"), "n_clicks"),
        State("research-run", "value"),
        State(payload_id, "value"),
        State(sid("peer-ticker"), "value"),
        State(sid("peer-reason"), "value"),
        State(sid("peer-set-reason"), "value"),
        State(sid("tick"), "data"),
        State(pid("sent", STAGE), "data"),
        State(pid("flt-type", STAGE), "value"),
        State(pid("flt-field", STAGE), "value"),
        State(pid("flt-status", STAGE), "value"),
        State(pid("flt-missing", STAGE), "value"),
        State(pid("agent-open", STAGE), "data"),
        State(sid("sent"), "data"),
        prevent_initial_call=True,
    )
    def _act(_s, _d, _r, _u, _a, _p, _w, run_id, payload_text, query, reason, why_few, tick, sent, *more):  # type: ignore[no-untyped-def]
        *flt, panel_open, rows_sent = more
        trig = ctx.triggered_id
        keep = no_update
        added = False
        if not ctx.triggered or not ctx.triggered[0].get("value"):
            return (keep,) * 11  # new buttons rendering, not a click

        def failed(text: str, color: str) -> tuple[Any, ...]:
            # Nothing was saved: only the message changes (the browser's "saving" mark on the clicked row
            # clears itself when the page is idle again, app/assets/decide.js).
            return keep, _alert(text, color), *(keep,) * 9

        if not run_id:
            return failed("Start or select a run first.", "warning")
        wf = workflow()
        payload = _payload(payload_text)
        cur: Any = None
        try:
            if payload is None:
                raise WorkflowError("The stage output JSON is not valid; fix it under Advanced first.")
            msg: Any
            if trig == sid("suggest"):
                cur = wf.update_draft(run_id, STAGE, payload)  # saves edits, opens a draft if needed
                result = ResearchAgent().run(AgentContext(run_id, STAGE, cur.input, payload, cur.note))
                # the ESG and governance facts (proxy, 8-K votes, 10-K, XBRL) are suggested in the same run
                result.proposals += EsgAgent().run(
                    cur.input.effective().get("brief", {}), payload, result.notes
                )
                # Generic pack peers still waiting for a decision are withdrawn: this run decides afresh
                # which of them are needed, now that it knows who management and the analysts name.
                stale = stale_pack_proposals([p.model_dump(mode="json") for p in cur.proposals])
                if stale:
                    cur = wf.decide_proposals(
                        run_id,
                        STAGE,
                        stale,
                        Decision.REJECTED,
                        reason_code=ReasonCode.OTHER,
                        note="Withdrawn by Suggest from sources: generic pack peer, replaced by the "
                        "ranking by who names each peer.",
                    )
                new = dedupe_new(result.proposals, [p.model_dump(mode="json") for p in cur.proposals])
                if new:
                    wf.add_proposals(run_id, STAGE, new)
                    cur = None  # read again below, with the new suggestions
                msg = _alert(
                    [
                        html.Div(
                            f"{len(new)} suggestion(s) added for review (pack: {result.pack_id})."
                            + (f" {len(stale)} generic pack peer suggestion(s) withdrawn." if stale else "")
                        ),
                        *[html.Div(n, className="erw-muted") for n in result.notes],
                    ],
                    "success" if new else "secondary",
                )
            elif isinstance(trig, dict) and trig.get("type") == sid("decide"):
                wf.update_draft(run_id, STAGE, payload)
                decision = Decision(trig["d"])
                cur = wf.decide_proposal(
                    run_id,
                    STAGE,
                    trig["proposal"],
                    decision,
                    reason_code=None if decision == Decision.ACCEPTED else ReasonCode.OTHER,
                )
                merged = merge_duplicate_peers(cur.payload) if decision == Decision.ACCEPTED else cur.payload
                if merged is not cur.payload:  # the accepted peer replaces its pack-only entry
                    cur = wf.update_draft(run_id, STAGE, merged)
                msg = _alert(
                    "Accepted into the stage output." if decision == Decision.ACCEPTED else "Rejected."
                )
            elif isinstance(trig, dict) and trig.get("type") == sid("usecomps"):
                cur = wf.update_draft(run_id, STAGE, use_in_comps(payload, trig["item"]))
                msg = _alert("Used in valuation comps from now on (your override).")
            elif isinstance(trig, dict) and trig.get("type") == sid("remove"):
                cur = wf.update_draft(run_id, STAGE, remove_item(payload, trig["item"]))
                msg = _alert("Removed from the peer set.")
            elif trig == sid("peer-add") or (isinstance(trig, dict) and trig.get("type") == sid("peer-pick")):
                # Who the company is, checked on SEC EDGAR now (one small cached call); its financials
                # then load in the background and the row says how that went.
                try:
                    if trig == sid("peer-add"):
                        found = peer_data.lookup(query or "")
                    elif trig.get("how") == "asis":
                        found = peer_data.keep_as_typed(trig.get("n") or "")
                    else:
                        found = peer_data.pick(trig.get("t") or "", trig.get("n") or "", trig.get("c") or "")
                except ValueError as exc:
                    raise WorkflowError(str(exc)) from exc
                if found.recognition == peer_data.AMBIGUOUS or (
                    found.recognition == peer_data.UNRECOGNIZED and trig == sid("peer-add")
                ):
                    return keep, options_alert(found), *(keep,) * 9
                cur = wf.update_draft(run_id, STAGE, add_found(payload, found, reason or ""))
                added = True
                msg = _alert(found.note, "success" if found.usable else "warning")
            elif trig == sid("peer-set-reason-save"):
                cur = wf.update_draft(run_id, STAGE, {**payload, "peer_set_reason": (why_few or "").strip()})
                msg = _alert(
                    "Saved: the reason goes with the peer set into Stage 5 and the report."
                    if (why_few or "").strip()
                    else "Reason cleared."
                )
            else:
                return (keep,) * 11
        except WorkflowError as exc:
            return failed(str(exc), "danger")
        if cur is None:  # Suggest: proposals were added after the draft was read
            cur = wf.current(run_id, STAGE)
        new_payload = cur.payload if cur else payload
        # The agent panel's list as the stage callback draws it (same filters; not drawn while the panel
        # is closed), and the sections, both sent as the difference from what the browser shows. The
        # sections come back in this same answer, so the row changes one round trip after the click;
        # ``_render`` then runs for the new payload text and finds nothing left to change.
        cards, sig = agent_panel.list_for(STAGE, cur, agent_panel.filters_from(*flt), wf, panel_open, sent)
        states, _loading = peer_states(new_payload, run_id)  # starts the load for a new peer
        sections = render_sections(
            new_payload, [p.model_dump(mode="json") for p in cur.proposals] if cur else [], states
        )
        rows_sent = rows_sent if isinstance(rows_sent, dict) else {}
        peers, peers_sig = delta.changes(rows_sent.get("peers"), sections[:1])
        rest, rest_sig = delta.changes(rows_sent.get("rest"), sections[1:])
        return (
            json.dumps(new_payload, indent=2, default=str),
            msg,
            (tick or 0) + 1,
            cards,
            gate_view(STAGE, cur, new_payload),
            sig,
            {"peers": peers_sig, "rest": rest_sig},
            peers,
            rest,
            *(("", "") if added else (keep, keep)),  # the add box empties once the company is in
        )

    app.clientside_callback(
        ClientsideFunction(namespace="erw", function_name="s2Goto"),
        Output({"type": sid("tabs"), "section": MATCH}, "active_tab"),
        Input({"type": sid("goto"), "section": MATCH, "item": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
