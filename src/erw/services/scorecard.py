"""Decision scorecard: the brief's decision rules checked against the approved valuation.

A decision rule (Stage 1, ``ResearchBrief.decision_rules``) reads "<action> if <metric> <op> <threshold>",
e.g. "own if expected return >= 15%". Each metric is computed from the approved Stage 5 output (and the
Stage 4 case weights when Stage 5 does not carry a probability-weighted value). Pure functions, no I/O.

Payload shapes read (as written by Stage 5 today, see the NVDA demo run):

* ``wacc_build.share_price`` -> ``{"value": 159.2, "source": ...}`` or a number; else ``reverse_dcf.price``
* ``football_field`` -> ``[{"case": "base", "blended": 168.5}, {"case": "probability-weighted", ...}]``
* ``methods`` -> ``[{"method", "case", "value_per_share", "weight"}]`` (fallback for case values)
* ``reverse_dcf.implied_growth_path`` -> ``{"FY28": 0.325, ...}`` (or a list)
* ``checks`` -> a "Terminal value share ..." check whose detail holds a percentage
* Stage 4 ``case_weights`` -> ``{"base": 0.5, "upside": 0.25, "downside": 0.25}``
"""

from __future__ import annotations

import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

OPS: dict[str, Callable[[float, float], bool]] = {
    ">=": operator.ge,
    "<=": operator.le,
    ">": operator.gt,
    "<": operator.lt,
}
ACTIONS = {
    "own": "Buy / own",
    "add": "Add",
    "avoid": "Avoid",
    "trim": "Trim",
    "exit": "Exit / sell",
    "recheck": "Re-check",
}
WEIGHTED = ("probability-weighted", "weighted", "expected")


@dataclass(frozen=True)
class Metric:
    id: str
    label: str
    definition: str
    compute: Callable[[dict[str, Any], dict[str, Any]], float | None]  # (valuation, forecast) -> value


# ------------------------------------------------------------------ reading Stage 5 / Stage 4 payloads
def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, dict):
        return _num(v.get("value"))
    return None


def share_price(valuation: dict[str, Any]) -> float | None:
    price = _num((valuation.get("wacc_build") or {}).get("share_price"))
    if price is None:
        price = _num((valuation.get("reverse_dcf") or {}).get("price"))
    if price is None:
        price = _num(valuation.get("share_price") or valuation.get("price"))
    return price if price and price > 0 else None


def case_value(valuation: dict[str, Any], case: str) -> float | None:
    """Value per share for a case: the football-field blended value, else the method-weighted value."""
    for row in valuation.get("football_field") or []:
        if isinstance(row, dict) and str(row.get("case", "")).lower() == case:
            v = _num(row.get("blended"))
            if v is not None:
                return v
    methods = [
        m
        for m in valuation.get("methods") or []
        if isinstance(m, dict) and str(m.get("case", "base")).lower() == case
    ]
    vals: list[tuple[float, float]] = []
    for m in methods:
        v = _num(m.get("value_per_share"))
        if v is not None:
            vals.append((v, _num(m.get("weight")) or 0.0))
    if not vals:
        return None
    total_w = sum(w for _, w in vals)
    if total_w <= 0:
        return sum(v for v, _ in vals) / len(vals)
    return sum(v * w for v, w in vals) / total_w


def dcf_used(valuation: dict[str, Any]) -> bool:
    """False when the approved method choice leaves the DCF out (a bank: deposits and debt are its raw
    material). Stage 5 still computes a DCF for reference; nothing should present it as a value then."""
    excluded = (valuation.get("method_choice") or {}).get("excluded") or []
    return not any(isinstance(e, dict) and e.get("method") == "dcf" for e in excluded)


def template_dcf(valuation: dict[str, Any]) -> dict[str, float]:
    """An industry template's own DCF value per share by case (software: stock compensation as a cost, growth
    faded), or {} when the general DCF is the valuation's DCF."""
    own = (valuation.get("saas") or {}).get("dcf")
    if not isinstance(own, dict):
        return {}
    vals = {str(k): _num((v or {}).get("per_share")) for k, v in own.items() if isinstance(v, dict)}
    return {k: v for k, v in vals.items() if v is not None}


def template_dcf_label(valuation: dict[str, Any]) -> str:
    """What Stage 5 calls the template's DCF."""
    pt = valuation.get("price_target") or {}
    rows = [*(pt.get("weights") or []), *(pt.get("cross_checks") or [])]
    names = [str(r.get("label") or "") for r in rows if isinstance(r, dict) and r.get("method") == "dcf"]
    return next((n for n in names if n), "DCF (SBC as a cost)")


def general_dcf_is_ours(valuation: dict[str, Any]) -> bool:
    """The general DCF (its methods, sensitivity grid, reverse DCF) describes the value the report shows:
    the DCF is used, and no template DCF gives a base value outside what the general methods give."""
    if not dcf_used(valuation):
        return False
    base = template_dcf(valuation).get("base")
    if base is None:
        return not (valuation.get("saas") or {}).get("dcf")
    got = [
        v
        for m in valuation.get("methods") or []
        if isinstance(m, dict) and str(m.get("case", "base")).lower() == "base"
        for v in [_num(m.get("value_per_share"))]
        if v is not None
    ]
    return bool(got) and min(got) - 0.01 * abs(min(got)) <= base <= max(got) + 0.01 * abs(max(got))


def target_case_value(valuation: dict[str, Any], case: str) -> float | None:
    """A case's value on the price target's own method (bull or bear multiple x that case's forward metric),
    so the cases, the target and the rules measured on them share one basis. Without a multiple-based
    target (older valuations, DCF-only runs) the case's DCF value, as before."""
    v = _num((((valuation.get("price_target") or {}).get("cases") or {}).get(case) or {}).get("target"))
    return v if v is not None and v > 0 else case_value(valuation, case)


def target_weighted_value(valuation: dict[str, Any], forecast: dict[str, Any]) -> float | None:
    """The probability-weighted price target when Stage 5 has one, else the probability-weighted value."""
    v = _num((valuation.get("price_target") or {}).get("probability_weighted"))
    return v if v is not None and v > 0 else weighted_value(valuation, forecast)


def value_range(valuation: dict[str, Any], forecast: dict[str, Any] | None = None) -> list[float] | None:
    """The report's value range, one definition for the drafting engine, the editor and the linked field:
    the bear and bull price targets when Stage 5 set the target from a multiple (the same method as the
    headline target), else the lowest to highest DCF case value."""
    cases = (valuation.get("price_target") or {}).get("cases") or {}
    ends = [_num((cases.get(k) or {}).get("target")) for k in ("downside", "upside")]
    vals = [v for v in ends if v is not None and v > 0]
    if len(vals) != 2:
        vals = [
            v for v in (case_value(valuation, c) for c in ("downside", "base", "upside")) if v is not None
        ]
    return [round(min(vals), 2), round(max(vals), 2)] if vals else None


def dcf_cross_check(valuation: dict[str, Any], forecast: dict[str, Any] | None = None) -> dict[str, Any]:
    """The DCF value that may be shown next to the price target, and why there is none when there is none:
    ``{value, label, why}``.

    * The method choice leaves the DCF out (a bank): no value.
    * An industry template has a DCF of its own (software: SBC as a cost, growth faded): that DCF,
      probability-weighted across the cases, or no value while it waits for an input. The general DCF
      never stands in for it.
    * Otherwise the general DCF's probability-weighted value, unless Stage 5 says it fails its own checks
      (``results.dcf_status``: a terminal value on thin or negative earnings, a cost of debt above the cost
      of equity, a negative equity value)."""
    if not dcf_used(valuation):
        return {"value": None, "label": "", "why": "The method choice leaves the DCF out for this business."}
    saas = (valuation.get("saas") or {}).get("dcf")
    if isinstance(saas, dict) and saas:
        cw = (
            (valuation.get("results") or {}).get("case_weights") or (forecast or {}).get("case_weights") or {}
        )
        vals = {c: _num((d or {}).get("per_share")) for c, d in saas.items() if isinstance(d, dict)}
        have = {c: v for c, v in vals.items() if v is not None}
        base: dict[str, Any] = saas["base"] if isinstance(saas.get("base"), dict) else {}
        if have.get("base") is None:
            return {
                "value": None,
                "label": "",
                "why": str(base.get("note") or "The industry template's DCF has no base-case value yet.")
                + " The general DCF does not stand in for it.",
            }
        tot = sum(_num(cw.get(c)) or 0.0 for c in have)
        v = sum(have[c] * (_num(cw.get(c)) or 0.0) for c in have) / tot if tot > 0 else have["base"]
        return {
            "value": v,
            "label": "probability-weighted DCF value (SBC as a cost)"
            if tot > 0
            else "DCF value (SBC as a cost)",
            "why": "",
        }
    status = (valuation.get("results") or {}).get("dcf_status")
    if isinstance(status, dict) and status.get("usable") is False:
        return {
            "value": None,
            "label": "",
            "why": "The DCF is not shown as a cross-check: " + " ".join(status.get("reasons") or []),
            "short": str(status.get("short") or "it fails its own checks"),
        }
    gv = _general_weighted(valuation, forecast or {})
    notes = " ".join((status or {}).get("notes") or []) if isinstance(status, dict) else ""
    return {"value": gv, "label": "probability-weighted DCF value", "why": "", "notes": notes}


def weighted_value(valuation: dict[str, Any], forecast: dict[str, Any]) -> float | None:
    """Probability-weighted DCF value per share that may be shown (see ``dcf_cross_check``), or the
    cases weighted by Stage 4 for older valuations. None when the DCF fails its checks or is left out by
    an industry template's own."""
    if (valuation.get("saas") or {}).get("dcf") or isinstance(
        (valuation.get("results") or {}).get("dcf_status"), dict
    ):
        return _num(dcf_cross_check(valuation, forecast)["value"])
    return _general_weighted(valuation, forecast)


def _general_weighted(valuation: dict[str, Any], forecast: dict[str, Any]) -> float | None:
    """Stage 5's probability-weighted value of the general method mix, else cases weighted by Stage 4."""
    for row in valuation.get("football_field") or []:
        if isinstance(row, dict) and str(row.get("case", "")).lower() in WEIGHTED:
            v = _num(row.get("blended"))
            if v is not None:
                return v
    cases = list(
        dict.fromkeys(
            str(m.get("case", "base")).lower() for m in valuation.get("methods") or [] if isinstance(m, dict)
        )
    )
    weights = {str(k).lower(): _num(v) for k, v in (forecast.get("case_weights") or {}).items()}
    values: dict[str, float] = {}
    for c in cases:
        cv = case_value(valuation, c)
        if cv is not None:
            values[c] = cv
    if not values:
        return None
    if len(values) == 1:
        return next(iter(values.values()))
    w = {c: weights.get(c) or 0.0 for c in values}
    total = sum(w.values())
    if total <= 0:
        return sum(values.values()) / len(values)
    return sum(values[c] * w[c] for c in values) / total


def price_target(valuation: dict[str, Any]) -> float | None:
    """Stage 5's price target (primary method: target multiple x forward metric), when one is set."""
    v = _num((valuation.get("price_target") or {}).get("target"))
    return v if v is not None else _num((valuation.get("results") or {}).get("price_target"))


def price_target_label(valuation: dict[str, Any]) -> str:
    """ "20.0x P/E" for the target's method, or "" without a multiple-based target. A weighted target names
    the methods that make it up ("60% 9.0x EV/NTM revenue + 40% DCF"), and only those: a primary method
    left out for want of a value is not named as the target's basis."""
    pt = valuation.get("price_target") or {}
    x, label = _num(pt.get("multiple")), str(pt.get("label") or "")
    own = f"{x:.1f}x {label}" if x is not None and label else label
    weights = [w for w in pt.get("weights") or [] if isinstance(w, dict) and w.get("label")]
    if not weights:
        return own
    parts = [own if w.get("method") == pt.get("method") and own else str(w["label"]) for w in weights]
    if len(parts) == 1:
        return parts[0]
    return " + ".join(f"{_num(w.get('weight')) or 0:.0%} {p}" for w, p in zip(weights, parts, strict=True))


def expected_value(valuation: dict[str, Any], forecast: dict[str, Any]) -> float | None:
    """The value the expected return is measured to: the approved price target when Stage 5 has one (the
    report's headline), else the probability-weighted value (older valuations, DCF-only runs)."""
    t = price_target(valuation)
    return t if t is not None else weighted_value(valuation, forecast)


def expected_basis(valuation: dict[str, Any]) -> str:
    """What ``expected_value`` was measured to, for labels."""
    if price_target(valuation) is None:
        return "probability-weighted value"
    label = price_target_label(valuation)
    return f"price target ({label})" if label else "price target"


def _return(value: float | None, price: float | None) -> float | None:
    return value / price - 1 if value is not None and price else None


def reverse_dcf_first_year_growth(valuation: dict[str, Any]) -> float | None:
    rd = valuation.get("reverse_dcf") or {}
    path = rd.get("implied_growth_path")
    if isinstance(path, dict) and path:
        # a first year that is almost over is held at its base growth: read the first year that moves
        held = set(rd.get("held_periods") or [])
        return _num(next((v for k, v in path.items() if k not in held), next(iter(path.values()))))
    if isinstance(path, list) and path:
        return _num(path[0])
    return None


def reverse_dcf_first_year(valuation: dict[str, Any]) -> tuple[str, float, float | None] | None:
    """(fiscal year, growth the share price implies for it, the base case's growth in the same year): the
    first year of the implied path that is not held. The two growth rates are of one year, so a report can
    set one against the other; "" when the path does not name its years."""
    g = reverse_dcf_first_year_growth(valuation)
    if g is None:
        return None
    rd = valuation.get("reverse_dcf") or {}
    path, base = rd.get("implied_growth_path"), rd.get("base_growth_path")
    if not isinstance(path, dict):
        return "", g, None
    held = set(rd.get("held_periods") or [])
    year = next((k for k in path if k not in held), next(iter(path)))
    return str(year), g, _num(base.get(year)) if isinstance(base, dict) else None


def terminal_value_share(valuation: dict[str, Any]) -> float | None:
    v = _num(valuation.get("tv_share") or valuation.get("terminal_value_share"))
    if v is not None:
        return v
    for c in valuation.get("checks") or []:
        if isinstance(c, dict) and "terminal value share" in str(c.get("name", "")).lower():
            m = re.search(r"(-?\d+(?:\.\d+)?)\s*%", str(c.get("detail", "")))
            if m:
                return float(m.group(1)) / 100
    return None


METRICS: dict[str, Metric] = {
    m.id: m
    for m in (
        Metric(
            "expected_return",
            "Expected return",
            "Stage 5 price target / share price - 1; without a price target, the probability-weighted "
            "value per share",
            lambda v, f: _return(expected_value(v, f), share_price(v)),
        ),
        Metric(
            "target_return",
            "Return to price target",
            "Stage 5 price target (target multiple x forward metric, plus dividends) / share price - 1",
            lambda v, f: _return(price_target(v), share_price(v)),
        ),
        Metric(
            "base_return",
            "Base-case return",
            "Base-case value per share on the price target's method (else DCF) / price - 1",
            lambda v, f: _return(target_case_value(v, "base"), share_price(v)),
        ),
        Metric(
            "downside_return",
            "Downside-case return",
            "Downside-case value per share on the price target's method (else DCF) / price - 1",
            lambda v, f: _return(target_case_value(v, "downside"), share_price(v)),
        ),
        Metric(
            "upside_return",
            "Upside-case return",
            "Upside-case value per share on the price target's method (else DCF) / price - 1",
            lambda v, f: _return(target_case_value(v, "upside"), share_price(v)),
        ),
        Metric(
            "reverse_dcf_growth",
            "Market-implied first-year growth",
            "First year of the reverse-DCF implied revenue growth path",
            lambda v, f: reverse_dcf_first_year_growth(v),
        ),
        Metric(
            "tv_share",
            "Terminal value share of EV",
            "Present value of the terminal value / enterprise value (base case)",
            lambda v, f: terminal_value_share(v),
        ),
    )
}


# ------------------------------------------------------------------ evaluation
@dataclass(frozen=True)
class RuleResult:
    label: str
    metric: str
    metric_label: str
    op: str
    threshold: float | None
    action: str
    value: float | None
    status: str  # "met" | "not_met" | "not_computable" | "incomplete"

    @property
    def sentence(self) -> str:
        act = ACTIONS.get(self.action, self.action or "Act")
        thr = f"{self.threshold:.1%}" if self.threshold is not None else "?"
        return f"{act} if {self.metric_label.lower()} {self.op} {thr}"


def rule_label(rule: dict[str, Any]) -> str:
    if (rule.get("label") or "").strip():
        return str(rule["label"]).strip()
    metric = METRICS.get(str(rule.get("metric", "")))
    thr = _num(rule.get("threshold"))
    act = ACTIONS.get(str(rule.get("action", "")), str(rule.get("action", "")) or "Act")
    if metric is None:
        return "Incomplete rule"
    return f"{act} if {metric.label.lower()} {rule.get('op', '>=')} {thr:.1%}" if thr is not None else act


def is_complete(rule: dict[str, Any]) -> bool:
    return (
        str(rule.get("metric", "")) in METRICS
        and str(rule.get("op", "")) in OPS
        and _num(rule.get("threshold")) is not None
    )


def evaluate(
    rules: list[dict[str, Any]], valuation: dict[str, Any] | None, forecast: dict[str, Any] | None = None
) -> list[RuleResult]:
    """Check each decision rule against the approved valuation (and forecast case weights)."""
    valuation, forecast = valuation or {}, forecast or {}
    out = []
    for rule in rules or []:
        if not isinstance(rule, dict):
            continue
        metric = METRICS.get(str(rule.get("metric", "")))
        op = str(rule.get("op", ">="))
        thr = _num(rule.get("threshold"))
        action = str(rule.get("action", ""))
        if metric is None or op not in OPS or thr is None:
            out.append(
                RuleResult(
                    rule_label(rule), str(rule.get("metric", "")), "?", op, thr, action, None, "incomplete"
                )
            )
            continue
        value = metric.compute(valuation, forecast)
        status = "not_computable" if value is None else ("met" if OPS[op](value, thr) else "not_met")
        out.append(RuleResult(rule_label(rule), metric.id, metric.label, op, thr, action, value, status))
    return out


def by_action(results: list[RuleResult]) -> dict[str, list[RuleResult]]:
    groups: dict[str, list[RuleResult]] = {}
    for r in results:
        groups.setdefault(r.action, []).append(r)
    return groups


def triggered(results: list[RuleResult]) -> list[str]:
    """Actions whose rules are ALL met (rules sharing an action are read as "and")."""
    return [a for a, rs in by_action(results).items() if rs and all(r.status == "met" for r in rs)]


def summary(results: list[RuleResult]) -> str:
    """One line on what the rules point to, e.g. "No action triggered: Buy / own 1 of 2 rules met."."""
    if not results:
        return "No decision rules in the brief."
    acts = triggered(results)
    parts = []
    for action, rs in by_action(results).items():
        n_met = sum(r.status == "met" for r in rs)
        parts.append(
            f"{ACTIONS.get(action, action)} {n_met} of {len(rs)} rule{'s' if len(rs) != 1 else ''} met"
        )
    unknown = sum(r.status in ("not_computable", "incomplete") for r in results)
    head = "Triggered: " + ", ".join(ACTIONS.get(a, a) for a in acts) if acts else "No action triggered"
    tail = f"; {unknown} not computable yet" if unknown else ""
    return f"{head} ({'; '.join(parts)}){tail}."
