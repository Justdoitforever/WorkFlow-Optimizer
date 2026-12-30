"""Growth that includes an acquisition or a divestiture, for any SEC filer.

A year's growth in revenue, in a balance (loans, deposits, remaining performance obligation) or in a KPI
is not a trend when part of it was bought. Two readings, both from the company's own filings:

* :func:`deals` reads the size of each year's deals from the XBRL facts every filer tags (goodwill acquired,
  cash paid for businesses, proceeds from divestitures). It says *that* a year includes a deal, and how
  large; it does not say how much of revenue came from it (companyfacts leaves out the per-deal facts).
* :func:`scan` reads the annual report's own sentences for the numbers that split organic from acquired:
  what an acquisition contributed to a measure ("the acquisition of X contributed approximately $399
  million of revenue in fiscal 2026", "includes approximately $2.2 billion of remaining performance
  obligation related to X") and the growth the company states itself on an organic or constant-currency
  basis.

Which measures are looked for comes from the industry library (``acquired_measures`` of the company's
module: loans and deposits for a bank, remaining performance obligation and ARR for software, stores for
a retailer); revenue is looked for in every industry.

Rules (AGENTS.md, "A source that cannot be read is reported, never guessed around"):

* a figure is taken only from a sentence about an acquisition (it has the word, or names a business the
  same filing says was acquired) that names the measure itself, not a part of it;
* two different figures for the same measure, deal and year are not reconciled: none is used, and that is
  said;
* a year with a material deal and no such figure is flagged, and its growth is left as reported;
* a filing that cannot be read gives no figure and a sentence saying so (:func:`read_company` raises).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

# a deal is material when the cash paid, the goodwill acquired or the proceeds reach this share of revenue
MATERIAL = 0.05
REVENUE = {
    "key": "revenue",
    "label": "Revenue",
    "kind": "flow",
    "unit": "USD",
    "phrases": ["total revenues", "total revenue", "net revenues", "net revenue", "net sales", "revenues"]
    + ["revenue", "sales"],
}
DEAL_FACTS = (
    (
        "cash_paid",
        "Cash paid for acquisitions, net of cash acquired",
        "PaymentsToAcquireBusinessesNetOfCashAcquired",
    ),
    ("goodwill", "Goodwill acquired in the year", "GoodwillAcquiredDuringPeriod"),
    ("divested", "Proceeds from divestitures of businesses", "ProceedsFromDivestitureOfBusinesses"),
)
ACQ_WORD = re.compile(r"\b(acquisitions?|acquired|business combinations?|merger)\b", re.I)
NAME = (
    r"((?:[A-Z][\w&.\-’']*|of|and|&)(?:\s+(?:[A-Z][\w&.\-’']*|of|&)){0,4}?)"
    r"(?=,?\s+(?:Inc|Corp|Corporation|Ltd|LLC|L\.P|Co|Company|Group|Holdings|plc|N\.V|S\.A)\b|[,.;(]|\s+(?:in|on|for|closed|contributed|was|is|and)\b|$)"
)
ACQUIREE = re.compile(
    r"(?:acquisition of|acquired (?:all (?:of the )?outstanding (?:stock|shares|equity interests?) of|"
    r"substantially all (?:of )?the assets of)?|merger with)\s+" + NAME
)
NOT_A_NAME = {"The", "A", "An", "Our", "We", "In", "On", "Company", "Certain", "Businesses", "Assets", "All"}
AMOUNT = r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*(million|billion|thousand)?"
PCT = r"(\d{1,3}(?:\.\d+)?)\s?(?:%|percent)"
MULT = {"million": 1.0, "billion": 1000.0, "thousand": 0.001, None: 1e-6, "": 1e-6}
OWNERS = r"(?:(?:our|its|the company’s|the company's|total|consolidated|period-end|ending)\s+)*"


@dataclass(frozen=True)
class Deal:
    """What the XBRL facts say about one fiscal year's deals, in $ millions."""

    end: str
    key: str  # cash_paid | goodwill | divested
    label: str
    value: float
    concept: str
    form: str = ""
    accession: str = ""
    filed: str = ""
    start: str = ""


@dataclass(frozen=True)
class Stated:
    """One figure the filing states: what a deal contributed to a measure, or a growth rate on another
    basis. ``value`` is $ millions (or a count) for ``acquired``, a fraction for the growth kinds."""

    kind: str  # acquired | organic_growth | cc_growth
    measure: str
    label: str
    value: float
    unit: str  # USD | count | pure
    stock: bool
    quote: str
    deal: str = ""
    form: str = ""
    accession: str = ""
    filed: str = ""
    period: str = ""  # the filing's fiscal year end
    url: str = ""


@dataclass
class Reading:
    stated: list[Stated] = field(default_factory=list)
    unclear: list[str] = field(default_factory=list)  # seen, not used, and why

    def as_dict(self) -> dict[str, Any]:
        return {"stated": [asdict(s) for s in self.stated], "unclear": list(self.unclear)}


def measures(module_id: str | None = None) -> list[dict[str, Any]]:
    """Revenue, plus the measures the company's industry module says deals change."""
    from erw.ingest import industry_library

    return [dict(REVENUE)] + industry_library.acquired_measures(module_id)


# ------------------------------------------------------------------------------------------ XBRL
def deals(companyfacts: dict[str, Any], fy_ends: list[str] | None = None) -> list[Deal]:
    """Each fiscal year's deal sizes as filed (annual facts only; the latest filing of a year wins). A stock
    deal shows cash paid as a negative number (cash acquired exceeds cash paid): its size is kept as filed,
    and :func:`material` reads its absolute value."""
    gaap = (companyfacts.get("facts") or {}).get("us-gaap") or {}
    out: list[Deal] = []
    for key, label, concept in DEAL_FACTS:
        best: dict[str, dict[str, Any]] = {}
        for unit, rows in ((gaap.get(concept) or {}).get("units") or {}).items():
            if unit != "USD":
                continue
            for r in rows:
                start, end = str(r.get("start") or ""), str(r.get("end") or "")
                if not start or not end or str(r.get("form", "")) not in ("10-K", "10-K/A", "20-F", "40-F"):
                    continue
                days = (_ord(end) - _ord(start)) if _ord(end) and _ord(start) else 0
                if not 340 <= days <= 380 or (fy_ends is not None and end not in fy_ends):
                    continue
                if end not in best or str(r.get("filed", "")) > str(best[end].get("filed", "")):
                    best[end] = r
        for end, r in sorted(best.items()):
            v = r.get("val")
            if isinstance(v, (int, float)) and v:
                out.append(
                    Deal(
                        end=end,
                        key=key,
                        label=label,
                        value=float(v) / 1e6,
                        concept=concept,
                        form=str(r.get("form", "")),
                        accession=str(r.get("accn", "")),
                        filed=str(r.get("filed", "")),
                        start=str(r.get("start", "")),
                    )
                )
    return out


def _ord(date: str) -> int:
    from datetime import date as d

    try:
        return d.fromisoformat(date).toordinal()
    except ValueError:
        return 0


def material(sizes: dict[str, float], revenue: float | None) -> tuple[bool, float]:
    """(material?, largest deal figure as a share of revenue) for one year's deal sizes."""
    if not revenue or revenue <= 0:
        return False, 0.0
    share = max((abs(v) for v in sizes.values()), default=0.0) / revenue
    return share >= MATERIAL, share


# ------------------------------------------------------------------------------------------ text
def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.;])\s+(?=[A-Z(•])|\n+", text) if s.strip()]


def acquirees(text: str) -> list[str]:
    """Names of the businesses the filing says were acquired."""
    names: dict[str, int] = {}
    for m in ACQUIREE.finditer(text):
        name = m.group(1).strip(" ,.")
        first = name.split()[0] if name.split() else ""
        if len(name) < 3 or first in NOT_A_NAME or not first[:1].isupper():
            continue
        names[name] = names.get(name, 0) + 1
    return sorted(names, key=lambda n: (-names[n], n))


def _measure_re(ms: list[dict[str, Any]]) -> re.Pattern[str]:
    phrases = sorted({p.lower() for m in ms for p in m["phrases"]}, key=len, reverse=True)
    return re.compile(r"\b(" + "|".join(re.escape(p) for p in phrases) + r")\b", re.I)


def _by_phrase(ms: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {p.lower(): m for m in ms for p in m["phrases"]}


def scan(text: str, ms: list[dict[str, Any]] | None = None, **meta: str) -> Reading:
    """Read one annual report's text. ``meta`` (form, accession, filed, period, url) is copied onto each
    figure."""
    ms = ms or [dict(REVENUE)]
    by_phrase, any_measure = _by_phrase(ms), _measure_re(ms)
    names = acquirees(text)
    name_re = re.compile(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b") if names else None
    money = [m for m in ms if m.get("unit", "USD") == "USD"]
    counts = [m for m in ms if m.get("unit") == "count"]
    money_re = _measure_re(money) if money else None
    count_re = _measure_re(counts) if counts else None
    found: list[Stated] = []
    reading = Reading()
    for s in _sentences(text):
        if len(s) > 700:
            continue
        low = s.lower()
        named = name_re.search(s) if name_re else None
        deal = named.group(1) if named else ""
        if ACQ_WORD.search(s) or named:
            # "... contributed approximately $399 million of revenue ...", "includes approximately $2.2
            # billion of remaining performance obligation related to X", "added $1.2 billion to deposits"
            if money_re and re.search(r"\b(contribut|includ|added|adding)", low):
                amounts = list(
                    re.finditer(
                        AMOUNT
                        + r"(?:\s+and\s+"
                        + AMOUNT
                        + r")?\s+(?:of|in|to)\s+"
                        + OWNERS
                        + r"("
                        + money_re.pattern[3:-3]
                        + r")\b(?!\s+(?:growth|recognized))",
                        s,
                        re.I,
                    )
                )
                for m in amounts:
                    if m.group(3):  # "$470 million and $1.4 billion ... three and nine months": two periods
                        continue
                    spec = by_phrase[m.group(5).lower()]
                    value = float(m.group(1).replace(",", "")) * MULT[(m.group(2) or "").lower() or None]
                    found.append(_stated("acquired", spec, value, s, deal, meta))
            if count_re and re.search(r"\b(acquir|added|adding|contribut)", low):
                for m in re.finditer(r"\b(\d[\d,]*)\s+" + r"(" + count_re.pattern[3:-3] + r")\b", s, re.I):
                    spec = by_phrase[m.group(2).lower()]
                    found.append(_stated("acquired", spec, float(m.group(1).replace(",", "")), s, deal, meta))
        for kind, basis in (
            (
                "organic_growth",
                r"organic(?:ally)?|on an organic basis|excluding (?:the impact of )?acquisitions",
            ),
            ("cc_growth", r"(?:in|on a|at) constant[- ]currency(?: basis)?|constant[- ]currency"),
        ):
            if not re.search(basis, low):
                continue
            for value, phrase in _growth(s, basis, any_measure):
                found.append(_stated(kind, by_phrase[phrase], value, s, "", meta, pure=True))
    # one figure per kind, measure and deal: a rounder repeat of the same number is the same statement
    groups: dict[tuple[str, str, str], list[Stated]] = {}
    for st in found:
        groups.setdefault((st.kind, st.measure, st.deal), []).append(st)
    for (kind, _measure, deal), items in groups.items():
        best = max(items, key=lambda x: _digits(x.value))
        if all(_same(x.value, best.value, pure=kind != "acquired") for x in items):
            reading.stated.append(best)
        else:
            vals = ", ".join(sorted({_show(x) for x in items}))
            what = {
                "acquired": "acquired",
                "organic_growth": "organic growth",
                "cc_growth": "constant-currency growth",
            }
            reading.unclear.append(
                f"{best.label} ({what[kind]}{', ' + deal if deal else ''}): the "
                f"{meta.get('form') or 'filing'} states more than one figure ({vals}), so none was used."
            )
    # an unnamed figure next to named ones for the same measure may be their total or one of them: unclear
    for (kind, _measure), items in _regroup(reading.stated).items():
        if kind == "acquired" and len(items) > 1 and any(not x.deal for x in items):
            for x in items:
                reading.stated.remove(x)
            reading.unclear.append(
                f"{items[0].label} (acquired): figures for named deals and an unnamed one "
                f"({', '.join(_show(x) for x in items)}) may overlap, so none was used."
            )
    return reading


def _regroup(stated: list[Stated]) -> dict[tuple[str, str], list[Stated]]:
    out: dict[tuple[str, str], list[Stated]] = {}
    for s in stated:
        out.setdefault((s.kind, s.measure), []).append(s)
    return out


def _growth(s: str, basis: str, any_measure: re.Pattern[str]) -> list[tuple[float, str]]:
    """(growth, measure phrase) pairs a sentence states on the given basis, for whole measures only."""
    out: list[tuple[float, str]] = []
    meas = any_measure.pattern[3:-3]
    up = r"grew|increased|rose|was up|up"
    down = r"decreased|declined|fell|was down|down"
    pats = (
        # "organic revenue growth of 8%", "constant currency revenue growth was 12%"
        rf"(?:{basis})\s+({meas})\s+(growth|decline)\s+(?:of|was|were)\s+(?:approximately\s+)?{PCT}",
        # "organic revenue grew 8%", "organic sales declined 2%"
        rf"(?:{basis})\s+({meas})\s+({up}|{down})\s+(?:by\s+)?(?:approximately\s+)?{PCT}",
        # "total revenue grew 12% in constant currency", "revenue increased 8% on an organic basis"
        rf"(?:^|[\s,])({meas})\s+({up}|{down})\s+(?:by\s+)?(?:approximately\s+)?{PCT}"
        rf"(?:\s+year[- ]over[- ]year)?,?\s+(?:{basis})",
    )
    for pat in pats:
        for m in re.finditer(pat, s, re.I):
            word = m.group(2).lower()
            sign = -1.0 if re.fullmatch(down + "|decline", word) else 1.0
            out.append((sign * float(m.group(3)) / 100, m.group(1).lower()))
    return out


def _stated(
    kind: str,
    spec: dict[str, Any],
    value: float,
    quote: str,
    deal: str,
    meta: dict[str, str],
    pure: bool = False,
) -> Stated:
    return Stated(
        kind=kind,
        measure=str(spec["key"]),
        label=str(spec["label"]),
        value=value,
        unit="pure" if pure else str(spec.get("unit", "USD")),
        stock=spec.get("kind") == "stock",
        quote=re.sub(r"\s+", " ", quote)[:400],
        deal=deal,
        **{k: str(meta.get(k, "")) for k in ("form", "accession", "filed", "period", "url")},
    )


def _digits(v: float) -> int:
    return len(f"{abs(v):.6f}".rstrip("0").replace(".", "").strip("0"))


def _same(a: float, b: float, pure: bool) -> bool:
    """The same figure said more roundly ($0.4 billion and $399 million; 8% and 8.2%)."""
    if pure:
        return abs(a - b) <= 0.005
    return abs(a - b) <= 0.15 * max(abs(a), abs(b))


def _show(s: Stated) -> str:
    if s.unit == "pure":
        return f"{s.value:+.1%}"
    return f"{s.value:,.0f}" + (" (count)" if s.unit == "count" else "m")


# ------------------------------------------------------------------------------------------ filings
def read_company(
    client: Any, cik: str | int, sub: dict[str, Any], module_id: str | None, annual: int = 2
) -> Reading:
    """Read the company's latest annual reports. Raises :class:`erw.ingest.sec.SecError` when EDGAR refuses
    or cannot be reached: the caller says so and proposes nothing."""
    from erw.agents.stage2_sources import filing_text
    from erw.ingest.filing_kpis import _pick_filings
    from erw.ingest.sec import filing_url

    ms = measures(module_id)
    out = Reading()
    recent = sub.get("filings", {}).get("recent", {})
    filed_on = dict(zip(recent.get("accessionNumber", []), recent.get("filingDate", []), strict=False))
    for f in _pick_filings(sub, annual, 0, 0):
        if not f["document"]:
            continue
        url = filing_url(cik, f["accession"], f["document"])
        text = filing_text(client, url, f"doc_{f['accession']}")
        r = scan(
            text,
            ms,
            form=f["form"],
            accession=f["accession"],
            filed=str(filed_on.get(f["accession"], "")),
            period=f["period"],
            url=url,
        )
        out.stated += r.stated
        out.unclear += [f"{f['form']} for the year to {f['period']}: {u}" for u in r.unclear]
    return out


__all__ = [
    "MATERIAL",
    "Deal",
    "Reading",
    "Stated",
    "acquirees",
    "deals",
    "material",
    "measures",
    "read_company",
    "scan",
]
