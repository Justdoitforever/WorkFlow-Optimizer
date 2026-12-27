"""Industry benchmarks from SEC XBRL frames: the median and range of a ratio across every filer in an
industry, each with the SEC URLs it was computed from. Free, no API key.

``data.sec.gov/api/xbrl/frames/us-gaap/<concept>/USD/CY<year>.json`` returns one concept for every company
that reported it for a fiscal year lining up with that calendar year. The filers of an industry come from
EDGAR's company list for the SIC code (``www.sec.gov/cgi-bin/browse-edgar?action=getcompany&SIC=``). Dividing
one frame by another, company by company, gives the industry's distribution of a ratio.

The one function other code calls::

    from erw.ingest.industry_benchmarks import industry_benchmarks, position

    b = industry_benchmarks("7372")                 # the company's SEC SIC code
    m = b.metrics.get("operating_margin")           # None when it could not be computed or does not apply
    if m:
        m.median, m.p25, m.p75, m.p10, m.p90, m.n   # ratios as fractions (0.21 = 21%)
        position(0.45, m)                           # {"band": "above_p90", "text": "..."}
    b.unavailable   # [{key, label, reason}]: a source could not be read, or too few filers
    b.excluded      # [{key, label, reason}]: does not apply to this industry
    b.problems      # what could not be read, naming the source and the error

Which metrics exist, the concepts behind them and the industries each applies to are data: the
``benchmarks`` table of ``industry_library.json``. Nothing is guessed: when the list of filers or a frame
cannot be read, the metrics that need it are left out and the reason is given; a frame EDGAR answers with
404 means no filer reported that concept for the year. A metric from fewer than ``MIN_FILERS`` companies is
left out. The cohort is the company's own four-digit SIC code; when fewer than ``MIN_COHORT`` filers of at
least ``min_revenue`` report revenue there, it widens to every four-digit SIC code of the company's industry
module, and says so in ``scope``.

Limits to know when reading a number: it is the calendar year named in ``year`` (the latest one whose 10-Ks
are filed), not the last twelve months; a ratio with a balance (return on equity) uses the balance at the
calendar year end; companies below ``min_revenue`` are left out because shells distort the range.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from erw.ingest import industry_library as lib
from erw.ingest.sec import SecClient, SecError
from erw.ingest.xbrl import LINE_ITEMS

FRAME_URL = "https://data.sec.gov/api/xbrl/frames/us-gaap/{concept}/USD/{period}.json"
BROWSE_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&SIC={sic}&type=10-K&dateb=&owner=include"
    "&count=100&start={start}&output=atom"
)
_ENTRY = re.compile(r"<company-info>(.*?)</company-info>", re.S)
SOURCE = "SEC EDGAR XBRL frames (data.sec.gov/api/xbrl/frames)"
MAX_AGE_S = 7 * 86400
COHORT_MAX_AGE_S = 30 * 86400  # which companies have a SIC code changes slowly
MIN_FILERS = 5  # a metric from fewer companies than this is not a benchmark
MIN_COHORT = 8  # fewer filers with revenue than this: widen from the SIC code to the industry module
MIN_REVENUE = 100_000_000.0
PAGE = 100
MAX_PAGES = 80


@dataclass(frozen=True)
class Benchmark:
    key: str
    label: str
    n: int  # companies the range is computed from
    p10: float
    p25: float
    median: float
    p75: float
    p90: float
    year: int
    scope: str
    concepts: tuple[str, ...]  # the us-gaap concepts read
    urls: tuple[str, ...]  # the frames they came from
    unit: str = "ratio"  # a fraction: 0.21 = 21%


@dataclass
class IndustryBenchmarks:
    sic: str
    module_id: str
    module: str
    year: int
    scope: str = ""  # "SIC 7372" or "Software & SaaS (SIC 7371, 7372, 7373, 7374)"
    filers: int = 0  # filers in the cohort (before the size filter)
    min_revenue: float = MIN_REVENUE
    metrics: dict[str, Benchmark] = field(default_factory=dict)
    unavailable: list[dict[str, str]] = field(default_factory=list)
    excluded: list[dict[str, str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    source: str = SOURCE

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def position(value: float, b: Benchmark) -> dict[str, str]:
    """Where a company's value sits in the industry range: band is one of below_p10, p10_p25, p25_p75,
    p75_p90, above_p90."""
    if value < b.p10:
        band, where = "below_p10", "below the 10th percentile"
    elif value < b.p25:
        band, where = "p10_p25", "between the 10th and 25th percentile"
    elif value <= b.p75:
        band, where = "p25_p75", "inside the middle half"
    elif value <= b.p90:
        band, where = "p75_p90", "between the 75th and 90th percentile"
    else:
        band, where = "above_p90", "above the 90th percentile"
    text = (
        f"{b.label} of {value:.1%} is {where} of {b.n} filers in {b.scope} for {b.year} "
        f"(median {b.median:.1%}, middle half {b.p25:.1%} to {b.p75:.1%})."
    )
    return {"band": band, "text": text}


def default_year(today: date) -> int:
    """The latest calendar year whose 10-Ks are in: last year from April on, the year before until then."""
    return today.year - 1 if today.month >= 4 else today.year - 2


def _table() -> dict[str, Any]:
    return dict(lib._raw().get("benchmarks") or {})


def _concepts(item: dict[str, Any]) -> list[str]:
    if item.get("line"):
        return next((list(c) for k, _l, c, _kind, _u in LINE_ITEMS if k == item["line"]), [])
    return [str(c) for c in item.get("concepts") or []]


def _percentile(sorted_vals: list[float], q: float) -> float:
    pos = q * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


class _Frames:
    """Reads items (an amount per company, by CIK) for one cohort, remembering each concept's frame."""

    def __init__(self, client: SecClient, items: dict[str, Any], ciks: set[int]) -> None:
        self.client, self.items, self.ciks = client, items, ciks
        self._frames: dict[tuple[str, str], dict[int, float]] = {}
        self._errors: dict[tuple[str, str], str] = {}
        self.used: dict[tuple[str, int], tuple[set[str], set[str]]] = {}

    def frame(self, concept: str, period: str) -> dict[int, float]:
        """cik -> value for the cohort's filers. Raises SecError when the frame cannot be read; a 404
        (no company reported the concept for the period) is an empty frame."""
        key = (concept, period)
        if key in self._errors:
            raise SecError(self._errors[key])
        if key not in self._frames:
            url = FRAME_URL.format(concept=concept, period=period)
            try:
                data = self.client.get_json(url, f"frames_{concept}_USD_{period}", MAX_AGE_S)
                rows = data.get("data") or []
            except SecError as exc:
                if "HTTP 404" not in str(exc):
                    self._errors[key] = str(exc)
                    raise
                rows = []
            self._frames[key] = {int(r["cik"]): float(r["val"]) for r in rows if int(r["cik"]) in self.ciks}
        return self._frames[key]

    def item(self, name: str, year: int) -> dict[int, float]:
        """cik -> amount of one item for a calendar year (the first concept with a value wins)."""
        spec = self.items.get(name)
        if spec is None:
            raise SecError(f"the benchmarks table has no item {name!r}")
        concepts, urls = self.used.setdefault((name, year), (set(), set()))
        out: dict[int, float] = {}
        if spec.get("sum"):
            parts = [self.item(p, year) for p in spec["sum"]]
            for p in spec["sum"]:
                concepts.update(self.used[(p, year)][0])
                urls.update(self.used[(p, year)][1])
            return {c: sum(p[c] for p in parts) for c in set.intersection(*(set(p) for p in parts))}
        period = f"CY{year}Q4I" if spec.get("instant") else f"CY{year}"
        for concept in _concepts(spec):
            got = self.frame(concept, period)
            if got:
                concepts.add(f"us-gaap:{concept}")
                urls.add(FRAME_URL.format(concept=concept, period=period))
            for cik, val in got.items():
                out.setdefault(cik, val)
        if spec.get("else_minus"):
            a, b = (self.item(p, year) for p in spec["else_minus"])
            for p in spec["else_minus"]:
                concepts.update(self.used[(p, year)][0])
                urls.update(self.used[(p, year)][1])
            for cik in set(a) & set(b):
                out.setdefault(cik, a[cik] - b[cik])
        return out

    def sources(self, names: list[tuple[str, int]]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        concepts: set[str] = set()
        urls: set[str] = set()
        for n in names:
            c, u = self.used.get(n, (set(), set()))
            concepts |= c
            urls |= u
        return tuple(sorted(concepts)), tuple(sorted(urls))


def _sic_filers(client: SecClient, sic: str) -> list[int]:
    """Every CIK EDGAR lists under one SIC code (its company list, 100 a page). Raises SecError; an entry
    with another SIC code means EDGAR answered a different question, so the whole list is refused."""
    cache = client.cache_dir / "sec" / f"sic_filers_{sic}.json"
    if cache.is_file() and time.time() - cache.stat().st_mtime < COHORT_MAX_AGE_S:
        return [int(c) for c in json.loads(cache.read_text(encoding="utf-8"))]
    ciks: list[int] = []
    for page in range(MAX_PAGES):
        url = BROWSE_URL.format(sic=sic, start=page * PAGE)
        text = client.fetch_raw(url).decode("latin-1", errors="replace")
        if "<feed" not in text:
            raise SecError(f"EDGAR's company list for SIC {sic} is not the expected feed ({url})")
        entries = []
        for block in _ENTRY.findall(text):
            cik, code = re.search(r"<cik>(\d+)</cik>", block), re.search(r"<sic>(\d+)</sic>", block)
            if not (cik and code):
                raise SecError(
                    f"EDGAR's company list for SIC {sic} has an entry without a CIK or SIC ({url})"
                )
            entries.append((cik.group(1), code.group(1)))
        wrong = sorted({s for _c, s in entries if s != sic})
        if wrong:
            raise SecError(f"EDGAR's company list for SIC {sic} returned companies of SIC {', '.join(wrong)}")
        ciks += [int(c) for c, _s in entries]
        if len(entries) < PAGE:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(sorted(set(ciks))), encoding="utf-8")
            return sorted(set(ciks))
    raise SecError(f"EDGAR lists more than {MAX_PAGES * PAGE} companies under SIC {sic}: list not complete")


def cohort(client: SecClient, sics: list[str]) -> set[int]:
    """The CIKs of every company EDGAR lists under the SIC codes, past filers included (only those that
    reported for the year appear in a frame, so the old ones drop out there). Raises SecError.

    Not EDGAR full-text search: its answers are cached on SEC's side without the SIC filter, so a search
    for one SIC code can come back with another industry's filings."""
    ciks: set[int] = set()
    for sic in sics:
        ciks |= set(_sic_filers(client, sic))
    return ciks


def _applies(metric: dict[str, Any], module_id: str) -> bool:
    if metric.get("only"):
        return module_id in metric["only"]
    return module_id not in (metric.get("exclude") or [])


def _resolve(name: str, revenue_item: str) -> str:
    return revenue_item if name == "@revenue" else name


def _compute(client: SecClient, sics: list[str], scope: str, out: IndustryBenchmarks) -> tuple[int, bool]:
    """Fill ``out`` for one cohort. Returns (filers of size with revenue, whether the cohort was read)."""
    table = _table()
    out.scope, out.metrics, out.unavailable, out.excluded = scope, {}, [], []
    try:
        ciks = cohort(client, sics)
    except SecError as exc:
        out.problems.append(f"Could not list the filers of {scope} from EDGAR's company list: {exc}")
        return 0, False
    out.filers = len(ciks)
    frames = _Frames(client, table.get("items") or {}, ciks)
    rev_map = table.get("revenue_item") or {}
    revenue_item = str(rev_map.get(out.module_id) or rev_map.get("default") or "revenue")
    year = out.year
    try:
        size = frames.item(revenue_item, year)
    except SecError as exc:
        out.problems.append(f"Could not read revenue for {scope} from {SOURCE}: {exc}")
        return 0, False
    big = {c for c, v in size.items() if v >= out.min_revenue}
    for m in table.get("metrics") or []:
        key, label = str(m["key"]), str(m["label"])
        if not _applies(m, out.module_id):
            why = str(m.get("why_excluded") or "does not apply to this industry")
            out.excluded.append({"key": key, "label": label, "reason": f"Not shown for {out.module}: {why}."})
            continue
        try:
            if m.get("growth"):
                name = _resolve(m["growth"], revenue_item)
                now, before = frames.item(name, year), frames.item(name, year - 1)
                vals = [now[c] / before[c] - 1 for c in big if c in now and before.get(c, 0) > 0]
                used = [(name, year), (name, year - 1)]
            else:
                num_n, den_n = _resolve(m["num"], revenue_item), _resolve(m["den"], revenue_item)
                num, den = frames.item(num_n, year), frames.item(den_n, year)
                vals = [num[c] / den[c] for c in big if c in num and den.get(c, 0) > 0]
                if not m.get("signed"):  # a negative cost ratio is a tagging error
                    vals = [v for v in vals if v >= 0]
                used = [(num_n, year), (den_n, year)]
        except SecError as exc:
            out.unavailable.append({"key": key, "label": label, "reason": f"Could not read {SOURCE}: {exc}"})
            if str(exc) not in " ".join(out.problems):
                out.problems.append(f"{SOURCE}: {exc}")
            continue
        if len(vals) < MIN_FILERS:
            out.unavailable.append(
                {
                    "key": key,
                    "label": label,
                    "reason": f"Only {len(vals)} filer(s) in {scope} with revenue of at least "
                    f"${out.min_revenue / 1e6:,.0f}m report it for {year} (need {MIN_FILERS}).",
                }
            )
            continue
        vals.sort()
        concepts, urls = frames.sources(used)
        out.metrics[key] = Benchmark(
            key=key,
            label=label,
            n=len(vals),
            p10=_percentile(vals, 0.10),
            p25=_percentile(vals, 0.25),
            median=_percentile(vals, 0.50),
            p75=_percentile(vals, 0.75),
            p90=_percentile(vals, 0.90),
            year=year,
            scope=scope,
            concepts=concepts,
            urls=urls,
        )
    return len(big), True


def industry_benchmarks(
    sic: str,
    *,
    client: SecClient | None = None,
    today: date | None = None,
    year: int | None = None,
    min_revenue: float = MIN_REVENUE,
    use_cache: bool = True,
) -> IndustryBenchmarks:
    """Medians and ranges for the industry of an SEC SIC code. See the module docstring.

    Never raises for a source failure: what could not be read is in ``problems`` and ``unavailable``."""
    from erw.ingest.sec import default_client

    client = client or default_client()
    today = today or date.today()
    code = (sic or "").strip().split(" ")[0]
    module = lib.module_for_sic(code) or lib.module_by_id(lib.GENERIC_ID)
    module_id, label = (module.id, module.label) if module else (lib.GENERIC_ID, "General")
    out = IndustryBenchmarks(
        sic=code, module_id=module_id, module=label, year=year or default_year(today), min_revenue=min_revenue
    )
    if not (code.isdigit() and len(code) == 4):
        out.problems.append(f"No four-digit SEC SIC code for the company ({sic!r}): no industry benchmark.")
        return out
    cache = _cache_path(client.cache_dir, code, out.year, min_revenue)
    if use_cache and cache.is_file() and time.time() - cache.stat().st_mtime < MAX_AGE_S:
        return _from_dict(json.loads(cache.read_text(encoding="utf-8")))
    n, read = _compute(client, [code], f"SIC {code}", out)
    wider = sorted({s for s in (module.sic if module else ()) if len(s) == 4} | {code})
    if read and n < MIN_COHORT and len(wider) > 1:
        narrow = f"SIC {code} has {n} filer(s) of size with revenue for {out.year}"
        _compute(client, wider, f"{label} (SIC {', '.join(wider)})", out)
        out.scope += f"; widened because {narrow}"
    if not out.problems:  # a result with a failed source is not kept: the next call tries again
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(out.as_dict()), encoding="utf-8")
    return out


def _cache_path(cache_dir: Path, code: str, year: int, min_revenue: float) -> Path:
    return cache_dir / "sec" / f"benchmarks_{code}_{year}_{int(min_revenue)}.json"


def cached(
    sic: str, *, cache_dir: Path | None = None, min_revenue: float = MIN_REVENUE
) -> IndustryBenchmarks | None:
    """What :func:`industry_benchmarks` last stored for the SIC code (its latest year), however old, or
    None when nothing is stored or the file cannot be read. Reads no network: for a page render, which
    must not wait on EDGAR. None means "not loaded on this computer", never "no such figures"."""
    code = (sic or "").strip().split(" ")[0]
    if not (code.isdigit() and len(code) == 4):
        return None
    if cache_dir is None:
        from erw.config import settings

        cache_dir = settings().cache_dir
    found = sorted((cache_dir / "sec").glob(f"benchmarks_{code}_*_{int(min_revenue)}.json"))
    for path in reversed(found):  # the year is in the name: the latest first
        try:
            return _from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            continue
    return None


def _from_dict(d: dict[str, Any]) -> IndustryBenchmarks:
    metrics = {
        k: Benchmark(**{**v, "concepts": tuple(v["concepts"]), "urls": tuple(v["urls"])})
        for k, v in (d.get("metrics") or {}).items()
    }
    return IndustryBenchmarks(**{**d, "metrics": metrics})


__all__ = [
    "Benchmark",
    "IndustryBenchmarks",
    "cached",
    "cohort",
    "default_year",
    "industry_benchmarks",
    "position",
]
