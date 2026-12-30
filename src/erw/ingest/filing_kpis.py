"""The KPIs a company names in its own filings: MD&A of its 10-K / 10-Q, and its earnings release.

Design: docs/design/company-first-industry-fit.md, step 2. The SEC asks companies to discuss in MD&A the
key performance indicators management uses, and the quarterly earnings release (8-K item 2.02, exhibit
99.1) carries their operating-metrics tables. Those are the most direct statement of which measures
matter for this company, whatever its industry code says. Rules only, no AI service.

Three kinds of evidence, each with the sentence or table row it came from:

* ``named``: management calls it a key metric ("ARR was the key performance metric our management used",
  "Key metrics we use include X, Y and Z", "we use X to evaluate"), or it sits under a "Key Metrics" /
  "Key Performance Indicators" / "Operating Metrics" heading;
* ``table``: a table row whose label reads as an operating measure (stores, deliveries, occupancy...);
* ``stated``: a sentence giving a measure a value ("comparable sales increased 4.2%").

Keys come from the shared vocabulary (:mod:`erw.ingest.kpi_vocab`) with the company's own names removed,
so "Total Acme ARR" in a filing and "ARR" in a broker's table are one measure. Standard lines (revenue,
EPS, margins) are never part of this list: they always apply.

Results are cached per company next to the other SEC files; readers use the cache and never go to the
network themselves (:func:`cached`); an agent run refreshes it (:func:`refresh`).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any

from erw.ingest import kpi_vocab as kv
from erw.ingest.company_identity import CompanyIdentity

VERSION = 1
ANNUAL, QUARTERLY = ("10-K", "20-F", "40-F"), ("10-Q",)

ITEM_7 = (r"item\s*7\s*[.:\-–—]?\s*management.s\s*discussion", r"item\s*(?:7a|8)\s*[.:\-–—]?\s*\w")
ITEM_2 = (r"item\s*2\s*[.:\-–—]?\s*management.s\s*discussion", r"item\s*(?:3|4)\s*[.:\-–—]?\s*\w")

_KIND = r"(?:performance |operating |business |financial |non-financial )?"
_METRIC = r"(?:metrics?|indicators?|measures?)"
KEY_HEADING = re.compile(
    rf"(?im)^\s*(?:our )?(?:key|selected|supplemental|other) {_KIND}(?:{_METRIC}|operating data|statistics)"
    rf"(?: and [a-z -]{{3,40}})?\s*:?\s*$|^\s*(?:operating|business|performance) (?:metrics|statistics|"
    rf"highlights|data)\s*:?\s*$|^\s*key performance indicators\s*:?\s*$"
)
# "<Label> ("ABBR") was the key performance metric ..."
NAMED_BEFORE = re.compile(
    r"(?P<label>[A-Z][\w&/’'-]*(?: [\w&/’'-]+){0,6}?)"
    r"(?:\s*\(\s*[“\"']?(?P<abbr>[A-Za-z][\w-]{1,14})[”\"']?\s*\))?"
    rf"\s+(?:is|are|was|were|remains?)\s+(?:the|a|an|our|one of (?:the|our))\s+(?:primary |main |principal |most "  # noqa: E501
    rf"important )?key\s+{_KIND}{_METRIC}"
)  # the label starts with a capital; the rest of the sentence is lower case in filings
# "The key performance metric used by management ... is <Label>[, <Label> and <Label>]"
NAMED_AFTER = re.compile(
    rf"\bkey\s+{_KIND}{_METRIC}\b[^.:;]{{0,140}}?(?:\b(?:is|are|was|were|include[sd]?|including)\b|:)\s+"
    r"(?P<list>[^.;]{3,220})",
    re.I,
)
# "we use <Label>[, <Label> and <Label>] to evaluate / as a key measure"
WE_USE = re.compile(
    r"\b(?:we|management)\s+(?:also\s+)?(?:use[sd]?|monitors?|tracks?|reviews?|considers?|measures?|"
    r"evaluates?)\s+(?P<list>[^.;]{3,160}?)\s+(?:to (?:evaluate|assess|measure|manage|monitor|understand|"
    rf"gauge|analy[sz]e)|as (?:a |an |our )?(?:key |primary |important )?{_METRIC})",
    re.I,
)
# a table row as the filing's text has it: the label glued to the first figure ("Paid memberships81,000 76,200")  # noqa: E501
# Each figure is an atomic group, (?>...): without it "9,055" can also be read as "9", "0", "55" and so on,
# and a wide row with a dash in it took the matcher minutes (longer with every digit). Decimals glued to
# the next column ("463.4474.9") are one group.
TABLE_ROW = re.compile(
    r"^(?P<label>[A-Za-z][A-Za-z0-9 &/,'’.()-]{2,70}?)\s*"
    r"(?P<nums>(?>[($]{0,2}\s?\d[\d,]*(?:\.\d{2}[\d,]*)*(?:\.\d+)?\s?\)?(?:\s?%%?|x|bps)?\s*){1,10})$"
)
LIST_STOP = re.compile(
    r",?\s+(?:which|that|as (?:defined|described|discussed|we)|defined as|calculated|because|since|"
    r"in order|each of|all of)\b|\(",
    re.I,
)
LEAD = re.compile(
    r"^(?:(?:and|or|our|the|a|an|its|their|both|also|total|certain|other|such as|metrics such as|"
    r"measures such as|non-gaap|gaap|the following|following)\s+)+",
    re.I,
)
NOT_A_LABEL = re.compile(
    r"\b(?:estimates?|judg(?:e)?ments?|assumptions?|following|below|above|table|information|results|"
    r"factors|trends|things|variety|number of|combination|basis|approach|methods?|models?|data|"
    r"forward-looking|statements?)\b",
    re.I,
)


@dataclass(frozen=True)
class Found:
    key: str
    label: str
    kind: str  # named | table | stated
    source: str  # mdna | earnings_release
    form: str = ""
    accession: str = ""
    period: str = ""  # the filing's report date
    quote: str = ""


def _quote(text: str, limit: int = 200) -> str:
    t = re.sub(r"\s+", " ", text).strip()
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def mdna(text: str, form: str) -> str:
    """Management's discussion of a 10-K (Item 7) or 10-Q (Part I, Item 2); "" when not found."""
    from erw.agents.stage2_sources import _section

    start, end = ITEM_2 if form in QUARTERLY else ITEM_7
    return _section(text, start, end)


def _key(label: str, promote: bool) -> str:
    """The measure key of a printed label under the current identity context; ``promote``: management
    itself called it a key metric, so a label the vocabulary does not know is still a KPI."""
    from erw.ingest import research_extract as rx

    clean = LEAD.sub("", rx.drop_company(label).strip(" ,:;-")).strip()
    if len(clean) < 3 or len(clean.split()) > 7 or NOT_A_LABEL.search(clean):
        return ""
    std, _basis = rx.metric_of(clean)
    if std.startswith(("kpi.", "seg.", "fin.")):
        key = re.sub(r"_growth$", "", std)
    elif std:
        return ""  # a standard line: always applies, not part of the list
    else:
        key = re.sub(r"_growth$", "", kv.canonical(clean))
    if not key or key == "seg.total":
        return ""
    if key.startswith("fin.") and not kv.family_of(key):
        return "kpi." + key[4:] if promote and not kv.FIN_LINE.search(clean) else ""
    return key


def _items(listing: str) -> list[str]:
    cut = LIST_STOP.search(listing)
    body = listing[: cut.start()] if cut else listing
    parts = re.split(r",\s*(?:and\s+|or\s+)?|\s+and\s+|\s+or\s+", body)
    return [p.strip() for p in parts if p.strip()]


def scan(text: str, source: str, identity: CompanyIdentity | None = None, **meta: str) -> list[Found]:
    """The measures a filing text names, tabulates or states. ``meta``: form, accession, period."""
    from erw.ingest import research_extract as rx

    out: dict[tuple[str, str], Found] = {}

    def add(label: str, kind: str, quote: str, promote: bool = False) -> None:
        key = _key(label, promote)
        if key and (key, kind) not in out:
            shown = LEAD.sub("", rx.drop_company(label).strip(" ,:;-")).strip()
            out[(key, kind)] = Found(key, shown, kind, source, quote=_quote(quote), **meta)

    def add_named_before(label: str, quote: str) -> None:
        # the label was read backwards from "is a key metric": drop leading words until the vocabulary
        # knows what is left ("During the year Net revenue retention" -> "Net revenue retention")
        words = label.split()
        for i in range(len(words)):
            tail = " ".join(words[i:])
            if kv.family_of(_key(tail, False) or "x.none") or i == len(words) - 1 and len(words) == 1:
                add(tail, "named", quote, promote=True)
                return
        add(" ".join(words[-4:]), "named", quote, promote=True)

    with rx.using(identity):
        # paragraph by paragraph: a heading and the paragraph under it are not one sentence
        paragraphs = [p for p in re.split(r"\n\s*\n|\n(?=[A-Z])", text) if p.strip()]
        for s in (s for p in paragraphs for s in rx.sentences(p)):
            for m in NAMED_BEFORE.finditer(s):
                add_named_before(m.group("label"), s)
                if m.group("abbr"):
                    add(m.group("abbr"), "named", s, promote=True)
            for m in NAMED_AFTER.finditer(s):
                for item in _items(m.group("list")):
                    add(item, "named", s, promote=True)
            for m in WE_USE.finditer(s):
                for item in _items(m.group("list")):
                    add(item, "named", s)
            if re.search(r"\d", s):
                for st in rx.general_kpis(s, meta.get("period", ""), 0):
                    add(st.label, "stated", s)
        lines = text.splitlines()
        under_heading = 0  # table rows right under a "Key metrics" heading are named by that heading
        for raw in lines:
            line = raw.strip()
            if KEY_HEADING.match(line):
                under_heading = 40
                continue
            under_heading = max(under_heading - 1, 0) if line else under_heading
            row = TABLE_ROW.match(line) if line and len(line) <= 160 else None
            if row and not re.search(r"\b(?:19|20)\d\d\b", row.group("label")):
                kind = "named" if under_heading else "table"
                add(row.group("label"), kind, line, promote=bool(under_heading))
    return list(out.values())


# ------------------------------------------------------------------ fetching and the per-company cache
def _cache_path(client: Any, cik: str | int) -> Any:
    from erw.ingest.sec import pad_cik

    return client.cache_dir / "sec" / f"filing_kpis_{pad_cik(cik)}.json"


def _pick_filings(sub: dict[str, Any], annual: int, quarterly: int, releases: int) -> list[dict[str, str]]:
    recent = sub.get("filings", {}).get("recent", {})
    want = {"annual": annual, "quarterly": quarterly, "release": releases}
    out = []
    for i, form in enumerate(recent.get("form", [])):
        items = (recent.get("items") or [""] * (i + 1))[i] or ""
        kind = (
            "annual"
            if form in ANNUAL
            else "quarterly"
            if form in QUARTERLY
            else "release"
            if form == "8-K" and "2.02" in items
            else ""
        )
        if not kind or want[kind] <= 0:
            continue
        want[kind] -= 1
        out.append(
            {
                "kind": kind,
                "form": form,
                "accession": recent["accessionNumber"][i],
                "period": (recent.get("reportDate") or [""] * (i + 1))[i] or recent["filingDate"][i],
                "document": (recent.get("primaryDocument") or [""] * (i + 1))[i] or "",
            }
        )
    return out


def _release_exhibit(files: list[str]) -> str:
    """The earnings-release exhibit among a filing's files (exhibit 99.1)."""
    htm = [f for f in files if f.lower().endswith((".htm", ".html"))]
    for pat in (
        r"ex[-_]?99[-_.]?0?1|exhibit99[-_.]?0?1",
        r"ex[-_]?99|exhibit[-_]?99",
        r"press|earnings|release",
    ):
        hit = next((f for f in htm if re.search(pat, f, re.I)), "")
        if hit:
            return hit
    return ""


def read_company(
    client: Any, cik: str | int, sub: dict[str, Any], annual: int = 1, quarterly: int = 2, releases: int = 2
) -> list[Found]:
    """Read the latest annual report, quarterly reports and earnings releases (text cached by the SEC
    client's folder). Raises :class:`erw.ingest.sec.SecError` when EDGAR refuses or is unreachable."""
    from erw.agents.stage2_sources import filing_text
    from erw.ingest import company_identity as ci
    from erw.ingest.filing import filing_files
    from erw.ingest.sec import filing_url, pad_cik

    identity = ci.from_submissions(sub)
    found: list[Found] = []
    for f in _pick_filings(sub, annual, quarterly, releases):
        accn, meta = f["accession"], {"form": f["form"], "accession": f["accession"], "period": f["period"]}
        if f["kind"] == "release":
            name = _release_exhibit(filing_files(client, pad_cik(cik), accn))
            if not name:
                continue
            key = f"ex_{accn}_{re.sub(r'[^A-Za-z0-9]', '_', name)}"
            text = filing_text(client, filing_url(cik, accn, name), key)
            found += scan(text, "earnings_release", identity, **meta)
        elif f["document"]:
            text = mdna(filing_text(client, filing_url(cik, accn, f["document"]), f"doc_{accn}"), f["form"])
            found += scan(text, "mdna", identity, **meta)
    return found


def cached(client: Any, cik: str | int) -> list[Found]:
    """What :func:`refresh` last read for the company ([] when never read). No network."""
    try:
        data = json.loads(_cache_path(client, cik).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if data.get("version") != VERSION:
        return []
    return [Found(**f) for f in data.get("found", [])]


def refresh(client: Any, cik: str | int, sub: dict[str, Any] | None = None) -> list[Found]:
    """Read the company's latest filings again when a new one has arrived (or never read); else the cache."""
    sub = sub or client.submissions(cik)
    picks = [f["accession"] for f in _pick_filings(sub, 1, 2, 2)]
    path = _cache_path(client, cik)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") == VERSION and data.get("accessions") == picks:
            return [Found(**f) for f in data.get("found", [])]
    except (OSError, ValueError):
        pass
    found = read_company(client, cik, sub)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": VERSION, "accessions": picks, "found": [asdict(f) for f in found]}),
        encoding="utf-8",
    )
    return found


__all__ = ["Found", "cached", "mdna", "read_company", "refresh", "scan"]
