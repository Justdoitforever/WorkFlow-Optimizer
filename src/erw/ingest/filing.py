"""A filing's own statement structure: which lines, in what order, under which subtotal, with the
company's own labels (blueprint 3.2; design: docs/design/stage3-company-statements.md, step 1).

Each 10-K / 10-Q folder on www.sec.gov holds the XBRL linkbases that define the face statements:

* ``FilingSummary.xml`` - the rendered reports (R2.htm, R4.htm, ...) with their role and menu category;
  reports under "Statements" are the face statements.
* ``*_pre.xml`` (presentation) - per statement role, the parent/child tree and order of the line items.
* ``*_lab.xml`` (labels) - the company's labels for every concept (standard, terse, total, negated ...).
* ``*_cal.xml`` (calculation) - which lines add up to which subtotal, with weight +1 / -1.
* ``*_htm.xml`` (instance) - every fact in the filing, including company extension concepts
  (``nvda:...``) and dimensional facts (segment revenue), neither of which is in companyfacts.

Files in an accession folder never change, so they are cached for good. www.sec.gov needs
``ERW_SEC_USER_AGENT`` with a contact email (read through ``erw.config``; never printed).
"""

from __future__ import annotations

import io
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

from erw.ingest.sec import SecClient, SecError, filing_url, pad_cik

XLINK = "{http://www.w3.org/1999/xlink}"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
ROLE_TOTAL = "totalLabel"
STATEMENT_KINDS = ("balance", "income", "comprehensive", "cash_flow", "equity", "other")
ANNUAL_FORMS = ("10-K", "10-K/A", "20-F", "40-F")
QUARTERLY_FORMS = ("10-Q", "10-Q/A")
# dimensional plumbing in a presentation tree: never a line on the statement
_SKIP_SUFFIXES = ("Table", "LineItems")
_SKIP_SUBTREE_SUFFIXES = ("Axis", "Domain", "Member")


# ------------------------------------------------------------------------------------------- results
@dataclass(frozen=True)
class StatementLine:
    concept: str  # "us-gaap:Assets" | "nvda:..."
    label: str  # the company's label as shown on the statement
    depth: int  # 0 = top level under the statement
    order: int  # position in the statement, 0-based
    parent: str = ""  # concept of the nearest shown ancestor (heading or subtotal)
    abstract: bool = False  # a heading with no value ("Current assets:")
    total: bool = False  # shown with a total label (a subtotal line)
    calc_parent: str = ""  # concept this line adds into (calculation linkbase)
    weight: float = 0.0  # +1 / -1 inside calc_parent; 0 = not in a calculation
    negated: bool = False  # shown with the sign flipped (a negated label: outflows, decreases)

    @property
    def extension(self) -> bool:
        """A company-specific concept (not us-gaap / ifrs / dei / srt)."""
        return self.concept.split(":", 1)[0] not in ("us-gaap", "ifrs-full", "dei", "srt")


@dataclass
class Statement:
    role: str
    title: str  # the filing's short name, e.g. "Consolidated Balance Sheets"
    kind: str  # balance | income | comprehensive | cash_flow | equity | other
    report: str  # R-file, e.g. "R4.htm"
    lines: list[StatementLine] = field(default_factory=list)
    # the statement table's axes and the members it shows on the face (ADBE: Revenue by
    # srt:ProductOrServiceAxis -> Subscription, Product, Services and other; COST: net sales, membership)
    members: dict[str, list[str]] = field(default_factory=dict)
    # calculation linkbase: subtotal concept -> every child concept that adds into it (the statement's own
    # role first, as for ``StatementLine.calc_parent``); a check is complete only when all are shown
    calc_children: dict[str, list[str]] = field(default_factory=dict)

    def line(self, concept: str) -> StatementLine | None:
        return next((ln for ln in self.lines if ln.concept == concept), None)


@dataclass
class FilingStructure:
    cik: str
    accession: str
    form: str
    url: str  # the filing folder
    statements: list[Statement] = field(default_factory=list)

    def statement(self, kind: str) -> Statement | None:
        return next((s for s in self.statements if s.kind == kind), None)


@dataclass(frozen=True)
class InstanceFact:
    concept: str
    value: float
    unit: str
    start: str  # "" for an instant (balance) fact
    end: str
    dims: tuple[tuple[str, str], ...] = ()  # (("srt:ProductOrServiceAxis", "nvda:DataCenterMember"),)
    decimals: str = ""


# ------------------------------------------------------------------------------------------- helpers
def concept_of_href(href: str) -> str:
    """``...us-gaap-2025.xsd#us-gaap_Assets`` -> ``us-gaap:Assets``."""
    frag = href.rsplit("#", 1)[-1]
    prefix, _, name = frag.partition("_")
    return f"{prefix}:{name}" if name else frag


def statement_kind(title: str) -> str:
    t = title.lower()
    if "parenthetical" in t:
        return "other"
    if "cash flow" in t:
        return "cash_flow"
    if any(w in t for w in ("balance sheet", "financial condition", "financial position")):
        return "balance"
    if "comprehensive" in t:
        return "comprehensive"
    if any(w in t for w in ("equity", "stockholders", "shareholders", "changes in capital")):
        return "equity"
    if any(w in t for w in ("income", "operations", "earnings")):
        return "income"
    return "other"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def statement_reports(filing_summary: bytes) -> list[tuple[str, str, str]]:
    """(role, short name, R-file) of each report under the "Statements" menu, in filing order."""
    root = ET.fromstring(filing_summary)
    out = []
    for rep in root.iter():
        if _local(rep.tag) != "Report":
            continue
        fields = {_local(c.tag): (c.text or "").strip() for c in rep}
        if fields.get("MenuCategory", "").lower() == "statements" and fields.get("Role"):
            out.append((fields["Role"], fields.get("ShortName", ""), fields.get("HtmlFileName", "")))
    return out


def labels(lab_xml: bytes) -> dict[str, dict[str, str]]:
    """concept -> {label role (last path part, e.g. "label", "terseLabel", "totalLabel"): text}."""
    root = ET.fromstring(lab_xml)
    out: dict[str, dict[str, str]] = {}
    for link in root.iter():
        if _local(link.tag) != "labelLink":
            continue
        locs: dict[str, str] = {}
        res: dict[str, list[tuple[str, str]]] = {}
        arcs: list[tuple[str, str]] = []
        for el in link:
            kind = _local(el.tag)
            if kind == "loc":
                locs[el.get(f"{XLINK}label", "")] = concept_of_href(el.get(f"{XLINK}href", ""))
            elif kind == "label":
                lang = el.get(XML_LANG, "en")
                if not lang.lower().startswith("en"):
                    continue
                role = el.get(f"{XLINK}role", "").rsplit("/", 1)[-1] or "label"
                res.setdefault(el.get(f"{XLINK}label", ""), []).append((role, (el.text or "").strip()))
            elif kind == "labelArc":
                arcs.append((el.get(f"{XLINK}from", ""), el.get(f"{XLINK}to", "")))
        for frm, to in arcs:
            concept = locs.get(frm)
            if concept:
                for role, text in res.get(to, []):
                    out.setdefault(concept, {}).setdefault(role, text)
    return out


def _arcs(xml: bytes, link_name: str, arc_name: str) -> dict[str, list[dict[str, Any]]]:
    """role -> arcs [{from, to, order, weight, preferred}] with loc labels resolved to concepts."""
    root = ET.fromstring(xml)
    out: dict[str, list[dict[str, Any]]] = {}
    for link in root.iter():
        if _local(link.tag) != link_name:
            continue
        role = link.get(f"{XLINK}role", "")
        locs = {
            el.get(f"{XLINK}label", ""): concept_of_href(el.get(f"{XLINK}href", ""))
            for el in link
            if _local(el.tag) == "loc"
        }
        for el in link:
            if _local(el.tag) != arc_name:
                continue
            frm, to = locs.get(el.get(f"{XLINK}from", "")), locs.get(el.get(f"{XLINK}to", ""))
            if not frm or not to:
                continue
            out.setdefault(role, []).append(
                {
                    "from": frm,
                    "to": to,
                    "order": float(el.get("order") or 0),
                    "weight": float(el.get("weight") or 0),
                    "preferred": (el.get("preferredLabel") or "").rsplit("/", 1)[-1],
                }
            )
    return out


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()  # str patterns: \s also matches no-break spaces


def _label(concept: str, preferred: str, labs: dict[str, dict[str, str]]) -> str:
    known = labs.get(concept, {})
    for role in (preferred, "label", "terseLabel", "verboseLabel"):
        if role and known.get(role):
            return _clean(known[role])
    # no label file entry: split the concept name into words
    name = concept.split(":", 1)[-1].removesuffix("Abstract")
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).capitalize()


def statement_lines(
    role: str,
    pre: dict[str, list[dict[str, Any]]],
    cal: dict[str, list[dict[str, Any]]],
    labs: dict[str, dict[str, str]],
) -> list[StatementLine]:
    """The presentation tree of one statement as an ordered, indented list of lines."""
    arcs = pre.get(role, [])
    children: dict[str, list[dict[str, Any]]] = {}
    targets = set()
    for a in arcs:
        children.setdefault(a["from"], []).append(a)
        targets.add(a["to"])
    for kids in children.values():
        kids.sort(key=lambda a: a["order"])
    roots = [c for c in dict.fromkeys(a["from"] for a in arcs) if c not in targets]
    calc: dict[str, tuple[str, float]] = {}
    for crole in [role, *[r for r in cal if r != role]]:  # the statement's own role first
        for a in cal.get(crole, []):
            calc.setdefault(a["to"], (a["from"], a["weight"]))
    out: list[StatementLine] = []

    def walk(concept: str, preferred: str, depth: int, parent: str, seen: frozenset[str]) -> None:
        if concept in seen:
            return  # a cycle in a malformed linkbase
        name = concept.split(":", 1)[-1]
        if name.endswith(_SKIP_SUBTREE_SUFFIXES):
            return
        shown = not name.endswith(_SKIP_SUFFIXES)
        if shown:
            cparent, weight = calc.get(concept, ("", 0.0))
            out.append(
                StatementLine(
                    concept=concept,
                    label=_label(concept, preferred, labs),
                    depth=depth,
                    order=len(out),
                    parent=parent,
                    abstract=name.endswith("Abstract"),
                    total=preferred == ROLE_TOTAL,
                    calc_parent=cparent,
                    weight=weight,
                    negated=preferred.lower().startswith("negated"),
                )
            )
        for a in children.get(concept, []):
            walk(
                a["to"],
                a["preferred"],
                depth + 1 if shown else depth,
                concept if shown else parent,
                seen | {concept},
            )

    for r in roots:
        walk(r, "", 0, "", frozenset())
    # the statement's own root heading ("Statement of Financial Position [Abstract]") adds nothing
    if out and out[0].abstract and out[0].depth == 0 and sum(1 for ln in out if ln.depth == 0) == 1:
        root = out[0].concept
        out = [
            StatementLine(
                concept=ln.concept,
                label=ln.label,
                depth=ln.depth - 1,
                order=i,
                parent="" if ln.parent == root else ln.parent,
                abstract=ln.abstract,
                total=ln.total,
                calc_parent=ln.calc_parent,
                weight=ln.weight,
                negated=ln.negated,
            )
            for i, ln in enumerate(out[1:])
        ]
    return out


def statement_members(role: str, pre: dict[str, list[dict[str, Any]]]) -> dict[str, list[str]]:
    """Axis -> member concepts (in presentation order) of one statement's table. The domain itself (the
    total) is not a member line; members nested under another member are listed after it."""
    arcs = pre.get(role, [])
    children: dict[str, list[dict[str, Any]]] = {}
    for a in arcs:
        children.setdefault(a["from"], []).append(a)
    for kids in children.values():
        kids.sort(key=lambda a: a["order"])
    out: dict[str, list[str]] = {}

    def collect(concept: str, axis: str, seen: frozenset[str]) -> None:
        for a in children.get(concept, []):
            to = a["to"]
            if to in seen:
                continue
            if to.endswith("Member") and to not in out[axis]:
                out[axis].append(to)
            collect(to, axis, seen | {to})

    for concept in dict.fromkeys(a["from"] for a in arcs):
        if concept.endswith("Axis") and concept not in out:
            out[concept] = []
            collect(concept, concept, frozenset({concept}))
    return {axis: ms for axis, ms in out.items() if ms}


def calc_children(role: str, cal: dict[str, list[dict[str, Any]]]) -> dict[str, list[str]]:
    """Subtotal -> child concepts, from the first role (the statement's own first) that defines it."""
    out: dict[str, list[str]] = {}
    for crole in [role, *[r for r in cal if r != role]]:
        mine: dict[str, list[str]] = {}
        for a in cal.get(crole, []):
            mine.setdefault(a["from"], []).append(a["to"])
        for parent, kids in mine.items():
            out.setdefault(parent, kids)
    return out


def parse_structure(
    filing_summary: bytes, pre_xml: bytes, cal_xml: bytes | None, lab_xml: bytes | None
) -> list[Statement]:
    pre = _arcs(pre_xml, "presentationLink", "presentationArc")
    cal = _arcs(cal_xml, "calculationLink", "calculationArc") if cal_xml else {}
    labs = labels(lab_xml) if lab_xml else {}
    out = []
    for role, title, report in statement_reports(filing_summary):
        lines = statement_lines(role, pre, cal, labs)
        if lines:
            out.append(
                Statement(
                    role,
                    title,
                    statement_kind(title),
                    report,
                    lines,
                    statement_members(role, pre),
                    calc_children(role, cal),
                )
            )
    return out


def instance_facts(instance_xml: bytes, concepts: set[str] | None = None) -> list[InstanceFact]:
    """Numeric facts of an XBRL instance (``*_htm.xml``), with period and dimensions."""
    root = ET.fromstring(instance_xml)
    ns_prefix: dict[str, str] = {}
    for _event, (prefix, uri) in ET.iterparse(io.BytesIO(instance_xml), events=("start-ns",)):
        ns_prefix.setdefault(uri, prefix)
    contexts: dict[str, tuple[str, str, tuple[tuple[str, str], ...]]] = {}
    units: dict[str, str] = {}
    for el in root:
        tag = _local(el.tag)
        if tag == "context":
            start = end = ""
            members: list[tuple[str, str]] = []
            for sub in el.iter():
                st = _local(sub.tag)
                if st in ("startDate",):
                    start = (sub.text or "").strip()
                elif st in ("endDate", "instant"):
                    end = (sub.text or "").strip()
                elif st == "explicitMember":
                    members.append((sub.get("dimension", ""), (sub.text or "").strip()))
            contexts[el.get("id", "")] = (start, end, tuple(sorted(members)))
        elif tag == "unit":
            measures = [(m.text or "").split(":")[-1] for m in el.iter() if _local(m.tag) == "measure"]
            units[el.get("id", "")] = "/".join(measures)
    out = []
    for el in root:
        ref = el.get("contextRef")
        if not ref or el.get("unitRef") is None or ref not in contexts:
            continue
        uri = el.tag[1:].split("}", 1)[0] if el.tag.startswith("{") else ""
        concept = f"{ns_prefix.get(uri, '')}:{_local(el.tag)}"
        if concepts is not None and concept not in concepts:
            continue
        try:
            value = float((el.text or "").strip())
        except ValueError:
            continue
        start, end, dims = contexts[ref]
        out.append(
            InstanceFact(
                concept, value, units.get(el.get("unitRef", ""), ""), start, end, dims, el.get("decimals", "")
            )
        )
    return most_precise(out)


def precision(decimals: str) -> float:
    """XBRL ``decimals`` as a number to compare: ``INF`` (exact) first, then the highest; missing last."""
    text = (decimals or "").strip().upper()
    if text == "INF":
        return float("inf")
    try:
        return float(int(text))
    except ValueError:
        return float("-inf")


def most_precise(facts: list[InstanceFact]) -> list[InstanceFact]:
    """One fact per concept, unit, period and dimensions: the most precise one.

    A filing can tag the same amount twice: exactly in a statement (``10,979`` million, decimals -6) and
    rounded in a note (``$11.0 billion``, decimals -8). Without this the later, rounded fact could win.
    Ties keep the first in document order; the result keeps document order."""
    best: dict[tuple[str, str, str, str, tuple[tuple[str, str], ...]], int] = {}
    for i, f in enumerate(facts):
        key = (f.concept, f.unit, f.start, f.end, f.dims)
        j = best.get(key)
        if j is None or precision(f.decimals) > precision(facts[j].decimals):
            best[key] = i
    keep = set(best.values())
    return [f for i, f in enumerate(facts) if i in keep]


# ------------------------------------------------------------------------------------------- fetching
def _get(client: SecClient, cik: str, accession: str, name: str) -> bytes:
    path = client.cache_dir / "sec" / "archive" / accession / name
    if path.is_file():
        return path.read_bytes()
    url = filing_url(cik, accession, name) if name != "index.json" else filing_url(cik, accession) + name
    body = client.fetch_raw(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return body


def filing_files(client: SecClient, cik: str, accession: str) -> list[str]:
    try:
        index = json.loads(_get(client, cik, accession, "index.json"))
    except ValueError as exc:
        raise SecError(f"Filing index for {accession} is not JSON") from exc
    return [str(it.get("name", "")) for it in index.get("directory", {}).get("item", [])]


def _pick(files: list[str], suffix: str) -> str | None:
    return next((f for f in files if f.lower().endswith(suffix)), None)


def latest_filings(submissions: dict[str, Any], forms: tuple[str, ...], n: int = 1) -> list[tuple[str, str]]:
    """(accession, form) of the latest ``n`` filings of the given forms, newest first."""
    recent = submissions.get("filings", {}).get("recent", {})
    out = []
    for accn, form in zip(recent.get("accessionNumber", []), recent.get("form", []), strict=False):
        if form in forms:
            out.append((accn, form))
            if len(out) >= n:
                break
    return out


def structure(client: SecClient, cik: str | int, accession: str, form: str = "") -> FilingStructure:
    """The face statements of one filing, read from its own linkbases."""
    c = pad_cik(cik)
    files = filing_files(client, c, accession)
    pre = _pick(files, "_pre.xml")
    if not pre or "FilingSummary.xml" not in files:
        raise SecError(f"{accession} has no XBRL presentation linkbase (filed before XBRL?)")
    cal, lab = _pick(files, "_cal.xml"), _pick(files, "_lab.xml")
    statements = parse_structure(
        _get(client, c, accession, "FilingSummary.xml"),
        _get(client, c, accession, pre),
        _get(client, c, accession, cal) if cal else None,
        _get(client, c, accession, lab) if lab else None,
    )
    return FilingStructure(c, accession, form, filing_url(c, accession), statements)


def filing_labels(client: SecClient, cik: str | int, accession: str) -> dict[str, dict[str, str]]:
    """The filing's label linkbase: concept / member -> {label role: text}."""
    c = pad_cik(cik)
    lab = _pick(filing_files(client, c, accession), "_lab.xml")
    return labels(_get(client, c, accession, lab)) if lab else {}


def filing_instance(client: SecClient, cik: str | int, accession: str) -> list[InstanceFact]:
    c = pad_cik(cik)
    files = filing_files(client, c, accession)
    inst = _pick(files, "_htm.xml") or next(
        (
            f
            for f in files
            if f.endswith(".xml") and not re.search(r"_(pre|cal|lab|def)\.xml$|FilingSummary", f)
        ),
        None,
    )
    if not inst:
        raise SecError(f"{accession} has no XBRL instance document")
    return instance_facts(_get(client, c, accession, inst))
