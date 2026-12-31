"""Press releases on a company's own investor-relations site, for the news alerts.

Built on :mod:`erw.ingest.ir_site`, with the same rules and the same gate, for any company:

1. find the IR site (EDGAR's ``investorWebsite`` / ``website`` and the links in the company's releases);
2. **check that automated reading is allowed** before anything else is read: ``robots.txt`` of every
   host, then the site's terms of use. A prohibition, or terms that cannot be found or read, stops the
   reader for that company with the reason;
3. look for the news list: the IR start page and the pages it links as "News", "Press releases" or
   "Newsroom" (at most :data:`MAX_LIST_PAGES`, one link deep, on the company's own domain);
4. keep links that read like a headline and carry a date (beside the link, in its text or in its
   address) inside the window.

A release's page is read only for its summary (:func:`release_text`), through the same cached, polite
reader. When the site cannot be read, is blocked, or shows no dated releases (many lists are drawn by
JavaScript), nothing is proposed from it and the result says why: that is "the site was not read", never
"the company issued no press release".
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field

from erw.ingest import earnings_release as er
from erw.ingest import ir_site
from erw.ingest.ir_site import IrError, IrReader

MAX_LIST_PAGES = 4
MAX_RELEASES = 25
MIN_WORDS = 4

_NEWS_LINK = re.compile(
    r"\b(?:press[\s_-]*releases?|news[\s_-]*releases?|news(?:room)?|latest\s+news|media[\s_-]*(?:center|centre)|"
    r"financial[\s_-]*(?:news|releases))\b",
    re.I,
)
_NOT_HEADLINE = re.compile(
    r"^(?:read\s+more|view\s+(?:all|more|press|release)|more|download|pdf|webcast|listen|learn\s+more|"
    r"press\s+releases?|news(?:room)?|all\s+news|subscribe|email\s+alerts?|rss|next|previous|share)\b",
    re.I,
)


@dataclass(frozen=True)
class Release:
    url: str
    headline: str
    date: str  # YYYY-MM-DD


@dataclass
class IrNews:
    site: str = ""
    releases: list[Release] = field(default_factory=list)
    skipped: str = ""  # why the site was not read ("" when it was)
    notes: list[str] = field(default_factory=list)
    pages: int = 0

    @property
    def read(self) -> bool:
        return bool(self.site) and not self.skipped

    def status(self) -> str:
        """One sentence for the company's check: what the IR site gave, or why it gave nothing."""
        host = urllib.parse.urlsplit(self.site).netloc or self.site
        if self.skipped:
            return f"Investor-relations site not read{f' ({host})' if host else ''}: {self.skipped}."
        if not self.releases:
            return (
                f"Investor-relations site {host} read ({self.pages} page{'s' if self.pages != 1 else ''}): "
                "no dated press-release links were found on it (the list may be drawn by JavaScript), so "
                "press releases come from SEC filings only."
            )
        return f"Investor-relations site {host}: {len(self.releases)} press release(s) in the window."


def _headline(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip(" -–|")
    # a date at the start of the link text is the list's date column, not the headline
    text = re.sub(
        r"^(?:[A-Z][a-z]{2,8}\.?\s+\d{1,2},?\s+20\d\d|\d{1,2}/\d{1,2}/20\d\d|20\d\d-\d\d-\d\d)\s*[-–|:]?\s*",
        "",
        text,
    )
    return text


def _nearest_date(before: str) -> str:
    """The date closest before a link: in a list of rows, the row's own date, not its neighbour's."""
    for tail in (30, 45, 60, 80):
        found = ir_site.date_in(before[-tail:])
        if found:
            return found
    return ""


def list_links(html: str, page: str, domain: str, since: str) -> list[Release]:
    """Dated headline links on one page, newest first."""
    out: dict[str, Release] = {}
    for href, text, before in ir_site.links(html, page):
        host = urllib.parse.urlsplit(href).netloc.lower()
        head = _headline(text)
        if len(head.split()) < MIN_WORDS or len(head) > 300 or _NOT_HEADLINE.match(head):
            continue
        if ir_site.registrable(host) != domain and not ir_site._VENDOR.search(host):
            continue  # another company's site
        if ir_site._AVOID.search(urllib.parse.urlsplit(href).path) and not href.lower().endswith(".pdf"):
            continue
        # the date beside the link (its row), else in its own text, else in its address
        when = _nearest_date(before) or ir_site.date_in(text) or ir_site.date_in(urllib.parse.unquote(href))
        if not when or (since and when < since):
            continue
        if href not in out:
            out[href] = Release(href, head, when)
    return sorted(out.values(), key=lambda r: r.date, reverse=True)


def releases(
    reader: IrReader,
    candidates: list[str],
    *,
    since: str = "",
    until: str = "",
    max_releases: int = MAX_RELEASES,
) -> IrNews:
    """The company's press releases dated in the window. Never raises: what could not be done is in
    ``skipped`` and ``notes``."""
    res = IrNews()
    if not candidates:
        res.skipped = "no investor-relations site was found in EDGAR or in the company's releases"
        return res
    try:
        start, html, notes = ir_site.find_site(reader, candidates)
    except Exception as exc:  # noqa: BLE001 - one site's failure never stops the check
        res.site = candidates[0]
        res.skipped = f"it could not be read ({type(exc).__name__}: {exc})"
        return res
    if not start:
        res.site = candidates[0]
        why = (
            notes[0].rstrip(".")
            if notes
            else "none of the addresses found leads to an investor-relations page"
        )
        res.skipped = f"it could not be read: {why}"
        return res
    res.site, res.notes = start, list(notes)
    host = urllib.parse.urlsplit(start).netloc.lower()
    domain = ir_site.registrable(host)
    home = f"https://www.{domain}/"
    for cand in candidates:
        c = urllib.parse.urlsplit(cand).netloc.lower()
        if c.startswith("www.") and ir_site.registrable(c) == domain:
            home = cand
            break
    try:
        ok, _terms, why = ir_site.terms_check(reader, start, html, home)
    except Exception as exc:  # noqa: BLE001
        ok, why = False, f"its terms of use could not be checked ({type(exc).__name__}: {exc})"
    if not ok:
        res.skipped = why
        return res
    pages: list[tuple[str, str]] = [(start, html)]
    seen = {start}
    for href, text, _before in ir_site.links(html, start):
        if len(pages) >= MAX_LIST_PAGES:
            break
        parts = urllib.parse.urlsplit(href)
        label = f"{text} {urllib.parse.unquote(parts.path)}"
        if (
            href in seen
            or ir_site.registrable(parts.netloc.lower()) != domain
            or not _NEWS_LINK.search(label)
        ):
            continue
        if re.search(r"\.(?:pdf|docx?|pptx?|xlsx?)$", parts.path, re.I) or len(text.split()) > 6:
            continue  # a document or a headline, not the list
        seen.add(href)
        try:
            pages.append((href, reader.text(href)))
        except IrError:
            continue
    res.pages = len(pages)
    found: dict[str, Release] = {}
    for url, body in pages:
        for rel in list_links(body, url, domain, since):
            if until and rel.date > until:
                continue  # a date in the future is an event announcement's date, not a release date
            found.setdefault(rel.url, rel)
    res.releases = sorted(found.values(), key=lambda r: r.date, reverse=True)[:max_releases]
    return res


def release_text(reader: IrReader, url: str) -> str:
    """The prose of one release page (HTML or PDF). Raises :class:`IrError` when it cannot be read."""
    body = reader.raw(url, ir_site.DOC_MAX_AGE_S)
    if body[:5] == b"%PDF-":
        from erw.ingest import pdf_pages

        read = pdf_pages.read_pdf(body, ocr=False)
        return "\n\n".join(p.text for p in read.pages)
    return er.prose(body.decode("utf-8", errors="replace"))


__all__ = ["IrNews", "Release", "list_links", "release_text", "releases"]
