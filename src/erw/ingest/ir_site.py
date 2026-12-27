"""Earnings-call transcripts and prepared remarks on the company's own investor-relations site.

Many companies post each quarter's call transcript, or the prepared remarks, as a PDF or a page on their
investor-relations (IR) site. This reader finds them, for any company, without knowing any site:

1. **Find the IR site.** From EDGAR (the ``investorWebsite`` / ``website`` fields of the company's
   submissions) and from the links in its own earnings releases ("ir.example.com",
   "investors.example.com", "example.com/investor-relations"). If only the corporate site is known, its
   home page's "Investors" link.
2. **Check that automated reading is allowed**, before anything else is read:
   * ``robots.txt`` of every host read (the IR host, a document host such as a CDN): a path it
     disallows for this reader or for all robots is not fetched; a robots.txt that answers 401/403 means
     the whole host is off limits; one that cannot be read at all means the host is skipped (unknown is
     not "allowed"). A robots.txt whose comments forbid automated access ("the use of robots ... without
     express permission ... is prohibited") counts as a prohibition too.
   * **The site's terms of use**: the terms page linked from the IR home page (or the corporate home
     page). A sentence that forbids robots, spiders, scraping, crawling, data mining or "automated means"
     stops the reader for that company, with the sentence quoted. Terms that cannot be found or read
     also stop it: nothing confirms that automated reading is allowed.
   * The crawl delay a robots.txt asks for is kept (at least :data:`MIN_INTERVAL_S` between requests).
3. **Find the documents.** From the IR home page, follow links that lead to quarterly results, earnings,
   events, presentations or archives (at most :data:`MAX_PAGES` pages, two links deep, on the company's
   own domain). Keep links whose text or address says transcript, prepared remarks or call script.
4. **Read them** (PDF or HTML), date them (a date in the document, else in the link), keep those in the
   window, and label each a transcript (operator, Q&A) or prepared remarks.

Pages are cached for a day and documents for 30 days under ``data/cache/ir/<host>/``. Requests carry a
plain user agent (:data:`USER_AGENT`), no personal contact details. When a site cannot be read, is
blocked, or its terms forbid automated reading, the reader proposes nothing for it and says why.
"""

from __future__ import annotations

import hashlib
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from erw.ingest import earnings_release as er

AGENT = "erw-ir-reader"
USER_AGENT = f"Mozilla/5.0 (compatible; {AGENT}/1.0; personal equity-research tool)"
MIN_INTERVAL_S = 2.0
MAX_PAGES = 30
MAX_DOCS = 40
PAGE_MAX_AGE_S = 86400
DOC_MAX_AGE_S = 30 * 86400
ROBOTS_MAX_AGE_S = 86400


class IrError(RuntimeError):
    """A page could not be read (refused, not found, unreachable)."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


Fetcher = Callable[[str], bytes]


def _urllib_fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - http(s) only, checked by caller
            return bytes(resp.read())
    except urllib.error.HTTPError as exc:
        raise IrError(f"HTTP {exc.code} for {url}", exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise IrError(f"could not reach {url} ({exc})") from exc


# ------------------------------------------------------------------ links in HTML
_BLOCKS = {"tr", "li", "p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "td", "table"}


class _Links(HTMLParser):
    """(href, anchor text, the text just before it in the page) for every link."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []
        self._recent: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._text = []
            title = dict(attrs).get("title") or dict(attrs).get("aria-label") or ""
            if title:
                self._text.append(title)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href is not None:
            text = re.sub(r"\s+", " ", " ".join(self._text)).strip()
            before = re.sub(r"\s+", " ", " ".join(self._recent))[-240:]
            self.links.append((self._href, text, before))
            self._recent.append(text)
            self._href = None

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._href is not None:
            self._text.append(data)
        elif data.strip():
            self._recent.append(data.strip())
            if len(self._recent) > 40:
                self._recent = self._recent[-40:]


def links(html: str, base: str) -> list[tuple[str, str, str]]:
    """Absolute http(s) links of a page: (url, anchor text, text before it)."""
    p = _Links()
    try:
        p.feed(html)
        p.close()
    except Exception:  # noqa: BLE001 - a malformed page gives the links read so far
        pass
    out = []
    for href, text, before in p.links:
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urllib.parse.urljoin(base, href.strip()).split("#")[0]
        if url.startswith(("http://", "https://")):
            out.append((url, text, before))
    return out


# ------------------------------------------------------------------ finding the IR site
_URL = re.compile(
    r"https?://[^\s\"'<>()\[\]&]+"
    r"|\b(?:www\.|ir\.|investors?\.)[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,6}\b[^\s\"'<>()\[\]&]*",
    re.I,
)
# standards bodies and regulators whose addresses fill inline XBRL and legal boilerplate
_NOT_COMPANY = re.compile(
    r"(?:^|\.)(?:xbrl\.org|w3\.org|fasb\.org|iso\.org|schema\.org|purl\.org|[a-z0-9-]+\.gov)$", re.I
)
_IR_HOST = re.compile(r"^(?:ir|investors?|investorrelations|invest|shareholders?)\.", re.I)
_IR_PATH = re.compile(r"/(?:investors?|investor[-_]relations|ir)(?:/|\.|$)", re.I)
# webcast and press-wire hosts: they carry one event, not the company's IR site
_VENDOR = re.compile(
    r"(webcast|media-server|vevent|zoom\.us|events\.q4inc|notified\.com|globenewswire|businesswire|prnewswire|"
    r"sec\.gov|edgar|youtube|linkedin|twitter|x\.com|facebook|instagram|q4cdn\.com|gcs-web\.com)",
    re.I,
)


def _clean(url: str) -> str:
    url = url.rstrip(".,;:")
    return url if url.lower().startswith("http") else "https://" + url


def registrable(host: str) -> str:
    """example.com for ir.example.com (the last two labels; three for co.uk-style names)."""
    parts = host.lower().split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "net", "org"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def ir_candidates(submissions: dict[str, Any], texts: Iterable[str]) -> list[str]:
    """IR site addresses, most likely first: EDGAR's investor website, then the IR links the company's
    own releases use most often, then its corporate website (whose "Investors" link is followed)."""
    ranked: dict[str, int] = {}
    for key, weight in (("investorWebsite", 100), ("website", 1)):
        v = str(submissions.get(key) or "").strip()
        if v and not _NOT_COMPANY.search(urllib.parse.urlsplit(_clean(v)).netloc):
            ranked[_clean(v)] = ranked.get(_clean(v), 0) + weight
    for text in texts:
        for m in _URL.finditer(text):
            url = _clean(m.group(0))
            parts = urllib.parse.urlsplit(url)
            host = parts.netloc.lower()
            if (
                not host
                or _VENDOR.search(host)
                or _NOT_COMPANY.search(host)
                or not re.fullmatch(r"[a-z0-9.-]+", host)
            ):
                continue
            if _IR_HOST.match(host) and host.count(".") < 2:
                continue  # "ir.the": a sentence, not a host
            if _IR_HOST.match(parts.netloc):
                ranked_url = f"{parts.scheme}://{parts.netloc}/"
                ranked[ranked_url] = ranked.get(ranked_url, 0) + 10
            elif _IR_PATH.search(parts.path):
                cut = _IR_PATH.search(parts.path)
                assert cut is not None
                ranked_url = f"{parts.scheme}://{parts.netloc}{parts.path[: cut.end()].rstrip('.')}"
                ranked[ranked_url] = ranked.get(ranked_url, 0) + 10
            elif parts.netloc.lower().startswith("www."):
                home = f"{parts.scheme}://{parts.netloc}/"
                ranked[home] = ranked.get(home, 0) + 1
    return [u for u, _ in sorted(ranked.items(), key=lambda x: -x[1])]


# ------------------------------------------------------------------ terms of use
_AUTOMATION = re.compile(
    r"\b(?:robots?|spiders?|crawl(?:er|ers|ing)?|scrap(?:e|er|ers|ing)|data[- ]min(?:e|ing)|harvest(?:ing)?"
    r"|automat(?:ed|ic)\s+(?:means|systems?|tools?|software|programs?|devices?|process(?:es)?|scripts?|queries|access)"
    r"|screen[- ]scrap\w*)",
    re.I,
)
_PROHIBIT = re.compile(
    r"\b(?:prohibit\w*|forbid\w*|forbidden|may\s+not|shall\s+not|must\s+not|will\s+not|cannot|agree\s+not"
    r"|not\s+(?:to\s+)?(?:use|access|permitted|allowed|authori[sz]ed)|without\s+(?:the\s+)?(?:express|prior|written)"
    r"|unauthori[sz]ed|refrain)\b",
    re.I,
)


_INTRO = re.compile(
    r"\b(?:agree\s+(?:that\s+you\s+will\s+)?not|you\s+(?:may|shall|will|must)\s+not|(?:is|are)\s+(?:strictly\s+)?"
    r"prohibited|not\s+permitted|prohibited\s+(?:uses?|activities|conduct)|following\s+(?:is|are)\s+prohibited"
    r"|without\s+(?:our|the)\s+(?:express|prior)?\s*(?:written\s+)?(?:consent|permission))\b",
    re.I,
)


_SITE = re.compile(r"\b(?:site|website|services?|content|materials?|pages?|data|access)\b", re.I)


def forbidding_sentence(text: str) -> str:
    """The first sentence that forbids automated access, or "". A sentence counts when it names automated
    access and either says it is forbidden or sits in a list introduced by a prohibition ("You agree not
    to: ...; use any robots ...") within the text just before it."""
    flat = re.sub(r"\s+", " ", text)
    pos = 0
    found: list[str] = []
    for s in re.split(r"(?<=[.;!?])\s+|\n", flat):
        start = flat.find(s, pos)
        pos = max(pos, start + len(s))
        if not _AUTOMATION.search(s) or len(s) > 1200:
            continue
        if _PROHIBIT.search(s) or _INTRO.search(flat[max(0, start - 1500) : start]):
            found.append(s.strip())
    # a sentence about reaching the site itself reads better than one about, say, harvesting e-mail addresses
    about_site = [f for f in found if _SITE.search(f)]
    return (about_site or found or [""])[0]


def page_text(html: str) -> str:
    return unescape(
        re.sub(r"\s+", " ", er._TAG.sub(" ", re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)))
    )


# ------------------------------------------------------------------ documents
_DOC = re.compile(
    r"transcript|prepared[\s_-]*remarks|(?:earnings|conference)?[\s_-]*call[\s_-]*script|earnings[\s_-]*script"
    r"|remarks[\s_-]*(?:and|&)[\s_-]*slides|management[\s_-]*remarks|cfo[\s_-]*commentary",
    re.I,
)
_FOLLOW = re.compile(
    r"quarter|results|earnings|financial|events?|presentations?|archive|reports?|webcasts?|calls?|investor"
    r"|news[\s_-]*(?:and|&)?[\s_-]*events|fiscal|annual",
    re.I,
)
_AVOID = re.compile(
    r"career|jobs|privacy|cookie|sustainab|esg|governance|board|committee|dividend|stock[\s_-]*(?:quote|price|chart)"
    r"|calculator|contact|email[\s_-]*alert|subscribe|login|sign[\s_-]*in|product|shop|store|support|blog|press[\s_-]*kit"
    r"|\.(?:jpg|jpeg|png|gif|svg|mp3|mp4|zip|xlsx?|csv|ics)$",
    re.I,
)
_MONTHS = "january february march april may june july august september october november december".split()
_DATE_WORDS = re.compile(
    r"\b("
    + "|".join(m.capitalize() for m in _MONTHS)
    + r"|"
    + "|".join(m[:3].capitalize() for m in _MONTHS)
    + r")\.?\s+(\d{1,2}),?\s+(20\d\d)\b"
)
_DATE_ISO = re.compile(r"\b(20\d\d)[-_/.](\d{2})[-_/.](\d{2})\b")
_DATE_US = re.compile(r"\b(\d{1,2})/(\d{1,2})/(20\d\d)\b")
_QUARTER = re.compile(
    r"\b(?:q([1-4])[\s_-]*(?:fy|f)?[\s_-]*'?(20\d\d|\d\d)\b|(?:fy|f)[\s_-]*'?(20\d\d|\d\d)[\s_-]*q([1-4])\b"
    r"|(first|second|third|fourth)[\s-]+quarter(?:\s+(?:of\s+)?(?:fiscal\s+(?:year\s+)?)?(20\d\d))?)",
    re.I,
)
_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4}


def date_in(text: str) -> str:
    """The first full date in ``text`` as YYYY-MM-DD, or ""."""
    best: list[tuple[int, str]] = []
    for m in _DATE_WORDS.finditer(text):
        month = _MONTHS.index(next(x for x in _MONTHS if x.startswith(m.group(1).lower()[:3]))) + 1
        best.append((m.start(), _ymd(int(m.group(3)), month, int(m.group(2)))))
    for m in _DATE_ISO.finditer(text):
        best.append((m.start(), _ymd(int(m.group(1)), int(m.group(2)), int(m.group(3)))))
    for m in _DATE_US.finditer(text):
        best.append((m.start(), _ymd(int(m.group(3)), int(m.group(1)), int(m.group(2)))))
    best = [b for b in best if b[1]]
    return min(best)[1] if best else ""


def _ymd(y: int, m: int, d: int) -> str:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return ""


def quarter_in(text: str) -> str:
    """ "Q3 FY2025" when the text names a quarter and year, "" otherwise."""
    for m in _QUARTER.finditer(text):
        if m.group(1):
            q, y = m.group(1), m.group(2)
        elif m.group(3):
            q, y = m.group(4), m.group(3)
        else:
            q, y = str(_ORD[m.group(5).lower()]), m.group(6) or ""
        if y:
            y = y if len(y) == 4 else "20" + y
            return f"Q{q} FY{y}"
    return ""


@dataclass(frozen=True)
class DocLink:
    url: str
    text: str
    context: str
    page: str  # the page it was found on


@dataclass
class IrResult:
    site: str = ""
    materials: list[er.Material] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    skipped: str = ""  # why the site was not read ("" when it was)
    pages: int = 0
    found: int = 0  # transcript links found
    undated: int = 0
    terms_url: str = ""


# ------------------------------------------------------------------ the reader
@dataclass
class IrReader:
    """Polite, cached reading of one company's IR site. ``fetch`` is injectable for tests."""

    cache_dir: Path
    fetch: Fetcher = _urllib_fetch
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    min_interval: float = MIN_INTERVAL_S
    _last: dict[str, float] = field(default_factory=dict)
    _robots: dict[str, Any] = field(default_factory=dict)

    # ---- transport
    def _path(self, url: str) -> Path:
        host = urllib.parse.urlsplit(url).netloc.lower() or "none"
        digest = hashlib.sha1(url.encode("utf-8"), usedforsecurity=False).hexdigest()[:20]
        return self.cache_dir / "ir" / re.sub(r"[^a-z0-9.-]", "_", host) / digest

    def _wait(self, host: str) -> None:
        delay = max(self.min_interval, self._delay(host))
        last = self._last.get(host)
        if last is not None:
            wait = delay - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last[host] = self.clock()

    def raw(self, url: str, max_age: float, check: bool = True) -> bytes:
        """The body of ``url`` (cache first). Raises :class:`IrError` when robots.txt disallows it or the
        site refuses or cannot be reached."""
        path = self._path(url)
        if path.is_file() and time.time() - path.stat().st_mtime < max_age:
            return path.read_bytes()
        host = urllib.parse.urlsplit(url).netloc.lower()
        if check:
            why = self.blocked(url)
            if why:
                raise IrError(why, 999)
        self._wait(host)
        body = self.fetch(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        path.with_suffix(".url").write_text(url, encoding="utf-8")
        return body

    def text(self, url: str, max_age: float = PAGE_MAX_AGE_S) -> str:
        return self.raw(url, max_age).decode("utf-8", errors="replace")

    # ---- robots.txt
    def robots(self, host: str, scheme: str = "https") -> dict[str, Any]:
        """{status: ok | none | forbidden | unreadable, parser, delay, why, prohibition}."""
        if host in self._robots:
            return dict(self._robots[host])
        url = f"{scheme}://{host}/robots.txt"
        info: dict[str, Any] = {"status": "ok", "parser": None, "delay": 0.0, "why": "", "prohibition": ""}
        try:
            body = self.raw(url, ROBOTS_MAX_AGE_S, check=False).decode("utf-8", errors="replace")
        except IrError as exc:
            if exc.status == 404 or exc.status == 410:
                info["status"] = "none"  # no robots.txt: nothing is disallowed
            elif exc.status in (401, 403):
                info.update(
                    status="forbidden", why=f"{host} refuses robots.txt ({exc}): the host is off limits"
                )
            else:
                info.update(status="unreadable", why=f"{host}/robots.txt could not be read ({exc})")
            self._robots[host] = info
            return dict(info)
        if "<html" in body[:500].lower():
            info["status"] = "none"  # a site that answers every path with a page has no robots.txt
        else:
            rp = urllib.robotparser.RobotFileParser()
            rp.parse(body.splitlines())
            info["parser"] = rp
            delay = rp.crawl_delay(AGENT) or rp.crawl_delay("*") or 0
            info["delay"] = float(delay)
            comments = "\n".join(
                ln.lstrip("# ").strip() for ln in body.splitlines() if ln.strip().startswith("#")
            )
            said = forbidding_sentence(comments)
            if said:
                info["prohibition"] = said
        self._robots[host] = info
        return dict(info)

    def _delay(self, host: str) -> float:
        info = self._robots.get(host)
        return float(info.get("delay") or 0.0) if info else 0.0

    def blocked(self, url: str) -> str:
        """Why ``url`` may not be fetched, or "" when robots.txt allows it."""
        parts = urllib.parse.urlsplit(url)
        info = self.robots(parts.netloc.lower(), parts.scheme or "https")
        if info["status"] in ("forbidden", "unreadable"):
            return str(info["why"])
        if info["prohibition"]:
            return f"{parts.netloc}/robots.txt says: “{info['prohibition'][:220]}”"
        rp = info["parser"]
        if rp is not None and not (rp.can_fetch(AGENT, url) and rp.can_fetch("*", url)):
            return f"{parts.netloc}/robots.txt disallows {parts.path or '/'} for robots"
        return ""


# ------------------------------------------------------------------ the steps
def find_site(reader: IrReader, candidates: list[str]) -> tuple[str, str, list[str]]:
    """(IR start page, its HTML, notes). Follows a corporate home page's "Investors" link when the
    candidate is not an IR address itself."""
    notes: list[str] = []
    for cand in candidates[:4]:
        parts = urllib.parse.urlsplit(cand)
        is_ir = bool(_IR_HOST.match(parts.netloc) or _IR_PATH.search(parts.path))
        try:
            html = reader.text(cand)
        except IrError as exc:
            notes.append(f"{cand} could not be read: {exc}.")
            continue
        if is_ir:
            return cand, html, notes
        for url, text, _before in links(html, cand):
            if re.fullmatch(r"\s*investors?(?:\s+relations)?\s*", text, re.I) or _IR_HOST.match(
                urllib.parse.urlsplit(url).netloc
            ):
                if registrable(urllib.parse.urlsplit(url).netloc) != registrable(
                    parts.netloc
                ) and not _IR_HOST.match(urllib.parse.urlsplit(url).netloc):
                    continue
                try:
                    return url, reader.text(url), notes
                except IrError as exc:
                    notes.append(f"{url} could not be read: {exc}.")
                    break
    return "", "", notes


_TERMS_TEXT = re.compile(
    r"\s*(?:website\s+|site\s+)?(?:terms(?:\s+(?:of|and)\s+(?:use|service|conditions))?(?:\s+(?:of|and)\s+use)?"
    r"|legal(?:\s+(?:notices?|information|terms))?|conditions\s+of\s+use|terms\s*(?:&|and)\s*conditions)\s*",
    re.I,
)
_TERMS_PATH = re.compile(
    r"terms[-_]?(?:of[-_]?(?:use|service)|and[-_]?conditions|[-_]?conditions)?|/legal\b", re.I
)
_NOT_SITE_TERMS = re.compile(
    r"privacy|cookie|member|reward|sale|purchase|offer|promotion|program|gift|card|shipping|return|warranty|"
    r"accessib|supplier|vendor|recall",
    re.I,
)


def terms_links(pages: list[tuple[str, str]]) -> list[str]:
    """The site's terms-of-use pages linked from ``pages``, best first."""
    scored: dict[str, int] = {}
    for base, page in pages:
        for url, text, _before in links(page, base):
            path = urllib.parse.urlsplit(url).path
            if _NOT_SITE_TERMS.search(text) or _NOT_SITE_TERMS.search(path):
                continue
            score = 0
            if _TERMS_TEXT.fullmatch(text):
                score += 3
            if _TERMS_PATH.search(path):
                score += 2
            if score:
                scored[url] = max(scored.get(url, 0), score)
    return [u for u, _ in sorted(scored.items(), key=lambda x: -x[1])]


def terms_check(reader: IrReader, start: str, html: str, home: str = "") -> tuple[bool, str, str]:
    """(allowed, terms URL, why). Reads the terms page linked from the IR page and the corporate home page:
    any sentence forbidding automated access stops the reader; terms that cannot be found or read too."""
    pages = [(start, html)]
    if home and home != start:
        try:
            pages.append((home, reader.text(home)))
        except IrError:
            pass
    read_ok = ""
    for url in terms_links(pages)[:3]:
        try:
            body = page_text(reader.text(url, 7 * 86400))
        except IrError as exc:
            return (
                False,
                url,
                f"its terms of use ({url}) could not be read ({exc}), so nothing confirms that automated "
                "reading is allowed",
            )
        said = forbidding_sentence(body)
        if said:
            return False, url, f"its terms of use forbid automated access: “{said[:260]}” ({url})"
        if len(body.split()) > 300:
            read_ok = read_ok or url
    if read_ok:
        return True, read_ok, ""
    return (
        False,
        "",
        "no terms of use could be found on its pages, so nothing confirms that automated reading is allowed",
    )


def crawl(
    reader: IrReader, start: str, html: str, since: str, max_pages: int = MAX_PAGES
) -> tuple[list[DocLink], int]:
    """Transcript links on the IR site, from the start page and up to two links deep."""
    domain = registrable(urllib.parse.urlsplit(start).netloc)
    seen = {start}
    queue: list[tuple[str, str, int]] = [(start, html, 0)]
    docs: dict[str, DocLink] = {}
    pages = 1
    since_year = int(since[:4]) if since else 0
    while queue:
        url, page, depth = queue.pop(0)
        for href, text, before in links(page, url):
            host = urllib.parse.urlsplit(href).netloc.lower()
            path = urllib.parse.unquote(urllib.parse.urlsplit(href).path)
            label = f"{text} {path}"  # not the host: "investors.example.com" is on every link
            if _DOC.search(label) and not _AVOID.search(href):
                if href not in docs:
                    docs[href] = DocLink(href, text, before, url)
                continue
            if depth >= 2 or href in seen or pages >= max_pages:
                continue
            if registrable(host) != domain or _AVOID.search(label) or not _FOLLOW.search(label):
                continue
            if re.search(r"\.(?:pdf|docx?|pptx?)$", path, re.I):  # a document, not a page of links
                continue
            years = [int(y) for y in re.findall(r"\b(20\d\d)\b", label)]
            if years and max(years) < since_year:
                continue  # an archive page for years before the window
            seen.add(href)
            try:
                body = reader.text(href)
            except IrError:
                continue
            pages += 1
            queue.append((href, body, depth + 1))
    return list(docs.values()), pages


def read_doc(reader: IrReader, link: DocLink, company: str) -> er.Material | None:
    """One transcript or prepared-remarks document, or None when it is not one."""
    body = reader.raw(link.url, DOC_MAX_AGE_S)
    if body[:5] == b"%PDF-":
        from erw.ingest import pdf_pages

        read = pdf_pages.read_pdf(body, ocr=False)
        text = "\n".join(p.text for p in read.pages)
    else:
        from erw.ingest import call_history

        text = call_history.transcript_text(body.decode("utf-8", errors="replace"))
    if len(text.split()) < 300:
        return None
    head = text[:4000]
    if not re.search(
        r"\boperator\b|question[- ]and[- ]answer|prepared\s+remarks|good\s+(?:morning|afternoon|evening)|"
        r"thank\s+you\s+for\s+(?:joining|standing)|conference\s+call|earnings\s+call",
        head,
        re.I,
    ):
        return None
    kind = er.TRANSCRIPT if re.search(r"\boperator\b|question[- ]and[- ]answer", text, re.I) else er.REMARKS
    when = date_in(head) or date_in(f"{link.text} {link.context} {urllib.parse.unquote(link.url)}")
    period = er.period_of(text) or quarter_in(f"{link.text} {link.context} {link.url}")
    what = "call transcript" if kind == er.TRANSCRIPT else "prepared remarks"
    host = urllib.parse.urlsplit(link.url).netloc
    return er.Material(
        kind=kind,
        call_date=when,
        source=f"{company or 'Company'} {period + ' ' if period else ''}{what}, {when or 'undated'} "
        f"(investor-relations site, {host})",
        parts=[er.Part(what.capitalize(), kind, text, url=link.url)],
        period=period,
        url=link.url,
        origin="ir",
    )


def transcripts(
    reader: IrReader,
    candidates: list[str],
    *,
    company: str = "",
    since: str = "",
    max_docs: int = MAX_DOCS,
) -> IrResult:
    """Everything above, for one company. Never raises: what could not be done is in ``notes`` and
    ``skipped``."""
    res = IrResult()
    if not candidates:
        res.skipped = "no investor-relations site was found in EDGAR or in the company's releases"
        return res
    start, html, notes = find_site(reader, candidates)
    if not start:
        res.site = candidates[0]
        reasons = (
            notes[0]
            + (
                f" ({len(notes) - 1} other address(es) failed the same way or worse)"
                if len(notes) > 1
                else ""
            )
            if notes
            else "none of the addresses found leads to an investor-relations page."
        )
        res.skipped = f"it could not be read: {reasons.rstrip('.')}"
        return res
    res.notes += notes
    res.site = start
    # the corporate home page of the same domain: where many sites link their terms of use
    host = urllib.parse.urlsplit(start).netloc.lower()
    home = f"https://www.{registrable(host)}/"
    for cand in candidates:
        c = urllib.parse.urlsplit(cand).netloc.lower()
        if c.startswith("www.") and registrable(c) == registrable(host):
            home = cand
            break
    ok, terms_url, why = terms_check(reader, start, html, home)
    res.terms_url = terms_url
    if not ok:
        res.skipped = why
        return res
    found, res.pages = crawl(reader, start, html, since)
    res.found = len(found)
    failed = 0
    blocked = ""
    for link in found[: max_docs * 2]:
        if len(res.materials) >= max_docs:
            break
        try:
            mat = read_doc(reader, link, company)
        except IrError as exc:
            if exc.status == 999:
                blocked = blocked or str(exc)
            failed += 1
            continue
        except Exception:  # noqa: BLE001 - one unreadable file does not stop the others
            failed += 1
            continue
        if mat is None:
            continue
        if not mat.call_date:
            res.undated += 1
            continue
        if since and mat.call_date < since:
            continue
        res.materials.append(mat)
    if failed:
        res.notes.append(
            f"{failed} of {len(found)} transcript links on {start} could not be read"
            + (f" ({blocked})" if blocked else "")
            + "; they are left out, not read as naming no one."
        )
    if res.undated:
        res.notes.append(f"{res.undated} document(s) on {start} carry no date and were left out.")
    return res


def default_reader() -> IrReader:
    from erw.config import settings

    return IrReader(cache_dir=settings().cache_dir)


def summary(res: IrResult, host_label: str = "") -> str:
    """One line for the scan's notes."""
    site = host_label or urllib.parse.urlsplit(res.site).netloc or "none found"
    if res.skipped:
        return f"Investor-relations site skipped ({site}): {res.skipped}."
    if not res.materials:
        return (
            f"Investor-relations site {site} read ({res.pages} pages): no transcript or prepared remarks "
            f"in the window ({res.found} candidate links)."
        )
    years = sorted({m.call_date[:4] for m in res.materials})
    span_ = years[0] if len(years) == 1 else f"{years[0]} to {years[-1]}"
    return f"Investor-relations site {site}: {len(res.materials)} transcript(s) or prepared remarks, {span_}."


def to_json(res: IrResult) -> dict[str, Any]:
    return {
        "site": res.site,
        "skipped": res.skipped,
        "terms_url": res.terms_url,
        "pages": res.pages,
        "found": res.found,
        "read": len(res.materials),
        "undated": res.undated,
        "notes": res.notes,
    }


__all__ = [
    "AGENT",
    "USER_AGENT",
    "DocLink",
    "IrError",
    "IrReader",
    "IrResult",
    "crawl",
    "date_in",
    "default_reader",
    "find_site",
    "forbidding_sentence",
    "ir_candidates",
    "links",
    "quarter_in",
    "read_doc",
    "registrable",
    "summary",
    "terms_check",
    "to_json",
    "transcripts",
]
