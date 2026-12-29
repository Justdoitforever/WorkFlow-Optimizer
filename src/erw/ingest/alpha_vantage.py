"""Earnings-call transcripts from Alpha Vantage (``EARNINGS_CALL_TRANSCRIPT``), with the owner's free key.

The key is read from ``ERW_ALPHA_VANTAGE_KEY`` (in ``.env``); without it this source is off and says so.
It is sent to www.alphavantage.co only, never written to the cache, a note or a URL shown on a page.

**Free tier**: 25 requests a day and about one a second. So:

* every answer is cached under ``data/cache/alphavantage/<SYMBOL>/<YYYYQn>.json``: a transcript for good
  (a past call does not change), "no transcript" for 30 days;
* requests are counted per day in ``data/cache/alphavantage/_usage.json`` and stop at
  :data:`DAILY_LIMIT`; quarters not asked are reported as "not checked today", never as "no transcript";
* Alpha Vantage's own "please slow down" or limit messages stop the run the same way.

**Which quarters**: Alpha Vantage indexes calls by the company's *fiscal* quarter ("2024Q2" is Adobe's
"Q2 FY 2024" call) and gives no date. So only quarters named by the company's own results filings on SEC
EDGAR are asked for, and each transcript takes that filing's date. A quarter EDGAR does not name is not
guessed.

Terms (alphavantage.co/terms_of_service, read 2026-12-27): the free key is for "personal, non-commercial
use"; they say nothing against keeping responses on your own computer.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from erw.ingest import earnings_release as er

KEY_ENV = "ERW_ALPHA_VANTAGE_KEY"
URL = "https://www.alphavantage.co/query"
DAILY_LIMIT = 25
MIN_INTERVAL_S = 1.2
EMPTY_MAX_AGE_S = 30 * 86400
SOURCE = "Alpha Vantage"


class AvError(RuntimeError):
    """Alpha Vantage could not answer. ``limit`` is True for the daily limit or a "slow down" reply."""

    def __init__(self, message: str, limit: bool = False, pending: bool = False) -> None:
        super().__init__(message)
        self.limit = limit
        self.pending = pending  # not asked: the analyst has not pressed "Fetch" (cache-only client)


Fetcher = Callable[[str], bytes]


def _urllib_fetch(url: str) -> bytes:
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310 - fixed https host
            return bytes(resp.read())
    except urllib.error.HTTPError as exc:
        raise AvError(f"Alpha Vantage returned HTTP {exc.code}") from None  # the URL holds the key
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise AvError(f"Alpha Vantage could not be reached ({reason})") from None


def public_url(symbol: str, quarter: str) -> str:
    """The request without the key: a reference for the analyst (it needs their own key to open)."""
    q = urllib.parse.urlencode({"function": "EARNINGS_CALL_TRANSCRIPT", "symbol": symbol, "quarter": quarter})
    return f"{URL}?{q}"


@dataclass
class AvClient:
    key: str
    cache_dir: Path
    fetch: Fetcher = _urllib_fetch
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    today: Callable[[], date] = date.today
    daily_limit: int = DAILY_LIMIT
    min_interval: float = MIN_INTERVAL_S
    cache_only: bool = False  # read what was fetched before; never send a request (the default for jobs)
    _last: float | None = field(default=None, repr=False)

    @property
    def root(self) -> Path:
        return self.cache_dir / "alphavantage"

    def _path(self, symbol: str, quarter: str) -> Path:
        return self.root / re.sub(r"[^A-Z0-9.-]", "_", symbol.upper()) / f"{quarter}.json"

    # ---- the daily budget
    def used_today(self) -> int:
        try:
            data = json.loads((self.root / "_usage.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0
        return int(data.get("n") or 0) if data.get("day") == self.today().isoformat() else 0

    def _count(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        data = {"day": self.today().isoformat(), "n": self.used_today() + 1}
        (self.root / "_usage.json").write_text(json.dumps(data), encoding="utf-8")

    def left_today(self) -> int:
        return max(0, self.daily_limit - self.used_today())

    def _mask(self, text: str) -> str:
        """Alpha Vantage repeats the key in its messages ("We have detected your API key as ..."): mask it."""
        return text.replace(self.key, "[your key]") if self.key else text

    # ---- one quarter
    def cached(self, symbol: str, quarter: str) -> list[dict[str, Any]] | None:
        """The cached answer: the transcript's entries ([] = none), or None when not cached or stale."""
        path = self._path(symbol, quarter)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        entries = data.get("transcript") or []
        if not entries and time.time() - path.stat().st_mtime > EMPTY_MAX_AGE_S:
            return None
        return list(entries)

    def transcript(self, symbol: str, quarter: str) -> list[dict[str, Any]]:
        """The call's entries (speaker, title, content), [] when Alpha Vantage has none. Raises
        :class:`AvError` when it could not be asked or did not answer."""
        hit = self.cached(symbol, quarter)
        if hit is not None:
            return hit
        if self.cache_only:
            raise AvError("not fetched yet", pending=True)
        if self.left_today() <= 0:
            raise AvError(
                f"the daily limit of {self.daily_limit} Alpha Vantage requests is used up", limit=True
            )
        if self._last is not None:
            wait = self.min_interval - (self.clock() - self._last)
            if wait > 0:
                self.sleep(wait)
        q = {"function": "EARNINGS_CALL_TRANSCRIPT", "symbol": symbol, "quarter": quarter, "apikey": self.key}
        self._count()
        try:
            body = self.fetch(f"{URL}?{urllib.parse.urlencode(q)}")
        finally:
            self._last = self.clock()
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except ValueError:
            raise AvError("Alpha Vantage sent an answer that is not JSON") from None
        if not isinstance(data, dict):
            raise AvError("Alpha Vantage sent an unexpected answer")
        for word in ("Information", "Note"):
            if word in data and "transcript" not in data:
                said = self._mask(str(data[word]))[:160]
                raise AvError(f"Alpha Vantage declined the request: {said}", limit=True)
        if "Error Message" in data:
            raise AvError(
                f"Alpha Vantage refused the request: {self._mask(str(data['Error Message']))[:160]}"
            )
        if "transcript" not in data:
            raise AvError("Alpha Vantage's answer has no transcript field")
        entries = [e for e in data.get("transcript") or [] if isinstance(e, dict) and e.get("content")]
        path = self._path(symbol, quarter)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"symbol": symbol, "quarter": quarter, "transcript": entries}), encoding="utf-8"
        )
        return entries


def key() -> str:
    from erw.config import load_dotenv

    load_dotenv()
    return os.environ.get(KEY_ENV, "").strip()


FETCH_LABEL = "Fetch from Alpha Vantage"


def default_client(requests: bool = False) -> AvClient | None:
    """A client with the owner's key, or None when no key is set. It only reads the cache unless
    ``requests`` is True: a request is sent only after the analyst confirms it on the page."""
    k = key()
    if not k:
        return None
    from erw.config import settings

    return AvClient(key=k, cache_dir=settings().cache_dir, cache_only=not requests)


# ------------------------------------------------------------------ to call material
_PERIOD = re.compile(r"^Q([1-4]) FY(20\d\d)$")


def quarter_of(period: str) -> str:
    """ "Q3 FY2024" -> "2024Q3"; "" when the period has no year."""
    m = _PERIOD.match(period.strip())
    return f"{m.group(2)}Q{m.group(1)}" if m else ""


def text_of(entries: list[dict[str, Any]]) -> str:
    """Speaker lines the transcript reader knows: "Name -- Title", then what they said."""
    out = []
    for e in entries:
        speaker = str(e.get("speaker") or "").strip()
        title = str(e.get("title") or "").strip()
        head = speaker if not title or title == speaker else f"{speaker} -- {title}"
        out.append(f"{head}\n{str(e.get('content') or '').strip()}")
    return "\n\n".join(out)


def material(
    symbol: str, quarter: str, entries: list[dict[str, Any]], call_date: str, company: str
) -> er.Material:
    text = text_of(entries)
    kind = (
        er.TRANSCRIPT
        if re.search(r"\boperator\b|question[- ]and[- ]answer|first question", text, re.I)
        else (er.REMARKS)
    )
    period = f"Q{quarter[-1]} FY{quarter[:4]}"
    what = "earnings call transcript" if kind == er.TRANSCRIPT else "prepared remarks"
    return er.Material(
        kind=kind,
        call_date=call_date,
        source=f"{company or symbol} {period} {what}, {call_date} ({SOURCE})",
        parts=[er.Part("Call transcript" if kind == er.TRANSCRIPT else "Prepared remarks", kind, text)],
        period=period,
        url=public_url(symbol, quarter),
        origin="alphavantage",
    )


@dataclass
class AvResult:
    materials: list[er.Material] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    asked: int = 0
    none: list[str] = field(default_factory=list)  # quarters Alpha Vantage has no transcript for
    unchecked: list[str] = field(default_factory=list)  # quarters not asked (limit, error)
    pending: list[str] = field(default_factory=list)  # not fetched yet: waiting for the analyst's go-ahead


def history(client: AvClient, symbol: str, wanted: list[tuple[str, str]], company: str = "") -> AvResult:
    """Transcripts for ``wanted`` (fiscal quarter "2024Q3", call date), newest first. Never raises."""
    res = AvResult()
    stop = ""
    first: dict[str, str] = {}
    for quarter, day in wanted:  # a quarter named twice (an amended release): the first filing is the call
        if quarter not in first or day < first[quarter]:
            first[quarter] = day
    for quarter, day in sorted(first.items(), key=lambda x: x[1], reverse=True):
        if stop:
            res.unchecked.append(quarter)
            continue
        try:
            entries = client.transcript(symbol, quarter)
        except AvError as exc:
            if exc.pending:
                res.pending.append(quarter)
                continue
            res.unchecked.append(quarter)
            stop = str(exc)
            continue
        if not entries:
            res.none.append(quarter)
            continue
        res.materials.append(material(symbol, quarter, entries, day, company))
    if res.materials:
        res.notes.append(f"{SOURCE}: {len(res.materials)} call transcript(s) read.")
    if res.none:
        res.notes.append(f"{SOURCE} has no transcript for {', '.join(sorted(res.none))}.")
    if res.pending:
        res.notes.append(
            f"{SOURCE}: {len(res.pending)} quarter(s) not fetched yet ({', '.join(sorted(res.pending))}). "
            f"Nothing is requested without you: press “{FETCH_LABEL}” on the Stage 2 card to fetch them."
        )
    if res.unchecked:
        res.notes.append(
            f"{SOURCE} was not checked for {len(res.unchecked)} quarter(s) "
            f"({', '.join(sorted(res.unchecked))}): {stop}. "
            "They are checked on the next scan; that is not the same as there being no transcript."
        )
    return res


__all__ = [
    "DAILY_LIMIT",
    "FETCH_LABEL",
    "KEY_ENV",
    "AvClient",
    "AvError",
    "AvResult",
    "default_client",
    "history",
    "key",
    "material",
    "public_url",
    "quarter_of",
    "text_of",
]
