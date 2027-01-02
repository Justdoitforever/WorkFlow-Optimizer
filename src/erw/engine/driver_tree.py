"""Bottom-up revenue (and margin) driver trees for the Stage 4 forecast.

Sell-side models build revenue per segment from operating drivers rather than one growth rate: market
size x share, units x price, subscribers x ARPU, ARR roll-forwards, stores x sales per store with comps,
average balances x yield, or the sum of a segment's revenue lines (net interest income + fees). This module
holds a small library of such **generic patterns** (no company or sector is hard-coded), evaluates a tree
per case and year, and **compiles** it into the drivers the linked three-statement model already reads
(:mod:`erw.engine.model3`):

* a tree on segment ``line_id`` -> ``seg:<line_id>`` growth (tree revenue / prior year tree revenue - 1,
  the reported base year being year 0), so the model's segment revenue equals the tree's revenue;
* a tree on total revenue (company without usable segments) -> ``revenue_growth``;
* when every segment tree carries a margin node -> the mix-weighted ``gross_margin`` (or ``ebit_margin``
  when the company reports no gross profit), so a growing high-margin segment lifts the group margin. The
  base-year gap between the reported margin and the segments' mix (unallocated costs) is held constant.

Payload (additive; older payloads have none and nothing changes): ``schedules.driver_trees`` maps a tree
key to a tree::

    {key, target ("seg:<line_id>" | "revenue_growth"), label, order, pattern, active, base_label,
     base_revenue, formula (revenue, for "custom"), reason, evidence [..], alternatives [{pattern, reason}],
     series {name: {label, unit, values {FY: v}, source, street_metric}},
     nodes [{key, label, unit, role ("input" | "derived"), formula, base, history {FY: v},
             values {case: {period: v}}, method, source, street_metric}]}

Formulas are arithmetic over node keys with ``prev(x)`` (prior year) and ``avg(x)`` (average of the
opening and closing value); the tree's revenue node is always ``revenue``. Money is $ millions.
"""

from __future__ import annotations

import ast
import copy
import keyword
import math
import re
import statistics
from dataclasses import dataclass, field
from typing import Any

from erw.engine import calibration

SEG_PREFIX = "seg:"
TOTAL_TARGET = "revenue_growth"
# a build of several segments together (a company-wide KPI such as total ARR or paid members that no one
# segment owns): target "group:<tree key>", the segments' line ids in tree["members"]; every member's
# growth is written from the group's revenue
GROUP_PREFIX = "group:"
# patterns that can start from the latest reported quarter of the current year when the KPI has no
# base-year (fiscal year-end) value: a level (ARR, subscribers, balances) and a ratio to its average
ANCHORABLE = {
    "arr": ("arr", "realization"),
    "subscribers_arpu": ("subscribers", "arpu"),
    "balance_yield": ("balance", "yield"),
}
LEVEL_SERIES = {"arr": "arr", "subscribers_arpu": "subscribers", "balance_yield": "balance"}
TERMINAL_GROWTH = 0.03
CASES = ("base", "upside", "downside")
MARGIN_NODES = {"gross_margin": "gross_margin", "op_margin": "ebit_margin"}
UNITS = {
    "pct": "%",
    "usd_m": "$M",
    "count": "#",
    "usd_m_per_unit": "$M / unit",
    "x": "x",
}


# ------------------------------------------------------------------ formulas (safe arithmetic only)
class FormulaError(ValueError):
    pass


_ALLOWED = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.USub,
    ast.UAdd,
    ast.Constant,
    ast.Name,
    ast.Load,
    ast.Call,
)
FUNCS = {"prev", "avg", "min", "max"}
NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


# a driver may be named like a word Python reserves ("yield" in "avg(balance) * yield"): it is read as a
# name, never as the keyword
_RESERVED = re.compile(r"\b(" + "|".join(k for k in keyword.kwlist if k.islower()) + r")\b")
_AS_NAME = "__name"


def parse(formula: str) -> ast.Expression:
    try:
        tree = ast.parse(_RESERVED.sub(lambda m: m.group(1) + _AS_NAME, formula.strip()), mode="eval")
    except SyntaxError as exc:
        raise FormulaError(f"not a formula: {formula!r}") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id.endswith(_AS_NAME):
            node.id = node.id[: -len(_AS_NAME)]
        if not isinstance(node, _ALLOWED):
            raise FormulaError(f"only + - * / ( ) numbers, driver names and {sorted(FUNCS)} are allowed")
        if isinstance(node, ast.Call):
            if not (isinstance(node.func, ast.Name) and node.func.id in FUNCS) or node.keywords:
                raise FormulaError(f"unknown function in {formula!r}")
            if node.func.id in ("prev", "avg") and not (
                len(node.args) == 1 and isinstance(node.args[0], ast.Name)
            ):
                raise FormulaError(f"{node.func.id}() takes one driver name")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise FormulaError("only numbers are allowed as constants")
    return tree


def names(formula: str) -> set[str]:
    """Driver names a formula reads (excluding function names)."""
    tree = parse(formula)
    funcs = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and id(n) not in funcs}


def uses_prev(formula: str) -> bool:
    tree = parse(formula)
    return any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("prev", "avg")
        for n in ast.walk(tree)
    )


def evaluate(formula: str, env: dict[str, float | None], prev: dict[str, float | None]) -> float | None:
    """Value of ``formula`` given this year's values (``env``) and last year's (``prev``); None when an
    input is missing or the result is not a finite number."""

    def ev(n: ast.AST) -> float | None:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return float(n.value)  # type: ignore[arg-type]  # parse() admits numbers only
        if isinstance(n, ast.Name):
            v = env.get(n.id)
            return None if v is None else float(v)
        if isinstance(n, ast.UnaryOp):
            v = ev(n.operand)
            return None if v is None else (-v if isinstance(n.op, ast.USub) else v)
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            if a is None or b is None:
                return None
            if isinstance(n.op, ast.Add):
                return a + b
            if isinstance(n.op, ast.Sub):
                return a - b
            if isinstance(n.op, ast.Mult):
                return a * b
            return a / b if b else None
        if isinstance(n, ast.Call):
            fn = n.func.id  # type: ignore[attr-defined]
            if fn == "prev":
                v = prev.get(n.args[0].id)  # type: ignore[attr-defined]
                return None if v is None else float(v)
            if fn == "avg":
                key = n.args[0].id  # type: ignore[attr-defined]
                a, b = prev.get(key), env.get(key)
                return None if a is None or b is None else (float(a) + float(b)) / 2
            vals = [ev(a) for a in n.args]
            if not vals or any(v is None for v in vals):
                return None
            return min(vals) if fn == "min" else max(vals)  # type: ignore[type-var]
        raise FormulaError("unsupported")

    try:
        out = ev(parse(formula))
    except FormulaError:
        return None
    return out if out is not None and math.isfinite(out) else None


# ------------------------------------------------------------------ pattern library
@dataclass(frozen=True)
class NodeSpec:
    key: str
    label: str
    unit: str
    role: str = "input"  # input | derived
    formula: str = ""  # derived nodes
    # input defaults: fade (level grows at its last growth, fading) | hold | growth | mean (the average of
    # the reported years, for a rate that swings: a market return) | zero (none assumed until the analyst
    # enters one: acquisitions, pipeline sales) | enter (no default: the analyst's input)
    default: str = "hold"
    series: str = ""  # which tree series feeds this node's history: revenue | volume | flow | comp | ...
    lever: bool = False  # the node the upside / downside cases move


@dataclass(frozen=True)
class Pattern:
    pattern_id: str
    label: str
    formula: str  # revenue formula
    nodes: tuple[NodeSpec, ...]
    needs: tuple[str, ...] = ()  # series kinds that must have a base-year value for this pattern to apply
    explain: str = ""
    examples: str = ""


def _ns(*a: Any, **k: Any) -> NodeSpec:
    return NodeSpec(*a, **k)


PATTERNS: dict[str, Pattern] = {
    p.pattern_id: p
    for p in (
        Pattern(
            "growth",
            "Growth %",
            "prev(revenue) * (1 + growth)",
            (_ns("growth", "Revenue growth", "pct", default="growth", series="revenue", lever=True),),
            explain="Revenue grows at a rate per year. The fallback when no operating driver is reported.",
        ),
        Pattern(
            "market_share",
            "Market size x share",
            "market * share",
            (
                _ns("market", "Market size", "usd_m", default="fade", series="market", lever=True),
                _ns("share", "Market share", "pct", series="share"),
            ),
            needs=("market",),
            explain="Revenue = the market the segment sells into x the company's share of it.",
            examples="TAM-led segments: accelerators, power supplies, a drug class",
        ),
        Pattern(
            "units_price",
            "Units x price",
            "units * price",
            (
                _ns("units", "Units", "count", default="fade", series="units", lever=True),
                _ns("price", "Revenue per unit (implied price)", "usd_m_per_unit", series="price"),
            ),
            needs=("units",),
            explain="Revenue = units sold (shipped, delivered, produced) x average price per unit.",
            examples="vehicles, chips, barrels, tons, devices",
        ),
        Pattern(
            "subscribers_arpu",
            "Subscribers x ARPU",
            "avg(subscribers) * arpu",
            (
                _ns(
                    "subscribers",
                    "Subscribers / users (year end)",
                    "count",
                    default="fade",
                    series="subscribers",
                    lever=True,
                ),
                _ns("arpu", "Revenue per average subscriber (ARPU)", "usd_m_per_unit", series="arpu"),
            ),
            needs=("subscribers",),
            explain="Revenue = average subscribers (or members, users, accounts) x revenue per subscriber.",
            examples="paid members, streaming subscribers, MAUs, seats",
        ),
        Pattern(
            "arr",
            "ARR roll-forward",
            "avg(arr) * realization",
            (
                _ns("net_new_arr", "Net new ARR", "usd_m", default="hold", series="net_new_arr", lever=True),
                _ns(
                    "arr",
                    "Ending ARR",
                    "usd_m",
                    role="derived",
                    formula="prev(arr) + net_new_arr",
                    series="arr",
                ),
                _ns("realization", "Revenue / average ARR", "pct", series="realization"),
            ),
            needs=("arr",),
            explain="Ending ARR = opening ARR + net new ARR; revenue = average ARR x realization.",
            examples="subscription software (ARR, net new ARR)",
        ),
        Pattern(
            "order_book",
            "Order book (orders and backlog)",
            "(prev(backlog) + orders) * conversion",
            (
                _ns("orders", "Orders", "usd_m", default="fade", series="orders", lever=True),
                _ns("conversion", "Revenue / (opening backlog + orders)", "pct", series="conversion"),
                _ns(
                    "backlog",
                    "Ending backlog",
                    "usd_m",
                    role="derived",
                    formula="(prev(backlog) + orders) * (1 - conversion)",
                    series="backlog",
                ),
            ),
            needs=("backlog",),
            explain="Revenue = (opening backlog + the year's orders) x the share delivered in the year; "
            "ending backlog = opening backlog + orders - revenue. Orders are the year's revenue plus the "
            "change in backlog where the company does not report them.",
            examples="capital goods: machinery, electrical equipment, aerospace (backlog, book-to-bill)",
        ),
        Pattern(
            "stores",
            "Stores x sales per store (comps)",
            "avg(stores) * sales_per_store",
            (
                _ns(
                    "stores",
                    "Stores / locations (year end)",
                    "count",
                    default="fade",
                    series="stores",
                    lever=True,
                ),
                _ns("comp", "Comparable sales growth", "pct", default="growth", series="comp"),
                _ns(
                    "sales_per_store",
                    "Sales per average store",
                    "usd_m_per_unit",
                    role="derived",
                    formula="prev(sales_per_store) * (1 + comp)",
                    series="sales_per_store",
                ),
            ),
            needs=("stores",),
            explain="Revenue = average store count x sales per store, which grows with comparable sales.",
            examples="retailers, restaurants, warehouse clubs, branches",
        ),
        Pattern(
            "balance_yield",
            "Average balance x yield",
            "avg(balance) * yield",
            (
                _ns("balance", "Balance (year end)", "usd_m", default="fade", series="balance", lever=True),
                _ns("yield", "Yield / margin on average balance", "pct", series="yield"),
            ),
            needs=("balance",),
            explain="Revenue = average balance (loans, deposits, AUM, receivables) x yield, net interest "
            "margin or fee rate.",
            examples="net interest income, asset-management fees, card receivables",
        ),
        Pattern(
            "base_rate",
            "Volume x take rate",
            "volume * take_rate",
            (
                _ns(
                    "volume",
                    "Volume (GMV, payment volume, bookings)",
                    "usd_m",
                    default="fade",
                    series="gmv",
                    lever=True,
                ),
                _ns("take_rate", "Take rate", "pct", series="take_rate"),
            ),
            needs=("gmv",),
            explain="Revenue = the value flowing through the platform x the share the company keeps.",
            examples="marketplaces, payments, travel bookings, insurance premiums",
        ),
        Pattern(
            "premiums_float",
            "Premiums + investment income (combined ratio)",
            "premiums + avg(invested_assets) * investment_yield + other_revenue",
            (
                _ns("premium_growth", "Premium growth", "pct", default="growth", lever=True),
                _ns(
                    "premiums",
                    "Net premiums earned",
                    "usd_m",
                    role="derived",
                    formula="prev(premiums) * (1 + premium_growth)",
                    series="premiums",
                ),
                _ns("invested_assets", "Invested assets (year end)", "usd_m", default="fade"),
                _ns("investment_yield", "Investment income / average invested assets", "pct"),
                _ns("other_revenue", "Other revenue (fees, gains)", "usd_m"),
                _ns("combined_ratio", "Combined ratio", "pct", series="combined_ratio"),
                _ns(
                    "op_margin",
                    "Underwriting result + investment income, % of revenue",
                    "pct",
                    role="derived",
                    formula="((1 - combined_ratio) * premiums + avg(invested_assets) * investment_yield) / "
                    "(premiums + avg(invested_assets) * investment_yield + other_revenue)",
                ),
            ),
            needs=("premiums", "invested_assets", "investment_income"),
            explain="Revenue = premiums earned + the yield on the invested float + other revenue. With a "
            "combined ratio (claims and expenses as a share of premiums) the build also gives the margin: "
            "the underwriting result plus investment income.",
            examples="property and casualty insurers, reinsurers",
        ),
        Pattern(
            "aum_flows",
            "Balance roll-forward: flows + market, x fee rate",
            "avg(balance) * fee_rate",
            (
                _ns("net_flow_rate", "Net flows, % of opening balance", "pct", lever=True),
                _ns("market_return", "Market movement, % of opening balance", "pct", default="mean"),
                _ns(
                    "balance",
                    "Balance (year end)",
                    "usd_m",
                    role="derived",
                    formula="prev(balance) * (1 + net_flow_rate + market_return)",
                    series="balance",
                ),
                _ns("fee_rate", "Revenue / average balance (fee rate)", "pct"),
            ),
            needs=("balance", "net_flows"),
            explain="The balance (assets under management) rolls forward with client net flows and market "
            "movement; revenue = the average balance x the fee rate.",
            examples="asset managers, wealth managers",
        ),
        Pattern(
            "rate_base",
            "Rate base roll-forward x revenue per $ of rate base",
            "avg(rate_base) * revenue_yield",
            (
                _ns("rate_base_additions", "Net additions to rate base", "usd_m", lever=True),
                _ns(
                    "rate_base",
                    "Rate base (year end)",
                    "usd_m",
                    role="derived",
                    formula="prev(rate_base) + rate_base_additions",
                    series="rate_base",
                ),
                _ns("revenue_yield", "Revenue / average rate base", "pct"),
            ),
            needs=("rate_base",),
            explain="Rate base grows with capital spending less depreciation; regulated revenue follows the "
            "rate base. Earnings are then checked against rate base x equity share x allowed return.",
            examples="regulated electric, gas and water utilities",
        ),
        Pattern(
            "production_decline",
            "Production (decline + new volumes) x realised price",
            "units * price",
            (
                _ns("decline", "Base decline of existing production", "pct", default="enter"),
                _ns("additions", "Volumes added by new wells or projects", "count", default="enter"),
                _ns(
                    "units",
                    "Production",
                    "count",
                    role="derived",
                    formula="prev(units) * (1 - decline) + additions",
                    series="units",
                ),
                _ns("price", "Revenue per unit (realised price)", "usd_m_per_unit", series="price"),
            ),
            needs=("units",),
            explain="Production = last year's, less the natural decline of existing wells, plus volumes from "
            "new wells; revenue = production x realised price. The decline rate and the new volumes are "
            "yours to enter: filings do not report them as figures.",
            examples="oil and gas producers, miners",
        ),
        Pattern(
            "property_noi",
            "Same-property growth + net investment x yield",
            "prev(revenue) * (1 + same_store_growth) + net_investment * initial_yield",
            (
                _ns("same_store_growth", "Same-property growth", "pct", default="growth", lever=True),
                _ns(
                    "net_investment",
                    "Acquisitions and development, net of disposals",
                    "usd_m",
                    default="zero",
                ),
                _ns("initial_yield", "Initial yield on net investment", "pct", default="zero"),
            ),
            needs=("same_store",),
            explain="Revenue from the properties already owned grows at the same-property rate; acquisitions "
            "and development, net of disposals, add their initial yield.",
            examples="REITs and other property owners",
        ),
        Pattern(
            "marketed_pipeline",
            "Marketed products + pipeline x probability",
            "marketed + pipeline_sales * success_probability",
            (
                _ns("marketed_growth", "Growth of marketed products", "pct", default="growth", lever=True),
                _ns(
                    "marketed",
                    "Marketed products",
                    "usd_m",
                    role="derived",
                    formula="prev(marketed) * (1 + marketed_growth)",
                ),
                _ns("pipeline_sales", "Pipeline sales if approved (unrisked)", "usd_m", default="zero"),
                _ns("success_probability", "Probability of approval", "pct", default="zero"),
            ),
            explain="Revenue = marketed products, whose growth you set year by year (a patent expiry is a "
            "fall in that year), plus unrisked pipeline sales x the probability of approval.",
            examples="pharmaceuticals and biotech with products in trials",
        ),
        Pattern(
            "components",
            "Sum of revenue lines",
            "",  # built from the lines: c1 + c2 + ...
            (),
            needs=("components",),
            explain="Revenue = the sum of the segment's own revenue lines (e.g. net interest income + fees), "
            "each with its own growth.",
            examples="banks (net interest income + non-interest income), product + service revenue",
        ),
        Pattern(
            "custom",
            "Custom formula",
            "",
            (),
            explain="Your own formula over named drivers: e.g. installed_base * attach_rate * price.",
        ),
    )
}


# ------------------------------------------------------------------ KPI lexicon (generic, label based)
# kind -> (regex on the KPI's label, money?)  first match wins; order matters
KPI_KINDS: tuple[tuple[str, str, bool], ...] = (
    ("combined_ratio", r"\bcombined ratio\b", False),
    (
        "same_store",
        r"same[- ](?:store|property|centre|center|park) (?:cash )?(?:noi|net operating income)",
        False,
    ),
    ("investment_income", r"\bnet investment income\b", True),
    ("premiums", r"premiums?(?:,)? (?:earned|revenue)|\bearned premiums?\b|premiums earned", True),
    (
        "invested_assets",
        r"total investments\b|^investments$|\binvested assets\b|investments and cash|"
        r"cash and invest(?:ments|ed assets)",
        True,
    ),
    ("net_flows", r"\bnet (?:client |long[- ]term |new )?(?:in)?flows\b|net new (?:client )?assets", True),
    ("rate_base", r"\brate base\b(?! growth)", True),
    ("net_new_arr", r"net new (?:total |digital media |)?arr|\bnnarr\b|incremental arr", True),
    ("arr", r"\barr\b|annual(?:ized)? recurring revenue", True),
    (
        "comp",
        r"comparable (?:sales|store|club|warehouse)|same[- ]store|\bcomps?\b|like[- ]for[- ]like",
        False,
    ),
    ("stores", r"\b(?:stores?|warehouses?|clubs?|locations|restaurants|branches|outlets|doors)\b", False),
    (
        "subscribers",
        r"subscribers|paid (?:members|memberships)|members\b|memberships|cardholders|\bseats\b|"
        r"\b(?:mau|dau|maus|daus)\b|monthly active|daily active|active (?:users|accounts|customers)|"
        r"\busers\b|households",
        False,
    ),
    (
        "gmv",
        r"\bgmv\b|gross merchandise|\btpv\b|payment volume|gross bookings|room nights booked|"
        r"premiums written",
        True,
    ),
    (
        "balance",
        r"\b(?:average |avg\.? )?(?:loans|deposits|aum|earning assets|"
        r"assets under (?:management|supervision)|client assets|card (?:loans|balances))\b",
        True,
    ),
    # orders not yet delivered: the level an order-book build rolls forward (GUIDE_ONLY below)
    (
        "backlog",
        r"\bbacklog\b|remaining performance obligations?|\brpo\b|unfilled orders|\border book\b",
        True,
    ),
    (
        "units",
        r"\bunits?\b|shipments|deliveries|vehicles|\btons?\b|tonnes|barrels|\bboe\b|ounces|\bmwh?\b|\bgwh?\b|"
        r"passengers|revenue passenger|\brpms?\b|\basms?\b|volumes?\b|orders\b|\bproduction\b",
        False,
    ),
    ("market", r"market size|\btam\b|addressable market|industry (?:sales|shipments|volume|revenue)", True),
)
PATTERN_FOR_KIND = {
    "arr": "arr",
    "net_new_arr": "arr",
    "subscribers": "subscribers_arpu",
    "stores": "stores",
    "comp": "stores",
    "units": "units_price",
    "balance": "balance_yield",
    "gmv": "base_rate",
    "market": "market_share",
    "premiums": "premiums_float",
    "net_flows": "aum_flows",
    "rate_base": "rate_base",
    "same_store": "property_noi",
    "backlog": "order_book",
}
# kinds that are a rate, not a level or a flow: the one place a ratio line feeds a build
RATE_KINDS = frozenset({"combined_ratio", "same_store"})
# kinds whose name holds a word that usually marks a ratio ("rate base" is a balance, not a rate)
NAMED_LIKE_A_RATE = frozenset({"rate_base"})
# kinds read from the company's own balance sheet when no KPI line carries them
STATEMENT_KINDS = frozenset({"invested_assets"})
# builds of the whole company's revenue: never proposed for one segment
WHOLE_COMPANY = frozenset({"premiums_float"})
# builds whose drivers are the analyst's to enter: offered as an alternative, never chosen by default
ENTER_ONLY = frozenset({"production_decline", "marketed_pipeline"})
# builds used only where the industry's model guide names them (industry_model_guides.json): every company
# with contracts reports a remaining performance obligation, and only where orders lead revenue (capital
# goods) is it how revenue is built. Elsewhere the measure stays a KPI for reference.
GUIDE_ONLY = frozenset({"order_book"})
# builds the data supports but that are offered as an alternative, never chosen by default: in the
# back-test (docs/backtest-industrials.md) the order book, with orders implied from the tagged backlog,
# did not beat growth at the through-cycle rate
ALTERNATIVE_ONLY = frozenset({"order_book"})
# money kinds ($ millions); every other kind is a count
MONEY_KINDS = frozenset(k for k, _rx, money in KPI_KINDS if money)
# preference when one segment has several kinds of KPI
KIND_RANK = (
    "premiums",
    "net_flows",
    "rate_base",
    "same_store",
    "arr",
    "subscribers",
    "stores",
    "units",
    "gmv",
    "balance",
    "market",
)
# company-wide KPIs (no segment named) go to the segment these words describe
KIND_AFFINITY = {
    "arr": r"subscri|recurring|digital|cloud|software|saas",
    "subscribers": r"subscri|member|recurring|services?\b",
    "stores": r"net sales|merchandise|retail|stores?|restaurant",
    "comp": r"net sales|merchandise|retail|stores?|restaurant",
    "balance": r"interest|lending|banking|wealth|asset management",
    "gmv": r"marketplace|transaction|payments?|commission",
}


def classify_kpi(label: str) -> str:
    t = (label or "").lower()
    for kind, rx, _money in KPI_KINDS:
        if re.search(rx, t):
            return kind
    return ""


def classify_text(text: str) -> str:
    """Pattern a Stage 2 driver / pack item names in words ("Units shipped x ASP" -> units_price).

    Generic measure words only (no sector lists); checked in order, so a volume x price wording such as
    "capacity x load factor x yield" is read as units x price before the bare word "yield" could suggest a
    balance. "Yield" means balance x yield only as a yield on / of something (a portfolio, the float)."""
    t = (text or "").lower()
    if re.search(r"market share|share of (?:the )?market|\btam\b|market size", t):
        return "market_share"
    if re.search(r"\barr\b|recurring revenue|net new", t):
        return "arr"
    if re.search(r"\barpu\b|subscri|members|users|seats|accounts|polic(?:y|ies)\b.*premium", t):
        return "subscribers_arpu"
    if re.search(r"\bstores?\b|comparable|same[- ]store|warehouses|restaurants|locations|unit volume", t):
        return "stores"
    if re.search(r"take rate|\bgmv\b|payment volume|bookings|royalt", t):
        return "base_rate"
    if re.search(
        r"capacity|seat miles|load factor|attendance|per capita|leased area|occupancy|square f(?:ee|oo)t|"
        r"\btransactions?\b.*\bfee per|\bfee per transaction",
        t,
    ):
        return "units_price"
    if re.search(
        r"net interest|\bnim\b|\bloans\b|deposits|\baum\b|assets under|fee rate|balances|rate base|"
        r"allowed return|\byield (?:on|of)\b|investment income",
        t,
    ):
        return "balance_yield"
    if re.search(
        r"\basp\b|selling price|\bunits\b|shipments|volume|deliveries|price per|revenue per unit", t
    ):
        return "units_price"
    return ""


# ------------------------------------------------------------------ small helpers
def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def fy(period: str) -> str:
    """'FY2027E' / 'FY2026A' / 'FY2026' -> 'FY2026'."""
    m = re.match(r"^FY(\d{4})", str(period))
    return f"FY{m.group(1)}" if m else str(period)


def _sorted_years(values: dict[str, Any]) -> list[str]:
    return sorted((k for k in values if _f(values[k]) is not None), key=lambda k: fy(k))


def last_growth(values: dict[str, Any], upto: str | None = None) -> float | None:
    ys = [y for y in _sorted_years(values) if upto is None or fy(y) <= fy(upto)]
    if len(ys) < 2:
        return None
    a, b = _f(values[ys[-2]]), _f(values[ys[-1]])
    return b / a - 1 if a and b is not None and a > 0 else None


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def fade(g0: float, n: int, target: float = TERMINAL_GROWTH) -> list[float]:
    return [round(g0 + (target - g0) * (i + 1) / n, 4) for i in range(n)]


def through_cycle(growths: list[float], rule: dict[str, Any] | None) -> tuple[float, str] | None:
    """(growth a year, how it was set) under an industry's ``growth_default`` rule of kind "through_cycle"
    (industry library: demand follows a cycle, so last year's growth is where the cycle stands and not a
    trend): the median of the reported years' growth, kept inside the rule's floor and cap; the long-run
    rate when fewer than ``min_years`` are reported. None when the rule is absent or of another kind."""
    if (rule or {}).get("kind") != "through_cycle":
        return None
    assert rule is not None
    lo, hi, need = float(rule.get("floor", 0.0)), float(rule.get("cap", 0.06)), int(rule.get("min_years", 3))
    if len(growths) < need:
        g = _clip(TERMINAL_GROWTH, lo, hi)
        return g, f"{g:.0%} a year (fewer than {need} reported years of growth for a through-cycle rate)"
    med = statistics.median(growths)
    g = _clip(med, lo, hi)
    return g, (
        f"Through-cycle growth {g:.1%} (median of {len(growths)} reported years {med:.1%}, kept inside "
        f"{lo:.0%} to {hi:.0%})"
    )


def cycle_path(g_last: float, through: float, n: int, rule: dict[str, Any] | None) -> list[float]:
    """Growth per forecast year under a through-cycle rule: the through-cycle rate fading to the long-run
    rate, plus what is left of last year's distance from it (``rule["carry"]`` of it each year: 0.5 keeps
    a half in year 1 and a quarter in year 2; no carry = none)."""
    carry = float((rule or {}).get("carry") or 0.0)
    return [round(g + (g_last - through) * carry ** (i + 1), 4) for i, g in enumerate(fade(through, n))]


def cycle_note(rule: dict[str, Any] | None, g_last: float) -> str:
    carry = float((rule or {}).get("carry") or 0.0)
    return (
        f"last year's {g_last:.1%} is where the cycle stands: {carry:.0%} of its distance from that rate "
        "is kept each year"
        if carry
        else f"last year's {g_last:.1%} is where the cycle stands, not a trend"
    )


MEAN_MIN_YEARS = 3  # a "mean" default needs this many reported years
# held ratios that swing with the cycle like a margin (one light catastrophe year is not the run rate):
# the default is the 3-year average, as for margins
AVERAGED = frozenset({"combined_ratio"})
CASE_MARGIN_SHIFT = {"base": 0.0, "upside": 0.02, "downside": -0.03}
CASE_SIGN = {"base": 0.0, "upside": 1.0, "downside": -1.0}
# scenario spread on a growth driver (see spread_of): the company's own volatility or the brokers' range
SPREAD_YEARS = 5  # growth observations used for the standard deviation (the latest ones)
SPREAD_MIN_OBS = 3  # fewer observations say nothing about volatility
SPREAD_CAP = 0.15  # a hyper-growth history (+126% then +2%) would otherwise put the downside far below zero
# used only when neither the driver, the build's revenue nor the brokers give a basis; always labelled
NO_BASIS_SPREAD = 0.05


def sd_growth(values: dict[str, float], rates: bool = False) -> tuple[float, list[str]] | None:
    """(standard deviation, years) of the latest ``SPREAD_YEARS`` year-on-year growth rates of a level
    series (or of the values themselves when ``rates``: a growth or comps series); None with fewer than
    ``SPREAD_MIN_OBS`` observations."""
    g = {k: float(v) for k, v in values.items() if _f(v) is not None} if rates else _yoy(values)
    ys = sorted(g, key=fy)[-SPREAD_YEARS:]
    if len(ys) < SPREAD_MIN_OBS:
        return None
    xs = [g[y] for y in ys]
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1)), ys


def spread_of(
    candidates: list[tuple[str, dict[str, float], bool]], street: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The upside / downside spread of a growth driver: ``{value, method, basis}``.

    ``candidates``: (what, history, is_rates) tried in order (the driver's own series, then the build's
    revenue); the first with enough years gives the standard deviation of its growth. ``street``
    (``{metric, label, half_range, period, brokers}``: half the range of the brokers' growth estimates for a
    forecast year) widens it when the brokers disagree more than the history moved. Never a fixed number
    unless neither exists, and then the note says so."""
    hist: tuple[float, str] | None = None
    for what, values, is_rates in candidates:
        sd = sd_growth(values, is_rates)
        if sd is not None:
            hist = (sd[0], f"the standard deviation of {what} {fy(sd[1][0])}-{fy(sd[1][-1])} ({sd[0]:.1%})")
            break
    br = None
    if street and _f(street.get("half_range")) is not None and float(street["half_range"]) > 0:
        br = (
            float(street["half_range"]),
            f"half the range of {len(street.get('brokers') or [])} brokers' "
            f"{street.get('label') or 'growth'} for {street.get('period')} "
            f"({float(street['half_range']):.1%})",
        )
    picks = [x for x in (hist, br) if x is not None]
    if not picks:
        return {
            "value": NO_BASIS_SPREAD,
            "method": f"{NO_BASIS_SPREAD:.0%} default: fewer than {SPREAD_MIN_OBS} years of growth and no "
            "brokers' range to size it; set the cases yourself",
            "basis": "default",
        }
    v, why = max(picks, key=lambda x: x[0])
    other = [w for x, w in picks if w != why]
    method = why + (f"; wider than {other[0]}" if other else "")
    if v > SPREAD_CAP:
        method += f", capped at {SPREAD_CAP:.0%}"
        v = SPREAD_CAP
    return {"value": round(v, 6), "method": method, "basis": "street" if br and why == br[1] else "history"}


def case_shift(case: str, i: int, n: int, spread: float, step: bool = False) -> float:
    """Growth offset of a case in forecast year ``i`` (0-based) of ``n``: +/- the spread in the first year,
    fading to half of it by the last (uncertainty narrows as growth converges).

    ``step`` (revenue set by a price, ``schedules.base.current_year_rule``): the offset applies in the first
    two years only. A price or fare cycle moves the level, up or down; repeated every year it would say
    the price keeps rising, or falling, for five years. (The first year is usually set from reported
    quarters, so the second carries the case.)"""
    if step:
        return CASE_SIGN.get(case, 0.0) * spread if i <= 1 else 0.0
    fade_k = 1.0 - 0.5 * i / (n - 1) if n > 1 else 1.0
    return CASE_SIGN.get(case, 0.0) * spread * fade_k


def flow_path(base: list[float], level0: float | None, case: str, spread: float) -> list[float]:
    """A flow lever (net new ARR) per year for a case: the base flow plus the opening level x the case
    offset, so the case moves the level's growth by the spread. (Scaling the flow itself by a few per cent,
    10% of 1,600 against 28,000 of ARR, barely moves revenue: the dress rehearsal's collapsed spread.)
    Without a level the flow itself is moved by twice the offset."""
    n = len(base)
    out: list[float] = []
    level = level0
    for i, v in enumerate(base):
        d = case_shift(case, i, n, spread)
        f = v + level * d if level is not None else v * (1 + 2 * d)
        out.append(round(f, 4))
        if level is not None:
            level += f
    return out


def steps_only(base: dict[str, Any] | None) -> bool:
    """The industry library says this company's revenue moves in steps with a price, not in trends."""
    return ((base or {}).get("current_year_rule") or {}).get("later_years") == "default_path"


def spread_note(spread: dict[str, Any], periods: list[str], step: bool = False) -> str:
    s = float(spread["value"])
    if step:
        return (
            f"Upside / downside +/-{s:.1%} in the first two years, then the base case's growth (a change in "
            f"the level, not the trend): {spread['method']}"
        )
    tail = f", fading to {s / 2:.1%} by {periods[-1]}" if len(periods) > 1 else ""
    return f"Upside / downside +/-{s:.1%}{tail}: {spread['method']}"


# ------------------------------------------------------------------ building a tree from its series
@dataclass
class Series:
    """One history series a tree can draw on (FY label -> value)."""

    name: str  # revenue | units | subscribers | arr | net_new_arr | stores | comp | balance | gmv | market |
    #           gross_margin | op_margin | component:<n>
    label: str
    unit: str
    values: dict[str, float] = field(default_factory=dict)
    source: str = ""
    street_metric: str = ""
    quarters: dict[str, float] = field(default_factory=dict)  # "Q3 FY2026" -> value, as reported
    # accepted guidance for the level at a fiscal year end: "FY2026" -> {value, source}
    guided: dict[str, dict[str, Any]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        extra: dict[str, Any] = {"guided": copy.deepcopy(self.guided)} if self.guided else {}
        return {
            **extra,
            "label": self.label,
            "unit": self.unit,
            "values": dict(self.values),
            "source": self.source,
            "street_metric": self.street_metric,
            "quarters": dict(self.quarters),
        }


def _ser(tree: dict[str, Any], name: str) -> dict[str, float]:
    s = (tree.get("series") or {}).get(name) or {}
    return {k: float(v) for k, v in (s.get("values") or {}).items() if _f(v) is not None}


def _avg_series(values: dict[str, float]) -> dict[str, float]:
    """Average of opening and closing values per year (needs the prior year)."""
    ys = _sorted_years(values)
    return {b: (values[a] + values[b]) / 2 for a, b in zip(ys, ys[1:], strict=False)}


def _ratio(num: dict[str, float], den: dict[str, float], k: float = 1.0) -> dict[str, float]:
    return {y: num[y] / den[y] * k for y in num if y in den and den[y]}


def _yoy(values: dict[str, float]) -> dict[str, float]:
    ys = _sorted_years(values)
    return {b: values[b] / values[a] - 1 for a, b in zip(ys, ys[1:], strict=False) if values[a] > 0}


def order_book_history(rev: dict[str, float], backlog: dict[str, float]) -> dict[str, dict[str, float]]:
    """Orders, conversion and book-to-bill implied by revenue and year-end backlog: orders = revenue +
    change in backlog; conversion = revenue / (opening backlog + orders). A year needs the backlog at both
    of its ends, so the first backlog year gives none."""
    ys = _sorted_years(backlog)
    orders = {
        b: rev[b] + backlog[b] - backlog[a]
        for a, b in zip(ys, ys[1:], strict=False)
        if b in rev and int(fy(b)[2:]) == int(fy(a)[2:]) + 1
    }
    return {
        "backlog": backlog,
        "orders": orders,
        "conversion": {y: rev[y] / (rev[y] + backlog[y]) for y in orders if rev[y] + backlog[y] > 0},
        "book_to_bill": {y: orders[y] / rev[y] for y in orders if rev[y]},
    }


def order_book_gap(tree: dict[str, Any], rule: dict[str, Any] | None) -> str:
    """Why the order-book build cannot start for this tree ("" when it can): it needs backlog at the base
    year end and the year before (for the year's orders), and backlog large enough against revenue to say
    something about next year (``rule["min_cover"]``, industry library)."""
    base_fy = fy(tree.get("base_label") or "")
    rev, b = _ser(tree, "revenue"), _ser(tree, "backlog")
    label = ((tree.get("series") or {}).get("backlog") or {}).get("label") or "Backlog"
    b0, r0 = _f(b.get(base_fy)), _f(rev.get(base_fy))
    if b0 is None or not r0:
        return f"{label} has no {base_fy} figure"
    h = order_book_history(rev, b)
    if base_fy not in h["orders"] or base_fy not in h["conversion"]:
        return (
            f"{label} is reported at {base_fy} but not a year earlier, so the year's orders (revenue plus "
            "the change in backlog) cannot be read"
        )
    need = float((rule or {}).get("min_cover", 0.0))
    if b0 / r0 < need:
        return (
            f"{label} at {base_fy} is {b0 / r0:.0%} of the year's revenue, under the {need:.0%} at which "
            "it says something about next year (short-cycle orders, or contracts of a year or less left "
            "out of the figure)"
        )
    return ""


def implied_history(pattern: str, tree: dict[str, Any]) -> dict[str, dict[str, float]]:
    """Each node's history from the tree's series; ratio nodes are implied (price = revenue / units)."""
    rev = _ser(tree, "revenue")
    out: dict[str, dict[str, float]] = {"revenue": rev}
    if pattern == "growth":
        out["growth"] = _yoy(rev)
    elif pattern == "market_share":
        mkt = _ser(tree, "market")
        out |= {"market": mkt, "share": _ratio(rev, mkt)}
    elif pattern == "units_price":
        u = _ser(tree, "units")
        out |= {"units": u, "price": _ratio(rev, u)}
    elif pattern == "subscribers_arpu":
        s = _ser(tree, "subscribers")
        avg = _avg_series(s)
        out |= {"subscribers": s, "arpu": _ratio(rev, avg or s)}
    elif pattern == "arr":
        arr = _ser(tree, "arr")
        nn = _ser(tree, "net_new_arr")
        derived_nn = {
            b: arr[b] - arr[a] for a, b in zip(_sorted_years(arr), _sorted_years(arr)[1:], strict=False)
        }
        out |= {"arr": arr, "net_new_arr": {**derived_nn, **nn}, "realization": _ratio(rev, _avg_series(arr))}
    elif pattern == "order_book":
        out |= order_book_history(rev, _ser(tree, "backlog"))
    elif pattern == "stores":
        st = _ser(tree, "stores")
        avg = _avg_series(st)
        sps = _ratio(rev, avg or st)
        comp = _ser(tree, "comp") or _yoy(sps)
        out |= {"stores": st, "sales_per_store": sps, "comp": comp}
    elif pattern == "balance_yield":
        b = _ser(tree, "balance")
        out |= {"balance": b, "yield": _ratio(rev, _avg_series(b) or b)}
    elif pattern == "base_rate":
        v = _ser(tree, "gmv")
        out |= {"volume": v, "take_rate": _ratio(rev, v)}
    elif pattern == "components":
        for name in sorted(n for n in (tree.get("series") or {}) if n.startswith("component:")):
            key = _component_key(tree, name)
            vals = _ser(tree, name)
            out[key] = vals
            out[f"{key}_growth"] = _yoy(vals)
    elif pattern == "premiums_float":
        prem, inv, nii = (
            _ser(tree, "premiums"),
            _ser(tree, "invested_assets"),
            _ser(tree, "investment_income"),
        )
        cr = _ser(tree, "combined_ratio")
        other = {y: rev[y] - prem[y] - nii[y] for y in rev if y in prem and y in nii}
        out |= {
            "premiums": prem,
            "premium_growth": _yoy(prem),
            "invested_assets": inv,
            "investment_yield": _ratio(nii, _avg_series(inv)),
            "other_revenue": other,
            "combined_ratio": cr,
            # the margin the build explains: underwriting result + investment income, over revenue
            "op_margin": {
                y: ((1 - cr[y]) * prem[y] + nii[y]) / rev[y]
                for y in cr
                if y in prem and y in nii and rev.get(y)
            },
        }
    elif pattern == "aum_flows":
        bal, flows = _ser(tree, "balance"), _ser(tree, "net_flows")
        ys = _sorted_years(bal)
        opening = {b: bal[a] for a, b in zip(ys, ys[1:], strict=False) if bal[a] > 0}
        out |= {
            "balance": bal,
            "net_flow_rate": {y: flows[y] / opening[y] for y in opening if y in flows},
            # what is left of the change in the balance after flows: markets, currency, deals
            "market_return": {
                y: (bal[y] - opening[y] - flows[y]) / opening[y] for y in opening if y in flows
            },
            "fee_rate": _ratio(rev, _avg_series(bal)),
        }
    elif pattern == "rate_base":
        rb = _ser(tree, "rate_base")
        ys = _sorted_years(rb)
        out |= {
            "rate_base": rb,
            "rate_base_additions": {b: rb[b] - rb[a] for a, b in zip(ys, ys[1:], strict=False)},
            "revenue_yield": _ratio(rev, _avg_series(rb)),
        }
    elif pattern == "production_decline":
        u = _ser(tree, "units")
        out |= {"units": u, "price": _ratio(rev, u)}
    elif pattern == "property_noi":
        out |= {"same_store_growth": _ser(tree, "same_store")}
    elif pattern == "marketed_pipeline":
        out |= {"marketed": rev, "marketed_growth": _yoy(rev)}
    for m in MARGIN_NODES:
        if m in (tree.get("series") or {}):
            out[m] = _ser(tree, m)
    return out


def _component_key(tree: dict[str, Any], series_name: str) -> str:
    label = ((tree.get("series") or {}).get(series_name) or {}).get("label") or series_name
    return node_key(label)


def node_key(label: str) -> str:
    k = re.sub(r"[^a-z0-9]+", "_", (label or "").lower()).strip("_") or "driver"
    if not k[0].isalpha():
        k = f"d_{k}"
    return k[:40]


def tree_key(line_id: str, label: str = "") -> str:
    """A payload-safe key (no dots) for a segment's tree: label slug + a short hash of the line id."""
    import hashlib

    digest = hashlib.sha1(line_id.encode("utf-8")).hexdigest()[:6]
    return f"{node_key(label or line_id)[:30]}_{digest}"


def applicable(tree: dict[str, Any]) -> list[str]:
    """Patterns whose required series have a base-year value (growth and custom always apply)."""
    base_fy = fy(tree.get("base_label") or "")
    out = ["growth"]
    have = {
        name
        for name, s in (tree.get("series") or {}).items()
        if _f((s.get("values") or {}).get(base_fy)) is not None
    }
    if (
        any(n.startswith("component:") for n in have)
        and len([n for n in have if n.startswith("component:")]) >= 2
    ):
        have.add("components")
    for pid, p in PATTERNS.items():
        if pid in ("growth", "custom"):
            continue
        if p.needs and all(n in have for n in p.needs):
            out.append(pid)
        elif pid in ANCHORABLE and quarter_anchor(tree, pid) is not None:
            out.append(pid)
    # builds the industry's model guide offers that need no series (the drivers are the analyst's)
    out += [p for p in tree.get("offer") or [] if p in PATTERNS and p not in out]
    out.append("custom")
    return out


def quarter_changes(q: dict[str, float], upto_year: int | None = None) -> list[tuple[str, float]]:
    """Reported quarter-on-quarter changes of a level ("Q3 FY2026" -> change from Q2), oldest first,
    consecutive quarters only."""
    from erw.engine.quarters import qkey

    idx = sorted(
        (qkey(k)[0] * 4 + qkey(k)[1], k, v)
        for k, v in q.items()
        if qkey(k)[0] and (upto_year is None or qkey(k)[0] <= upto_year)
    )
    return [(k1, v1 - v0) for (i0, _k0, v0), (i1, k1, v1) in zip(idx, idx[1:], strict=False) if i1 == i0 + 1]


def run_rate_of(
    changes: list[tuple[str, float]], reported: set[str], other: str = "estimated"
) -> tuple[float | None, str]:
    """(yearly change, how) from the latest quarterly changes: the sum of the last four (a full year, so
    seasonality is in it), else their average x 4 (said: seasonality not known). ``reported``: the quarters
    that were reported; the rest are ``other`` ("guided" or "estimated")."""
    if not changes:
        return None, ""
    last4 = changes[-4:]
    n_rep = sum(1 for k, _ in last4 if k in reported)
    names = f"{last4[0][0]} to {last4[-1][0]}" if len(last4) > 1 else last4[0][0]
    rest = f", {len(last4) - n_rep} {other}" if n_rep < len(last4) else ""
    if len(last4) == 4:
        return sum(c for _, c in last4), (
            f"the last four quarters' changes ({names}, {n_rep} reported{rest}): a full year, so seasonality "
            "is in it"
        )
    return sum(c for _, c in last4) / len(last4) * 4, (
        f"the average change over {names} x 4 ({n_rep} reported{rest}); fewer than four quarters of "
        "changes, so seasonality is not known"
    )


def quarter_anchor(tree: dict[str, Any], pattern: str) -> dict[str, Any] | None:
    """How a level KPI reported only by quarter can start the build in the current year, or None.

    Needs the tree's current-year revenue (``tree["current"]``: year-to-date actual + guided / estimated
    remaining quarters, per case) and the KPI's latest quarter of that year. The year-end level is the
    accepted guidance for it when there is one (``series[...]["guided"][FY]``), else the latest quarter +
    remaining quarters x the change from the quarter before. Nothing else is assumed: with one quarter and
    no guidance the change is unknown -> None.

    ``run_rate`` (the yearly change used after the current year) comes from the reported quarter-on-quarter
    changes plus the guided ones: the sum of the last four (a full year, so seasonality is in it), else
    their average x 4, with the quarters named in ``run_rate_method``."""
    if pattern not in ANCHORABLE:
        return None
    cur = tree.get("current") or {}
    fy_cur = str(cur.get("fy") or "")
    rev = cur.get("revenue") or {}
    if not fy_cur or _f(rev.get("base")) is None:
        return None
    s = (tree.get("series") or {}).get(LEVEL_SERIES[pattern]) or {}
    q = {k: float(v) for k, v in (s.get("quarters") or {}).items() if _f(v) is not None}
    if not q:
        return None
    from erw.engine.quarters import qkey, qlabel

    year = int(fy_cur[2:6])
    mine = sorted((qkey(k)[1], v) for k, v in q.items() if qkey(k)[0] == year)
    if not mine:
        return None
    last_q, level = mine[-1]
    before = q.get(qlabel(last_q - 1, year)) if last_q > 1 else q.get(qlabel(4, year - 1))
    guide = ((s.get("guided") or {}).get(fy_cur) or {}) if last_q < 4 else {}
    guided = _f(guide.get("value"))
    if last_q < 4 and before is None and guided is None:
        return None
    step = level - before if before is not None else None
    changes = quarter_changes(q, year)
    left = 4 - last_q
    if guided is not None and left:
        per_q = (guided - level) / left
        end_level = guided
        changes += [(qlabel(last_q + j + 1, year), per_q) for j in range(left)]
        method = (
            f"{fy_cur} year end {guided:,.0f} from guidance ({guide.get('source') or 'accepted guidance'}); "
            f"{qlabel(last_q, year)} reported {level:,.0f}"
        )
    else:
        end_level = level + left * (step or 0.0)
        method = f"{qlabel(last_q, year)} {level:,.0f}" + (
            f" + {left} quarter(s) x {step:+,.0f} (the change from the quarter before)"
            if left and step is not None
            else ""
        )
        if left and step is not None:
            changes += [(qlabel(last_q + j + 1, year), step) for j in range(left)]
    run_rate, rr_method = run_rate_of(changes, set(q), "guided" if guided is not None else "estimated")
    return {
        "period": cur.get("period"),
        "fy": fy_cur,
        "quarter": qlabel(last_q, year),
        "level": round(level, 6),
        "step": None if step is None else round(step, 6),
        "end_level": round(end_level, 6),
        "guided": guided is not None,
        "run_rate": None if run_rate is None else round(run_rate, 6),
        "run_rate_method": rr_method,
        "method": method,
    }


def _default_path(
    spec: NodeSpec,
    hist: dict[str, float],
    base_fy: str,
    periods: list[str],
    case: str,
    growth_range: tuple[float, float] = (-0.2, 0.5),
    spread: float = 0.0,
    level0: float | None = None,
    acquired: float | None = None,
    step: bool = False,
    rule: dict[str, Any] | None = None,
) -> tuple[list[float] | None, str]:
    """(values per forecast year, how they were set) for one input node. ``spread``: the case offset on
    the lever's growth (spread_of); ``level0``: the level a flow lever adds to (opening ARR for net new ARR),
    so the case moves the level's growth by the spread. ``acquired``: how much of the base year's level (or
    of its change, for a flow) deals added, as the annual report states it: the default starts without it."""
    n = len(periods)
    v0 = _f(hist.get(base_fy))
    years = [y for y in _sorted_years(hist) if fy(y) <= base_fy]
    if spec.default == "enter":
        return None, "Not reported as a figure: enter your own"
    if spec.default == "zero":
        return [0.0] * n, "None assumed: enter your own"
    if spec.default == "mean":
        # a rate that swings from year to year (a market return): its average, never one year held
        if len(years) < MEAN_MIN_YEARS:
            return None, f"Fewer than {MEAN_MIN_YEARS} reported years to average: enter a value"
        v = sum(hist[y] for y in years) / len(years)
        return [round(v, 6)] * n, f"Average of {fy(years[0])}-{fy(years[-1])} ({v:.1%})"
    if spec.default == "growth":
        # a rate node (revenue growth, comps): last value fading to the terminal rate
        g0 = _f(hist.get(base_fy))
        if g0 is None:
            return None, "No history: enter a value"
        g0 = _clip(g0, *growth_range)
        tc = through_cycle([hist[y] for y in years], rule)
        path = cycle_path(g0, tc[0], n, rule) if tc else fade(g0, n)
        if spec.lever:
            path = [round(g + case_shift(case, i, n, spread, step), 4) for i, g in enumerate(path)]
        if tc:
            return path, f"{tc[1]}, fading to {TERMINAL_GROWTH:.0%}; {cycle_note(rule, g0)}"
        return path, f"Last year {g0:.1%} fading to {TERMINAL_GROWTH:.0%}"
    if v0 is None:
        return None, "No base-year value: enter one"
    if spec.default == "fade":
        g = last_growth(hist, base_fy)
        organic = (
            last_growth({**hist, base_fy: v0 - acquired}, base_fy) if acquired and g is not None else None
        )
        said = "last year"
        if organic is not None and g is not None:
            said = f"last year without {acquired:,.0f} acquired; {g:.1%} as reported"
            g = organic
        g0 = _clip(g if g is not None else TERMINAL_GROWTH, -0.3, 0.5)
        tc = through_cycle(list(_yoy({y: hist[y] for y in years}).values()), rule)
        if tc:
            gs = [
                g + case_shift(case, i, n, spread, step) for i, g in enumerate(cycle_path(g0, tc[0], n, rule))
            ]
            out, level = [], v0
            for g in gs:
                level *= 1 + g
                out.append(round(level, 4))
            return out, (
                f"{fy(base_fy)} level; {tc[1][0].lower()}{tc[1][1:]}, fading to {TERMINAL_GROWTH:.0%}; "
                f"{cycle_note(rule, g0)}"
            )
        gs = [g + case_shift(case, i, n, spread, step) for i, g in enumerate(fade(g0, n))]
        out, level = [], v0
        for g in gs:
            level *= 1 + g
            out.append(round(level, 4))
        return out, f"{fy(base_fy)} level growing {g0:.1%} ({said}), fading to {TERMINAL_GROWTH:.0%}"
    # hold: a ratio held at its last (or 3-yr average for margins) level
    if spec.unit == "pct" and (spec.key in MARGIN_NODES or spec.key in AVERAGED) and len(years) >= 3:
        v = sum(hist[y] for y in years[-3:]) / 3
        method = f"3-yr average ({years[-3]}-{years[-1]})"
    else:
        v = v0
        method = f"Held at {fy(base_fy)} level" + (" (implied)" if spec.series not in ("market",) else "")
    if spec.key in MARGIN_NODES:
        v = v + CASE_MARGIN_SHIFT.get(case, 0.0)
    if acquired and spec.lever and spec.unit == "usd_m":
        v -= acquired
        method += f", less {acquired:,.0f} added by acquisitions"
    if spec.lever and spec.unit == "usd_m":  # a flow lever (net new ARR): the level's growth +/- the spread
        return flow_path([v] * n, level0, case, spread), method
    if spec.lever and spec.unit == "pct":  # a rate lever held at its level (net flows): +/- the spread
        return [round(v + case_shift(case, i, n, spread, step), 6) for i in range(n)], method
    return [round(v, 6)] * n, method


def build(
    tree: dict[str, Any], pattern: str, periods: list[str], formula: str = "", keep_values: bool = False
) -> dict[str, Any]:
    """Copy of ``tree`` set to ``pattern``: nodes from the pattern, history implied from the tree's series,
    default values per case. Margin nodes (when the tree has margin series) are kept for every pattern."""
    t = copy.deepcopy(tree)
    old_nodes = {n["key"]: n for n in t.get("nodes") or []}
    p = PATTERNS.get(pattern) or PATTERNS["growth"]
    base_fy = fy(t.get("base_label") or "")
    step = bool(t.get("case_step"))  # price-set revenue: set by the agent from the base year's rule
    hist = implied_history(p.pattern_id, t)
    specs: list[NodeSpec] = list(p.nodes)
    rev_formula = p.formula
    if p.pattern_id == "components":
        parts = []
        for name in sorted(n for n in (t.get("series") or {}) if n.startswith("component:")):
            key = _component_key(t, name)
            label = (t["series"][name] or {}).get("label") or key
            specs.append(_ns(f"{key}_growth", f"Growth: {label}", "pct", default="growth", lever=True))
            specs.append(
                _ns(key, label, "usd_m", role="derived", formula=f"prev({key}) * (1 + {key}_growth)")
            )
            parts.append(key)
        rev_formula = " + ".join(parts)
    elif p.pattern_id == "custom":
        rev_formula = formula or t.get("formula") or "prev(revenue) * (1 + growth)"
        for k in sorted(names(rev_formula) - {"revenue"}):
            old = old_nodes.get(k)
            specs.append(
                _ns(
                    k,
                    (old or {}).get("label") or k.replace("_", " ").capitalize(),
                    (old or {}).get("unit") or "usd_m",
                )
            )
    for m, _target in MARGIN_NODES.items():
        if hist.get(m) and not any(sp.key == m for sp in specs):
            label = "Gross margin" if m == "gross_margin" else "Operating margin"
            src = ((t.get("series") or {}).get(m) or {}).get("label") or label
            specs.append(_ns(m, f"{label} ({src})" if src != label else label, "pct", default="hold"))
    nodes: list[dict[str, Any]] = []
    for s in specs:
        h = {k: round(v, 6) for k, v in sorted((hist.get(s.key) or {}).items())}
        node: dict[str, Any] = {
            "key": s.key,
            "label": s.label,
            "unit": s.unit,
            "role": s.role,
            "formula": s.formula,
            "base": h.get(base_fy),
            "history": h,
            "values": {},
            "method": "",
            "source": "",
            "street_metric": "",
        }
        ser_name = s.series or s.key
        ser = (t.get("series") or {}).get(ser_name) or {}
        if ser:
            node["source"] = ser.get("source") or ""
            # a node drawn from the revenue series (its growth rate) is not revenue itself: brokers' revenue
            # in $M must not show as its Street value; total revenue growth has its own broker line
            node["street_metric"] = (
                ser.get("street_metric") or ""
                if ser_name != "revenue"
                else ("revenue_growth" if t.get("target") == TOTAL_TARGET and s.unit == "pct" else "")
            )
        if s.key in MARGIN_NODES:
            node["source"] = ((t.get("series") or {}).get(s.key) or {}).get("source") or ""
        old = old_nodes.get(s.key)
        if keep_values and old and old.get("values"):
            node["values"], node["method"] = copy.deepcopy(old["values"]), old.get("method") or ""
            node["label"] = old.get("label") or node["label"]
        elif s.role == "input":
            spread = lever_spread(t, s, hist) if s.lever else None
            level0 = node_base_of(hist, LEVEL_OF_FLOW.get(s.key), base_fy)
            deal = _f((t.get("acquired") or {}).get(LEVEL_OF_FLOW.get(s.key) or s.series or s.key))
            for case in CASES:
                rng = (-0.2, 0.5) if t.get("target") == TOTAL_TARGET or s.key != "growth" else (-0.5, 1.5)
                vals, method = _default_path(
                    s,
                    h,
                    base_fy,
                    periods,
                    case,
                    rng,
                    float(spread["value"]) if spread else 0.0,
                    level0,
                    deal,
                    step=step,
                    rule=t.get("growth_rule"),
                )
                if vals is not None:
                    node["values"][case] = dict(zip(periods, vals, strict=True))
                node["method"] = node["method"] or method
                if case == "base":
                    node["method"] = method
            level_key = LEVEL_OF_FLOW.get(s.key)
            if level_key and level0 is not None:
                # net new ARR from the level's quarters: a full year of quarterly changes (seasonality in it)
                # wins over the last fiscal year's change; fewer quarters only fill a missing one
                lq = ((t.get("series") or {}).get(LEVEL_SERIES.get(p.pattern_id, level_key)) or {}).get(
                    "quarters"
                )
                qv = {k: float(v) for k, v in (lq or {}).items() if _f(v) is not None}
                changes = quarter_changes(qv)
                rr, how = run_rate_of(changes, set(qv))
                if rr is not None and (len(changes) >= 4 or not node["values"]):
                    sv = float(spread["value"]) if spread else 0.0
                    node["values"] = {
                        c: dict(zip(periods, flow_path([rr] * len(periods), level0, c, sv), strict=True))
                        for c in CASES
                    }
                    node["method"] = f"{rr:,.0f} a year from {how}, held in $ after (ARR growth then slows)"
                    if deal:
                        node["method"] += (
                            f"; the fiscal year's balance includes {deal:,.0f} acquired, and the filings do "
                            "not say in which quarter, so nothing was taken out"
                        )
            if spread:
                node["spread"] = spread
                if node["values"]:
                    node["method"] = f"{node['method']}. {spread_note(spread, periods, step)}"
        nodes.append(node)
    t["pattern"] = p.pattern_id
    t["formula"] = rev_formula
    t["nodes"] = nodes
    t.pop("anchor", None)
    if p.pattern_id in ANCHORABLE and node_base(t, ANCHORABLE[p.pattern_id][0]) is None:
        a = quarter_anchor(t, p.pattern_id)
        if a is not None:
            _apply_anchor(t, a, periods, keep_values)
    return t


# a flow lever and the level it adds to (net new ARR -> ending ARR)
LEVEL_OF_FLOW = {"net_new_arr": "arr", "rate_base_additions": "rate_base"}


def node_base_of(hist: dict[str, dict[str, float]], key: str | None, base_fy: str) -> float | None:
    return _f((hist.get(key) or {}).get(base_fy)) if key else None


def lever_spread(t: dict[str, Any], spec: NodeSpec, hist: dict[str, dict[str, float]]) -> dict[str, Any]:
    """Scenario spread for a lever node: its own growth history, else the level it feeds (ARR for net new
    ARR), else the build's revenue; widened by the brokers' range (``tree["street_range"]``)."""
    label = str(t.get("label") or "the build")
    cands: list[tuple[str, dict[str, float], bool]] = []
    own = hist.get(spec.key) or {}
    level_key = LEVEL_OF_FLOW.get(spec.key)
    if level_key:
        what = f"{spec.label.lower().replace('net new ', '')} growth"
        cands.append((what, hist.get(level_key) or {}, False))
    elif spec.unit == "pct":
        cands.append((f"{spec.label.lower()} ({label})", own, True))
    else:
        cands.append((f"{spec.label.lower()} growth ({label})", own, False))
    cands.append((f"revenue growth ({label})", hist.get("revenue") or {}, False))
    return spread_of(cands, t.get("street_range"))


def node_base(tree: dict[str, Any], key: str) -> float | None:
    n = next((n for n in tree.get("nodes") or [] if n["key"] == key), None)
    return None if n is None else _f(n.get("base"))


def _apply_anchor(t: dict[str, Any], a: dict[str, Any], periods: list[str], keep_values: bool) -> None:
    """Start a level-KPI build in the current year (see quarter_anchor): the level's year-end value and the
    year's revenue (year-to-date + remaining quarters) are fixed for that year; the ratio is implied from
    them; later years roll the level forward with the quarterly run rate (``a["run_rate"]``), and the cases
    move the level's growth by the lever's spread."""
    if not periods or a.get("period") not in periods:
        return
    pattern = t["pattern"]
    level_key, ratio_key = ANCHORABLE[pattern]
    cur = t.get("current") or {}
    rev = {c: _f(v) for c, v in (cur.get("revenue") or {}).items()}
    rr = _f(a.get("run_rate"))
    end1 = float(a["end_level"])
    avg1 = end1 - (rr or 0.0) / 2  # average over the year: year end less half the year's change
    t["anchor"] = {
        "period": a["period"],
        "levels": {level_key: end1},
        "revenue": {c: v for c, v in rev.items() if v is not None},
        "method": a["method"],
        "quarter": a["quarter"],
    }
    first = periods.index(a["period"])
    after = periods[first + 1 :]
    for n in t["nodes"]:
        if keep_values and n.get("values"):
            continue
        spread = n.get("spread") or {}
        sv = float(spread.get("value") or 0.0)
        if n["key"] == level_key and n.get("role", "input") == "input":  # subscribers, balance
            g0 = _clip((rr / end1) if rr is not None and end1 else TERMINAL_GROWTH, -0.3, 0.5)
            for case in CASES:
                path, lv = {a["period"]: round(end1, 4)}, end1
                for i, g in enumerate(fade(g0, len(after)) if after else []):
                    lv *= 1 + g + case_shift(case, i, len(after), sv)
                    path[after[i]] = round(lv, 4)
                n["values"][case] = path
            n["method"] = (
                f"{a['method']}; then growing {g0:.1%} "
                f"({a['run_rate_method'] or 'latest quarter annualised'}), "
                f"fading to {TERMINAL_GROWTH:.0%}"
            ) + (f". {spread_note(spread, after)}" if spread and after else "")
        elif n["key"] == "net_new_arr" and pattern == "arr":
            if rr is None:
                n["values"] = {}
                n["method"] = "No quarterly change reported or guided: enter net new ARR"
                continue
            for case in CASES:
                vals = flow_path([rr] * len(after), end1, case, sv)
                n["values"][case] = {a["period"]: round(rr, 4), **dict(zip(after, vals, strict=True))}
            n["method"] = (
                f"{rr:,.0f} a year from {a['run_rate_method']}"
                + (f" ({rr / end1:.1%} of {a['fy']} year-end ARR {end1:,.0f})" if end1 else "")
                + ", held in $ after (ARR growth then slows)"
                + (f". {spread_note(spread, after)}" if spread and after else "")
            )
        elif n["key"] == "arr" and pattern == "arr":
            n["method"] = f"{a['fy']} year end: {a['method']}; then prior + net new ARR"
        elif n["key"] == ratio_key and rev.get("base") and avg1:
            ratio = float(rev["base"]) / avg1  # type: ignore[arg-type]
            for case in CASES:
                n["values"][case] = {p: round(ratio, 6) for p in periods}
            n["method"] = (
                f"Implied: {a['fy']}E revenue {float(rev['base']):,.0f} "  # type: ignore[arg-type]
                f"({cur.get('method') or 'current year'}) / average level {avg1:,.0f}"
            )


def new_tree(
    key: str,
    target: str,
    label: str,
    base_label: str,
    base_revenue: float,
    series: dict[str, Series],
    order: int = 0,
    members: list[str] | None = None,
    current: dict[str, Any] | None = None,
) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if members:
        extra["members"] = list(members)
    if current:
        extra["current"] = current
    return {
        **extra,
        "key": key,
        "target": target,
        "label": label,
        "order": order,
        "pattern": "growth",
        "active": True,
        "base_label": fy(base_label),
        "base_revenue": base_revenue,
        "formula": "",
        "reason": "",
        "evidence": [],
        "alternatives": [],
        "series": {k: s.as_dict() for k, s in series.items()},
        "nodes": [],
    }


# ------------------------------------------------------------------ analyst edits (pure, tested)
def set_value(tree: dict[str, Any], node: str, case: str, period: str, value: float | None) -> dict[str, Any]:
    t = copy.deepcopy(tree)
    for n in t.get("nodes") or []:
        if n["key"] == node and n.get("role", "input") == "input":
            vals = n.setdefault("values", {}).setdefault(case, {})
            if value is None:
                vals.pop(period, None)
            else:
                vals[period] = float(value)
            n["method"] = "Analyst input"
    return t


def rename(tree: dict[str, Any], node: str, label: str) -> dict[str, Any]:
    t = copy.deepcopy(tree)
    for n in t.get("nodes") or []:
        if n["key"] == node and label.strip():
            n["label"] = label.strip()
    return t


def add_driver(tree: dict[str, Any], label: str, unit: str = "usd_m") -> tuple[dict[str, Any], str]:
    """Tree with a new (empty) input driver; returns (tree, its key). Use it in a custom formula."""
    t = copy.deepcopy(tree)
    key = node_key(label)
    have = {n["key"] for n in t.get("nodes") or []} | {"revenue"}
    base, i = key, 2
    while key in have:
        key, i = f"{base}_{i}", i + 1
    t.setdefault("nodes", []).append(
        {
            "key": key,
            "label": label.strip() or key,
            "unit": unit if unit in UNITS else "usd_m",
            "role": "input",
            "formula": "",
            "base": None,
            "history": {},
            "values": {},
            "method": "Analyst driver: enter values",
            "source": "",
            "street_metric": "",
        }
    )
    return t, key


def set_formula(tree: dict[str, Any], formula: str, periods: list[str]) -> dict[str, Any]:
    """Switch to a custom revenue formula; raises FormulaError when it does not parse."""
    used = names(formula)
    if not used:
        raise FormulaError("the formula needs at least one driver")
    bad = [n for n in used if not NAME_RE.match(n)]
    if bad:
        raise FormulaError(f"driver names are lower_case words: {', '.join(bad)}")
    return build(tree, "custom", periods, formula=formula, keep_values=True)


# ------------------------------------------------------------------ evaluation
@dataclass
class Result:
    revenue: dict[str, float]  # period -> revenue (the base year included under the base label)
    nodes: dict[str, dict[str, float | None]]  # period -> node -> value
    missing: list[str]  # "driver FY2027E" that stop the revenue calculation
    margin: dict[str, dict[str, float]] = field(default_factory=dict)  # node -> period -> value

    @property
    def complete(self) -> bool:
        return not self.missing


def _value(node: dict[str, Any], case: str, period: str, periods: list[str]) -> float | None:
    """An input's value for (case, period): the case's own, else the base case's; a missing later year
    repeats the last value given (years added later)."""
    vals = node.get("values") or {}
    for c in (case, "base"):
        cv = vals.get(c) or {}
        v = _f(cv.get(period))
        if v is not None:
            return v
        earlier = (
            [p for p in periods[: periods.index(period)] if _f(cv.get(p)) is not None]
            if period in periods
            else []
        )
        if earlier and not any(_f(cv.get(p)) is not None for p in periods[periods.index(period) :]):
            return _f(cv[earlier[-1]])
    return None


def run(tree: dict[str, Any], case: str, periods: list[str], current_revenue: float | None = None) -> Result:
    """Revenue and every node per period for one case. A tree anchored on the current year's quarters
    (``tree["anchor"]``) takes that year's level and revenue as given (``current_revenue`` overrides the
    revenue stored at build time: the recalculated year-to-date + guidance estimate)."""
    nodes = tree.get("nodes") or []
    anchor = tree.get("anchor") or {}
    base_label = tree.get("base_label") or "base"
    prev: dict[str, float | None] = {n["key"]: _f(n.get("base")) for n in nodes}
    prev["revenue"] = _f(tree.get("base_revenue"))
    out_rev: dict[str, float] = {base_label: prev["revenue"] or 0.0}
    out_nodes: dict[str, dict[str, float | None]] = {base_label: dict(prev)}
    missing: list[str] = []
    formula = tree.get("formula") or PATTERNS.get(tree.get("pattern", ""), PATTERNS["growth"]).formula
    margin: dict[str, dict[str, float]] = {}
    for p in periods:
        env: dict[str, float | None] = {}
        for n in nodes:
            if n.get("role", "input") == "input":
                env[n["key"]] = _value(n, case, p, periods)
        for n in nodes:  # derived, in order
            if n.get("role") == "derived":
                env[n["key"]] = evaluate(n.get("formula") or "", env, prev)
        if anchor and p == anchor.get("period"):
            for k, v in (anchor.get("levels") or {}).items():
                env[k] = _f(v)
            arev = anchor.get("revenue") or {}
            rev = _f(current_revenue) if current_revenue is not None else _f(arev.get(case, arev.get("base")))
        else:
            rev = evaluate(formula, env, prev)
        if rev is None:
            gaps = [
                n["label"]
                for n in nodes
                if n["key"] in names(formula) | _deps(nodes, formula) and env.get(n["key"]) is None
            ]
            missing.append(f"{', '.join(gaps) or 'formula'} {p}")
        env["revenue"] = rev
        out_nodes[p] = dict(env)
        if rev is not None:
            out_rev[p] = rev
        for m in MARGIN_NODES:
            if _f(env.get(m)) is not None:
                margin.setdefault(m, {})[p] = float(env[m])  # type: ignore[arg-type]
        prev = env
    return Result(out_rev, out_nodes, missing, margin)


def _deps(nodes: list[dict[str, Any]], formula: str) -> set[str]:
    """Inputs a formula depends on through derived nodes."""
    by_key = {n["key"]: n for n in nodes}
    seen: set[str] = set()
    todo = list(names(formula)) if formula else []
    while todo:
        k = todo.pop()
        if k in seen:
            continue
        seen.add(k)
        n = by_key.get(k)
        if n and n.get("role") == "derived" and n.get("formula"):
            todo += list(names(n["formula"]))
    return seen


# ------------------------------------------------------------------ compile into the linked model
def trees_of(payload_or_schedules: dict[str, Any]) -> list[dict[str, Any]]:
    sched = payload_or_schedules.get("schedules", payload_or_schedules) or {}
    raw = sched.get("driver_trees") or {}
    items = list(raw.values()) if isinstance(raw, dict) else list(raw)
    return sorted(
        (t for t in items if isinstance(t, dict) and t.get("target")), key=lambda t: t.get("order", 0)
    )


def _segment_ids(base: dict[str, Any]) -> list[str]:
    return [
        str(s["line_id"])
        for s in base.get("segments") or []
        if _f(s.get("value")) is not None and s.get("line_id")
    ]


def usable(tree: dict[str, Any], base: dict[str, Any]) -> bool:
    """Active and aimed at a driver this base year has (a segment of the base, or total revenue)."""
    if not tree.get("active", True):
        return False
    target = str(tree.get("target") or "")
    if target == TOTAL_TARGET:
        return True
    if target.startswith(GROUP_PREFIX):
        members = [str(m) for m in tree.get("members") or []]
        return bool(members) and set(members) <= set(_segment_ids(base))
    return target.startswith(SEG_PREFIX) and target.removeprefix(SEG_PREFIX) in _segment_ids(base)


def segments_of(tree: dict[str, Any]) -> list[str]:
    """Segment line ids a tree writes: its own, or its members for a group; [] for total revenue."""
    target = str(tree.get("target") or "")
    if target.startswith(GROUP_PREFIX):
        return [str(m) for m in tree.get("members") or []]
    if target.startswith(SEG_PREFIX):
        return [target.removeprefix(SEG_PREFIX)]
    return []


def growth_path(result: Result, base_label: str, periods: list[str]) -> dict[str, float] | None:
    seq = [result.revenue.get(base_label), *[result.revenue.get(p) for p in periods]]
    if any(v is None for v in seq):
        return None
    out = {}
    for p, a, b in zip(periods, seq, seq[1:], strict=False):
        if not a:
            return None
        out[p] = round(b / a - 1, 6)  # type: ignore[operator]
    return out


def mix_margin(
    base: dict[str, Any], results: dict[str, Result], trees: list[dict[str, Any]], periods: list[str]
) -> tuple[str, dict[str, float], str] | None:
    """(model driver, margin per year, method) when every segment has a tree with the margin node the model
    uses (gross margin when the company reports gross profit, else operating margin); None otherwise.
    ``results``: segment line id -> its revenue per year (a group's members share the group's growth) and
    its margin path (from the segment's own tree)."""
    seg_ids = _segment_ids(base)
    if not seg_ids:
        return None
    by_target = {t["target"]: t for t in trees}
    if any(f"{SEG_PREFIX}{s}" not in by_target for s in seg_ids):
        return None
    rev0 = _f(base.get("revenue"))
    if not rev0:
        return None
    node = "gross_margin" if _f(base.get("gross_profit")) is not None else "op_margin"
    driver = MARGIN_NODES[node]
    reported0 = (
        _f(base.get("gross_profit"))
        if node == "gross_margin"
        else _f(base.get("operating_income"))
        if base.get("operating_income") is not None
        else _f(base.get("pretax_income"))  # banks: the model's operating margin is the pre-tax margin
    )
    m0: dict[str, float] = {}
    for s in seg_ids:
        t = by_target[f"{SEG_PREFIX}{s}"]
        n = next((n for n in t.get("nodes") or [] if n["key"] == node), None)
        if n is None or _f(n.get("base")) is None:
            return None
        m0[s] = float(n["base"])
    seg_rev0 = {s: _f(t.get("base_revenue")) or 0.0 for s in seg_ids for t in [by_target[f"{SEG_PREFIX}{s}"]]}
    tot0 = sum(seg_rev0.values())
    if not tot0:
        return None
    mix0 = sum(seg_rev0[s] * m0[s] for s in seg_ids) / tot0
    if reported0 is None:
        if node == "gross_margin":
            return None
        # no operating income line (a bank): the segments' margin is the model's operating margin
        adj, adj_note = 0.0, "no consolidated profit line to anchor to: segment margins used as is"
    else:
        adj = reported0 / rev0 - mix0
        adj_note = f"plus a constant {adj:+.1%} for costs not in the segments (base-year gap)"
    out: dict[str, float] = {}
    for p in periods:
        num = den = 0.0
        for s in seg_ids:
            r = results.get(s)
            if r is None or p not in r.revenue or node not in r.margin or p not in r.margin[node]:
                return None
            num += r.revenue[p] * r.margin[node][p]
            den += r.revenue[p]
        if not den:
            return None
        out[p] = round(num / den + adj, 6)
    label = "gross" if node == "gross_margin" else "operating"
    return driver, out, f"Driver tree: segment {label} margins weighted by segment revenue, {adj_note}"


def build_margin(
    base: dict[str, Any], trees: list[dict[str, Any]], case: str, periods: list[str]
) -> tuple[dict[str, float], str, str] | None:
    """(operating margin per year, method, why) from a total-revenue build whose pattern computes the
    margin itself (premiums and a combined ratio: the underwriting result plus investment income), or None.

    Only for a company that reports no gross profit (the model then runs on the operating margin), with a
    reported operating or pre-tax income to anchor to: the base-year gap between the reported margin and
    the build's (interest, corporate costs, items the build does not model) is held constant, as for the
    segment mix. A year the build cannot compute (no combined ratio entered) gives nothing at all: the
    margin row is then left as it was."""
    if _f(base.get("gross_profit")) is not None:
        return None
    tree = next((t for t in trees if t.get("target") == TOTAL_TARGET), None)
    spec = PATTERNS.get(str((tree or {}).get("pattern") or ""))
    if (
        tree is None
        or spec is None
        or not any(n.key == "op_margin" and n.role == "derived" for n in spec.nodes)
    ):
        return None
    rev0 = _f(base.get("revenue"))
    reported0 = (
        _f(base.get("operating_income"))
        if base.get("operating_income") is not None
        else _f(base.get("pretax_income"))
    )
    m0 = node_base(tree, "op_margin")
    if not rev0 or reported0 is None or m0 is None:
        return None
    r = run(tree, case, periods)
    got = r.margin.get("op_margin") or {}
    if not r.complete or any(p not in got for p in periods):
        return None
    adj = reported0 / rev0 - m0
    return (
        {p: round(got[p] + adj, 6) for p in periods},
        f"{TREE_METHOD}: {spec.label}",
        f"{spec.explain} Plus a constant {adj:+.1%} for what the build does not model (base-year gap to "
        "the reported margin).",
    )


def _rationale(tree: dict[str, Any]) -> str:
    p = PATTERNS.get(tree.get("pattern", ""), PATTERNS["growth"])
    formula = tree.get("formula") or p.formula
    return f"{tree.get('label')}: {p.label} (revenue = {formula}). Edit it on the Revenue build panel."


TREE_METHOD = "Driver tree"  # method prefix of rows a tree drives (the grid and sliders lock them)
RELEASED = "Set by the revenue build earlier (now off or incomplete): edit here"
COMPILED = "_compiled"  # schedules.driver_trees._compiled: {case: {driver: values}} last written by compile


def _same_values(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if set(a) != set(b):
        return False
    return all(
        (_f(a[k]) is None and _f(b[k]) is None)
        or (_f(a[k]) is not None and _f(b[k]) is not None and abs(float(a[k]) - float(b[k])) < 1e-6)
        for k in a
    )


def hand_edited(payload: dict[str, Any], case: str, driver: str) -> bool:
    """True when the assumption row was changed (grid, slider) after the trees last wrote it."""
    sched = payload.get("schedules") or {}
    written = (((sched.get("driver_trees") or {}).get(COMPILED) or {}).get(case) or {}).get(driver)
    if written is None:
        return False
    row = next(
        (
            a
            for a in payload.get("assumptions") or []
            if a.get("case", "base") == case and a.get("driver") == driver
        ),
        None,
    )
    return row is not None and not _same_values(row.get("values") or {}, written)


def release(payload: dict[str, Any], drivers: list[str]) -> dict[str, Any]:
    """Copy whose compile record forgets ``drivers`` (every case), so the trees drive them again: called
    when the analyst edits a tree in the Revenue build panel."""
    out = copy.deepcopy(payload)
    rec = ((out.get("schedules") or {}).get("driver_trees") or {}).get(COMPILED) or {}
    for per_case in rec.values():
        for d in drivers:
            per_case.pop(d, None)
    return out


CURRENT_METHOD = "Current year from reported quarters"  # method prefix of rows calibrated to year-to-date
# schedules.driver_trees._compiled._before: {"case|driver": first-year value a stored row had before the
# current-year change was added}. The builds are rebuilt from their own path on every recalculation, so the
# change must be shared again from the same starting point; sharing it from the calibrated row moved the
# split between stored rows and builds a little each time (statements never matched the assumptions).
BEFORE = "_before"
CURRENT_RELEASED = "Set by the current-year estimate earlier (now off): edit here"


def current_estimates(payload: dict[str, Any], cases: list[str]) -> dict[str, dict[str, Any]]:
    """Case -> the current year's estimate (year-to-date actual + guided / estimated remaining quarters,
    erw.engine.quarters.estimate) when ``schedules.current_year`` is on and every remaining quarter has a
    basis; cases without one are left out (the annual drivers then set the year)."""
    from erw.engine import quarters

    block = (payload.get("schedules") or {}).get("current_year") or {}
    if not block.get("apply"):
        return {}
    out = {}
    for case in cases:
        e = quarters.estimate(block, payload.get("guidance_track") or [], case)
        if e and _f(e.get("total")) is not None:
            out[case] = e
    return out


def split_group(
    r: Result,
    tree: dict[str, Any],
    periods: list[str],
    rev0: dict[str, float],
    own_growth: dict[str, dict[str, float]],
) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]], str] | None:
    """Share a group build's revenue (a company-wide KPI over several segments) among its members.

    Each member follows its own trend (``own_growth``: the growth its own build gives, from the segment's
    history) and all are scaled by one factor per year so they add up to the group's revenue: the KPI ties
    to the sum of the segments, and a shrinking segment keeps shrinking relative to the others. A member
    without a trend of its own grows at the group's rate (said in the note). Returns (growth per member,
    revenue per member, note with the gap between the members' own trends and the build), or None when
    the group's revenue is incomplete."""
    base_label = tree.get("base_label") or "base"
    g0 = sum(rev0.values())
    if not g0 or any(p not in r.revenue for p in periods):
        return None
    group = {p: float(r.revenue[p]) for p in periods}
    raw: dict[str, dict[str, float]] = {}
    for m, v0 in rev0.items():
        lv, path = v0, {}
        for p in periods:
            gm = _f((own_growth.get(m) or {}).get(p))
            lv = lv * (1 + gm) if gm is not None and m in own_growth else v0 * group[p] / g0
            path[p] = lv
        raw[m] = path
    scale = {p: group[p] / s if (s := sum(raw[m][p] for m in rev0)) else 1.0 for p in periods}
    seg_rev = {m: {base_label: v0, **{p: raw[m][p] * scale[p] for p in periods}} for m, v0 in rev0.items()}
    seg_g: dict[str, dict[str, float]] = {}
    for m, v0 in rev0.items():
        prev, out = v0, {}
        for p in periods:
            cur = seg_rev[m][p]
            out[p] = round(cur / prev - 1, 6) if prev else 0.0
            prev = cur
        seg_g[m] = out
    last = periods[-1]
    own_sum = sum(raw[m][last] for m in rev0)
    no_hist = [m for m in rev0 if m not in own_growth]
    note = (
        f"Each segment keeps its own trend and all are scaled to add up to the build: the segments' own "
        f"trends sum to {own_sum:,.0f} in {last} against {group[last]:,.0f} from {tree.get('label')} "
        f"({group[last] / own_sum - 1:+.1%})."
        if own_sum
        else ""
    )
    if no_hist:
        note += f" {len(no_hist)} segment(s) without a history of their own grow at the build's rate."
    return seg_g, seg_rev, note.strip()


def refresh_anchor(
    tree: dict[str, Any], revenue: dict[str, float], currents: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """An anchored tree whose current-year revenue (year-to-date + remaining quarters) has moved since it
    was built (guidance accepted later, a new quarter): the implied ratio (revenue / average level) and its
    note are recomputed from the new revenue, so the build's later years and its text match the row. A
    ratio the analyst set ("Analyst input") is left alone. Returns the same object when nothing changed."""
    a = tree.get("anchor") or {}
    pattern = str(tree.get("pattern") or "")
    if not a or pattern not in ANCHORABLE or _f(revenue.get("base")) is None:
        return tree
    old = {c: _f(v) for c, v in (a.get("revenue") or {}).items()}
    if all(old.get(c) is not None and abs(float(old[c]) - v) < 0.5 for c, v in revenue.items()):  # type: ignore[arg-type]
        return tree
    ratio_key = ANCHORABLE[pattern][1]
    t = copy.deepcopy(tree)
    t["anchor"]["revenue"] = {c: round(v, 4) for c, v in revenue.items()}
    cur = t.get("current") or {}
    t["current"] = {**cur, "revenue": dict(t["anchor"]["revenue"])}
    base_cur = currents.get("base") or {}
    if base_cur.get("method"):
        t["current"]["method"] = base_cur["method"]
    n = next((n for n in t.get("nodes") or [] if n["key"] == ratio_key), None)
    old_base, new_base = old.get("base"), float(revenue["base"])
    if n is not None and str(n.get("method") or "").startswith("Implied:") and old_base:
        ratio_old = _f(((n.get("values") or {}).get("base") or {}).get(a.get("period")))
        if ratio_old:
            avg1 = old_base / ratio_old
            ratio = new_base / avg1
            n["values"] = {
                c: {p: round(ratio, 6) for p in vals} for c, vals in (n.get("values") or {}).items()
            }
            n["method"] = (
                f"Implied: {cur.get('fy') or a.get('period')}E revenue {new_base:,.0f} "
                f"({t['current'].get('method') or 'current year'}) / average level {avg1:,.0f}"
            )
    return t


def compile_into(payload: dict[str, Any]) -> dict[str, Any]:
    """Copy of a Stage 4 payload whose segment / total revenue growth (and mix-driven margin) assumptions
    are rewritten from the active, complete driver trees, and whose first forecast year is set from the
    reported quarters (``schedules.current_year``: year-to-date + guidance). Payloads with neither come back
    unchanged.

    * Segments drive revenue only when every base segment has a driver (model3.segments_active), so a
      case's segment rows are written only if, after compiling, every segment has a row.
    * A group tree (company-wide KPI over several segments) writes the group's growth to each member and
      takes precedence over the members' own trees; the members' margins still feed the margin mix.
    * Current year: the year-1 growth of the revenue rows the model uses is shifted by one common amount so
      that revenue equals the year-to-date estimate for that case (a tree anchored on the quarters already
      does). Rows changed by hand are left alone and the shift is spread over the others.
    * A row changed by hand (grid, slider) since compile last wrote it is left as the analyst set it;
      what was written is recorded in ``schedules.driver_trees._compiled`` (idempotent: compiling twice
      gives the same payload). Editing the tree in the Revenue build panel releases the row again.
    * A row labelled "Driver tree" (or "Current year ...") that compile did not write this time (tree
      switched off, incomplete, removed, or the row overridden) is relabelled ``RELEASED`` (or
      ``CURRENT_RELEASED``), values unchanged, so the grid and sliders let the analyst edit it."""
    sched = payload.get("schedules") or {}
    base = sched.get("base") or {}
    trees = [t for t in trees_of(sched) if usable(t, base)] if base else []
    stale = any(
        str(a.get("method") or "").startswith((TREE_METHOD, CURRENT_METHOD))
        for a in payload.get("assumptions") or []
    )
    periods: list[str] = list(base.get("periods") or [])
    assumptions = [dict(a) for a in payload.get("assumptions") or []]
    cases = list(dict.fromkeys(a.get("case", "base") for a in assumptions)) or []
    currents = current_estimates(payload, cases) if base and periods else {}
    currents = {c: e for c, e in currents.items() if e.get("period") == periods[0]} if periods else {}
    if not trees and not stale and not currents:
        return payload
    if not cases or not periods:
        return payload
    rev_all = _f(base.get("revenue")) or 0.0
    refreshed: dict[str, dict[str, Any]] = {}
    for i, t in enumerate(trees):
        share = (_f(t.get("base_revenue")) or 0.0) / rev_all if rev_all else 0.0
        nt = refresh_anchor(t, {c: float(e["total"]) * share for c, e in currents.items()}, currents)
        if nt is not t:
            trees[i] = nt
            refreshed[str(nt.get("key"))] = nt
    seg_level = [t for t in trees if t["target"] != TOTAL_TARGET]
    # a total-revenue tree only drives the model when no segment tree does
    if seg_level:
        trees = seg_level
    seg_ids = _segment_ids(base)
    all_segs = {f"{SEG_PREFIX}{s}" for s in seg_ids}
    seg_rev0 = {
        str(s["line_id"]): float(s["value"])
        for s in base.get("segments") or []
        if _f(s.get("value")) is not None
    }
    rev0 = _f(base.get("revenue")) or 0.0
    index = {(a.get("case", "base"), a["driver"]): i for i, a in enumerate(assumptions)}
    record: dict[str, dict[str, Any]] = copy.deepcopy((sched.get("driver_trees") or {}).get(COMPILED) or {})

    before: dict[str, Any] = record.setdefault(BEFORE, {}) if currents else {}

    written: set[tuple[str, str]] = set()

    def put(case: str, driver: str, values: dict[str, float], method: str, why: str) -> None:
        if hand_edited(payload, case, driver):
            return
        written.add((case, driver))
        record.setdefault(case, {})[driver] = dict(values)  # a copy: the row is edited in place
        i = index.get((case, driver))
        if i is None:
            index[(case, driver)] = len(assumptions)
            assumptions.append(
                {
                    "driver": driver,
                    "case": case,
                    "values": values,
                    "rationale": why,
                    "method": method,
                    "evidence_ids": [],
                    "is_outlier": False,
                    "outlier_justification": "",
                }
            )
        else:
            assumptions[i] = {**assumptions[i], "values": values, "method": method, "rationale": why}

    base_own: dict[
        str, dict[str, float]
    ] = {}  # segment -> growth its own complete tree gives in the base case
    for t in trees:
        if str(t["target"]).startswith(SEG_PREFIX):
            r0 = run(t, "base", periods)
            g0 = growth_path(r0, t.get("base_label") or "base", periods) if r0.complete else None
            if g0 is not None:
                base_own[str(t["target"]).removeprefix(SEG_PREFIX)] = g0
    # the base case first: the other cases glide by the base's current-year change (calibration.glide), so
    # they keep their distance from it after the current year
    base_delta: dict[str, float] = {}
    rule = base.get("current_year_rule") or {}  # industry library: price-set revenue does not trend
    step_only = steps_only(base)
    carry = _f((base.get("growth_rule") or {}).get("carry"))  # a cyclical industry: the move decays
    for case in sorted(cases, key=lambda c: c != "base"):
        cur = currents.get(case)
        results: dict[str, Result] = {}
        rows: dict[str, tuple[dict[str, float], str, str]] = {}
        groups = [t for t in trees if str(t["target"]).startswith(GROUP_PREFIX)]
        for t in [t for t in trees if t not in groups]:
            share = (_f(t.get("base_revenue")) or 0.0) / rev0 if rev0 else 0.0
            r = run(t, case, periods, cur["total"] * share if cur and t.get("anchor") else None)
            sid = str(t["target"]).removeprefix(SEG_PREFIX)
            results[sid] = r  # margins feed the mix even when a group drives the revenue
            g = growth_path(r, t.get("base_label") or "base", periods) if r.complete else None
            if g is None:
                continue
            p = PATTERNS.get(t.get("pattern", ""), PATTERNS["growth"])
            rows[str(t["target"])] = (g, f"Driver tree: {p.label}", _rationale(t))
        for t in groups:
            share = (_f(t.get("base_revenue")) or 0.0) / rev0 if rev0 else 0.0
            r = run(t, case, periods, cur["total"] * share if cur and t.get("anchor") else None)
            g = growth_path(r, t.get("base_label") or "base", periods) if r.complete else None
            if g is None:
                continue
            p = PATTERNS.get(t.get("pattern", ""), PATTERNS["growth"])
            members = segments_of(t)
            # the members' mix follows their own base-case trends in every case: the case moves the group's
            # revenue, so each segment's upside stays above its base and its downside below
            own_g = {m: base_own[m] for m in members if m in base_own}
            split = split_group(r, t, periods, {m: seg_rev0.get(m, 0.0) for m in members}, own_g)
            if split is None:
                continue
            seg_g, seg_rev, note = split
            for m in members:
                rows[f"{SEG_PREFIX}{m}"] = (
                    seg_g[m],
                    f"Driver tree: {p.label} ({t.get('label')})"
                    + (
                        "; own trend, scaled to the build"
                        if m in own_g
                        else "; no history of its own: group rate"
                    ),
                    f"{_rationale(t)} {note}",
                )
                own = results.get(m)
                results[m] = Result(seg_rev[m], {}, [], own.margin if own else {})
        for sid in list(results):  # a segment's own tree that did not complete: no revenue
            if f"{SEG_PREFIX}{sid}" not in rows:
                results.pop(sid)
        if seg_level:
            have = {d for (c, d) in index if c == case} | set(rows)
            if not all_segs <= have:
                rows = {}  # partial segment drivers would not drive the model: leave this case's rows
        # ---- current year: shift year 1 so revenue = year-to-date + remaining quarters
        cal_note = ""
        if cur:
            p1 = periods[0]
            target_total = float(cur["total"])
            use_segs = bool(seg_ids) and all(d in rows or (case, d) in index for d in all_segs)
            drivers = sorted(all_segs) if use_segs else [TOTAL_TARGET]
            vals: dict[str, dict[str, float]] = {}
            for d in drivers:
                if d in rows:
                    vals[d] = dict(rows[d][0])
                elif (case, d) in index:
                    vals[d] = {
                        k: float(v) for k, v in (assumptions[index[(case, d)]].get("values") or {}).items()
                    }
            if all(_f(vals.get(d, {}).get(p1)) is not None for d in drivers) and rev0:
                fixed = {d for d in drivers if hand_edited(payload, case, d)}
                for d in drivers:
                    if d in rows or d in fixed:
                        continue
                    stored = str(assumptions[index[(case, d)]].get("method") or "")
                    start = _f(before.get(f"{case}|{d}"))
                    if stored.startswith(CURRENT_METHOD) and start is not None:
                        vals[d][p1] = start
                    elif not stored.startswith(CURRENT_METHOD):
                        before[f"{case}|{d}"] = vals[d][p1]
                if use_segs:
                    seg_tot0 = sum(seg_rev0.values())
                    want = target_total * seg_tot0 / rev0  # the unallocated rest grows with the segments
                    have_now = sum(seg_rev0[d.removeprefix(SEG_PREFIX)] * (1 + vals[d][p1]) for d in drivers)
                    adj_w = sum(seg_rev0[d.removeprefix(SEG_PREFIX)] for d in drivers if d not in fixed)
                    delta = (want - have_now) / adj_w if adj_w else 0.0
                else:
                    delta = target_total / rev0 - 1 - vals[TOTAL_TARGET][p1]
                cal_note = f"{p1}: {cur['method']}"
                for d in drivers:
                    if d in fixed:
                        continue
                    v = dict(vals[d])
                    v[p1] = round(v[p1] + delta, 6)
                    if case == "base":
                        base_delta[d] = delta
                    # no cliff after the current year: later years glide from the calibrated level back to
                    # the path they had, by the last forecast year. A tree's path is rebuilt on every
                    # recalculation, so it glides every time; a stored row glides once, when it is first
                    # calibrated (after that its later years may be the analyst's, and are left alone).
                    gl = 0.0 if step_only else base_delta.get(d, delta)
                    if step_only:
                        later = f"Later years keep the build's own path from that level: {rule.get('why')}."
                    elif carry:
                        later = f"Later years keep {carry:.0%} of that move each year (the cycle)."
                    else:
                        later = (
                            f"Later years glide from that level back to the build's path by {periods[-1]}."
                        )
                    if d in rows:
                        g, method, why = rows[d]
                        v = calibration.glide(v, periods, gl, carry)
                        rows[d] = (
                            v,
                            f"{method}; {p1} from reported quarters",
                            f"{why} {cal_note}. {later}",
                        )
                        continue
                    was = str(assumptions[index[(case, d)]].get("method") or "")
                    first_time = not was.startswith((CURRENT_METHOD, CURRENT_RELEASED))
                    if first_time and len(periods) > 2 and abs(gl) > 1e-9:
                        rows[d] = (
                            calibration.glide(v, periods, gl, carry),
                            f"{CURRENT_METHOD} ({p1}); later years glide back to the default path by "
                            f"{periods[-1]}",
                            f"{cal_note}. Later years glide from that level back to their default path "
                            f"by {periods[-1]} (no cliff after the current year).",
                        )
                    elif was.startswith(CURRENT_METHOD):  # calibrated before: the row keeps its text
                        rows[d] = (v, was, str(assumptions[index[(case, d)]].get("rationale") or cal_note))
                    elif abs(delta) > 1e-9:
                        rows[d] = (
                            v,
                            f"{CURRENT_METHOD} ({p1}); later years as set before",
                            f"{cal_note}. Later years keep their earlier values.",
                        )
        for driver, (g, method, why) in rows.items():
            put(case, driver, g, method, why)
        mix = mix_margin(base, results, trees, periods) if seg_level else None
        if mix:
            driver, vals_m, method = mix
            put(case, driver, vals_m, method, "Mix of segment margins from the driver trees (Revenue build).")
        built = None if seg_level else build_margin(base, trees, case, periods)
        if built:
            put(case, MARGIN_NODES["op_margin"], built[0], built[1], built[2])
    for i, a in enumerate(assumptions):
        key = (a.get("case", "base"), a["driver"])
        if key in written:
            continue
        m = str(a.get("method") or "")
        if m.startswith(TREE_METHOD):
            assumptions[i] = {**a, "method": RELEASED}
        elif m.startswith(CURRENT_METHOD):
            assumptions[i] = {**a, "method": CURRENT_RELEASED}
    out = dict(payload)
    out["assumptions"] = assumptions
    sched_out = dict(sched)
    dts = dict(sched.get("driver_trees") or {})
    for k, nt in refreshed.items():
        if k in dts:
            dts[k] = nt
    dts[COMPILED] = record
    sched_out["driver_trees"] = dts
    out["schedules"] = sched_out
    return out


def compiled_summary(payload: dict[str, Any], case: str) -> dict[str, Any]:
    """For display: per tree, revenue by year, completeness and the drivers it writes."""
    sched = payload.get("schedules") or {}
    base = sched.get("base") or {}
    periods = list(base.get("periods") or [])
    rows = []
    for t in trees_of(sched):
        r = run(t, case, periods)
        rows.append(
            {
                "key": t.get("key"),
                "label": t.get("label"),
                "target": t.get("target"),
                "active": usable(t, base),
                "complete": r.complete,
                "missing": r.missing,
                "revenue": r.revenue,
            }
        )
    return {"periods": periods, "trees": rows}
