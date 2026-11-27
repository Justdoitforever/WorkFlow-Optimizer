"""Accounting basis of Street figures: GAAP, non-GAAP (adjusted) or not stated (pure; no I/O).

Brokers quote some lines on the company's adjusted basis (EPS, operating margin, net income, EBITDA, gross
margin, tax rate) and others the same under either basis (revenue, capex, cash flow). Mixing the two makes a
GAAP model look far from the Street when it is not, so every row carries a basis and figures are only
compared like with like.

Where a row's basis comes from, in order:

1. the source's own label ("Non-GAAP EPS", "Adj. EPS", "EPS (GAAP)", "EPS Normalized"; read by the
   extractors, kept in ``row["basis"]``);
2. the same figure on a labelled line of the same document (an unlabelled "EPS 24.46" next to "Non-GAAP EPS
   24.46" is that line printed twice: it is merged into it);
3. when no source for the company labels any figure adjusted / non-GAAP, unlabelled figures are read as
   reported (GAAP) and the row says so (``basis_note``);
4. otherwise the basis stays unknown (``""``): the row is shown, flagged "basis not stated", and left out
   of GAAP and non-GAAP comparisons. Nothing is guessed from how close a number is to another broker's.

Rows also get their percent units normalised (``80.6`` and ``0.833`` for a return on equity are both
fractions afterwards) and exact duplicates removed.
"""

from __future__ import annotations

import re
from typing import Any

GAAP, NON_GAAP, UNKNOWN = "gaap", "non_gaap", ""
LABEL = {GAAP: "GAAP", NON_GAAP: "non-GAAP", UNKNOWN: "basis not stated"}
SHORT = {GAAP: "GAAP", NON_GAAP: "non-GAAP", UNKNOWN: "basis?"}

# Lines whose value depends on the basis (SBC, amortisation of acquired intangibles, restructuring ... sit
# inside them under GAAP and are taken out of the adjusted figure).
SENSITIVE = {
    "eps",
    "eps_growth",
    "net_income",
    "net_income_growth",
    "net_margin",
    "pretax_income",
    "operating_income",
    "operating_income_growth",
    "operating_margin",
    "ebit",
    "ebit_margin",
    "opex_pct",
    "operating_expenses",
    "ebitda",
    "ebitda_growth",
    "ebitda_margin",
    "gross_profit",
    "gross_margin",
    "tax_rate",
    "roe",
    "roic",
    "pe",
}
_SENSITIVE_RE = re.compile(r"(?:^|[._])(?:roe|roic|roa|roce|eps)(?:$|[._])")

# Percent-type metrics: a value printed as 80.6 is 80.6%, i.e. 0.806.
_PCT_RE = re.compile(
    r"(?:margin|_pct|rate|yield|growth|(?:^|[._])(?:roe|roic|roa|roce|roi)(?:$|[._])|return_on)"
)
PCT_UNITS = ("pct", "%")


def is_sensitive(metric: str) -> bool:
    m = str(metric or "")
    return m in SENSITIVE or bool(_SENSITIVE_RE.search(m))


def is_pct_metric(metric: str, unit: str = "") -> bool:
    return str(unit or "") in PCT_UNITS or bool(_PCT_RE.search(str(metric or "")))


def label(basis: str | None) -> str:
    return LABEL.get(basis or "", LABEL[UNKNOWN])


def detect(text: str) -> str:
    """Basis named in a label or sentence: "non_gaap", "gaap" or ""."""
    t = str(text or "").lower()
    if re.search(
        r"non[-\s]?gaap|\badj(?:usted|\.)?\b|\bnormali[sz]ed\b|pro[-\s]?forma|\bcash eps\b|\bcore\b|"
        r"\bexcluding (?:stock|share)[-\s]based|\bex[-\s]sbc\b",
        t,
    ):
        return NON_GAAP
    if re.search(r"\bgaap\b|\breported\b|\bas reported\b", t):
        return GAAP
    return UNKNOWN


def _f(v: Any) -> float | None:
    try:
        return float(v) if v is not None and v != "" and not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None


def normalise_unit(row: dict[str, Any]) -> dict[str, Any]:
    """Percent metrics as fractions: 80.6 (printed without "%") -> 0.806, unit "pct"."""
    v = _f(row.get("value"))
    metric = str(row.get("metric") or "")
    if v is None or not is_pct_metric(metric, str(row.get("unit") or "")):
        return row
    if str(row.get("unit") or "") not in ("", *PCT_UNITS):
        return row  # a dollar or multiple line whose name happens to contain "rate" etc.
    out = dict(row, unit="pct")
    if abs(v) > 1.5:
        out["value"] = v / 100
        for k in ("low", "high"):
            if (b := _f(row.get(k))) is not None:
                out[k] = b / 100
        out["unit_note"] = f"printed as {v:g}: read as {v:g}%"
    return out


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= max(abs(a), abs(b)) * 0.005 + 1e-9


def _doc(r: dict[str, Any]) -> tuple[str, str]:
    return (str(r.get("doc_id") or r.get("doc_title") or ""), str(r.get("broker") or ""))


def company_uses_non_gaap(rows: list[dict[str, Any]]) -> bool:
    return any(
        r.get("basis") == NON_GAAP and is_sensitive(str(r.get("metric") or "")) and not r.get("peer")
        for r in rows
    )


def clean(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalise units, tag each row's basis (with the reason when it was worked out) and drop duplicates.

    Idempotent: rows already cleaned (``_basis_done``) pass through."""
    if rows and all(r.get("_basis_done") for r in rows):
        return rows
    norm = [normalise_unit(dict(r)) for r in rows]
    for r in norm:
        r["basis"] = r.get("basis") or UNKNOWN
    any_adjusted = company_uses_non_gaap(norm)
    # labelled figures per document, for merging an unlabelled repeat into its labelled line
    tagged: dict[tuple[Any, ...], list[tuple[float, str]]] = {}
    for r in norm:
        v = _f(r.get("value"))
        if r["basis"] and v is not None:
            key = (*_doc(r), r.get("source_kind") or "broker", r.get("metric"), r.get("period"))
            tagged.setdefault(key, []).append((v, r["basis"]))
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for r in norm:
        v = _f(r.get("value"))
        metric = str(r.get("metric") or "")
        key = (*_doc(r), r.get("source_kind") or "broker", metric, r.get("period"))
        if not r["basis"] and v is not None:
            match = [b for tv, b in tagged.get(key, []) if _same(tv, v)]
            if match:
                continue  # the same figure is on a labelled line of this document: that line stands
            if (
                is_sensitive(metric)
                and not any_adjusted
                and not r.get("peer")
                and not r.get("basis_unstated")
            ):
                r["basis"] = GAAP
                r["basis_note"] = (
                    "No source for this company labels any figure adjusted or non-GAAP, so this "
                    "unlabelled figure is read as reported (GAAP)."
                )
            elif is_sensitive(metric) and r.get("basis_unstated"):
                r["basis_note"] = (
                    "The export does not say whether this is GAAP or adjusted (terminals quote adjusted "
                    "figures by default): left out of like-for-like comparisons until the Basis is filled in."
                )
            elif is_sensitive(metric):
                r["basis_note"] = (
                    "The source does not say whether this is GAAP or non-GAAP, and other sources for "
                    "this company quote non-GAAP figures: left out of like-for-like comparisons."
                )
        dup = (*key, r["basis"], None if v is None else round(v, 6))
        if dup in seen:
            continue
        seen.add(dup)
        r["_basis_done"] = True
        out.append(r)
    return out


def for_basis(rows: list[dict[str, Any]], basis: str) -> list[dict[str, Any]]:
    """Rows usable for an input on ``basis``: basis-free lines, plus sensitive lines on that basis."""
    return [r for r in rows if not is_sensitive(str(r.get("metric") or "")) or r.get("basis") == basis]


def other(basis: str) -> str:
    return NON_GAAP if basis == GAAP else GAAP


_VIEW_RE = re.compile(
    r"non[-\s]?gaap|\badj(?:usted|\.)?\s*(?:eps|ebitda|ebit|earnings|p/?e)|pro[-\s]?forma|\bcash eps\b"
)


def street_basis(
    rows: list[dict[str, Any]],
    views: list[dict[str, Any]] | None = None,
    company_headline: str = "",
) -> dict[str, Any]:
    """Which basis the Street uses for this company's headline earnings.

    Brokers' own EPS lines decide (each broker counted once, its latest report); then the words of their
    valuation methods ("26x CY27 non-GAAP EPS"); then the company's own headline (``company_headline``:
    "non_gaap" when it publishes a non-GAAP reconciliation, "gaap" when it does not); else GAAP.
    Returns ``{basis, label, why, brokers: {basis: [names]}}``."""
    by_broker: dict[str, tuple[str, str]] = {}  # broker -> (report_date, basis)
    for r in rows:
        if r.get("peer") or (r.get("source_kind") or "broker") != "broker":
            continue
        if r.get("metric") not in ("eps", "net_income", "operating_margin", "operating_income"):
            continue
        b = r.get("basis") or UNKNOWN
        if not b or r.get("basis_note", "").startswith("No source"):
            continue  # an inferred basis is not evidence of what the broker uses
        name = str(r.get("broker") or "?")
        date = str(r.get("report_date") or "")
        cur = by_broker.get(name)
        if cur is None or (date, b == NON_GAAP) > (cur[0], cur[1] == NON_GAAP):
            by_broker[name] = (date, b)
    brokers: dict[str, list[str]] = {GAAP: [], NON_GAAP: []}
    for name, (_d, b) in sorted(by_broker.items()):
        brokers[b].append(name)
    for v in views or []:
        if v.get("peer") or not isinstance(v, dict):
            continue
        text = f"{v.get('valuation_method') or ''} {v.get('multiple_basis') or ''}".lower()
        name = str(v.get("broker") or "?")
        if name in by_broker or not text.strip():
            continue
        if _VIEW_RE.search(text):
            brokers[NON_GAAP].append(name)
        elif re.search(r"\bgaap\b", text):
            brokers[GAAP].append(name)
    ng, g = len(brokers[NON_GAAP]), len(brokers[GAAP])
    if ng or g:
        basis = NON_GAAP if ng >= g else GAAP
        who = ", ".join(brokers[basis])
        why = f"{who} quote{'s' if len(brokers[basis]) == 1 else ''} {label(basis)} earnings"
        if brokers[other(basis)]:
            why += f"; {', '.join(brokers[other(basis)])} {label(other(basis))}"
        return {"basis": basis, "label": label(basis), "why": why + ".", "brokers": brokers}
    if company_headline == NON_GAAP:
        return {
            "basis": NON_GAAP,
            "label": label(NON_GAAP),
            "why": "No broker figure says; the company's own earnings releases headline non-GAAP results.",
            "brokers": brokers,
        }
    why = (
        "The company publishes no non-GAAP reconciliation"
        if company_headline == GAAP
        else "No broker or company source names an adjusted basis"
    )
    return {"basis": GAAP, "label": label(GAAP), "why": why + ": GAAP is used.", "brokers": brokers}


def by_year(
    rows: list[dict[str, Any]], metric: str, basis: str, years: list[int], kind: str = "broker"
) -> dict[int, dict[str, Any]]:
    """The Street's figure for ``metric`` on ``basis`` per fiscal year: each source's latest report,
    then the median. ``{year: {median, n, sources: [(name, value)]}}``; years with none are left out.
    Rows whose basis is not stated are never used."""
    from statistics import median

    from erw.engine.consensus import fy_year

    best: dict[tuple[int, str], tuple[str, float]] = {}
    for r in clean([r for r in rows if not r.get("peer")]):
        if r.get("metric") != metric or (r.get("source_kind") or "broker") != kind:
            continue
        if is_sensitive(metric) and r.get("basis") != basis:
            continue
        y, v = fy_year(r.get("period")), _f(r.get("value"))
        if y is None or y not in years or v is None:
            continue
        name, date = str(r.get("broker") or "?"), str(r.get("report_date") or "")
        cur = best.get((y, name))
        if cur is None or date > cur[0]:
            best[(y, name)] = (date, v)
    out: dict[int, dict[str, Any]] = {}
    for (y, name), (_d, v) in sorted(best.items()):
        slot = out.setdefault(y, {"sources": []})
        slot["sources"].append((name, v))
    for slot in out.values():
        vals = [v for _n, v in slot["sources"]]
        slot["median"], slot["n"] = median(vals), len(vals)
    return out
