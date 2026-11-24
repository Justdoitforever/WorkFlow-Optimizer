"""Catalysts: dated, forward events from the filings and the run's documents. A risk factor is not a
catalyst, and a date is never invented: an event whose date cannot be found is listed with "date not
found"; the next results date projected from last year's release is labelled as an estimate with its
basis.

Sources, in order:

1. the next quarterly results: a date stated in the company's own documents (call transcript, release,
   presentation), else a year after the matching release in the company's 8-K Item 2.02 filings, marked
   as not confirmed;
2. forward events with a stated date in the run's documents (investor days, launches, conferences,
   regulatory decisions, contract renewals, deal closings), about this company only;
3. the annual meeting from the proxy statement, and contract or debt dates the 10-K states.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from erw.services.report_draft import text as tx
from erw.services.report_draft.sources import Sources
from erw.services.report_draft.writer import ASSUMPTION, FACT, fragment_url, short_quote, third_person

EVENT = re.compile(
    r"\b(?:investor day|analyst day|capital markets day|investor meeting|user conference|developer "
    r"conference|"
    r"(?:annual|flagship) (?:conference|event|summit)|keynote|product launch|launch(?:es|ed|ing)?|"
    r"general availability|roll-?out|ship(?:s|ping)? (?:in|by)|release(?:s|d)? (?:in|on|by)|"
    r"approval|pdufa|fda|ruling|court|trial|verdict|decision|deadline|tariff|rate case|"
    r"contract (?:renewal|expir\w*)|renewal|expir\w+|(?:deal|transaction|acquisition|merger) (?:to )?clos\w+|"
    r"clos(?:e|ing) of the (?:acquisition|merger|transaction)|spin-?off|separation|annual meeting|"
    r"price increase|guidance (?:update|reset)|(?:report|announce)s? (?:its "
    r")?(?:fourth|first|second|third|q[1-4])[- ]quarter)\b",
    re.I,
)
RESULTS = re.compile(
    r"\b(?:report|announce|release|host)\w* (?:its |our |the )?(?:(?:first|second|third|fourth|q[1-4])[- "
    r"]quarter|"
    r"quarterly|full[- ]year|fiscal (?:year )?\d{4}|year[- ]end)\b[^.]{0,80}\bresults\b",
    re.I,
)
FUTURE = re.compile(
    r"\b(?:will|plans? to|expects? to|scheduled|upcoming|next|later this|anticipat\w+|on track to)\b", re.I
)


@dataclass
class Catalyst:
    event: str
    date: str  # ISO date, "" when not found
    when: str  # as the source puts it, or "date not found"
    basis: str  # where it comes from, in words
    claim: str = FACT
    sources: list[str] = field(default_factory=list)
    exact: bool = True
    watch: str = ""  # what to look at, filled by the section writer

    def field_value(self) -> dict[str, str]:
        """The Stage 6 ``catalysts[]`` item."""
        return {"event": self.event, "date": self.date}


def build(src: Sources, limit: int = 6) -> list[Catalyst]:
    out: list[Catalyst] = []
    nxt = _next_results(src)
    out.append(nxt)
    out += _later_results(src, nxt)
    out += _from_documents(src)
    out += _from_filings(src)
    seen: set[tuple[str, str]] = set()
    keep: list[Catalyst] = []
    for c in out:
        key = (" ".join(sorted(tx.words_of(c.event)))[:60], c.date[:7])
        if key in seen:
            continue
        seen.add(key)
        keep.append(c)
    dated = sorted([c for c in keep if c.date], key=lambda c: c.date)
    undated = [c for c in keep if not c.date]
    return (dated + undated)[:limit]


def _next_results(src: Sources) -> Catalyst:
    """The next quarterly results: stated in a company document, else projected from the 8-K history."""
    as_of = src.as_of
    for rec in sorted(src.docs, key=lambda r: str(r.get("report_date") or ""), reverse=True):
        if rec.get("doc_type") not in ("earnings_call", "company_presentation", "conference_transcript"):
            continue
        for no, page in enumerate(rec.get("text") or [], start=1):
            if not isinstance(page, str):
                continue
            for s in tx.sentences(page):
                if not RESULTS.search(s) or tx.boilerplate(s):
                    continue
                for d, written, exact in tx.dates_in(s):
                    if d > as_of and exact:
                        return Catalyst(
                            "Next quarterly results",
                            d.isoformat(),
                            written,
                            f"stated in {rec.get('title') or rec.get('filename') or 'a company document'}",
                            FACT,
                            [f"{rec.get('doc_id')} p.{no}"],
                        )
    past = [date.fromisoformat(x) for x in src.earnings_dates if re.fullmatch(r"\d{4}-\d{2}-\d{2}", x)]
    if past:
        ahead = sorted(d + timedelta(days=364) for d in past if d + timedelta(days=364) > as_of)
        if ahead:
            nxt = ahead[0]
            base = nxt - timedelta(days=364)
            return Catalyst(
                "Next quarterly results",
                nxt.isoformat(),
                f"expected around {nxt:%B %d, %Y}",
                f"a year after the {base.isoformat()} results release (8-K Item 2.02 on SEC EDGAR); the "
                "company "
                "has not confirmed the date in the documents read",
                ASSUMPTION,
                [],
                exact=False,
            )
    why = src.problem("8-K") or (
        "no earnings release (8-K Item 2.02) in the company's recent EDGAR filings"
        if src.edgar_checked
        else src.problem("10-K")
    )
    return Catalyst(
        "Next quarterly results", "", "date not found", why or "no source states it", FACT, [], exact=False
    )


def _later_results(src: Sources, first: Catalyst, horizon_days: int = 200) -> list[Catalyst]:
    """The results release after the next one, projected the same way (a year after last year's 8-K
    Item 2.02 date) and only when it falls within about two quarters. Labelled expected, not confirmed."""
    if not first.date:
        return []
    start = date.fromisoformat(first.date)
    past = [date.fromisoformat(x) for x in src.earnings_dates if re.fullmatch(r"\d{4}-\d{2}-\d{2}", x)]
    ahead = sorted(
        d + timedelta(days=364)
        for d in past
        if start + timedelta(days=45) < d + timedelta(days=364) <= src.as_of + timedelta(days=horizon_days)
    )
    if not ahead:
        return []
    nxt = ahead[0]
    return [
        Catalyst(
            "Following quarterly results",
            nxt.isoformat(),
            f"expected around {nxt:%B %d, %Y}",
            f"a year after the {(nxt - timedelta(days=364)).isoformat()} results release (8-K Item 2.02 on "
            "SEC "
            "EDGAR); not confirmed by the company",
            ASSUMPTION,
            [],
            exact=False,
        )
    ]


def _from_documents(src: Sources) -> list[Catalyst]:
    own = tx.names_of(src.company, src.ticker)
    others = tx.other_names(list((src.data.business or {}).get("peers") or []), own)
    out: list[Catalyst] = []
    undated: list[Catalyst] = []
    for rec in src.docs:
        doc_date = _iso(str(rec.get("report_date") or ""))
        sector = str(rec.get("scope") or "") == "sector"
        own_doc = rec.get("doc_type") in ("earnings_call", "company_presentation", "conference_transcript")
        for no, page in enumerate(rec.get("text") or [], start=1):
            if not isinstance(page, str) or tx.disclosure_page(page):
                continue
            for s in tx.sentences(page):
                m = EVENT.search(s)
                if not m or len(s) > 360 or tx.boilerplate(s) or RESULTS.search(s):
                    continue
                if (sector and not tx.mentions(s, own)) or not tx.about_company(s, own, others):
                    continue
                future = [
                    (d, w, e)
                    for d, w, e in tx.dates_in(s)
                    if d > src.as_of and (doc_date is None or d >= doc_date)
                ]
                ref = f"{rec.get('doc_id')} p.{no}"
                who = rec.get("broker") or rec.get("title") or rec.get("filename") or "an uploaded document"
                event = _event_name(s, m.group(0), src.short)
                if future:
                    d, written, exact = min(future)
                    out.append(
                        Catalyst(
                            event,
                            d.isoformat(),
                            written,
                            f"{who} ({rec.get('report_date') or 'undated'})",
                            FACT,
                            [ref],
                            exact,
                        )
                    )
                elif own_doc and FUTURE.search(s) and not tx.dates_in(s) and len(undated) < 2:
                    undated.append(
                        Catalyst(
                            event, "", "date not found", f"{who}: “{short_quote(s, 25)}”", FACT, [ref], False
                        )
                    )
    return out + undated


def _event_name(sentence: str, hit: str, company: str) -> str:
    """A short event name around the matched words: the clause that contains them."""
    s = third_person(sentence, company)
    for clause in re.split(r"[;:]|, (?:and|but|while|which) ", s):
        if hit.lower() in clause.lower():
            return short_quote(clause.strip(" ,."), 16).rstrip(".")
    return short_quote(s, 16).rstrip(".")


def _from_filings(src: Sources) -> list[Catalyst]:
    out: list[Catalyst] = []
    if src.proxy and src.proxy.text:
        m = re.search(
            r"annual meeting of "
            r"(?:stock|share)holders[^.]{0,160}?\b(?:on|held)\s+(?:\w+day,\s+)?([A-Z][a-z]+\.? \d{1,2}, "
            r"20\d\d)",
            src.proxy.text,
            re.I,
        )
        if m:
            for d, written, _exact in tx.dates_in(m.group(1)):
                nxt = d + timedelta(days=364)
                if d <= src.as_of < nxt:
                    # last year's meeting: the next one is expected about a year later, not yet called
                    out.append(
                        Catalyst(
                            "Annual meeting of shareholders",
                            nxt.isoformat(),
                            f"expected around {nxt:%B %Y}",
                            f"a year after the {d.isoformat()} meeting in the proxy statement "
                            f"({src.proxy.label}); "
                            "the next meeting has not been called in the filings read",
                            ASSUMPTION,
                            [fragment_url(src.proxy.url, m.group(0))],
                            exact=False,
                        )
                    )
                if d > src.as_of:
                    out.append(
                        Catalyst(
                            "Annual meeting of shareholders",
                            d.isoformat(),
                            written,
                            f"proxy statement ({src.proxy.label})",
                            FACT,
                            [fragment_url(src.proxy.url, m.group(0))],
                        )
                    )
    if src.tenk:
        for part in ("business", "mdna"):
            for s in tx.filing_sentences(src.tenk.parts.get(part, "")):
                if len(s) > 300 or not re.search(
                    r"\b(?:expir\w+|matur\w+|renew\w*|effective (?:on|as of)|deadline)\b", s, re.I
                ):
                    continue
                future = [(d, w, e) for d, w, e in tx.dates_in(s) if d > src.as_of and e]
                if future:
                    d, written, _ = min(future)
                    m2 = re.search(
                        r"\b(?:expir\w+|matur\w+|renew\w*|effective (?:on|as of)|deadline)\b", s, re.I
                    )
                    out.append(
                        Catalyst(
                            _event_name(s, m2.group(0) if m2 else "", src.short),
                            d.isoformat(),
                            written,
                            f"10-K ({src.tenk.label})",
                            FACT,
                            [fragment_url(src.tenk.url, s)],
                        )
                    )
                if len(out) >= 4:
                    return out
    return out


def _iso(text: str) -> date | None:
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None
