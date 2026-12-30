"""SEC EDGAR client: company lookup, filing lists and XBRL company facts. Free, no API key.

Endpoints (https://www.sec.gov/os/accessing-edgar-data):
* ``efts.sec.gov/LATEST/search-index?keysTyped=`` - EDGAR's company search box: name or ticker -> CIK
* ``data.sec.gov/submissions/CIK##########.json`` - company profile + recent filings
* ``data.sec.gov/api/xbrl/companyfacts/CIK##########.json`` - every XBRL fact the company filed

Fair access: at most 10 requests per second and a declared User-Agent (``ERW_SEC_USER_AGENT``; SEC asks
for a name and contact email). This client waits at least ``min_interval`` between network calls and
caches responses as JSON files under ``data/cache/sec`` so repeated runs do not hit EDGAR again.
"""

from __future__ import annotations

import gzip
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from erw.ingest.successor import Predecessor

SEARCH_URL = "https://efts.sec.gov/LATEST/search-index?keysTyped={q}"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{accn_nodash}/{doc}"
FILING_INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{accn_nodash}/"

Fetcher = Callable[[str, dict[str, str]], bytes]


class SecError(RuntimeError):
    """EDGAR could not be reached or returned something unusable."""


def pad_cik(cik: str | int) -> str:
    digits = re.sub(r"\D", "", str(cik))
    if not digits:
        raise SecError(f"Not a CIK: {cik!r}")
    return digits.zfill(10)


# accession -> the CIK it is filed under, for filings of a predecessor registrant (erw.ingest.successor):
# EDGAR serves a filing's documents only under a CIK that filed it
_FILED_BY: dict[str, str] = {}


def filing_url(cik: str | int, accession: str, document: str = "") -> str:
    filer = _FILED_BY.get(accession) or pad_cik(cik)
    parts = dict(cik_int=int(filer), accn_nodash=accession.replace("-", ""), doc=document)
    return (ARCHIVE_URL if document else FILING_INDEX_URL).format(**parts)


def _urllib_fetch(url: str, headers: dict[str, str]) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - fixed https SEC hosts
            body: bytes = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return body
    except urllib.error.HTTPError as exc:
        hint = " (SEC wants ERW_SEC_USER_AGENT with a contact email)" if exc.code == 403 else ""
        raise SecError(f"SEC returned HTTP {exc.code} for {url}{hint}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise SecError(f"Could not reach SEC EDGAR: {exc}") from exc


@dataclass(frozen=True)
class CompanyMatch:
    cik: str  # 10 digits
    name: str
    ticker: str = ""


@dataclass
class SecClient:
    user_agent: str
    cache_dir: Path
    min_interval: float = 0.12  # seconds between network calls: under SEC's 10 requests/second
    fetch: Fetcher = _urllib_fetch
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    _last_call: float = field(default=float("-inf"), init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _predecessors: dict[str, Predecessor] = field(default_factory=dict, init=False, repr=False)

    # ------------------------------------------------------------------ transport
    def fetch_raw(self, url: str) -> bytes:
        """One rate-limited request with the declared User-Agent; no caching (callers cache)."""
        with self._lock:
            wait = self.min_interval - (self.clock() - self._last_call)
            if wait > 0:
                self.sleep(wait)
            try:
                return self.fetch(url, {"User-Agent": self.user_agent, "Accept-Encoding": "gzip"})
            finally:
                self._last_call = self.clock()

    def get_json(self, url: str, cache_key: str, max_age_s: float) -> Any:
        path = self.cache_dir / "sec" / f"{cache_key}.json"
        if path.is_file() and time.time() - path.stat().st_mtime < max_age_s:
            return json.loads(path.read_text(encoding="utf-8"))
        body = self.fetch_raw(url)
        try:
            data = json.loads(body)
        except ValueError as exc:
            raise SecError(f"SEC returned non-JSON for {url}") from exc
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return data

    # ------------------------------------------------------------------ endpoints
    def search(self, query: str) -> list[CompanyMatch]:
        q = query.strip()
        if not q:
            return []
        key = "search_" + re.sub(r"[^a-z0-9]+", "_", q.lower())[:60]
        data = self.get_json(SEARCH_URL.format(q=urllib.parse.quote(q)), key, max_age_s=7 * 86400)
        out = []
        for hit in data.get("hits", {}).get("hits", []):
            src = hit.get("_source", {})
            name = re.sub(r"\s*\([A-Z0-9.,\- ]+\)\s*$", "", src.get("entity", "")).strip()
            tickers = [t.strip() for t in str(src.get("tickers") or "").split(",") if t.strip()]
            out.append(CompanyMatch(cik=pad_cik(hit["_id"]), name=name, ticker=tickers[0] if tickers else ""))
        return out

    def resolve(self, query: str) -> CompanyMatch | None:
        """Best match for a ticker or company name: an exact ticker match first, else the top
        listed company (one with a ticker), else the top hit."""
        q = query.strip()
        if re.fullmatch(r"\d{1,10}", q):
            sub = self.submissions(q)
            tickers = sub.get("tickers") or []
            return CompanyMatch(
                cik=pad_cik(q), name=sub.get("name", ""), ticker=tickers[0] if tickers else ""
            )
        matches = self.search(q)
        for m in matches:
            if m.ticker.upper() == q.upper():
                return m
        listed = [m for m in matches if m.ticker]
        best = listed or matches
        return best[0] if best else None

    def get_text(self, url: str, cache_key: str) -> str:
        """One EDGAR page as text. Filed pages never change, so they are cached for good."""
        path = self.cache_dir / "sec" / f"{cache_key}.html"
        if path.is_file():
            return path.read_text(encoding="utf-8")
        text = self.fetch_raw(url).decode("utf-8", errors="replace")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return text

    def own_submissions(self, cik: str | int, max_age_s: float = 6 * 3600) -> dict[str, Any]:
        """Profile and recent filings of this one CIK, without a predecessor registrant's."""
        c = pad_cik(cik)
        result: dict[str, Any] = self.get_json(SUBMISSIONS_URL.format(cik=c), f"submissions_{c}", max_age_s)
        return result

    def own_companyfacts(self, cik: str | int) -> dict[str, Any]:
        """Company facts of this one CIK, without a predecessor registrant's."""
        c = pad_cik(cik)
        result: dict[str, Any] = self.get_json(COMPANYFACTS_URL.format(cik=c), f"companyfacts_{c}", 12 * 3600)
        return result

    def _succession(self, cik: str, sub: dict[str, Any]) -> tuple[Predecessor | None, str]:
        from erw.ingest import successor

        if successor.event(sub) is None:
            return None, ""
        if cik not in self._predecessors:
            found, note = successor.find(self, cik, sub)
            if found is None:
                return None, note  # not kept: EDGAR may answer next time
            self._predecessors[cik] = found
        return self._predecessors[cik], ""

    def submissions(self, cik: str | int, max_age_s: float = 6 * 3600) -> dict[str, Any]:
        """Company profile and recent filings. ``max_age_s``: how old a cached copy may be (a check for
        new filings asks for a fresh one). A company that became a new registrant (holding company,
        redomiciliation) comes with its predecessor's filings; ``registrant_note`` says so when they could
        not be found (:mod:`erw.ingest.successor`)."""
        from erw.ingest import successor

        c = pad_cik(cik)
        sub = self.own_submissions(c, max_age_s)
        before, note = self._succession(c, sub)
        if before is None:
            return {**sub, "registrant_note": note} if note else sub
        old = self.own_submissions(before.cik)
        merged = successor.merge_submissions(sub, old, before)
        own = set(sub["filings"]["recent"]["accessionNumber"])
        _FILED_BY.update(
            {a: before.cik for a in merged["filings"]["recent"]["accessionNumber"] if a not in own}
        )
        return merged

    def companyfacts(self, cik: str | int) -> dict[str, Any]:
        """Every XBRL fact the company filed, a predecessor registrant's included (see
        :meth:`submissions`)."""
        from erw.ingest import successor

        c = pad_cik(cik)
        facts = self.own_companyfacts(c)
        if not successor.maybe_new(facts):
            return facts
        try:
            sub = self.submissions(c)
        except SecError as exc:
            return {**facts, "registrant_note": successor.UNCHECKED.format(why=exc)}
        before = self._predecessors.get(c)
        if before is None:
            note = sub.get("registrant_note")
            return {**facts, "registrant_note": note} if note else facts
        return successor.merge_facts(facts, self.own_companyfacts(before.cik), before)


def default_client() -> SecClient:
    from erw.config import settings

    cfg = settings()
    return SecClient(user_agent=cfg.sec_user_agent, cache_dir=cfg.cache_dir)
