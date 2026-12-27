"""The investor-relations site reader: finding the IR site, the robots.txt and terms-of-use gate, finding
transcript and prepared-remarks links, reading and dating them, caching, and the gaps it reports. A small
synthetic site served by a fake fetcher: nothing is downloaded.
"""

from __future__ import annotations

import json
from datetime import date

from erw.ingest import earnings_release as er
from erw.ingest import ir_site as ir
from erw.services import competitor_scan as cs
from tests.unit.stage2.test_competitor_scan import CIK, fake

IR = "https://investors.northwind.example"
WWW = "https://www.northwind.example"
SINCE = "2021-09-01"

ROBOTS_OK = "User-agent: *\nDisallow: /search\nCrawl-delay: 5\n"
TERMS_OK = (
    "<html><body><h1>Terms of Use</h1><p>"
    + (
        "These terms govern your use of this website. You may view and print pages for your own information. "
        "Northwind Design may change these terms at any time, and the laws of Delaware apply. " * 30
    )
    + "</p></body></html>"
)
TERMS_LIST = TERMS_OK.replace(
    "</p></body>",
    " When using the site you agree not to: copy the design of the site; "
    "use any robots, spiders or other automated means to access the site or its content; "
    "or upload harmful code.</p></body>",
)


def home(extra: str = "") -> str:
    return f"""<html><body><nav><a href="{IR}/financials/quarterly-results/">Quarterly Results</a>
<a href="{IR}/events-and-presentations/">Events &amp; Presentations</a>
<a href="{IR}/careers/">Careers</a><a href="https://www.northwind.example/legal/terms-of-use">Terms of Use</a>
<a href="/privacy">Privacy Policy</a>{extra}</nav></body></html>"""


RESULTS = f"""<html><body><h2>Quarterly results</h2><table>
<tr><td>Q2 FY2026</td><td><a href="{IR}/files/q2-fy2026-earnings-call-transcript.htm">
  Earnings call transcript</a></td>
<td><a href="{IR}/files/q2-fy2026-press-release.pdf">Press release</a></td></tr>
<tr><td>Q4 FY2023</td><td><a href="{IR}/files/q4fy23-prepared-remarks.htm">Prepared remarks</a></td></tr>
<tr><td>Q4 FY2018</td><td><a href="{IR}/files/q4fy18-transcript.htm">Transcript</a></td></tr>
<tr><td>Q3 FY2022</td><td><a href="{IR}/files/q3-transcript.htm">Transcript</a></td></tr>
<tr><td><a href="{IR}/private/transcript-2024.htm">Transcript (members)</a></td></tr>
</table><a href="{IR}/financials/quarterly-results/2016/">2016 archive</a></body></html>"""
EVENTS = "<html><body><h2>Events</h2><p>Webcasts and slides only.</p></body></html>"

WORDS = (
    "Revenue grew in every region this quarter, and subscription revenue grew faster than the market. "
    "We keep investing in the product and in our sales teams, and margins expanded again. "
) * 20


def transcript(when: str, qa: bool = True) -> str:
    body = (
        f"<p>Northwind Design earnings conference call, {when}</p><p>Operator</p>"
        "<p>Good afternoon and thank you for standing by.</p>"
        "<p>Jane Rivera -- Chief Executive Officer</p>"
        "<p>Our win rates against Contoso Systems reached a record, and we keep displacing Tailspin Toys.</p>"
        f"<p>{WORDS}</p>"
    )
    if qa:
        body += (
            "<p>Question-and-Answer Session</p><p>Operator</p><p>Our first question comes from Sam Lee.</p>"
        )
    return f"<html><body>{body}</body></html>"


REMARKS = (
    "<html><body><p>Northwind Design prepared remarks, November 30, 2023</p><p>Good afternoon.</p>"
    f"<p>Jane Rivera -- Chief Executive Officer</p><p>{WORDS}</p></body></html>"
)


WWW_HOME = "<html><body><a href='/legal/terms-of-use'>Terms of Use</a></body></html>"


def site(
    robots: str | Exception = ROBOTS_OK,
    terms: str | Exception = TERMS_OK,
    home_html: str | None = None,
    www_html: str = WWW_HOME,
):
    """A fake fetcher for the synthetic company, and the list of URLs it was asked for."""
    asked: list[str] = []
    pages: dict[str, str | Exception] = {
        f"{IR}/": home_html if home_html is not None else home(),
        f"{IR}/financials/quarterly-results/": RESULTS,
        f"{IR}/events-and-presentations/": EVENTS,
        f"{IR}/files/q2-fy2026-earnings-call-transcript.htm": transcript("June 15, 2026"),
        f"{IR}/files/q4fy23-prepared-remarks.htm": REMARKS,
        f"{IR}/files/q4fy18-transcript.htm": transcript("November 29, 2018"),
        f"{IR}/files/q3-transcript.htm": transcript("2022-09-01"),
        f"{IR}/private/transcript-2024.htm": transcript("March 1, 2024"),
        f"{WWW}/legal/terms-of-use": terms,
        f"{WWW}/": www_html,
    }

    def fetch(url: str) -> bytes:
        asked.append(url)
        if url.endswith("/robots.txt"):
            body = robots if "investors." in url else ROBOTS_OK
        else:
            if url not in pages:
                raise ir.IrError(f"HTTP 404 for {url}", 404)
            body = pages[url]
        if isinstance(body, Exception):
            raise body
        return body.encode("utf-8")

    return fetch, asked


def reader(tmp_path, fetch, sleeps=None):
    return ir.IrReader(
        cache_dir=tmp_path,
        fetch=fetch,
        clock=lambda: 0.0,
        sleep=(sleeps.append if sleeps is not None else (lambda s: None)),
    )


def run(tmp_path, **kw):
    fetch, asked = site(**kw)
    res = ir.transcripts(reader(tmp_path, fetch), [f"{IR}/"], company="Northwind Design", since=SINCE)
    return res, asked


# ------------------------------------------------------------------ finding the site
def test_ir_site_is_found_from_edgar_and_release_links_not_standards_bodies():
    sub = {"website": "", "investorWebsite": ""}
    texts = [
        'Contact: <a href="https://investors.northwind.example/news/">investors.northwind.example</a> '
        "Schema http://www.xbrl.org/2003/instance http://www.w3.org/1999/xhtml https://www.sec.gov/ "
        "Read more at ir.the event (a sentence) and at https://www.businesswire.com/news/home/1 "
        "and https://www.northwind.example/products",
        "Webcast: https://investors.northwind.example/events/ and https://edge.media-server.com/mmc/p/abc",
    ]
    cands = ir.ir_candidates(sub, texts)
    assert cands[0] == f"{IR}/"
    assert f"{WWW}/" in cands
    assert not any(
        x in c for c in cands for x in ("xbrl", "w3.org", "sec.gov", "businesswire", "media-server")
    )
    assert not any("ir.the" in c for c in cands)
    assert (
        ir.ir_candidates({"investorWebsite": "https://ir.example.com/"}, [])[0] == "https://ir.example.com/"
    )


def test_corporate_home_page_investors_link_is_followed(tmp_path):
    fetch, _asked = site()
    pages = {f"{WWW}/": f'<html><a href="{IR}/">Investors</a><a href="/shop">Shop</a></html>'}

    def f(url):
        return pages[url].encode() if url in pages else fetch(url)

    start, html, _notes = ir.find_site(reader(tmp_path, f), [f"{WWW}/"])
    assert start == f"{IR}/" and "Quarterly Results" in html


# ------------------------------------------------------------------ the access gate
def test_reads_transcripts_and_remarks_in_the_window_dated_and_labelled(tmp_path):
    sleeps: list[float] = []
    fetch, asked = site()
    res = ir.transcripts(reader(tmp_path, fetch, sleeps), [f"{IR}/"], company="Northwind Design", since=SINCE)
    got = {m.call_date: m for m in res.materials}
    assert set(got) == {"2026-06-15", "2023-11-30", "2022-09-01", "2024-03-01"}  # 2018 is outside the window
    assert got["2026-06-15"].kind == er.TRANSCRIPT and got["2026-06-15"].origin == "ir"
    assert got["2023-11-30"].kind == er.REMARKS
    assert "investor-relations site" in got["2026-06-15"].source
    assert got["2026-06-15"].period == "Q2 FY2026"
    assert res.terms_url.endswith("/legal/terms-of-use")
    assert f"{IR}/careers/" not in asked  # not a results page
    assert not any("2016" in u for u in asked)  # an archive for years before the window
    assert not any(u.endswith(".pdf") for u in asked)  # a press release is not a transcript
    assert sleeps and min(sleeps) >= 5  # robots.txt asked for 5 seconds between requests
    assert "2022 to 2026" in ir.summary(res)
    n = len(asked)
    ir.transcripts(reader(tmp_path, fetch), [f"{IR}/"], company="Northwind Design", since=SINCE)
    assert [u for u in asked[n:] if "/files/" in u] == []  # documents come from the cache the second time


def test_a_path_robots_txt_disallows_is_never_fetched(tmp_path):
    res, asked = run(tmp_path, robots="User-agent: *\nDisallow: /private/\n")
    assert f"{IR}/private/transcript-2024.htm" not in asked
    assert "2024-03-01" not in {m.call_date for m in res.materials}
    assert any("disallows /private/" in n for n in res.notes)


def test_robots_txt_that_forbids_the_reader_stops_it(tmp_path):
    res, asked = run(tmp_path, robots="User-agent: *\nDisallow: /\n")
    assert res.materials == [] and res.skipped
    assert not any("/files/" in u for u in asked)


def test_robots_txt_comment_forbidding_automated_access_stops_it(tmp_path):
    robots = (
        "# The use of robots or other automated means to access this site without the express "
        "permission of Northwind is strictly prohibited.\nUser-agent: *\nDisallow: /search\n"
    )
    res, asked = run(tmp_path, robots=robots)
    assert res.materials == [] and "strictly prohibited" in res.skipped
    assert asked == [f"{IR}/robots.txt"]


def test_an_ordinary_robots_txt_comment_is_not_a_prohibition(tmp_path):
    robots = '# By telling these "robots" where not to go on your site, you save bandwidth.\n' + ROBOTS_OK
    res, _asked = run(tmp_path, robots=robots)
    assert res.materials and not res.skipped


def test_robots_txt_refused_or_unreadable_means_the_site_is_skipped(tmp_path):
    for err, word in (
        (ir.IrError("HTTP 403", 403), "refuses robots.txt"),
        (ir.IrError("timed out"), "could not be read"),
    ):
        res, asked = run(tmp_path / word.replace(" ", "_"), robots=err)
        assert res.materials == [] and word in res.skipped
        assert not any("/files/" in u or u.endswith("quarterly-results/") for u in asked)


def test_terms_forbidding_robots_in_a_list_stop_it_and_are_quoted(tmp_path):
    res, asked = run(tmp_path, terms=TERMS_LIST)
    assert res.materials == []
    assert "terms of use forbid automated access" in res.skipped and "use any robots, spiders" in res.skipped
    assert not any("/files/" in u for u in asked)


def test_no_terms_or_unreadable_terms_mean_nothing_confirms_it_is_allowed(tmp_path):
    no_link = home().replace(
        '<a href="https://www.northwind.example/legal/terms-of-use">Terms of Use</a>', ""
    )
    res, asked = run(tmp_path / "none", home_html=no_link, www_html="<html><body>Shop</body></html>")
    assert res.materials == [] and "no terms of use could be found" in res.skipped
    res, asked = run(tmp_path / "broken", terms=ir.IrError("HTTP 500", 500))
    assert res.materials == [] and "could not be read" in res.skipped
    assert not any("/files/" in u for u in asked)


def test_an_unreachable_site_says_so_and_proposes_nothing(tmp_path):
    def down(url):
        raise ir.IrError(f"could not reach {url}")

    res = ir.transcripts(reader(tmp_path, down), [f"{IR}/"], company="Northwind Design", since=SINCE)
    assert res.materials == [] and "could not be read" in res.skipped
    assert ir.summary(res).startswith("Investor-relations site skipped")
    assert ir.transcripts(reader(tmp_path, down), [], since=SINCE).skipped.startswith("no investor-relations")


def test_terms_linked_only_from_the_corporate_home_page_are_read(tmp_path):
    no_link = home().replace(
        '<a href="https://www.northwind.example/legal/terms-of-use">Terms of Use</a>', ""
    )
    res, _asked = run(tmp_path, home_html=no_link, terms=TERMS_LIST)
    assert res.materials == [] and "use any robots, spiders" in res.skipped


def test_terms_sentence_detection():
    assert ir.forbidding_sentence("You may not use any robot, spider or scraper to access the Website.")
    assert ir.forbidding_sentence("Data mining of our content is prohibited.")
    assert not ir.forbidding_sentence("Our robots build cars in Ohio. We value your privacy.")
    assert not ir.forbidding_sentence("Cookies help the site work; you may not see some pages without them.")


def test_dates_and_quarters():
    assert ir.date_in("call held on Nov. 30, 2023 at 5pm") == "2023-11-30"
    assert ir.date_in("q3-2022-09-01.pdf") == "2022-09-01"
    assert ir.date_in("no date here") == ""
    assert ir.quarter_in("adbe-q3fy25-transcript.pdf") == "Q3 FY2025"
    assert ir.quarter_in("Fourth Quarter Fiscal 2024 results") == "Q4 FY2024"


# ------------------------------------------------------------------ the competitor scan
def sec_with_ir(tmp_path):
    sec = fake(tmp_path / "sec")
    real = sec.submissions

    def submissions(cik):
        data = dict(real(cik))
        data["investorWebsite"] = f"{IR}/"
        return data

    sec.submissions = submissions  # type: ignore[method-assign]
    return sec


def test_scan_reads_the_ir_site_and_states_the_years_it_covers(tmp_path):
    sec = sec_with_ir(tmp_path)
    fetch, _asked = site()
    res = cs.run(
        "NWD",
        cik=CIK,
        company="Northwind Design",
        client=sec,
        cache_base=tmp_path / "scan",
        today=date(2026, 12, 1),
        ir=reader(tmp_path / "ir", fetch),
    )
    ir_docs = [m for m in res["materials"] if m["origin"] == "ir"]
    assert {m["date"] for m in ir_docs} >= {"2026-06-15", "2022-09-01"}
    names = {c["name"]: c for c in res["competitors"]}
    assert "Tailspin Toys Inc" in names
    quote = next(q for q in names["Tailspin Toys Inc"]["quotes"] if q["origin"] == "ir")
    assert cs.source_ref(quote).url.startswith(IR)
    text = " ".join(res["notes"])
    assert "Investor-relations site investors.northwind.example" in text
    assert "Call transcripts found for" in res["coverage"]["summary"]
    json.dumps(res)


def test_scan_skipping_a_blocked_ir_site_says_why_and_adds_nothing(tmp_path):
    fetch, _asked = site(terms=TERMS_LIST)
    mats, notes, _since = cs.gather(
        "NWD",
        CIK,
        "Northwind Design",
        sec_with_ir(tmp_path),
        today=date(2026, 12, 1),
        ir=reader(tmp_path, fetch),
    )
    assert [m for m in mats if m.origin == "ir"] == []
    assert any("Investor-relations site skipped" in n and "terms of use forbid" in n for n in notes)
    assert [m for m in mats if m.origin == "edgar"]  # the SEC filings are still read


def test_an_ir_copy_of_a_call_already_read_is_not_counted_twice():
    def mat(day, kind, origin):
        return er.Material(kind=kind, call_date=day, source=origin, origin=origin)

    edgar = [mat("2026-06-15", er.REMARKS, "edgar"), mat("2025-06-15", er.TRANSCRIPT, "edgar")]
    extra = [mat("2026-06-15", er.TRANSCRIPT, "ir"), mat("2025-06-15", er.TRANSCRIPT, "ir")]
    out = cs.merge_ir(edgar, extra)
    assert sorted((m.call_date, m.origin) for m in out) == [("2025-06-15", "edgar"), ("2026-06-15", "ir")]


def test_several_ir_documents_of_one_day_are_one_call_with_every_part():
    def doc(name):
        return er.Material(
            kind=er.TRANSCRIPT,
            call_date="2025-05-19",
            source=name,
            parts=[er.Part(name, er.TRANSCRIPT, name)],
            origin="ir",
        )

    out = cs.merge_ir([], [doc("session 1"), doc("session 2"), doc("session 3")])
    assert len(out) == 1 and [p.label for p in out[0].parts] == ["session 1", "session 2", "session 3"]
    assert "2 more document(s)" in out[0].source


def test_the_ir_site_is_found_from_links_in_the_filed_release_html(tmp_path):
    sec = fake(tmp_path / "sec")  # its submissions name no website
    mats, _notes, _since = cs.gather("NWD", CIK, "Northwind Design", sec, today=date(2026, 12, 1))
    html = cs.release_html(sec, CIK, mats)
    assert html and "Northwind Design" in " ".join(html)
    assert cs.release_html(None, CIK, mats) == []
