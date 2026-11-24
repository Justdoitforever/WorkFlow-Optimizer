# ruff: noqa: E501
"""Document profiles (note type, subject company, related/unrelated), duplicates, overrides, broker history
and industry fit. Synthetic text only (made-up companies)."""

from __future__ import annotations

from datetime import date

import pytest

from erw.ingest import doc_profile as dp
from erw.ingest import kpi_vocab as kv
from erw.ingest.pdf_pages import read_text
from erw.ingest.research_extract import extract, general_kpis
from erw.services import research_docs as docs


def _pages(text: str) -> list[str]:
    return [p.text for p in read_text(text).pages]


# ------------------------------------------------------------------ note types
@pytest.mark.parametrize(
    ("head", "kind"),
    [
        ("Widget Corp (WDGT)\nInitiating Coverage at Overweight\nPT $120", "initiation"),
        ("Widget Corp (WDGT)\nUpgrade to Buy from Neutral; PT to $130", "rating_change"),
        ("Widget Corp (WDGT)\nDowngrade: growth is slowing", "rating_change"),
        ("Widget Corp (WDGT)\nRead-through from Gizmo's results", "read_through"),
        ("Widget Corp (WDGT)\nKey takeaways from our bus tour", "conference_takeaways"),
        ("Widget Corp (WDGT)\nQ3 preview: what to watch", "earnings_preview"),
        ("Widget Corp (WDGT)\n3Q26 results review: beat and raise", "earnings_review"),
        ("Widget Corp (WDGT)\nThe secular upgrade trend remains intact", "company_update"),
    ],
)
def test_note_types(head, kind):
    assert dp.note_type(_pages(head + "\nRating: Buy"), "broker_report")[0] == kind


def test_weight_falls_with_age_and_type():
    today = date(2026, 11, 20)
    fresh = dp.weight("rating_change", "2026-11-01", today)
    old = dp.weight("rating_change", "2026-03-01", today)
    read = dp.weight("read_through", "2026-11-01", today)
    assert fresh > old and fresh > read


# ------------------------------------------------------------------ whom a document is about
def test_subject_and_relation():
    own = _pages("Widget Corp (WDGT US)\nReiterate Buy; PT $120\nWidget grew 10%.")
    rel, _, why, _ = dp.relation(own, "Widget Corp", "WDGT", dp.subjects(own))
    assert rel == "own" and "Widget (WDGT US)" in why

    other = _pages(
        "Gizmo Inc (GZMO)\nRaise PT to $50\nGizmo buys parts from Widget Corp, a key supplier.\n"
        "Widget Corp supply is tight."
    )
    rel, kind, why, n = dp.relation(other, "Widget Corp", "WDGT", dp.subjects(other))
    assert (rel, kind) == ("related", "supplier") and n == 2 and "Gizmo" in why

    none = _pages("Gizmo Inc (GZMO)\nRaise PT to $50\nGizmo had a good quarter.")
    rel, _, why, _ = dp.relation(none, "Widget Corp", "WDGT", dp.subjects(none))
    assert rel == "unrelated" and "not mentioned" in why


def test_ticker_in_capitals_only():
    pat = dp.company_pattern("", "ON")
    assert pat.search("ON Semi (ON) rose") and not pat.search("we focus on margins")


# ------------------------------------------------------------------ store: duplicates, overrides, status
NOTE = (
    "XYZ Securities\nWidget Corp (WDGT)  12 September 2026\nRating: Overweight\nWe raise our PT to $120 from $110.\n"
    + ("Widget Corp sells widgets to many customers across many regions every quarter. " * 20)
)
GIZMO = (
    "XYZ Securities\nGizmo Inc (GZMO)  1 October 2026\nRating: Buy\nPT $50.\nGizmo had a good quarter with strong demand. "
    * 3
)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    return tmp_path


def test_duplicates_are_stored_once_and_linked(store):
    first = docs.add_document("r", "xyz note.txt", NOTE.encode(), company="Widget Corp", ticker="WDGT")
    same = docs.add_document("r", "copy.txt", NOTE.encode(), company="Widget Corp", ticker="WDGT")
    near = docs.add_document(
        "r", "resaved.txt", (NOTE + "\nPage 1 of 1").encode(), company="Widget Corp", ticker="WDGT"
    )
    assert same["duplicate"] and same["duplicate_of"] == first["doc_id"]
    assert near["duplicate"] and near["duplicate_of"] == first["doc_id"] and near["similarity"] >= 0.9
    (rec,) = docs.documents("r")
    assert [a["filename"] for a in rec["aliases"]] == ["copy.txt", "resaved.txt"]


def test_unrelated_documents_are_left_out_and_can_be_included(store):
    docs.add_document("r", "xyz note.txt", NOTE.encode(), company="Widget Corp", ticker="WDGT")
    giz = docs.add_document("r", "gizmo.txt", GIZMO.encode(), company="Widget Corp", ticker="WDGT")
    assert docs.status(giz)[0] == "excluded" and "not mentioned" in docs.status(giz)[1]
    assert len(docs.broker_views("r")) == 1
    assert len(docs.user_docs("r")) == 1
    docs.set_include("r", giz["doc_id"], True)
    assert docs.status(docs.documents("r")[1]) == (
        "used",
        "included by you (about Gizmo (GZMO); Widget Corp is not mentioned)",
    )
    assert len(docs.user_docs("r")) == 2
    # Gizmo's own rating and target are still not read as Widget's (only sentences naming Widget count)
    assert len(docs.broker_views("r")) == 1
    docs.set_include("r", giz["doc_id"], None)
    assert len(docs.user_docs("r")) == 1


def test_broker_history_and_staleness(store):
    docs.add_document("r", "xyz 1.txt", NOTE.encode(), company="Widget Corp", ticker="WDGT")
    second = (
        "XYZ Securities\nWidget Corp (WDGT)  2 November 2026\nUpgrade to Buy from Hold\n"
        "Rating: Buy\nPT $130.\nWidget Corp margins improve again this year."
    )
    docs.add_document("r", "xyz 2.txt", second.encode(), company="Widget Corp", ticker="WDGT")
    call = (
        "Widget Corp Q3 2026 Earnings Call\nCompany Participants\nOperator: Welcome.\n"
        "Widget Corp revenue grew. Widget Corp Widget Corp Widget Corp Widget Corp."
    )
    docs.add_document(
        "r", "call.txt", call.encode(), company="Widget Corp", ticker="WDGT", report_date="2026-10-20"
    )
    (hist,) = docs.broker_history("r").values()
    assert [(h["rating"], h["price_target"]) for h in hist] == [("Overweight", 120), ("Buy", 130)]
    assert hist[1]["rating_action"] == "upgrade" and hist[1]["prior_rating"] == "Hold"
    assert (
        hist[1]["prior_price_target"] == 120 and hist[1]["prior_inferred"] and hist[1]["pt_action"] == "raise"
    )
    views = {v["report_date"]: v for v in docs.broker_views("r", today=date(2026, 11, 20))}
    assert views["2026-09-12"]["stale"] and "earnings call" in views["2026-09-12"]["stale_reason"]
    assert not views["2026-11-02"]["stale"] and len(views["2026-11-02"]["history"]) == 2
    _, chip_views = docs.broker_estimates("WDGT", "r")
    assert {"note_type", "weight", "stale", "history"} <= set(chip_views[0])


# ------------------------------------------------------------------ any industry: KPIs and fit
@pytest.mark.parametrize(
    ("sentence", "metric", "value"),
    [
        ("Comparable sales grew 4.2% in the quarter.", "kpi.comparable_sales_growth", 0.042),
        ("Net interest margin was 3.12% this quarter.", "kpi.net_interest_margin", 0.0312),
        ("Paid memberships reached 301.6 million.", "kpi.paid_subscribers", 301_600_000),
        ("Occupancy was 96.1% at quarter end.", "kpi.occupancy", 0.961),
        ("Load factor was 84.5%, a record.", "kpi.load_factor", 0.845),
    ],
)
def testgeneral_kpis_from_calls(sentence, metric, value):
    got = {s.metric: s.value for s in general_kpis(sentence, "Q3 FY2026", 1)}
    assert got[metric] == pytest.approx(value)


def test_calls_skip_standard_lines_and_noise():
    s = "Revenue was $5.9 billion, our buyback of $2 billion was completed and we expect growth of 10%."
    assert general_kpis(s, "Q3 FY2026", 1) == []


def test_canonical_names():
    assert kv.canonical("Same-store sales") == kv.canonical("Comps") == "kpi.comparable_sales"
    assert kv.canonical("AI-first ARR") == "kpi.ai_first_arr"  # a sub-measure keeps its name
    assert kv.canonical("SG&A").startswith("fin.") and kv.canonical("Share price") == ""


def test_industry_fit():
    assert not kv.applies("kpi.arr", "banks").applies
    assert "Software" in kv.applies("kpi.arr", "banks").reason
    assert kv.applies("kpi.arr", "software_saas").applies
    assert kv.applies("kpi.arr", "banks", company_reports=True).applies
    assert not kv.applies("fin.loans", "software_saas").applies
    assert kv.applies("kpi.rpo", "banks").applies  # any industry
    assert kv.applies("kpi.pallet_turns", "", brokers=1).applies
    assert not kv.applies("kpi.pallet_turns", "").applies
    assert kv.industry_of({"business_map": {"industry_sic": "6022 STATE COMMERCIAL BANKS"}}) == "banks"
    assert kv.industry_of({"industry_pack_id": "retail"}) == "retail"


TABLE_NOTE = "\n".join(
    [
        "XYZ Securities Equity Research",
        "Shopco Inc (SHOP)  12 September 2026",
        "Rating: Buy",
        "PT $80.",
        "",
        "Key Metrics (FYE Jan)  $ in millions",
        "                         FY25A     FY26E     FY27E",
        "Revenue                  1,000     1,100     1,210",
        "Comparable sales growth   3.0%      3.5%      4.0%",
        "Store count               500       520       540",
        "Total ARR                 10        12        14",
        "",
        "Analyst Certification",
    ]
)


def test_broker_table_lines_for_any_industry_and_fit(store):
    ex = extract(read_text(TABLE_NOTE).pages, "x.txt", "Shopco Inc", "SHOP")
    own = {v.metric for v in ex.values if v.role == "own"}
    assert {"kpi.comparable_sales_growth", "kpi.store_count", "kpi.arr"} <= own
    docs.add_document("r", "shop.txt", TABLE_NOTE.encode(), company="Shopco Inc", ticker="SHOP")
    lines = {line["metric"] for line in docs.forecast_lines("r", industry="retail")}
    assert {"kpi.comparable_sales_growth", "kpi.store_count"} <= lines
    assert "kpi.arr" not in lines  # a software measure in a retailer's table: left out
    out = {m["metric"]: m["reason"] for m in docs.excluded_measures("r", "retail")}
    assert "Software" in out["kpi.arr"]
    # shown to the analyst by the name the document uses, never the internal key (dress rehearsal 2)
    label = next(m["label"] for m in docs.excluded_measures("r", "retail") if m["metric"] == "kpi.arr")
    assert label and "kpi." not in label and "_" not in label
    assert docs.measure_name("fin.crowdstrike_holdings_inc_ow") == "Crowdstrike holdings inc ow"
    assert "kpi.arr" in {line["metric"] for line in docs.forecast_lines("r")}  # no industry: no filter


def test_returns_on_capital_are_percentages_not_dollars():
    """Dress rehearsal 2, gap 10: a broker's ROE row was read in $ millions."""
    from erw.ingest.research_extract import unit_from_label

    for label in ("ROE", "RoE (adj.)", "ROTCE", "ROIC", "Return on equity", "ROA", "ROTE"):
        assert unit_from_label(label) == "pct", label
    for label in ("Revenue", "Robots shipped", "Royalty income"):
        assert unit_from_label(label) != "pct", label
