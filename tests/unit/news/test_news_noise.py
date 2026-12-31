"""What stays out of the badge: routine holdings of institutions, small or pre-arranged insider sales.
Every signal is read from the filing or from SEC's share count; nothing is decided by a holder's name."""

# ruff: noqa: E501 - fixture text is kept as the documents write it

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from erw.ingest import news_events as ne
from erw.services import news
from erw.services import news_summary as ns
from tests.unit.news.helpers import CIK, SHARES_KEY, FakeSec, form4, schedule13, shares_outstanding, sub

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
F4 = "xslF345X06/f4.xml"
G = "xslSCHEDULE_13G_X02/primary_doc.xml"


@pytest.fixture
def sec(tmp_path):
    return FakeSec(tmp_path)


def check(session_factory, sec, rows, docs, shares: float | None = 600e6, now=NOW):
    sec.subs[CIK] = sub(rows)
    sec.docs = docs
    if shares is not None:
        sec.json[SHARES_KEY] = shares_outstanding(shares)
    if not news.tracked(session_factory):
        news.watch_add(session_factory, "ACME", sec)
    news.check_company(session_factory, news.tracked(session_factory)[0], sec, None, now=now)
    return {
        i.accession if i.kind != "insider_cluster" else "cluster": i
        for i in news.items(session_factory, routine=True)
    }


def f4_row(n: int, filed: str) -> dict:
    return {"form": "4", "filed": filed, "acc": f"0000012345-26-0001{n:02d}", "primary": F4}


# ------------------------------------------------------------------ insider trades: size
def test_thresholds_scale_with_the_company_between_a_floor_and_a_cap():
    assert ne.insider_thresholds(None) == (100_000, 1_000_000)
    assert ne.insider_thresholds(2e9) == (100_000, 1_000_000)  # a small company: the floors
    assert ne.insider_thresholds(60e9) == (600_000, 6_000_000)
    assert ne.insider_thresholds(4e12) == (1_000_000, 25_000_000)  # the caps


def test_a_sale_is_ranked_against_the_companys_market_value():
    sale = ne.insider_filing(form4("S", 20000, 100.0))  # $2.0 million
    assert sale.rank(2e9) == ne.MAJOR and sale.rank(60e9) == ne.NOTABLE
    big = ne.insider_filing(form4("S", 80000, 100.0))  # $8.0 million
    assert big.rank(60e9) == ne.MAJOR
    assert ne.insider_filing(form4("S", 500, 100.0)).rank(2e9) == ne.ROUTINE


def test_selling_half_of_the_holding_is_major_whatever_the_companys_size():
    half = ne.insider_filing(form4("S", 20000, 100.0, held=15000))
    assert half.sold_share == pytest.approx(20000 / 35000) and half.rank(60e9) == ne.MAJOR
    assert "57% of the shares held" in " ".join(ne.insider_lines(half))


def test_purchases_by_officers_count_from_a_lower_size_than_sales():
    buy = ne.insider_filing(form4("P", 7000, 100.0))  # $700,000
    assert buy.rank(60e9) == ne.MAJOR  # above 0.001% of $60 billion
    assert ne.insider_filing(form4("S", 7000, 100.0)).rank(60e9) == ne.ROUTINE  # the same size, sold
    small = ne.insider_filing(form4("P", 2000, 100.0))  # $200,000
    assert small.rank(60e9) == ne.NOTABLE and small.rank(2e9) == ne.MAJOR
    # a 10% owner who is not an officer or director is an investor: the sale threshold applies
    holder = ne.insider_filing(form4("P", 7000, 100.0, officer=False))
    assert not holder.insider and holder.rank(60e9) == ne.NOTABLE
    assert ne.insider_filing(form4("P", 70000, 100.0, officer=False)).rank(60e9) == ne.MAJOR


def test_plan_sales_and_sales_on_an_option_exercise_are_routine_at_any_size():
    plan = ne.insider_filing(form4("S", 500000, 100.0, plan=True))
    assert plan.rank(2e9) == ne.ROUTINE and plan.listed
    exercise = ne.insider_filing(form4("S", 500000, 100.0, exercised=500000))
    assert exercise.exercise_sale and exercise.rank(2e9) == ne.ROUTINE
    assert "on exercising options" in ne.insider_headline(exercise)
    # selling more than was exercised that day is the insider's own decision for the rest
    more = ne.insider_filing(form4("S", 500000, 100.0, exercised=100000))
    assert not more.exercise_sale and more.rank(2e9) == ne.MAJOR
    # a plan does not make a purchase routine
    assert ne.insider_filing(form4("P", 7000, 100.0, plan=True)).rank(60e9) == ne.MAJOR


def test_a_trade_is_sized_from_secs_share_count_and_the_item_says_how(session_factory, sec):
    rows = [f4_row(1, "2026-11-25"), f4_row(2, "2026-11-26"), f4_row(3, "2026-11-27")]
    docs = {
        "0000012345-26-000101/f4.xml": form4("S", 20000, 100.0),  # $2.0m of a $60bn company
        "0000012345-26-000102/f4.xml": form4("S", 80000, 100.0, owner="ROE RICHARD"),  # $8.0m
        "0000012345-26-000103/f4.xml": form4("S", 90000, 100.0, owner="POE PAT", plan=True),
    }
    got = check(session_factory, sec, rows, docs)
    assert got["0000012345-26-000101"].importance == ne.NOTABLE
    assert got["0000012345-26-000102"].importance == ne.MAJOR
    assert got["0000012345-26-000103"].importance == ne.ROUTINE  # still listed under the switch
    assert news.unread_count(session_factory) == 1
    said = " ".join(got["0000012345-26-000102"].summary["sentences"])
    assert (
        "counts as large from $6.0 million" in said and "600,000,000 shares outstanding at 2026-10-20" in said
    )
    assert got["0000012345-26-000102"].detail["label"] == "Large insider sale"
    assert got["0000012345-26-000101"].detail["label"] == "Insider sale"


def test_when_the_share_count_cannot_be_read_the_fixed_threshold_is_used_and_said(session_factory, sec):
    rows = [f4_row(1, "2026-11-25")]
    docs = {"0000012345-26-000101/f4.xml": form4("S", 20000, 100.0)}
    got = check(session_factory, sec, rows, docs, shares=None)  # EDGAR has no such data
    item = got["0000012345-26-000101"]
    assert item.importance == ne.MAJOR  # $2.0m against the fixed $1m: shown, not hidden on a guess
    said = " ".join(item.summary["sentences"])
    assert "could not be sized against the company" in said and "market value is about" not in said
    with session_factory() as s:
        notes = " ".join(s.get(news.NewsCompanyRow, "ACME").notes)
    assert "ranked against fixed dollar thresholds" in notes
    # several share classes: SEC gives no single count
    assert news.CompanySize(sec, CIK).market_value(100.0) is None
    sec.json[SHARES_KEY] = {"units": {}}
    size = news.CompanySize(sec, CIK)
    assert size.market_value(100.0) is None and "several share classes" in size.why


# ------------------------------------------------------------------ clusters
def test_three_insiders_selling_within_two_weeks_are_one_major_item(session_factory, sec):
    rows = [
        f4_row(1, "2026-11-10"),
        f4_row(2, "2026-11-17"),
        f4_row(3, "2026-11-23"),
        f4_row(4, "2026-11-24"),
    ]
    docs = {
        "0000012345-26-000101/f4.xml": form4("S", 20000, 100.0, owner="DOE JANE", date="2026-11-09"),
        "0000012345-26-000102/f4.xml": form4("S", 25000, 100.0, owner="ROE RICHARD", date="2026-11-16"),
        "0000012345-26-000103/f4.xml": form4("S", 30000, 100.0, owner="POE PAT", date="2026-11-20"),
        "0000012345-26-000104/f4.xml": form4(
            "S", 90000, 100.0, owner="LOW LEE", date="2026-11-20", plan=True
        ),
    }
    got = check(session_factory, sec, rows, docs)
    cluster = got["cluster"]
    assert (
        cluster.importance == ne.MAJOR
        and cluster.headline == "3 insiders sold $7.5 million of shares within 11 days"
    )
    assert (
        cluster.event_date == "2026-11-23" and len(cluster.detail["members"]) == 3
    )  # the plan sale is not one
    assert all(got[f"0000012345-26-00010{n}"].importance == ne.NOTABLE for n in (1, 2, 3))
    assert news.unread_count(session_factory) == 1
    assert (
        "Doe Jane" in cluster.summary["sentences"][0]
        and "Counted together" in cluster.summary["sentences"][-1]
    )


def test_a_cluster_forms_when_the_third_insider_arrives_in_a_later_check(session_factory, sec):
    docs = {
        "0000012345-26-000101/f4.xml": form4("P", 400, 100.0, owner="DOE JANE", date="2026-11-09"),
        "0000012345-26-000102/f4.xml": form4("P", 500, 100.0, owner="ROE RICHARD", date="2026-11-12"),
        "0000012345-26-000103/f4.xml": form4("P", 600, 100.0, owner="POE PAT", date="2026-11-18"),
    }
    rows = [f4_row(1, "2026-11-10"), f4_row(2, "2026-11-13")]
    first = check(session_factory, sec, rows, docs, now=datetime(2026, 11, 14, tzinfo=UTC))
    assert "cluster" not in first and news.unread_count(session_factory) == 0  # $40,000 and $50,000: routine
    got = check(
        session_factory, sec, [*rows, f4_row(3, "2026-11-19")], docs, now=datetime(2026, 11, 20, tzinfo=UTC)
    )
    assert got["cluster"].headline == "3 insiders bought $150,000 of shares within 9 days"
    assert news.unread_count(session_factory) == 1


def test_the_same_insider_three_times_or_trades_far_apart_are_no_cluster():
    def t(owner, date, buying=False):
        return ne.Trade(f"{owner}{date}", owner, date, buying, 2e6)

    assert ne.clusters([t("A", "2026-11-01"), t("A", "2026-11-02"), t("B", "2026-11-03")]) == []
    assert ne.clusters([t("A", "2026-11-01"), t("B", "2026-11-10"), t("C", "2026-11-20")]) == []
    assert ne.clusters([t("A", "2026-11-01"), t("B", "2026-11-02"), t("C", "2026-11-03", buying=True)]) == []
    (one,) = ne.clusters([t("A", "2026-11-01"), t("B", "2026-11-10"), t("C", "2026-11-15")])
    assert [x.owner for x in one] == ["A", "B", "C"]


# ------------------------------------------------------------------ Schedule 13D / 13G
def g_row(n: int, filed: str, form: str = "SCHEDULE 13G") -> dict:
    return {"form": form, "filed": filed, "acc": f"00000999{n:02d}-26-000001", "primary": G}


def test_a_new_13g_is_major_only_when_it_is_not_an_institutions_routine_holding(session_factory, sec):
    rows = [
        g_row(1, "2026-11-24"),
        g_row(2, "2026-11-25"),
        g_row(3, "2026-11-26"),
        g_row(4, "2026-11-27"),
        g_row(5, "2026-11-28", "SCHEDULE 13D"),
    ]
    docs = {
        "0000099901-26-000001/primary_doc.xml": schedule13(
            holder="Index Advisers Inc", rule="b", filer="0000099901"
        ),
        "0000099902-26-000001/primary_doc.xml": schedule13(
            holder="Family Holdings LLC", rule="c", filer="0000099902"
        ),
        "0000099903-26-000001/primary_doc.xml": schedule13(
            holder="Founder Trust", rule="d", filer="0000099903"
        ),
        "0000099904-26-000001/primary_doc.xml": schedule13(
            holder="Quiet Partners", rule="", filer="0000099904"
        ),
        "0000099905-26-000001/primary_doc.xml": schedule13(
            holder="Activist Capital LP", rule="", filer="0000099905"
        ),
    }
    got = check(session_factory, sec, rows, docs)
    rank = {i.headline.split(" filed")[0]: i.importance for i in got.values()}
    assert rank == {
        "Index Advisers Inc": ne.NOTABLE,  # Rule 13d-1(b)
        "Family Holdings LLC": ne.MAJOR,  # Rule 13d-1(c): a new holder that is not an institution
        "Founder Trust": ne.NOTABLE,  # Rule 13d-1(d)
        "Quiet Partners": ne.MAJOR,  # the filing does not say: not assumed to be routine
        "Activist Capital LP": ne.MAJOR,  # a 13D
    }
    index = got["0000099901-26-000001"]
    assert "Rule 13d-1(b)" in " ".join(index.summary["sentences"]) and "passive holding" in index.headline
    assert "does not say under which paragraph" in " ".join(got["0000099904-26-000001"].summary["sentences"])
    assert news.unread_count(session_factory) == 3


def test_an_amendment_is_routine_unless_the_stake_moved_two_points(session_factory, sec):
    rows = [g_row(1, "2026-11-10"), g_row(2, "2026-11-10")]
    docs = {
        "0000099901-26-000001/primary_doc.xml": schedule13(
            holder="Index Advisers Inc", pct="6.3", rule="b", filer="0000099901"
        ),
        "0000099902-26-000001/primary_doc.xml": schedule13(
            holder="Family Holdings LLC", pct="6.0", rule="c", filer="0000099902"
        ),
    }
    check(session_factory, sec, rows, docs)
    news.mark_read(session_factory, [i.item_id for i in news.items(session_factory, routine=True)])
    later = [
        {"form": "SCHEDULE 13G/A", "filed": "2026-12-20", "acc": "0000099901-26-000002", "primary": G},
        {"form": "SCHEDULE 13G/A", "filed": "2026-12-21", "acc": "0000099902-26-000002", "primary": G},
        {"form": "SCHEDULE 13G/A", "filed": "2026-12-22", "acc": "0000099903-26-000002", "primary": G},
    ]
    docs |= {
        "0000099901-26-000002/primary_doc.xml": schedule13(
            holder="Index Advisers Inc", pct="6.9", rule="b", filer="0000099901"
        ),
        "0000099902-26-000002/primary_doc.xml": schedule13(
            holder="Family Holdings LLC", pct="9.5", rule="c", filer="0000099902"
        ),
        "0000099903-26-000002/primary_doc.xml": schedule13(
            holder="Never Seen LP", pct="8.0", rule="b", filer="0000099903"
        ),
    }
    got = check(session_factory, sec, [*later, *rows], docs, now=NOW + timedelta(days=22))
    small, large, unknown = (got[f"000009990{n}-26-000002"] for n in (1, 2, 3))
    assert small.importance == ne.ROUTINE and small.headline.endswith("6.9% of the class (was 6.3%)")
    assert large.importance == ne.MAJOR and large.detail["label"] == "Large change in a holder's stake"
    assert unknown.importance == ne.ROUTINE and "(was" not in unknown.headline
    assert "is not known to this check" in " ".join(unknown.summary["sentences"])  # no change is claimed
    assert news.unread_count(session_factory) == 1


def test_items_ranked_by_the_earlier_rules_are_read_again_once(session_factory, sec):
    rows = [g_row(1, "2026-11-10"), f4_row(1, "2026-11-12")]
    docs = {
        "0000099901-26-000001/primary_doc.xml": schedule13(
            holder="Index Advisers Inc", rule="b", filer="0000099901"
        ),
        "0000012345-26-000101/f4.xml": form4("S", 20000, 100.0),
    }
    check(session_factory, sec, rows, docs)
    with session_factory.begin() as s:  # as the first version stored them: both major
        for row in s.scalars(news.select(news.NewsItemRow)):
            row.importance, row.detail = ne.MAJOR, {k: v for k, v in row.detail.items() if k != "rules"}
            row.read_at = None
    assert news.unread_count(session_factory) == 2
    check(session_factory, sec, rows, docs, now=NOW + timedelta(days=20))  # the window alone would not reach
    assert news.unread_count(session_factory) == 0
    assert {i.importance for i in news.items(session_factory, routine=True)} == {ne.NOTABLE}
    with session_factory() as s:
        assert s.get(news.NewsCompanyRow, "ACME").since == "2026-11-10"


# ------------------------------------------------------------------ summaries
def test_the_tail_of_a_sentence_cut_at_a_number_is_not_quoted():
    text = (
        "Advanced the company's interest in the northern project from 26.\n\n"
        "34% and Rovuma, Mozambique to 50%, where we are already the operator of the upstream.\n\n"
        "Revenue for the quarter rose 9% to $4.2 billion on higher volumes."
    )
    got = ns.sentences(text)
    assert not any(s.startswith("34%") for s in got) and any(s.startswith("Revenue") for s in got)
    assert ns.sentences("Three of the four segments grew revenue in the quarter, led by services.")
