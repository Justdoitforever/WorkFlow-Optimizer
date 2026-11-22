"""The sector modules of the industry library, each on a made-up company of that kind: its SIC code gives
the module to every reader, a broker's rows get the sector's keys, its segments match, and another
sector's measure is left out."""

from __future__ import annotations

import pytest

from erw.agents import stage2_packs as packs
from erw.ingest import industry_library as lib
from erw.ingest import kpi_templates as kt
from erw.ingest import kpi_vocab as kv
from erw.services import industry_fit as fit

# module, a SIC code of the sector, a segment name, broker row labels -> keys
SECTORS = [
    (
        "airlines",
        "4512",
        "Passenger Airline",
        {
            "Load factor": "kpi.load_factor",
            "CASM-ex": "kpi.casm_ex_fuel",
            "TRASM": "kpi.rasm",
            "Available seat miles": "kpi.asm",
        },
    ),
    (
        "transport_logistics",
        "4011",
        "Rail Freight",
        {
            "Operating ratio": "kpi.operating_ratio",
            "Revenue carloads": "kpi.carloads",
            "Revenue per carload": "kpi.revenue_per_unit",
        },
    ),
    (
        "utilities",
        "4911",
        "Electric Utility",
        {
            "Rate base": "kpi.rate_base",
            "Allowed ROE": "kpi.allowed_roe",
            "Retail sales volume": "kpi.electric_sales_volume",
        },
    ),
    (
        "telecom",
        "4813",
        "Wireless Mobility",
        {
            "Postpaid phone net adds": "kpi.postpaid_phone_net_adds",
            "Postpaid phone churn": "kpi.churn",
            "Postpaid phone ARPU": "kpi.arpu",
        },
    ),
    (
        "media_entertainment",
        "7812",
        "Streaming Entertainment",
        {
            "Paid streaming memberships": "kpi.paid_subscribers",
            "Theme park attendance": "kpi.park_attendance",
            "Content spend": "kpi.content_spend",
        },
    ),
    (
        "restaurants",
        "5812",
        "Company-Operated Restaurants",
        {
            "Same-store sales": "kpi.comparable_sales",
            "Net new units": "kpi.store_count",
            "System-wide sales": "kpi.system_sales",
            "AUV": "kpi.average_unit_volume",
        },
    ),
    (
        "managed_care",
        "6324",
        "Health Benefits",
        {
            "Medical care ratio": "kpi.loss_ratio",
            "Medical membership": "kpi.medical_membership",
            "Days claims payable": "kpi.days_claims_payable",
        },
    ),
    (
        "healthcare_services",
        "8062",
        "Hospital Operations",
        {
            "Same facility admissions": "kpi.admissions",
            "Revenue per equivalent admission": "kpi.revenue_per_admission",
        },
    ),
    (
        "payments",
        "6099",
        "Merchant Solutions",
        {
            "Payments volume": "kpi.payment_volume",
            "Processed transactions": "kpi.processed_transactions",
            "Take rate": "kpi.take_rate",
        },
    ),
    (
        "asset_managers",
        "6282",
        "Private Equity and Credit Funds",
        {
            "Assets under management": "kpi.aum",
            "Long-term net flows": "kpi.net_flows",
            "Fee-earning AUM": "kpi.fee_earning_aum",
        },
    ),
    (
        "industrials",
        "3531",
        "Construction Industries Machinery",
        {
            "Backlog": "kpi.backlog",
            "Order intake": "kpi.orders",
            "Organic sales growth": "kpi.organic_sales",
            "Book-to-bill": "kpi.book_to_bill",
        },
    ),
    (
        "consumer_staples",
        "2086",
        "Beverages and Snacks",
        {
            "Organic sales growth": "kpi.organic_sales",
            "Price/mix": "kpi.price_mix",
            "Organic volume": "kpi.organic_volume",
            "Market share": "kpi.market_share",
        },
    ),
]
IDS = [s[0] for s in SECTORS]


@pytest.mark.parametrize(("module", "sic", "segment", "rows"), SECTORS, ids=IDS)
def test_sector(module, sic, segment, rows):
    mod = lib.module_by_id(module)
    assert mod is not None and mod.pack is not None and mod.measures and mod.segment_words
    # one industry for the Stage 2 pack, the document reader's template and the filter
    assert lib.module_for_sic(sic) is mod
    pack = packs.pack_for_sic(sic)
    assert pack.pack_id == module and pack.revenue_drivers and pack.cost_drivers and len(pack.kpis) >= 3
    assert all(k.definition and k.why for k in pack.kpis) and len(pack.sample_peers) >= 5
    tpl = kt.template_for_sic(sic)
    assert tpl is not None and tpl.id == module
    assert kv.industry_of({"industry_sic": f"{sic} SOMETHING"}) == module
    # a broker's row labels get the sector's keys, and those measures apply to the sector
    for label, key in rows.items():
        got = tpl.match(label)
        assert got is not None and got.key == key, f"{label}: {got.key if got else None}"
        assert kv.applies(key, module, brokers=1).applies, key
    # a segment of this kind is matched to the module by its name, without the SIC code
    result = fit.fit([fit.Segment(segment, 100, 1.0, source="filing")], sic="")
    assert result.modules[0].module_id == module, result.modules[0].why


def test_another_sectors_measure_is_left_out():
    assert not kv.applies("kpi.load_factor", "banks", brokers=2).applies
    assert not kv.applies("kpi.rate_base", "restaurants", brokers=2).applies
    assert not kv.applies("kpi.net_interest_margin", "airlines", brokers=2).applies
    assert "Airlines" in kv.applies("kpi.load_factor", "banks", brokers=2).reason
    # measures several sectors share belong to each of them
    assert kv.applies("kpi.organic_sales", "industrials", brokers=1).applies
    assert kv.applies("kpi.organic_sales", "consumer_staples", brokers=1).applies
    assert kv.applies("kpi.comparable_sales", "restaurants", brokers=1).applies
    assert kv.applies("kpi.comparable_sales", "retail", brokers=1).applies


def test_everyday_words_did_not_become_measures():
    """The new sectors' wordings must not turn ordinary labels into a sector's KPI for every company."""
    for label in ("Volume", "Orders", "Attendance", "Pricing", "Yield", "Capacity", "Membership", "Content"):
        fam = kv.family_of(label)
        assert fam is None or kv.ANY in fam.industries or fam.key in ("kpi.backlog",), f"{label} -> {fam}"


def test_insurers_have_a_stage_2_pack_now():
    pack = packs.pack_for_sic("6331")
    assert pack.pack_id == "insurance" and {k.name for k in pack.kpis} >= {"Combined ratio"}
    assert kt.template_for_sic("6331").match("Combined ratio").key == "kpi.combined_ratio"  # type: ignore[union-attr]
