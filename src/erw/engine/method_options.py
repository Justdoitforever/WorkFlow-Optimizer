"""Valuation method options for the analyst to choose from, each with its sources and its reasoning.

Sources, all optional and each cited:

* the uploaded broker reports (``research_docs.broker_views``): every method a broker names for its price
  target, with the multiple and basis where the text gives them, the page, the sentence and the broker's own
  stated reason;
* fairness opinions in SEC merger filings (``inputs.method_research``, from ``erw.ingest.fairness_opinions``):
  the analyses financial advisers ran for companies in the same industry or the Stage 2 peers;
* the industry library's choice (``erw.engine.methods.choose``).

The reasoning comes from ``erw/ingest/valuation_methods.json`` (generic: what a method captures, why analysts
use it, when it fits, what to watch) plus lines computed from this company's own figures (profitability,
cash conversion, stock-based compensation, leverage, segments). Nothing here is written for one company or
one industry; a method the company's figures or industry rule out is still listed when a source uses it,
marked not applicable with the reason.
"""

from __future__ import annotations

import copy
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from erw.engine import methods as mt

DATA = Path(__file__).resolve().parents[1] / "ingest" / "valuation_methods.json"
FINANCIAL_PROFILES = ("bank", "insurer", "broker")
REAL_ESTATE_PROFILES = ("reit",)
SBC_NOTABLE = 0.05  # stock-based compensation at or above 5% of revenue is worth a line
LEVERAGE_NOTABLE = 2.0  # net debt / EBITDA at or above 2x (or net cash) is worth a line


@lru_cache(maxsize=1)
def library() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(DATA.read_text(encoding="utf-8"))
    return data


def info(key: str) -> dict[str, Any]:
    m = library()["methods"].get(key)
    return m if isinstance(m, dict) else {}


def label(key: str) -> str:
    return str(info(key).get("label") or (mt.METHODS.get(key) or (key,))[0])


def selectable(key: str) -> bool:
    return bool(info(key).get("selectable")) and key in mt.METHODS


# ------------------------------------------------------------------ methods named in a text
def find_methods(text: str) -> list[str]:
    """Method keys a sentence names, in the order they first appear (one entry each)."""
    hits: list[tuple[int, str]] = []
    for key, m in library()["methods"].items():
        pos = [mm.start() for p in m.get("patterns") or [] for mm in re.finditer(p, text or "", re.I)]
        if pos:
            hits.append((min(pos), key))
    # "EV/EBIT" also matches inside "EV/EBITDA": keep the longer name only
    keys = [k for _, k in sorted(hits)]
    if "ev_ebitda" in keys and "ev_ebit" in keys and not re.search(r"ev\s?/\s?ebit\b(?!da)", text, re.I):
        keys.remove("ev_ebit")
    return keys


REASON = re.compile(
    r"(?:\b(?:reasonable|fair|appropriate|justified|warranted|conservative)\b"
    r"|\b(?:given|reflecting|reflects|to reflect|relative to|in line with|consistent with|"
    r"a (?:premium|discount) to)\b)"
    r"[^.;]{3,200}",
    re.I,
)


def stated_reason(text: str) -> str:
    """The broker's own reason in its valuation sentence ("fair ... relative to the growth profile")."""
    m = REASON.search(text or "")
    return m.group(0).strip(" ,") if m else ""


def _uncertain(quote: str, multiple: Any) -> str:
    """Why an extracted multiple may be wrong: OCR replaced a digit or a tilde ("N8x" for "~18x")."""
    if multiple is None:
        return ""
    if re.search(rf"\bN{re.escape(f'{multiple:g}')}x", quote or "") or re.search(
        r"\bN\d+(?:\.\d+)?x", quote or ""
    ):
        return (
            f"the text reads 'N{multiple:g}x' (scanned page): the digit before {multiple:g}x may be lost; "
            "check the page"
        )
    return ""


# ------------------------------------------------------------------ broker reports
def latest_per_broker(views: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Each broker's latest report (views come newest first)."""
    seen: set[str] = set()
    out = []
    for v in sorted(views or [], key=lambda r: str(r.get("report_date") or ""), reverse=True):
        b = str(v.get("broker") or "").strip()
        if b and b not in seen:
            seen.add(b)
            out.append(v)
    return out


def broker_entries(views: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """One entry per broker and method its latest report uses for the price target."""
    out = []
    for v in latest_per_broker(views):
        named = str(v.get("valuation_method") or "")
        quote = str(v.get("quote") or "")
        keys = find_methods(named)
        keys += [k for k in find_methods(quote) if k not in keys and selectable(k)]
        # the extracted multiple belongs to the first multiple-based method the extraction named
        with_multiple = next((k for k in find_methods(named) if k in mt.MULTIPLE_METHODS), None)
        for k in keys:
            mult = v.get("multiple") if k == with_multiple else None
            out.append(
                {
                    "kind": "broker",
                    "method": k,
                    "broker": v.get("broker", ""),
                    "report_date": v.get("report_date", ""),
                    "rating": v.get("rating", ""),
                    "price_target": v.get("price_target"),
                    "multiple": mult,
                    "basis": v.get("multiple_basis", "") if k == with_multiple else "",
                    "wacc": v.get("wacc") if k == "dcf" else None,
                    "terminal_growth": v.get("terminal_growth") if k == "dcf" else None,
                    "page": v.get("page"),
                    "doc_id": v.get("doc_id", ""),
                    "doc_title": v.get("doc_title", ""),
                    "quote": quote,
                    "stated_reason": stated_reason(quote),
                    "multiple_check": _uncertain(quote, mult),
                }
            )
    return out


def broker_summary(views: list[dict[str, Any]] | None) -> str:
    """'EV/FCF (J.P. Morgan, UBS); DCF (Deutsche Bank); P/E (Wells Fargo)'."""
    by: dict[str, list[str]] = {}
    for e in broker_entries(views):
        by.setdefault(e["method"], []).append(str(e["broker"]))
    ranked = sorted(by.items(), key=lambda kv: -len(kv[1]))
    return "; ".join(f"{label(k)} ({', '.join(b)})" for k, b in ranked)


# ------------------------------------------------------------------ the company's own figures
def _n(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def _first(row: Any) -> float | None:
    return _n(row[0]) if isinstance(row, list) and row else None


def company_metrics(business: dict[str, Any] | None, forecast: dict[str, Any] | None) -> dict[str, Any]:
    """The figures the reasoning reads: base year and first forecast year, from Stages 2 and 4."""
    f = mt.facts_from(business, forecast)
    choice = mt.choose(f)
    base = ((forecast or {}).get("schedules") or {}).get("base") or {}
    st = ((forecast or {}).get("statements") or {}).get("base") or {}
    inc, cf = st.get("income_statement") or {}, st.get("cash_flow") or {}
    rev = f.revenue or _first(inc.get("revenue"))
    sbc = _first(cf.get("sbc")) or _first(inc.get("sbc")) or _n(base.get("sbc"))
    capex = _first(cf.get("capex")) or _n(base.get("capex"))
    ebitda = (f.operating_income + f.da) if f.operating_income is not None and f.da is not None else None
    debt, cash = _n(base.get("debt")), _n(base.get("cash"))
    nd = debt - cash if debt is not None and cash is not None else None
    fwd_rev = _n((inc.get("revenue") or [None, None])[1]) if len(inc.get("revenue") or []) > 1 else None

    def pct(x: float | None, d: float | None = rev) -> float | None:
        return x / d if x is not None and d else None

    return {
        "profile": choice.profile,
        "choice": choice.as_dict(),
        "revenue": rev,
        "growth": f.revenue_growth,
        "op_margin": pct(f.operating_income),
        "ebitda": ebitda,
        "ebitda_margin": pct(ebitda),
        "fwd_net_income": f.fwd_net_income,
        "fwd_net_margin": pct(f.fwd_net_income, fwd_rev or rev),
        "fcf_margin": f.fcf_margin,
        "sbc_pct": pct(sbc),
        "da_pct": pct(f.da),
        "capex_pct": pct(abs(capex) if capex is not None else None),
        "net_debt": nd,
        "nd_ebitda": nd / ebitda if nd is not None and ebitda and ebitda > 0 else None,
        "segments": list(f.segments),
    }


def _p(x: float | None, d: int = 0) -> str:
    return f"{x:.{d}%}" if isinstance(x, int | float) else "n/a"


def reasoning(key: str, m: dict[str, Any]) -> dict[str, Any]:
    """{why, for_company, cautions, applies, not_applicable}: the library's general reasoning and lines from
    the company's own figures. ``applies`` False says why the method does not fit (the source still shows)."""
    lib = info(key)
    choice = m.get("choice") or {}
    profile = str(m.get("profile") or "")
    lines: list[str] = []
    na = ""
    excluded = {e.get("method"): e.get("reason", "") for e in choice.get("excluded") or []}
    sbc, growth, op = m.get("sbc_pct"), m.get("growth"), m.get("op_margin")
    sbc_line = (
        f"Stock-based compensation is {_p(sbc)} of revenue: adjusted figures that add it back are well above "
        "GAAP ones, so keep the multiple and the metric on the same basis."
        if isinstance(sbc, float) and sbc >= SBC_NOTABLE
        else ""
    )
    if key == "pe":
        ni = m.get("fwd_net_income")
        if isinstance(ni, float) and ni > 0:
            lines.append(
                f"Forward GAAP net income ${ni:,.0f}M ({_p(m.get('fwd_net_margin'))} margin) is positive, "
                "so a "
                "P/E is meaningful."
            )
        elif isinstance(ni, float):
            na = f"Forward net income is negative (${ni:,.0f}M): a P/E is not meaningful."
        nde = m.get("nd_ebitda")
        if isinstance(nde, float) and abs(nde) >= LEVERAGE_NOTABLE:
            lines.append(
                f"Net debt is {nde:.1f}x EBITDA: leverage moves EPS, so compare with peers of similar "
                "balance "
                "sheets (or use an EV multiple)."
            )
        if sbc_line:
            lines.append(sbc_line)
    elif key == "ev_fcf":
        fcf = m.get("fcf_margin")
        if isinstance(fcf, float) and fcf > 0:
            conv = " — cash flow runs ahead of operating profit" if isinstance(op, float) and fcf > op else ""
            lines.append(f"Free cash flow margin {_p(fcf)} against an operating margin of {_p(op)}{conv}.")
        elif isinstance(fcf, float):
            na = f"Free cash flow is negative ({_p(fcf)} of revenue): an FCF multiple is not meaningful yet."
        cx = m.get("capex_pct")
        if isinstance(cx, float):
            lines.append(
                f"Capital spending is {_p(cx, 1)} of revenue"
                + (": light, so FCF is close to cash earnings." if cx < 0.05 else ": check it is steady.")
            )
        if sbc_line:
            lines.append(
                f"Stock-based compensation is {_p(sbc)} of revenue: FCF before SBC (the basis usually "
                "quoted) is well above FCF after it, so keep the multiple and the metric on the same basis."
            )
    elif key == "ev_sales":
        if isinstance(growth, float):
            if growth >= mt.HIGH_GROWTH or (isinstance(op, float) and op <= 0.05):
                lines.append(
                    f"Revenue growth {_p(growth)} with an operating margin of {_p(op)}: profits are not "
                    "yet at "
                    "their long-run level, which is when analysts lean on a sales multiple."
                )
            else:
                lines.append(
                    f"Revenue growth {_p(growth)} with an operating margin of {_p(op)}: a mature, profitable "
                    "profile, where a profit or cash-flow multiple says more than a sales multiple."
                )
    elif key in ("ev_ebitda", "ev_ebit"):
        e = m.get("ebitda")
        if key == "ev_ebitda" and isinstance(e, float) and e <= 0:
            na = "EBITDA is negative: the multiple is not meaningful."
        elif key == "ev_ebit" and isinstance(op, float) and op <= 0:
            na = "Operating profit is negative: the multiple is not meaningful."
        else:
            da, cx = m.get("da_pct"), m.get("capex_pct")
            if isinstance(da, float):
                lines.append(
                    f"EBITDA margin {_p(m.get('ebitda_margin'))}; depreciation and amortisation "
                    f"{_p(da, 1)} of "
                    f"revenue" + (f", capital spending {_p(cx, 1)}" if isinstance(cx, float) else "") + "."
                )
            if key == "ev_ebitda" and sbc_line:
                lines.append(sbc_line)
    elif key in ("p_b", "p_tbv", "residual_income"):
        if profile not in FINANCIAL_PROFILES:
            na = excluded.get(key) or (
                f"Book value is not the operating capital of a {profile or 'non-financial'} company: "
                "used for banks and insurers."
            )
    elif key in ("p_ffo", "nav"):
        if profile not in REAL_ESTATE_PROFILES:
            na = excluded.get(key) or "Used for real estate owners: not this company's business."
    elif key == "sotp":
        segs = m.get("segments") or []
        if len(segs) >= 2:
            lines.append(
                f"{len(segs)} reportable segments ({', '.join(segs[:4])}) that can carry their own multiples."
            )
        else:
            na = "One reportable segment: nothing to value separately."
    elif key == "dcf":
        if isinstance(growth, float):
            lines.append(
                f"Growth {_p(growth)} and an FCF margin of {_p(m.get('fcf_margin'))} feed the DCF from the "
                "Stage 4 forecast; the terminal assumptions carry most of the value."
            )
    if key in excluded and not na:
        na = excluded[key]
    return {
        "why": list(lib.get("why") or []),
        "captures": lib.get("captures", ""),
        "fits": lib.get("fits", ""),
        "for_company": lines,
        "cautions": list(lib.get("cautions") or []),
        "applies": not na,
        "not_applicable": na,
    }


# ------------------------------------------------------------------ all options together
def _filing_entries(research: dict[str, Any] | None) -> list[dict[str, Any]]:
    out = []
    for f in (research or {}).get("filings") or []:
        for a in f.get("analyses") or []:
            base = {
                "kind": "filing",
                "company": f.get("company", ""),
                "form": f.get("form", ""),
                "date": f.get("date", ""),
                "url": f.get("url", ""),
                "advisor": a.get("advisor", ""),
                "analysis": a.get("heading", ""),
                "quote": a.get("quote", ""),
                "why_selected": a.get("why_selected", ""),
                "peer": bool(f.get("peer")),
            }
            mults = a.get("multiples") or []
            if mults:
                for mm in mults:
                    out.append(
                        {
                            **base,
                            "method": mm.get("method", ""),
                            "metric": mm.get("label", ""),
                            "period": mm.get("period", ""),
                            "range": mm.get("range"),
                            "takeover": a.get("method") == "precedent_transactions",
                        }
                    )
            elif a.get("method"):
                out.append({**base, "method": a["method"], "details": a.get("details") or {}})
    return [e for e in out if e.get("method")]


def options(
    views: list[dict[str, Any]] | None,
    research: dict[str, Any] | None,
    business: dict[str, Any] | None,
    forecast: dict[str, Any] | None,
    current: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Every method a source names or the industry rule proposes, with its sources, its reasoning and
    whether it is in use (``role``: primary / cross_check / ""). Most-cited first."""
    m = company_metrics(business, forecast)
    rule = m["choice"]
    cur = current or {}
    opts: dict[str, dict[str, Any]] = {}

    def get(k: str) -> dict[str, Any]:
        return opts.setdefault(
            k,
            {
                "method": k,
                "label": label(k),
                "selectable": selectable(k),
                "brokers": [],
                "filings": [],
                "industry": "",
            },
        )

    for e in broker_entries(views):
        get(e["method"])["brokers"].append(e)
    for e in _filing_entries(research):
        get(e["method"])["filings"].append(e)
    if rule.get("primary"):
        get(rule["primary"]["method"])["industry"] = f"primary: {rule['primary'].get('reason', '')}"
    for c in rule.get("cross_checks") or []:
        o = get(c["method"])
        o["industry"] = o["industry"] or f"cross-check: {c.get('reason', '')}"
    primary = (cur.get("primary") or {}).get("method")
    crosses = {c.get("method") for c in cur.get("cross_checks") or []}
    for k, o in opts.items():
        o.update(reasoning(k, m))
        o["role"] = "primary" if k == primary else "cross_check" if k in crosses else ""
        o["n_brokers"] = len({e["broker"] for e in o["brokers"]})
        o["n_filings"] = len({e["url"] for e in o["filings"]})
    order = list(opts)
    return sorted(
        opts.values(),
        key=lambda o: (
            -o["n_brokers"],
            -o["n_filings"],
            not o["industry"],
            not o["selectable"],
            order.index(o["method"]),
        ),
    )


def recommend_primary(views: list[dict[str, Any]] | None, rule: dict[str, Any]) -> tuple[str, str] | None:
    """(method, reason) when the brokers' reports favour a multiple method that applies; ties go to the
    industry rule's order. None when no broker names a usable multiple method."""
    count: dict[str, set[str]] = {}
    for e in broker_entries(views):
        if e["method"] in mt.MULTIPLE_METHODS:
            count.setdefault(e["method"], set()).add(str(e["broker"]))
    excluded = {x.get("method") for x in rule.get("excluded") or []}
    count = {k: v for k, v in count.items() if k not in excluded}
    if not count:
        return None
    top = max(len(v) for v in count.values())
    tied = [k for k, v in count.items() if len(v) == top]
    pref = [
        (rule.get("primary") or {}).get("method"),
        *[c.get("method") for c in rule.get("cross_checks") or []],
    ]
    pick = next((k for k in pref if k in tied), tied[0])
    n_all = len(latest_per_broker(views))
    who = ", ".join(sorted(count[pick]))
    return (
        pick,
        f"Used for the price target by {len(count[pick])} of {n_all} uploaded broker reports ({who}).",
    )


def with_primary(choice: dict[str, Any], key: str, reason: str, override: bool = True) -> dict[str, Any]:
    """The choice with ``key`` as the primary method; the former primary becomes a cross-check."""
    new = copy.deepcopy(choice or {})
    old = new.get("primary") or {}
    new["primary"] = {"method": key, "label": (mt.METHODS.get(key) or (label(key),))[0], "reason": reason}
    cross = [c for c in new.get("cross_checks") or [] if c.get("method") != key]
    if old.get("method") and old["method"] != key and all(c.get("method") != old["method"] for c in cross):
        cross.insert(0, {**old, "reason": f"Former primary method: {old.get('reason', '')}".strip()})
    new["cross_checks"] = cross
    new["excluded"] = [e for e in new.get("excluded") or [] if e.get("method") != key]
    st = new.get("stage")
    if isinstance(st, dict) and st.get("primary") != key:
        w = dict(st.get("weights") or {})
        if key not in w:
            w[key] = w.pop(str(old.get("method")), 0.0) or max(w.values() or [0.5])
        st["weights"], st["primary"] = w, key
    if override:
        new["analyst_override"] = True
    return new


def with_cross_check(choice: dict[str, Any], key: str, reason: str) -> dict[str, Any]:
    new = copy.deepcopy(choice or {})
    if (new.get("primary") or {}).get("method") == key:
        return new
    cross = [c for c in new.get("cross_checks") or [] if c.get("method") != key]
    cross.append({"method": key, "label": (mt.METHODS.get(key) or (label(key),))[0], "reason": reason})
    new["cross_checks"] = cross
    new["excluded"] = [e for e in new.get("excluded") or [] if e.get("method") != key]
    new["analyst_override"] = True
    return new


def option_reason(o: dict[str, Any]) -> str:
    """One line for the method's reason in the choice, naming its sources."""
    bits = []
    if o.get("n_brokers"):
        bits.append("used by " + ", ".join(sorted({str(e["broker"]) for e in o["brokers"]})))
    if o.get("n_filings"):
        bits.append(f"in {o['n_filings']} fairness opinion{'s' if o['n_filings'] != 1 else ''} (SEC filings)")
    if o.get("industry"):
        bits.append("the industry library's " + str(o["industry"]).split(":")[0])
    why = (o.get("why") or [""])[0]
    return f"{why} Chosen by you; " + "; ".join(bits) + "." if bits else f"{why} Chosen by you."
