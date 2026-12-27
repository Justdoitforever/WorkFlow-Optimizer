"""Valuation methods financial advisers used, read from fairness opinions in SEC merger filings.

When a US public company agrees to be sold, its proxy statement (DEFM14A), tender-offer response (SC 14D9)
or registration statement (S-4) summarises each financial adviser's analyses: discounted cash flow, selected
public companies (with the multiples, e.g. "CY2025E revenue", and the range the adviser picked), precedent
transactions, premiums paid. That is a free, citable record of how practitioners value companies in an
industry.

``research`` searches EDGAR full-text search (``efts.sec.gov``, the same service as sec.gov's search box)
for filings of the Stage 2 peers and of companies with the same SIC code, reads the analyses out of each
document and returns them with the filing's URL. Nothing is guessed: a search or document that cannot be
read is reported with the error and contributes nothing; a SPAC merger (a private target valued on
projections) and a filing with no adviser analyses are skipped with the reason. Advisers value a company
for a sale, so precedent transactions and premiums include a control premium: they are reference points,
not price-target methods.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import urllib.parse
from datetime import date, timedelta
from typing import Any

from erw.engine import method_options as mo
from erw.ingest.sec import SecClient, SecError, pad_cik

FTS_URL = "https://efts.sec.gov/LATEST/search-index"
QUERY = '"discounted cash flow analysis"'
FORMS = ("DEFM14A", "SC 14D9", "S-4")
YEARS = 5
MAX_FILINGS = 6  # documents read per run (each is a few MB)
MAX_PEERS = 8
MAX_SICS = 4  # industry codes searched in one run (an industry module can list several)
SEARCH_MAX_AGE_S = 7 * 24 * 3600
SOURCE = "SEC EDGAR full-text search (efts.sec.gov), fairness opinions in merger filings"
HEADING = re.compile(r"^[A-Z][^.:;]{3,95}?\banalys[ie]s(?: of [^.]{1,40})?$", re.I)
SPAC = re.compile(r"special purpose acquisition compan|blank[- ]check compan", re.I)


# ------------------------------------------------------------------ search
def _url(params: dict[str, str]) -> str:
    return f"{FTS_URL}?{urllib.parse.urlencode(params, quote_via=urllib.parse.quote)}"


def search_params(today: date, *, sic: str = "", cik: str = "") -> dict[str, str]:
    start = today - timedelta(days=365 * YEARS)
    if sic.isdigit():
        # EDGAR's search caches an answer without regard to ``sics``: the same dates with another SIC code
        # return the first code's filings. A start date that differs by code (up to 3 months earlier) gives
        # each code its own cached answer; ``_search`` still checks every hit's SIC.
        start -= timedelta(days=int(sic) % 89)
    p = {
        "q": QUERY,
        "forms": ",".join(FORMS),
        "dateRange": "custom",
        "startdt": start.isoformat(),
        "enddt": today.isoformat(),
    }
    if sic:
        p["sics"] = sic
    if cik:
        p["entityName"] = pad_cik(cik)
    return p


def hits(data: Any) -> list[dict[str, Any]]:
    """The main documents in a search answer (exhibits and amendments left out), newest first."""
    out = []
    for h in ((data or {}).get("hits") or {}).get("hits") or []:
        s = h.get("_source") or {}
        form, ftype = str(s.get("form") or ""), str(s.get("file_type") or "")
        if form not in FORMS or ftype.upper() != form.upper():
            continue
        adsh, _, file = str(h.get("_id") or "").partition(":")
        ciks = s.get("ciks") or []
        if not (adsh and file and ciks):
            continue
        cik = str(ciks[0])
        name = re.sub(
            r"(?:\s*\((?:CIK \d+|[A-Z0-9.\-, ]{1,20})\))+\s*$", "", str((s.get("display_names") or [""])[0])
        )
        name = re.sub(r"\s{2,}", " ", name).strip()
        out.append(
            {
                "company": name,
                "cik": cik,
                "ciks": [str(c) for c in ciks],
                "form": form,
                "date": str(s.get("file_date") or ""),
                "adsh": adsh,
                "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{adsh.replace('-', '')}/{file}",
                "sics": list(s.get("sics") or []),
            }
        )
    return sorted(out, key=lambda r: r["date"], reverse=True)


def _search(client: SecClient, params: dict[str, str]) -> list[dict[str, Any]]:
    """The search's main documents that belong to what was asked for. EDGAR can answer with another
    search's cached filings (see ``search_params``), so a hit is kept only when its own SIC codes include
    the code asked for (or its CIKs the company asked for); when hits came back and none belongs, that is an
    error, not "no filings"."""
    url = _url(params)
    key = "fts_" + hashlib.sha1(url.encode()).hexdigest()[:16]
    path = client.cache_dir / "sec" / f"{key}.json"
    found = hits(client.get_json(url, key, SEARCH_MAX_AGE_S))
    sic, cik = params.get("sics", ""), params.get("entityName", "").lstrip("0")
    if sic:
        keep = [h for h in found if sic in h["sics"]]
    elif cik:
        keep = [h for h in found if cik in {c.lstrip("0") for c in h["ciks"]}]
    else:
        keep = found
    if found and not keep:
        path.unlink(missing_ok=True)  # do not keep the wrong answer for a week
        other = sorted({c for h in found for c in h["sics"]})[:3]
        raise SecError(
            f"EDGAR's search answered with filings of another industry or company (SIC {', '.join(other)}) "
            f"instead of {'SIC ' + sic if sic else 'CIK ' + cik}; nothing was used. Try again later."
        )
    return keep


# ------------------------------------------------------------------ reading one document
def text_of(raw: bytes | str) -> str:
    """Plain text of an EDGAR HTML document, one block per line."""
    t = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", t)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h\d>|</li>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    t = re.sub(r"[ \t\xa0\u200b]+", " ", t)
    return "\n".join(line.strip() for line in t.split("\n") if line.strip())


def _kind(heading: str) -> str:
    for a in mo.library()["fairness_analyses"]:
        if re.search(a["pattern"], heading, re.I):
            return str(a["method"])
    return ""


def _sentences(body: str) -> list[str]:
    return [
        s.strip() for s in re.split(r"(?<=[.;])\s+(?=[A-Z(•])", re.sub(r"\s*\n\s*", " ", body)) if s.strip()
    ]


def _clip(s: str, n: int = 320) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


ADVISOR = re.compile(
    r"^\W*([A-Z][A-Za-z0-9&.,' \-]{1,60}?)\s+(?:also\s+)?(?:performed|reviewed|compared|calculated|conducted|"
    r"analyzed|analysed|undertook|derived|utilized|used|considered|observed)\b"
)
PERIOD = (
    r"(NTM|LTM|next[- ]twelve[- ]months'?|last[- ]twelve[- ]months'?|next 12[- ]months?(?: period)?|"
    r"(?:CY|FY|calendar year|fiscal year)\s?'?\d{2,4}E?)"
)
VALUE = r"(?:aggregate value|enterprise value|equity value|firm value|\bAV\b|\bTEV\b|\bEV\b)"
RANGE = re.compile(
    r"(?:representative|reference|selected)\s+(?:[A-Za-z0-9/ ]{0,40}?\s)?(?:multiples?\s+)?ranges?\s+"
    r"(?:of\s+)?"
    r"(?:approximately\s+)?"
    r"(\d+(?:\.\d+)?)x\s*(?:to|-|–|—)\s*(\d+(?:\.\d+)?)x",
    re.I,
)


_PCT_RANGE = r"(?:approximately\s+)?(\d+(?:\.\d+)?)%\s*(?:to|-|–|—)\s*(\d+(?:\.\d+)?)%"
PREMIUMS = (
    # "selected a range of premia to unaffected stock price of 20% to 60%",
    # "applied a premium range of 20% to 40%"
    re.compile(
        r"(?:range of (?:implied )?premi(?:a|ums?)|premi(?:a|ums?) (?:reference )?range"
        r"|reference range of (?:implied )?premi(?:a|ums?))[^.;]{0,160}?" + _PCT_RANGE,
        re.I,
    ),
    # "used an illustrative reference range of approximately 15% to 40% applied to the ... closing price"
    re.compile(
        r"reference range of " + _PCT_RANGE + r"\s+(?:and\s+)?applied to [^.;]{0,120}?"
        r"(?:closing|share|stock) price",
        re.I,
    ),
)
PARSER_VERSION = 2  # in the per-filing cache name: a filing read by an older parser is read again


def _premium_range(body: str) -> tuple[list[float], str] | None:
    """The premium range the adviser chose over the unaffected share price, and its sentence. Only a
    stated range counts: observed medians or quartiles of past deals are not the adviser's range."""
    flat = re.sub(r"\s*\n\s*", " ", body)
    for rx in PREMIUMS:
        m = rx.search(flat)
        if m:
            start = max(flat.rfind(". ", 0, m.start()) + 2, 0)
            end = flat.find(". ", m.end())
            sentence = flat[start : end + 1 if end > 0 else m.end()]
            return [float(m.group(1)) / 100, float(m.group(2)) / 100], _clip(sentence)
    return None


def _metric(text: str) -> dict[str, str] | None:
    for d in mo.library()["deal_metrics"]:
        if re.search(d["pattern"], text, re.I):
            return {"method": str(d["method"]), "label": str(d["label"])}
    return None


def _multiples(body: str) -> list[dict[str, Any]]:
    """Multiples a comparables analysis uses, with the period and the range the adviser picked."""
    flat = re.sub(r"\s*\n\s*", " ", body)
    found: dict[str, dict[str, Any]] = {}
    mentions = [
        (m.start(), m.group(1), m.group(2))
        for m in re.finditer(
            rf"{PERIOD}\s+(?:estimated\s+|consensus\s+)?([A-Za-z/ ]{{2,40}}?)\s+multiples?\b", flat, re.I
        )
    ]
    mentions += [  # "the ratio of aggregate value ... to estimated revenue for calendar year 2026"
        (m.start(), "", m.group(1))
        for m in re.finditer(rf"{VALUE}[^.;]{{0,140}}?\b(?:divided by|to)\s+([^.;()]{{3,90}})", flat, re.I)
    ]
    mentions += [  # "AV/CY2026E Revenue", "EV / NTM EBITDA"
        (m.start(), m.group(1), m.group(2))
        for m in re.finditer(
            rf"{VALUE}\s?/\s?{PERIOD}?\s?([A-Za-z]{{3,20}}(?: [A-Za-z]{{3,12}})?)", flat, re.I
        )
    ]
    for pos, period, what in sorted(mentions):
        met = _metric(what)
        if not met:
            continue
        pm = re.search(PERIOD, what, re.I)
        per = period or (pm.group(1) if pm else "")
        cur = found.get(met["label"])
        if cur is None:
            found[met["label"]] = {**met, "period": per.strip(), "range": None, "pos": pos}
        elif not cur["period"] and per:
            cur["period"] = per.strip()
    for r in RANGE.finditer(flat):
        back = flat[max(0, r.start() - 500) : r.end()]
        cands = [
            (m.end(), m.group(0))
            for d in mo.library()["deal_metrics"]
            for m in re.finditer(d["pattern"], back, re.I)
        ]
        met = _metric(max(cands)[1]) if cands else None
        if not met:
            continue
        rng = [float(r.group(1)), float(r.group(2))]
        cur = found.get(met["label"])
        if cur is None:
            per = re.findall(PERIOD, back, re.I)
            found[met["label"]] = {**met, "period": per[-1] if per else "", "range": rng, "pos": r.start()}
        elif cur["range"] is None:
            cur["range"] = rng
    return [
        {k: v for k, v in x.items() if k != "pos"} for x in sorted(found.values(), key=lambda x: x["pos"])
    ]


def _dcf_details(body: str) -> dict[str, Any]:
    flat = re.sub(r"\s*\n\s*", " ", body)
    out: dict[str, Any] = {}
    if m := re.search(
        r"discount rates?\s+(?:ranging\s+)?(?:from\s+)?(?:of\s+)?(\d+(?:\.\d+)?)%\s*(?:to|-|–)\s*"
        r"(\d+(?:\.\d+)?)%",
        flat,
        re.I,
    ):
        out["discount_rate"] = [float(m.group(1)) / 100, float(m.group(2)) / 100]
    if m := re.search(
        r"perpetuity growth rates?\s+(?:range\s+)?(?:of\s+)?(\d+(?:\.\d+)?)%\s*(?:to|-|–)\s*(\d+(?:\.\d+)?)%",
        flat,
        re.I,
    ):
        out["terminal_growth"] = [float(m.group(1)) / 100, float(m.group(2)) / 100]
    if m := re.search(r"terminal[^.]{0,120}?(\d+(?:\.\d+)?)x\s*(?:to|-|–)\s*(\d+(?:\.\d+)?)x", flat, re.I):
        out["terminal_multiple"] = [float(m.group(1)), float(m.group(2))]
    if re.search(
        r"less stock[- ]based compensation|stock[- ]based compensation (?:was|is|as) (?:treated as )?a cash",
        flat,
        re.I,
    ):
        out["sbc"] = "stock-based compensation treated as a cash cost"
    return out


def _advisor(sentence: str) -> str:
    """The adviser who ran the analysis: "Qatalyst Partners performed ...", "Using the Forecasts, Tidal
    Partners performed ..." (the leading clause dropped); "" when the sentence does not start with a name."""
    adv = ADVISOR.match(sentence)
    if not adv:
        return ""
    name = adv.group(1).rsplit(",", 1)[-1].strip(" ,")
    if any(w[0].islower() and w not in ("and", "of", "de", "van", "von") for w in name.split()):
        return ""  # a clause ("Kroll noted that while it"), not a name
    return "" if re.match(r"(?i)(the|in|for|based|this|each|as|using|we|it)\b", name) else name


def analyses(text: str) -> list[dict[str, Any]]:
    """Each adviser analysis in a filing: heading, method, adviser, multiples and range, DCF inputs, the
    first sentence and (for comparables) why the peers were chosen."""
    lines = text.split("\n")
    heads = [i for i, line in enumerate(lines) if HEADING.match(line) and _kind(line)]
    out = []
    for n, i in enumerate(heads):
        end = heads[n + 1] if n + 1 < len(heads) else min(len(lines), i + 80)
        body = "\n".join(lines[i + 1 : end])[:20000]
        sents = _sentences(body)
        if not sents:
            continue
        kind = _kind(lines[i])
        advisor = _advisor(sents[0])
        a: dict[str, Any] = {
            "heading": lines[i].strip(),
            "method": kind if kind != "trading_comps" else "",
            "kind": kind,
            "advisor": advisor,
            "quote": _clip(sents[0]),
        }
        if kind in ("trading_comps", "precedent_transactions"):
            a["multiples"] = _multiples(body)
            why = next(
                (
                    s
                    for s in sents
                    if re.search(r"select|chosen", s, re.I)
                    and re.search(r"based (?:up)?on|because|characteristic", s, re.I)
                ),
                "",
            )
            a["why_selected"] = _clip(why) if why else ""
        if kind == "dcf":
            a["details"] = _dcf_details(body)
        if kind == "premiums_paid":
            got = _premium_range(body)
            if got:
                a["details"], a["quote"] = {"premium": got[0]}, got[1]
        if kind == "trading_comps" and not a.get("multiples"):
            continue  # a comparables analysis whose multiples cannot be read adds nothing
        out.append(a)
    if not any((x.get("details") or {}).get("premium") for x in out):
        # a premium range stated outside a section with "premium" in its heading (e.g. under "Other
        # information"): the same strict patterns over the whole document
        got = _premium_range(text)
        if got:
            who = re.search(
                r"([A-Z][A-Za-z&.'\-]+(?: [A-Z][A-Za-z&.'\-]+){0,3}) (?:applied|selected|used)\b", got[1]
            )
            out.append(
                {
                    "heading": "Premiums paid",
                    "method": "premiums_paid",
                    "kind": "premiums_paid",
                    "advisor": who.group(1) if who else "",
                    "quote": got[1],
                    "details": {"premium": got[0]},
                }
            )
    # one entry per (adviser, heading): proxies repeat a heading in the table of contents
    seen: set[tuple[str, str]] = set()
    named = {a["heading"].lower() for a in out if a["advisor"]}
    uniq = []
    for a in out:
        k = (a["advisor"], a["heading"].lower())
        if not a["advisor"] and k[1] in named:
            continue
        if k not in seen:
            seen.add(k)
            uniq.append(a)
    return uniq


def read_filing(client: SecClient, hit: dict[str, Any]) -> dict[str, Any]:
    """The filing with its analyses, or ``skipped`` with the reason. Cached by accession (filings do not
    change)."""
    path = (
        client.cache_dir
        / "sec"
        / f"fairness{PARSER_VERSION}_{hit['adsh']}_{hashlib.sha1(hit['url'].encode()).hexdigest()[:8]}.json"
    )
    if path.is_file():
        cached: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return {**hit, **cached}
    text = text_of(client.fetch_raw(hit["url"]))
    if SPAC.search(text[:400000]):
        res: dict[str, Any] = {"skipped": "a SPAC merger: a private target valued on its projections"}
    else:
        found = analyses(text)
        # headings alone (no adviser named, no multiple or rate read) say nothing about how it was valued
        readable = [x for x in found if x.get("advisor") or x.get("multiples") or x.get("details")]
        res = (
            {"analyses": found}
            if readable
            else {"skipped": "no financial adviser analyses found in the document"}
        )
    del text
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(res), encoding="utf-8")
    return {**hit, **res}


# ------------------------------------------------------------------ the research
def research(
    client: SecClient,
    *,
    sic: str,
    peers: list[dict[str, str]] | None = None,
    today: date | None = None,
    limit: int = MAX_FILINGS,
) -> dict[str, Any]:
    """Fairness-opinion analyses for the Stage 2 peers and same-SIC companies (peers first, newest first).

    Returns {source, as_of, sic, searches, filings, skipped, summary} or {error, source} when EDGAR's search
    cannot be read (nothing is proposed then)."""
    today = today or date.today()
    searches: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    errors: list[str] = []
    peer_ciks = {str(p.get("cik") or "").lstrip("0") for p in peers or [] if p.get("cik")}
    for p in (peers or [])[:MAX_PEERS]:
        if not p.get("cik"):
            continue
        params = search_params(today, cik=str(p["cik"]))
        try:
            found = _search(client, params)
        except (SecError, OSError, ValueError) as exc:
            errors.append(f"{p.get('ticker') or p['cik']}: {exc}")
            continue
        searches.append(
            {"what": f"peer {p.get('ticker') or p['cik']}", "url": _url(params), "hits": len(found)}
        )
        candidates += [{**h, "peer": h["cik"].lstrip("0") in peer_ciks} for h in found]
    for code in [c for c in re.split(r"[,;\s]+", sic or "") if re.fullmatch(r"\d{4}", c)][:MAX_SICS]:
        params = search_params(today, sic=code)
        try:
            found = _search(client, params)
            searches.append({"what": f"SIC {code}", "url": _url(params), "hits": len(found)})
            candidates += [{**h, "peer": h["cik"].lstrip("0") in peer_ciks} for h in found]
        except (SecError, OSError, ValueError) as exc:
            errors.append(f"SIC {code}: {exc}")
    if not searches:
        return {"source": SOURCE, "error": "; ".join(errors) or "no SIC code and no peer CIK to search on"}
    seen: set[str] = set()
    ordered = []
    peer_first = sorted([h for h in candidates if h["peer"]], key=lambda h: h["date"], reverse=True) + sorted(
        [h for h in candidates if not h["peer"]], key=lambda h: h["date"], reverse=True
    )
    for h in peer_first:
        if h["cik"] in seen:
            continue
        seen.add(h["cik"])
        ordered.append(h)
    filings: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for h in ordered:
        if len(filings) >= limit or len(filings) + len(skipped) >= 2 * limit:
            break
        try:
            r = read_filing(client, h)
        except (SecError, OSError, ValueError) as exc:
            skipped.append({"company": h["company"], "url": h["url"], "why": f"could not be read: {exc}"})
            continue
        if r.get("skipped"):
            skipped.append({"company": h["company"], "url": h["url"], "why": r["skipped"]})
        else:
            filings.append(r)
    return {
        "source": SOURCE,
        "as_of": today.isoformat(),
        "sic": sic,
        "searches": searches,
        "search_errors": errors,
        "filings": filings,
        "skipped": skipped,
        "summary": summary(filings),
        "note": "Advisers value a company for a sale: precedent transactions and premiums include a control "
        "premium. Trading comparables and DCF are the standalone analyses closest to a price target.",
    }


def summary(filings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per method: how many filings used it and which companies, most used first."""
    by: dict[str, set[str]] = {}
    for f in filings:
        for a in f.get("analyses") or []:
            keys = [m["method"] for m in a.get("multiples") or []] if a.get("kind") == "trading_comps" else []
            keys += [a["method"]] if a.get("method") else []
            for k in keys:
                by.setdefault(k, set()).add(f["company"])
    return sorted(
        ({"method": k, "label": mo.label(k), "n": len(v), "companies": sorted(v)} for k, v in by.items()),
        key=lambda r: -int(r["n"]),
    )


def summary_text(res: dict[str, Any]) -> str:
    rows = res.get("summary") or []
    if not rows:
        return ""
    n = len(res.get("filings") or [])
    return f"In {n} fairness opinion{'s' if n != 1 else ''}: " + "; ".join(
        f"{r['label']} ({r['n']})" for r in rows[:6]
    )


def reference_ranges(filings: list[dict[str, Any]]) -> dict[str, Any]:
    """The middle of the ranges the advisers chose, per analysis and multiple, across the filings read:
    {"comps" | "precedents": {multiple key: {low, high, n, companies}}, "dcf": {"wacc" | "growth": {...}},
    "premiums": {"premium": {...}}}.

    Multiple keys are ``ev_revenue`` / ``ev_ebitda`` / ``ev_fcf`` / ``pe`` + ``_ltm`` (trailing) or ``_ntm``
    (any forward period: next twelve months or a calendar-year estimate). A reference to start from, not a
    substitute for choosing transactions that resemble the one at hand."""
    from statistics import median

    names = {"ev_sales": "ev_revenue", "ev_ebitda": "ev_ebitda", "ev_fcf": "ev_fcf", "pe": "pe"}
    got: dict[str, dict[str, list[tuple[float, float, str]]]] = {
        "comps": {},
        "precedents": {},
        "dcf": {},
        "premiums": {},
    }
    for f in filings:
        for a in f.get("analyses") or []:
            group = {"trading_comps": "comps", "precedent_transactions": "precedents"}.get(str(a.get("kind")))
            if group:
                for m in a.get("multiples") or []:
                    rng, name = m.get("range"), names.get(str(m.get("method")))
                    if not (rng and name):
                        continue
                    trailing = re.search(r"LTM|last", str(m.get("period") or ""), re.I)
                    key = f"{name}_{'ltm' if trailing else 'ntm'}"
                    got[group].setdefault(key, []).append((rng[0], rng[1], f["company"]))
            if a.get("kind") == "dcf":
                d = a.get("details") or {}
                for src, key in (("discount_rate", "wacc"), ("terminal_growth", "growth")):
                    if d.get(src):
                        got["dcf"].setdefault(key, []).append((d[src][0], d[src][1], f["company"]))
            prem = (a.get("details") or {}).get("premium")
            if a.get("kind") == "premiums_paid" and prem:
                got["premiums"].setdefault("premium", []).append((prem[0], prem[1], f["company"]))
    return {
        group: {
            key: {
                "low": median(r[0] for r in rows),
                "high": median(r[1] for r in rows),
                "n": len(rows),
                "companies": sorted({r[2] for r in rows}),
            }
            for key, rows in keys.items()
        }
        for group, keys in got.items()
    }
