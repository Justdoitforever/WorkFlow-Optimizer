"""How a broker report says its price target was set: the recipe, read from the report's own sentences.

:mod:`erw.ingest.research_extract` reads the target and one headline method. This module reads the whole
recipe so the arithmetic can be rebuilt (:mod:`erw.services.target_decoder`):

* one or several multiples, each with its metric, the year it is applied to, and the estimate when the
  sentence prints it ("8x our CY28E free cash flow of $12.5B");
* a blend of methods and its weights;
* cash per share added on top;
* a discounted cash flow (discount rate, terminal growth, exit multiple);
* a sum of the parts, with each part's value per share when the report prints it.

Rules, not a language model: each piece is a pattern on a sentence near the target, and each piece carries
the page and a short quote. What cannot be read is listed in ``unread`` with the reason and stays empty: a
multiple lost to OCR is not replaced by one printed elsewhere for another purpose (the multiple the shares
trade on today is not the multiple behind the target).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from erw.ingest.research_extract import CUR, quote, sentences

METHODS = {
    # text as printed (lower case, no spaces) -> (method, metric)
    "p/e": ("P/E", "eps"),
    "pe": ("P/E", "eps"),
    "eps": ("P/E", "eps"),
    "earnings": ("P/E", "eps"),
    "ev/ufcf": ("EV/FCF", "fcf"),
    "ev/fcf": ("EV/FCF", "fcf"),
    "ufcf": ("EV/FCF", "fcf"),
    "fcf": ("EV/FCF", "fcf"),
    "freecashflow": ("EV/FCF", "fcf"),
    "p/fcf": ("P/FCF", "fcf"),
    "ev/ebitda": ("EV/EBITDA", "ebitda"),
    "ebitda": ("EV/EBITDA", "ebitda"),
    "ev/ebit": ("EV/EBIT", "operating_income"),
    "ebit": ("EV/EBIT", "operating_income"),
    "ev/sales": ("EV/Sales", "revenue"),
    "ev/s": ("EV/Sales", "revenue"),
    "ev/revenue": ("EV/Sales", "revenue"),
    "ev/revenues": ("EV/Sales", "revenue"),
    "sales": ("EV/Sales", "revenue"),
    "revenue": ("EV/Sales", "revenue"),
    "revenues": ("EV/Sales", "revenue"),
    "p/b": ("P/B", "book_value_per_share"),
    "p/bv": ("P/B", "book_value_per_share"),
    "p/tbv": ("P/TBV", "tangible_book_value_per_share"),
    "bookvalue": ("P/B", "book_value_per_share"),
    "tangiblebook": ("P/TBV", "tangible_book_value_per_share"),
    "tangiblebookvalue": ("P/TBV", "tangible_book_value_per_share"),
    "p/ffo": ("P/FFO", "ffo_per_share"),
    "ffo": ("P/FFO", "ffo_per_share"),
    "affo": ("P/AFFO", "affo_per_share"),
    "p/affo": ("P/AFFO", "affo_per_share"),
}
# methods whose multiple gives a price per share directly (the others give enterprise value)
PER_SHARE_METHODS = {"P/E", "P/B", "P/TBV", "P/FFO", "P/AFFO"}
EQUITY_METHODS = {*PER_SHARE_METHODS, "P/FCF"}

_METRIC = (
    r"ev\s?/\s?u?fcf|ev\s?/\s?ebitda|ev\s?/\s?ebit|ev\s?/\s?sales|ev\s?/\s?revenues?|ev\s?/\s?s\b|"
    r"p\s?/\s?e\b|p\s?/\s?fcf|p\s?/\s?tbv|p\s?/\s?bv?\b|p\s?/\s?a?ffo|tangible book(?: value)?|book value|"
    r"free cash flow|u?fcf|ebitda|ebit\b|a?ffo|eps|earnings|sales|revenues?"
)
# "CY28E", "FY2027", "C28", "2027e", "'27", "NTM", "Fwd NTMe", "next twelve months", "forward"
_PERIOD = (
    r"(?:(?:CY|FY|C|F)\s?'?\d{2,4}\s?[eE]?\b|(?<![\d$.])20\d{2}\s?[eE]?\b(?!\s?[%x])|'\d{2}\s?[eE]?\b|"
    r"\b(?:fwd\.?|forward)?\s?n\s?t\s?m\s?e?\b|next[- ]twelve[- ]months?|\bforward\b)"
)
_MULT = r"(?:~|c\.\s?|approximately\s|about\s|roughly\s|a\s|an\s)?(?P<mult>\d{1,3}(?:\.\d+)?)\s?[x×]"
_MONEY = rf"{CUR}\s?(\d[\d,]*(?:\.\d+)?)\s?(bn|billion|b\b|mm|mn|million|m\b|k\b)?"
_TARGET_WORDS = r"price target|target price|\bpt\b|\btp\b|price objective|\bpo\b|fair value"
_BASIS_WORDS = (
    r"based on|derived|deriv|applying|apply\b|implies|we value|is valued|arrive|\bmultiple\b|"
    r"\bdcf\b|discounted cash|sum[- ]of[- ]the[- ]parts|\bsotp\b|blend"
)
_BOILERPLATE = r"rating system|under coverage|covered companies|analyst certif|disclosure|investment horizon"


@dataclass
class Stated:
    """One thing the report says, with where it says it."""

    value: float | None = None
    page: int | None = None
    quote: str = ""
    text: str = ""  # as printed, when the thing is not a number

    def __bool__(self) -> bool:
        return self.value is not None or bool(self.text)


@dataclass
class Component:
    method: str  # "P/E" | "EV/FCF" | ... (see METHODS)
    metric: str  # eps | fcf | ebitda | revenue | ...
    multiple: Stated = field(default_factory=Stated)
    period: str = ""  # "CY2028" | "FY2027" | "NTM" | "" (not stated)
    period_text: str = ""
    metric_value: Stated = field(default_factory=Stated)  # the estimate, when the sentence prints it
    weight: float | None = None  # stated share of a blend
    segment: str = ""  # sum of the parts: the part's name
    per_share: Stated = field(default_factory=Stated)  # sum of the parts: the part's value per share
    page: int | None = None
    quote: str = ""
    shared_multiple: bool = False  # one printed multiple read for several metrics ("8x P/E and EV/FCF")
    basis_assumed: bool = False  # "FCF multiple" with no EV/ or P/: read as a multiple of enterprise value


@dataclass
class Recipe:
    target: Stated = field(default_factory=Stated)
    target_date: str = ""  # "Dec-27" when the report dates its target
    horizon_months: Stated = field(default_factory=Stated)
    kind: str = "unknown"  # multiple | blend | dcf | dcf_blend | sotp | unknown
    components: list[Component] = field(default_factory=list)
    cash_per_share: Stated = field(default_factory=Stated)
    wacc: Stated = field(default_factory=Stated)
    cost_of_equity: Stated = field(default_factory=Stated)
    terminal_growth: Stated = field(default_factory=Stated)
    exit_multiple: Stated = field(default_factory=Stated)
    dcf_weight: float | None = None
    weights_stated: bool = False
    trading_multiples: list[Component] = field(default_factory=list)  # what the shares trade on today
    sentences: list[dict[str, Any]] = field(default_factory=list)  # the sentences read: page, quote
    unread: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ------------------------------------------------------------------------------------------ small readers
def _clean(s: str) -> str:
    """OCR habits: "N8x" for "~8x", "27.5<" for "27.5x", "N T M e" for "NTMe"."""
    s = re.sub(r"\bN(?=\d+(?:\.\d+)?\s?[x×]\b)", "~", s)
    s = re.sub(r"\bW(?=\d+(?:\.\d+)?\s?[x×]\b)", "~", s)
    s = re.sub(r"(?<=\d)<(?=\s)", "x", s)
    s = re.sub(r"\bN\s?T\s?M\s?e?\b", "NTMe", s)
    return s


def _method(text: str) -> tuple[str, str] | None:
    key = re.sub(r"\s+", "", text.lower())
    return METHODS.get(key)


def period_key(text: str, default_calendar: bool = True) -> str:
    """ "CY2028" / "FY2027" / "NTM" from the text as printed ("CY28E", "F2027", "2027e", "Fwd NTMe")."""
    t = text.strip().lower().replace(" ", "")
    if re.search(r"ntm|nexttwelve|forward|fwd", t):
        return "NTM"
    m = re.match(r"(cy|fy|c|f)?'?(\d{2,4})e?$", t)
    if not m:
        return ""
    yr = int(m.group(2))
    yr = yr + 2000 if yr < 100 else yr
    lead = m.group(1) or ("c" if default_calendar else "f")
    return f"{'CY' if lead.startswith('c') else 'FY'}{yr}"


def money(m: re.Match[str], g: int = 1) -> float:
    """$ millions from a match of ``_MONEY`` ("$12.57B" -> 12570), or dollars when no scale is printed."""
    v = float(m.group(g).replace(",", ""))
    scale = (m.group(g + 1) or "").lower()
    if scale in ("bn", "billion", "b"):
        return v * 1000
    if scale in ("mm", "mn", "million", "m"):
        return v
    if scale == "k":
        return v / 1000
    return v


def _has_scale(m: re.Match[str], g: int = 1) -> bool:
    return bool(m.group(g + 1))


def _page_sentences(pages: list[str]) -> list[tuple[int, str]]:
    return [(i + 1, _clean(s)) for i, text in enumerate(pages) for s in sentences(text or "")]


def _target_in(s: str, target: float | None) -> bool:
    if target is None:
        return False
    t = f"{target:g}"
    return bool(re.search(rf"{CUR}\s?{re.escape(t)}(?:\.0+)?(?![\d,]*\d)", s.replace(",", ""), re.I)) or bool(
        re.search(rf"(?:{_TARGET_WORDS})\s*(?:of|to|is|at|:)?\s*[a-z]{{0,3}}\s?{re.escape(t)}\b", s, re.I)
    )


def valuation_sentences(
    pages: list[str], target: float | None, company_re: re.Pattern[str] | None, sector: bool
) -> list[tuple[int, str]]:
    """The sentences that say how the target was set: a sentence that names the target (its value, or the
    words "price target" in a note about this company only) and how it was reached, and the two sentences
    after it on the same page. In a note covering several companies only sentences carrying this company's
    target value or name count, so another company's multiple is never read as this one's."""
    sents = _page_sentences(pages)
    out: list[tuple[int, str]] = []
    keep_page, keep_left = 0, 0
    for n, s in sents:
        if len(s) > 600 or re.search(_BOILERPLATE, s, re.I):  # a table or header block, or the small print
            keep_left = 0
            continue
        names_target = _target_in(s, target) or (not sector and re.search(_TARGET_WORDS, s, re.I) is not None)
        if sector and names_target and not _target_in(s, target):
            names_target = bool(company_re and company_re.search(s) and re.search(_TARGET_WORDS, s, re.I))
        has_basis = re.search(_BASIS_WORDS, s, re.I) is not None
        follows = keep_left > 0 and n == keep_page
        if names_target and has_basis:
            out.append((n, s))
            keep_page, keep_left = n, 2
        elif follows and (
            has_basis or re.search(r"\bwacc\b|terminal|discount rate|cost of equity|weight", s, re.I)
        ):
            if sector and re.search(_TARGET_WORDS, s, re.I) and not _target_in(s, target):
                keep_left = 0  # the note has moved on to another company's target
                continue
            out.append((n, s))
            keep_left -= 1
        elif follows:
            keep_left -= 1
    # the same sentence is often printed twice (front page and the valuation section): keep the first
    seen: set[str] = set()
    uniq = []
    for n, s in out:
        k = re.sub(r"\W+", "", s.lower())[:120]
        if k not in seen:
            seen.add(k)
            uniq.append((n, s))
    return uniq


def _is_trading(s: str, start: int) -> bool:
    """True when the multiple at ``start`` describes where the shares trade now, not the target."""
    clause_start = max(s.rfind(";", 0, start), s.rfind(". ", 0, start), 0)
    before = s[clause_start:start].lower()
    if re.search(
        r"trad(?:e|es|ing) at|trading on|currently at|shares? (?:are |is )?at\b|peers?\b[^,;]{0,40}$"
        r"|comp set|which trades|rolled from|\(was\b|from\b[^,;]{0,12}$|prior\b[^,;]{0,12}$|versus|"
        r"\bvs\.?\b|discount to|premium to|average of|median of",
        before,
    ):
        return not re.search(r"(?:based on|derived|applying|apply|we value|implies)[^;]{0,60}$", before)
    return False


def _components(
    sents: list[tuple[int, str]], calendar_default: bool
) -> tuple[list[Component], list[Component]]:
    """(components behind the target, multiples the shares trade on today)."""
    comps: list[Component] = []
    trading: list[Component] = []
    pat_a = re.compile(  # "8x (our) (CY28E) EV/FCF", "~30x new C22 EPS estimate of $13.75"
        rf"{_MULT}\s*(?:on |of |to |times |multiple (?:on|of|to) )?(?:our |the |new |revised |updated )*"
        rf"(?P<p1>{_PERIOD})?\s*(?:e\b|est\.?|estimated?)?\s*(?:non-gaap |adj\.? |adjusted |gaap )?"
        rf"(?P<metric>{_METRIC})",
        re.I,
    )
    pat_b = re.compile(  # "FCF multiple of 7x", "an assumed CY28e FCF multiple of 7x"
        rf"(?P<p1>{_PERIOD})?\s*(?P<metric>{_METRIC})\s+multiple\s+(?:of\s+)?{_MULT}", re.I
    )
    pat_c = re.compile(  # "a multiple of 8x ... (on|to) our CY28E FCF"
        rf"multiple of\s+{_MULT}[^.;]{{0,40}}?(?:on|to|of)\s+(?:our |the )?"
        rf"(?P<p1>{_PERIOD})?\s*(?P<metric>{_METRIC})",
        re.I,
    )
    pat_lost = re.compile(  # the multiple itself did not survive: "applying a •x EV/uFCF to our CY28E uFCF"
        rf"(?:applying|apply|based on|derived (?:from|using))\s+(?:an?\s+)?(?:\S{{0,3}}[x×]\s+)?"
        rf"(?:our\s+)?(?P<p1>{_PERIOD})?\s*(?P<metric>{_METRIC})(?:\s+multiple)?\b",
        re.I,
    )
    for n, s in sents:
        found_here: list[Component] = []
        spans: list[tuple[int, int]] = []
        for pat in (pat_a, pat_b, pat_c):
            for m in pat.finditer(s):
                if any(a <= m.start() < b for a, b in spans):
                    continue
                mm = _method(m.group("metric"))
                if not mm:
                    continue
                mult = float(m.group("mult"))
                if not 0.2 <= mult <= 400:
                    continue
                c = Component(
                    method=mm[0],
                    metric=mm[1],
                    multiple=Stated(mult, n, quote(s)),
                    page=n,
                    quote=quote(s),
                )
                c.basis_assumed = "/" not in m.group("metric") and mm[0].startswith("EV/")
                ptxt = m.group("p1") or ""
                c.period_text = ptxt.strip()
                c.period = period_key(ptxt, calendar_default) if ptxt else ""
                spans.append((m.start(), m.end()))
                if _is_trading(s, m.start()):
                    trading.append(c)
                    continue
                tail = s[m.end() : m.end() + 120]
                # further metrics sharing this multiple: "8x P/E, & EV/FCF", "8x/9x/11x on FCF, EPS and ..."
                for extra in re.finditer(rf"^\s*(?:,|&|and|/|\s)+\s*(?P<metric>{_METRIC})", tail, re.I):
                    em = _method(extra.group("metric"))
                    if em and em[0] != c.method:
                        c.shared_multiple = True
                        found_here.append(c)
                        c2 = Component(em[0], em[1], Stated(mult, n, quote(s)), page=n, quote=quote(s))
                        c2.shared_multiple = True
                        c2.period, c2.period_text = c.period, c.period_text
                        found_here.append(c2)
                        break
                else:
                    found_here.append(c)
        if not found_here and re.search(_TARGET_WORDS + r"|valu", s, re.I):
            lost = pat_lost.search(s)
            mm = _method(lost.group("metric")) if lost else None
            if lost and mm and not re.search(_MULT, s[lost.start() : lost.end()], re.I):
                c = Component(mm[0], mm[1], page=n, quote=quote(s))
                ptxt = lost.group("p1") or ""
                c.period_text, c.period = ptxt.strip(), period_key(ptxt, calendar_default) if ptxt else ""
                found_here.append(c)
        for c in found_here:
            _fill_period_and_estimate(c, s, calendar_default)
        shared_period = next((c for c in found_here if c.shared_multiple and c.period), None)
        for c in found_here:
            if c.shared_multiple and not c.period and shared_period is not None:
                c.period, c.period_text = shared_period.period, shared_period.period_text
        for c in found_here:
            if c.multiple.value is not None or not any(
                k.method == c.method and k.multiple.value is not None for k in comps
            ):
                comps.append(c)
    # one entry per method: the first with a multiple wins, a later sentence may add the missing pieces
    merged: dict[str, Component] = {}
    for c in comps:
        key = f"{c.method}|{c.segment}"
        have = merged.get(key)
        if have is None:
            merged[key] = c
            continue
        if have.multiple.value is None and c.multiple.value is not None:
            have.multiple = c.multiple
        if not have.period and c.period:
            have.period, have.period_text = c.period, c.period_text
        if have.metric_value.value is None and c.metric_value.value is not None:
            have.metric_value = c.metric_value
    return list(merged.values()), trading


def _fill_period_and_estimate(c: Component, s: str, calendar_default: bool) -> None:
    names = [k for k, v in METHODS.items() if v[1] == c.metric]
    name_re = "|".join(sorted({re.escape(k).replace("/", r"\s?/\s?") for k in names}, key=len, reverse=True))
    name_re = name_re.replace("freecashflow", r"free\s+cash\s+flow").replace("bookvalue", r"book\s+value")
    if not c.period:
        m = re.search(
            rf"(?P<p>{_PERIOD})\s*(?:e\b|est\.?)?\s*(?:u?{name_re}|estimates?)", s, re.I
        ) or re.search(rf"(?:{name_re})[^.;]{{0,25}}?(?P<p>{_PERIOD})", s, re.I)
        if m and period_key(m.group("p"), calendar_default):
            c.period_text, c.period = m.group("p").strip(), period_key(m.group("p"), calendar_default)
    if c.metric_value.value is None:
        m = re.search(
            rf"(?:u?(?:{name_re})|estimates?)\s*(?:e\b|est\.?|estimates?)?\s*(?:of|at|:|is)?\s*{_MONEY}",
            s,
            re.I,
        )
        if m:
            per_share = c.metric in ("eps", "book_value_per_share", "ffo_per_share", "affo_per_share") or (
                "per share" in s[m.end() : m.end() + 14].lower()
            )
            ok = _has_scale(m) != per_share or (per_share and not _has_scale(m))
            v = money(m)
            if ok and v > 0 and not _target_like(s, m):
                c.metric_value = Stated(v, c.page, quote(s))


def _target_like(s: str, m: re.Match[str]) -> bool:
    """The money matched is the target itself ("estimate ... PT of $315")."""
    return re.search(_TARGET_WORDS, s[max(0, m.start() - 25) : m.start()], re.I) is not None


def _weights(
    sents: list[tuple[int, str]], comps: list[Component], has_dcf: bool
) -> tuple[bool, float | None]:
    """Stated blend weights, set on ``comps``; (any stated, the DCF's weight)."""
    text = " ".join(s for _, s in sents)
    dcf_w: float | None = None
    stated = False
    n = len(comps) + (1 if has_dcf else 0)
    if n >= 2 and re.search(
        r"equal(?:ly)?[- ]weight|equal blend|simple average|50\s?/\s?50|average of", text, re.I
    ):
        for c in comps:
            c.weight = 1 / n
        return True, (1 / n if has_dcf else None)
    for c in comps:
        short = c.method.split("/")[-1]
        m = re.search(
            rf"(\d{{1,3}})\s?%\s*(?:weight(?:ing|ed)?\s*)?(?:on|to|for)?\s*(?:our\s+|the\s+)?(?:{re.escape(c.method)}|{short})\b",
            text,
            re.I,
        ) or re.search(rf"(?:{re.escape(c.method)}|{short})\b[^.;%]{{0,25}}?\((\d{{1,3}})\s?%", text, re.I)
        if m and 0 < float(m.group(1)) <= 100:
            c.weight = float(m.group(1)) / 100
            stated = True
    if has_dcf:
        m = re.search(
            r"(\d{1,3})\s?%\s*(?:weight(?:ing|ed)?\s*)?(?:on|to|for)?\s*(?:our\s+|the\s+)?dcf", text, re.I
        )
        m = m or re.search(r"dcf\b[^.;%]{0,25}?\((\d{1,3})\s?%", text, re.I)
        if m and 0 < float(m.group(1)) <= 100:
            dcf_w = float(m.group(1)) / 100
            stated = True
    return stated, dcf_w


def _sotp_parts(sents: list[tuple[int, str]]) -> list[Component]:
    """Parts of a sum of the parts that print their own value per share ("Cloud at $40 per share")."""
    parts: list[Component] = []
    pat = re.compile(
        rf"(?P<seg>[A-Z][A-Za-z&' -]{{2,40}}?)\s+(?:segment\s+|business\s+|division\s+)?"
        rf"(?:at|worth|valued at|contributes|of)\s+{CUR}\s?(?P<v>\d[\d,]*(?:\.\d+)?)\s?"
        r"(?:per share|/\s?share)",
        re.I,
    )
    for n, s in sents:
        for m in pat.finditer(s):
            seg = re.sub(r"^(?:and|with|plus|our|the)\s+", "", m.group("seg").strip(), flags=re.I)
            c = Component("SOTP", "", segment=seg, page=n, quote=quote(s))
            c.per_share = Stated(float(m.group("v").replace(",", "")), n, quote(s))
            near = s[max(0, m.start() - 60) : m.end() + 60]
            mm = re.search(rf"{_MULT}\s*(?:our\s+)?(?P<p1>{_PERIOD})?\s*(?P<metric>{_METRIC})", near, re.I)
            if mm and _method(mm.group("metric")):
                c.method, c.metric = _method(mm.group("metric"))  # type: ignore[misc]
                c.multiple = Stated(float(mm.group("mult")), n, quote(s))
            parts.append(c)
    return parts


def read(
    pages: list[str],
    view: dict[str, Any] | None = None,
    *,
    company: str = "",
    ticker: str = "",
    sector: bool = False,
    calendar_default: bool = True,
) -> Recipe:
    """The target's recipe from the report's page texts and the view the reader already took
    (:class:`erw.ingest.research_extract.View` as a dict: target, DCF inputs, their pages and quotes)."""
    view = view or {}
    r = Recipe()
    pages_of = view.get("field_pages") or {}
    quotes_of = view.get("field_quotes") or {}
    pt = view.get("price_target")
    if isinstance(pt, (int, float)) and pt > 0:
        r.target = Stated(
            float(pt), pages_of.get("price_target") or view.get("page"), quotes_of.get("price_target", "")
        )
    else:
        r.unread.append(
            "The price target: no sentence or table row in the report gives one that could be read."
        )
    names = [re.escape(x) for x in (company, ticker) if x and len(x) >= 2]
    company_re = re.compile(r"\b(?:" + "|".join(names) + r")\b", re.I) if names else None
    sents = valuation_sentences(pages, r.target.value, company_re, sector)
    r.sentences = [{"page": n, "quote": quote(s)} for n, s in sents]
    text = " ".join(s for _, s in sents)

    for name in ("wacc", "terminal_growth", "exit_multiple"):
        v = view.get(name)
        if isinstance(v, (int, float)):
            setattr(r, name, Stated(float(v), pages_of.get(name), quotes_of.get(name, "")))
    # the DCF's rates, where the earlier reader took none: only from the sentences that set the target
    for n, s in sents:
        for name, words in (
            ("wacc", r"wacc|weighted average cost of capital|discount rate"),
            (
                "terminal_growth",
                r"terminal growth(?: rate)?|perpetu(?:al|ity) growth(?: rate)?|long[- ]term growth(?: rate)?",
            ),
        ):
            if getattr(r, name):
                continue
            m = re.search(rf"\b(?:{words})\b[^.%\d]{{0,25}}(\d{{1,2}}(?:\.\d+)?)\s?%", s, re.I) or re.search(
                rf"(\d{{1,2}}(?:\.\d+)?)\s?%\s+(?:{words})\b", s, re.I
            )
            if m:
                setattr(r, name, Stated(float(m.group(1)) / 100, n, quote(s)))
    for n, s in sents:
        m = re.search(r"cost of equity[^.%]{0,25}?(\d{1,2}(?:\.\d+)?)\s?%", s, re.I)
        if m and not r.cost_of_equity:
            r.cost_of_equity = Stated(float(m.group(1)) / 100, n, quote(s))
        m = re.search(
            rf"(?:plus|\+|and|adding|add)\s+(?:our\s+|the\s+|[^.;]{{0,30}}?)?{CUR}\s?(\d[\d,]*(?:\.\d+)?)\s?"
            r"(?:per share|/\s?share)?\s*(?:of|in)?\s*(?:net\s+)?cash(?:\s+per share)?",
            s,
            re.I,
        ) or re.search(
            rf"(?:net\s+)?cash (?:per share )?of\s+{CUR}\s?(\d[\d,]*(?:\.\d+)?)\s?(?:per share|/\s?share)",
            s,
            re.I,
        )
        if m and not r.cash_per_share and re.search(_TARGET_WORDS + r"|valu|based on", s, re.I):
            v = float(m.group(1).replace(",", ""))
            if r.target.value is None or v < r.target.value:
                r.cash_per_share = Stated(v, n, quote(s))
        m = re.search(
            r"\b((?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[- ]'?\d{2,4})\s+"
            r"(?:price target|pt|tp)\b",
            s,
            re.I,
        )
        m = m or re.search(
            r"(?:year[- ]end|ye|end of)\s?'?(20\d{2}|\d{2})\s+(?:price target|pt|tp)\b", s, re.I
        )
        if m and not r.target_date:
            r.target_date = m.group(1)
    for n, s in _page_sentences(pages):
        m = re.search(
            r"(?:price targets?|target prices?|pts?)\b[^.]{0,80}?(\d{1,2})[- ]?(?:m\b|months?|mth)", s, re.I
        ) or re.search(
            r"(\d{1,2})[- ]?(?:month|mth|m)\s+(?:price target|target price|pt\b|tp\b|forecast period)",
            s,
            re.I,
        )
        if m and 3 <= int(m.group(1)) <= 36:
            r.horizon_months = Stated(float(m.group(1)), n, quote(s))
            break

    has_dcf = bool(re.search(r"\bdcf\b|discounted cash flow", text, re.I)) or bool(
        r.wacc or r.terminal_growth
    )
    is_sotp = bool(re.search(r"sum[- ]of[- ]the[- ]parts|\bsotp\b", text, re.I))
    comps, trading = _components(sents, calendar_default)
    r.trading_multiples = trading
    if is_sotp:
        parts = _sotp_parts(sents)
        r.kind = "sotp"
        r.components = parts or comps
        if not parts:
            r.unread.append(
                "The parts of the sum of the parts: the report names the method, but no sentence gives each "
                "part's value per share."
            )
        return r
    r.components = comps
    r.weights_stated, r.dcf_weight = _weights(sents, comps, has_dcf)
    if has_dcf and comps:
        r.kind = "dcf_blend"
    elif has_dcf:
        r.kind = "dcf"
    elif len(comps) > 1:
        r.kind = "blend"
    elif comps:
        r.kind = "multiple"
    else:
        r.kind = "unknown"
        if r.target:
            r.unread.append(
                "The valuation method: no sentence near the target says how it was set (a multiple, a "
                "discounted cash flow or a sum of the parts)."
            )
    for c in comps:
        if c.multiple.value is None:
            r.unread.append(
                f"The {c.method} multiple: the report names the method"
                + (f" on its {c.period_text} estimate" if c.period_text else "")
                + f" but the number could not be read (page {c.page})."
            )
        if not c.period:
            r.notes.append(f"{c.method}: the report does not say which year's estimate the multiple is on.")
        if c.basis_assumed:
            r.notes.append(
                f"The report gives a multiple of {c.metric.replace('_', ' ')} without saying whether it is "
                "on "
                "enterprise value or on the share price; it is read as enterprise value."
            )
    if has_dcf:
        if not r.wacc and not r.cost_of_equity:
            r.unread.append("The DCF's discount rate: not stated in a sentence that could be read.")
        if not r.terminal_growth and not r.exit_multiple:
            r.unread.append("The DCF's terminal value (growth rate or exit multiple): not stated.")
    if len(comps) + (1 if has_dcf else 0) > 1 and not r.weights_stated:
        r.notes.append("The report blends methods without stating their weights.")
    return r
