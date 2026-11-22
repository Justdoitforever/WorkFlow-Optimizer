"""Who the run's company is, as the research-document reader needs it (any company; nothing hard-coded).

Brokers and the company itself put the company's name into line labels and sentences ("Total Acme ARR",
"Acme's subscription revenue", "NVDA Data Center"). The reader removes those words before it names a line,
so the same line gets the same key whatever the document calls the company. It also needs to know the
company's own segment and product names (from its 10-K XBRL members, read into Stage 3) to recognise a
segment row wherever it appears, and the SIC code to choose the industry template
(:mod:`erw.ingest.kpi_templates`).

Everything comes from SEC data or the run itself:

* the registrant name, tickers, former names and SIC code from EDGAR submissions (:mod:`erw.ingest.sec`);
* the usual short names, derived from those names (``JPMORGAN CHASE & CO`` -> "JPMorgan Chase",
  "JPMorgan"; ``COSTCO WHOLESALE CORP /NEW`` -> "Costco Wholesale", "Costco");
* segment and product member names from the Stage 3 segment lines (``co.segments.*``).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

# legal-form and filing-suffix words that are not part of the name people use
SUFFIX = re.compile(
    r"(?:\s*/[a-z]{2,4}/?\s*$)|"  # SEC state / "new" suffixes: "/DE/", "/NEW"
    r"\b(?:inc|incorporated|corp|corporation|co|company|companies|ltd|limited|plc|llc|l\.?p|lp|"
    r"holdings?|group|n\.?v|s\.?a|ag|se|the|trust|reit|common stock|class [a-c])\b\.?",
    re.I,
)
# a first word this common is not the company on its own ("General" of General Motors, "Bank" of
# Bank of America, "Home" of Home Depot): only the full short name is removed then
COMMON = frozenset(
    """
    american america united national international general first global bank banks financial capital energy
    health healthcare home data digital applied advanced new western eastern southern northern pacific
    atlantic standard universal public service services technology technologies systems communications
    resources industries partners realty properties insurance life mutual community citizens peoples
    federal state street gold oil gas power electric water motor motors air express enterprise enterprises
    solutions software semiconductor micro devices instruments materials products brands foods stores
    medical pharmaceuticals therapeutics biosciences labs laboratories royal central southwest northwest
    marine media entertainment network networks consumer retail wholesale real estate equity income trust
    """.split()
)
# filler words a label carries around the measure ("total", "segment"), dropped when naming lines
FILLER_WORDS = (
    "total",
    "and",
    "the",
    "for",
    "of",
    "segment",
    "segments",
    "reportable",
    "operating",
    "member",
    "group",
    "customer group",
    "business",
    "division",
    "unit",
    "line",
)


def clean_name(name: str) -> str:
    """The registrant name without its legal form ("ADOBE INC." -> "ADOBE")."""
    t = re.sub(r"\s+", " ", name or "").strip()
    prev = None
    while prev != t:
        prev = t
        t = SUFFIX.sub(" ", t)
        t = re.sub(r"[\s,&.\-]+$", "", re.sub(r"\s+", " ", t)).strip()
    return t


def _title(name: str) -> str:
    """SEC names are upper case: "JPMORGAN CHASE" -> "Jpmorgan Chase" (case does not matter for matching)."""
    return name if not name.isupper() else " ".join(w.capitalize() for w in name.split())


def short_names(name: str) -> list[str]:
    """The names people use for a registrant: the name without its legal form, and its first word when
    that word is distinctive ("Costco Wholesale" -> "Costco"; "Home Depot" stays whole)."""
    base = clean_name(name)
    if len(base) < 2:
        return []
    out = [base]
    words = base.split()
    first = re.sub(r"[^\w-]", "", words[0]) if words else ""
    if len(words) > 1 and len(first) >= 4 and first.lower() not in COMMON:
        out.append(first)
    return out


@dataclass(frozen=True)
class CompanyIdentity:
    name: str = ""
    ticker: str = ""
    cik: str = ""
    former_names: tuple[str, ...] = ()
    tickers: tuple[str, ...] = ()  # every listed ticker (share classes)
    sic: str = ""
    sic_description: str = ""
    members: tuple[str, ...] = ()  # the company's own segment / product member names
    extra_names: tuple[str, ...] = ()  # names the analyst or the run gave (e.g. the run title)
    # keys of the measures the company itself reports (erw.services.company_measures); not used for
    # naming, which ``members`` drives
    measures: tuple[str, ...] = ()
    # industry library modules from the accepted Stage 2 industry fit (erw.services.industry_fit):
    # (segment member label, module id) pairs; segment "" = the company as a whole. Empty = the SIC
    # code's single template, as before
    modules: tuple[tuple[str, str], ...] = ()
    names: tuple[str, ...] = field(default=(), compare=False)  # derived: every name variant, longest first

    def __post_init__(self) -> None:
        if not self.names:
            object.__setattr__(self, "names", tuple(self._variants()))

    # ------------------------------------------------------------------ names
    def _variants(self) -> list[str]:
        out: dict[str, str] = {}
        for n in (self.name, *self.former_names, *self.extra_names):
            raw = re.sub(r"\s*/[a-z]{2,4}/?\s*$", "", n.strip(), flags=re.I).rstrip(" .,")
            # a former name counts whole only: "Chemical" alone is a word, not JPMorgan's old name
            short = short_names(n) if n == self.name or n not in self.former_names else [clean_name(n)]
            for v in (raw, clean_name(n), *short):
                if len(v) >= 2:
                    out.setdefault(v.lower(), v)
        return sorted(out.values(), key=lambda s: (-len(s), s.lower()))

    @property
    def display(self) -> str:
        return _title(clean_name(self.name)) if self.name else self.ticker

    @property
    def all_tickers(self) -> tuple[str, ...]:
        seen = [t.upper() for t in (self.ticker, *self.tickers) if t]
        return tuple(dict.fromkeys(seen))

    def _name_alt(self) -> str:
        parts = []
        for n in self.names:
            words = [re.escape(w) for w in re.split(r"[\s]+", n) if w]
            if words:
                # any spacing / punctuation between the words ("JPMorgan Chase", "JPMorgan-Chase")
                parts.append(r"[\s.&,-]*".join(words))
        return "|".join(parts)

    def strip_pattern(self) -> re.Pattern[str] | None:
        """Matches the company's names (any case, with an optional possessive) and its tickers (upper case
        only: "COST" is the ticker, "cost" is a word)."""
        alts = []
        name_alt = self._name_alt()
        if name_alt:
            alts.append(rf"(?i:\b(?:{name_alt})(?:'s|’s|s')?(?=\W|$))")
        tickers = [re.escape(t) for t in self.all_tickers if len(t) >= 2]
        if tickers:
            alts.append(rf"\b(?:{'|'.join(tickers)})(?:'s|’s)?\b")
        return re.compile("|".join(alts)) if alts else None

    def mention_pattern(self) -> re.Pattern[str]:
        """Text that names the company (for sector notes and "is this document about it")."""
        pat = self.strip_pattern()
        return pat if pat is not None else re.compile(r"$^")

    def without_names(self, text: str) -> str:
        """``text`` without the company's names ("Total Acme ARR" -> "Total ARR")."""
        pat = self.strip_pattern()
        if pat is None:
            return text
        return re.sub(r"\s+", " ", pat.sub(" ", text)).strip()

    def with_members(self, members: list[str] | tuple[str, ...]) -> CompanyIdentity:
        keep = tuple(dict.fromkeys(m.strip() for m in members if m and m.strip()))
        return CompanyIdentity(**{**_fields(self), "members": keep})

    def with_measures(self, measures: list[str] | tuple[str, ...] | set[str]) -> CompanyIdentity:
        return CompanyIdentity(**{**_fields(self), "measures": tuple(sorted({m for m in measures if m}))})

    def with_modules(self, modules: list[tuple[str, str]] | tuple[tuple[str, str], ...]) -> CompanyIdentity:
        keep = tuple(dict.fromkeys((str(s or ""), str(m)) for s, m in modules if m))
        return CompanyIdentity(**{**_fields(self), "modules": keep})

    def module_ids(self, segment: str | None = None) -> tuple[str, ...]:
        """Module ids: every one the company has (``segment`` None, whole-company modules first), or one
        segment's (matched on the member label, any case)."""
        if segment is None:
            rows = sorted(self.modules, key=lambda r: r[0] != "")
            return tuple(dict.fromkeys(m for _, m in rows))
        want = segment.strip().lower()
        return tuple(dict.fromkeys(m for s, m in self.modules if s and s.strip().lower() == want))

    # ------------------------------------------------------------------ storage
    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("names", None)
        out = {k: list(v) if isinstance(v, tuple) else v for k, v in d.items()}
        out["modules"] = [list(r) for r in self.modules]
        return out

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> CompanyIdentity:
        d = d or {}

        def tup(k: str) -> tuple[str, ...]:
            return tuple(str(x) for x in d.get(k) or [] if x)

        return cls(
            str(d.get("name") or ""),
            str(d.get("ticker") or "").upper(),
            str(d.get("cik") or ""),
            tup("former_names"),
            tup("tickers"),
            str(d.get("sic") or ""),
            str(d.get("sic_description") or ""),
            tup("members"),
            tup("extra_names"),
            tup("measures"),
            tuple(
                (str(r[0] or ""), str(r[1]))
                for r in d.get("modules") or []
                if isinstance(r, list | tuple) and len(r) == 2 and r[1]
            ),
        )


def from_names(company: str = "", ticker: str = "", members: tuple[str, ...] = ()) -> CompanyIdentity:
    """An identity from what the run knows offline (its title and ticker)."""
    return CompanyIdentity(name=company or "", ticker=(ticker or "").upper(), members=tuple(members))


def from_submissions(sub: dict[str, Any], members: tuple[str, ...] = ()) -> CompanyIdentity:
    """An identity from an EDGAR submissions document (``data.sec.gov/submissions/CIK##########.json``)."""
    tickers = tuple(str(t).upper() for t in sub.get("tickers") or [] if t)
    former = tuple(
        str(f["name"]) for f in sub.get("formerNames") or [] if isinstance(f, dict) and f.get("name")
    )
    return CompanyIdentity(
        name=str(sub.get("name") or ""),
        ticker=tickers[0] if tickers else "",
        cik=str(sub.get("cik") or ""),
        former_names=former,
        tickers=tickers,
        sic=str(sub.get("sic") or ""),
        sic_description=str(sub.get("sicDescription") or ""),
        members=tuple(members),
    )


def from_sec(query: str, client: Any = None, members: tuple[str, ...] = ()) -> CompanyIdentity | None:
    """Look the company up on EDGAR (ticker, name or CIK). None when EDGAR cannot be reached."""
    from erw.ingest.sec import SecError, default_client

    try:
        c = client or default_client()
        match = c.resolve(query)
        if match is None:
            return None
        ident = from_submissions(c.submissions(match.cik), members)
    except (SecError, OSError, ValueError, KeyError):
        return None
    if not ident.ticker and str(getattr(match, "ticker", None) or ""):
        ident = CompanyIdentity(**{**_fields(ident), "ticker": match.ticker.upper()})
    return ident


def _fields(ident: CompanyIdentity) -> dict[str, Any]:
    return {k: getattr(ident, k) for k in ident.__dataclass_fields__ if k != "names"}


def merge(primary: CompanyIdentity, extra: CompanyIdentity) -> CompanyIdentity:
    """``primary`` with the blanks filled from ``extra`` and both sets of names kept."""
    a, b = _fields(primary), _fields(extra)
    out: dict[str, Any] = {}
    for k, v in a.items():
        if isinstance(v, tuple):
            out[k] = tuple(dict.fromkeys((*v, *b[k])))
        else:
            out[k] = v or b[k]
    if b["name"] and a["name"] and clean_name(b["name"]).lower() != clean_name(a["name"]).lower():
        out["extra_names"] = tuple(dict.fromkeys((*out["extra_names"], b["name"])))
    return CompanyIdentity(**out)


TOTAL_LIKE = re.compile(
    r"^(?:total\b.*|consolidated\b.*|net (?:sales|revenues?)|revenues?|sales|membership fees?|other|"
    r"eliminations?|corporate(?: and other)?|all other|reconciling items)$",
    re.I,
)


def segment_members(facts: list[dict[str, Any]]) -> tuple[str, ...]:
    """The company's segment / product / geography member names from Stage 3 facts (``co.segments.*``
    lines; labels like "Digital Media: Revenue" or "Data Center"), and segment revenue lines imported from
    a model (``user.segments.revenue.*``). Other lines on the Segments & KPIs tab are KPIs ("Net interest
    margin"), not businesses."""
    from erw.engine.history import SEGMENT_PREFIX, USER_SEGMENT_REVENUE

    out: dict[str, str] = {}
    for f in facts:
        item = str(f.get("line_item") or "")
        if not item.startswith((SEGMENT_PREFIX, USER_SEGMENT_REVENUE)):
            continue
        label = str(f.get("line_label") or "")
        member = re.split(r"\s*[:|–—]\s*|\s+-\s+", label)[0].strip()
        member = re.sub(r"\s*\[member\]\s*$|\s+member$", "", member, flags=re.I)
        if TOTAL_LIKE.match(member):
            continue  # a total or a revenue type ("Net sales", "Membership fees"), not a business
        if 2 <= len(member) <= 60 and not re.search(r"\d{4}", member):
            out.setdefault(member.lower(), member)
    return tuple(out.values())


__all__ = [
    "FILLER_WORDS",
    "CompanyIdentity",
    "clean_name",
    "from_names",
    "from_sec",
    "from_submissions",
    "merge",
    "segment_members",
    "short_names",
]
