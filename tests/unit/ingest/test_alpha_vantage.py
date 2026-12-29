"""Alpha Vantage transcripts: the cache, the daily budget, its "slow down" replies, which quarters are
asked for and how they are dated, and how they feed the competitor scan and the latest-call reader. A fake
fetcher: nothing is downloaded and no real key is used.
"""

from __future__ import annotations

import json
from datetime import date

from erw.ingest import alpha_vantage as av
from erw.ingest import earnings_release as er
from erw.services import call_auto
from erw.services import competitor_scan as cs
from tests.unit.stage2.test_competitor_scan import BOOK, CIK, ROWS, fake

KEY = "TESTKEY123"
CALL = [
    {"speaker": "Operator", "title": "Operator", "content": "Good afternoon and welcome to the call."},
    {
        "speaker": "Jane Rivera",
        "title": "CEO",
        "content": "Our win rates against Contoso Systems reached a record, "
        "and we keep displacing Tailspin Toys.",
    },
    {"speaker": "Operator", "title": "Operator", "content": "Our first question comes from Sam Lee."},
]


def fetcher(answers: dict[str, object] | None = None):
    asked: list[str] = []

    def fetch(url: str) -> bytes:
        asked.append(url)
        for quarter, answer in (answers or {}).items():
            if f"quarter={quarter}" in url:
                if isinstance(answer, Exception):
                    raise answer
                return json.dumps(answer).encode()
        return json.dumps({"symbol": "NWD", "quarter": "x", "transcript": []}).encode()

    return fetch, asked


def client(tmp_path, fetch, limit=av.DAILY_LIMIT, sleeps=None):
    return av.AvClient(
        key=KEY,
        cache_dir=tmp_path,
        fetch=fetch,
        clock=lambda: 0.0,
        sleep=(sleeps.append if sleeps is not None else (lambda s: None)),
        today=lambda: date(2026, 12, 1),
        daily_limit=limit,
    )


def test_a_transcript_is_cached_for_good_and_the_key_is_never_stored(tmp_path):
    fetch, asked = fetcher({"2026Q2": {"transcript": CALL}})
    c = client(tmp_path, fetch)
    assert c.transcript("NWD", "2026Q2")[1]["speaker"] == "Jane Rivera"
    assert c.transcript("NWD", "2026Q2") and len(asked) == 1
    assert "apikey=TESTKEY123" in asked[0]
    for f in (tmp_path / "alphavantage").rglob("*"):
        if f.is_file():
            assert KEY not in f.read_text(encoding="utf-8")
    assert KEY not in av.public_url("NWD", "2026Q2")


def test_the_daily_limit_stops_requests_and_unasked_quarters_are_not_called_missing(tmp_path):
    sleeps: list[float] = []
    fetch, asked = fetcher()
    c = client(tmp_path, fetch, limit=2, sleeps=sleeps)
    res = av.history(c, "NWD", [("2026Q2", "2026-06-01"), ("2026Q1", "2026-03-01"), ("2025Q4", "2025-12-01")])
    assert len(asked) == 2 and res.none == ["2026Q2", "2026Q1"] and res.unchecked == ["2025Q4"]
    text = " ".join(res.notes)
    assert "daily limit" in text and "not the same as there being no transcript" in text
    assert sleeps  # a pause between requests
    assert client(tmp_path, fetch, limit=2).left_today() == 0  # the count survives a new client


def test_a_slow_down_reply_is_a_failure_not_an_empty_quarter_and_is_not_cached(tmp_path):
    fetch, asked = fetcher(
        {"2026Q2": {"Information": f"We have detected your API key as {KEY} and the limit is 25 a day."}}
    )
    c = client(tmp_path, fetch)
    res = av.history(c, "NWD", [("2026Q2", "2026-06-01"), ("2026Q1", "2026-03-01")])
    assert res.materials == [] and res.none == [] and sorted(res.unchecked) == ["2026Q1", "2026Q2"]
    assert c.cached("NWD", "2026Q2") is None
    assert len(asked) == 1  # it stops at the first refusal
    assert KEY not in " ".join(res.notes) and "[your key]" in " ".join(res.notes)


def test_unreachable_says_so_without_the_key(tmp_path):
    fetch, _asked = fetcher({"2026Q2": av.AvError("Alpha Vantage could not be reached (timed out)")})
    res = av.history(client(tmp_path, fetch), "NWD", [("2026Q2", "2026-06-01")])
    assert res.materials == [] and "could not be reached" in " ".join(res.notes)
    assert KEY not in " ".join(res.notes)


def test_quarters_and_dates_come_from_the_companys_own_filings():
    assert av.quarter_of("Q2 FY2024") == "2024Q2" and av.quarter_of("Q2") == ""
    fetch, _asked = fetcher({"2026Q2": {"transcript": CALL}})
    mat = av.material("NWD", "2026Q2", CALL, "2026-06-01", "Northwind Design")
    assert mat.kind == er.TRANSCRIPT and mat.call_date == "2026-06-01" and mat.period == "Q2 FY2026"
    assert "Jane Rivera -- CEO" in mat.text and mat.origin == "alphavantage"


def test_an_amended_release_naming_the_same_quarter_keeps_the_first_filing_date(tmp_path):
    fetch, asked = fetcher({"2026Q2": {"transcript": CALL}})
    res = av.history(client(tmp_path, fetch), "NWD", [("2026Q2", "2026-06-20"), ("2026Q2", "2026-06-01")])
    assert [m.call_date for m in res.materials] == ["2026-06-01"] and len(asked) == 1


def edgar(day: str, period: str) -> er.Material:
    return er.Material(
        kind=er.RELEASE,
        call_date=day,
        source="release",
        parts=[er.Part("Press release", er.RELEASE, "Revenue grew.")],
        period=period,
        accession=f"acc-{day}",
    )


def test_the_scan_reads_alpha_vantage_for_quarters_edgar_names(tmp_path):
    fetch, asked = fetcher({"2026Q2": {"transcript": CALL}})
    notes: list[str] = []
    mats = [edgar("2026-06-01", "Q2 FY2026"), edgar("2026-03-01", ""), edgar("2020-03-01", "Q1 FY2020")]
    got = cs._av_materials(client(tmp_path, fetch), "nwd", mats, "Northwind Design", "2021-09-01", notes)
    assert [m.call_date for m in got] == ["2026-06-01"]
    assert len(asked) == 1  # no request for a quarter EDGAR does not name, or one outside the window
    merged = cs.merge_ir(mats, got)
    assert [m.origin for m in merged if m.call_date == "2026-06-01"] == [
        "alphavantage"
    ]  # it replaces the release
    result = cs.scan(
        merged, BOOK, ticker="NWD", company="Northwind Design Inc", cik=CIK, first_year=2022, last_year=2026
    )
    names = {c["name"]: c for c in result["competitors"]}
    quote = names["Tailspin Toys Inc"]["quotes"][0]
    assert quote["origin"] == "alphavantage" and cs.source_ref(quote).source_type == "earnings_call"
    assert "2026" in result["coverage"]["summary"]


def test_with_no_period_named_alpha_vantage_is_not_asked_and_it_says_why(tmp_path):
    fetch, asked = fetcher()
    notes: list[str] = []
    assert (
        cs._av_materials(client(tmp_path, fetch), "NWD", [edgar("2026-03-01", "")], "", "2021-09-01", notes)
        == []
    )
    assert asked == [] and "not asked" in notes[0]


def test_latest_call_reader_uses_the_alpha_vantage_transcript_of_the_latest_release(tmp_path):
    sec = fake(tmp_path / "sec")
    fetch, _asked = fetcher({"2026Q2": {"transcript": CALL}})
    ctx = call_auto.RunContext(run_id="r1", ticker="NWD", cik=CIK, company="Northwind Design")
    found = call_auto.find(ctx, sec, docs_base=tmp_path / "docs", av=client(tmp_path, fetch))
    assert found.primary is not None and found.primary.origin == "alphavantage"
    assert found.primary.complete and found.release is not None and found.release.origin == "edgar"
    assert not any("not the call" in n for n in found.notes)
    plain = call_auto.find(ctx, sec, docs_base=tmp_path / "docs")
    assert plain.primary is not None and plain.primary.origin == "edgar"


def test_a_word_of_a_company_name_used_as_a_modifier_is_not_that_company():
    book = BOOK.__class__(
        [
            *ROWS,
            {"cik_str": 1, "ticker": "AXPX", "title": "American Express Co"},
            {"cik_str": 2, "ticker": "BMGX", "title": "Basel Medical Group Ltd"},
            {"cik_str": 3, "ticker": "PYPX", "title": "PayPal Holdings Inc"},
        ]
    )
    said = [
        {"speaker": "Jane Rivera", "title": "CEO", "content": text}
        for text in (
            "There is a lot of competition, and rules create disincentives for American banks.",
            "We remain focused on competition for deposits and on the finalization of the Basel III rules.",
            "It is a lot of competition: there is fintech competition, there is PayPal competition.",
        )
    ]
    mat = av.material("NWD", "2026Q2", [CALL[0], *said], "2026-06-01", "Northwind Design")
    res = cs.scan(
        [mat], book, ticker="NWD", company="Northwind Design Inc", cik=CIK, first_year=2022, last_year=2026
    )
    names = {c["name"] for c in res["competitors"]}
    assert "PayPal Holdings Inc" in names
    assert not names & {"American Express Co", "Basel Medical Group Ltd"}


# ------------------------------------------------------------------ only when the analyst asks
def test_the_agents_client_reads_the_cache_and_never_sends_a_request(tmp_path, monkeypatch):
    fetch, asked = fetcher({"2026Q2": {"transcript": CALL}})
    online = client(tmp_path, fetch)
    online.transcript("NWD", "2026Q2")  # fetched once, after the analyst confirmed
    n = len(asked)
    quiet = client(tmp_path, fetch)
    quiet.cache_only = True
    res = av.history(quiet, "NWD", [("2026Q2", "2026-06-01"), ("2026Q1", "2026-03-01")])
    assert len(asked) == n  # nothing requested
    assert [m.call_date for m in res.materials] == ["2026-06-01"]  # what was fetched before is used
    assert res.pending == ["2026Q1"] and res.unchecked == [] and res.none == []
    assert av.FETCH_LABEL in " ".join(res.notes)
    assert quiet.used_today() == n  # the budget is untouched
    monkeypatch.setenv(av.KEY_ENV, KEY)
    assert av.default_client().cache_only is True
    assert av.default_client(requests=True).cache_only is False


def test_the_scan_offers_the_quarters_waiting_and_the_card_asks_first(tmp_path):
    from app.components import competitor_scan_view as view

    fetch, asked = fetcher()
    quiet = client(tmp_path, fetch)
    quiet.cache_only = True
    info: dict = {}
    notes: list[str] = []
    mats = [edgar("2026-06-01", "Q2 FY2026"), edgar("2026-03-01", "Q1 FY2026")]
    assert cs._av_materials(quiet, "NWD", mats, "Northwind", "2021-09-01", notes, info) == []
    assert asked == [] and info["pending"] == ["2026Q2", "2026Q1"]
    res = {"alpha_vantage": info}
    button = view.av_fetch(res, {"status": "done"}, left_today=25)
    assert button and view.AV_FETCH_ID in str(button) and "You are asked to confirm first" in str(button)
    used_up = view.av_fetch(res, {"status": "done"}, left_today=0)
    assert "'disabled': True" in str(used_up) or "disabled=True" in str(used_up)
    assert view.av_fetch({"alpha_vantage": {"configured": True, "pending": []}}, {}, 25) == []
    assert view.av_fetch({"alpha_vantage": {"configured": False, "pending": ["2026Q2"]}}, {}, 25) == []
