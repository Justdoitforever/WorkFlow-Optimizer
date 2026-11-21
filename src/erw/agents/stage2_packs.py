"""Built-in industry packs for Stage 2 (blueprint 4.6): revenue and cost drivers, KPIs, industry-level
external factors and a starter peer list, chosen by the company's SEC SIC code.

The packs' content lives in the industry library (``erw/ingest/industry_library.json``, read through
:mod:`erw.ingest.industry_library`), shared with the document reader and the KPI vocabulary; this module
turns it into ``Pack`` objects. The scans below (``EXTERNAL_SCAN`` / ``INTERNAL_SCAN``) apply to every
company and stay here.

Pack content is methodology, not reported fact: proposals built from it carry claim type
``analyst_assumption`` and cite the pack. Where the company's own 10-K uses the same driver or KPI, the
agent adds that passage as a second source and marks the item company-level.

Each driver/KPI has ``keywords`` used to find the company's own wording in its filings.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from erw.ingest import industry_library as lib


@dataclass(frozen=True)
class PackItem:
    name: str
    definition: str
    keywords: tuple[str, ...]
    unit: str = ""
    why: str = ""
    direction: str = ""  # external factors: + / - / mixed
    category: str = ""


@dataclass(frozen=True)
class Pack:
    pack_id: str
    name: str
    sic_prefixes: tuple[str, ...]
    revenue_drivers: tuple[PackItem, ...]
    cost_drivers: tuple[PackItem, ...]
    kpis: tuple[PackItem, ...]
    external: tuple[PackItem, ...] = ()
    sample_peers: tuple[str, ...] = ()
    notes: str = ""


def P(name: str, definition: str, *keywords: str, **kw: str) -> PackItem:  # noqa: N802 - short builder
    return PackItem(name, definition, tuple(keywords), **kw)


def _item(d: dict[str, Any]) -> PackItem:
    return PackItem(
        name=str(d["name"]),
        definition=str(d.get("definition") or ""),
        keywords=tuple(str(k) for k in d.get("keywords") or ()),
        unit=str(d.get("unit") or ""),
        why=str(d.get("why") or ""),
        direction=str(d.get("direction") or ""),
        category=str(d.get("category") or ""),
    )


def _pack(module: lib.Module) -> Pack:
    d = module.pack or {}
    return Pack(
        pack_id=module.id,
        name=str(d.get("name") or module.label),
        sic_prefixes=module.sic,
        revenue_drivers=tuple(_item(x) for x in d.get("revenue_drivers") or ()),
        cost_drivers=tuple(_item(x) for x in d.get("cost_drivers") or ()),
        kpis=tuple(_item(x) for x in d.get("kpis") or ()),
        external=tuple(_item(x) for x in d.get("external") or ()),
        sample_peers=tuple(str(t) for t in d.get("sample_peers") or ()),
        notes=str(d.get("notes") or ""),
    )


# The packs are data: src/erw/ingest/industry_library.json (one module per industry, shared with the
# document reader and the KPI vocabulary). Add or edit an industry there.
PACKS: tuple[Pack, ...] = tuple(
    _pack(m) for m in lib.modules() if m.pack is not None and m.id != lib.GENERIC_ID
)
_generic = lib.module_by_id(lib.GENERIC_ID)
if _generic is None:  # pragma: no cover - the library always has it
    raise RuntimeError("industry_library.json has no 'generic' module")
GENERIC = _pack(_generic)


EXTERNAL_SCAN: tuple[PackItem, ...] = (
    P(
        "Macroeconomic conditions",
        "Recession, inflation and consumer or business spending.",
        "economic conditions",
        "recession",
        "inflation",
        direction="-",
        category="macro",
    ),
    P(
        "Interest rates",
        "Rate levels affect financing, demand and valuation.",
        "interest rate",
        direction="mixed",
        category="macro",
    ),
    P(
        "Foreign exchange",
        "Currency moves change reported revenue and costs.",
        "exchange rate",
        "currency",
        direction="mixed",
        category="macro",
    ),
    P(
        "Trade, tariffs and export controls",
        "Tariffs, sanctions and licence rules on cross-border sales.",
        "export control",
        "tariff",
        "sanction",
        "trade restriction",
        direction="-",
        category="trade & export controls",
    ),
    P(
        "Geopolitics",
        "Conflict and political tension in key markets or supply regions.",
        "geopolitical",
        "Taiwan",
        "war",
        "conflict",
        direction="-",
        category="geopolitics",
    ),
    P(
        "Regulation and litigation",
        "Antitrust, privacy and sector rules; lawsuits.",
        "antitrust",
        "regulation",
        "litigation",
        "privacy",
        direction="-",
        category="regulation",
    ),
    P(
        "Supply chain",
        "Dependence on suppliers, foundries and logistics.",
        "supply chain",
        "supplier",
        "shortage",
        direction="-",
        category="supply chain",
    ),
    P(
        "Competition and technology change",
        "New entrants, substitutes and faster product cycles.",
        "competition",
        "competitive",
        "new technologies",
        direction="-",
        category="competition",
    ),
    P(
        "Customer demand and spending cycles",
        "Customers' budgets, inventory and capex cycles.",
        "demand",
        "customer spending",
        direction="mixed",
        category="demand",
    ),
    P(
        "Cybersecurity",
        "Breaches and system failures.",
        "cyber",
        "breach",
        direction="-",
        category="operations",
    ),
    P(
        "Climate, energy and power",
        "Climate rules, energy cost and power availability.",
        "climate",
        "energy",
        "power",
        direction="-",
        category="environment",
    ),
)

INTERNAL_SCAN: tuple[PackItem, ...] = (
    P(
        "Customer concentration",
        "A few customers make up a large share of revenue.",
        "accounted for",
        "% of total revenue",
        "% of revenue",
        category="customers",
    ),
    P(
        "Supply and capacity commitments",
        "Committed purchases and capacity to meet demand.",
        "purchase obligations",
        "capacity",
        "supply agreements",
        category="operations",
    ),
    P(
        "Strategy and product roadmap",
        "Where management is taking the business.",
        "our strategy",
        "roadmap",
        "we plan to",
        category="strategy",
    ),
    P(
        "Management and key personnel",
        "Leadership, succession and talent.",
        "key personnel",
        "succession",
        "key employees",
        category="management",
    ),
    P(
        "Capital allocation",
        "Buybacks, dividends and acquisitions.",
        "repurchase",
        "dividend",
        "acquisition",
        category="capital allocation",
    ),
    P(
        "Research and development",
        "Investment in products and technology.",
        "research and development",
        category="innovation",
    ),
    P(
        "Governance and ownership",
        "Control, voting rights and related parties.",
        "dual class",
        "controlled company",
        "related part",
        category="governance",
    ),
)


def pack_for_sic(sic: str) -> Pack:
    """The pack of the library module covering the SIC code; the general pack when no module covers it,
    or the module has no Stage 2 pack written yet."""
    module = lib.module_for_sic(sic)
    if module is None or module.pack is None:
        return GENERIC
    return next((p for p in PACKS if p.pack_id == module.id), GENERIC)


def pack_by_id(pack_id: str) -> Pack:
    return next((p for p in (*PACKS, GENERIC) if p.pack_id == pack_id), GENERIC)


__all__ = [
    "EXTERNAL_SCAN",
    "GENERIC",
    "INTERNAL_SCAN",
    "PACKS",
    "Pack",
    "PackItem",
    "pack_by_id",
    "pack_for_sic",
]
