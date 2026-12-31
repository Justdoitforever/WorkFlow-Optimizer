"""The news check: what is stored, catch-up after downtime, de-duplication and every failure path.

EDGAR is :class:`tests.unit.news.helpers.FakeSec`; the investor-relations reader is a stub. A source that
cannot be read must store a failed check (or an item without a summary) and never a statement that
there is no news."""

# ruff: noqa: E501 - fixture text is kept as the documents write it

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from erw.db.tables import ResearchRunRow
from erw.ingest import ir_news
from erw.ingest import news_events as ne
from erw.services import news
from tests.unit.news.helpers import (
    CIK,
    OTHER_CIK,
    RELEASE,
    FakeSec,
    KeywordTone,
    form4,
    index_html,
    schedule13,
    sub,
)

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
ACC_8K = "0000012345-26-000010"
ROWS = [
    {"form": "8-K", "filed": "2026-10-20", "acc": ACC_8K, "items": "2.02,9.01", "primary": "acme-8k.htm"},
    {
        "form": "10-Q",
        "filed": "2026-10-28",
        "acc": "0000012345-26-000011",
        "primary": "q.htm",
        "report": "2026-09-30",
    },
    {"form": "424B2", "filed": "2026-11-03", "acc": "0000012345-26-000012"},
    {"form": "144", "filed": "2026-11-04", "acc": "0000012345-26-000013"},
    {"form": "4", "filed": "2026-11-05", "acc": "0000012345-26-000014", "primary": "xslF345X06/f4.xml"},
    {"form": "4", "filed": "2026-11-06", "acc": "0000012345-26-000015", "primary": "xslF345X06/f4.xml"},
    {
        "form": "SCHEDULE 13G",
        "filed": "2026-11-10",
        "acc": "0000099999-26-000001",
        "primary": "xslSCHEDULE_13G_X02/primary_doc.xml",
    },
    {
        "form": "SCHEDULE 13G",
        "filed": "2026-11-11",
        "acc": "0000012345-26-000016",
        "primary": "xslSCHEDULE_13G_X02/primary_doc.xml",
    },
    {
        "form": "8-K",
        "filed": "2026-11-17",
        "acc": "0000012345-26-000017",
        "items": "5.02",
        "primary": "cfo-8k.htm",
    },
]
DOCS = {
    f"{ACC_8K}/acme-8k.htm": "<p>Item 2.02 Results of Operations</p><p>On October 20, 2026 Acme Corp issued a press release announcing its results, furnished as Exhibit 99.1.</p><p>Item 9.01 Exhibits</p>",
    f"{ACC_8K}/{ACC_8K}-index.htm": index_html(("EX-99.1", "ex991.htm")),
    f"{ACC_8K}/ex991.htm": RELEASE,
    "0000012345-26-000014/f4.xml": form4("S", 20000, 100.0),  # a $2.0 million sale: major
    "0000012345-26-000015/f4.xml": form4("S", 300, 100.0),  # $30,000: routine, not listed
    "0000099999-26-000001/primary_doc.xml": schedule13(),  # a new holder of Acme
    "0000012345-26-000016/primary_doc.xml": schedule13(cik=OTHER_CIK),  # Acme's own stake in another company
    "0000012345-26-000017/cfo-8k.htm": "<p>Item 5.02 Departure of Directors or Certain Officers</p><p>On November 17, 2026, Acme Corp announced that Ann Lee will succeed Bob Ray as Chief Financial Officer effective January 1, 2027.</p>",
    "0000012345-26-000017/0000012345-26-000017-index.htm": index_html(),
}


@pytest.fixture
def sec(tmp_path):
    return FakeSec(tmp_path, {CIK: sub(ROWS)}, dict(DOCS))


def watch(session_factory, sec, ticker="ACME"):
    assert news.watch_add(session_factory, ticker, sec)[0]
    return next(c for c in news.tracked(session_factory) if c.ticker == ticker)


def by_kind(session_factory, **kw):
    return {i.kind: i for i in news.items(session_factory, routine=True, **kw)}


# ------------------------------------------------------------------ whose news
def test_watchlist_takes_only_a_ticker_edgar_lists(session_factory, sec):
    ok, msg = news.watch_add(session_factory, "acme", sec)
    assert ok and "Acme Corp" in msg
    assert news.watch_add(session_factory, "ACME", sec) == (False, "ACME is already on the watchlist.")
    ok, msg = news.watch_add(session_factory, "ZZZZ", sec)
    assert not ok and "lists no company under the ticker ZZZZ" in msg and "Nothing was added" in msg
    ok, msg = news.watch_add(session_factory, "Delta Air Lines", sec)
    assert not ok and "not a ticker" in msg
    assert [c.ticker for c in news.tracked(session_factory)] == ["ACME"]


def test_watchlist_adds_nothing_when_edgar_cannot_be_read(session_factory, sec):
    sec.down = True
    ok, msg = news.watch_add(session_factory, "ACME", sec)
    assert not ok and "could not be read" in msg and "Nothing was added" in msg
    assert news.tracked(session_factory) == []


def test_companies_with_a_run_are_followed_and_removal_clears_a_watch_only_company(
    session_factory, sec, runs
):
    runs.start("Is the margin durable?", "acme")
    co = news.tracked(session_factory)
    assert [(c.ticker, c.why) for c in co] == [("ACME", "in research")]
    ok, msg = news.watch_add(session_factory, "ACME", sec)
    assert not ok and "already has a research run" in msg
    # a watch-only company: removing it removes its items too
    sec.tickers["BETA"] = type(sec.tickers["ACME"])("0000055555", "Beta Inc", "BETA")
    sec.subs["0000055555"] = sub(
        [{"form": "10-K", "filed": "2026-11-20", "acc": "0000055555-26-000001"}], cik="0000055555"
    )
    beta = watch(session_factory, sec, "BETA")
    assert news.check_company(session_factory, beta, sec, None, now=NOW).ok
    assert news.unread_count(session_factory) == 1
    assert news.watch_remove(session_factory, "BETA")
    assert news.unread_count(session_factory) == 0 and news.items(session_factory, routine=True) == []


# ------------------------------------------------------------------ what a check stores
def test_a_check_lists_major_items_and_counts_routine_filings(session_factory, sec):
    co = watch(session_factory, sec)
    chk = news.check_company(session_factory, co, sec, None, now=NOW)
    assert chk.ok and chk.since == "2026-08-28"  # the first check looks a quarter back
    got = by_kind(session_factory)
    assert set(got) == {"results", "quarterly_report", "insider_trade", "new_holder", "executive_change"}
    assert all(i.major for i in got.values())
    # the release's own headline, and sentences quoted word for word from it
    res = got["results"]
    assert res.headline == "Acme Reports Third Quarter 2026 Results" and "guidance" in res.tags
    assert res.summary["status"] == "ok" and len(res.summary["sentences"]) >= 3
    flat = " ".join(RELEASE.split())
    assert all(s in flat for s in res.summary["sentences"])
    assert any("guidance" in s for s in res.summary["sentences"])
    # the executive change is read from the item's own text
    assert "Ann Lee will succeed Bob Ray" in got["executive_change"].summary["sentences"][0]
    assert (
        "Doe Jane (Chief Financial Officer) sold 20,000 shares for $2.0 million"
        in got["insider_trade"].headline
    )
    assert "Big Fund LP" in got["new_holder"].headline and "6.3% of the class" in " ".join(
        got["new_holder"].summary["sentences"]
    )
    assert got["quarterly_report"].summary["status"] == "none"
    # routine filings are counted in the notes, not listed
    notes = " ".join(chk.notes)
    assert "4 routine filing(s)" in notes and "424B2" in notes and "144" in notes
    assert "SCHEDULE 13G about another company" in notes and "no large open-market trade" in notes


def test_only_recent_items_of_a_first_check_are_unread(session_factory, sec):
    co = watch(session_factory, sec)
    news.check_company(session_factory, co, sec, None, now=NOW)
    unread = {i.kind for i in news.items(session_factory) if i.read_at is None}
    assert unread == {"executive_change"}  # filed 2026-11-17, inside the last two weeks... of 14 days
    assert news.unread_count(session_factory) == 1


def test_notable_and_routine_items_stay_out_of_the_count(session_factory, sec):
    sec.subs[CIK] = sub(
        [
            {"form": "8-K", "filed": "2026-11-28", "acc": "0000012345-26-000020", "items": "5.07"},
            {"form": "8-K", "filed": "2026-11-29", "acc": "0000012345-26-000021", "items": "2.03"},
            {"form": "8-K", "filed": "2026-11-30", "acc": "0000012345-26-000022", "items": "4.01"},
        ]
    )
    co = watch(session_factory, sec)
    news.check_company(session_factory, co, sec, None, now=NOW)
    assert news.unread_count(session_factory) == 1
    assert [i.kind for i in news.items(session_factory)] == ["auditor_change"]
    ranked = news.items(session_factory, routine=True)
    assert {i.kind: i.importance for i in ranked} == {
        "auditor_change": ne.MAJOR,
        "financing": ne.NOTABLE,
        "vote_results": ne.ROUTINE,
    }


def test_read_and_dismissed_state_survives_the_next_check(session_factory, sec):
    co = watch(session_factory, sec)
    news.check_company(session_factory, co, sec, None, now=NOW)
    got = by_kind(session_factory)
    news.mark_read(session_factory, [got["executive_change"].item_id])
    news.dismiss(session_factory, got["results"].item_id)
    assert news.unread_count(session_factory) == 0
    news.check_company(session_factory, co, sec, None, now=NOW + timedelta(hours=1))  # the overlap day
    sec.subs[CIK] = sub(ROWS)  # and a full re-read of the same filings
    with session_factory.begin() as s:
        from erw.db.tables_news import NewsCompanyRow

        s.get(NewsCompanyRow, "ACME").ok_at = None
    news.check_company(session_factory, co, sec, None, now=NOW + timedelta(hours=2))
    again = by_kind(session_factory, dismissed=True)
    assert again["executive_change"].read_at is not None and again["results"].dismissed_at is not None
    assert "results" not in by_kind(session_factory)
    assert len(again) == 5  # nothing was duplicated
    news.dismiss(session_factory, got["results"].item_id, undo=True)
    assert "results" in by_kind(session_factory)


# ------------------------------------------------------------------ catch-up after downtime
def test_the_next_check_starts_from_the_last_successful_one(session_factory, sec):
    co = watch(session_factory, sec)
    assert news.check_company(session_factory, co, sec, None, now=NOW).since == "2026-08-28"
    # the computer is off for nine days; a filing arrives on day three
    sec.subs[CIK] = sub(
        [*ROWS, {"form": "8-K", "filed": "2026-12-04", "acc": "0000012345-26-000030", "items": "4.02"}]
    )
    later = NOW + timedelta(days=9)
    chk = news.check_company(session_factory, co, sec, None, now=later)
    assert chk.since == "2026-11-30" and chk.new_items == 1  # one day before the last good check
    assert "restatement" in by_kind(session_factory)
    assert by_kind(session_factory)["restatement"].read_at is None  # caught up, and still an alert


def test_a_failed_check_keeps_the_earlier_window_so_nothing_in_between_is_lost(session_factory, sec):
    co = watch(session_factory, sec)
    news.check_company(session_factory, co, sec, None, now=NOW)
    sec.down = True
    bad = news.check_company(session_factory, co, sec, None, now=NOW + timedelta(days=1))
    assert not bad.ok and "offline" in bad.error
    st = news.statuses(session_factory)[0]
    assert st.ok is False and st.ok_at == NOW and "Could not be checked" in st.sentence()
    assert "Nothing is said about news since then" in st.sentence() and "No " not in st.sentence()
    sec.down = False
    sec.subs[CIK] = sub(
        [*ROWS, {"form": "8-K", "filed": "2026-12-01", "acc": "0000012345-26-000031", "items": "1.03"}]
    )
    good = news.check_company(session_factory, co, sec, None, now=NOW + timedelta(days=5))
    assert good.ok and good.since == "2026-11-30" and "bankruptcy" in by_kind(session_factory)


def test_a_long_filing_list_is_read_back_to_the_window_or_the_gap_is_said(session_factory, sec):
    busy = sub([{"form": "424B2", "filed": "2026-11-29", "acc": f"0000012345-26-9{n:05d}"} for n in range(5)])
    busy["filings"]["files"] = [
        {"name": "CIK0000012345-submissions-001.json", "filingFrom": "2026-01-01", "filingTo": "2026-11-28"}
    ]
    sec.subs[CIK] = busy
    sec.json["CIK0000012345-submissions-001.json"] = sub(ROWS)["filings"]["recent"]
    co = watch(session_factory, sec)
    chk = news.check_company(session_factory, co, sec, None, now=NOW)
    assert chk.ok and "results" in by_kind(session_factory)  # found on the older page
    assert not any("were not checked" in n for n in chk.notes)
    # more older pages than one check reads: the gap is stated, not passed over
    busy["filings"]["files"] = [
        {
            "name": f"CIK0000012345-submissions-00{n}.json",
            "filingFrom": "2026-11-01",
            "filingTo": "2026-11-28",
        }
        for n in range(1, 6)
    ]
    for n in range(1, 6):
        sec.json[f"CIK0000012345-submissions-00{n}.json"] = {
            "form": ["424B2"],
            "filingDate": ["2026-11-20"],
            "accessionNumber": [f"x-{n}"],
        }
    rows, note = news.filings_in_window(sec, busy, "2026-08-28")
    assert "read back to 2026-11-20 only" in note and "were not checked" in note


# ------------------------------------------------------------------ failure paths: no fact from a failure
def test_an_unreadable_filing_list_stores_no_item_and_no_claim(session_factory, sec):
    co = watch(session_factory, sec)
    sec.down = True
    chk = news.check_company(session_factory, co, sec, None, now=NOW)
    assert not chk.ok and news.items(session_factory, routine=True) == []
    st = news.statuses(session_factory)[0]
    assert st.ok is False and st.ok_at is None and "Never read successfully" in st.sentence()


def test_an_unknown_ticker_fails_the_check_without_a_fact(session_factory, sec, runs):
    runs.start("A private company", "NOPE")
    co = news.tracked(session_factory)[0]
    chk = news.check_company(session_factory, co, sec, None, now=NOW)
    assert not chk.ok and "lists no company under the ticker NOPE" in chk.error
    assert news.items(session_factory, routine=True) == []


def test_an_unreadable_exhibit_gives_the_headline_and_link_without_a_summary(session_factory, sec):
    sec.refuse = {"ex991.htm", "acme-8k.htm", f"{ACC_8K}-index.htm"}
    co = watch(session_factory, sec)
    assert news.check_company(session_factory, co, sec, None, now=NOW).ok
    res = by_kind(session_factory)["results"]  # still results: the item number says so
    assert res.major and res.url.endswith("acme-8k.htm") and "8-K" in res.headline
    assert res.summary["status"] == "unavailable" and "could not be read" in res.summary["why"]
    assert "sentences" not in res.summary


def test_item_502_is_not_downgraded_when_its_text_cannot_be_read(session_factory, sec):
    sec.refuse = {"cfo-8k.htm"}
    co = watch(session_factory, sec)
    news.check_company(session_factory, co, sec, None, now=NOW)
    ev = by_kind(session_factory)["executive_change"]
    assert ev.major and ev.summary["status"] == "unavailable"


def test_an_unreadable_form4_or_schedule_is_reported_not_dropped_silently(session_factory, sec):
    sec.refuse = {"f4.xml", "primary_doc.xml"}
    co = watch(session_factory, sec)
    chk = news.check_company(session_factory, co, sec, None, now=NOW)
    got = by_kind(session_factory)
    assert "insider_trade" not in got and "new_holder" not in got  # nothing is made up about them
    notes = " ".join(chk.notes)
    assert "A Form 4 filed 2026-11-05 could not be read" in notes
    assert "SCHEDULE 13G filed 2026-11-10 could not be read" in notes


def test_a_whole_run_that_reads_nothing_is_a_failed_run(session_factory, sec):
    watch(session_factory, sec)
    sec.down = True
    rec = news.run_check(session_factory, sec, None, now=lambda: NOW, tone_backend=None)
    assert rec["ok"] is False and rec["failed"] == ["ACME"]
    line, problem = news.status_line(session_factory, NOW)
    assert problem and "failed" in line and "Nothing is said about news since then" in line
    assert news.get_state(session_factory, "last_ok") is None
    sec.down = False
    rec = news.run_check(
        session_factory, sec, None, now=lambda: NOW + timedelta(minutes=20), tone_backend=None
    )
    assert rec["ok"] and rec["failed"] == [] and rec["new_items"] == 5
    line, problem = news.status_line(session_factory, NOW + timedelta(minutes=21))
    assert not problem and "all 1 company read" in line
    assert news.running(session_factory, NOW + timedelta(minutes=21)) is None


def test_one_company_failing_is_named_while_the_others_are_read(session_factory, sec, runs):
    watch(session_factory, sec)
    runs.start("Unknown", "NOPE")
    rec = news.run_check(session_factory, sec, None, now=lambda: NOW, tone_backend=None)
    assert rec["ok"] and rec["failed"] == ["NOPE"]
    line, problem = news.status_line(session_factory, NOW)
    assert problem and "1 of 2 companies read" in line and "NOPE" in line
    # a retry of the failed companies only
    rec = news.run_check(session_factory, sec, None, now=lambda: NOW, only="failed", tone_backend=None)
    assert rec["companies"] == 1 and sec.asked.count(f"submissions/{CIK}") == 1


# ------------------------------------------------------------------ the investor-relations site
class StubIr:
    """Stands in for the IR reader: ``ir_news.releases`` is replaced by this object's answer."""

    def __init__(self, releases=(), skipped="", texts=None):
        self.res = ir_news.IrNews(
            site="https://ir.acme.example/", releases=list(releases), skipped=skipped, pages=2
        )
        self.texts = texts or {}


@pytest.fixture
def ir_patch(monkeypatch):
    def install(stub):
        monkeypatch.setattr(ir_news, "releases", lambda reader, cands, **kw: stub.res)

        def text(reader, url):
            if url not in stub.texts:
                raise ir_news.IrError(f"HTTP 403 for {url}", 403)
            return stub.texts[url]

        monkeypatch.setattr(ir_news, "release_text", text)
        return stub

    return install


def test_the_same_event_as_an_8k_and_a_press_release_is_one_item(session_factory, sec, ir_patch):
    url = "https://ir.acme.example/news/q3-results"
    ir = ir_patch(
        StubIr(
            [
                ir_news.Release(url, "Acme Reports Third Quarter 2026 Results", "2026-10-20"),
                ir_news.Release(
                    "https://ir.acme.example/news/office", "Acme Opens New Office in Austin", "2026-11-12"
                ),
            ],
            texts={
                "https://ir.acme.example/news/office": "Acme Corp today opened a new office in Austin, Texas, where it plans to hire 300 engineers over two years."
            },
        )
    )
    co = watch(session_factory, sec)
    chk = news.check_company(session_factory, co, sec, ir, now=NOW)
    all_items = news.items(session_factory, routine=True)
    results = [i for i in all_items if "results" in i.tags]
    assert len(results) == 1 and results[0].source == news.EDGAR
    assert results[0].detail["also"] == [
        {
            "source": "ir",
            "url": url,
            "headline": "Acme Reports Third Quarter 2026 Results",
            "date": "2026-10-20",
        }
    ]
    office = next(i for i in all_items if i.source == news.IR)
    assert office.kind == "press_release" and not office.major
    assert office.summary["sentences"] == [ir.texts["https://ir.acme.example/news/office"]]
    assert any("2 press release(s)" in n for n in chk.notes)
    # checked again: still one of each
    news.check_company(session_factory, co, sec, ir, now=NOW + timedelta(hours=2))
    assert len(news.items(session_factory, routine=True)) == len(all_items)


def test_a_release_seen_before_its_8k_is_replaced_and_keeps_its_read_state(session_factory, sec, ir_patch):
    url = "https://ir.acme.example/news/q3-results"
    ir = ir_patch(StubIr([ir_news.Release(url, "Acme Reports Third Quarter 2026 Results", "2026-10-20")]))
    sec.subs[CIK] = sub([])  # the 8-K is not filed yet
    co = watch(session_factory, sec)
    news.check_company(session_factory, co, sec, ir, now=NOW)
    (first,) = news.items(session_factory, routine=True)
    assert first.source == news.IR and first.summary["status"] == "unavailable"  # its page refused the reader
    news.mark_read(session_factory, [first.item_id])
    sec.subs[CIK] = sub(ROWS[:1])
    with session_factory.begin() as s:
        from erw.db.tables_news import NewsCompanyRow

        s.get(NewsCompanyRow, "ACME").ok_at = None
    news.check_company(session_factory, co, sec, ir, now=NOW + timedelta(days=1))
    (only,) = news.items(session_factory, routine=True)
    assert only.source == news.EDGAR and only.read_at is not None and only.detail["also"][0]["url"] == url


def test_different_events_close_in_time_stay_apart():
    a = news.Item(
        "a",
        "ACME",
        "results",
        3,
        "Acme Reports Third Quarter 2026 Results",
        "2026-10-20",
        detail={"tags": ["results"]},
    )
    b = news.Item(
        "b",
        "ACME",
        "acquisition",
        3,
        "Acme to Acquire Widget Co.",
        "2026-10-21",
        source=news.IR,
        detail={"tags": ["acquisition"]},
    )
    c = news.Item(
        "c",
        "ACME",
        "results",
        3,
        "Acme Reports Third Quarter 2026 Results",
        "2026-07-20",
        source=news.IR,
        detail={"tags": ["results"]},
    )
    d = news.Item(
        "d",
        "BETA",
        "results",
        3,
        "Acme Reports Third Quarter 2026 Results",
        "2026-10-20",
        source=news.IR,
        detail={"tags": ["results"]},
    )
    assert not news.same_event(a, b) and not news.same_event(a, c) and not news.same_event(a, d)
    generic = news.Item(
        "e", "ACME", "disclosure", 2, "Company disclosure: 8-K", "2026-10-20", detail={"tags": ["disclosure"]}
    )
    other = news.Item(
        "f",
        "ACME",
        "press_release",
        2,
        "Acme Opens New Office",
        "2026-10-20",
        source=news.IR,
        detail={"tags": ["press_release"]},
    )
    assert not news.same_event(generic, other)  # two generic items need a shared headline


def test_an_unreadable_ir_site_is_a_note_and_edgar_items_stand(session_factory, sec, ir_patch):
    ir = ir_patch(StubIr(skipped="its terms of use forbid automated access: “no robots or spiders”"))
    co = watch(session_factory, sec)
    chk = news.check_company(session_factory, co, sec, ir, now=NOW)
    assert chk.ok and len(news.items(session_factory, routine=True)) == 5
    assert all(i.source == news.EDGAR for i in news.items(session_factory, routine=True))
    note = next(n for n in chk.notes if "Investor-relations site" in n)
    assert "not read" in note and "forbid automated access" in note


def test_an_ir_reader_that_breaks_is_a_note(session_factory, sec, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("socket closed")

    monkeypatch.setattr(ir_news, "releases", boom)
    co = watch(session_factory, sec)
    chk = news.check_company(session_factory, co, sec, object(), now=NOW)
    assert chk.ok and any("Investor-relations site not read: RuntimeError" in n for n in chk.notes)


# ------------------------------------------------------------------ tone
def test_tone_marks_the_quoted_sentences_once_and_only_where_it_means_something(session_factory, sec):
    tone = KeywordTone()
    co = watch(session_factory, sec)
    news.check_company(session_factory, co, sec, None, now=NOW, tone_backend=tone)
    got = by_kind(session_factory)
    marks = got["results"].summary["tone"]
    assert len(marks) == len(got["results"].summary["sentences"])
    assert [m["label"] for m in marks].count("positive") >= 2
    assert "tone" not in got["insider_trade"].summary and "tone" not in got["executive_change"].summary
    assert tone.calls == 1
    news.check_company(session_factory, co, sec, None, now=NOW + timedelta(hours=1), tone_backend=tone)
    assert tone.calls == 1  # not scored again


def test_a_failing_tone_model_leaves_the_summary_without_tone(session_factory, sec):
    class Broken:
        def score(self, texts):
            raise RuntimeError("model not downloaded")

    co = watch(session_factory, sec)
    assert news.check_company(session_factory, co, sec, None, now=NOW, tone_backend=Broken()).ok
    res = by_kind(session_factory)["results"]
    assert res.summary["status"] == "ok" and "tone" not in res.summary


def test_followed_tickers_are_matched_whatever_their_case(session_factory, sec):
    with session_factory.begin() as s:
        s.add(
            ResearchRunRow(
                run_id="run_x",
                title="t",
                ticker="acme",
                run_type="new_idea",
                framing="buy_side",
                created_by="a",
                created_at=NOW,
            )
        )
    co = news.tracked(session_factory)[0]
    assert co.ticker == "ACME"
    news.check_company(session_factory, co, sec, None, now=NOW)
    assert news.unread_count(session_factory) == 1


def test_the_headline_is_not_quoted_again_in_the_summary():
    it = news.Item("n_1", "ACME", "results", 3, "Acme Reports Record Results", "2026-11-01")
    it.detail["summary"] = {"status": "ok", "sentences": ["ACME REPORTS RECORD RESULTS", "Revenue rose 9%."]}
    news._drop_headline_line(it)
    assert it.detail["summary"]["sentences"] == ["Revenue rose 9%."]
    only = news.Item("n_2", "ACME", "results", 3, "Acme Reports Record Results", "2026-11-01")
    only.detail["summary"] = {"status": "ok", "sentences": ["Acme Reports Record Results"]}
    news._drop_headline_line(only)
    assert only.detail["summary"]["sentences"] == ["Acme Reports Record Results"]  # never left empty
