"""SaaS and software forecast template: revenue built the way sell-side software analysts build it (an ARR
bridge driven by retention, or the company's own recurring measure), the subscription / services mix with
each gross margin, deferred revenue and billings, S&M / R&D / G&A, capitalised software, SBC as a real
cost that issues shares, buybacks from free cash flow, FCF and FCF minus SBC, Rule of 40 and unit
economics. Everything comes from the company's own Stage 3 lines (filings and the KPIs the analyst
approved); a measure the company does not report is marked "not reported", never estimated.

Chosen when the run's industry module asks for it (``industry_library.json`` ``forecast_template: "saas"``,
module ``software_saas``); ``erw.engine.forecast`` dispatches on ``base["template"] == "saas"``.

The three statements are the general linked model (``erw.engine.model3``): this module turns the SaaS
drivers into its drivers year by year (revenue growth from the build, gross margin from the mix, SG&A from
S&M + G&A, capex including capitalised software) and model3 carries the SaaS lines it has hooks for
(current deferred revenue as its own working-capital line, shares issued for SBC at the share price,
buybacks % free cash flow). The Excel export (``erw.export.saas_sheets``) writes the same build as live
formulas feeding the model's Inputs sheet.

Revenue build (``base["saas"]["revenue_mode"]``), the first the company's facts support:

* ``arr``: ARR at the base year end and the year before. Beginning ARR x net revenue retention (NRR) + new
  logo ARR = ending ARR; with gross revenue retention (GRR) reported, churn = beginning x (1 - GRR) and
  expansion = beginning x (NRR - GRR); without NRR, net new ARR = beginning x ``arr_growth``. Recurring
  revenue = ``arr_conversion`` x average ARR (the company's own revenue / average ARR).
* ``retention``: NRR reported without ARR (consumption models): recurring revenue = last year's x NRR +
  revenue from new customers (``new_customer_pct`` of last year's).
* ``crpo``: current RPO (next-twelve-months contracted revenue): revenue = opening cRPO / ``crpo_coverage``
  (the company's own opening cRPO / revenue), cRPO grows at ``crpo_growth``.
* ``customers``: total customers x revenue per customer (average customers).
* ``subscription``: subscription (or platform) revenue growth, services growth separately.
* ``total``: no mix and no recurring measure: the general revenue drivers (segments, driver trees).

Money in $ millions, shares in millions, ratios as fractions (NRR 1.25 = 125%).
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any, cast

from erw.engine import calibration, driver_tree, latest, model3

TEMPLATE = "saas"
MODULE = "software_saas"
TERMINAL_GROWTH = 0.03
MODES = ("arr", "retention", "crpo", "customers", "subscription", "total")
MODE_LABELS = {
    "arr": "ARR bridge (retention + new logos), revenue from average ARR",
    "retention": "Net revenue retention on last year's revenue + new customers",
    "crpo": "Current RPO coverage (opening cRPO / revenue)",
    "customers": "Customers x revenue per customer",
    "subscription": "Subscription revenue growth, services separately",
    "total": "Total revenue growth (general model)",
}

# SaaS drivers (model3 knows the hooks deferred_pct and buyback_fcf_pct itself)
SPECS = model3.SAAS_DRIVER_SPECS
GROWTH_LEVERS = (
    "new_logo_pct",
    "arr_growth",
    "new_customer_pct",
    "crpo_growth",
    "customer_growth",
    "arpu_growth",
    "subscription_growth",
    "services_growth",
)
RETENTION = ("arr_nrr", "rev_nrr")

# company line ids: the concept (after the namespace) says what a line is, for any filer
SM_CONCEPT = re.compile(
    r"^(sellingandmarketingexpense|marketingandsales\w*|sellingexpense|marketingexpense)$"
)
GA_CONCEPT = re.compile(r"^generalandadministrativeexpense$")
DEFERRED_CURRENT = ("contractwithcustomerliabilitycurrent", "deferredrevenuecurrent")
DEFERRED_NONCURRENT = ("contractwithcustomerliabilitynoncurrent", "deferredrevenuenoncurrent")
CAP_SOFTWARE = ("paymentstodevelopsoftware", "capitalizedcomputersoftwareadditions", "paymentsforsoftware")
RPO = ("revenueremainingperformanceobligation",)
REVENUE_CONCEPT = re.compile(r"^(revenues?|revenuefromcontractwithcustomer\w*|salesrevenue\w*)$")
COST_CONCEPT = re.compile(r"^(costofrevenue|costofgoodsandservicessold|costofservices|costofgoodssold)$")
# revenue types, by the member's name (any company: "Subscription and support", "Professional services")
RECURRING_MEMBER = re.compile(r"subscri|saas|cloud|recurring|support|maintenance|platform", re.I)
SERVICES_MEMBER = re.compile(r"service|consult|professional|training|implementation", re.I)
PRODUCT_MEMBER = re.compile(r"^(?:us-gaap\.)?productmember$|\.productmember$", re.I)
# a customer count that is a subset (customers over $100k, Global 2000 ...) is not the customer base
SUBSET = re.compile(r"[$>\d]|\b(large|enterprise|top|over|more than|above|forbes|global)\b", re.I)


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _r(v: Any, n: int = 2) -> float | None:
    x = _f(v)
    return round(x, n) if x is not None else None


def is_saas(base: dict[str, Any] | None) -> bool:
    return bool(base) and (base or {}).get("template") == TEMPLATE and bool((base or {}).get("saas"))


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _fy(end: str) -> str:
    return f"FY{end[:4]}"


def cap_software_by_year(forecast: dict[str, Any] | None) -> dict[int, float]:
    """The capitalised software the SaaS template deducts from free cash flow, by fiscal year ({2026: 68.7}),
    from an approved Stage 4 payload; {} for any other model. Free cash flow in the reported years is then
    cash from operations - capex - capitalised software, the template's (and the company's) definition."""
    facts = (((forecast or {}).get("schedules") or {}).get("base") or {}).get("saas")
    hist = ((facts.get("cap_software") or {}).get("history") or {}) if isinstance(facts, dict) else {}
    out: dict[int, float] = {}
    for label, v in hist.items():
        m = re.match(r"FY(\d{4})$", str(label))
        if m and isinstance(v, (int, float)) and not isinstance(v, bool):
            out[int(m.group(1))] = abs(float(v))
    return out


# ------------------------------------------------------------------ the company's facts
def _concept(item: str) -> str:
    """'co.income.us-gaap.sellingandmarketingexpense' -> 'sellingandmarketingexpense'."""
    parts = item.split(".")
    return parts[3] if len(parts) > 3 and parts[0] == "co" else ""


def _norm(label: str) -> str:
    t = re.sub(r"\(.*?\)", " ", (label or "").lower())
    t = re.sub(r"[^a-z0-9%$>+ -]", " ", t)
    drop = (
        r"\b(total|ending|end of (the )?(period|year)|period[- ]end|year[- ]end|company|overall|reported|rate"
        r"|as of)\b"
    )
    words = re.sub(drop, " ", t).split()
    # singular: "remaining performance obligations" == "remaining performance obligation"
    return " ".join(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words)


def _name_words(company: str) -> set[str]:
    """The words of the company's own name ("Adobe Inc." -> {"adobe"}), so "Total Adobe ARR" reads as the
    company's ARR. Legal suffixes are not name words."""
    legal = {
        "inc",
        "corp",
        "corporation",
        "co",
        "company",
        "ltd",
        "plc",
        "llc",
        "lp",
        "holding",
        "holdings",
        "group",
        "the",
        "class",
        "a",
        "b",
        "com",
    }
    return {w for w in re.findall(r"[a-z0-9]+", (company or "").lower()) if w not in legal and len(w) > 1}


def _wordings(key: str) -> list[str]:
    from erw.ingest import industry_library

    m = industry_library.module_by_id(MODULE)
    for ms in m.measures if m else ():
        if ms.get("key") == key:
            return [_norm(str(w)) for w in ms.get("wordings") or []]
    return []


def _near(a: str, b: str, days: int = 10) -> bool:
    from datetime import date

    try:
        return abs((date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days) <= days
    except ValueError:
        return False


def _on(values: dict[str, float], end: str) -> float | None:
    """The value at a fiscal year end (balance dates within 10 days count: 52/53-week years)."""
    if end in values:
        return values[end]
    return next((v for d, v in values.items() if _near(d, end)), None)


def _yearly(values: dict[str, float], fy_ends: list[str]) -> dict[str, float]:
    """Balance-date values by fiscal year, fiscal year ends only: a quarter end must not stand in for the
    year (Oct 2026 and Jan 2026 both start "2026", and the later one used to overwrite the year end)."""
    out: dict[str, float] = {}
    for fe in sorted(fy_ends):
        v = _on(values, fe)
        if v is not None:
            out[_fy(fe)] = v
    return out


def _ratio_value(v: float) -> float | None:
    """A retention rate as a fraction: 1.25 or 125 (%) -> 1.25; anything else is not a retention rate.

    The Stage 3 import now reads the unit a file states ("In percent", a Unit column, "(%)" in the label:
    erw.ingest.user_import), so a new import stores 1.25. The 50-300 reading stays for figures stored
    before that (a run holding 126 as a plain number), which would otherwise drop out of the build."""
    if 0.5 <= v <= 3.0:
        return v
    if 50.0 <= v <= 300.0:
        return v / 100.0
    return None


QUARTER = re.compile(r"^Q([1-4])\s*FY\s?(\d{4}|\d{2})$", re.I)


NO_YEAR_END = "_no_year_end"  # kpi_series: measures found only at dates that are not fiscal year ends


def kpi_series(
    t: Any, facts: list[dict[str, Any]], fy_ends: list[str], company: str = ""
) -> dict[str, dict[str, Any]]:
    """The company's own SaaS measures from the approved Stage 3 KPI lines (Segments & KPIs tab, uploads,
    imports), matched by the software_saas module's wordings: key -> {values {fy_end: v}, label, line,
    source}. A year-end level reported only by quarter takes the fiscal Q4 figure. Subsets ("customers over
    $100k", "AI-first ARR", "Digital Media ARR") never stand for the whole; the company's own name in the
    label ("Total Adobe ARR") is read past, nothing else is."""
    from erw.engine.history import _millions
    from erw.engine.statements import item_key

    want = {
        "arr": "kpi.arr",
        "nrr": "kpi.net_revenue_retention",
        "grr": "kpi.gross_revenue_retention",
        "crpo": "kpi.crpo",
        "rpo_kpi": "kpi.rpo",
        "customers": "kpi.customers",
        "headcount": "kpi.headcount",
    }
    words = {k: set(_wordings(v)) for k, v in want.items()}
    words["customers"] = {w for w in words["customers"] if not SUBSET.search(w)}
    # labels of the approved non-filing lines
    labels: dict[str, tuple[str, str]] = {}  # line -> (label, source)
    q4: dict[str, dict[str, float]] = {}
    seen: dict[str, list[str]] = {}  # line -> the periods Stage 3 holds
    for f in facts:
        if f.get("status", "approved") != "approved":
            continue
        raw = str(f.get("line_item") or "")
        if raw.startswith("co."):
            continue  # the filing's own statement lines are not KPIs
        key = item_key(raw)
        if "." not in key:
            continue
        labels.setdefault(key, (str(f.get("line_label") or raw), str(f.get("source") or "")))
        seen.setdefault(key, []).append(str(f.get("period") or "").strip())
        m = QUARTER.match(str(f.get("period") or "").strip())
        v = _millions(f)
        if m and v is not None and m.group(1) == "4":
            y = int(m.group(2)) + (2000 if len(m.group(2)) == 2 else 0)
            q4.setdefault(key, {})[f"FY{y}"] = v
    out: dict[str, dict[str, Any]] = {}
    own = _name_words(company)
    for line, (label, source) in labels.items():
        n = " ".join(w for w in _norm(label).split() if w not in own)
        kind = next((k for k, ws in words.items() if n in ws), None)
        if not kind or kind in out:
            continue
        raw_vals = {**(t.stocks.get(line) or {}), **(t.flows.get(line) or {})}
        vals: dict[str, float] = {}
        for end in fy_ends:
            v = _on(raw_vals, end)
            if v is None:
                v = (q4.get(line) or {}).get(_fy(end))
            if v is None:
                continue
            if kind in ("nrr", "grr"):
                v = _ratio_value(v)  # type: ignore[assignment]
                if v is None:
                    continue
            vals[end] = round(float(v), 6)
        if vals:
            out[kind] = {"values": vals, "label": label, "line": line, "source": source}
        elif kind not in NO_YEAR_END:
            # the measure is in Stage 3, but never at a fiscal year end (quarters of a later year, say)
            out.setdefault(NO_YEAR_END, {})[kind] = {
                "label": label,
                "periods": sorted(set(seen.get(line, []))),
            }
    return out


def _flow_by(t: Any, pred: Any) -> dict[str, float]:
    """Sum per fiscal year of the company's own lines whose concept matches (one line usually)."""
    out: dict[str, float] = {}
    for item, vals in t.flows.items():
        if pred(_concept(item)) and not item.startswith("co.segments"):
            for end, v in vals.items():
                out[end] = out.get(end, 0.0) + v
    return out


def _stock_by(t: Any, concepts: tuple[str, ...]) -> dict[str, float]:
    out: dict[str, float] = {}
    for item, vals in t.stocks.items():
        if _concept(item) in concepts and not item.startswith("co.segments"):
            for end, v in vals.items():
                out[end] = out.get(end, 0.0) + v
    return out


def revenue_mix(t: Any, labels: dict[str, str] | None = None) -> dict[str, Any]:
    """Recurring (subscription / platform) and services revenue, and their costs, from the company's own
    member lines (face-statement members ``co.income.m.*``, else the product axis ``co.segments.product.*``):
    {revenue {sub, svc}: {fy_end: v}, cost {sub, svc}, labels}. {} when the filing has no such split."""
    best: dict[str, Any] = {}
    for prefix in ("co.income.m.", "co.segments.product."):
        rev: dict[str, dict[str, float]] = {"sub": {}, "svc": {}}
        cost: dict[str, dict[str, float]] = {"sub": {}, "svc": {}}
        names: dict[str, list[str]] = {"sub": [], "svc": []}
        members: dict[str, list[tuple[str, str, dict[str, float]]]] = {"rev": [], "cost": []}
        for item, vals in t.flows.items():
            if not item.startswith(prefix):
                continue
            rest = item[len(prefix) :].split(".")
            if prefix == "co.income.m.":  # co.income.m.<namespace>.<concept>.<member namespace>.<member>
                rest = rest[1:]
            if len(rest) < 2:
                continue
            concept, member = rest[0], ".".join(rest[1:])
            if REVENUE_CONCEPT.match(concept):
                members["rev"].append((member, item, vals))
            elif COST_CONCEPT.match(concept):
                members["cost"].append((member, item, vals))
        if len(members["rev"]) < 2:
            continue
        has_recurring = any(RECURRING_MEMBER.search(m) for m, _, _ in members["rev"])
        for which, rows in members.items():
            for member, item, vals in rows:
                if RECURRING_MEMBER.search(member) or (not has_recurring and PRODUCT_MEMBER.search(member)):
                    bucket = "sub"
                else:
                    bucket = "svc"
                target = rev if which == "rev" else cost
                for end, v in vals.items():
                    target[bucket][end] = target[bucket].get(end, 0.0) + v
                if which == "rev":
                    label = str((labels or {}).get(item) or (t.lines.get(item) or {}).get("label") or "")
                    # some filings label a revenue member with its cost line's name
                    label = re.sub(r"\s*cost of (revenues?|sales)\b", "", label, flags=re.I).strip()
                    names[bucket].append(label or _member_label(member))
        if rev["sub"] and rev["svc"]:
            best = {
                "revenue": rev,
                "cost": cost if cost["sub"] and cost["svc"] else {},
                "labels": {"sub": " + ".join(names["sub"]), "svc": " + ".join(names["svc"])},
                "source": "face statement" if prefix == "co.income.m." else "revenue by product (10-K)",
            }
            break
    return best


def _member_label(member: str) -> str:
    """A member's name when the filing's label is not at hand ('crm.subscriptionandsupportmember' ->
    'Subscriptionandsupport'); company lines normally carry the filing's own label."""
    name = re.sub(r"member$", "", member.split(".")[-1], flags=re.I)
    return name.capitalize() or member


def saas_base(t: Any, facts: list[dict[str, Any]], base: dict[str, Any], company: str = "") -> dict[str, Any]:
    """``base["saas"]``: the base year's SaaS facts, what drives revenue, and what is not reported."""
    end = base["fy_end"]
    ends = list(t.fy_ends)
    prior = ends[-2] if len(ends) > 1 else None
    from erw.engine.statements import item_key

    kpis = kpi_series(t, facts, ends, company)
    line_labels = {
        item_key(str(f.get("line_item") or "")): str(f.get("line_label") or "")
        for f in facts
        if f.get("line_label")
    }
    mix = revenue_mix(t, line_labels)
    rev = {e: t.flow("revenue", e) for e in ends if t.flow("revenue", e) is not None}
    not_reported: list[dict[str, str]] = []
    uses: list[str] = []

    def kv(k: str, e: str | None) -> float | None:
        return (kpis.get(k) or {}).get("values", {}).get(e) if e else None

    sub0 = (mix.get("revenue") or {}).get("sub", {}).get(end) if mix else None
    svc0 = (mix.get("revenue") or {}).get("svc", {}).get(end) if mix else None
    if mix and (sub0 is None or svc0 is None):
        mix = {}
    # the revenue build: the first the facts support
    arr0, arr_p = kv("arr", end), kv("arr", prior)
    nrr0, grr0 = kv("nrr", end), kv("grr", end)
    crpo0, crpo_p = kv("crpo", end), kv("crpo", prior)
    cust0 = kv("customers", end)
    if arr0 is not None and arr_p is not None:
        mode = "arr"
    elif nrr0 is not None:
        mode = "retention"
    elif crpo0 is not None and crpo_p is not None:
        mode = "crpo"
    elif cust0 is not None and kv("customers", prior) is not None:
        mode = "customers"
    elif mix:
        mode = "subscription"
    else:
        mode = "total"
    partial = kpis.get(NO_YEAR_END) or {}

    def absent(kind: str, what: str) -> str:
        """Why a measure is not used: what Stage 3 holds, never more."""
        if kind in partial:
            got = partial[kind]
            when = ", ".join(x for x in got["periods"] if x) or "no dated period"
            return f"{got['label']} is in Stage 3 only for {when}, not at a fiscal year end: not used"
        return what

    if "arr" not in kpis:
        not_reported.append({"item": "ARR", "why": absent("arr", "no ARR line approved in Stage 3")})
    elif mode != "arr":
        have = ", ".join(_fy(e) for e in sorted(kpis["arr"]["values"])) or "no fiscal year end"
        not_reported.append(
            {
                "item": "ARR bridge",
                "why": f"{kpis['arr']['label']} is reported for {have}; the bridge needs the base year end "
                f"({_fy(end)}) and the year before. Shown for reference, not used to drive revenue.",
            }
        )
    if nrr0 is None:
        not_reported.append(
            {"item": "Net revenue retention", "why": absent("nrr", "not reported in Stage 3 for " + _fy(end))}
        )
    if grr0 is None:
        not_reported.append(
            {
                "item": "Gross revenue retention",
                "why": absent("grr", "not reported in Stage 3 for " + _fy(end)),
            }
        )
    if crpo0 is None:
        not_reported.append(
            {"item": "Current RPO", "why": absent("crpo", "not reported in Stage 3 for " + _fy(end))}
        )
    # the line the build drives: recurring revenue when the company splits it out, else total revenue
    line = "sub" if mix and mode in ("arr", "retention", "customers", "subscription") else "total"
    out: dict[str, Any] = {
        "revenue_mode": mode,
        "mode_label": MODE_LABELS[mode],
        "revenue_line": line,
        "fy_end": end,
    }
    if mix:
        out["mix"] = {
            "subscription": round(sub0, 4),  # type: ignore[arg-type]
            "services": round(svc0, 4),  # type: ignore[arg-type]
            "labels": mix["labels"],
            "source": mix["source"],
            "history": {
                "subscription": {_fy(e): round(v, 4) for e, v in sorted(mix["revenue"]["sub"].items())},
                "services": {_fy(e): round(v, 4) for e, v in sorted(mix["revenue"]["svc"].items())},
            },
        }
        cost = mix.get("cost") or {}
        sc, vc = (cost.get("sub") or {}).get(end), (cost.get("svc") or {}).get(end)
        if sc is not None and vc is not None:
            out["mix"]["subscription_cost"], out["mix"]["services_cost"] = round(sc, 4), round(vc, 4)
            out["mix"]["history"]["subscription_cost"] = {
                _fy(e): round(v, 4) for e, v in sorted(cost["sub"].items())
            }
            out["mix"]["history"]["services_cost"] = {
                _fy(e): round(v, 4) for e, v in sorted(cost["svc"].items())
            }
        else:
            not_reported.append(
                {
                    "item": "Cost of revenue by type",
                    "why": "the filing gives one cost of revenue: one gross margin",
                }
            )
        uses.append(
            f"Revenue mix from the {mix['source']}: {mix['labels']['sub']} {sub0:,.0f} and "
            f"{mix['labels']['svc']} {svc0:,.0f} in {_fy(end)} ($M)."
        )
    else:
        not_reported.append(
            {"item": "Subscription / services split", "why": "the filing does not split revenue by type"}
        )
    for k in ("arr", "nrr", "grr", "crpo", "rpo_kpi", "customers", "headcount"):
        if k in kpis:
            out[k] = {
                "label": kpis[k]["label"],
                "line": kpis[k]["line"],
                "by_year": _yearly(kpis[k]["values"], list(t.fy_ends)),
                "base": kpis[k]["values"].get(end),
                "prior": kpis[k]["values"].get(prior) if prior else None,
            }
    rpo = _stock_by(t, RPO) or dict(t.stocks.get("rpo") or {})
    if rpo:
        out["rpo"] = {
            "label": "Remaining performance obligations",
            "by_year": _yearly(rpo, list(t.fy_ends)),
            "base": _on(rpo, end),
        }
    elif "rpo_kpi" in out:
        out["rpo"] = out["rpo_kpi"]
    else:
        not_reported.append(
            {"item": "RPO", "why": "no remaining performance obligations in the approved Stage 3 facts"}
        )
    out.pop("rpo_kpi", None)
    # S&M and G&A when the company reports them apart
    sm, ga = _flow_by(t, SM_CONCEPT.match), _flow_by(t, GA_CONCEPT.match)
    if sm.get(end) is not None and ga.get(end) is not None:
        out["opex"] = {
            "sm": round(sm[end], 4),
            "ga": round(ga[end], 4),
            "history": {
                "sm": {_fy(e): v for e, v in sorted(sm.items())},
                "ga": {_fy(e): v for e, v in sorted(ga.items())},
            },
        }
    else:
        not_reported.append(
            {
                "item": "Sales and marketing expense",
                "why": "reported only within SG&A: magic number and CAC payback cannot be derived",
            }
        )
    dc, dn = _stock_by(t, DEFERRED_CURRENT), _stock_by(t, DEFERRED_NONCURRENT)
    if _on(dc, end) is not None:
        out["deferred"] = {
            "current": round(_on(dc, end) or 0.0, 4),
            "noncurrent": round(_on(dn, end) or 0.0, 4),
            "history": {
                "current": _yearly(dc, list(t.fy_ends)),
                "noncurrent": _yearly(dn, list(t.fy_ends)),
            },
        }
    else:
        not_reported.append(
            {"item": "Deferred revenue", "why": "no current deferred revenue on the balance sheet"}
        )
    cap = _flow_by(t, lambda c: c in CAP_SOFTWARE)
    if cap.get(end):
        out["cap_software"] = {
            "base": round(cap[end], 4),
            "history": {_fy(e): v for e, v in sorted(cap.items())},
        }
    if "headcount" not in out:
        not_reported.append(
            {"item": "Headcount", "why": "no employee count approved in Stage 3: no cost per head build"}
        )
    out["history"] = {"revenue": {_fy(e): v for e, v in sorted(rev.items())}}
    if mode == "arr":
        uses.append(
            f"ARR bridge from {out['arr']['label']} ({arr_p:,.0f} at {_fy(prior or '')} end, {arr0:,.0f} at "  # type: ignore[str-format]
            f"{_fy(end)} end, $M)"
            + (
                f" with net revenue retention {nrr0:.0%}"
                if nrr0 is not None
                else ", net new ARR as a share of the opening ARR"
            )
            + (f" and gross revenue retention {grr0:.0%}" if grr0 is not None else "")
            + "."
        )
    elif mode == "retention":
        uses.append(
            f"Net revenue retention {nrr0:.0%} ({out['nrr']['label']}) applied to last year's "
            f"{'recurring' if line == 'sub' else 'total'} revenue, plus revenue from new customers."
        )
    elif mode == "crpo":
        uses.append(
            f"Current RPO {crpo0:,.0f} ({_fy(end)} end, $M) covers next year's revenue at the company's "
            "own opening cRPO / revenue ratio."
        )
    elif mode == "customers":
        uses.append(f"{out['customers']['label']} x revenue per customer.")
    elif mode == "subscription":
        uses.append(
            "Subscription revenue growth and services growth from the company's own history (no ARR, "
            "retention or current RPO for the base year)."
        )
    else:
        uses.append("Total revenue growth (no revenue mix or recurring measure reported).")
    out["uses"] = uses
    out["not_reported"] = not_reported
    return out


def base_fields(t: Any, saas: dict[str, Any], base: dict[str, Any]) -> None:
    """Fields model3 reads from the base for the SaaS hooks (current deferred revenue)."""
    d = saas.get("deferred") or {}
    if d and model3.is_detailed(base) and base.get("other_current_liabilities") is not None:
        base["deferred_revenue_current"] = d["current"]
    end = base["fy_end"]
    ends = list(t.fy_ends)
    base["cfo"] = t.flow("cfo", end)
    if len(ends) > 1:
        base["revenue_prior"] = t.flow("revenue", ends[-2])


# ------------------------------------------------------------------ history ratios
def _stats(by_year: dict[str, float]) -> dict[str, Any] | None:
    by_year = {k: round(v, 4) for k, v in sorted(by_year.items()) if _f(v) is not None}
    if not by_year:
        return None
    vals = list(by_year.values())
    recent = vals[-3:]
    return {
        "by_year": by_year,
        "last": vals[-1],
        "avg3": round(sum(recent) / len(recent), 4),
        "min": min(vals),
        "max": max(vals),
        "years": list(by_year)[-3:],
    }


def saas_rates(t: Any, saas: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """History of the SaaS drivers, in the shape of ``history.base_rates``."""
    rows: dict[str, dict[str, float]] = {}
    rev = saas.get("history", {}).get("revenue") or {}
    mix = saas.get("mix") or {}
    mh = mix.get("history") or {}
    sub = mh.get("subscription") or {}
    line = sub if saas.get("revenue_line") == "sub" else rev
    years = sorted(rev)

    def put(name: str, y: str, v: float | None) -> None:
        if v is not None and math.isfinite(v):
            rows.setdefault(name, {})[y] = v

    arr = (saas.get("arr") or {}).get("by_year") or {}
    nrr = (saas.get("nrr") or {}).get("by_year") or {}
    grr = (saas.get("grr") or {}).get("by_year") or {}
    crpo = (saas.get("crpo") or {}).get("by_year") or {}
    cust = (saas.get("customers") or {}).get("by_year") or {}
    from erw.engine import history as _h

    ends = {_h.fy_label(e): e for e in getattr(t, "fy_ends", [])}
    whole = saas.get("revenue_line") != "sub"  # what deals added to revenue is not what they added to a part

    def organic(measure: str, rate: str, y: str, cur: float, prior: float) -> None:
        found = _h.organic(t, measure, ends[y], cur, prior) if y in ends else None
        if found:
            put(rate + _h.ORGANIC, y, found[0])
            put(rate + _h.ACQUIRED, y, found[1])

    for i, y in enumerate(years):
        p = years[i - 1] if i else None
        if p and arr.get(y) and arr.get(p):
            g = arr[y] / arr[p] - 1
            put("arr_growth", y, g)
            organic("arr", "arr_growth", y, arr[y], arr[p])
            if nrr.get(y):
                put("new_logo_pct", y, g - (nrr[y] - 1))
            if line.get(y):
                put("arr_conversion", y, line[y] / ((arr[y] + arr[p]) / 2))
        put("arr_nrr", y, nrr.get(y))
        put("rev_nrr", y, nrr.get(y))
        put("arr_grr", y, grr.get(y))
        if p and line.get(y) and line.get(p):
            g = line[y] / line[p] - 1
            put("line_growth", y, g)
            if whole:
                organic("revenue", "line_growth", y, line[y], line[p])
            if nrr.get(y):
                put("new_customer_pct", y, g - (nrr[y] - 1))
        if p and crpo.get(y) and crpo.get(p):
            put("crpo_growth", y, crpo[y] / crpo[p] - 1)
            organic("crpo", "crpo_growth", y, crpo[y], crpo[p])
        if p and crpo.get(p) and rev.get(y):
            put("crpo_coverage", y, crpo[p] / rev[y])
        if p and cust.get(y) and cust.get(p):
            put("customer_growth", y, cust[y] / cust[p] - 1)
            if line.get(y) and line.get(p) and years.index(p) > 0:
                pp = years[years.index(p) - 1]
                if cust.get(pp):
                    a1 = line[y] / ((cust[y] + cust[p]) / 2)
                    a0 = line[p] / ((cust[p] + cust[pp]) / 2)
                    put("arpu_growth", y, a1 / a0 - 1)
        if p and sub.get(y) and sub.get(p):
            put("subscription_growth", y, sub[y] / sub[p] - 1)
        svc = mh.get("services") or {}
        if p and svc.get(y) and svc.get(p):
            put("services_growth", y, svc[y] / svc[p] - 1)
        sc, vc = (mh.get("subscription_cost") or {}).get(y), (mh.get("services_cost") or {}).get(y)
        if sc is not None and sub.get(y):
            put("subscription_gm", y, 1 - sc / sub[y])
        if vc is not None and svc.get(y):
            put("services_gm", y, 1 - vc / svc[y])
        oh = (saas.get("opex") or {}).get("history") or {}
        if rev.get(y):
            put(
                "sm_pct",
                y,
                (oh.get("sm") or {}).get(y) / rev[y] if (oh.get("sm") or {}).get(y) is not None else None,
            )
            put(
                "ga_pct",
                y,
                (oh.get("ga") or {}).get(y) / rev[y] if (oh.get("ga") or {}).get(y) is not None else None,
            )
            cs = ((saas.get("cap_software") or {}).get("history") or {}).get(y)
            put("cap_software_pct", y, cs / rev[y] if cs is not None else None)
            dc = ((saas.get("deferred") or {}).get("history") or {}).get("current") or {}
            put("deferred_pct", y, dc.get(y) / rev[y] if dc.get(y) is not None else None)
    # other current liabilities without the deferred revenue now modelled on its own line
    dc_by_end = ((saas.get("deferred") or {}).get("history") or {}).get("current") or {}
    for end in t.fy_ends:
        y = _fy(end)
        cl = t.stock("current_liabilities", end)
        r = t.flow("revenue", end)
        if cl is None or not r or dc_by_end.get(y) is None:
            continue
        other = cl - sum(t.stock(k, end) or 0.0 for k in ("payables", "current_debt")) - dc_by_end[y]
        put("other_cl_pct", y, other / r)
    # buybacks % free cash flow (cash from operations - capex - capitalised software)
    for end in t.fy_ends:
        y = _fy(end)
        cfo, capex, bb = t.flow("cfo", end), t.flow("capex", end), t.flow("buybacks", end)
        cs = ((saas.get("cap_software") or {}).get("history") or {}).get(y) or 0.0
        if cfo is not None:
            fcf = cfo - (capex or 0.0) - cs
            if fcf > 0:
                put("buyback_fcf_pct", y, (bb or 0.0) / fcf)
    out: dict[str, dict[str, Any]] = {}
    for k, v in rows.items():
        st = _stats(v)
        if st:
            out[k] = st
    return out


# ------------------------------------------------------------------ drivers
def general_base(base: dict[str, Any]) -> dict[str, Any]:
    """The base as the general model sees it (no template): for its driver list and defaults."""
    return {**base, "template": ""}


def general_required(base: dict[str, Any]) -> list[str]:
    from erw.engine import forecast

    return forecast.required_drivers(general_base(base))


def required_drivers(base: dict[str, Any], general: list[str] | None = None) -> list[str]:
    """The SaaS drivers in display order, from the general model's list for the same base (``general``)."""
    if general is None:
        general = general_required(base)
    s = base["saas"]
    mode, line = s["revenue_mode"], s["revenue_line"]
    rev: list[str] = []
    if mode == "arr":
        rev = (
            ["arr_nrr", *(["arr_grr"] if s.get("grr") else []), "new_logo_pct"]
            if s.get("nrr")
            else ["arr_growth"]
        )
        rev.append("arr_conversion")
    elif mode == "retention":
        rev = ["rev_nrr", "new_customer_pct"]
    elif mode == "crpo":
        rev = ["crpo_growth", "crpo_coverage"]
    elif mode == "customers":
        rev = ["customer_growth", "arpu_growth"]
    elif mode == "subscription":
        rev = ["subscription_growth"]
    if s.get("mix") and line == "sub":
        rev.append("services_growth")
    out: list[str] = []
    if mode == "total":
        out += [d for d in general if d.startswith(model3.SEG_PREFIX) or d == "revenue_growth"]
    out += rev
    for d in general:
        if d.startswith(model3.SEG_PREFIX) or d == "revenue_growth" or d == "dilution_pct":
            continue
        if d == "gross_margin" and (s.get("mix") or {}).get("subscription_cost") is not None:
            out += ["subscription_gm", "services_gm"]
            continue
        if d == "sga_pct" and s.get("opex"):
            out += ["sm_pct", "ga_pct"]
            continue
        if d == "opex_pct" and s.get("opex"):
            out += ["sm_pct", "ga_pct", "other_opex_pct"]
            continue
        if d == "buyback_pct":
            out.append("buyback_fcf_pct")
            continue
        out.append(d)
        if d == "capex_pct" and s.get("cap_software"):
            out.append("cap_software_pct")
        if d == "other_cl_pct" and s.get("deferred"):
            out.append("deferred_pct")
    if s.get("deferred") and "deferred_pct" not in out:
        out.append("deferred_pct")
    if s.get("headcount"):
        out.append("cost_per_head_growth")
    return out


def _d(drivers: dict[str, dict[str, float]], key: str, p: str, default: float = 0.0) -> float:
    v = drivers.get(key, {}).get(p)
    return float(v) if isinstance(v, (int, float)) else default


def build(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> dict[str, Any]:
    """The revenue build and mix per forecast year, and the general drivers it implies (``general``):
    revenue_growth, gross_margin, sga_pct, capex_pct (model3 then runs the statements)."""
    s = base["saas"]
    mode, line_kind = s["revenue_mode"], s["revenue_line"]
    periods: list[str] = list(base["periods"])
    rev0 = float(base.get("revenue") or 0.0)
    mix = s.get("mix") or {}
    sub0 = float(mix.get("subscription") or 0.0) if mix else 0.0
    svc0 = float(mix.get("services") or 0.0) if mix else 0.0
    sub_share = sub0 / rev0 if mix and rev0 else 1.0
    line0 = sub0 if line_kind == "sub" else rev0
    arr = dict(s.get("arr") or {})
    crpo = dict(s.get("crpo") or {})
    cust = dict(s.get("customers") or {})
    rows: dict[str, list[float | None]] = {
        k: []
        for k in (
            "arr_beginning",
            "arr_new",
            "arr_expansion",
            "arr_churn",
            "arr_net_new",
            "arr_ending",
            "arr_nrr",
            "arr_grr",
            "arr_conversion",
            "crpo",
            "customers",
            "arpu",
            "line",
            "subscription",
            "services",
            "revenue",
        )
    }
    general: dict[str, dict[str, float]] = {}
    prev_arr = _f(arr.get("base"))
    prev_line, prev_svc, prev_rev = line0, svc0, rev0
    prev_crpo = _f(crpo.get("base"))
    prev_cust = _f(cust.get("base"))
    prior_cust = _f(cust.get("prior"))
    arpu = None
    if mode == "customers" and prev_cust:
        avg0 = (prev_cust + prior_cust) / 2 if prior_cust else prev_cust
        arpu = line0 / avg0 if avg0 else None
    for p in periods:
        beg = new = exp = churn = net = end = nrr = grr = conv = None
        if mode == "arr" and prev_arr is not None:
            beg = prev_arr
            if "arr_nrr" in drivers:
                nrr = _d(drivers, "arr_nrr", p)
                new = beg * _d(drivers, "new_logo_pct", p)
                if "arr_grr" in drivers:
                    grr = _d(drivers, "arr_grr", p)
                    churn, exp = beg * (1 - grr), beg * (nrr - grr)
                else:
                    exp = beg * (nrr - 1)  # expansion net of churn
                end = beg * nrr + new
            else:
                end = beg * (1 + _d(drivers, "arr_growth", p))
            net = end - beg
            conv = _d(drivers, "arr_conversion", p)
            line = conv * (beg + end) / 2
            prev_arr = end
        elif mode == "retention":
            line = prev_line * (_d(drivers, "rev_nrr", p) + _d(drivers, "new_customer_pct", p))
        elif mode == "crpo" and prev_crpo:
            cov = _d(drivers, "crpo_coverage", p)
            line = prev_crpo / cov if cov > 0 else prev_line
            prev_crpo = prev_crpo * (1 + _d(drivers, "crpo_growth", p))
            rows["crpo"].append(prev_crpo)
        elif mode == "customers" and prev_cust and arpu:
            c1 = prev_cust * (1 + _d(drivers, "customer_growth", p))
            arpu *= 1 + _d(drivers, "arpu_growth", p)
            line = arpu * (prev_cust + c1) / 2
            prev_cust = c1
            rows["customers"].append(c1)
            rows["arpu"].append(arpu)
        elif mode == "subscription":
            line = prev_line * (1 + _d(drivers, "subscription_growth", p))
        else:  # total: the general revenue drivers
            line = None
        if mode != "crpo":
            rows["crpo"].append(None)
        if mode != "customers":
            rows["customers"].append(None)
            rows["arpu"].append(None)
        for k, v in (
            ("arr_beginning", beg),
            ("arr_new", new),
            ("arr_expansion", exp),
            ("arr_churn", churn),
            ("arr_net_new", net),
            ("arr_ending", end),
            ("arr_nrr", nrr),
            ("arr_grr", grr),
            ("arr_conversion", conv),
        ):
            rows[k].append(v)
        if line is None:
            rows["line"].append(None)
            rows["subscription"].append(None)
            rows["services"].append(None)
            rows["revenue"].append(None)
            continue
        sub: float | None
        svc: float | None
        if line_kind == "sub":
            svc = prev_svc * (1 + _d(drivers, "services_growth", p))
            sub, rev = line, line + svc
        else:
            rev = line
            sub, svc = (rev * sub_share, rev * (1 - sub_share)) if mix else (None, None)
        rows["line"].append(line)
        rows["subscription"].append(sub)
        rows["services"].append(svc)
        rows["revenue"].append(rev)
        general.setdefault("revenue_growth", {})[p] = rev / prev_rev - 1 if prev_rev else 0.0
        prev_line, prev_svc, prev_rev = line, (svc or 0.0), rev
    # gross margin from the mix
    if "subscription_gm" in drivers and mix:
        for i, p in enumerate(periods):
            r_i = rows["revenue"][i]
            sub, svc = rows["subscription"][i], rows["services"][i]
            if r_i is None:  # total mode: the split at the base year's shares of the general revenue
                sub, svc = sub_share, 1 - sub_share
                r_i = 1.0
            gp = (sub or 0.0) * _d(drivers, "subscription_gm", p) + (svc or 0.0) * _d(
                drivers, "services_gm", p
            )
            general.setdefault("gross_margin", {})[p] = gp / r_i if r_i else 0.0
    if "sm_pct" in drivers or "ga_pct" in drivers:
        for p in periods:
            general.setdefault("sga_pct", {})[p] = _d(drivers, "sm_pct", p) + _d(drivers, "ga_pct", p)
    if "cap_software_pct" in drivers:
        for p in periods:
            general.setdefault("capex_pct", {})[p] = _d(drivers, "capex_pct", p) + _d(
                drivers, "cap_software_pct", p
            )
    return {"rows": rows, "general": general}


# the driver of each build that the current year's estimate sets in the first forecast year. A ratio
# (how much ARR or current RPO turns into revenue) takes the whole of it: the year to date measures that
# ratio. A growth build shares it among its growth drivers (GROWTH_PARTS).
CURRENT_YEAR_DRIVER = {
    "arr": "arr_conversion",
    "retention": "new_customer_pct",
    "crpo": "crpo_coverage",
    "customers": "arpu_growth",
    "subscription": "subscription_growth",
}
RATIO_DRIVERS = ("arr_conversion", "crpo_coverage")
# build -> (driver, the value at which it adds no growth): the drivers whose growth parts share the
# current year's calibration in their own proportions (calibration.share), so the year-to-date gap is not
# put on one of them (SaaS rehearsal, SNOW: new customers 15.7% of last year's revenue, then 3.4%)
GROWTH_PARTS: dict[str, tuple[tuple[str, float], ...]] = {
    "retention": (("rev_nrr", 1.0), ("new_customer_pct", 0.0)),
    "customers": (("customer_growth", 0.0), ("arpu_growth", 0.0)),
    "subscription": (("subscription_growth", 0.0),),
}


def _line0(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> float | None:
    return _f(build(base, drivers)["rows"]["line"][0])


def calibrate_current_year(
    base: dict[str, Any], drivers: dict[str, dict[str, float]], total: float
) -> dict[str, float] | None:
    """The first forecast year's values of the build's own drivers that make that year's revenue equal
    ``total``, the current year's estimate (reported quarters + guided or estimated rest).

    * ARR and current-RPO builds: the ratio (ARR conversion, cRPO coverage) the year to date implies; ARR
      or cRPO growth stays the lever.
    * Retention, customers x revenue per customer and subscription-growth builds: the growth the year
      needs, shared among the build's growth drivers in their default proportions (``GROWTH_PARTS``,
      ``calibration.share``): existing customers and new customers both grow faster or slower, as they did
      on the way to that growth.

    None when the build has no such driver or no first-year revenue (the total build is set through the
    general drivers)."""
    s = base["saas"]
    mode = s["revenue_mode"]
    key = CURRENT_YEAR_DRIVER.get(mode)
    periods = list(base["periods"])
    if not key or not periods or key not in drivers:
        return None
    rows = build(base, drivers)["rows"]
    line0, rev0 = _f(rows["line"][0]), _f(rows["revenue"][0])
    if not line0 or line0 <= 0 or rev0 is None:
        return None
    svc0 = (_f(rows["services"][0]) or 0.0) if s["revenue_line"] == "sub" else 0.0
    target = total - svc0
    if target <= 0:
        return None
    k = target / line0
    p = periods[0]
    v = _d(drivers, key, p)
    if key == "arr_conversion":
        return {key: round(v * k, 6)}
    if key == "crpo_coverage":
        return {key: round(v / k, 6)}
    names = [(d, zero) for d, zero in GROWTH_PARTS.get(mode, ((key, 0.0),)) if d in drivers]
    parts = {d: _d(drivers, d, p) - zero for d, zero in names}
    zero_of = dict(names)
    if mode != "customers":  # the line grows by the sum of the parts: exact
        need = k * (1 + sum(parts.values())) - 1
        got = calibration.share(parts, need)
        return {d: round(zero_of[d] + x, 6) for d, x in got.items()}
    # customers x revenue per customer compounds: find the common factor (or shift) by bisection
    scale = all(x > 0 for x in parts.values())

    def at(x: float) -> dict[str, float]:
        return {d: zero_of[d] + (g * x if scale else g + x) for d, g in parts.items()}

    def line(x: float) -> float:
        trial = {**drivers, **{d: {**drivers[d], p: val} for d, val in at(x).items()}}
        return _line0(base, trial) or 0.0

    lo, hi = (0.0, 50.0) if scale else (-0.9, 5.0)
    if not (line(lo) <= target <= line(hi)):
        new = (1 + v) * k - 1  # out of reach of both: the single driver, as a growth rate
        return {key: round(new, 6)}
    for _ in range(50):
        mid = (lo + hi) / 2
        if line(mid) < target:
            lo = mid
        else:
            hi = mid
    return {d: round(val, 6) for d, val in at((lo + hi) / 2).items()}


def apply_current_year(
    base: dict[str, Any], rows: list[dict[str, Any]], estimates: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Assumption rows with the first forecast year of each case's build drivers set from the current year's
    estimate (``driver_tree.current_estimates``), so the year's revenue is the reported quarters plus the
    rest, as in the general model.

    Later years do not fall off a cliff. A ratio driver takes the calibrated level in later years still at
    the flat default. A growth driver glides: the first time a row is calibrated, its later years move by
    the base case's change in the first year, fading in a straight line to nothing by the last forecast
    year (``calibration.glide``), so they end on the long-run default. Once a row carries the current-year
    label only its first year is reset (a new quarter, new guidance): the later years are the analyst's by
    then. The row's method says so; the analyst turns the current year off to set the year by hand."""
    if not estimates or not is_saas(base):
        return rows
    periods = list(base["periods"])
    by: dict[str, dict[str, dict[str, float]]] = {}
    for r in rows:
        by.setdefault(r["case"], {})[r["driver"]] = dict(r.get("values") or {})
    out = [dict(r) for r in rows]
    got_by: dict[str, dict[str, float]] = {}
    for case, est in estimates.items():
        total = _f(est.get("total"))
        if total is None or case not in by:
            continue
        got = calibrate_current_year(base, by[case], total)
        if got is not None:
            got_by[case] = got
    base_got = got_by.get("base") or {}
    base_old = by.get("base") or {}
    last = periods[-1] if periods else ""
    for case, got in got_by.items():
        est = estimates[case]
        shared = [SPECS[d].label if d in SPECS else d for d in got]
        for key, value in got.items():
            for r in out:
                if r["case"] != case or r["driver"] != key:
                    continue
                vals = dict(r["values"])
                old = vals.get(periods[0])
                first_time = not str(r.get("method") or "").startswith(driver_tree.CURRENT_METHOD)
                vals[periods[0]] = value
                tail = ""
                if key in RATIO_DRIVERS and old is not None:
                    # later years of a ratio (ARR conversion, cRPO coverage) take the level the year to
                    # date shows for the base case, in every case: how much ARR turns into revenue is the
                    # company's, not the scenario's (a downside with less ARR would otherwise keep
                    # converting more of it), and growth holds in year 2
                    later = base_got.get(key, value)
                    for p in periods[1:]:
                        if vals.get(p) is not None and abs(float(vals[p]) - float(old)) < 1e-9:
                            vals[p] = later
                elif key not in RATIO_DRIVERS and first_time and old is not None and len(periods) > 2:
                    # the cases keep their distance from the base: every case glides by the base's change
                    b_old = _f((base_old.get(key) or {}).get(periods[0]))
                    delta = base_got[key] - b_old if key in base_got and b_old is not None else value - old
                    vals = calibration.glide(vals, periods, delta)
                    tail = f" Later years glide from that level back to the default path by {last}."
                r["values"] = vals
                r["method"] = f"{driver_tree.CURRENT_METHOD}: {est.get('method') or ''}".strip()
                if len(shared) > 1 and first_time:
                    tail = (
                        f" The year-to-date growth is shared between {' and '.join(shared)} in their "
                        f"default proportions.{tail}"
                    )
                why = str(r.get("outlier_justification") or "").strip()
                how = est.get("method") or ""
                now = f"{periods[0]} is set by the quarters reported so far ({how}).{tail}"
                if not why:
                    r["outlier_justification"] = now
                elif first_time and now not in why:
                    r["outlier_justification"] = f"{why.rstrip('.')}. {now}"
    return out


def to_general(
    base: dict[str, Any], drivers: dict[str, dict[str, float]]
) -> tuple[dict[str, dict[str, float]], dict[str, Any]]:
    """The general model's drivers for one SaaS case, and the build."""
    b = build(base, drivers)
    d = {k: dict(v) for k, v in drivers.items() if k not in SPECS}
    if base["saas"]["revenue_mode"] != "total":
        d = {k: v for k, v in d.items() if not k.startswith(model3.SEG_PREFIX)}
    d.update(b["general"])
    if "sga_pct" in d and "rd_pct" not in d:
        d["rd_pct"] = {p: 0.0 for p in base["periods"]}
    return d, b


def can_project(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> bool:
    general, _ = to_general(base, drivers)
    revenue = "revenue_growth" in general or model3.segments_active(base, general)
    return revenue and ("gross_margin" in general or "ebit_margin" in general)


def complete(base: dict[str, Any], drivers: dict[str, dict[str, float]]) -> bool:
    """Every SaaS driver set for every year, and the general model complete on what they imply."""
    from erw.engine import forecast

    periods = base["periods"]
    need = [d for d in required_drivers(base) if d in SPECS or d in ("deferred_pct", "buyback_fcf_pct")]
    if not all(all(p in drivers.get(k, {}) for p in periods) for k in need):
        return False
    general, _ = to_general(base, drivers)
    if "buyback_fcf_pct" in general and "buyback_pct" not in general:
        general["buyback_pct"] = {p: 0.0 for p in periods}  # the payout group: buybacks come from FCF
    return forecast.complete(general_base(base), general)


# ------------------------------------------------------------------ the projection
def project(
    base: dict[str, Any], drivers: dict[str, dict[str, float]], settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    general, b = to_general(base, drivers)
    st = model3.project(base, general, settings)
    st["template"] = TEMPLATE
    _decorate(base, drivers, general, b, st)
    return st


def _hist(s: dict[str, Any], *path: str) -> dict[str, float]:
    cur: Any = s
    for k in path:
        cur = (cur or {}).get(k) or {}
    return dict(cur or {})


def _decorate(
    base: dict[str, Any],
    drivers: dict[str, dict[str, float]],
    general: dict[str, dict[str, float]],
    b: dict[str, Any],
    st: dict[str, Any],
) -> None:
    """The SaaS rows and the ``saas`` block on a projected case (lists aligned with ``st["periods"]``)."""
    s = base["saas"]
    periods = list(base["periods"])
    by = f"FY{str(s['fy_end'])[:4]}"
    rows = b["rows"]
    inc, bs, cf = st["income_statement"], st["balance_sheet"], st["cash_flow"]
    n = len(periods)
    rev: list[Any] = [_f(v) for v in inc["revenue"]]
    mix = s.get("mix") or {}
    sub: list[Any]
    svc: list[Any]
    sm: list[Any]

    def col0(v: Any) -> list[float | None]:
        return [_r(v)]

    # revenue mix (forecast: the build's split; total mode: the base year's shares)
    if mix:
        share = mix["subscription"] / rev[0] if rev[0] else 1.0
        sub = col0(mix["subscription"]) + [
            _r(rows["subscription"][i])
            if rows["subscription"][i] is not None
            else _r((rev[i + 1] or 0) * share)
            for i in range(n)
        ]
        svc = col0(mix["services"]) + [
            _r(rows["services"][i])
            if rows["services"][i] is not None
            else _r((rev[i + 1] or 0) * (1 - share))
            for i in range(n)
        ]
        order = list(inc)
        new_inc = {}
        for k in order:
            if k == "revenue":
                new_inc["subscription_revenue"], new_inc["services_revenue"] = sub, svc
            new_inc[k] = inc[k]
        inc.clear()
        inc.update(new_inc)
    else:
        sub, svc = cast(list[Any], [None] * (n + 1)), cast(list[Any], [None] * (n + 1))
    # S&M and G&A split of SG&A
    op = s.get("opex") or {}
    if op:
        sm = col0(op["sm"]) + [
            _r((rev[i + 1] or 0) * _d(drivers, "sm_pct", p)) for i, p in enumerate(periods)
        ]
        ga = col0(op["ga"]) + [
            _r((rev[i + 1] or 0) * _d(drivers, "ga_pct", p)) for i, p in enumerate(periods)
        ]
        new_inc = {}
        for k, v in inc.items():
            if k == "sga":
                new_inc["sales_marketing"], new_inc["general_admin"] = sm, ga
            new_inc[k] = v
        inc.clear()
        inc.update(new_inc)
    else:
        sm = [None] * (n + 1)
    # capitalised software (inside capex) on the cash flow
    cap = s.get("cap_software") or {}
    if cap:
        cf["capitalized_software"] = [_r(-cap["base"])] + [
            _r(-(rev[i + 1] or 0) * _d(drivers, "cap_software_pct", p)) for i, p in enumerate(periods)
        ]
    # ARR bridge
    arr_out: dict[str, list[Any]] = {}
    if s["revenue_mode"] == "arr":
        a = s["arr"]
        hist_nrr = _hist(s, "nrr", "by_year").get(by)
        hist_grr = _hist(s, "grr", "by_year").get(by)
        beg0, end0 = _f(a.get("prior")), _f(a.get("base"))
        line0 = mix.get("subscription") if s["revenue_line"] == "sub" else rev[0]
        arr_out = {
            "beginning": [_r(beg0)] + [_r(v) for v in rows["arr_beginning"]],
            "new": [None] + [_r(v) for v in rows["arr_new"]],
            "expansion": [None] + [_r(v) for v in rows["arr_expansion"]],
            "churn": [None] + [_r(v) for v in rows["arr_churn"]],
            "net_new": [_r(end0 - beg0) if beg0 is not None and end0 is not None else None]
            + [_r(v) for v in rows["arr_net_new"]],
            "ending": [_r(end0)] + [_r(v) for v in rows["arr_ending"]],
            "nrr": [_r(hist_nrr, 4)] + [_r(v, 4) for v in rows["arr_nrr"]],
            "grr": [_r(hist_grr, 4)] + [_r(v, 4) for v in rows["arr_grr"]],
            "conversion": [_r(line0 / ((beg0 + end0) / 2), 4) if line0 and beg0 and end0 else None]
            + [_r(v, 4) for v in rows["arr_conversion"]],
        }
        ends: list[Any] = arr_out["ending"]
        arr_out["growth"] = [None] + [
            _r(ends[i] / ends[i - 1] - 1, 4) if ends[i] and ends[i - 1] else None for i in range(1, n + 1)
        ]
        if beg0 and end0:
            arr_out["growth"][0] = _r(end0 / beg0 - 1, 4)
    # billings and deferred revenue
    billings: dict[str, list[Any]] = {}
    dfr = s.get("deferred") or {}
    if dfr and "deferred_revenue" in bs:
        cur = bs["deferred_revenue"]
        noncur = dfr.get("noncurrent") or 0.0
        dh = dfr.get("history", {}).get("current") or {}
        prior_y = f"FY{int(by[2:]) - 1}"
        ch0 = (dfr["current"] - dh[prior_y]) if prior_y in dh else None
        change: list[Any] = [_r(ch0)] + [_r((cur[i] or 0) - (cur[i - 1] or 0)) for i in range(1, n + 1)]
        bill: list[Any] = [
            _r((rev[i] or 0) + change[i]) if change[i] is not None and rev[i] is not None else None
            for i in range(n + 1)
        ]
        billings = {
            "revenue": [_r(v) for v in rev],
            "change_deferred": change,
            "billings": bill,
            "billings_growth": [None]
            + [
                _r(bill[i] / bill[i - 1] - 1, 4) if bill[i] and bill[i - 1] else None for i in range(1, n + 1)
            ],
            "deferred_current": list(cur),
            "deferred_noncurrent": [_r(noncur)] * (n + 1),
            "deferred_revenue": [_r((c or 0) + noncur) if c is not None else None for c in cur],
        }
    # RPO / current RPO
    rpo_block: dict[str, list[Any]] = {}
    crpo_by = _hist(s, "crpo", "by_year")
    if crpo_by or s.get("rpo"):
        crpo0 = crpo_by.get(by)
        crpo_f = [_r(v) for v in rows["crpo"]] if s["revenue_mode"] == "crpo" else [None] * n
        crpo_all: list[Any] = [_r(crpo0)] + crpo_f
        rpo_block = {
            "rpo": [_r(_hist(s, "rpo", "by_year").get(by))] + [None] * n,
            "crpo": crpo_all,
            "crpo_coverage": [
                _r(crpo_all[i] / rev[i + 1], 4) if i + 1 <= n and crpo_all[i] and rev[i + 1] else None
                for i in range(n + 1)
            ],
        }
    # margins
    gp = inc.get("gross_profit") or [None] * (n + 1)
    oi = inc.get("operating_income") or [None] * (n + 1)

    def pct(a: list[Any], b_: list[Any]) -> list[float | None]:
        return [_r(x / y, 4) if x is not None and y else None for x, y in zip(a, b_, strict=False)]

    sub_gm: list[Any] = [None] * (n + 1)
    svc_gm: list[Any] = [None] * (n + 1)
    if mix.get("subscription_cost") is not None:
        sub_gm = [_r(1 - mix["subscription_cost"] / mix["subscription"], 4)] + [
            _r(_d(drivers, "subscription_gm", p), 4) for p in periods
        ]
        svc_gm = [_r(1 - mix["services_cost"] / mix["services"], 4) if mix["services"] else None] + [
            _r(_d(drivers, "services_gm", p), 4) for p in periods
        ]
    rd = inc.get("rd") or [None] * (n + 1)
    margins = {
        "gross_margin": pct(gp, rev),
        "subscription_gm": sub_gm,
        "services_gm": svc_gm,
        "sm_pct": pct(sm, rev),
        "rd_pct": pct(rd, rev),
        "ga_pct": pct(inc.get("general_admin") or [None] * (n + 1), rev),
        "operating_margin": pct(oi, rev),
    }
    # cash: FCF = cash from operations - capex (capex includes capitalised software)
    cfo = cf.get("cash_from_operations") or []
    capex = cf.get("capex") or []
    sbc = inc.get("sbc") or [None] * (n + 1)
    cfo0 = _f(base.get("cfo"))
    fcf: list[float | None] = [
        _r(cfo0 - (_f(base.get("capex")) or 0.0) - (cap.get("base") or 0.0)) if cfo0 is not None else None
    ]
    for i in range(1, n + 1):
        c, x = (_f(cfo[i]) if i < len(cfo) else None), (_f(capex[i]) if i < len(capex) else None)
        fcf.append(_r(c + x) if c is not None and x is not None else None)
    fcf_m = pct(fcf, rev)
    rp = _f(base.get("revenue_prior"))
    growth: list[Any] = [_r(rev[i] / rp - 1, 4) if i == 0 and rp and rev[0] else None for i in range(1)] + [
        _r(rev[i] / rev[i - 1] - 1, 4) if rev[i] and rev[i - 1] else None for i in range(1, n + 1)
    ]
    less = [_r(f - s_) if f is not None and s_ is not None else None for f, s_ in zip(fcf, sbc, strict=False)]
    cash = {
        "fcf": fcf,
        "fcf_margin": fcf_m,
        "sbc": list(sbc),
        "sbc_pct": pct(sbc, rev),
        "fcf_less_sbc": less,
        "fcf_less_sbc_margin": pct(less, rev),
        "revenue_growth": growth,
        "rule_of_40": [
            _r(g + m, 4) if g is not None and m is not None else None
            for g, m in zip(growth, fcf_m, strict=False)
        ],
    }
    # shares: issued for SBC at the share price, bought back with free cash flow
    sh = (st.get("schedules") or {}).get("shares") or {}
    shares = {}
    if sh:
        closing = sh.get("closing") or []
        shares = {
            "opening": sh.get("opening"),
            "sbc_issued": sh.get("issued"),
            "repurchased": sh.get("repurchased"),
            "closing": closing,
            "net_dilution_pct": [None]
            + [
                _r(closing[i] / closing[i - 1] - 1, 4) if closing[i] and closing[i - 1] else None
                for i in range(1, n + 1)
            ],
            "diluted": inc.get("diluted_shares"),
            "share_price": [None] + [_r(_d(drivers, "buyback_price", p)) for p in periods],
        }
    # unit economics: only from reported (or model-derived) inputs; None = not reported
    ue = _unit_economics(s, arr_out, sub, rev, sm, gp, n)
    # headcount memo: implied employees at the cost per head growing with its driver
    head: dict[str, list[Any]] = {}
    hc = s.get("headcount") or {}
    opx = inc.get("operating_expenses") or []
    if hc.get("base") and opx and _f(opx[0]) is not None:
        cogs = inc.get("cogs") or [None] * (n + 1)
        tot = [(_f(c) or 0.0) + (_f(o) or 0.0) for c, o in zip(cogs, opx, strict=False)]
        cph = tot[0] / float(hc["base"])
        imp = [_r(hc["base"], 0)]
        cphs = [_r(cph * 1e6, 0)]
        for i, p in enumerate(periods):
            cph *= 1 + _d(drivers, "cost_per_head_growth", p)
            imp.append(_r(tot[i + 1] / cph, 0) if cph else None)
            cphs.append(_r(cph * 1e6, 0))
        head = {"employees": imp, "cost_per_head_usd": cphs}
    st["saas"] = {
        "revenue_mode": s["revenue_mode"],
        "mode_label": s.get("mode_label") or MODE_LABELS[s["revenue_mode"]],
        "revenue_line": s["revenue_line"],
        "labels": mix.get("labels") or {},
        "uses": list(s.get("uses") or []),
        "not_reported": list(s.get("not_reported") or []),
        "arr": arr_out,
        "revenue": {
            "total": [_r(v) for v in rev],
            "subscription": sub,
            "services": svc,
            "subscription_growth": _growth(sub),
            "services_share": pct(svc, rev),
        },
        "billings": billings,
        "rpo": rpo_block,
        "margins": margins,
        "cash": cash,
        "shares": shares,
        "unit_economics": ue,
        "headcount": head,
    }


def _growth(xs: list[Any]) -> list[float | None]:
    """Year-on-year growth of a column (the first year: None)."""
    out: list[float | None] = [None]
    for i in range(1, len(xs)):
        a, b = _f(xs[i]), _f(xs[i - 1])
        out.append(_r(a / b - 1, 4) if a is not None and b else None)
    return out


def _unit_economics(
    s: dict[str, Any],
    arr: dict[str, list[Any]],
    sub: list[Any],
    rev: list[Any],
    sm: list[Any],
    gp: list[Any],
    n: int,
) -> dict[str, Any]:
    """Magic number (net new ARR, else the change in recurring revenue, / last year's S&M), CAC payback in
    months (last year's S&M / (that increase x gross margin) x 12) and gross retention. A year whose inputs
    are not reported is None ("not reported"), never estimated."""
    sm_hist = _hist(s, "opex", "history", "sm")
    by = f"FY{str(s['fy_end'])[:4]}"
    prior = f"FY{int(by[2:]) - 1}"
    sm_prev0 = sm_hist.get(prior)
    if arr:
        inc = list(arr.get("net_new") or [None] * (n + 1))
        basis = "ARR: net new ARR / last year's sales and marketing"
    else:
        line = sub if s.get("mix") and any(v is not None for v in sub) else rev
        hist_line = (
            _hist(s, "mix", "history", "subscription") if s.get("mix") else _hist(s, "history", "revenue")
        )
        p0 = hist_line.get(prior)
        vals: list[Any] = [p0] + [_f(v) for v in line]

        inc = [
            vals[i + 1] - vals[i] if vals[i + 1] is not None and vals[i] is not None else None
            for i in range(n + 1)
        ]
        what = "recurring" if s.get("mix") else "total"
        basis = f"Revenue: the increase in {what} revenue / last year's sales and marketing (no ARR reported)"
    magic: list[float | None] = []
    payback: list[float | None] = []
    for i in range(n + 1):
        s_prev = sm_prev0 if i == 0 else _f(sm[i - 1])
        d = _f(inc[i]) if i < len(inc) else None
        gm = _f(gp[i]) / _f(rev[i]) if _f(gp[i]) is not None and _f(rev[i]) else None  # type: ignore[operator]
        if not s.get("opex") or s_prev is None or d is None:
            magic.append(None)
            payback.append(None)
            continue
        magic.append(_r(d / s_prev, 3) if s_prev else None)
        payback.append(_r(s_prev / (d * gm) * 12, 1) if d > 0 and gm else None)
    gr = arr.get("grr") if arr else None
    if not gr:
        g0 = _hist(s, "grr", "by_year").get(by)
        gr = [_r(g0, 4)] + [None] * n
    return {
        "magic_number": magic,
        "cac_payback_months": payback,
        "gross_retention": gr,
        "basis": basis,
    }


# ------------------------------------------------------------------ default cases
def _fade(v0: float, v1: float, n: int) -> list[float]:
    return [round(v0 + (v1 - v0) * (i + 1) / n, 4) for i in range(n)]


FADE_YEARS = 10  # a high-growth company's growth reaches the long-run rate after this many years


def _growth_fade(g0: float, n: int) -> tuple[list[float], str]:
    """The growth lever's path over the ``n`` forecast years and how it was set. A company growing at or
    above the industry module's high-growth rate fades to long-run growth over ``FADE_YEARS`` years, as
    software analysts model it (and as the Stage 5 SaaS DCF continues it), so the explicit years end part
    of the way down; a slower one reaches long-run growth by the last forecast year."""
    from erw.ingest import industry_library

    high = float(industry_library.valuation_stages(MODULE).get("high_growth") or 0.15)
    if g0 >= high and n < FADE_YEARS:
        step = (TERMINAL_GROWTH - g0) / FADE_YEARS
        path = [round(g0 + step * (i + 1), 4) for i in range(n)]
        return path, (
            f"fading to {TERMINAL_GROWTH:.0%} over {FADE_YEARS} years (high growth, at or above {high:.0%}: "
            f"{-step:.1%} a year)"
        )
    return _fade(g0, TERMINAL_GROWTH, n), f"fading to {TERMINAL_GROWTH:.0%} by the last forecast year"


def _flat_rate(
    driver: str, rates: dict[str, Any], fallback: float, lo: float, hi: float, key: str = "avg3"
) -> tuple[float, str]:
    hist = rates.get(driver)
    if not hist:
        return fallback, f"Default {fallback:.1%} (no history)"
    raw, method = latest.level(hist, key)
    v = _clip(raw, lo, hi)
    if v != raw:
        method += f", capped to {lo:g}..{hi:g}"
    return round(v, 4), method


# ratios of two flows start from the latest twelve months (erw.engine.latest); deferred revenue % revenue is
# a year-end balance (billing is seasonal) and the retention, ARR and RPO measures are reported at year end
LATEST_DRIVERS = frozenset(
    {"subscription_gm", "services_gm", "sm_pct", "ga_pct", "cap_software_pct", "buyback_fcf_pct"}
)


LEVER_LINES = {  # driver -> (label in notes, library key of its own defaults; S&M uses the top-level keys)
    "sm_pct": ("Sales and marketing", ""),
    "rd_pct": ("Research and development", "rd_pct"),
    "ga_pct": ("General and administrative", "ga_pct"),
}


def opex_leverage(
    rates: dict[str, Any], periods: list[str], drv: str = "sm_pct"
) -> tuple[list[float], str, str] | None:
    """An operating cost line % revenue with operating leverage, as software analysts model a company that
    is still scaling: from the last reported year it falls each year by the company's own average decline
    over the last three years (held between the industry module's min_step and max_step for that line), and
    stops at the mature level the module names. None (hold last year) when the module has no defaults for
    the line, there is no history, or the company already spends no more than the mature level. Returns
    (values, method, why)."""
    from erw.ingest import industry_library

    lev_all = industry_library.operating_leverage(MODULE)
    label, key = LEVER_LINES.get(drv, ("", None))  # type: ignore[assignment]
    if key is None or not lev_all:
        return None
    if key:
        lev = lev_all.get(key) if isinstance(lev_all.get(key), dict) else None
        if not lev:
            return None
        mature_v = lev.get("mature")
    else:
        lev, mature_v = lev_all, lev_all.get("mature_sm_pct")
    hist = rates.get(drv)
    if mature_v is None or not hist or not hist.get("by_year") or not periods:
        return None
    pts = list(hist["by_year"].items())
    last_y, last = pts[-1][0], float(pts[-1][1])
    fy_last = last  # the trend is measured over fiscal years; the path starts from the latest level
    lt = latest.value(hist)
    if lt is not None:
        last_y, last = str(hist[latest.LATEST].get("period") or "the latest twelve months"), lt
    mature, lo, hi = float(mature_v), float(lev["min_step"]), float(lev["max_step"])
    if last <= mature + 0.005:
        return None
    short = {"sm_pct": "S&M", "rd_pct": "R&D", "ga_pct": "G&A"}[drv]
    recent = pts[-4:]
    n = len(periods)
    if len(recent) > 1:
        own = (float(recent[0][1]) - fy_last) / (len(recent) - 1)
        trend = (
            f"its own {short} fell {own:.1%} of revenue a year over {recent[0][0]}-{pts[-1][0]}"
            if own > 0
            else f"its own {short} did not fall over {recent[0][0]}-{pts[-1][0]} ({-own:+.1%} a year)"
        )
    else:
        own, trend = lo, f"one reported year ({pts[-1][0]}), no trend of its own"
    step = _clip(own, lo, hi)
    held = "" if step == own else f", held to {lo:.1%}..{hi:.1%} a year"
    # from the latest twelve months the first forecast year is only part of a year on (latest.year_fraction)
    first = latest.year_fraction(hist)
    span = n - 1 + first
    end = max(mature, last - step * span)
    vals = [round(last + (end - last) * (first + i) / span, 4) for i in range(n)]
    stop = f", stopping at the mature software level of {mature:.0%}" if end == mature else ""
    method = (
        f"Operating leverage: {last:.1%} in {'the ' if lt is not None else ''}{last_y}, down "
        f"{(last - end) / span:.1%} a year to {end:.1%} in "
        f"{periods[-1]} ({trend}{held}{stop}; industry library)"
    )
    why = (
        f"{label} % revenue falls as the company scales (operating leverage), at its own recent "
        "pace, toward the level of mature software companies."
    )
    return vals, method, why


def sm_leverage(rates: dict[str, Any], periods: list[str]) -> tuple[list[float], str, str] | None:
    """Sales and marketing % revenue with operating leverage (:func:`opex_leverage` for S&M)."""
    return opex_leverage(rates, periods, "sm_pct")


def lever(base: dict[str, Any]) -> str:
    """The driver the cases move (the build's growth lever)."""
    s = base["saas"]
    mode = s["revenue_mode"]
    if mode == "arr":
        return "arr_nrr" if s.get("nrr") else "arr_growth"
    return {
        "retention": "rev_nrr",
        "crpo": "crpo_growth",
        "customers": "customer_growth",
        "subscription": "subscription_growth",
    }.get(mode, "revenue_growth")


def spread(base: dict[str, Any], rates: dict[str, Any]) -> dict[str, Any]:
    """Upside / downside spread on the build's lever, from the company's own history: the lever's series
    first (ARR growth, NRR, cRPO growth ...), then the revenue line's growth, then total revenue growth."""
    lv = lever(base)
    cands: list[tuple[str, dict[str, float], bool]] = []
    names = {
        "arr_nrr": "ARR growth",
        "arr_growth": "ARR growth",
        "rev_nrr": "net revenue retention",
        "crpo_growth": "current RPO growth",
        "customer_growth": "customer growth",
        "subscription_growth": "subscription revenue growth",
    }
    src = "arr_growth" if lv in ("arr_nrr", "arr_growth") else lv
    if (rates.get(src) or {}).get("by_year"):
        cands.append((names.get(lv, lv), dict(rates[src]["by_year"]), True))
    if (rates.get("line_growth") or {}).get("by_year"):
        cands.append(("recurring revenue growth", dict(rates["line_growth"]["by_year"]), True))
    if (rates.get("revenue_growth") or {}).get("by_year"):
        cands.append(("revenue growth", dict(rates["revenue_growth"]["by_year"]), True))
    return driver_tree.spread_of(cands)


def _retention_split(
    drv: str,
    path: list[float],
    shift: list[float],
    share: float,
    rates: dict[str, Any],
    periods: list[str],
    module: str | None,
) -> tuple[list[float], list[float], str]:
    """Net revenue retention and new business for one case: (retention path, new-business path, note).

    The case's growth (``path`` + ``shift``) is shared between existing customers (``share``) and new ones,
    as the base case's growth is: a downside is slower expansion and fewer new customers, not all of it in
    retention (SaaS rehearsal: a downside NRR of 102% for a company that never reported under 115%).
    Retention is then held inside its range (``calibration.case_range``: the company's own reported range
    widened by its largest yearly move, and the industry module's range for retention); what it cannot
    take goes to new business, so the case's growth is unchanged. New business is not taken below zero."""
    from erw.ingest import industry_library

    base_nrr = [1 + share * g for g in path]
    case_nrr = [1 + share * (g + sh) for g, sh in zip(path, shift, strict=True)]
    rng = calibration.case_range(
        rates.get(drv),
        "rate",
        industry_library.driver_ranges(module or MODULE).get(drv),
        label="net revenue retention",
    )
    nrr, held = calibration.hold(case_nrr, base_nrr, rng, strict=True)
    new = [max(g + sh - (r - 1), 0.0) for g, sh, r in zip(path, shift, nrr, strict=True)]
    return (
        [round(x, 4) for x in nrr],
        [round(x, 4) for x in new],
        calibration.held_note(periods, held, rng)
        + ("; the rest of the case is in new business" if held else ""),
    )


def _hold_cost(
    drv: str, path: list[float], shift_by: float, rates: dict[str, Any], periods: list[str]
) -> tuple[list[float], str]:
    """A cost ratio's path for a case (``path`` less the case's margin shift, never below zero), held
    inside the company's own range where the base path is inside it. Returns (values, method note)."""
    moved = [max(x - shift_by, 0.0) for x in path]
    if not shift_by:
        return [round(x, 4) for x in moved], ""
    label = SPECS[drv].label if drv in SPECS else model3.spec(drv).label
    rng = calibration.case_range(rates.get(drv), "margin", label=label)
    vals, held = calibration.hold(moved, list(path), rng)
    return [round(x, 4) for x in vals], calibration.held_note(periods, held, rng)


def default_cases(
    base: dict[str, Any],
    rates: dict[str, Any],
    price: dict[str, Any] | None,
    general_cases: Any,
) -> list[dict[str, Any]]:
    """Base, upside and downside SaaS drivers anchored on the company's own history. Growth levers fade
    from the last reported year to long-run growth (3%): by the final year, or over ten years for a
    high-growth company (``_growth_fade``), keeping the company's own split
    between retention and new business; the cases move the lever by the spread of its own history (fading
    to half by the last year) and sales and marketing by the general model's margin shift. Sales and
    marketing % revenue falls with scale toward a mature software level (``sm_leverage``) where the company
    is above it."""
    s = base["saas"]
    periods: list[str] = list(base["periods"])
    n = len(periods)
    mode = s["revenue_mode"]
    sp = spread(base, rates)
    sv = float(sp["value"])
    note = driver_tree.spread_note(sp, periods)
    lv = lever(base)
    lv_label = SPECS.get(lv, model3.spec(lv)).label
    # a retention build's case moves growth, shared between existing and new customers (_retention_split)
    lv_what = "growth (retention and new business in their base proportions)" if lv in RETENTION else lv_label
    gen = {(a["case"], a["driver"]): a for a in general_cases}
    req = required_drivers(base)
    out: list[dict[str, Any]] = []
    for case in ("base", "upside", "downside"):
        shift = [driver_tree.case_shift(case, i, n, sv) for i in range(n)]
        m_shift = driver_tree.CASE_MARGIN_SHIFT.get(case, 0.0)
        case_note = {
            "base": "Base case: the company's own history.",
            "upside": f"Upside: {lv_what} {note}; sales and marketing {-m_shift:+.0%} of revenue.",
            "downside": f"Downside: {lv_what} {note}; sales and marketing {-m_shift:+.0%} of revenue.",
        }[case]
        vals_by: dict[str, tuple[list[float], str, str]] = {}
        justify: dict[str, str] = {}
        # ---- the revenue build
        g_hist = rates.get("arr_growth") if mode == "arr" else rates.get("line_growth")
        g0 = (
            _clip(float(g_hist["last"]), -0.2, 0.8)
            if g_hist
            else (
                _clip(float(rates["revenue_growth"]["last"]), -0.2, 0.8)
                if rates.get("revenue_growth")
                else 0.1
            )
        )
        path, fade_txt = _growth_fade(g0, n)
        if mode == "arr":
            if "arr_nrr" in req:
                nrr0 = float(rates["arr_nrr"]["last"]) if rates.get("arr_nrr") else 1.1
                share = _clip((nrr0 - 1) / g0, 0.0, 1.0) if g0 > 0 else 0.5
                nrr, new, held_txt = _retention_split(
                    "arr_nrr", path, shift, share, rates, periods, base.get("template_from")
                )
                vals_by["arr_nrr"] = (
                    nrr,
                    f"Last NRR {nrr0:.0%}; retention keeps its {share:.0%} share of ARR growth as it fades: "
                    f"{fade_txt}{held_txt}",
                    "Net revenue retention: expansion less churn on the opening ARR.",
                )
                vals_by["new_logo_pct"] = (
                    new,
                    f"ARR growth {g0:.1%} {fade_txt}, less the retention part",
                    "New-logo ARR as a share of the opening ARR (ARR growth less NRR - 1).",
                )
                justify["arr_nrr"] = (
                    f"{vals_by['arr_nrr'][1]}. Retention fades with growth by design, so later years sit "
                    "below the company's own reported range"
                )
                if "arr_grr" in req:
                    v, m = _flat_rate("arr_grr", rates, 0.95, 0.5, 1.0, "last")
                    vals_by["arr_grr"] = (
                        [v] * n,
                        m,
                        "Gross revenue retention: the opening ARR kept before expansion (1 - churn).",
                    )
            else:
                vals_by["arr_growth"] = (
                    [round(g + sh, 4) for g, sh in zip(path, shift, strict=True)],
                    f"ARR growth {g0:.1%} {fade_txt}",
                    "Net new ARR as a share of the opening ARR.",
                )
            v, m = _flat_rate("arr_conversion", rates, 0.95, 0.5, 1.5, "last")
            vals_by["arr_conversion"] = (
                [v] * n,
                m,
                "Recurring revenue / average ARR: how much of the ARR the year recognises.",
            )
        elif mode == "retention":
            nrr0 = float(rates["rev_nrr"]["last"]) if rates.get("rev_nrr") else 1.1
            share = _clip((nrr0 - 1) / g0, 0.0, 1.0) if g0 > 0 else 0.5
            nrr, new, held_txt = _retention_split(
                "rev_nrr", path, shift, share, rates, periods, base.get("template_from")
            )
            vals_by["rev_nrr"] = (
                nrr,
                f"Last NRR {nrr0:.0%}; existing customers keep their {share:.0%} share of growth as it "
                f"fades: {fade_txt}{held_txt}",
                "Net revenue retention applied to last year's revenue.",
            )
            justify["rev_nrr"] = (
                f"{vals_by['rev_nrr'][1]}. Retention fades with growth by design, so later years sit below "
                "the company's own reported range"
            )
            vals_by["new_customer_pct"] = (
                new,
                f"Growth {g0:.1%} fading, less the retention part",
                "Revenue from customers new in the year, as a share of last year's revenue.",
            )
        elif mode == "crpo":
            c_hist = rates.get("crpo_growth")
            c0 = _clip(float(c_hist["last"]), -0.2, 0.8) if c_hist else g0
            c_path, c_txt = _growth_fade(c0, n)
            vals_by["crpo_growth"] = (
                [round(g + sh, 4) for g, sh in zip(c_path, shift, strict=True)],
                f"Last cRPO growth {c0:.1%} {c_txt}",
                "Current remaining performance obligations growth.",
            )
            v, m = _flat_rate("crpo_coverage", rates, 0.9, 0.3, 1.5, "last")
            vals_by["crpo_coverage"] = (
                [v] * n,
                m,
                "Opening current RPO / the year's revenue: how much of the year is contracted at its start.",
            )
        elif mode == "customers":
            c_hist = rates.get("customer_growth")
            c0 = _clip(float(c_hist["last"]), -0.2, 0.8) if c_hist else g0 / 2
            vals_by["customer_growth"] = (
                [round(g + sh, 4) for g, sh in zip(_fade(c0, 0.02, n), shift, strict=True)],
                f"Last customer growth {c0:.1%} fading to 2%",
                "Growth in total customers.",
            )
            a_hist = rates.get("arpu_growth")
            a0 = _clip(float(a_hist["last"]), -0.2, 0.5) if a_hist else 0.01
            vals_by["arpu_growth"] = (
                _fade(a0, 0.01, n),
                f"Last revenue per customer growth {a0:.1%} fading to 1%",
                "Growth in revenue per average customer.",
            )
        elif mode == "subscription":
            vals_by["subscription_growth"] = (
                [round(g + sh, 4) for g, sh in zip(path, shift, strict=True)],
                f"Last subscription growth {g0:.1%} {fade_txt}",
                "Subscription revenue growth.",
            )
        if "services_growth" in req:
            sv_hist = rates.get("services_growth")
            s0 = _clip(float(sv_hist["avg3"]), -0.3, 0.5) if sv_hist else 0.0
            vals_by["services_growth"] = (
                _fade(s0, TERMINAL_GROWTH, n),
                f"Services growth, 3-yr average {s0:.1%}, fading to {TERMINAL_GROWTH:.0%}",
                "Services usually follow new customers and are not where the cases differ.",
            )
        # ---- costs and capital
        for drv, fb, lo, hi, key, why in (
            (
                "subscription_gm",
                0.75,
                0.0,
                0.98,
                "avg3",
                "Subscription gross margin (hosting, support): 3-yr average.",
            ),
            (
                "services_gm",
                0.0,
                -1.0,
                0.9,
                "avg3",
                "Services gross margin: often near zero or negative (implementation work).",
            ),
            ("sm_pct", 0.35, 0.0, 1.0, "last", "Sales and marketing % revenue: last year's run-rate."),
            ("ga_pct", 0.10, 0.0, 0.6, "last", "General and administrative % revenue: last year's run-rate."),
            (
                "cap_software_pct",
                0.0,
                0.0,
                0.2,
                "avg3",
                "Capitalised software development % revenue (in capex).",
            ),
            (
                "deferred_pct",
                0.3,
                0.0,
                2.0,
                "last",
                "Current deferred revenue % revenue: billed ahead of revenue.",
            ),
            (
                "buyback_fcf_pct",
                0.0,
                0.0,
                1.0,  # past years above 100% were funded from the cash pile: not a run-rate
                "avg3",
                "Buybacks as a share of free cash flow (cash from operations - capex), at most all of it.",
            ),
        ):
            if drv in req:
                lev = opex_leverage(rates, periods, drv) if drv in LEVER_LINES else None
                if lev is not None:
                    path_sm, m, why = lev
                    shift_by = m_shift if drv == "sm_pct" else 0.0
                    moved, m_held = _hold_cost(drv, path_sm, shift_by, rates, periods)
                    vals_by[drv] = (moved, m + m_held, why)
                    # a path below the company's own range by design: the reason goes with it, so the
                    # outlier check shows it instead of blocking approval on a default the template chose
                    justify[drv] = f"{m}. {why}"
                    continue
                v, m = _flat_rate(drv, rates, fb, lo, hi, key)
                moved, m_held = _hold_cost(drv, [v] * n, m_shift if drv == "sm_pct" else 0.0, rates, periods)
                vals_by[drv] = (moved, m + m_held, why)
        if "rd_pct" in req:  # R&D comes from the general defaults unless it gains leverage with scale
            lev = opex_leverage(rates, periods, "rd_pct")
            if lev is not None:
                vals_by["rd_pct"] = lev
                justify["rd_pct"] = f"{lev[1]}. {lev[2]}"
        if "cost_per_head_growth" in req:
            vals_by["cost_per_head_growth"] = (
                [0.03] * n,
                "Default 3% a year (pay inflation)",
                "Operating cost per employee growth: with it the model shows the headcount the cost base "
                "implies.",
            )
        for drv in req:
            if drv in vals_by:
                vals, method, why = vals_by[drv]
                hist = rates.get(drv)
                basis = (
                    f"History {hist['min']:.1%} to {hist['max']:.1%}, 3-yr avg {hist['avg3']:.1%}, "
                    f"last {hist['last']:.1%}."
                    if hist
                    else "No reported history for this driver."
                )
                out.append(
                    {
                        "driver": drv,
                        "case": case,
                        "values": dict(zip(periods, vals, strict=True)),
                        "rationale": " ".join(x for x in (case_note, why, basis) if x),
                        "method": method,
                        "evidence_ids": [],
                        "is_outlier": False,
                        "outlier_justification": justify.get(drv, ""),
                    }
                )
                continue
            g = gen.get((case, drv))
            if g is None:
                continue
            g = copy.deepcopy(g)
            if drv == "sga_pct" or drv == "gross_margin":
                g["values"] = dict(gen[("base", drv)]["values"]) if ("base", drv) in gen else g["values"]
                if drv == "sga_pct":  # the margin shift moves S&G&A the way it moves S&M
                    g["values"] = {p: round(max(v - m_shift, 0.0), 4) for p, v in g["values"].items()}
            if drv == "other_cl_pct" and rates.get("other_cl_pct"):
                v, m = _flat_rate("other_cl_pct", rates, 0.08, -0.5, 1.0, "last")
                g["values"] = {p: v for p in periods}
                g["method"] = m + ", without the deferred revenue modelled on its own line"
            out.append(g)
    return _keep_order(base, out)


def _keep_order(base: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Operating leverage for a loss-making company. With an operating loss, the same margin on more revenue
    is a bigger loss, so the upside would earn less than the base. In such years the upside's sales and
    marketing (or SG&A) % is cut until its operating loss is no larger than the base's (and 0.5% of revenue
    better), and the downside's raised until its loss is at least the base's. Profitable years keep the
    plain margin shift."""
    key = next((k for k in ("sm_pct", "sga_pct") if any(r["driver"] == k for r in rows)), None)
    if key is None:
        return rows
    by: dict[str, dict[str, dict[str, float]]] = {}
    for r in rows:
        by.setdefault(r["case"], {})[r["driver"]] = dict(r["values"])
    if not all(c in by for c in ("base", "upside", "downside")):
        return rows
    try:
        is_b = project(base, by["base"])["income_statement"]
    except Exception:  # noqa: BLE001 - the defaults must not fail on an odd base year
        return rows
    periods = list(base["periods"])
    for case, sign in (("upside", 1.0), ("downside", -1.0)):
        changed = False
        for _ in range(4):  # a year's change moves later years' cash, interest and shares: settle in passes
            try:
                is_c = project(base, by[case])["income_statement"]
            except Exception:  # noqa: BLE001
                break
            moved = False
            for i, p in enumerate(periods):
                r_b, o_b = _f(is_b["revenue"][i + 1]), _f(is_b["operating_income"][i + 1])
                r_c, o_c = _f(is_c["revenue"][i + 1]), _f(is_c["operating_income"][i + 1])
                if not r_b or not r_c or o_b is None or o_c is None or o_b >= 0:
                    continue
                gap = 0.0  # operating income the case is short of (upside) or over (downside)
                target = o_b + sign * 0.005 * r_c  # upside: a smaller loss; downside: a larger one
                if sign * (o_c - target) < 0:
                    gap = target - o_c
                e_b, e_c = _f(is_b["eps_diluted"][i + 1]), _f(is_c["eps_diluted"][i + 1])
                sh = _f(is_c["diluted_shares"][i + 1])
                if e_b is not None and e_c is not None and sh:
                    e_target = e_b + sign * 0.005 * abs(e_b)
                    if sign * (e_c - e_target) < 0:
                        gap = max(gap, (e_target - e_c) * sh, key=abs)
                if gap:
                    by[case][key][p] = round(max(by[case][key][p] - gap / r_c, 0.0), 4)
                    moved = changed = True
            if not moved:
                break
        if changed:
            for r in rows:
                if r["case"] == case and r["driver"] == key:
                    r["values"] = by[case][key]
                    r["method"] = (r.get("method") or "") + (
                        "; with an operating loss, set so the case's loss is "
                        + ("smaller" if sign > 0 else "larger")
                        + " than the base case's (operating leverage)"
                    )
    return rows


# ------------------------------------------------------------------ sliders, sensitivities
def scale_growth(drivers: dict[str, dict[str, float]], k: float) -> dict[str, dict[str, float]]:
    """Copy with the build's growth scaled by ``k``: growth levers x k, retention's excess over 100% x k."""
    d = copy.deepcopy(drivers)
    for key in d:
        if key in GROWTH_LEVERS or key == "revenue_growth" or key.startswith(model3.SEG_PREFIX):
            d[key] = {p: v * k for p, v in d[key].items()}
        elif key in RETENTION:
            d[key] = {p: 1 + (v - 1) * k for p, v in d[key].items()}
    return d


def shift_margin(drivers: dict[str, dict[str, float]], dm: float) -> dict[str, dict[str, float]]:
    """Copy with the operating margin shifted by ``dm`` through sales and marketing (or SG&A)."""
    d = copy.deepcopy(drivers)
    key = "sm_pct" if "sm_pct" in d else ("sga_pct" if "sga_pct" in d else None)
    if key:
        d[key] = {p: v - dm for p, v in d[key].items()}
    return d


__all__ = [
    "CURRENT_YEAR_DRIVER",
    "GROWTH_PARTS",
    "LATEST_DRIVERS",
    "MODES",
    "SPECS",
    "TEMPLATE",
    "apply_current_year",
    "cap_software_by_year",
    "base_fields",
    "calibrate_current_year",
    "build",
    "can_project",
    "complete",
    "default_cases",
    "is_saas",
    "kpi_series",
    "project",
    "required_drivers",
    "revenue_mix",
    "saas_base",
    "saas_rates",
    "scale_growth",
    "shift_margin",
    "sm_leverage",
    "opex_leverage",
    "spread",
    "to_general",
]
