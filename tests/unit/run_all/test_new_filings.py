"""New results on SEC EDGAR since an approved run: what counts, and that a failed check never reads as
"nothing new". EDGAR is a stub client serving ``tests/fixtures/sec/submissions_nvda.json``."""

from __future__ import annotations

import copy
import json
from datetime import timedelta
from pathlib import Path

import pytest

from erw.domain.models import RunType, StageId, utcnow
from erw.services import coverage as cov
from erw.services import new_filings as nf
from erw.services import update_run
from erw.services.repository import Repository
from tests.fixtures_payloads import VALID

SUBMISSIONS = json.loads(
    (Path(__file__).parents[2] / "fixtures" / "sec" / "submissions_nvda.json").read_text(encoding="utf-8")
)
Q1_10Q = "10-Q 0001045810-26-000052 filed 2026-05-20"
URL = "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000052/"


def fact(item, period, value, src=Q1_10Q, unit="USD", scale=1_000_000):
    return {
        "line_item": item,
        "period": period,
        "value": value,
        "unit": unit,
        "scale": scale,
        "source": f"{src}; us-gaap:Revenues; {URL}",
        "status": "approved",
    }


HISTORY = {
    "facts": [
        fact("revenue", "FY 2025-01-27..2026-01-25", 130497.0, "10-K 0001045810-26-000021 filed 2026-02-25"),
        fact("revenue", "3M 2026-01-26..2026-04-26", 44062.0),
    ]
}

# a forecast typed by hand: a run whose history has figures cannot be approved with an empty Stage 4
TYPED_FORECAST = {
    "statements": {"base": {"periods": ["FY2026E"], "income_statement": {"revenue": [250000.0]}}}
}


class Edgar:
    """A SecClient stand-in: the fixture's filing list, or an error."""

    def __init__(self, submissions=SUBMISSIONS, error: Exception | None = None):
        self.submissions_doc, self.error, self.calls = submissions, error, []

    def submissions(self, cik, max_age_s=0):
        self.calls.append((cik, max_age_s))
        if self.error is not None:
            raise self.error
        return self.submissions_doc


def completed(wf, runs, ticker="NVDA", history=None, extra=None):
    """A completed run (every stage approved) whose history is built on the 10-Q filed 2026-05-20."""
    run = runs.start(f"{ticker} new idea", ticker)
    for s in StageId:
        payload = copy.deepcopy(VALID[s])
        if s == StageId.BRIEF:
            payload["company"] = {
                **payload["company"],
                "ticker": ticker,
                "name": f"{ticker} Corp",
                "cik": "1045810",
            }
        if s == StageId.HISTORY:
            payload = {
                **payload,
                "statements_tie": True,
                **copy.deepcopy(history if history is not None else HISTORY),
            }
        if s == StageId.FORECAST:
            payload.update(copy.deepcopy(TYPED_FORECAST))
        payload.update((extra or {}).get(s, {}))
        wf.create_draft(run.run_id, s, payload)
        wf.submit(run.run_id, s)
        wf.approve(run.run_id, s)
    return run


# ------------------------------------------------------------------ pure
def test_data_date_is_the_newest_filing_the_history_cites():
    assert nf.data_date(HISTORY) == "2026-05-20"
    assert (
        nf.data_date({"facts": [{"source": "typed by hand", "line_item": "revenue"}]}, "2026-01-01")
        == "2026-01-01"
    )
    rejected = {"facts": [{**HISTORY["facts"][1], "status": "rejected"}]}
    assert nf.data_date(rejected, "") == ""


def test_only_results_filings_after_the_date_count():
    found = nf.filings_since(SUBMISSIONS, "2026-05-20")
    assert [(f.form, f.filed) for f in found] == [
        ("8-K", "2026-11-17"),
        ("10-Q", "2026-08-26"),
        ("8-K", "2026-08-26"),
    ]
    assert all(f.is_release == (f.form == "8-K") for f in found)
    assert all("2.02" in f.items for f in found if f.is_release)  # an 8-K about a director is not results
    assert found[1].report_date == "2026-07-26" and found[1].url.startswith("https://www.sec.gov/Archives/")
    assert "10-Q for the period to 2026-07-26, filed 2026-08-26" == found[1].label
    assert nf.has_statements(found)


def test_nothing_after_the_newest_filing_and_a_release_alone_has_no_statements():
    assert nf.filings_since(SUBMISSIONS, "2026-11-17") == []
    only_release = nf.filings_since(SUBMISSIONS, "2026-08-26")
    assert [(f.form, f.filed) for f in only_release] == [("8-K", "2026-11-17")]
    assert not nf.has_statements(only_release)  # the 10-Q's XBRL figures are not there yet


def test_other_forms_can_be_asked_for():
    found = nf.filings_since(SUBMISSIONS, "2026-01-01", forms=("10-K",), release_forms=())
    assert [(f.form, f.filed) for f in found] == [("10-K", "2026-02-25")]


# ------------------------------------------------------------------ the check
def test_check_finds_new_results_and_stores_the_notice(wf, runs, session_factory):
    run = completed(wf, runs)
    co = cov.company(session_factory, "NVDA")
    edgar = Edgar()
    chk = nf.check_company(session_factory, co, edgar)
    assert chk.ok and chk.since == "2026-05-20" and chk.run_id == run.run_id
    assert [f.form for f in chk.filings] == ["8-K", "10-Q", "8-K"] and chk.has_new
    assert edgar.calls and edgar.calls[0][1] == 0  # the button always takes a fresh look
    assert chk.sentence().startswith("New since 2026-05-20: Earnings release")
    notice = nf.notice_for_run(session_factory, run.run_id)
    assert notice is not None and notice.check.has_new and notice.update_run_id == ""
    assert nf.notices(session_factory)["NVDA"].base_run_id == run.run_id
    assert not nf.due(nf.stored(session_factory)["NVDA"], run.run_id)


def test_no_new_results_says_so_and_no_update_is_created(wf, runs, session_factory):
    history = {
        "facts": [
            fact("revenue", "3M 2026-07-27..2026-10-25", 1.0, "10-Q 0001045810-26-000090 filed 2026-11-18")
        ]
    }
    run = completed(wf, runs, history=history)
    chk = nf.check_company(session_factory, cov.company(session_factory, "NVDA"), Edgar())
    assert chk.ok and not chk.filings and not chk.has_new
    assert chk.sentence() == "No new 10-Q, 10-K or earnings release on SEC EDGAR since 2026-11-18."
    with pytest.raises(update_run.UpdateError, match="No results yet"):
        update_run.create(wf, runs, run.run_id)
    assert [r.run_id for r in runs.list()] == [run.run_id]  # nothing was created or drafted


@pytest.mark.parametrize(
    "error", [ConnectionError("no route to host"), RuntimeError("HTTP 403 from www.sec.gov")]
)
def test_edgar_unreadable_is_reported_and_never_reads_as_nothing_new(wf, runs, session_factory, error):
    run = completed(wf, runs)
    chk = nf.check_company(session_factory, cov.company(session_factory, "NVDA"), Edgar(error=error))
    assert not chk.ok and chk.filings == [] and not chk.has_new
    text = chk.sentence()
    assert "could not be checked" in text and str(error) in text
    assert "No new" not in text and "New since" not in text
    stored = nf.notice_for_run(session_factory, run.run_id)
    assert stored is not None and not stored.check.ok and "could not be checked" in stored.text
    assert nf.due(stored.check, run.run_id)  # a failed check is tried again when the page is next opened
    with pytest.raises(update_run.UpdateError, match="could not be checked"):
        update_run.create(wf, runs, run.run_id)
    assert [r.run_id for r in runs.list()] == [run.run_id]  # no update on a guess


def test_no_dated_filing_and_no_cik_are_failures_not_guesses(wf, runs, session_factory):
    completed(wf, runs)
    co = cov.company(session_factory, "NVDA")
    co.cik = ""

    class NoMatch(Edgar):
        def resolve(self, ticker):
            return None

    chk = nf.check_company(session_factory, co, NoMatch())
    assert not chk.ok and "not found on SEC EDGAR" in chk.error


def test_check_all_looks_only_when_due_unless_forced(wf, runs, session_factory):
    run = completed(wf, runs)
    edgar = Edgar()
    assert nf.check_all(session_factory, edgar)["NVDA"].has_new
    assert len(edgar.calls) == 1
    nf.check_all(session_factory, edgar)  # checked a moment ago: the stored answer is used
    assert len(edgar.calls) == 1
    nf.check_all(session_factory, edgar, force=True)
    assert len(edgar.calls) == 2
    old = nf.stored(session_factory)["NVDA"]
    assert nf.due(old, run.run_id, now=utcnow() + timedelta(hours=7))
    assert nf.due(old, "another-run") and nf.due(None, run.run_id)


def test_an_update_already_started_is_named_on_the_notice(wf, runs, session_factory):
    run = completed(wf, runs)
    nf.check_company(session_factory, cov.company(session_factory, "NVDA"), Edgar())
    made = update_run.create(wf, runs, run.run_id)
    notice = nf.notice_for_run(session_factory, run.run_id)
    assert notice.update_run_id == made.run_id and "already open" in notice.text
    with session_factory() as s:
        assert Repository(s).get_run(made.run_id).run_type == RunType.EARNINGS_UPDATE
