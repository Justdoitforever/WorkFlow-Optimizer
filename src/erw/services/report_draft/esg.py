"""ESG and governance facts for the report, each with its source.

First choice: the ESG and governance facts accepted in Stage 2 (``esg_items``, from
:mod:`erw.agents.stage2_esg`: the proxy statement, the 8-K vote results, the 10-K and the XBRL pay-versus-
performance table), each labelled E, S or G and marked material for the industry. When Stage 2 recorded
none, the same readers (:mod:`erw.services.esg_governance`) run on the proxy statement and 10-K that the
drafting engine reads anyway, so the section is still drafted from the filings (no vote results or XBRL
then), and the notes say so.

Also read: the material ESG factors and governance notes typed in Stage 2, the industry's material topics
(industry library), and the governance strengths and concerns (:func:`esg_governance.assess`). A fact not
found is reported as not found in that document's text, never as something the company lacks; a document
that cannot be read is reported with its error.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from erw.services.report_draft.sources import Sources
from erw.services.report_draft.writer import fragment_url

PILLAR = {"E": "environmental", "S": "social", "G": "governance"}
PAY = {"ceo_pay", "pay_mix", "pay_measures", "pay_ratio", "say_on_pay", "pay_alignment"}
OWNERSHIP = {"major_holders", "insider_ownership", "control"}


@dataclass
class EsgFact:
    pillar: str  # environmental | social | governance | ownership | pay | material
    text: str  # report prose
    source: str  # url (with text fragment) or "stage2"
    from_stage: bool = False
    topic: str = ""
    name: str = ""
    material: bool = True
    why: str = ""
    label: str = ""  # the topic as the report names it


@dataclass
class Esg:
    facts: list[EsgFact] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)  # "<what> (<document>)"
    unreadable: list[str] = field(default_factory=list)  # problems with the documents themselves
    items: list[dict[str, Any]] = field(default_factory=list)  # the facts as Stage 2 items (assessment)
    material: dict[str, str] = field(default_factory=dict)  # material topic -> why
    industry: str = ""
    from_stage2: bool = False
    assessment: Any = None  # erw.services.esg_governance.Assessment
    analyst_material: list[str] = field(default_factory=list)  # typed in Stage 2
    analyst_governance: str = ""


def _pillar(item: dict[str, Any]) -> str:
    topic = str(item.get("topic") or "")
    if topic in PAY:
        return "pay"
    if topic in OWNERSHIP:
        return "ownership"
    return PILLAR.get(str(item.get("pillar") or "G"), "governance")


def _url(item: dict[str, Any]) -> str:
    for s in item.get("sources") or []:
        url = str(s.get("url") or "")
        if url:
            quote = str(s.get("quote") or "")
            return fragment_url(url, quote) if quote and s.get("source_type") != "xbrl" else url
    return ""


def read(src: Sources) -> Esg:
    from erw.services import esg_governance as eg

    out = Esg()
    biz = src.data.business or {}
    mods = eg.industry_modules(biz)
    out.material = eg.material_topics(mods)
    out.industry = " and ".join(m.label for m in mods if m.id != "generic") or ""
    topics = _topics()
    items = [
        i for i in biz.get("esg_items") or [] if isinstance(i, dict) and str(i.get("detail") or "").strip()
    ]
    if items:
        out.from_stage2 = True
    else:
        items = _from_filings(src, out, topics)
    out.items = items
    for i in items:
        url = _url(i)
        out.facts.append(
            EsgFact(
                _pillar(i),
                str(i.get("detail") or "").strip(),
                url or "stage2",
                out.from_stage2,
                str(i.get("topic") or ""),
                str(i.get("name") or ""),
                bool(i.get("material", True)),
                str(i.get("why") or ""),
                str(
                    i.get("topic_label")
                    or (topics.get(str(i.get("topic"))) or {}).get("label")
                    or i.get("name")
                    or ""
                ),
            )
        )
    out.analyst_material = [str(x) for x in biz.get("esg_material") or [] if str(x).strip()]
    out.analyst_governance = str(biz.get("mgmt_governance") or "").strip()
    out.assessment = eg.assess(items, src.as_of.year)
    return out


def _topics() -> dict[str, dict[str, Any]]:
    from erw.ingest import industry_library as lib

    return lib.esg_topics()


def _from_filings(src: Sources, out: Esg, topics: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Stage 2 recorded no ESG facts: read the proxy statement and 10-K the engine already has, with the
    same readers and the same materiality rule, so nothing differs but the missing vote and XBRL."""
    from erw.services import esg_governance as eg
    from erw.services.report_draft import text as tx

    items: list[dict[str, Any]] = []

    def add(f: Any, url: str) -> None:
        mat = eg.is_material(f.topic, out.material, topics)
        if mat is None:
            return  # not material for the industry: left out, as in Stage 2
        items.append(
            {
                "name": f.name,
                "pillar": f.pillar,
                "topic": f.topic,
                "detail": f.text,
                "material": mat,
                "why": out.material.get(f.topic, ""),
                "value": f.value,
                "extra": f.extra,
                "sources": [{"url": url, "quote": f.quote, "source_type": "filing"}],
            }
        )

    p = src.proxy
    if p is None or not p.text:
        out.unreadable.append(src.problem("DEF 14A") or "DEF 14A: the proxy statement was not read")
    else:
        r = eg.proxy(p.text, tx.names_of(src.company, src.ticker), f"proxy statement ({p.label})")
        for f in r.findings:
            add(f, p.url)
        out.not_found += r.not_found
    t = src.tenk
    if t is None:
        out.unreadable.append(src.problem("10-K") or "10-K: not read")
    else:
        text = "\n".join(t.parts.values()) if not t.text else t.text
        r = eg.tenk(text, t.parts, src.short, t.label, topics)
        for f in r.findings:
            add(f, t.url)
        out.not_found += r.not_found
    out.not_found.append(
        "the say-on-pay vote and pay versus performance (run Stage 2's suggestions to add them)"
    )
    return items
