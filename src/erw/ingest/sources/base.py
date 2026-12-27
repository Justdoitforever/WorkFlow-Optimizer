"""Shared pieces of the free data sources: one HTTP client (cache, pacing, no secrets in errors or cache
names), the series type every provider returns, and the optional API keys.

Every provider here is a free, official source that allows automated access through a documented API.
A request carries a generic client name, never the analyst's name or email (the SEC contact goes to SEC
EDGAR only). An API key is read from an optional environment variable (``.env``); a provider that needs
one and has none raises :class:`MissingKey`, which names the variable and where the free key comes from.
"""

from __future__ import annotations

import gzip
import hashlib
import http.client
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

USER_AGENT = "equity-research-workbench/1.0 (personal research tool)"
Fetcher = Callable[[str, dict[str, str], bytes | None], bytes]


class SourceError(RuntimeError):
    """A source could not be read, or answered with something unusable."""


class MissingKey(SourceError):
    """The provider needs a free API key that is not set."""


# provider -> (environment variable, where the free key comes from, whether the provider needs it)
KEYS: dict[str, tuple[str, str, bool]] = {
    "fred": ("ERW_FRED_API_KEY", "https://fred.stlouisfed.org/docs/api/api_key.html", False),
    "bls": ("ERW_BLS_API_KEY", "https://data.bls.gov/registrationEngine/", False),
    "bea": ("ERW_BEA_API_KEY", "https://apps.bea.gov/API/signup/", True),
    "census": ("ERW_CENSUS_API_KEY", "https://api.census.gov/data/key_signup.html", True),
    "eia": ("ERW_EIA_API_KEY", "https://www.eia.gov/opendata/register.php", True),
    "openfda": ("ERW_OPENFDA_API_KEY", "https://open.fda.gov/apis/authentication/", False),
}


def api_key(provider: str) -> str:
    """The provider's key from the environment (``.env`` is loaded first), or ""."""
    from erw.config import load_dotenv

    load_dotenv()
    spec = KEYS.get(provider)
    return os.environ.get(spec[0], "").strip() if spec else ""


def require_key(provider: str) -> str:
    key = api_key(provider)
    if not key:
        var, where, _ = KEYS[provider]
        raise MissingKey(f"needs a free API key: set {var} in .env (sign up at {where})")
    return key


def usable(provider: str) -> bool:
    """Whether the provider can be called now: it is keyless, or its key is set."""
    spec = KEYS.get(provider)
    return not (spec and spec[2]) or bool(api_key(provider))


def _urllib_fetch(url: str, headers: dict[str, str], data: bytes | None) -> bytes:
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - fixed https hosts
            body: bytes = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return body
    except urllib.error.HTTPError as exc:
        raise SourceError(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
        raise SourceError(f"could not connect ({type(exc).__name__})") from exc


@dataclass
class Http:
    """Cached, paced requests. ``secret`` (an API key in the URL) never reaches a cache name or an error."""

    cache_dir: Path
    fetch: Fetcher = _urllib_fetch
    min_interval: float = 0.5  # seconds between network calls to one provider
    # slower where the provider throttles bursts: FRED's keyless CSV download stops answering a client
    # that asks for several series within a few seconds
    intervals: dict[str, float] = field(default_factory=lambda: {"fred": 3.0, "bls": 1.0})
    retries: int = 2  # extra tries after an HTTP 5xx answer
    retry_wait: float = 3.0
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    _last: dict[str, float] = field(default_factory=dict, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def get(
        self,
        url: str,
        *,
        provider: str,
        max_age_s: float,
        data: bytes | None = None,
        secret: str = "",
        headers: dict[str, str] | None = None,
    ) -> bytes:
        public = url.replace(secret, "KEY") if secret else url
        name = hashlib.sha1(public.encode() + (data or b"")).hexdigest()[:20]
        path = self.cache_dir / "sources" / f"{provider}_{name}.bin"
        if path.is_file() and time.time() - path.stat().st_mtime < max_age_s:
            return path.read_bytes()
        # "Accept" as any client sends it: FRED closes the connection on a request without one
        head = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "gzip", **(headers or {})}
        if data is not None:
            head.setdefault("Content-Type", "application/json")
        with self._lock:
            gap = self.intervals.get(provider, self.min_interval)
            wait = gap - (self.clock() - self._last.get(provider, float("-inf")))
            if wait > 0:
                self.sleep(wait)
            try:
                body = self._fetch_retrying(url, head, data)
            except SourceError as exc:
                raise SourceError(f"{exc} for {public}") from None
            finally:
                self._last[provider] = self.clock()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return body

    def _fetch_retrying(self, url: str, head: dict[str, str], data: bytes | None) -> bytes:
        """One request; a server error (HTTP 5xx: the provider is briefly overloaded) is tried again."""
        for attempt in range(self.retries + 1):
            try:
                return self.fetch(url, head, data)
            except SourceError as exc:
                if not str(exc).startswith("HTTP 5") or attempt == self.retries:
                    raise
                self.sleep(self.retry_wait * (attempt + 1))
        raise SourceError("no answer")  # pragma: no cover - the loop returns or raises

    def forget(self, url: str, *, provider: str, data: bytes | None = None, secret: str = "") -> None:
        """Drop a cached answer that turned out unusable, so the next call asks again."""
        public = url.replace(secret, "KEY") if secret else url
        name = hashlib.sha1(public.encode() + (data or b"")).hexdigest()[:20]
        (self.cache_dir / "sources" / f"{provider}_{name}.bin").unlink(missing_ok=True)


def default_http() -> Http:
    from erw.config import settings

    return Http(cache_dir=settings().cache_dir)


@dataclass(frozen=True)
class Obs:
    date: str  # ISO date of the observation (the first day of a month or quarter)
    value: float


@dataclass(frozen=True)
class Series:
    """One time series as a provider returned it, oldest observation first."""

    provider: str
    series_id: str
    obs: tuple[Obs, ...]
    url: str  # the page a person opens to see the series
    source: str  # who publishes it, as the citation names it


_SUFFIX = re.compile(
    r"[\s,]+(?:inc|incorporated|corp|corporation|co|company|ltd|limited|plc|llc|lp|l\.p|n\.v|s\.a|ag|"
    r"holdings?|group|the)\.?$",
    re.I,
)


def core_name(name: str) -> str:
    """A company's name without its legal form: "Pfizer Inc" -> "pfizer", "Lockheed Martin Corp" ->
    "lockheed martin" (lower case). Used to match a company to a sponsor or recipient name."""
    n = re.sub(r"\s*/\s*[A-Za-z]{2,4}\s*/?\s*$", "", name or "")  # EDGAR's suffix: "/DE/", "/ MA", "/NEW/"
    n = re.sub(r"[.,]", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    n = re.sub(r"^the\s+", "", n, flags=re.I)
    for _ in range(3):
        n = _SUFFIX.sub("", n).strip()
    return n.lower()


def same_company(candidate: str, core: str) -> bool:
    """Whether a sponsor / recipient name is the company or one of its units: its name starts with the
    company's core name as whole words ("pfizer" matches "Pfizer Inc." and "Pfizer Laboratories", not
    "Pfizerton"). A core name under four letters matches only itself, to keep short names from matching
    other companies."""
    cand = core_name(candidate)
    if not core or not cand:
        return False
    if cand == core:
        return True
    return len(core) >= 4 and cand.startswith(core + " ")
