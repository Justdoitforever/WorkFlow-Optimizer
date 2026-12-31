"""Press releases on an investor-relations site: found only where reading is allowed, dated and in the
window; a site that cannot be read gives nothing and says why."""

# ruff: noqa: E501 - fixture text is kept as the documents write it

from __future__ import annotations

import pytest

from erw.ingest import ir_news
from erw.ingest.ir_site import IrError, IrReader

SITE = "https://ir.acme.example/"
TERMS = (
    "<html><body><p>"
    + " ".join(["These terms govern your use of this website and its content."] * 40)
    + "</p></body></html>"
)
START = '<html><body><a href="/news">Press Releases</a> <a href="/terms">Terms of Use</a> <a href="/careers">Careers</a></body></html>'
NEWS = """<html><body><ul>
<li><span>October 20, 2026</span> <a href="/news/q3">Acme Reports Third Quarter 2026 Results</a></li>
<li><span>Nov 12, 2026</span> <a href="/news/office">Acme Opens New Office in Austin</a></li>
<li><span>January 5, 2025</span> <a href="/news/old">Acme Announces Something From Long Ago</a></li>
<li><a href="/news/nodate">Acme Statement That Carries No Date</a></li>
<li><span>Nov 13, 2026</span> <a href="/news/more">Read more</a></li>
<li><span>Nov 14, 2026</span> <a href="https://other.example/news/x">Another Company Reports Its Own Results Today</a></li>
<li><span>December 25, 2027</span> <a href="/news/future">Acme to Host Investor Day Next Year</a></li>
</ul></body></html>"""


def reader(tmp_path, pages, asked=None):
    def fetch(url):
        if asked is not None:
            asked.append(url)
        if url not in pages:
            raise IrError(f"HTTP 404 for {url}", 404)
        body = pages[url]
        if isinstance(body, Exception):
            raise body
        return body.encode()

    return IrReader(cache_dir=tmp_path, fetch=fetch, sleep=lambda s: None)


@pytest.fixture
def pages():
    return {
        "https://ir.acme.example/robots.txt": "User-agent: *\nAllow: /\n",
        SITE: START,
        "https://ir.acme.example/terms": TERMS,
        "https://ir.acme.example/news": NEWS,
    }


def test_dated_headlines_in_the_window(tmp_path, pages):
    res = ir_news.releases(reader(tmp_path, pages), [SITE], since="2026-09-01", until="2026-12-01")
    assert res.read and res.pages == 2
    assert [(r.date, r.headline) for r in res.releases] == [
        ("2026-11-12", "Acme Opens New Office in Austin"),
        ("2026-10-20", "Acme Reports Third Quarter 2026 Results"),
    ]
    assert res.releases[1].url == "https://ir.acme.example/news/q3"
    assert "2 press release(s)" in res.status()


def test_robots_txt_that_disallows_stops_the_reader_before_any_page(tmp_path, pages):
    pages["https://ir.acme.example/robots.txt"] = "User-agent: *\nDisallow: /\n"
    asked: list[str] = []
    res = ir_news.releases(reader(tmp_path, pages, asked), [SITE], since="2026-09-01")
    assert not res.read and res.releases == [] and "robots.txt" in res.skipped
    assert asked == ["https://ir.acme.example/robots.txt"]
    assert "not read" in res.status() and "no press release" not in res.status().lower()


def test_terms_that_forbid_robots_stop_the_reader(tmp_path, pages):
    pages["https://ir.acme.example/terms"] = TERMS.replace(
        "</p>", " You may not use any robot, spider or other automatic device to access the site.</p>"
    )
    asked: list[str] = []
    res = ir_news.releases(reader(tmp_path, pages, asked), [SITE], since="2026-09-01")
    assert not res.read and res.releases == [] and "forbid automated access" in res.skipped
    assert "https://ir.acme.example/news" not in asked


def test_terms_that_cannot_be_found_stop_the_reader(tmp_path, pages):
    pages[SITE] = '<html><body><a href="/news">Press Releases</a></body></html>'
    res = ir_news.releases(reader(tmp_path, pages), [SITE], since="2026-09-01")
    assert not res.read and "no terms of use could be found" in res.skipped


def test_a_site_that_cannot_be_reached_or_is_not_known(tmp_path, pages):
    pages[SITE] = IrError("could not reach https://ir.acme.example/ (timed out)")
    res = ir_news.releases(reader(tmp_path, pages), [SITE], since="2026-09-01")
    assert not res.read and "could not be read" in res.skipped and res.releases == []
    none = ir_news.releases(reader(tmp_path, pages), [], since="2026-09-01")
    assert "no investor-relations site was found" in none.skipped


def test_a_list_drawn_by_javascript_is_said_to_be_unread_not_empty(tmp_path, pages):
    pages["https://ir.acme.example/news"] = (
        "<html><body><div id='app'></div><script>load()</script></body></html>"
    )
    res = ir_news.releases(reader(tmp_path, pages), [SITE], since="2026-09-01")
    assert res.read and res.releases == []
    assert "no dated press-release links were found" in res.status() and "SEC filings only" in res.status()


def test_release_text_is_the_pages_prose_and_a_refusal_raises(tmp_path, pages):
    pages["https://ir.acme.example/news/office"] = (
        "<html><body><p>Acme Corp today opened a new office in Austin, Texas, where it plans to hire 300 engineers over two years.</p></body></html>"
    )
    r = reader(tmp_path, pages)
    assert "hire 300 engineers" in ir_news.release_text(r, "https://ir.acme.example/news/office")
    with pytest.raises(IrError):
        ir_news.release_text(r, "https://ir.acme.example/news/missing")
