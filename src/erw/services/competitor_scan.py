"""Competitors management names on earnings calls, over the last five years.

**Where the text comes from** (free, permitted sources only):

1. Transcripts the analyst uploaded to the run: earnings calls, conference and investor-day transcripts,
   company presentations. Any date, all of them.
2. SEC EDGAR, five years back (:mod:`erw.ingest.call_history`): results 8-Ks (press release, CFO
   commentary, prepared remarks, and the transcript where the company furnishes it), Regulation FD 8-Ks
   and Form 425s that carry a transcript or prepared remarks.

3. The company's own investor-relations site (:mod:`erw.ingest.ir_site`): transcripts and prepared
   remarks it posts, read only where its robots.txt and its terms of use allow automated access. A site
   that blocks or forbids it is skipped and the reason is noted (``ERW_IR_SITE=0`` turns this source off).

No third-party transcript website is read: the free ones forbid automated collection in their terms of
use, and paid transcript APIs need a key the owner has not approved. Years with no call text are stated
as gaps.

**What counts as a competitor named.** A company named in a sentence about competition: after a cue
("compete with", "versus", "share from", "displacing", "win rates against", "takeouts of", "replacing"),
or in a sentence that talks about competition. Names are resolved with the peer reader's guards
(:class:`erw.agents.stage2_peers.Resolver`: SEC's list of listed companies, the brand table, never the
company itself, never a supplier, customer, partner or acquisition). Table rows, boilerplate and the
operator's lines are left out (:func:`erw.services.doc_screen.kind`). A question on the call is the
analyst speaking: it is kept, but counts for less than management's own words.

**Score**, per competitor: for each call, the strongest mention (speaker x context), weighted by
recency (half each :data:`HALF_LIFE_YEARS`), summed over calls. Management's mentions rank first, as the
peer rule says. The timeline (calls per year) shows who appears and who drops away.

Results are cached per company under ``data/cache/competitor_scan/<TICKER>.json`` and rebuilt when older
than a week or when a transcript is added to the run. Stage 2's peer suggestions read the cache
(:func:`cached`); nothing is written into a stage's output without the analyst accepting it.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from erw.agents import stage2_peers as pm
from erw.domain.models import ClaimType
from erw.domain.stages.stage2_business import SourceRef
from erw.ingest import call_history as ch
from erw.ingest import earnings_release as er
from erw.nlp import call_analysis as ca
from erw.services import doc_screen

VERSION = 3
HALF_LIFE_YEARS = 2.0
STALE_S = 7 * 86400
SPEAKER_WEIGHT = {"management": 1.0, "company": 0.8, "analyst": 0.35}
IMPLICIT_WEIGHT = 0.6  # named in a sentence about competition, not right after a cue
MAX_QUOTES = 6
STAGE2_WEIGHT = 1.5  # an uploaded transcript's sentence weighs this much in the Stage 2 peer reader
UPLOAD_TYPES = ("earnings_call",)
UPLOAD_STORES = ("conference_transcript", "company_presentation")

# A cue right before a list of names: the competition is explicit.
_CUE = (
    r"\bcompet\w*\s+(?:head[- ]to[- ]head\s+)?(?:with|against|from)\s+"
    r"|\b(?:versus|vs\.?)\s+"
    r"|\bshare\s+(?:gains?\s+)?(?:from|against)\s+"
    r"|\bdisplac\w*\s+(?:(?:the|legacy|incumbent)\s+)*"
    r"|\bwin\s+rates?\s+(?:against|versus|vs\.?|over)\s+"
    r"|\b(?:wins?|winning|won)\s+(?:against|over)\s+"
    r"|\btake-?outs?\s+(?:of|from|against)\s+"
    r"|\bcompetitive\s+(?:takeouts?|displacements?|wins?)\s+(?:of|from|against|over)\s+"
    r"|\breplac(?:e|es|ed|ing)\s+(?:(?:the|legacy|incumbent)\s+)*"
    r"|\b(?:switch\w*|migrat\w+|mov\w+)\s+(?:away\s+)?(?:from|off(?:\s+of)?)\s+"
    r"|\brivals?\s+(?:such\s+as|like|including)?\s*"
)
CUE = re.compile(_CUE, re.I)
# The weak cues ("versus", "replacing", "moving from") also start ordinary phrases ("versus last year",
# "replacing Windows 10"): a name after them must be a listed company, never an unlisted one.
WEAK = re.compile(r"\s*(?:versus|vs\b|replac|switch|migrat|mov)", re.I)
EXPLICIT = re.compile(_CUE + r"|" + pm._COMPETE, re.I)


# ------------------------------------------------------------------ cache
def enabled() -> bool:
    """``ERW_CALL_SCAN=0`` turns off the background scan and the Stage 2 agent's reading of the cache."""
    return os.environ.get("ERW_CALL_SCAN", "1").strip() != "0"


def cache_root(base: Path | None = None) -> Path:
    if base is not None:
        return base
    from erw.config import settings

    return settings().cache_dir / "competitor_scan"


def _path(ticker: str, base: Path | None = None) -> Path:
    return cache_root(base) / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', ticker.upper()) or 'none'}.json"


def cached(ticker: str, base: Path | None = None) -> dict[str, Any] | None:
    """The last scan for a company, or None (never scanned, or by an older version of this reader)."""
    if not ticker:
        return None
    try:
        data: dict[str, Any] = json.loads(_path(ticker, base).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if data.get("version") == VERSION else None


def _save(result: dict[str, Any], base: Path | None = None) -> None:
    path = _path(result["ticker"], base)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


# ------------------------------------------------------------------ sources
def uploaded(run_id: str, company: str = "", docs_base: Path | None = None) -> list[er.Material]:
    """Every call, conference or investor-day transcript and company presentation the analyst uploaded
    to the run (not the releases the earnings-call job fetched), newest first."""
    from erw.services import research_docs as docs

    out = []
    for rec in docs.documents(run_id, docs_base):
        store = str(rec.get("store_type") or "")
        if rec.get("auto_source") or not docs.used(rec):
            continue
        if rec.get("doc_type") not in UPLOAD_TYPES and store not in UPLOAD_STORES:
            continue
        text = "\n".join(p for p in rec.get("text") or [] if isinstance(p, str))
        if len(text.split()) < 80:
            continue
        when = str(rec.get("report_date") or "")[:10] or str(rec.get("added_at") or "")[:10]
        kind = (
            er.TRANSCRIPT if re.search(r"\boperator\b|question[- ]and[- ]answer", text, re.I) else er.REMARKS
        )
        what = {
            "conference_transcript": "conference transcript",
            "company_presentation": "company presentation",
        }.get(store, "earnings call transcript")
        out.append(
            er.Material(
                kind=kind,
                call_date=when,
                source=f"{company or rec.get('company') or 'Company'} {what}, {when} "
                f"(uploaded: {rec.get('filename', 'file')})",
                parts=[er.Part(what.capitalize(), kind, text)],
                period=er.period_of(text),
                doc_id=str(rec.get("doc_id") or ""),
                origin="upload",
            )
        )
    return sorted(out, key=lambda m: m.call_date, reverse=True)


def upload_signature(run_id: str, docs_base: Path | None = None) -> str:
    """Changes when a transcript is added to or removed from the run (metadata only: no text read)."""
    from erw.services import research_docs as docs

    try:
        recs = docs.documents(run_id, docs_base, with_text=False)
    except Exception:  # noqa: BLE001 - an unreadable store means "no uploads"
        return ""
    return ",".join(
        sorted(
            str(r.get("doc_id") or "")
            for r in recs
            if not r.get("auto_source")
            and (r.get("doc_type") in UPLOAD_TYPES or str(r.get("store_type") or "") in UPLOAD_STORES)
        )
    )


# ------------------------------------------------------------------ reading one call
@dataclass(frozen=True)
class Said:
    text: str
    who: str  # management | analyst | company
    speaker: str
    role: str
    section: str
    before: str  # the previous sentence by the same speaker group, for context


_ANSWER = {"a", "answer", "answers"}
_QUESTION = {"q", "question", "questions"}


def _who(line: ca.Line) -> str:
    """management | analyst | company. Transcripts that mark turns "Q - name" / "A - name" (some
    terminal exports) put the label where the speaker goes: "A" is management answering."""
    speaker = line.speaker.strip().lower()
    if speaker in _ANSWER:
        return "management"
    if speaker in _QUESTION or line.group == ca.ANALYSTS:
        return "analyst"
    if line.text.rstrip(" \"'”’)").endswith("?") and line.group != ca.COMPANY:
        return "analyst"
    return "management" if line.group == ca.MANAGEMENT else "company"


def sentences(mat: er.Material) -> list[Said]:
    """The call's sentences with who said them; table rows and boilerplate left out (the document
    screen's rules)."""
    out: list[Said] = []
    prev = ""
    for line in ca.lines(mat):
        kind, _why = doc_screen.kind(line.text, "earnings_call")
        if kind in (doc_screen.TABLE_ROW, doc_screen.BOILERPLATE):
            continue
        out.append(Said(line.text, _who(line), line.speaker, line.role, line.section, prev))
        prev = line.text
    return out


def cue_mentions(text: str) -> list[pm.Mention]:
    """Names right after an explicit competition cue ("win rates against X and Y")."""
    found: list[pm.Mention] = []
    for m in CUE.finditer(text):
        names = pm.list_after(text, m.end())
        for n in names:
            if all(f.name != n for f in found):
                found.append(pm.Mention(n, "competitor", True, tuple(x for x in names if x != n)))
    return found


def _weak_only(text: str, name: str) -> bool:
    """Whether the cue right before ``name`` is a weak one ("versus", "replacing") and the sentence
    says nothing else about competition."""
    i = text.find(name)
    if i < 0:
        return False
    last = None
    for c in CUE.finditer(text[:i]):
        last = c
    return last is not None and bool(WEAK.match(last.group(0))) and not pm.COMPETE.search(text)


def _unused_source(_quote: str, _relation: str) -> SourceRef:
    return SourceRef()


_SAID_BY = re.compile(
    r"(?:said|says|stated|commented|added|noted)\s+([A-Z][\w.'’-]+(?:\s+[A-Z][\w.'’-]+){1,3})"
)


def people(mat: er.Material, said: list[Said]) -> frozenset[str]:
    """The people the material quotes or lets speak ("George Kurtz"): never companies, even when a
    first name is also the first word of a listed company's name."""
    names = {s.speaker for s in said if len(s.speaker.split()) >= 2}
    names |= {m.group(1) for m in _SAID_BY.finditer(mat.text)}
    return frozenset(n.lower() for n in names if n)


_IN_NAME = re.compile(r"(?<=[A-Za-z] )(?:Rivals?|Compet\w*)\b")


def own_terms(said: list[Said], minimum: int = 3) -> set[str]:
    """Names the call uses ``minimum`` times or more in sentences that are not about competition."""
    counts: dict[str, int] = {}
    for s in said:
        if pm.COMPETE_WIDE.search(s.text):
            continue
        for n in pm.candidate_names(s.text):
            counts[n.lower()] = counts.get(n.lower(), 0) + len(re.findall(rf"\b{re.escape(n)}\b", s.text))
    return {n for n, k in counts.items() if k >= minimum}


def mentions_in(mat: er.Material, resolver: pm.Resolver, label: str) -> list[dict[str, Any]]:
    """Every competitor the call names, one row per (sentence, company).

    A name the call uses again and again outside talk of competition (three times or more) is the
    company's own product or programme ("With Flex, we displace…"): it counts only after an explicit cue
    ("win rates against X"), never from a sentence that merely mentions competitors."""
    out: list[dict[str, Any]] = []
    said = sentences(mat)
    who_spoke = people(mat, said)
    own = own_terms(said)
    for s in said:
        # "Marvel Rivals", "Competitive Edge Inc": a cue word inside a name is not a cue
        text = _IN_NAME.sub(lambda m: "X" * len(m.group(0)), s.text)
        p = pm.Passage(
            text,
            _unused_source,
            s.who,
            label,
            1.0,
            s.before,
            strict=True,
            published=mat.call_date,
            ignore=who_spoke,
        )
        base = pm.mentions(p)
        extra = cue_mentions(text)
        merged = {m.name: m for m in base}
        for m in extra:
            if m.name not in merged or not merged[m.name].enumerated:
                merged[m.name] = m
        found = [m for m in merged.values() if m.relation == "competitor"]
        if not found:
            continue
        cued = {m.name for m in extra}
        for m, comp in resolver.companies(p, found):
            weak = m.name in cued and _weak_only(text, m.name)
            if weak and not comp.ticker:
                continue  # "versus Prior Year": only a listed company counts after a weak cue
            explicit = m.name in cued or (m.enumerated and bool(EXPLICIT.search(text)))
            if not explicit and m.name.lower() in own:
                continue  # the company's own product, in a sentence that mentions competitors
            if not explicit and _adjective_only(text, m.name, comp):
                continue  # "American banks", "Basel III rules": a word of a company's name, not the company
            out.append(
                {
                    "key": comp.key,
                    "ticker": comp.ticker,
                    "name": comp.name,
                    "cik": comp.cik,
                    "as_written": m.name,
                    "who": s.who,
                    "speaker": s.speaker,
                    "role": s.role,
                    "section": s.section,
                    "explicit": explicit,
                    "quote": pm.trim_quote(s.text, m.name),
                }
            )
    return out


_ROMAN = r"[IVX]{1,4}"
_NOT_A_NOUN = {
    *"and or nor but to in on at of for from with by is are was were be been has have had".split(),
    *"will would can".split(),
    *"could should may might as than then that which who whom whose its it we they them us our their".split(),
    *"too also again today now here there this these those so just even still very".split(),
    *"competition competitor competitors competing rival rivals".split(),  # "PayPal competition" is PayPal
}


def _modifier_after(text: str, end: int) -> bool:
    m = re.match(rf"\s+([a-z][a-z-]*|{_ROMAN})\b", text[end:])
    if m is None:
        return False
    return re.fullmatch(_ROMAN, m.group(1)) is not None or m.group(1) not in _NOT_A_NOUN


def _adjective_only(text: str, name: str, comp: Any) -> bool:
    """True when the name is a word of the company's registered name used as something else:
    * one word, not the ticker, followed every time by a noun or a numeral ("American banks", "Basel III");
    * the first word of the registered name plus words that are not in it ("Basel III" for Basel Medical
      Group), which the name list matched by its first word only.
    A brand alias ("Google Cloud" for Alphabet) is untouched: its first word is not the registered name's."""
    words = name.split()
    full = str(getattr(comp, "name", "") or "")
    full_words = [w.lower().strip(",.") for w in full.split()]
    if not words or not full_words or name.strip().lower() == str(getattr(comp, "ticker", "") or "").lower():
        return False
    if len(words) > 1:
        if words[0].lower() != full_words[0]:
            return False
        return any(w.lower().strip(",.") not in full_words for w in words[1:])
    if len(full_words) < 2 or full_words == [name.lower()]:
        return False
    hits = list(re.finditer(rf"\b{re.escape(name)}\b", text))
    return bool(hits) and all(_modifier_after(text, h.end()) for h in hits)


# ------------------------------------------------------------------ scoring
def recency(day: str, newest: str) -> float:
    try:
        age = (date.fromisoformat(newest[:10]) - date.fromisoformat(day[:10])).days
    except ValueError:
        return 0.5
    return float(0.5 ** (max(age, 0) / (365.25 * HALF_LIFE_YEARS)))


def weight(row: dict[str, Any], newest: str) -> float:
    w = SPEAKER_WEIGHT.get(row["who"], 0.5) * (1.0 if row["explicit"] else IMPLICIT_WEIGHT)
    return round(w * recency(row["date"], newest), 4)


def _year(day: str) -> int:
    try:
        return int(day[:4])
    except ValueError:
        return 0


def score(rows: list[dict[str, Any]], newest: str, first_year: int, last_year: int) -> list[dict[str, Any]]:
    """One entry per competitor, management-named first, then by score."""
    by: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        r["weight"] = weight(r, newest)
        by.setdefault(r["key"], []).append(r)
    out = []
    for key, rs in by.items():
        per_call: dict[str, float] = {}
        for r in rs:
            per_call[r["call"]] = max(per_call.get(r["call"], 0.0), r["weight"])
        mgmt_calls = {r["call"] for r in rs if r["who"] in ("management", "company")}
        analyst_calls = {r["call"] for r in rs if r["who"] == "analyst"} - mgmt_calls
        years: dict[str, int] = {}
        for call in {r["call"] for r in rs}:
            y = str(_year(next(r["date"] for r in rs if r["call"] == call)))
            years[y] = years.get(y, 0) + 1
        dates = sorted(r["date"] for r in rs if r["date"])
        first, last = (dates[0], dates[-1]) if dates else ("", "")
        quotes = sorted(rs, key=lambda r: (-(r["who"] != "analyst"), -r["weight"], r["date"]))
        picked: list[dict[str, Any]] = []
        for r in quotes:
            if len(picked) >= MAX_QUOTES:
                break
            if all(q["quote"] != r["quote"] for q in picked):
                picked.append({k: r[k] for k in QUOTE_KEYS})
        top = rs[0]
        out.append(
            {
                "key": key,
                "ticker": top["ticker"],
                "name": top["name"],
                "cik": top["cik"],
                "listed": bool(top["ticker"]),
                "score": round(sum(per_call.values()), 3),
                "calls": len(per_call),
                "management_calls": len(mgmt_calls),
                "analyst_calls": len(analyst_calls),
                "explicit": any(r["explicit"] for r in rs),
                "first_seen": first,
                "last_seen": last,
                "by_year": dict(sorted(years.items())),
                "trend": trend(first, last, first_year, last_year),
                "quotes": picked,
            }
        )
    out.sort(key=lambda h: (-(h["management_calls"] > 0), -h["score"], -h["calls"], h["name"]))
    return out


QUOTE_KEYS = (
    "date",
    "who",
    "speaker",
    "role",
    "section",
    "explicit",
    "quote",
    "source",
    "url",
    "ref",
    "kind",
    "origin",
)


def trend(first: str, last: str, first_year: int, last_year: int) -> str:
    """new: first named in the last two years of a window that started well before; dropped: not named
    in the last two years; "" otherwise."""
    fy, ly = _year(first), _year(last)
    if not fy:
        return ""
    if ly and ly <= last_year - 2:
        return "dropped"
    if fy >= last_year - 1 and first_year <= last_year - 3:
        return "new"
    return ""


# ------------------------------------------------------------------ coverage
def coverage(materials: list[er.Material], first_year: int, last_year: int) -> dict[str, Any]:
    """Which years have call text (a transcript or prepared remarks) and which only a press release."""
    years: dict[int, dict[str, int]] = {
        y: {"calls": 0, "remarks": 0, "releases": 0} for y in range(first_year, last_year + 1)
    }
    for m in materials:
        y = _year(m.call_date)
        if y not in years:
            continue
        slot = "calls" if m.kind == er.TRANSCRIPT else "remarks" if m.kind == er.REMARKS else "releases"
        years[y][slot] += 1
    calls = [y for y, v in years.items() if v["calls"]]
    remarks = [y for y, v in years.items() if v["remarks"] and not v["calls"]]
    releases = [y for y, v in years.items() if v["releases"] and not (v["calls"] or v["remarks"])]
    none = [y for y, v in years.items() if not any(v.values())]
    lines = []
    if calls:
        lines.append(f"Call transcripts found for {span(calls)}.")
    else:
        lines.append("No call transcript was found for any year.")
    if remarks:
        lines.append(f"Prepared remarks or CFO commentary only (no Q&A) for {span(remarks)}.")
    if releases:
        lines.append(f"Earnings press releases only (not the call) for {span(releases)}.")
    if none:
        lines.append(f"Nothing found for {span(none)}: not available.")
    missing_calls = [y for y in years if y not in calls]
    if missing_calls and calls:
        lines.append(f"No call transcript for {span(missing_calls)}: upload those calls to cover them.")
    return {
        "years": {str(y): v for y, v in years.items()},
        "call_years": calls,
        "summary": " ".join(lines),
    }


def span(years: Iterable[int]) -> str:
    """2021, 2022, 2023, 2025 -> "2021 to 2023 and 2025"."""
    ys = sorted(set(years))
    runs: list[list[int]] = []
    for y in ys:
        if runs and y == runs[-1][-1] + 1:
            runs[-1].append(y)
        else:
            runs.append([y])
    parts = [f"{r[0]} to {r[-1]}" if len(r) > 2 else ", ".join(map(str, r)) for r in runs]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


# ------------------------------------------------------------------ the scan
def _label(mat: er.Material) -> str:
    if mat.origin == "upload":
        return (
            f"Earnings call {mat.call_date}"
            if "earnings call" in mat.source
            else f"Transcript {mat.call_date}"
        )
    if mat.origin == "alphavantage":
        return f"Earnings call {mat.call_date} (Alpha Vantage)"
    if mat.origin == "ir":
        return f"{er.KIND_LABEL.get(mat.kind, 'Call material')} {mat.call_date} (investor-relations site)"
    return f"{er.KIND_LABEL.get(mat.kind, 'Call material')} {mat.call_date} (SEC)"


def scan(
    materials: list[er.Material],
    book: pm.TickerBook | pm.SearchBook | None,
    *,
    ticker: str,
    company: str = "",
    cik: str = "",
    first_year: int,
    last_year: int,
    notes: Iterable[str] = (),
) -> dict[str, Any]:
    """The competitor scan over ``materials`` (no network but the name book's)."""
    notes = list(notes)
    result: dict[str, Any] = {
        "version": VERSION,
        "ticker": ticker.upper(),
        "company": company,
        "cik": cik,
        "scanned_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "first_year": first_year,
        "last_year": last_year,
        "materials": [
            {
                "date": m.call_date,
                "kind": m.kind,
                "origin": m.origin,
                "source": m.source,
                "url": m.url,
                "ref": m.accession or m.doc_id,
            }
            for m in materials
        ],
        "coverage": coverage(materials, first_year, last_year),
        "competitors": [],
        "notes": notes,
    }
    if book is None:
        notes.append(
            "Company names could not be checked (SEC EDGAR could not be reached), so no competitor is named."
        )
        return result
    if isinstance(book, pm.SearchBook):
        notes.append(
            "SEC's list of listed companies could not be read, so names were checked one by one on EDGAR: "
            "private competitors are left out and some listed ones may be missed."
        )
    text = [m.text for m in materials]
    core = pm.core_words(company)
    own_names = {n for n in (" ".join(core), core[0] if core else "") if len(n) >= 3}
    vocabulary = pm.own_vocabulary("\n\n".join(text), minimum=max(6, 3 * len(materials)))
    resolver = pm.Resolver(
        book,
        own_cik=cik,
        own_tickers={ticker.upper()} if ticker else set(),
        own_names=own_names,
        common=pm.common_words(*text),
        own_terms=vocabulary,
    )
    rows: list[dict[str, Any]] = []
    for i, mat in enumerate(materials):
        for r in mentions_in(mat, resolver, _label(mat)):
            r.update(
                call=f"{mat.call_date}|{i}",
                date=mat.call_date,
                source=mat.source,
                url=mat.url,
                ref=mat.accession or mat.doc_id,
                kind=mat.kind,
                origin=mat.origin,
            )
            rows.append(r)
    newest = max((m.call_date for m in materials if m.call_date), default="")
    result["competitors"] = score(rows, newest, first_year, last_year)
    result["mentions"] = len(rows)
    if not rows and materials:
        has_calls = bool(result["coverage"]["call_years"])
        notes.append(
            "Management names no competitor in the material read."
            + (
                ""
                if has_calls
                else " No call transcript was found, only press releases or prepared remarks, which rarely "
                "name rivals: upload call transcripts."
            )
        )
    return result


def gather(
    ticker: str,
    cik: str,
    company: str,
    client: Any,
    run_id: str = "",
    docs_base: Path | None = None,
    years: int = ch.YEARS,
    today: date | None = None,
    ir: Any = None,
    av: Any = None,
    av_info: dict[str, Any] | None = None,
) -> tuple[list[er.Material], list[str], str]:
    """(materials, notes, the window's first day): uploads, then EDGAR, then the company's investor-relations
    site when ``ir`` (an :class:`erw.ingest.ir_site.IrReader`) is given, and Alpha Vantage transcripts for
    the quarters EDGAR's results filings name when ``av`` (an :class:`erw.ingest.alpha_vantage.AvClient`)
    is given. Never raises."""
    notes: list[str] = []
    since = ch.since_date(years, today)
    mats: list[er.Material] = []
    sub: dict[str, Any] = {}
    if run_id:
        try:
            mats += uploaded(run_id, company, docs_base)
        except Exception as exc:  # noqa: BLE001 - the run's store is optional
            notes.append(f"The run's uploaded documents could not be read ({exc}).")
    if client is None:
        notes.append("SEC EDGAR was not asked (no client): only uploaded transcripts were read.")
    else:
        try:
            if not cik:
                match = client.resolve(ticker)
                cik = match.cik if match else ""
            if not cik:
                notes.append(f"{ticker} was not found on SEC EDGAR, so no filed call material was read.")
            else:
                sub = client.submissions(cik)
                hist = ch.history(client, cik, sub, years=years, company=company, today=today)
                notes += hist.notes
                if hist.listed_from and hist.listed_from > since:
                    notes.append(f"SEC filings were listed back to {hist.listed_from} only.")
                mats += hist.materials
        except Exception as exc:  # noqa: BLE001 - offline or refused: said, never guessed around
            notes.append(
                f"SEC EDGAR could not be read ({exc}), so no filed call material was used. That is not the "
                "same as the company filing none."
            )
    if av is not None:
        mats = merge_ir(mats, _av_materials(av, ticker, mats, company, since, notes, av_info))
    if ir is not None:
        found = _ir_materials(ir, sub, mats, company or ticker, since, notes, client, cik)
        mats = merge_ir(mats, found)
    # an upload and an EDGAR transcript of the same call: the upload stands
    up_days = {m.call_date for m in mats if m.origin == "upload" and m.kind == er.TRANSCRIPT}
    out = [
        m
        for m in mats
        if not (m.origin != "upload" and m.kind == er.TRANSCRIPT and m.call_date in up_days)
        and (m.origin == "upload" or not m.call_date or m.call_date >= since)
    ]
    return sorted(out, key=lambda m: m.call_date, reverse=True), notes, since


_RANK = {er.TRANSCRIPT: 3, er.REMARKS: 2}


def _av_materials(
    av: Any,
    ticker: str,
    mats: list[er.Material],
    company: str,
    since: str,
    notes: list[str],
    info: dict[str, Any] | None = None,
) -> list[er.Material]:
    """Alpha Vantage transcripts for the fiscal quarters the company's own SEC results filings name, each
    dated by its filing. Quarters with no named period are not asked about (Alpha Vantage gives no date)."""
    from erw.ingest import alpha_vantage as avm

    wanted = []
    for m in mats:
        if m.origin == "edgar" and m.call_date >= since:
            q = avm.quarter_of(m.period)
            if q:
                wanted.append((q, m.call_date))
    if not wanted:
        notes.append(
            "Alpha Vantage was not asked: no SEC results filing in the window names its fiscal quarter, "
            "and Alpha Vantage gives no call date to match."
        )
        return []
    try:
        res = avm.history(av, ticker.upper(), wanted, company)
    except Exception as exc:  # noqa: BLE001 - one source failing never stops the scan
        notes.append(f"Alpha Vantage could not be read ({type(exc).__name__}); nothing was taken from it.")
        return []
    notes += res.notes
    if info is not None:  # what the Stage 2 card's "Fetch" button offers
        info.update(
            configured=True,
            pending=sorted({*res.pending, *res.unchecked}, reverse=True),
            read=len(res.materials),
            none=sorted(res.none),
        )
    return res.materials


def release_html(client: Any, cik: str, mats: list[er.Material], limit: int = 4) -> list[str]:
    """The HTML of the company's latest filed exhibits, from the SEC cache the history just filled: their
    links name the company's investor-relations site. Exhibits that cannot be read are left out."""
    out: list[str] = []
    if client is None or not cik:
        return out
    for m in [m for m in mats if m.origin == "edgar" and m.accession][:limit]:
        for part in m.parts[:2]:
            name = part.url.rsplit("/", 1)[-1]
            try:
                out.append(er._get(client, cik, m.accession, name))
            except Exception:  # noqa: BLE001 - a missing exhibit only means one fewer place to look
                continue
    return out


def _ir_materials(
    ir: Any,
    sub: dict[str, Any],
    mats: list[er.Material],
    company: str,
    since: str,
    notes: list[str],
    client: Any = None,
    cik: str = "",
) -> list[er.Material]:
    """Transcripts and prepared remarks from the company's IR site; what was skipped goes in ``notes``."""
    from erw.ingest import ir_site

    try:
        texts = release_html(client, cik, mats) + [m.text for m in mats if m.origin == "edgar"]
        res = ir_site.transcripts(ir, ir_site.ir_candidates(sub, texts), company=company, since=since)
    except Exception as exc:  # noqa: BLE001 - one source failing never stops the scan
        notes.append(f"The investor-relations site could not be read ({exc}); nothing was taken from it.")
        return []
    notes.append(ir_site.summary(res))
    notes += res.notes
    return res.materials


def _one_per_day(extra: list[er.Material]) -> list[er.Material]:
    """IR documents of one day (an investor day's sessions, a call's remarks and its transcript) as one
    material, so that day counts once and nothing read is lost."""
    days: dict[str, list[er.Material]] = {}
    for m in extra:
        days.setdefault(m.call_date, []).append(m)
    out = []
    for group in days.values():
        group.sort(key=lambda x: -_RANK.get(x.kind, 1))
        head = group[0]
        if len(group) > 1:
            head = er.Material(
                kind=head.kind,
                call_date=head.call_date,
                source=f"{head.source} and {len(group) - 1} more document(s) that day",
                parts=[p for g in group for p in g.parts],
                period=head.period,
                url=head.url,
                origin=head.origin,
            )
        out.append(head)
    return sorted(out, key=lambda x: -_RANK.get(x.kind, 1))


def merge_ir(mats: list[er.Material], extra: list[er.Material]) -> list[er.Material]:
    """Add IR-site documents without counting one call twice: on a day that already has material at least
    as complete (an upload, an SEC transcript), the IR copy is dropped; an IR transcript replaces SEC
    prepared remarks or a press release of the same day, since it holds them and the Q&A."""
    out = list(mats)
    for m in _one_per_day(extra):
        same = [
            o for o in out if o.call_date == m.call_date and (o.origin != "upload" or o.kind == er.TRANSCRIPT)
        ]
        if any(_RANK.get(o.kind, 1) >= _RANK.get(m.kind, 1) for o in same):
            continue
        out = [o for o in out if not (o in same and o.origin != "upload")]
        out.append(m)
    return out


def run(
    ticker: str,
    *,
    cik: str = "",
    company: str = "",
    client: Any = None,
    run_id: str = "",
    docs_base: Path | None = None,
    cache_base: Path | None = None,
    years: int = ch.YEARS,
    today: date | None = None,
    ir: Any = None,
    av: Any = None,
    rivals: bool = False,
) -> dict[str, Any]:
    """Gather, scan, cache. Synchronous; :func:`ensure` runs it in the background. With ``rivals``, also
    the other SEC filers whose own 10-K names the company as a competitor (:func:`named_by_rivals`)."""
    today = today or date.today()
    av_info: dict[str, Any] = {"configured": av is not None, "pending": []}
    mats, notes, since = gather(
        ticker, cik, company, client, run_id, docs_base, years, today, ir, av, av_info
    )
    book = pm.book_for(client) if client is not None else None
    if book is None and client is None and mats:
        book = _offline_book()
    result = scan(
        mats,
        book,
        ticker=ticker,
        company=company,
        cik=cik,
        first_year=int(since[:4]) + 1,
        last_year=today.year,
        notes=notes,
    )
    result["since"] = since
    result["uploads"] = upload_signature(run_id, docs_base) if run_id else ""
    result["alpha_vantage"] = av_info
    if rivals and client is not None:
        result["named_by_rivals"] = named_by_rivals(
            client, cik or str(result.get("cik") or ""), company, book
        )
    _save(result, cache_base)
    return result


def named_by_rivals(client: Any, cik: str, company: str, book: Any = None) -> dict[str, Any]:
    """Other SEC filers whose latest 10-K names the company in a sentence about competition
    (:func:`erw.ingest.competitor_mentions.named_as_competitor`), with the sentence and the filing. A
    failed search proposes nobody and says so."""
    from erw.ingest import competitor_mentions as cm

    out: dict[str, Any] = {"status": "failed", "competitors": [], "note": ""}
    if not cik or not company:
        out["note"] = "Other companies' 10-Ks were not searched: the company's SEC name or CIK is not known."
        return out
    try:
        sic = ""
        try:
            sic = str(client.submissions(cik).get("sic") or "")
        except Exception:  # noqa: BLE001 - the SIC code only orders the filings read
            sic = ""
        r = cm.named_as_competitor(company, cik, client=client, sic=sic)
    except Exception as exc:  # noqa: BLE001 - a failed search is not "nobody names it"
        out["note"] = (
            f"EDGAR's full-text search could not be read ({type(exc).__name__}: {exc}), so other companies' "
            "10-Ks were not checked. That is not the same as none naming it."
        )
        return out
    by_cik: dict[str, pm.Company] = {}
    if isinstance(book, pm.TickerBook):
        for comp in book.by_ticker.values():
            by_cik.setdefault(comp.cik, comp)
    own = str(cik).zfill(10)
    rows: list[dict[str, Any]] = []
    for m in r.competitors:
        if str(m.cik).zfill(10) == own or not m.quotes:
            continue
        listed = by_cik.get(str(m.cik).zfill(10))
        rows.append(
            {
                "cik": str(m.cik).zfill(10),
                "ticker": listed.ticker if listed else "",
                "name": listed.name if listed else m.company,
                "filed": m.filed,
                "form": m.form,
                "url": m.url,
                "quotes": list(m.quotes[:3]),
            }
        )
    rows.sort(key=lambda x: str(x["filed"]), reverse=True)
    names = " or ".join(f"“{n}”" for n in r.names)
    gaps = len(r.not_read)
    out.update(
        status="ok",
        competitors=rows,
        searched=r.names,
        hits=r.hits,
        other_role=len(r.other_role),
        not_confirmed=len(r.not_confirmed),
        not_read=gaps,
        note=(
            f"Other companies' 10-Ks (last 15 months, EDGAR full-text search for {names}): "
            f"{len(rows)} name it as a competitor"
            + (f", {len(r.other_role)} as a customer, supplier or partner" if r.other_role else "")
            + (f"; {gaps} filing(s) not read, so the list may be incomplete" if gaps else "")
            + "."
        ),
    )
    return out


def _offline_book() -> pm.TickerBook | None:
    """SEC's list from the cache when there is no client (tests, offline): never a network call."""
    try:
        from erw.config import settings

        path = settings().cache_dir / "sec" / "company_tickers.json"
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    rows = list(data.values()) if isinstance(data, dict) else list(data or [])
    book = pm.TickerBook(r for r in rows if isinstance(r, dict))
    return book if book.by_ticker else None


# ------------------------------------------------------------------ background job
_GUARD = threading.Lock()
_THREADS: dict[str, threading.Thread] = {}
_STATE: dict[str, dict[str, Any]] = {}


def state(ticker: str) -> dict[str, Any]:
    with _GUARD:
        return dict(_STATE.get(ticker.upper()) or {"status": "none", "msg": "", "version": 0})


def _set(ticker: str, status: str, msg: str) -> None:
    with _GUARD:
        old = _STATE.get(ticker) or {}
        version = int(old.get("version") or 0) + (1 if status in ("done", "failed") else 0)
        _STATE[ticker] = {"status": status, "msg": msg, "version": version}


def due(ticker: str, run_id: str, docs_base: Path | None = None, cache_base: Path | None = None) -> bool:
    old = cached(ticker, cache_base)
    if old is None:
        return True
    try:
        age = time.time() - datetime.fromisoformat(old["scanned_at"]).timestamp()
    except (KeyError, ValueError):
        return True
    return age > STALE_S or (bool(run_id) and upload_signature(run_id, docs_base) != old.get("uploads", ""))


_RUNS: dict[str, tuple[str, str, str]] = {}  # run id -> (ticker, cik, company), read once per process


def ir_enabled() -> bool:
    """Read the company's investor-relations site too (``ERW_IR_SITE=0`` turns it off)."""
    return os.environ.get("ERW_IR_SITE", "1").strip().lower() not in ("0", "false", "no", "off")


def run_company(run_id: str, session_factory: Any, fresh: bool = False) -> tuple[str, str, str]:
    """(ticker, cik, company) of a run, from the database (no network)."""
    if fresh or run_id not in _RUNS:
        from erw.services import call_auto

        ctx = call_auto.context(session_factory, run_id)
        _RUNS[run_id] = (ctx.ticker.upper(), ctx.cik, ctx.company)
    return _RUNS[run_id]


def ensure(
    run_id: str | None, session_factory: Any, force: bool = False, av_requests: bool = False
) -> dict[str, Any]:
    """Start the scan for the run's company in the background when it is due; return its state at once.

    Alpha Vantage is only read from its cache, unless ``av_requests`` (the analyst confirmed "Fetch from
    Alpha Vantage" on the page): then the scan runs now and may spend the free daily requests, and the
    latest-call reader is rechecked afterwards so it picks up the new transcript."""
    if not run_id or not enabled():
        return {"status": "none", "msg": "", "version": 0}
    ticker, _cik, _company = run_company(run_id, session_factory)
    with _GUARD:
        thread = _THREADS.get(ticker)
        if ticker and thread is not None and thread.is_alive():
            return dict(_STATE.get(ticker) or {})
    ticker, cik, company = run_company(run_id, session_factory, fresh=True)  # the brief may have changed
    if not ticker:
        return {"status": "none", "msg": "", "version": 0}
    if not (force or av_requests) and not due(ticker, run_id):
        return state(ticker)
    _set(
        ticker,
        "working",
        "Fetching earnings-call transcripts from Alpha Vantage…"
        if av_requests
        else "Reading five years of earnings-call material for competitors named…",
    )

    def work() -> None:
        from erw.ingest.sec import default_client

        try:
            ir = None
            if ir_enabled():
                from erw.ingest import ir_site

                ir = ir_site.default_reader()
            from erw.ingest import alpha_vantage

            av = alpha_vantage.default_client(requests=av_requests)
            res = run(
                ticker,
                cik=cik,
                company=company,
                client=default_client(),
                run_id=run_id,
                ir=ir,
                av=av,
                rivals=True,
            )
            n = len(res["competitors"])
            msg = f"Competitor scan: {n} named across {len(res['materials'])} call documents."
            if av_requests:
                got = int((res.get("alpha_vantage") or {}).get("read") or 0)
                left = len((res.get("alpha_vantage") or {}).get("pending") or [])
                msg = f"Alpha Vantage: {got} transcript(s) on hand, {left} quarter(s) still to fetch. " + msg
                try:  # the latest-call reader reads the new transcript from the cache
                    from erw.services import call_auto

                    call_auto.ensure(run_id, session_factory, force=True)
                except Exception:  # noqa: BLE001 - the scan's result stands
                    pass
            _set(ticker, "done", msg)
        except Exception as exc:  # noqa: BLE001 - shown on the page; the page keeps working
            _set(ticker, "failed", f"Competitor scan failed: {exc}")

    thread = threading.Thread(target=work, name=f"competitor-scan-{ticker}", daemon=True)
    with _GUARD:
        _THREADS[ticker] = thread
    thread.start()
    return state(ticker)


def view_for_run(run_id: str | None, session_factory: Any) -> dict[str, Any] | None:
    if not run_id:
        return None
    ticker = run_company(run_id, session_factory)[0]
    return view(ticker) if ticker else None


# ------------------------------------------------------------------ feeding Stage 2
def source_ref(q: dict[str, Any]) -> SourceRef:
    """A quote from the scan as a Stage 2 source: the call date, the speaker and the passage."""
    who = q.get("speaker") or ""
    if q.get("role"):
        who = f"{who}, {q['role']}" if who else q["role"]
    if q.get("who") == "analyst":
        who = f"Analyst question{' (' + who + ')' if who else ''}"
    where = " · ".join(x for x in (who, q.get("section") or "", "named as a competitor") if x)
    upload = not q.get("url")
    if q.get("kind") == er.TRANSCRIPT or upload:
        kind = "earnings_call"
    elif q.get("origin") == "ir":
        kind = "url"  # prepared remarks posted on the company's own site, not a filing
    else:
        kind = "8-K"
    return SourceRef(
        source_type=kind,
        title=str(q.get("source") or ""),
        url=str(q.get("url") or ""),
        ref=str(q.get("ref") or ""),
        locator=where,
        quote=str(q.get("quote") or "")[:500],
        published=str(q.get("date") or ""),
        claim_type=ClaimType.REPORTED_FACT,
    )


def call_label(q: dict[str, Any]) -> str:
    """The "named by" label: one per call, so the same call read from an upload counts once."""
    base = f"Earnings call {q.get('date', '')}".strip()
    return f"Analyst question, {base[:1].lower()}{base[1:]}" if q.get("who") == "analyst" else base


def reason_tail(entry: dict[str, Any]) -> str:
    """One sentence for the peer's reason: how often and when it was named on calls."""
    n, mgmt = int(entry.get("calls") or 0), int(entry.get("management_calls") or 0)
    first, last = str(entry.get("first_seen") or "")[:4], str(entry.get("last_seen") or "")
    years = first if first == last[:4] else f"{first} to {last[:4]}"
    who = f"management on {mgmt}" if mgmt else "only in analysts' questions"
    text = f"Named on {n} call document{'s' if n != 1 else ''} ({who}), {years}, most recently {last}."
    if entry.get("trend") == "new":
        text += " A new name: not on the calls before " + first + "."
    elif entry.get("trend") == "dropped":
        text += " Not named on the calls of the last two years."
    return text


def stage2_notes(result: dict[str, Any] | None, st: dict[str, Any] | None = None) -> list[str]:
    if result is None:
        if st and st.get("status") == "working":
            return [
                "The five-year earnings-call scan is still running: press Suggest from sources again "
                "when it ends."
            ]
        return ["No five-year earnings-call scan for this company yet (it runs when the run is opened)."]
    cov = (result.get("coverage") or {}).get("summary") or ""
    n = len(result.get("competitors") or [])
    years = f"{result.get('first_year')} to {result.get('last_year')}"
    head = f"Earnings-call scan {years}: {n} competitor(s) named. {cov}"
    rivals = (result.get("named_by_rivals") or {}).get("note") or ""
    return [head.strip(), *(result.get("notes") or []), *([rivals] if rivals else [])]


def view(ticker: str, base: Path | None = None) -> dict[str, Any] | None:
    """What the page shows: the cached scan and the job's state. No network."""
    res = cached(ticker, base)
    st = state(ticker)
    if res is None and st.get("status") == "none":
        return None
    return {"result": res, "state": st}


__all__ = [
    "VERSION",
    "cached",
    "call_label",
    "coverage",
    "cue_mentions",
    "ensure",
    "gather",
    "mentions_in",
    "reason_tail",
    "run",
    "scan",
    "score",
    "sentences",
    "source_ref",
    "span",
    "stage2_notes",
    "state",
    "trend",
    "uploaded",
    "view",
    "view_for_run",
]
