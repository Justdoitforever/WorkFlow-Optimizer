"""Rank the candidate drivers of a company's value on evidence, for the analyst to confirm (any company).

A candidate is a line the model can move: revenue growth, a segment, an operating KPI, a margin, capex or
the tax rate. Outcomes (EPS, net income, FCF, EBITDA) are not drivers and are listed apart. Each
candidate carries its evidence:

* **broker coverage**: which brokers model it in their estimate tables;
* **revisions**: how much brokers moved it from their old to their new estimates;
* **thesis mentions**: sentences in the brokers' rating, risk and upside text that name it (quote, page);
* **share**: its share of revenue (segments; company-wide drivers count as the whole);
* **value sensitivity**: the change in value per share when the driver moves one step (1 point of
  growth or margin every forecast year) in the Stage 4 model, valued with the Stage 5 engine
  (:func:`erw.engine.valuation.value_cases`). A KPI moves value through the revenue its driver tree
  builds, so it is measured through that tree's segment.

The score (0-100) weights the components; a missing component counts as zero and is named, so a
candidate with no broker coverage but large sensitivity still ranks, with the reason shown. Pure
functions: the service (:mod:`erw.services.driver_rank`) gathers the evidence.
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

WEIGHTS = {"sensitivity": 0.35, "coverage": 0.20, "revisions": 0.15, "mentions": 0.15, "share": 0.15}
STEP = 0.01  # one point of growth / margin / rate, every forecast year
FULL_REVISION = 0.05  # a 5% average revision scores in full (1 point for rates)
FULL_MENTIONS = 3
# lines that are results of the model, not drivers of it
OUTCOMES = {
    "eps",
    "net_income",
    "fcf",
    "ebitda",
    "cfo",
    "da",
    "diluted_shares",
    "pretax_income",
    "dividends",
    "buybacks",
    "fcf_yield",
    "net_margin",
    "ebitda_margin",
    "fcf_margin",
}
LABELS = {
    "revenue_growth": "Revenue growth",
    "gross_margin": "Gross margin",
    "operating_margin": "Operating margin",
    "capex_pct": "Capex (% of revenue)",
    "tax_rate": "Tax rate",
    "opex": "Operating expenses (% of revenue)",
}
# words that name a company-wide driver in a broker's sentence
TERMS = {
    "revenue_growth": (r"revenue growth", r"top[- ]line", r"sales growth", r"\brevenues?\b", r"\bsales\b"),
    "gross_margin": (r"gross margins?", r"\bgm\b", r"pricing"),
    "operating_margin": (r"operating margins?", r"\bebit margins?", r"profitability", r"operating leverage"),
    "capex_pct": (r"\bcapex\b", r"capital (?:expenditure|spending|intensity)"),
    "tax_rate": (r"tax rate", r"\btax\b"),
    "opex": (r"\bopex\b", r"operating expenses?", r"cost discipline", r"\bspending\b"),
}
COMPANY_WIDE = {"revenue_growth", "gross_margin", "operating_margin", "capex_pct", "tax_rate", "opex"}


def candidate_key(metric: str) -> str:
    """The driver a document line is evidence for ("" = an outcome, a multiple or not a driver)."""
    m = re.sub(r"_growth$", "", metric or "")
    if not m or m.startswith("multiple.") or m in OUTCOMES or m == "seg.total":
        return ""
    if m in ("revenue",):
        return "revenue_growth"
    if m in ("gross_margin", "gross_profit", "cogs"):
        return "gross_margin"
    if m in ("operating_margin", "operating_income", "ebit"):
        return "operating_margin"
    if m in ("capex", "capex_pct"):
        return "capex_pct"
    if m == "tax_rate":
        return "tax_rate"
    if m in ("fin.sg_a", "fin.r_d", "fin.opex", "fin.operating_expenses", "sga", "rd"):
        return "opex"
    if m.startswith(("seg.", "kpi.")):
        return m
    if m.startswith("fin."):
        return m  # an industry line (net interest income, deposits, loans)
    return ""


@dataclass
class Candidate:
    key: str
    label: str
    kind: str  # company | segment | kpi | line
    unit: str = ""
    score: float = 0.0
    components: dict[str, float] = field(default_factory=dict)
    evidence: dict[str, Any] = field(default_factory=dict)
    model_drivers: list[str] = field(default_factory=list)
    via: str = ""  # how the model moves it ("seg:<id> (Data Center)", "gross_margin")
    missing: list[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def kind_of(key: str) -> str:
    return (
        "company"
        if key in COMPANY_WIDE
        else key.split(".", 1)[0].replace("seg", "segment").replace("fin", "line")
    )


# ------------------------------------------------------------------ evidence
def coverage(lines: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], int]:
    """{candidate: {brokers: [...], labels: [...], unit}} from research_docs.forecast_lines, and how many
    brokers have a model at all."""
    out: dict[str, dict[str, Any]] = {}
    all_brokers: set[str] = set()
    for line in lines:
        brokers = set((line.get("brokers") or {}).keys())
        all_brokers |= brokers
        key = candidate_key(str(line.get("metric") or ""))
        if not key:
            continue
        c = out.setdefault(key, {"brokers": set(), "labels": [], "unit": line.get("unit", "")})
        c["brokers"] |= brokers
        if line.get("label") and line["label"] not in c["labels"]:
            c["labels"].append(line["label"])
    for c in out.values():
        c["brokers"] = sorted(c["brokers"])
    return out, len(all_brokers)


def revisions(values: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """{candidate: {n, mean_abs, max_abs, up, down, unit, examples}} from document values where a broker
    prints its old and new estimate for the same line and period (rates in points, amounts in %)."""
    pairs: dict[tuple[str, str, str, str, str], dict[str, float]] = {}
    for v in values:
        role = v.get("role")
        if role not in ("own", "old"):
            continue
        k = (
            str(v.get("doc_id", "")),
            str(v.get("metric")),
            str(v.get("basis", "")),
            str(v.get("period")),
            "",
        )
        pairs.setdefault(k, {})[str(role)] = float(v["value"])
        pairs[k]["_pct"] = 1.0 if v.get("unit") == "pct" else 0.0
    out: dict[str, dict[str, Any]] = {}
    for (doc, metric, _basis, period, _), p in pairs.items():
        if "own" not in p or "old" not in p:
            continue
        key = candidate_key(metric)
        if not key:
            continue
        rate = p["_pct"] == 1.0
        if rate:
            change = p["own"] - p["old"]
        elif p["old"]:
            change = p["own"] / p["old"] - 1
        else:
            continue
        r = out.setdefault(
            key, {"n": 0, "sum_abs": 0.0, "max_abs": 0.0, "up": 0, "down": 0, "rate": rate, "examples": []}
        )
        r["n"] += 1
        r["sum_abs"] += abs(change)
        r["max_abs"] = max(r["max_abs"], abs(change))
        r["up" if change > 0 else "down"] += 1 if change else 0
        if len(r["examples"]) < 3:
            r["examples"].append(
                {
                    "doc_id": doc,
                    "metric": metric,
                    "period": period,
                    "old": p["old"],
                    "new": p["own"],
                    "change": round(change, 5),
                }
            )
    for r in out.values():
        r["mean_abs"] = round(r.pop("sum_abs") / r["n"], 5)
        r["max_abs"] = round(r["max_abs"], 5)
    return out


def _terms(key: str, label: str, extra: list[str]) -> list[re.Pattern[str]]:
    words = list(TERMS.get(key, ()))
    for text in [label, *extra]:
        t = re.sub(
            r"\(.*?\)|\b(?:total|revenue|revenues|sales|segment|growth|y/y)\b", " ", text or "", flags=re.I
        )
        t = re.sub(r"\s+", " ", t).strip()
        if len(t) >= 3:
            words.append(r"\b" + re.escape(t).replace(r"\ ", r"\s+") + r"\b")
    return [re.compile(w, re.I) for w in dict.fromkeys(words)]


def mentions(
    texts: list[dict[str, Any]], key: str, label: str, extra: list[str] | None = None
) -> list[dict[str, Any]]:
    """Broker thesis / risk / upside / valuation sentences that name the candidate. ``texts``:
    ``[{text, page, doc_id, broker, kind}]``."""
    pats = _terms(key, label, extra or [])
    out = []
    seen: set[str] = set()
    for t in texts:
        s = str(t.get("text") or "")
        if s in seen or not any(p.search(s) for p in pats):
            continue
        seen.add(s)
        out.append({k: t.get(k) for k in ("text", "page", "doc_id", "broker", "kind")})
    return out


def revenue_shares(base: dict[str, Any], slug: Any) -> dict[str, dict[str, Any]]:
    """{seg.<slug>: {share, value, label, line_id}} from the Stage 4 base year's segments."""
    segs = [s for s in base.get("segments") or [] if isinstance(s.get("value"), (int, float))]
    rev = base.get("revenue")
    total = float(rev) if isinstance(rev, (int, float)) and rev else sum(float(s["value"]) for s in segs)
    out = {}
    for s in segs:
        key = "seg." + slug(str(s.get("label") or ""))
        out[key] = {
            "share": round(float(s["value"]) / total, 4) if total else None,
            "value": float(s["value"]),
            "label": str(s.get("label") or ""),
            "line_id": str(s.get("line_id") or ""),
        }
    return out


# ------------------------------------------------------------------ model mapping + sensitivity
def model_drivers(
    key: str, payload: dict[str, Any], shares: dict[str, dict[str, Any]]
) -> tuple[list[str], str]:
    """The Stage 4 assumption rows that move a candidate, and how ("" when the model has none)."""
    drivers = {
        str(a.get("driver")) for a in payload.get("assumptions") or [] if a.get("case", "base") == "base"
    }
    segs = sorted(d for d in drivers if d.startswith("seg:"))
    if key == "revenue_growth":
        if segs:  # segment rows drive revenue when the base year has segments
            return segs, "every segment's growth"
        return (["revenue_growth"], "revenue growth") if "revenue_growth" in drivers else ([], "")
    if key == "gross_margin" and "gross_margin" in drivers:
        return ["gross_margin"], "gross margin"
    if key == "operating_margin":
        for d in ("ebit_margin", "gross_margin"):
            if d in drivers:
                return [d], "operating margin" if d == "ebit_margin" else "gross margin (same effect on EBIT)"
        return [], ""
    if key == "capex_pct" and "capex_pct" in drivers:
        return ["capex_pct"], "capex % of revenue"
    if key == "tax_rate" and "tax_rate" in drivers:
        return ["tax_rate"], "tax rate"
    if key == "opex":
        for d in ("opex_pct", "sga_pct", "rd_pct"):
            if d in drivers:
                return [d], d
        return [], ""
    if key.startswith("seg."):
        info = shares.get(key)
        if info and f"seg:{info['line_id']}" in drivers:
            return [f"seg:{info['line_id']}"], f"{info['label']} growth"
        return [], ""
    # a KPI (or industry line) moves value through the segment its driver tree builds
    from erw.engine import driver_tree as dt
    from erw.ingest.kpi_vocab import canonical

    for tree in dt.trees_of(payload.get("schedules") or {}):
        for node in tree.get("nodes") or []:
            sm = str(node.get("street_metric") or "") or canonical(str(node.get("label") or ""))
            if sm and re.sub(r"_growth$", "", sm) == key:
                target = str(tree.get("target") or "")
                if target in drivers:
                    return [target], f"the revenue build of {tree.get('label') or target}"
    return [], ""


def _value(forecast: dict[str, Any], inputs: dict[str, Any]) -> tuple[float, str] | None:
    """(value, what it is): value per share, or enterprise value when Stage 5 has no shares or bridge yet
    (a % move in either ranks drivers the same way)."""
    from erw.engine import valuation as V

    try:
        res = V.value_cases(forecast, inputs)
    except Exception:  # noqa: BLE001 - an incomplete model has no value to move
        return None
    base = (res.get("cases") or {}).get("base") or {}
    v = base.get("blended")
    if v is None:
        v = (base.get("values") or {}).get("dcf_perpetuity")
    measure = "per_share"
    if v is None:
        v, measure = ((base.get("dcf") or {}).get("perpetuity") or {}).get("ev"), "enterprise_value"
    return (float(v), measure) if isinstance(v, (int, float)) and math.isfinite(v) else None


def prepare(
    payload: dict[str, Any], inputs: dict[str, Any] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(base-case forecast with driver trees compiled then frozen, valuation inputs) for measuring."""
    from erw.engine import driver_tree as dt
    from erw.engine import forecast as F
    from erw.engine import valuation as V

    fc = F.recalc(copy.deepcopy(payload))
    fc["assumptions"] = [a for a in fc.get("assumptions") or [] if a.get("case", "base") == "base"]
    sched = fc.setdefault("schedules", {})
    for tree in dt.trees_of(sched):  # trees have written their rows; freeze them so a bump stays
        sched.setdefault("driver_trees", {})[tree["key"]] = {**tree, "active": False}
    fc["case_weights"] = {"base": 1.0}
    inp = V.merge_inputs(inputs, sched.get("base") or {}, fc.get("discount_inputs"))
    if not inp.get("valuation_date"):
        from datetime import date

        inp["valuation_date"] = date.today().isoformat()
    return fc, inp


def sensitivity(
    forecast: dict[str, Any], inputs: dict[str, Any], drivers: list[str], step: float = STEP
) -> dict[str, Any] | None:
    """Value per share (or enterprise value, see ``_value``) before and after moving ``drivers`` by ``step``
    every year (base case)."""
    from erw.engine import forecast as F

    if not drivers:
        return None
    r0 = _value(F.recalc(copy.deepcopy(forecast)), inputs)
    if r0 is None:
        return None
    v0, measure = r0
    bumped = copy.deepcopy(forecast)
    for a in bumped.get("assumptions") or []:
        if a.get("driver") in drivers and a.get("case", "base") == "base":
            a["values"] = {
                p: float(x) + step for p, x in (a.get("values") or {}).items() if isinstance(x, (int, float))
            }
    r1 = _value(F.recalc(bumped), inputs)
    if r1 is None or r1[1] != measure:
        return None
    v1 = r1[0]
    return {
        "step": step,
        "measure": measure,
        "value": round(v0, 4),
        "bumped": round(v1, 4),
        "delta": round(v1 - v0, 4),
        "delta_pct": round((v1 - v0) / abs(v0), 5) if v0 else None,
    }


# ------------------------------------------------------------------ score
def score(cands: list[Candidate], n_brokers: int) -> list[Candidate]:
    """Fill each candidate's components, score and reason; highest score first."""
    top_sens = max((abs(c.evidence.get("sensitivity", {}).get("delta_pct") or 0) for c in cands), default=0.0)
    for c in cands:
        ev = c.evidence
        comp: dict[str, float] = {}
        brokers = ev.get("brokers") or []
        comp["coverage"] = len(brokers) / n_brokers if n_brokers else 0.0
        rev = ev.get("revisions") or {}
        if rev:
            full = 0.01 if rev.get("rate") else FULL_REVISION
            comp["revisions"] = min(1.0, float(rev.get("mean_abs", 0)) / full)
        else:
            comp["revisions"] = 0.0
        comp["mentions"] = min(1.0, len(ev.get("mentions") or []) / FULL_MENTIONS)
        share = ev.get("share")
        comp["share"] = float(share) if isinstance(share, (int, float)) else 0.0
        sens = (ev.get("sensitivity") or {}).get("delta_pct")
        comp["sensitivity"] = abs(sens) / top_sens if sens is not None and top_sens else 0.0
        c.components = {k: round(v, 3) for k, v in comp.items()}
        c.score = round(100 * sum(WEIGHTS[k] * v for k, v in comp.items()), 1)
        c.missing = [
            name
            for name, ok in (
                ("no broker models it", bool(brokers)),
                ("no revisions printed", bool(rev)),
                ("not named in the brokers' thesis or risks", bool(ev.get("mentions"))),
                ("no revenue share (not a segment)", isinstance(share, (int, float))),
                (
                    "the model has no driver for it" if not c.model_drivers else "value did not move",
                    sens is not None,
                ),
            )
            if not ok
        ]
        c.reason = _reason(c, n_brokers)
    return sorted(cands, key=lambda c: (-c.score, c.label))


def _reason(c: Candidate, n_brokers: int) -> str:
    ev = c.evidence
    bits = []
    sens = ev.get("sensitivity") or {}
    if sens.get("delta") is not None:
        pct = f"{(sens.get('delta_pct') or 0):+.1%}"
        if sens.get("measure") == "enterprise_value":
            bits.append(f"+1 pt moves enterprise value by {pct} (no shares in Stage 5 yet)")
        else:
            bits.append(f"+1 pt moves value by {sens['delta']:+.2f}/share ({pct})")
    if ev.get("brokers"):
        bits.append(f"modelled by {len(ev['brokers'])} of {n_brokers} brokers")
    rev = ev.get("revisions") or {}
    if rev:
        size = f"{rev['mean_abs'] * 100:.1f} pt" if rev.get("rate") else f"{rev['mean_abs']:.1%}"
        bits.append(f"revised {size} on average ({rev['up']} up, {rev['down']} down)")
    if ev.get("mentions"):
        bits.append(f"named in {len(ev['mentions'])} thesis / risk sentence(s)")
    if isinstance(ev.get("share"), (int, float)) and c.kind != "company":
        bits.append(f"{ev['share']:.0%} of revenue")
    return "; ".join(bits) or "no evidence yet"


__all__ = [
    "OUTCOMES",
    "WEIGHTS",
    "Candidate",
    "candidate_key",
    "coverage",
    "mentions",
    "model_drivers",
    "prepare",
    "revenue_shares",
    "revisions",
    "score",
    "sensitivity",
]
