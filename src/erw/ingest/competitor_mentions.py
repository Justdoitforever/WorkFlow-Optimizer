"""Who names the company as a competitor: other companies' 10-K filings, from EDGAR full-text search.

``named_as_competitor`` searches the 10-Ks of the last 15 months for the company's name next to
competition wording, opens each filer's document and keeps a filer only when a sentence in it names the
company together with "compete" / "competitor" / "rival". A filer that names the company only as a
customer, supplier or partner is listed apart, and a filer whose document could not be read is listed as
not read: neither is returned as a competitor.

The search answer is never trusted on its own (EDGAR's full-text search can serve another search's cached
answer, and a hit says only that the words occur somewhere in the document): every result here carries
the sentence that was read in the filing, and its URL.

The result is an input for the peer agent (``erw.agents.stage2_peers``): it does not propose anything
itself.
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from erw.ingest.fairness_opinions import FTS_URL, text_of
from erw.ingest.sec import SecError, pad_cik
from erw.ingest.sources.base import core_name

SOURCE = "SEC EDGAR full-text search (efts.sec.gov), 10-K filings"
DAYS = 460  # one annual report from every filer, with room for late ones
MAX_FILINGS = 25  # documents read per run (a 10-K is a few MB); the rest are counted, not read
SEARCH_MAX_AGE_S = 7 * 24 * 3600
VERSION = 1  # bump when the sentence rules change: results are kept per filing
COMPETE = re.compile(r"\bcompet\w*|\brival\w*", re.I)
# the company named as someone the filer sells to, buys from or works with: not a competitor
OTHER_ROLE = re.compile(
    r"\b(?:customers?|clients?|retailers?|distributors?|resellers?|suppliers?|vendors?|partners?|"
    r"partnerships?|licens\w+|agreements?|sold (?:to|through|at)|sell (?:to|through|at)|"
    r"integrat\w+|marketplace)\b",
    re.I,
)


@dataclass
class Mention:
    cik: str
    company: str
    sic: str
    form: str
    filed: str
    url: str
    quotes: list[str] = field(default_factory=list)  # the sentences read in the filing


@dataclass
class Mentions:
    company: str
    names: list[str]  # the names searched for and matched
    competitors: list[Mention] = field(default_factory=list)  # name the company in a competition sentence
    other_role: list[Mention] = field(default_factory=list)  # name it as a customer, supplier or partner
    not_confirmed: list[dict[str, str]] = field(default_factory=list)  # hit, but no such sentence found
    not_read: list[dict[str, str]] = field(default_factory=list)  # {company, url, reason}
    hits: int = 0  # other filers' 10-Ks the search returned
    search_urls: list[str] = field(default_factory=list)
    source: str = SOURCE

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def search_name(name: str) -> str:
    """The name other companies would write: the EDGAR name without its legal form or trailing
    punctuation ("COSTCO WHOLESALE CORP /NEW" -> "costco wholesale")."""
    return re.sub(r"[\s&,.\-]+$", "", core_name(name)).strip()


def _pattern(name: str) -> re.Pattern[str]:
    words = [re.escape(w) for w in name.split()]
    return re.compile(r"(?<![A-Za-z0-9])" + r"[\s\-]+".join(words) + r"(?![A-Za-z0-9])", re.I)


def sentences_naming(text: str, name: str) -> list[tuple[str, str]]:
    """(relation, sentence) for each sentence that names the company with competition wording:
    "competitor", or "other" when the sentence names it as a customer, supplier or partner. The name must
    be written as a name (capitalised); a one-word name does not count at the start of a sentence, where
    any word is capitalised."""
    pat = _pattern(name)
    one_word = " " not in name.strip()
    out: list[tuple[str, str]] = []
    for line in text.split("\n"):
        if not pat.search(line):
            continue
        for s in re.split(r"(?<=[.;!?])\s+(?=[A-Z(\"“])", line):
            named = [
                m for m in pat.finditer(s) if m.group(0)[0].isupper() and not (one_word and m.start() == 0)
            ]
            if not named or not COMPETE.search(s) or len(s) > 1500:
                continue
            sentence = re.sub(r"\s+", " ", s).strip()
            out.append(("other" if OTHER_ROLE.search(s) else "competitor", sentence))
    return out


def _hits(data: Any, own_cik: str) -> list[dict[str, str]]:
    """Other filers' main 10-K documents in a search answer, best match first, one per filer."""
    out: dict[str, dict[str, str]] = {}
    own = pad_cik(own_cik)
    for h in ((data or {}).get("hits") or {}).get("hits") or []:
        s = h.get("_source") or {}
        if str(s.get("form") or "") != "10-K" or str(s.get("file_type") or "").upper() != "10-K":
            continue
        adsh, _, file = str(h.get("_id") or "").partition(":")
        ciks = [pad_cik(c) for c in s.get("ciks") or [] if str(c).strip().isdigit()]
        if not (adsh and file and ciks) or own in ciks:
            continue
        name = re.sub(r"(?:\s*\([^()]*\))+\s*$", "", str((s.get("display_names") or [""])[0]))
        row = {
            "cik": ciks[0],
            "company": re.sub(r"\s{2,}", " ", name).strip(),
            "sic": str((s.get("sics") or [""])[0]),
            "form": "10-K",
            "filed": str(s.get("file_date") or ""),
            "adsh": adsh,
            "url": f"https://www.sec.gov/Archives/edgar/data/{int(ciks[0])}/{adsh.replace('-', '')}/{file}",
        }
        kept = out.get(ciks[0])
        if kept is None or row["filed"] > kept["filed"]:  # a filer's latest annual report
            out[ciks[0]] = {**row, "rank": kept["rank"] if kept else str(len(out)).zfill(4)}
    return sorted(out.values(), key=lambda r: r["rank"])


def _read(client: Any, hit: dict[str, str], name: str) -> list[tuple[str, str]]:
    """The filing's sentences naming the company; kept per filing and name (a filed 10-K does not
    change)."""
    key = hashlib.sha1(f"{VERSION}|{hit['url']}|{name}".encode()).hexdigest()[:12]
    path = client.cache_dir / "sec" / f"named_{hit['adsh']}_{key}.json"
    if path.is_file():
        return [(r, s) for r, s in json.loads(path.read_text(encoding="utf-8"))]
    found = sentences_naming(text_of(client.fetch_raw(hit["url"])), name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(found), encoding="utf-8")
    return found


def named_as_competitor(
    company: str,
    cik: str,
    client: Any = None,
    today: date | None = None,
    names: list[str] | None = None,
    max_filings: int = MAX_FILINGS,
    sic: str = "",
) -> Mentions:
    """The other SEC filers whose latest 10-K names ``company`` as a competitor, each with the sentence.

    ``names`` adds other names the company is known by ("JPMorgan" next to "JPMorgan Chase"); the caller
    is responsible for those being unmistakable. ``sic`` (the company's SIC code) only decides which
    filings are read first when the search returns more than ``max_filings``. Raises ``SecError`` when
    the search cannot be read, and ``ValueError`` when there is no usable name: nothing is returned on a
    guess."""
    if client is None:
        from erw.ingest.sec import default_client

        client = default_client()
    today = today or date.today()
    wanted: list[str] = []
    for n in [search_name(company), *[re.sub(r"\s+", " ", x).strip() for x in names or []]]:
        if n and n.lower() not in {w.lower() for w in wanted}:
            wanted.append(n)
    wanted = [n for n in wanted if len(n) >= 4]
    if not wanted:
        raise ValueError(f"no name of at least four letters to search for ({company!r})")
    out = Mentions(company=company, names=wanted)
    found: dict[str, dict[str, str]] = {}
    for name in wanted:
        params = {
            "q": f'"{name}" compet*',
            "forms": "10-K",
            "dateRange": "custom",
            "startdt": (today - timedelta(days=DAYS)).isoformat(),
            "enddt": today.isoformat(),
        }
        url = f"{FTS_URL}?{urllib.parse.urlencode(params, quote_via=urllib.parse.quote)}"
        out.search_urls.append(url)
        key = "fts_named_" + hashlib.sha1(url.encode()).hexdigest()[:16]
        data = client.get_json(url, key, SEARCH_MAX_AGE_S)
        if not isinstance(data, dict) or "hits" not in data:
            (client.cache_dir / "sec" / f"{key}.json").unlink(missing_ok=True)
            raise SecError(f"EDGAR's full-text search gave an unexpected answer for {name!r}")
        for h in _hits(data, cik):
            found.setdefault(h["cik"], {**h, "name": name})
    out.hits = len(found)
    # the company's own industry first (same SIC code, then the same two-digit group): those are read
    # before the limit is reached; the search's own order within each
    code = sic.strip()
    ordered = sorted(
        found.values(),
        key=lambda h: 0 if code and h["sic"] == code else 1 if code and h["sic"][:2] == code[:2] else 2,
    )
    for i, h in enumerate(ordered):
        if i >= max_filings:
            out.not_read.append(
                {"company": h["company"], "url": h["url"], "reason": f"only {max_filings} filings read"}
            )
            continue
        try:
            sentences: list[tuple[str, str]] = []
            for name in wanted:
                sentences += _read(client, h, name)
        except Exception as exc:  # noqa: BLE001 - reported; the filer is not returned
            out.not_read.append(
                {"company": h["company"], "url": h["url"], "reason": f"{type(exc).__name__}: {exc}"}
            )
            continue
        by_kind: dict[str, list[str]] = {"competitor": [], "other": []}
        for kind, s in sentences:
            if s not in by_kind[kind]:
                by_kind[kind].append(s)
        base = {k: h[k] for k in ("cik", "company", "sic", "form", "filed", "url")}
        if by_kind["competitor"]:
            out.competitors.append(Mention(**base, quotes=[q[:600] for q in by_kind["competitor"][:3]]))
        elif by_kind["other"]:
            out.other_role.append(Mention(**base, quotes=[q[:600] for q in by_kind["other"][:3]]))
        else:
            out.not_confirmed.append({"company": h["company"], "url": h["url"]})
    return out
