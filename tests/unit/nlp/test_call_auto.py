"""The automatic earnings-call reader: sourcing (upload first, then EDGAR), scoring once, topics from the
run, the document store and the Stage 2 proposal. Synthetic text, a fake EDGAR and a keyword stand-in
for FinBERT: nothing is downloaded.
"""

from __future__ import annotations

import json

import pytest

from erw.domain.models import ClaimType, Decision, StageId
from erw.ingest import earnings_release as er
from erw.ingest.sec import SecClient, SecError, filing_url
from erw.nlp import call_analysis as ca
from erw.services import call_auto
from erw.services import research_docs as docs
from tests.unit.nlp.test_finbert import CALL, KeywordBackend

CIK = "0000123456"


def release_html(quarter: str, tone: str) -> str:
    good = tone == "good"
    return f"""<html><head><title>EX-99.1</title><style>p {{}}</style></head><body>
<p>Northwind Foods Reports {quarter} Quarter Fiscal 2026 Results</p>
<p>Revenue {"grew 12% to a record" if good else "declined 4% to"} $4.1 billion in the quarter, and comparable
sales were {"strong" if good else "weak"} in every region of the country.</p>
<p>“Membership renewal rates {"improved again and reached an all-time high" if good else "fell sharply"},”
said Sam Ortiz, chief executive officer of Northwind Foods.</p>
<p>Gross margin {"improved as freight costs eased" if good else "declined because of higher freight costs"}
across the distribution network during the period.</p>
<p>For the next quarter the company expects freight headwinds to persist, and it is
{"raising" if good else "cutting"} full-year guidance for earnings per share.</p>
<table><tr><td>Revenue</td><td>4,100</td><td>3,660</td></tr>
<tr><td>Net income</td><td>310</td><td>280</td></tr></table>
<p>About Northwind Foods</p>
<p>Northwind Foods is a leading and strong operator of membership warehouses with record locations.</p>
<p>Forward-Looking Statements</p>
<p>This release contains forward-looking statements that involve risks and uncertainties that could cause
actual results to differ materially, including weak demand, lost customers and declining margins.</p>
</body></html>"""


def index_html(accession: str, with_slides: bool = False) -> str:
    rows = [
        '<tr><td>1</td><td>8-K</td><td><a href="/Archives/x/nw-8k.htm">nw-8k.htm</a></td>'
        "<td>8-K</td><td>20000</td></tr>",
        f'<tr><td>2</td><td>PRESS RELEASE</td><td><a href="/Archives/x/{accession}/ex991.htm">'
        "ex991.htm</a></td>"
        "<td>EX-99.1</td><td>90000</td></tr>",
    ]
    if with_slides:
        rows.append(
            '<tr><td>3</td><td>SUPPLEMENT</td><td><a href="/Archives/x/ex992.htm">ex992.htm</a></td>'
            "<td>EX-99.2</td><td>9000000</td></tr>"
        )
    return "<html><table>" + "".join(rows) + "</table></html>"


SUBMISSIONS = {
    "name": "NORTHWIND FOODS INC",
    "tickers": ["NWF"],
    "sic": "5399",
    "sicDescription": "Retail-Misc General Merchandise Stores",
    "filings": {
        "recent": {
            "form": ["8-K", "10-Q", "8-K", "8-K", "8-K"],
            "filingDate": ["2026-09-24", "2026-09-20", "2026-07-02", "2026-05-28", "2026-03-05"],
            "accessionNumber": [
                "0001-26-000004",
                "0001-26-000003",
                "0001-26-000009",
                "0001-26-000002",
                "0001-26-000001",
            ],
            "items": ["2.02,9.01", "", "5.02", "2.02,9.01", "2.02,9.01"],
            "primaryDocument": ["a.htm", "q.htm", "o.htm", "b.htm", "c.htm"],
        }
    },
}
RELEASES = {
    "0001-26-000004": release_html("Third", "bad"),
    "0001-26-000002": release_html("Second", "good"),
    "0001-26-000001": release_html("First", "good"),
}


def fake_sec(tmp_path, submissions=SUBMISSIONS, fail: bool = False) -> SecClient:
    calls: list[str] = []

    def fetch(url: str, headers: dict[str, str]) -> bytes:
        calls.append(url)
        assert headers["User-Agent"] == "tester test@example.com"
        if fail:
            raise SecError("Could not reach SEC EDGAR: offline")
        if "submissions" in url:
            return json.dumps(submissions).encode()
        for accession, html in RELEASES.items():
            if accession.replace("-", "") in url:
                if url.endswith("-index.htm"):
                    return index_html(accession, with_slides=True).encode()
                if url.endswith("ex991.htm"):
                    return html.encode()
        raise SecError(f"SEC returned HTTP 404 for {url}")

    client = SecClient("tester test@example.com", tmp_path / "cache", min_interval=0, fetch=fetch)
    client.calls = calls  # type: ignore[attr-defined]
    return client


@pytest.fixture
def run(wf, runs, tmp_path, monkeypatch):
    """A run for Northwind with an approved brief (CIK set) and an open Stage 2 draft with drivers."""
    from tests.unit.test_pipeline import approve_stage

    monkeypatch.setenv("ERW_CACHE_DIR", str(tmp_path / "appcache"))
    run_id = runs.start("Northwind Foods", "NWF").run_id
    approve_stage(wf, run_id, StageId.BRIEF)
    brief = wf.current(run_id, StageId.BRIEF)
    payload = dict(
        wf.current(run_id, StageId.BUSINESS).payload if wf.current(run_id, StageId.BUSINESS) else {}
    )
    payload.update(
        driver_tree=[{"name": "Membership renewal", "definition": "d", "source": "s", "children": []}],
        kpis=[{"name": "Gross margin", "definition": "d", "source": "s"}],
        external_factors=[{"factor": "Freight costs", "category": "supply chain"}],
    )
    wf.update_draft(run_id, StageId.BUSINESS, payload)
    assert brief is not None
    return run_id


def job(run_id, session_factory, tmp_path, client, **kw):
    return call_auto.run_job(
        run_id,
        session_factory,
        client=client,
        backend=KeywordBackend(),
        docs_base=tmp_path / "docs",
        cache_base=tmp_path / "calls",
        **kw,
    )


# ------------------------------------------------------------------ EDGAR release reading
def test_only_results_8ks_are_listed_newest_first():
    refs = er.result_filings(SUBMISSIONS)
    assert [r.filed for r in refs] == ["2026-09-24", "2026-05-28", "2026-03-05"]  # not the 5.02, not the 10-Q


def test_prose_keeps_the_narrative_and_drops_tables_and_legal_text():
    text = er.prose(release_html("Third", "bad"))
    assert "Revenue declined 4%" in text and "full-year guidance" in text
    assert "3,660" not in text  # the table
    assert "leading and strong operator" not in text  # "About ..." paragraph
    assert "risks and uncertainties" not in text  # the legal legend would read as negative
    assert er.period_of(text) == "Q3 FY2026"


def test_exhibits_are_read_from_the_filing_index_and_kinds_recognised():
    found = er.exhibits(index_html("0001-26-000004", with_slides=True))
    assert [(e.type, e.name) for e in found] == [("EX-99.1", "ex991.htm"), ("EX-99.2", "ex992.htm")]
    assert (
        er.exhibit_kind(er.Exhibit("EX-99.2", "q3cfocommentary.htm"), "CFO Commentary on results")[0]
        == er.REMARKS
    )
    assert (
        er.exhibit_kind(er.Exhibit("EX-99.1", "pr.htm", "PRESS RELEASE"), "A description of results")[0]
        == er.RELEASE
    )
    call = "Operator: Welcome. Question-and-Answer Session. Operator: first question."
    assert er.exhibit_kind(er.Exhibit("EX-99.1", "t.htm"), call)[0] == er.TRANSCRIPT


def test_latest_release_is_fetched_with_the_configured_user_agent_and_cached(tmp_path):
    client = fake_sec(tmp_path)
    mats = er.latest(client, CIK, SUBMISSIONS, n=2, company="Northwind Foods")
    assert [m.call_date for m in mats] == ["2026-09-24", "2026-05-28"]
    first = mats[0]
    assert first.kind == er.RELEASE and not first.complete and first.period == "Q3 FY2026"
    assert first.url == filing_url(CIK, "0001-26-000004") and "SEC 8-K" in first.source
    assert len(first.parts) == 1  # the 9 MB supplement is not downloaded
    assert not any("ex992" in u for u in client.calls)
    n = len(client.calls)
    er.latest(client, CIK, SUBMISSIONS, n=2)
    assert len(client.calls) == n  # every file came from the cache the second time


# ------------------------------------------------------------------ analysis
def test_transcript_is_split_by_section_speaker_group_and_topic():
    mat = er.Material(
        er.TRANSCRIPT, "2026-09-25", "Northwind call", [er.Part("Call transcript", er.TRANSCRIPT, CALL)]
    )
    record = ca.score(mat, KeywordBackend())
    topics = ca.topics_for(
        {
            "driver_tree": [{"name": "Membership renewal", "children": [{"name": "Comparable sales"}]}],
            "kpis": [{"name": "Gross margin"}, {"name": "Net interest margin"}],
            "external_factors": [{"factor": "Discounters", "category": "competition"}],
        }
    )
    s = ca.summarize(record, topics)
    assert set(s["by_section"]) == {"Prepared remarks", "Q&A"} and s["complete"]
    groups = {g["name"]: g for g in s["by_group"]}
    assert groups["Analysts"]["sentences"] == 1 and groups["Management"]["sentences"] >= 6
    by_topic = {t["name"]: t for t in s["by_topic"]}
    assert (
        by_topic["Membership renewal"]["origin"] == "Stage 2 driver"
        and by_topic["Membership renewal"]["tone"] > 0
    )
    assert by_topic["Gross margin"]["sentences"] == 1
    # "competitors" matches the factor's category
    assert by_topic["Competition"]["sentences"] == 1 and by_topic["Competition"]["tone"] < 0
    # a KPI the call never mentions is listed as not discussed, not scored
    assert "Net interest margin" in [t["name"] for t in s["topics_not_discussed"]]
    assert "Net interest margin" not in by_topic
    quote = s["most_negative"][0]
    assert "sentence" in quote["location"] and quote["section"] in ("Prepared remarks", "Q&A")
    assert s["claim_type"] == "ai_generated" and "does not" in s["limits"]


def test_topics_come_from_the_industry_template_when_stage2_is_empty():
    banks = {t.name: t for t in ca.topics_for({}, ["banks"])}
    assert banks["Net interest margin"].origin == "Industry template (Banks)"
    generic = {t.name for t in ca.topics_for({}, [])}
    assert "Net interest margin" not in generic and "Operating margin" in generic  # no bank KPIs by default
    # a one-word generic term never becomes a topic pattern on its own
    assert ca.Topic("Revenue", "x", ("revenue",)).pattern() is None


def test_executive_quoted_in_a_release_counts_as_management():
    mat = er.Material(
        er.RELEASE,
        "2026-09-24",
        "r",
        [er.Part("Press release", er.RELEASE, er.prose(release_html("Third", "bad")))],
    )
    groups = {ln.group for ln in ca.lines(mat)}
    assert groups == {ca.MANAGEMENT, ca.COMPANY}
    assert any(ln.speaker == "Sam Ortiz" for ln in ca.lines(mat))


# ------------------------------------------------------------------ the job
def test_job_reads_the_release_scores_once_registers_and_proposes(run, wf, session_factory, tmp_path):
    client = fake_sec(tmp_path)
    st = job(run, session_factory, tmp_path, client)
    assert st["status"] == "done" and "press release" in st["msg"] and "proposal" in st["msg"]

    shown = call_auto.view(session_factory, run, cache_base=tmp_path / "calls")
    s = shown["summary"]
    assert s["kind"] == er.RELEASE and not s["complete"] and s["call_date"] == "2026-09-24"
    assert shown["notes"][0] == call_auto.UPLOAD_HINT  # says plainly that it is not the call
    assert [p["call_date"] for p in shown["trend"]] == ["2026-09-24", "2026-05-28", "2026-03-05"]
    # tone fell from the previous (good) quarter, like for like
    assert shown["change"]["like_for_like"] and shown["change"]["metrics"][0]["change"] < 0
    assert {t["name"] for t in s["by_topic"]} >= {"Membership renewal", "Gross margin"}

    # the release is in the run's document store as a company document, marked as fetched automatically
    stored = docs.documents(run, tmp_path / "docs")
    assert len(stored) == 1 and stored[0]["auto_source"]["accession"] == "0001-26-000004"
    assert stored[0]["report_date"] == "2026-09-24" and docs.used(stored[0])
    assert s["doc_id"] == stored[0]["doc_id"]

    # one pending Stage 2 proposal, AI-generated, with evidence; the payload is untouched
    cur = wf.current(run, StageId.BUSINESS)
    props = [p for p in cur.proposals if p.agent_id == call_auto.AGENT_ID]
    assert len(props) == 1 and props[0].claim_type == ClaimType.AI_GENERATED and props[0].decision is None
    assert props[0].evidence[0].quote and props[0].evidence[0].doc_id == stored[0]["doc_id"]
    assert cur.payload.get("earnings_call_sentiment") in (None, [])

    # a second check scores nothing, adds no document and no second proposal
    folder = tmp_path / "calls" / call_auto.marker(run, tmp_path / "calls")["ticker"]
    scored = len(list(folder.glob("*.json")))
    st = job(run, session_factory, tmp_path, client)
    assert "already scored" in st["msg"] and "proposal" not in st["msg"]
    assert len(list(folder.glob("*.json"))) == scored == 3
    assert len(docs.documents(run, tmp_path / "docs")) == 1
    assert (
        len([p for p in wf.current(run, StageId.BUSINESS).proposals if p.agent_id == call_auto.AGENT_ID]) == 1
    )

    # accepted, it is in the Stage 2 output with its topics (what later stages and the exhibit read)
    wf.decide_proposal(run, StageId.BUSINESS, props[0].proposal_id, Decision.ACCEPTED)
    accepted = wf.current(run, StageId.BUSINESS).payload["earnings_call_sentiment"]
    assert accepted[0]["call_key"] == s["call_key"] and accepted[0]["by_topic"]


def test_an_uploaded_transcript_wins_and_is_marked_complete(run, wf, session_factory, tmp_path):
    client = fake_sec(tmp_path)
    job(run, session_factory, tmp_path, client)
    transcript = (CALL + "\n") * 2  # long enough to be read as a document
    rec = docs.add_document(
        run,
        "NWF Q3 call.txt",
        transcript.encode(),
        company="Northwind Foods",
        ticker="NWF",
        report_date="2026-09-24",
        doc_type="earnings_call",
        base=tmp_path / "docs",
    )
    st = job(run, session_factory, tmp_path, client)
    assert "call transcript" in st["msg"]
    shown = call_auto.view(session_factory, run, cache_base=tmp_path / "calls")
    s = shown["summary"]
    assert s["complete"] and s["kind"] == er.TRANSCRIPT and s["doc_id"] == rec["doc_id"]
    assert "Q&A" in s["by_section"] and call_auto.UPLOAD_HINT not in shown["notes"]
    # the release series is still there for the trend, but the change is not called like for like
    assert len(shown["trend"]) == 4
    assert shown["change"] is None  # no earlier transcript to compare with


def test_an_older_transcript_does_not_hide_a_newer_release(run, session_factory, tmp_path):
    docs.add_document(
        run,
        "NWF Q1 call.txt",
        ((CALL + "\n") * 2).encode(),
        company="Northwind Foods",
        ticker="NWF",
        report_date="2026-03-05",
        doc_type="earnings_call",
        base=tmp_path / "docs",
    )
    job(run, session_factory, tmp_path, fake_sec(tmp_path))
    shown = call_auto.view(session_factory, run, cache_base=tmp_path / "calls")
    assert shown["summary"]["call_date"] == "2026-09-24" and shown["summary"]["kind"] == er.RELEASE
    assert any("before the latest results" in n for n in shown["notes"])


def test_no_release_and_no_upload_ends_with_a_clear_message(run, wf, session_factory, tmp_path):
    empty = {
        **SUBMISSIONS,
        "filings": {
            "recent": {
                "form": ["10-K"],
                "filingDate": ["2026-02-01"],
                "accessionNumber": ["0001-26-000010"],
                "items": [""],
                "primaryDocument": ["k.htm"],
            }
        },
    }
    st = job(run, session_factory, tmp_path, fake_sec(tmp_path, empty))
    assert st["status"] == "done" and "none found" in st["msg"] and "8-K" in st["msg"]
    shown = call_auto.view(session_factory, run, cache_base=tmp_path / "calls")
    assert shown["summary"] is None and shown["notes"]
    assert not [p for p in wf.current(run, StageId.BUSINESS).proposals if p.agent_id == call_auto.AGENT_ID]


def test_edgar_offline_still_reads_an_upload_and_never_raises(run, session_factory, tmp_path):
    st = job(run, session_factory, tmp_path, fake_sec(tmp_path, fail=True))
    assert st["status"] == "done" and "could not be read" in st["msg"]
    docs.add_document(
        run,
        "NWF call.txt",
        ((CALL + "\n") * 2).encode(),
        company="Northwind Foods",
        ticker="NWF",
        doc_type="earnings_call",
        base=tmp_path / "docs",
    )
    st = job(run, session_factory, tmp_path, fake_sec(tmp_path, fail=True))
    assert st["status"] == "done" and "call transcript" in st["msg"]


def test_an_approved_stage2_is_not_reopened_by_a_proposal(run, wf, session_factory, tmp_path):
    from tests.unit.test_pipeline import approve_stage

    approve_stage(wf, run, StageId.BUSINESS)
    version = wf.current(run, StageId.BUSINESS).version
    st = job(run, session_factory, tmp_path, fake_sec(tmp_path))
    assert st["status"] == "done" and "proposal" not in st["msg"]
    cur = wf.current(run, StageId.BUSINESS)
    assert cur.version == version and cur.status.value == "approved"


def test_page_parts_render_and_are_wired(run, session_factory, tmp_path, db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.components import call_auto_view as view
    from app.main import create_app
    from app.services import _factory

    job(run, session_factory, tmp_path, fake_sec(tmp_path))
    shown = call_auto.view(session_factory, run, cache_base=tmp_path / "calls")
    for stage in view.STAGES_SHOWN:
        text = json.dumps(
            [
                c.to_plotly_json() if hasattr(c, "to_plotly_json") else c
                for c in view.strip_view(stage, shown)
            ],
            default=str,
        )
        assert "not the full call" in text and "FinBERT" in text
    assert view.strip_view(StageId.BUSINESS, None) == ""
    none = view.strip_view(StageId.BUSINESS, {"summary": None, "notes": ["No earnings release found."]})
    assert "Upload the call transcript" in json.dumps([c.to_plotly_json() for c in none], default=str)

    _factory.cache_clear()
    try:
        app = create_app()
        keys = " ".join(app.callback_map)
        assert "call-auto-status" in keys and "stage-call-tone" in keys and "call-auto-send-msg" in keys
    finally:
        _factory.cache_clear()


def test_exhibit_is_offered_only_once_the_tone_is_accepted_in_stage2():
    from erw.exhibits import catalog
    from erw.exhibits.data import ReportData

    assert "call_tone" not in [c.key for c, _ in catalog.available(ReportData())]
    summary = {
        "source": "Northwind Q3 call",
        "tone": 0.2,
        "complete": False,
        "call_date": "2026-09-24",
        "by_topic": [
            {"name": "Membership renewal", "tone": 0.6, "sentences": 4},
            {"name": "Gross margin", "tone": -0.4, "sentences": 3},
            {"name": "One mention", "tone": 0.9, "sentences": 1},
        ],
    }
    d = ReportData(business={"earnings_call_sentiment": [summary]})
    assert "call_tone" in [c.key for c, _ in catalog.available(d)]
    built = catalog.build("call_tone", d)
    assert (
        built.fig is not None and "Membership renewal" in built.takeaway and "Gross margin" in built.takeaway
    )
    assert "not the full call" in built.source and "does not check facts" in built.note


def test_edgar_refusing_the_filing_pages_is_reported_as_unreachable_not_as_no_filings(
    run, session_factory, tmp_path
):
    """www.sec.gov answers 403 without a declared User-Agent while data.sec.gov still lists the filings:
    the note must say EDGAR could not be read, never that the company furnishes no 8-K."""

    def fetch(url: str, headers: dict[str, str]) -> bytes:
        if "submissions" in url:
            return json.dumps(SUBMISSIONS).encode()
        raise SecError(f"SEC returned HTTP 403 for {url} (SEC wants ERW_SEC_USER_AGENT with a contact email)")

    client = SecClient("no contact", tmp_path / "cache", min_interval=0, fetch=fetch)
    with pytest.raises(SecError):
        er.latest(client, CIK, SUBMISSIONS)
    st = job(run, session_factory, tmp_path, client)
    assert "could not be read" in st["msg"] and "403" in st["msg"] and "ERW_SEC_USER_AGENT" in st["msg"]
    assert "No earnings release found" not in st["msg"]


def test_exhibits_refused_while_the_index_is_served_is_unreachable_too(run, session_factory, tmp_path):
    """The filing index can come from the cache (or be served) while every exhibit is refused. That is
    still "could not read": it must not turn into "the filing has no readable exhibit" and from there
    into "the company furnishes no results 8-K"."""

    def fetch(url: str, headers: dict[str, str]) -> bytes:
        if "submissions" in url:
            return json.dumps(SUBMISSIONS).encode()
        if url.endswith("-index.htm"):
            accession = next(a for a in RELEASES if a.replace("-", "") in url)
            return index_html(accession).encode()
        raise SecError(f"SEC returned HTTP 403 for {url} (SEC wants ERW_SEC_USER_AGENT with a contact email)")

    client = SecClient("no contact", tmp_path / "cache", min_interval=0, fetch=fetch)
    ref = er.result_filings(SUBMISSIONS, 1)[0]
    with pytest.raises(SecError):
        er.material(client, CIK, ref, "Northwind Foods")
    with pytest.raises(SecError):
        er.latest(client, CIK, SUBMISSIONS)
    st = job(run, session_factory, tmp_path, client)
    assert "could not be read" in st["msg"] and "403" in st["msg"]
    assert "No earnings release found" not in st["msg"]


def test_extreme_passages_are_the_companys_and_questions_are_listed_apart():
    mat = er.Material(
        er.TRANSCRIPT, "2026-09-25", "Northwind call", [er.Part("Call transcript", er.TRANSCRIPT, CALL)]
    )
    s = ca.summarize(ca.score(mat, KeywordBackend()))
    quoted = [*s["most_negative"], *s["most_positive"]]
    assert quoted and all(q["group"] == ca.MANAGEMENT for q in quoted)
    assert [q["speaker"] for q in s["analyst_questions"]] == ["Dana Kim"]
    assert "weak results" in s["analyst_questions"][0]["text"]
    # tone by group still counts the questions
    assert {g["name"] for g in s["by_group"]} == {ca.MANAGEMENT, ca.ANALYSTS}


def test_a_transcript_uploaded_while_the_job_runs_makes_the_next_check_due(run, session_factory, monkeypatch):
    """The job registers the release it fetched (that file counts as read); a transcript the analyst adds
    while it runs was not read, so the next page refresh starts the job again instead of waiting for the
    half-hourly recheck."""
    from erw.ingest import sec

    folder = docs._dir(run)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "doc_before.json").write_text("{}", encoding="utf-8")
    jobs: list[str] = []

    def fake_job(run_id, session_factory, client=None, **kw):
        jobs.append(run_id)
        if len(jobs) == 1:
            (folder / "doc_release.json").write_text("{}", encoding="utf-8")  # the job's own release
            call_auto._save_marker(run_id, {"registered": {"2026-09-10_press_release": "doc_release"}})
            (folder / "doc_upload.json").write_text("{}", encoding="utf-8")  # the analyst's, mid-job
        return {}

    monkeypatch.setattr(call_auto, "run_job", fake_job)
    monkeypatch.setattr(sec, "default_client", lambda: None)
    monkeypatch.setattr(call_auto, "_CHECKED", {})
    monkeypatch.setattr(call_auto, "_THREADS", {})

    def check() -> None:
        call_auto.ensure(run, session_factory)
        thread = call_auto._THREADS.get(run)
        if thread is not None:
            thread.join(10)

    check()
    assert jobs == [run]
    check()  # the upload was not read: due again
    assert jobs == [run, run]
    check()  # nothing new since: not due
    assert jobs == [run, run]
