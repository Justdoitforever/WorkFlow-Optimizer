"""The industry library: one data file for everything the workbench knows about an industry.

``industry_library.json`` holds one **module** per industry or business model (banks, software, retail...):

* ``sic``: the SEC SIC code prefixes it covers (the longest matching prefix wins);
* ``segment_words``: words that name a business of this kind in a segment's name or description
  (:mod:`erw.services.industry_fit` matches a module to each of a company's segments with them);
* ``measures``: what brokers model for it (key, wordings, unit, stock / flow / rate), read by the
  research-document reader through :mod:`erw.ingest.kpi_templates`;
* ``pack``: the Stage 2 methodology (revenue and cost drivers, KPIs, external factors, starter peers),
  read through :mod:`erw.agents.stage2_packs`; ``null`` while nobody has written one;
* ``esg_material``: the ESG topics material to the industry, each with why (:func:`esg_material`);

the ESG **topics** (``esg_topics``: pillar E, S or G, label and the words that find the topic in a 10-K),

and the KPI vocabulary's **families** (which wording is which measure, and the modules it belongs to),
read through :mod:`erw.ingest.kpi_vocab`.

Before this file the three readers each kept their own list with their own SIC codes, so they could
disagree about a company (an insurer had measures but no industry in Stage 2; two SIC codes were software
to one reader and internet to another). Now a SIC code leads to one module for all of them, and an
industry is added by adding a module here, not code.

Design: docs/design/company-first-industry-fit.md, step 3. Matching modules to a company's segments
(instead of one SIC code for the whole company) is step 4.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA = Path(__file__).with_name("industry_library.json")
GUIDES = Path(__file__).with_name("industry_model_guides.json")
GENERIC_ID = "generic"


@dataclass(frozen=True)
class Module:
    id: str
    label: str
    sic: tuple[str, ...]
    segment_words: tuple[str, ...]  # words naming a business of this kind (matching modules to segments)
    measures: tuple[dict[str, Any], ...]  # raw measure records (kpi_templates turns them into Measure)
    pack: dict[str, Any] | None  # raw Stage 2 pack (stage2_packs turns it into Pack)
    forecast_template: str = ""  # Stage 4 template ("bank"); "" = the general three-statement model


@lru_cache(maxsize=1)
def _raw() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(DATA.read_text(encoding="utf-8"))
    return data


@lru_cache(maxsize=1)
def modules() -> tuple[Module, ...]:
    return tuple(
        Module(
            id=str(m["id"]),
            label=str(m.get("label") or m["id"]),
            sic=tuple(str(s) for s in m.get("sic") or ()),
            segment_words=tuple(str(w).lower() for w in m.get("segment_words") or ()),
            measures=tuple(m.get("measures") or ()),
            pack=m.get("pack") or None,
            forecast_template=str(m.get("forecast_template") or ""),
        )
        for m in _raw().get("modules") or []
    )


def module_by_id(module_id: str) -> Module | None:
    return next((m for m in modules() if m.id == module_id), None)


def module_for_sic(sic: str) -> Module | None:
    """The module covering an SEC SIC code (the longest matching prefix wins); None when none does."""
    code = (sic or "").strip().split(" ")[0]
    if not code:
        return None
    best: tuple[int, Module] | None = None
    for m in modules():
        for p in m.sic:
            if code.startswith(p) and (best is None or len(p) > best[0]):
                best = (len(p), m)
    return best[1] if best else None


def forecast_template(module_id: str | None) -> str:
    """The Stage 4 forecast template an industry module asks for ("bank"), or "" for the general model."""
    m = module_by_id(module_id) if module_id else None
    return m.forecast_template if m else ""


def valuation_stages(module_id: str | None) -> dict[str, Any]:
    """A module's valuation stages (growth and profitability stage -> methods and price-target weights,
    as practitioners value that industry), or {} when the module has none (the general rules apply)."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id and isinstance(m.get("valuation_stages"), dict):
            return dict(m["valuation_stages"])
    return {}


def terminal_value(module_id: str | None, profile: str = "") -> dict[str, Any]:
    """How the general DCF's terminal value treats the cycle for this industry: the module's own
    ``terminal_value`` rule ({normalise: "mid_cycle", min_years, why}), else the rule for the valuation
    profile (``valuation_defaults.terminal_value_by_profile``), else {} (the forecast's own terminal year,
    unless its earnings are too thin to value)."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id and isinstance(m.get("terminal_value"), dict):
            return {**m["terminal_value"], "module": module_id}
    by_profile = (_raw().get("valuation_defaults") or {}).get("terminal_value_by_profile") or {}
    if profile and isinstance(by_profile.get(profile), dict):
        return {**by_profile[profile], "profile": profile}
    return {}


def current_year_rule(module_id: str | None) -> dict[str, Any]:
    """What this year's growth says about the later years, when the first forecast year is set from
    reported quarters: a module's ``current_year_growth`` rule ({later_years: "default_path", why}) keeps
    the change a step in the level (revenue set by a commodity price or a fare or freight cycle); {} lets
    it fade over the forecast (every other company)."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id and isinstance(m.get("current_year_growth"), dict):
            return {**m["current_year_growth"], "module": module_id}
    return {}


def growth_default(module_id: str | None) -> dict[str, Any]:
    """How the default growth path is set for a module whose demand follows a cycle: its
    ``growth_default`` rule ({kind: "through_cycle", floor, cap, min_years, why}: the median of the
    reported years' growth, not last year's); {} for every other module (last year's growth fading)."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id and isinstance(m.get("growth_default"), dict):
            return {**m["growth_default"], "module": module_id}
    return {}


def order_book_rule(module_id: str | None) -> dict[str, Any]:
    """When a module's order-book revenue build may start ({min_cover: backlog / revenue}); {} when the
    module has no such rule (no minimum)."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id and isinstance(m.get("order_book"), dict):
            return dict(m["order_book"])
    return {}


def peer_groups(module_id: str | None) -> list[dict[str, Any]]:
    """The module's sub-industry peer groups: ``[{id, label, words, tickers}]`` ([] for the generic module
    or an unknown one)."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id:
            return [dict(g) for g in m.get("peer_groups") or [] if isinstance(g, dict) and g.get("id")]
    return []


def match_peer_group(module_id: str | None, text: str, tickers: Any = ()) -> dict[str, Any] | None:
    """The sub-industry a company belongs to, with the evidence, or None when nothing places it (then no
    sub-industry peers are proposed). A company that is itself one of a group's representative tickers is
    in that group (``how: "listed"``); otherwise the group whose wordings its business description uses
    most (``how: "wording"``, ``hits: {wording: count}``): at least two different wordings or three uses,
    and strictly more than any other group."""
    groups = peer_groups(module_id)
    own = {str(t).upper() for t in tickers or () if t}
    for g in groups:
        if own & {str(t).upper() for t in g.get("tickers") or []}:
            return {**g, "how": "listed", "hits": {}}
    low = (text or "").lower()
    scored: list[tuple[tuple[int, int], dict[str, Any]]] = []
    for g in groups:
        hits = {}
        for w in g.get("words") or []:
            n = len(re.findall(rf"(?<![a-z0-9]){re.escape(str(w).lower())}(?![a-z0-9])", low))
            if n:
                hits[str(w)] = n
        if len(hits) >= 2 or sum(hits.values()) >= 3:
            scored.append(((len(hits), sum(hits.values())), {**g, "how": "wording", "hits": hits}))
    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    return scored[0][1]


def peer_group_of(module_id: str | None, own_ticker: str, peer_tickers: Any = ()) -> dict[str, Any] | None:
    """The group a peer set sits in, without the company's text: the group listing the company itself, else
    the one holding the most of its peers (at least two, and more than any other group)."""
    groups = peer_groups(module_id)
    own = str(own_ticker or "").upper()
    for g in groups:
        if own and own in {str(t).upper() for t in g.get("tickers") or []}:
            return g
    have = {str(t).upper() for t in peer_tickers or () if t}
    counts = sorted(
        ((len(have & {str(t).upper() for t in g.get("tickers") or []}), i) for i, g in enumerate(groups)),
        reverse=True,
    )
    if not counts or counts[0][0] < 2 or (len(counts) > 1 and counts[0][0] == counts[1][0]):
        return None
    return groups[counts[0][1]]


def reasonableness(module_id: str | None) -> list[dict[str, Any]]:
    """A module's own reasonableness rules for a forecast (erw.engine.sanity): each names a line of the
    forecast, a rule (floor, ceiling, history_range, history_peak, gains_leverage) and where the
    yardstick comes from. [] for a module without any: only the general checks run."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id:
            return [dict(r) for r in m.get("reasonableness") or [] if isinstance(r, dict)]
    return []


def acquired_measures(module_id: str | None) -> list[dict[str, Any]]:
    """The measures of a module's industry that an acquisition or divestiture changes besides revenue
    (erw.ingest.acquisitions): a bank's loans and deposits, software's remaining performance obligation and
    ARR, a retailer's stores. Each has a key, a label, the wordings filings use, whether it is a balance,
    its unit and the forecast driver its growth feeds. ``part_of``: the larger measure it is a part of
    (current RPO of RPO), so a figure for the whole bounds it. ``series``: the driver-tree series it is the
    level of (a retailer's stores). [] for a module without any: revenue only."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id:
            return [dict(r) for r in m.get("acquired_measures") or [] if isinstance(r, dict)]
    return []


def whole_of(measure: str) -> str:
    """The measure another one is a part of (``part_of`` in any module's ``acquired_measures``), or ""."""
    for m in _raw().get("modules") or []:
        for r in m.get("acquired_measures") or []:
            if isinstance(r, dict) and r.get("key") == measure and r.get("part_of"):
                return str(r["part_of"])
    return ""


def acquired_series() -> dict[str, list[str]]:
    """Driver-tree series -> the acquired measures that are its level (stores: stores, restaurants)."""
    out: dict[str, list[str]] = {}
    for m in _raw().get("modules") or []:
        for r in m.get("acquired_measures") or []:
            if isinstance(r, dict) and r.get("series") and r["key"] not in out.get(str(r["series"]), []):
                out.setdefault(str(r["series"]), []).append(str(r["key"]))
    return out


def operating_leverage(module_id: str | None) -> dict[str, Any]:
    """A module's operating-leverage defaults for Stage 4 (how its sales and marketing, R&D and G&A % revenue
    fall with scale, and the mature level each stops at), or {} when the module has none (last year's ratio
    is held)."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id and isinstance(m.get("operating_leverage"), dict):
            return dict(m["operating_leverage"])
    return {}


def store_tables(module_id: str | None) -> dict[str, Any]:
    """The module's ``store_tables``: which printed rows, heads and sentences are which operating measure of
    a company that runs on locations (erw.ingest.store_data), or {} when the industry has none."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id and isinstance(m.get("store_tables"), dict):
            return dict(m["store_tables"])
    return {}


def store_model(module_id: str | None) -> dict[str, Any]:
    """The constants of the module's retail forecast template (erw.engine.retail_model), or {}."""
    for m in _raw().get("modules") or []:
        if module_id and m.get("id") == module_id and isinstance(m.get("store_model"), dict):
            return dict(m["store_model"])
    return {}


def driver_ranges(module_id: str | None) -> dict[str, dict[str, Any]]:
    """The module's ``driver_ranges``: driver -> {low, high, source}, the range an upside or downside value
    of that driver stays inside (erw.engine.calibration.case_range). {} when the module gives none: a
    scenario is then held to the company's own history only."""
    if not module_id:
        return {}
    for m in _raw().get("modules", []):
        if m.get("id") == module_id:
            got = m.get("driver_ranges") or {}
            return {str(k): dict(v) for k, v in got.items() if isinstance(v, dict)}
    return {}


@lru_cache(maxsize=1)
def _guides() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(GUIDES.read_text(encoding="utf-8"))
    return dict(data.get("guides") or {})


def model_guide(module_id: str | None) -> dict[str, Any]:
    """How a module's industry is normally modelled and valued (``industry_model_guides.json``): the
    build, what it needs, the metrics to watch, the valuation methods and what misleads. A copy, with
    ``module`` (the id asked for) and ``generic`` (True when the module has no guide of its own: the
    generic guide comes back, which says that no industry build exists)."""
    import copy

    own = _guides().get(str(module_id or ""))
    guide = copy.deepcopy(own if own and module_id != GENERIC_ID else _guides().get(GENERIC_ID) or {})
    guide["module"] = str(module_id or "")
    guide["generic"] = not own or module_id == GENERIC_ID
    return guide


def guided_modules() -> list[str]:
    """Module ids with a model guide of their own."""
    return [k for k in _guides() if k != GENERIC_ID]


def families() -> tuple[dict[str, Any], ...]:
    """The KPI vocabulary's families as stored: {key, label, pattern, industries}."""
    return tuple(_raw().get("families") or ())


def esg_topics() -> dict[str, dict[str, Any]]:
    """ESG topic key -> {pillar: E | S | G, label, words (regex fragments that find it in a 10-K)}."""
    return dict(_raw().get("esg_topics") or {})


def esg_material(module_id: str) -> list[dict[str, str]]:
    """The ESG topics material to a module's industry, [{topic, why}], in the order the library lists
    them; the generic module's list for a module without one (or an unknown id)."""
    for mid in (module_id, GENERIC_ID):
        for m in _raw().get("modules") or []:
            if m.get("id") == mid and m.get("esg_material"):
                return [dict(x) for x in m["esg_material"]]
    return []


def labels() -> dict[str, str]:
    """Module id -> the short name shown to the analyst."""
    return {m.id: m.label for m in modules()}


# ------------------------------------------------------------------ upside and downside cases
def case_shocks(module_id: str | None) -> tuple[list[dict[str, Any]], str]:
    """(risks, module id they come from): what can go wrong, or right, for an industry, in order of
    importance, and the model drivers each acts on (``case_shocks``; erw.engine.shocks). A module without
    any, or an unknown id, gets the generic module's."""
    for mid in (module_id, GENERIC_ID):
        for m in _raw().get("modules") or []:
            if mid and m.get("id") == mid and m.get("case_shocks"):
                return [dict(x) for x in m["case_shocks"]], str(mid)
    return [], ""


def case_shock_measures() -> dict[str, dict[str, Any]]:
    """Measure key -> how a case shock is sized on it (``case_shock_measures``)."""
    got = _raw().get("case_shock_measures") or {}
    return {str(k): dict(v) for k, v in got.items() if isinstance(v, dict)}


def captive_finance() -> dict[str, Any]:
    """How a maker's own finance arm is recognised and valued (``captive_finance``): member_words /
    not_words (regexes on a member's name), max_revenue_share, valuation, lender_words."""
    return dict(_raw().get("captive_finance") or {})


def higher_is_worse() -> frozenset[str]:
    """Model drivers where a higher value hurts (cost and loss ratios)."""
    return frozenset(str(d) for d in _raw().get("cost_drivers") or ())


__all__ = [
    "DATA",
    "GENERIC_ID",
    "Module",
    "acquired_measures",
    "captive_finance",
    "growth_default",
    "order_book_rule",
    "case_shock_measures",
    "case_shocks",
    "esg_material",
    "esg_topics",
    "families",
    "forecast_template",
    "guided_modules",
    "higher_is_worse",
    "labels",
    "module_by_id",
    "model_guide",
    "module_for_sic",
    "modules",
    "operating_leverage",
    "reasonableness",
    "store_model",
    "store_tables",
    "valuation_stages",
]
