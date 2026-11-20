"""Built-in industry packs for Stage 2 (blueprint 4.6): revenue and cost drivers, KPIs, industry-level
external factors and a starter peer list, chosen by the company's SEC SIC code.

Pack content is methodology, not reported fact: proposals built from it carry claim type
``analyst_assumption`` and cite the pack. Where the company's own 10-K uses the same driver or KPI, the
agent adds that passage as a second source and marks the item company-level.

Each driver/KPI has ``keywords`` used to find the company's own wording in its filings.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PackItem:
    name: str
    definition: str
    keywords: tuple[str, ...]
    unit: str = ""
    why: str = ""
    direction: str = ""  # external factors: + / - / mixed
    category: str = ""


@dataclass(frozen=True)
class Pack:
    pack_id: str
    name: str
    sic_prefixes: tuple[str, ...]
    revenue_drivers: tuple[PackItem, ...]
    cost_drivers: tuple[PackItem, ...]
    kpis: tuple[PackItem, ...]
    external: tuple[PackItem, ...] = ()
    sample_peers: tuple[str, ...] = ()
    notes: str = ""


def P(name: str, definition: str, *keywords: str, **kw: str) -> PackItem:  # noqa: N802 - short builder
    return PackItem(name, definition, tuple(keywords), **kw)


PACKS: tuple[Pack, ...] = (
    Pack(
        "semis_accelerated_compute",
        "Semiconductors & accelerated computing",
        ("3674", "3672", "3577", "3576"),
        revenue_drivers=(
            P(
                "Units shipped x ASP",
                "Chips or systems shipped times average selling price, by product family.",
                "average selling price",
                "units",
                "shipments",
            ),
            P(
                "Data center / cloud capex",
                "Customers' capital spending on servers and accelerators.",
                "data center",
                "hyperscale",
                "cloud service providers",
                "capital expenditure",
            ),
            P(
                "Product cycle and mix",
                "Share of revenue from the newest architecture; mix of systems vs chips.",
                "architecture",
                "product transition",
                "new products",
                "mix",
            ),
            P(
                "End-market share",
                "Share of each end market (data center, PC, auto, edge) held by the company.",
                "market share",
                "end market",
            ),
        ),
        cost_drivers=(
            P(
                "Wafer and packaging cost",
                "Foundry wafer prices, advanced packaging (e.g. CoWoS) and memory cost.",
                "foundry",
                "wafer",
                "packaging",
                "memory",
                "TSMC",
                "Taiwan Semiconductor",
            ),
            P(
                "Inventory and supply commitments",
                "Purchase obligations, prepaid capacity and inventory provisions.",
                "purchase obligations",
                "inventory provisions",
                "supply agreements",
                "excess inventory",
            ),
            P(
                "R&D intensity",
                "Research and development spend as a share of revenue.",
                "research and development",
            ),
        ),
        kpis=(
            P(
                "Data center revenue growth",
                "Year-on-year growth of the data center segment.",
                "data center",
                unit="% y/y",
                why="Largest profit pool; leads the valuation.",
            ),
            P(
                "Gross margin",
                "Gross profit / revenue.",
                "gross margin",
                unit="%",
                why="Shows pricing power and product mix.",
            ),
            P(
                "Inventory days",
                "Inventory / cost of revenue x 365.",
                "inventory",
                unit="days",
                why="Early warning of a demand slowdown or product transition.",
            ),
            P(
                "Purchase obligations",
                "Committed supply purchases outstanding.",
                "purchase obligations",
                unit="$",
                why="Size of supply bets ahead of demand.",
            ),
            P(
                "Customer concentration",
                "Share of revenue from the largest direct customers.",
                "accounted for",
                "% of total revenue",
                unit="% of revenue",
                why="Pricing and demand risk.",
            ),
        ),
        external=(
            P(
                "Export controls (China)",
                "Licence requirements limiting sales of advanced chips to China.",
                "export control",
                "China",
                direction="-",
                category="trade & export controls",
            ),
            P(
                "Hyperscaler capex cycle",
                "Cloud providers' spending plans drive accelerator demand.",
                "capital expenditure",
                "cloud",
                "hyperscaler",
                direction="mixed",
                category="demand",
            ),
            P(
                "Taiwan / foundry concentration",
                "Dependence on Taiwan-based foundry and packaging.",
                "Taiwan",
                direction="-",
                category="geopolitics",
            ),
        ),
        sample_peers=("AMD", "AVGO", "INTC", "QCOM", "MRVL", "TXN", "MU"),
    ),
    Pack(
        "software_saas",
        "Software & SaaS",
        ("7372", "7371", "7373", "7374"),
        revenue_drivers=(
            P(
                "Customers x ARPU",
                "Paying customers times average revenue per customer.",
                "customers",
                "average revenue per",
                "ARPU",
            ),
            P(
                "Net revenue retention",
                "Revenue from existing customers vs a year ago, incl. expansion and churn.",
                "net revenue retention",
                "net retention",
                "dollar-based",
            ),
            P(
                "New bookings / RPO",
                "Remaining performance obligations and new contract value.",
                "remaining performance obligations",
                "bookings",
            ),
        ),
        cost_drivers=(
            P(
                "Hosting and data center cost",
                "Cloud infrastructure cost in cost of revenue.",
                "hosting",
                "data center",
            ),
            P("Sales & marketing efficiency", "S&M spend per $ of new ARR.", "sales and marketing"),
            P(
                "Stock-based compensation",
                "Equity pay; real cost excluded from non-GAAP.",
                "stock-based compensation",
            ),
        ),
        kpis=(
            P(
                "ARR growth",
                "Annual recurring revenue growth.",
                "annual recurring revenue",
                "ARR",
                unit="% y/y",
                why="Leading indicator of revenue.",
            ),
            P(
                "Net revenue retention",
                "Expansion less churn from the existing base.",
                "net revenue retention",
                unit="%",
                why="Shows product stickiness.",
            ),
            P(
                "RPO",
                "Contracted revenue not yet recognised.",
                "remaining performance obligations",
                unit="$",
                why="Revenue visibility.",
            ),
            P("Free cash flow margin", "FCF / revenue.", "free cash flow", unit="%", why="Cash conversion."),
        ),
        sample_peers=("MSFT", "ORCL", "CRM", "ADBE", "NOW", "SAP", "WDAY"),
    ),
    Pack(
        "internet_platforms",
        "Internet platforms & digital advertising",
        ("7370", "7375", "4899"),
        revenue_drivers=(
            P(
                "Users x ARPU",
                "Active users times average revenue per user.",
                "daily active",
                "monthly active",
                "average revenue per user",
            ),
            P(
                "Ad impressions x price per ad",
                "Ad volume times average price.",
                "ad impressions",
                "price per ad",
            ),
        ),
        cost_drivers=(
            P(
                "Traffic acquisition and content cost",
                "Payments to partners and content owners.",
                "traffic acquisition",
                "content",
            ),
            P(
                "Infrastructure capex and depreciation",
                "Data centers and servers.",
                "capital expenditures",
                "servers",
            ),
        ),
        kpis=(
            P(
                "Daily / monthly active users",
                "Engaged user base.",
                "daily active",
                "monthly active",
                unit="m",
                why="Base for monetisation.",
            ),
            P("ARPU", "Revenue per user.", "average revenue per user", unit="$", why="Monetisation trend."),
        ),
        sample_peers=("GOOGL", "META", "AMZN", "SNAP", "PINS"),
    ),
    Pack(
        "retail",
        "Retail & consumer distribution",
        ("5311", "5331", "5399", "5411", "5912", "5940", "5961", "5651", "5700", "5200"),
        revenue_drivers=(
            P(
                "Stores x sales per store",
                "Store count times average sales per store.",
                "stores",
                "warehouses",
            ),
            P(
                "Comparable sales",
                "Same-store sales growth: traffic x ticket.",
                "comparable sales",
                "same-store",
            ),
            P("Membership / e-commerce", "Fee income and online penetration.", "membership", "e-commerce"),
        ),
        cost_drivers=(
            P("Merchandise cost and mix", "Product cost, mix and markdowns.", "merchandise", "markdown"),
            P("Labour and occupancy", "Wages and rent.", "wages", "labor", "occupancy"),
        ),
        kpis=(
            P(
                "Comparable sales growth",
                "Sales growth at stores open over a year.",
                "comparable sales",
                unit="%",
                why="Organic demand.",
            ),
            P("Gross margin", "Gross profit / sales.", "gross margin", unit="%", why="Pricing and mix."),
            P(
                "Inventory turnover",
                "Cost of sales / inventory.",
                "inventory",
                unit="x",
                why="Working capital.",
            ),
            P(
                "Renewal rate",
                "Share of members renewing.",
                "renewal rate",
                unit="%",
                why="Fee income stability.",
            ),
        ),
        sample_peers=("WMT", "COST", "TGT", "BJ", "DG", "DLTR", "AMZN"),
    ),
    Pack(
        "banks",
        "Banks",
        ("6021", "6022", "6029", "6035", "6036", "6199"),
        revenue_drivers=(
            P(
                "Earning assets x net interest margin",
                "Loans and securities times spread.",
                "net interest margin",
                "earning assets",
            ),
            P("Fee income", "Card, wealth, banking and trading fees.", "noninterest income", "fees"),
        ),
        cost_drivers=(
            P("Credit losses", "Provision for credit losses.", "provision for credit losses", "charge-offs"),
            P("Efficiency", "Non-interest expense / revenue.", "noninterest expense", "efficiency ratio"),
            P("Deposit cost", "Rate paid on deposits.", "deposit", "cost of funds"),
        ),
        kpis=(
            P(
                "Net interest margin",
                "Net interest income / earning assets.",
                "net interest margin",
                unit="%",
                why="Core profitability.",
            ),
            P(
                "CET1 ratio",
                "Common equity tier 1 capital / risk-weighted assets.",
                "CET1",
                "common equity tier 1",
                unit="%",
                why="Capital strength and payouts.",
            ),
            P(
                "Net charge-off rate",
                "Loan losses / average loans.",
                "net charge-off",
                unit="%",
                why="Credit quality.",
            ),
            P(
                "ROTE",
                "Return on tangible common equity.",
                "return on tangible",
                unit="%",
                why="Drives P/TBV.",
            ),
        ),
        sample_peers=("JPM", "BAC", "WFC", "C", "USB", "PNC"),
        notes="Value with residual income or P/TBV vs ROTE, not FCFF DCF.",
    ),
    Pack(
        "reits",
        "Real estate investment trusts",
        ("6798",),
        revenue_drivers=(P("Occupancy x rent", "Leased area times rent per unit.", "occupancy", "rent"),),
        cost_drivers=(
            P(
                "Property operating cost and interest",
                "Opex and debt cost.",
                "operating expenses",
                "interest expense",
            ),
        ),
        kpis=(
            P(
                "FFO / AFFO per share",
                "Funds from operations.",
                "funds from operations",
                "FFO",
                unit="$",
                why="Main earnings measure.",
            ),
            P("Occupancy", "Leased share of space.", "occupancy", unit="%", why="Rent base."),
        ),
        sample_peers=("PLD", "O", "SPG", "EQIX", "AMT"),
    ),
    Pack(
        "oil_gas_ep",
        "Oil & gas exploration and production",
        ("1311", "1381", "1382", "2911"),
        revenue_drivers=(
            P(
                "Production x realised price",
                "Volumes times realised oil/gas price.",
                "production",
                "realized price",
            ),
        ),
        cost_drivers=(
            P(
                "Lifting and finding cost",
                "Per-barrel operating and development cost.",
                "lease operating",
                "per barrel",
            ),
        ),
        kpis=(
            P(
                "Production",
                "Barrels of oil equivalent per day.",
                "boe",
                "barrels",
                unit="boe/d",
                why="Volume.",
            ),
            P(
                "Reserve life",
                "Proved reserves / production.",
                "proved reserves",
                unit="years",
                why="Sustainability.",
            ),
        ),
        external=(
            P(
                "Commodity prices",
                "Oil and gas prices.",
                "oil price",
                "natural gas price",
                direction="mixed",
                category="commodities",
            ),
        ),
        sample_peers=("XOM", "CVX", "COP", "EOG", "OXY"),
    ),
    Pack(
        "pharma_biotech",
        "Pharmaceuticals & biotech",
        ("2834", "2835", "2836", "8731"),
        revenue_drivers=(
            P("Product sales by drug", "Patients x price per drug.", "net product sales", "patients"),
            P("Pipeline launches", "New approvals and launches.", "pipeline", "approval", "clinical"),
        ),
        cost_drivers=(
            P("R&D and trials", "Clinical trial and research spend.", "research and development", "clinical"),
        ),
        kpis=(
            P(
                "Sales by key product",
                "Revenue of top products.",
                "net product sales",
                unit="$",
                why="Concentration and patent cliffs.",
            ),
            P(
                "Pipeline milestones",
                "Upcoming trial readouts and approvals.",
                "phase 3",
                "FDA",
                unit="events",
                why="Catalysts.",
            ),
        ),
        external=(
            P(
                "Drug pricing regulation",
                "Government price negotiation and reimbursement.",
                "pricing",
                "Inflation Reduction Act",
                direction="-",
                category="regulation",
            ),
        ),
        sample_peers=("LLY", "JNJ", "MRK", "PFE", "ABBV", "AMGN"),
    ),
    Pack(
        "autos",
        "Autos & EVs",
        ("3711", "3714", "3713"),
        revenue_drivers=(
            P(
                "Deliveries x ASP",
                "Vehicles delivered times average price.",
                "deliveries",
                "average selling price",
            ),
        ),
        cost_drivers=(
            P("Battery and materials cost", "Cells, steel and commodities.", "battery", "raw materials"),
        ),
        kpis=(
            P("Deliveries", "Vehicles delivered.", "deliveries", unit="units", why="Volume."),
            P(
                "Automotive gross margin",
                "Margin on vehicle sales.",
                "gross margin",
                unit="%",
                why="Pricing.",
            ),
        ),
        sample_peers=("TSLA", "GM", "F", "TM", "RIVN"),
    ),
)

GENERIC = Pack(
    "generic",
    "General (no industry pack yet)",
    (),
    revenue_drivers=(
        P("Volume x price", "Units or customers times price.", "volume", "price"),
        P(
            "Market size x share",
            "Addressable market times company share.",
            "market share",
            "addressable market",
        ),
    ),
    cost_drivers=(
        P("Cost of revenue", "Direct cost of what is sold.", "cost of revenue", "cost of sales"),
        P("Operating expenses", "R&D, sales and admin.", "operating expenses"),
    ),
    kpis=(
        P("Revenue growth", "Year-on-year revenue growth.", "revenue", unit="% y/y", why="Top-line trend."),
        P(
            "Operating margin",
            "Operating income / revenue.",
            "operating margin",
            "operating income",
            unit="%",
            why="Profitability.",
        ),
        P(
            "Free cash flow",
            "Operating cash flow less capex.",
            "free cash flow",
            unit="$",
            why="Cash generation.",
        ),
    ),
)

# Factors scanned in every 10-K's Item 1A (category, factor, keywords, direction)
EXTERNAL_SCAN: tuple[PackItem, ...] = (
    P(
        "Macroeconomic conditions",
        "Recession, inflation and consumer or business spending.",
        "economic conditions",
        "recession",
        "inflation",
        direction="-",
        category="macro",
    ),
    P(
        "Interest rates",
        "Rate levels affect financing, demand and valuation.",
        "interest rate",
        direction="mixed",
        category="macro",
    ),
    P(
        "Foreign exchange",
        "Currency moves change reported revenue and costs.",
        "exchange rate",
        "currency",
        direction="mixed",
        category="macro",
    ),
    P(
        "Trade, tariffs and export controls",
        "Tariffs, sanctions and licence rules on cross-border sales.",
        "export control",
        "tariff",
        "sanction",
        "trade restriction",
        direction="-",
        category="trade & export controls",
    ),
    P(
        "Geopolitics",
        "Conflict and political tension in key markets or supply regions.",
        "geopolitical",
        "Taiwan",
        "war",
        "conflict",
        direction="-",
        category="geopolitics",
    ),
    P(
        "Regulation and litigation",
        "Antitrust, privacy and sector rules; lawsuits.",
        "antitrust",
        "regulation",
        "litigation",
        "privacy",
        direction="-",
        category="regulation",
    ),
    P(
        "Supply chain",
        "Dependence on suppliers, foundries and logistics.",
        "supply chain",
        "supplier",
        "shortage",
        direction="-",
        category="supply chain",
    ),
    P(
        "Competition and technology change",
        "New entrants, substitutes and faster product cycles.",
        "competition",
        "competitive",
        "new technologies",
        direction="-",
        category="competition",
    ),
    P(
        "Customer demand and spending cycles",
        "Customers' budgets, inventory and capex cycles.",
        "demand",
        "customer spending",
        direction="mixed",
        category="demand",
    ),
    P(
        "Cybersecurity",
        "Breaches and system failures.",
        "cyber",
        "breach",
        direction="-",
        category="operations",
    ),
    P(
        "Climate, energy and power",
        "Climate rules, energy cost and power availability.",
        "climate",
        "energy",
        "power",
        direction="-",
        category="environment",
    ),
)

INTERNAL_SCAN: tuple[PackItem, ...] = (
    P(
        "Customer concentration",
        "A few customers make up a large share of revenue.",
        "accounted for",
        "% of total revenue",
        "% of revenue",
        category="customers",
    ),
    P(
        "Supply and capacity commitments",
        "Committed purchases and capacity to meet demand.",
        "purchase obligations",
        "capacity",
        "supply agreements",
        category="operations",
    ),
    P(
        "Strategy and product roadmap",
        "Where management is taking the business.",
        "our strategy",
        "roadmap",
        "we plan to",
        category="strategy",
    ),
    P(
        "Management and key personnel",
        "Leadership, succession and talent.",
        "key personnel",
        "succession",
        "key employees",
        category="management",
    ),
    P(
        "Capital allocation",
        "Buybacks, dividends and acquisitions.",
        "repurchase",
        "dividend",
        "acquisition",
        category="capital allocation",
    ),
    P(
        "Research and development",
        "Investment in products and technology.",
        "research and development",
        category="innovation",
    ),
    P(
        "Governance and ownership",
        "Control, voting rights and related parties.",
        "dual class",
        "controlled company",
        "related part",
        category="governance",
    ),
)


def pack_for_sic(sic: str) -> Pack:
    sic = (sic or "").strip()
    for pack in PACKS:
        if any(sic.startswith(p) for p in pack.sic_prefixes):
            return pack
    return GENERIC


def pack_by_id(pack_id: str) -> Pack:
    return next((p for p in (*PACKS, GENERIC) if p.pack_id == pack_id), GENERIC)


__all__ = [
    "EXTERNAL_SCAN",
    "GENERIC",
    "INTERNAL_SCAN",
    "PACKS",
    "Pack",
    "PackItem",
    "pack_by_id",
    "pack_for_sic",
]
