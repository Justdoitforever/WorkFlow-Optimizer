"""ESG and governance facts read from a company's SEC filings, each with the passage it came from.

Readers (pure functions over text, no I/O; :mod:`erw.agents.stage2_esg` fetches the documents):

* :func:`proxy` - the proxy statement (DEF 14A): board size and independence, whether the chair and CEO
  roles are split, board tenure where stated, the standing committees, the CEO's pay mix and the
  measures pay is tied to, the CEO pay ratio, the 5% holders, insiders' ownership, the voting structure,
  related person transactions;
* :func:`vote_8k` - the 8-K Item 5.07 that reports the annual meeting's votes: the say-on-pay result;
* :func:`tenk` - the 10-K: headcount and turnover (human capital), the auditor and its tenure (the
  auditor's report), cybersecurity governance (Item 1C), legal proceedings (Item 3) and the passages on
  each ESG topic of the industry library (``esg_topics``);
* :func:`pay_vs_performance` - the pay-versus-performance table the proxy tags in XBRL (ECD taxonomy, read
  from SEC companyfacts): the CEO's total pay and compensation actually paid against total shareholder
  return.

Only what a document states is read. A fact not found is listed in ``not_found`` as missing from that
document's text ("board tenure (proxy statement filed 2026-02-27)"), never as something the company
lacks. Nothing here names a company or an industry: topics come from the industry library.

:func:`assess` turns the facts into the governance strengths and concerns the report discusses. Those
are the drafting rules' judgment (labelled so in the report), with the threshold each one uses.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.services.report_draft import text as tx
from erw.services.report_draft.writer import third_person

E, S, G = "E", "S", "G"
PILLARS = {E: "Environmental", S: "Social", G: "Governance"}

_WORDS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split()
)
_WORDS += "sixteen seventeen eighteen nineteen twenty".split()
NUM = r"(\d{1,2}|" + "|".join(_WORDS[1:]) + r")"
WORDNUM = {w: i for i, w in enumerate(_WORDS)}


@dataclass
class Finding:
    pillar: str  # E | S | G
    topic: str  # an esg_topics key of the industry library, or a governance key (board_independence ...)
    name: str  # short label ("Board independence")
    text: str  # one sentence of report prose
    quote: str  # the document's own words, for the citation link
    value: float | None = None  # the number the text states, when there is one (share, ratio, %)
    extra: dict[str, Any] = field(default_factory=dict)  # structured detail (vote counts, years ...)


@dataclass
class Read:
    findings: list[Finding] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)


def _n(text: str) -> int | None:
    t = text.lower()
    return int(t) if t.isdigit() else WORDNUM.get(t)


def _lines(text: str) -> list[str]:
    return [ln.strip(" \t•●▪") for ln in text.split("\n") if ln.strip(" \t•●▪")]


def _first_sentence(text: str) -> str:
    s = tx.sentences(text)
    return s[0] if s else text.strip()


def _region(text: str, heading: str, size: int = 8000, need: str = "", end: str = "") -> str:
    """Text after a line that is ``heading`` (a regex) on its own, up to ``size`` characters or the
    next line matching ``end``. A table of contents lists the heading too, so the longest such span that
    contains ``need`` (a regex) wins; "" when none does."""
    best = ""
    for m in re.finditer(rf"(?im)^[ 	]*{heading}[ 	]*$", text):
        span = text[m.end() : m.end() + size]
        if end:
            nxt = re.search(rf"(?im)^[ 	]*{end}", span)
            if nxt:
                span = span[: nxt.start()]
        if need and not re.search(need, span[:1500], re.I):
            continue
        if len(span.strip()) >= len(best.strip()):  # a tie: the later one (the ToC comes first)
            best = span
    return best


# ------------------------------------------------------------------ proxy statement
def proxy(text: str, names: list[str], label: str) -> Read:
    """Governance facts from a proxy statement's text. ``names``: ways the filing names the company (for
    telling its own chair and CEO from a director's other companies); ``label``: "proxy statement (DEF
    14A filed 2026-02-27)", used in ``not_found``."""
    out = Read()
    _board(text, out, label)
    _leadership(text, names, out, label)
    _tenure(text, out)
    _committees(text, out, label)
    _pay(text, out, label)
    _ownership(text, out, label)
    _related(text, out, label)
    return out


def _board(text: str, out: Read, label: str) -> None:
    pats = (
        # "10 of 11 director nominees are independent"
        (
            rf"\b{NUM} of (?:(?:our|the) )?{NUM} (?:director )?(?:nominees|directors|board members)"
            rf"[^.\n]{{0,40}}?\bindependent",
            lambda m: (_n(m.group(1)), _n(m.group(2))),
        ),
        # "nominated the 11 individuals listed below. All are independent other than our CEO."
        (
            rf"\b(?:nominated|nominees?|consists? of|comprised of)\D{{0,20}}?\b{NUM} (?:individuals|"
            rf"directors|nominees|members)\b[^\n]{{0,120}}?\bAll (?:are|of them are|of whom are) "
            rf"independent (?:other than|except(?: for)?) (?:our|the) (?:CEO|Chief Executive Officer)",
            lambda m: ((_n(m.group(1)) or 0) - 1, _n(m.group(1))),
        ),
        # "Our Board currently consists of 10 members. Our nominees include 9 independent directors"
        (
            rf"\bconsists of {NUM} (?:members|directors)\b[^\n]{{0,80}}?\binclude {NUM} independent "
            rf"directors",
            lambda m: (_n(m.group(2)), _n(m.group(1))),
        ),
    )
    for pat, get in pats:
        m = re.search(pat, text, re.I)
        if not m:
            continue
        a, b = get(m)
        if a is None or not b or a > b:
            continue
        out.findings.append(
            Finding(
                G,
                "board_independence",
                "Board independence",
                f"{a} of the {b} director nominees are independent.",
                m.group(0),
                a / b,
                {"independent": a, "board": b},
            )
        )
        return
    out.not_found.append(f"board independence count ({label})")


_COMBINED = re.compile(
    r"\b(?:Chair(?:man|person)?(?: of the Board)?|Board Chair) and (?:Chief Executive Officer|CEO)\b|"
    r"\b(?:CEO|Chief Executive Officer) and (?:Chair(?:man|person)?(?: of the Board)?)\b"
)


def _leadership(text: str, names: list[str], out: Read, label: str) -> None:
    lead = len(re.findall(r"\b(?:lead independent director|independent lead director)\b", text, re.I))
    has_lead = lead >= 2
    quote = ""
    kind = ""
    m = re.search(r"[^.\n]{0,160}\brather than a chair(?:person|man)?\b[^.\n]{0,40}", text, re.I)
    if m:
        kind, quote = "no_chair", m.group(0)
    if not kind:
        m = re.search(
            r"[^.\n]{0,120}\b(?:positions|roles|offices) of (?:the "
            r")?Chair(?:man|person)?(?: of the Board)? and "
            r"(?:the )?(?:Chief Executive Officer|CEO) (?:are|have been) (?:filled|held|separated|separate)"
            r"[^.\n]{0,60}",
            text,
            re.I,
        )
        nonexec = re.findall(r"\b(?:our |the )?non-executive Chair(?:man|person)?\b", text, re.I)
        indep = re.findall(r"\b(?:our|the) independent Chair(?:man|person)?(?: of the Board)?\b", text)
        if m:
            kind, quote = "split", m.group(0)
        elif len(nonexec) >= 2 or len(indep) >= 2:
            kind, quote = "split", (nonexec or indep)[0]
    if not kind:
        for m in _COMBINED.finditer(text):
            around = text[max(0, m.start() - 80) : m.end() + 60]
            own = tx.mentions(around, names) or re.search(
                r"\b(?:our|the) (?:Chair|Chairman|CEO|Chief)", text[max(0, m.start() - 6) : m.end()]
            )
            if own:
                kind, quote = "combined", around.strip().split("\n")[0] if "\n" in around else m.group(0)
                quote = m.group(0)
                break
    if kind == "split":
        text_ = "The roles of chair and chief executive are held by different people (a non-executive chair)."
    elif kind == "no_chair":
        text_ = "The board has no chair; an independent lead director leads the independent directors."
    elif kind == "combined":
        text_ = "The chief executive is also chair of the board" + (
            ", with a lead independent director." if has_lead else "."
        )
    else:
        out.not_found.append(f"board leadership structure ({label})")
        return
    out.findings.append(
        Finding(
            G, "board_leadership", "Board leadership", text_, quote, None, {"kind": kind, "lead": has_lead}
        )
    )


def _tenure(text: str, out: Read) -> None:
    m = re.search(
        r"\baverage (?:director |board )?tenure (?:of (?:our |the )?(?:independent )?(?:directors|director "
        r"nominees|nominees|board) )?(?:is|was|of)?\s*(?:approximately |about )?(\d{1,2}(?:\.\d)?) years\b",
        text,
        re.I,
    )
    if m:
        v = float(m.group(1))
        out.findings.append(
            Finding(
                G, "board_tenure", "Board tenure", f"Average director tenure is {v:g} years.", m.group(0), v
            )
        )
    m = re.search(
        r"[^.\n]{0,80}\b(\d{1,2}|"
        + "|".join(_WORDS[1:])
        + r") (?:of (?:our|the) (?:\d{1,2}|"
        + "|".join(_WORDS[1:])
        + r") )?(?:director )?(?:nominees|directors) are (?:women|female)\b[^.\n]{0,40}",
        text,
        re.I,
    )
    if m:
        out.findings.append(
            Finding(G, "board_diversity", "Board diversity", _first_sentence(m.group(0)).strip(), m.group(0))
        )


_COMMITTEE_WORDS = (
    "Audit",
    "Compensation",
    "Executive Compensation",
    "Nominating",
    "Governance",
    "Corporate Governance",
    "Risk",
    "Finance",
    "Sustainability",
    "Public",
    "Technology",
    "Cybersecurity",
    "Corporate Responsibility",
    "Directors",
    "Science",
    "Safety",
)


def _committees(text: str, out: Read, label: str) -> None:
    counts: dict[str, int] = {}
    for m in re.finditer(r"\b((?:[A-Z][A-Za-z]+,? (?:& |and )?){0,5})Committee\b", text):
        name = re.sub(r"^(?:The|Board and|and|Our|the)\s+", "", m.group(1).strip()).strip(" ,")
        if not name or not name.startswith(_COMMITTEE_WORDS) or len(name.split()) > 6:
            continue
        counts[name + " Committee"] = counts.get(name + " Committee", 0) + 1
    names = [n for n, c in sorted(counts.items(), key=lambda kv: -kv[1]) if c >= 2]
    # a longer name containing a shorter one is the same committee ("Executive Compensation", "Compensation")
    keep: list[str] = []
    for n in names:
        if not any(n != k and (n in k or k.endswith(n)) for k in names if counts[k] >= counts[n] / 2):
            keep.append(n)
    keep = keep[:6]
    if keep:
        out.findings.append(
            Finding(
                G,
                "committees",
                "Board committees",
                "The proxy names these board committees: " + ", ".join(keep) + ".",
                keep[0],
                float(len(keep)),
                {"committees": keep},
            )
        )
    else:
        out.not_found.append(f"board committees ({label})")


def _pay(text: str, out: Read, label: str) -> None:
    mix = next(
        (
            s
            for s in tx.sentences(text)
            if re.search(r"\bCEO", s)
            and re.search(r"\b\d{2,3}%[^.]{0,60}?\b(?:performance[- ]based|at[- ]risk|variable)\b", s)
            and len(s) < 400
        ),
        "",
    )
    if mix:
        pcts = [float(x) for x in re.findall(r"\b(\d{2,3})%", mix)]
        out.findings.append(
            Finding(
                G,
                "pay_mix",
                "CEO pay mix",
                re.sub(r"^(?:Our|Its) CEO", "The CEO", third_person(mix, "The company")),
                mix,
                max(pcts) / 100 if pcts else None,
            )
        )
    else:
        out.not_found.append(f"the CEO's pay mix ({label})")
    measures = _pay_measures(text)
    if measures:
        out.findings.append(
            Finding(
                G,
                "pay_measures",
                "Measures pay is tied to",
                "The proxy lists the most important measures linking pay to performance as "
                + ", ".join(measures)
                + ".",
                measures[0],
                None,
                {"measures": measures},
            )
        )
    else:
        out.not_found.append(f"the performance measures pay is tied to ({label})")
    ratio = _pay_ratio(text)
    if ratio:
        v, q = ratio
        out.findings.append(
            Finding(
                G,
                "pay_ratio",
                "CEO pay ratio",
                f"The CEO's pay is {v:,.0f} times the median employee's (the CEO pay ratio).",
                q,
                v,
            )
        )
    else:
        out.not_found.append(f"the CEO pay ratio ({label})")


def _pay_measures(text: str) -> list[str]:
    best: list[str] = []
    for m in re.finditer(
        r"(?im)^[^\n]{0,200}\bmost important (?:financial )?(?:performance )?(?:measures|metrics)\b[^\n]*$",
        text,
    ):
        got: list[str] = []
        for ln in _lines(text[m.end() : m.end() + 1500])[:14]:
            plain = re.sub(r"\(\d\)|(?<=[A-Za-z)])\d$", "", ln).strip(" *")
            low = plain.lower()
            if low in (
                "performance measures",
                "financial measures",
                "measures",
                "financial performance measures",
            ):
                continue
            if "most important" in low and len(plain) < 70:
                continue
            if (
                len(plain) > 130
                or plain.endswith(":")
                or re.match(r"^(?:\(\d\)|refer|relationship|see |the |this |\d{4} proxy|all )", low)
                or (plain.isupper() and len(plain) > 12)
                or (plain.endswith(".") and len(plain.split()) > 8)
            ):
                break
            got.append(plain.rstrip("."))
            if len(got) >= 7:
                break
        if len(got) > len(best):
            best = got
    return best


def _pay_ratio(text: str) -> tuple[float, str] | None:
    pat = re.compile(
        r"\b(?:pay )?ratio (?:is|was|of)(?: approximately)? (\d{1,3}(?:,\d{3})?|\d{1,4})\s?(?::|to)\s?1\b"
    )
    region = _region(text, r"(?:CEO )?Pay Ratio(?: Disclosure)?", 6000, need=r"median")
    for where in (region, text):
        for m in pat.finditer(where):
            ctx = where[max(0, m.start() - 300) : m.end()]
            if "fungible" in ctx.lower():
                continue
            if where is text and not re.search(r"median|pay ratio|CEO", ctx, re.I):
                continue
            return float(m.group(1).replace(",", "")), m.group(0)
    return None


_INSTITUTION = (
    r"(?:Inc\.?|Group|LLC|L\.P\.|LP|Management|Corporation|Corp\.?|Company|Co\.|Ltd\.?|Trust|Associates|"
    r"Advisors|Investors|N\.A\.|plc|Partners)"
)


def _ownership(text: str, out: Read, label: str) -> None:
    holders: list[tuple[str, float, str]] = []
    for hit in re.finditer(
        r"(?i)(?:known to (?:us to )?(?:be(?:neficially)? )?own|5% or "
        r"more|more than 5%|more than five percent|"
        r"5% (?:stock|share)holders|principal (?:stock|share)holders|name and address of beneficial owner)",
        text,
    ):
        got = _holders(" ".join(_lines(text[hit.start() : hit.start() + 6000])))
        if len(got) > len(holders):
            holders = got
    if holders:
        top = ", ".join(f"{n} ({v:.1f}%)" for n, v, _ in holders[:4])
        out.findings.append(
            Finding(
                G,
                "major_holders",
                "Major holders",
                f"Holders of 5% or more listed in the proxy: {top}.",
                holders[0][0],
                holders[0][1] / 100,
                {"holders": [{"name": n, "pct": v} for n, v, _ in holders[:6]]},
            )
        )
    else:
        out.not_found.append(f"5% holders ({label})")
    m = re.search(
        r"All (?:current )?(?:directors(?:,)? (?:(?:director "
        r")?nominees )?and (?:current )?executive officers|"
        r"executive officers and directors|directors, nominees and (?:current )?executive officers)"
        r"(?: as a group)?[^\n]{0,80}(?:\n[^\n]{0,60}){0,3}",
        text,
    )
    if m is None:
        m = re.search(r"Directors and executive officers as a group[^\n]{0,80}(?:\n[^\n]{0,60}){0,3}", text)
    if m:
        block = m.group(0)
        pctm = re.search(r"(?<![\d,])(\d{1,2}\.\d{1,2})\s?%", block)
        quote = block.split("\n")[0].strip()
        if pctm:
            v = float(pctm.group(1))
            out.findings.append(
                Finding(
                    G,
                    "insider_ownership",
                    "Insider ownership",
                    f"Directors and executive officers as a group own {v:g}% of the shares.",
                    quote,
                    v / 100,
                )
            )
        elif re.search(r"(?m)^\s*\*\s*$|\d\s?\*|\*\s*$", block):
            out.findings.append(
                Finding(
                    G,
                    "insider_ownership",
                    "Insider ownership",
                    "Directors and executive officers as a group own less than 1% of the shares.",
                    quote,
                    0.0,
                )
            )
        else:
            out.not_found.append(f"insiders' ownership as a share of the stock ({label})")
    else:
        out.not_found.append(f"insiders' ownership ({label})")
    m = re.search(
        r"[^.\n]{0,200}\bClass [AB]\b[^.\n]{0,160}\b(?:\d+|ten|one) votes? per share\b[^.\n]*", text, re.I
    ) or re.search(r"[^.\n]{0,160}\bdual[- ]class\b[^.\n]{0,160}", text, re.I)
    if m:
        out.findings.append(
            Finding(
                G,
                "control",
                "Voting structure",
                "The proxy describes more than one class of voting shares: "
                + tx.sentences(m.group(0).strip())[0].rstrip(".")
                + ".",
                m.group(0).strip(),
                None,
                {"dual_class": True},
            )
        )
        return
    m = re.search(
        r"[^.\n]{0,120}\beach share of (?:our )?common "
        r"stock[^.\n]{0,60}\bentitle[sd]?[^.\n]{0,40}\bone vote\b",
        text,
        re.I,
    )
    if m:
        out.findings.append(
            Finding(
                G,
                "control",
                "Voting structure",
                "Each share of common stock carries one vote (one class of voting shares in the proxy).",
                m.group(0).strip(),
                None,
                {"dual_class": False},
            )
        )
    else:
        out.not_found.append(f"the voting structure ({label})")


def _holders(flat: str) -> list[tuple[str, float, str]]:
    """Institutions with a stake of 5% or more in an ownership table run together as one line: the
    name, then within a short stretch (shares, an address, a footnote mark) the percentage."""
    out: list[tuple[str, float, str]] = []
    for h in re.finditer(
        rf"((?:The )?[A-Z][A-Za-z.&'’ -]{{1,50}}?,? {_INSTITUTION}"
        rf"(?:,? (?:Inc\.?|LLC|L\.P\.|Ltd\.?|Corp\.?))?|"
        rf"(?:The )?[A-Z][A-Za-z.&'’-]+ {_INSTITUTION})(?:\s?\d)?[^%]{{0,170}}?"
        rf"(?<![\d.,])(\d{{1,2}}\.\d{{1,2}})(?![\d,])\s?%?",
        flat,
    ):
        name = re.sub(r"\s+", " ", h.group(1)).strip(" ,")
        # the table's header run into the first row ("Name of Beneficial Owner Shares Percent Big ...")
        name = re.split(
            r"\b(?:Percent(?:age)?(?: of Class)?|Shares(?: Beneficially Owned)?|Beneficial(?:ly)? "
            r"Own(?:er|ed|ership)|Number of Shares|Address)\b(?:\s*\(\d\))?\s*",
            name,
        )[-1].strip(" ,")
        if len(name) < 3:
            continue
        pctv = float(h.group(2))
        between = flat[h.end(1) : h.start(2)]
        # another row (a person's name) between the institution and the percentage: not its stake
        if not 5.0 <= pctv < 100 or re.search(r"[A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+", between):
            continue
        if not re.search(r"\d{1,3}(?:,\d{3}){2,}", between):
            continue  # a holder row states its shares
        if any(name == n for n, _, _ in out):
            continue
        out.append((name, pctv, h.group(0)[:200]))
    return out


_RELATED_HEAD = (
    r"[^\n]{0,60}?(?:Certain Relationships and (?:Related )?(?:Person[s’']* |Party )?Transactions|Related[- ]"
    r"(?:Persons?|Party)[’']?s? Transactions|Transactions with "
    r"(?:Related (?:Persons|Parties)|directors))[^\n]{0,60}"
)


def _related(text: str, out: Read, label: str) -> None:
    region = _region(text, _RELATED_HEAD, 5000, need=r"related (?:person|party)|item 404|transactions?b")
    if not region:
        out.not_found.append(f"related person transactions ({label})")
        return
    none = re.compile(
        r"\bthere (?:have|has|were|was) (?:not been any|been no|no)\b|\bno "
        r"(?:such )?(?:related[- ]person )?transactions\b"
    )
    for s in tx.sentences(tx.prose(region))[:24]:
        low = s.lower()
        if re.search(
            r"\b(?:charter|policy|policies|procedures?|review(?:s|ed)?|approves?|considers)\b", low
        ) and not (none.search(low)):
            continue
        if none.search(low) and re.search(r"\bexcept\b", low):
            continue  # "Except as discussed below, there were no ...": the transactions follow
        if none.search(low):
            out.findings.append(
                Finding(
                    G,
                    "related_party",
                    "Related person transactions",
                    "The proxy reports no related person transactions above the disclosure threshold.",
                    tx.sentences(s)[0][:300],
                    0.0,
                )
            )
            return
        if re.search(r"\$\s?[\d,.]+|employed by|purchased|agreement|paid|lease", low) and len(s) > 40:
            n = len(
                [
                    x
                    for x in tx.sentences(region)[:20]
                    if re.search(r"\$\s?[\d,.]+|employed by|purchased|entered into", x.lower())
                ]
            )
            out.findings.append(
                Finding(
                    G,
                    "related_party",
                    "Related person transactions",
                    f"The proxy discloses related person transactions ({n} passage{'s' if n != 1 else ''}), "
                    f"for example: {third_person(s, 'the company').rstrip('.')}.",
                    s[:300],
                    float(n),
                )
            )
            return
    out.not_found.append(f"related person transactions ({label})")


# ------------------------------------------------------------------ 8-K Item 5.07: say on pay
_SAY_ON_PAY = re.compile(
    r"(?i)^(?!.*\bfrequency\b).*(?:say[- ]on[- "
    r"]pay|(?:advisory|non-binding)[^\n]{0,120}(?:executive compensation|"
    r"compensation (?:of|paid to|awarded to) (?:our |the company'?s "
    r"|the company’s )?(?:named )?executive officers))"
)


def split_glued(numbers: str) -> list[int] | None:
    """Comma-grouped numbers run together by the text conversion of a table row
    ("148,837,167144,993,886687,689" -> [148837167, 144993886, 687689]). Each number must be 1,000 or
    more (have a comma) except the last; None when the row cannot be split without guessing."""
    s = numbers.strip()
    if not re.fullmatch(r"[\d,]+", s) or "," not in s:
        return None
    parts = s.split(",")
    if not 1 <= len(parts[0]) <= 3:
        return None
    out: list[int] = []
    cur = parts[0]
    for p in parts[1:]:
        if len(p) == 3:
            cur += p
        elif 4 <= len(p) <= 6:
            out.append(int(cur + p[:3]))
            cur = p[3:]
        else:
            return None
    out.append(int(cur))
    return out


def vote_8k(text: str) -> Finding | None:
    """The say-on-pay result of an 8-K Item 5.07, as support = for / (for + against + abstain)."""
    lines = _lines(text)
    for i, ln in enumerate(lines):
        if not _SAY_ON_PAY.search(ln):
            continue
        block = lines[i + 1 : i + 8]
        votes: dict[str, int] = {}
        # labelled lines: "Number of shares For15,706,336,853"
        for b in block:
            m = re.match(
                r"^(?:Number of (?:shares|votes) "
                r")?(For|Against|Abstain[a-z]*|Broker Non-Votes)\s*[:\-]?\s*([\d,]+)\s*$",
                b,
                re.I,
            )
            if m:
                votes.setdefault(m.group(1).lower()[:7], int(m.group(2).replace(",", "")))
            elif votes and re.match(r"^\(?\d{1,2}[.)]\s|^Proposal\b", b):
                break  # the next proposal's results
        if not {"for", "against"} <= set(votes):
            votes = {}
            for j, b in enumerate(block):
                head = [
                    w.lower()[:7]
                    for w in re.findall(r"For|Against|Abstain[a-z]*|Abstentions|Withheld|Broker", b)
                ]
                if "for" in head and "against" in head and j + 1 < len(block):
                    nums = split_glued(block[j + 1].replace(" ", "").replace("N/A", "").rstrip("—-"))
                    if nums and len(nums) >= 3:
                        votes = dict(zip(head, nums, strict=False))
                    break
        f, a = votes.get("for"), votes.get("against")
        ab = votes.get("abstain") or votes.get("abstent") or 0
        if not f or a is None:
            continue
        support = f / (f + a + ab)
        return Finding(
            G,
            "say_on_pay",
            "Say-on-pay vote",
            f"At the last annual meeting, {support:.0%} of the votes cast (for, against and abstaining) "
            "approved executive pay in the advisory say-on-pay vote.",
            ln[:200],
            support,
            {"for": f, "against": a, "abstain": ab},
        )
    return None


# ------------------------------------------------------------------ 10-K
def tenk(text: str, parts: dict[str, str], short: str, label: str, topics: dict[str, dict[str, Any]]) -> Read:
    """ESG facts from a 10-K. ``parts``: the item texts (business, risk); ``topics``: the industry
    library's ``esg_topics`` (key -> {pillar, label, words}); one passage per topic is kept, the
    best-scoring sentence of Item 1, Item 1A or Item 1C that names the topic."""
    out = Read()
    biz = tx.filing_sentences(parts.get("business", "") or text[:400_000])
    head = re.compile(
        r"\b(?:approximately |about |over |more than "
        r")?(\d{1,3}(?:,\d{3})+|\d{4,7}) (?:full-time |total |global "
        r"|regular )?(?:employees|associates|team members|people)\b"
    )
    s = next((x for x in biz if head.search(x) and len(x) <= 400 and not tx.boilerplate(x)), "")
    if s:
        n = float(head.search(s).group(1).replace(",", ""))  # type: ignore[union-attr]
        out.findings.append(Finding(S, "human_capital", "Headcount", third_person(s, short), s, n))
    else:
        out.not_found.append(f"headcount (10-K Item 1, {label})")
    s = next(
        (
            x
            for x in biz
            if re.search(r"\b(?:turnover|attrition) rates?\b[^.]{0,120}\d", x, re.I) and len(x) <= 400
        ),
        "",
    )
    if s:
        out.findings.append(
            Finding(S, "human_capital_turnover", "Employee turnover", third_person(s, short), s)
        )
    _auditor(text, out, label)
    nxt = r"item\s*\d{1,2}[a-c]?\b"
    cyber = _region(text, r"item\s*1c\s*[.:\-–—]?\s*cybersecurity\.?", 12000, need="cyber", end=nxt)
    if cyber:
        s = _best(
            cyber,
            r"\b(?:Audit|Risk|Technology)[A-Za-z ,&]{0,40} Committee\b|\bBoard of Directors\b|\bthe Board\b",
            r"\b(?:Chief Information Security Officer|CISO|Chief Security Officer|Chief Information Officer|"
            r"Chief Technology Officer)\b",
        )
        if s:
            out.findings.append(
                Finding(G, "cyber_governance", "Cybersecurity oversight", third_person(s, short), s)
            )
        else:
            out.not_found.append(f"who oversees cybersecurity (10-K Item 1C, {label})")
    else:
        out.not_found.append(f"Item 1C Cybersecurity (10-K, {label})")
    _legal(text, out, short, label, nxt)
    for key, t in topics.items():
        if key in ("human_capital",):
            continue
        words = t.get("words") or []
        if not words:
            continue
        pat = re.compile(r"\b(?:" + "|".join(words) + r")", re.I)
        best = ""
        best_score = 0
        for part in ("risk", "business"):
            for s in tx.filing_sentences(parts.get(part, "")):
                if not 60 <= len(s) <= 360 or tx.boilerplate(s):
                    continue
                found = pat.findall(s)
                hits = len(found)
                # one generic word ("packaging", "quality") is not enough: two hits, or a specific phrase
                if hits < 2 and not any(" " in w.strip() for w in found):
                    continue
                if hits > best_score:
                    best, best_score = s, hits
            if best_score >= 2:
                break
        if best:
            out.findings.append(
                Finding(
                    str(t.get("pillar") or S),
                    key,
                    str(t.get("label") or key),
                    third_person(best, short),
                    best,
                    float(best_score),
                )
            )
    return out


def _legal(text: str, out: Read, short: str, label: str, nxt: str) -> None:
    """Item 3, or the financial-statement note it points to ("see Note 16"): its first statement."""
    legal = _region(text, r"item\s*3\s*[.:\-–—]?\s*legal\s*proceedings\.?", 6000, need=r"[a-z]{4}", end=nxt)
    if not legal:
        out.not_found.append(f"Item 3 Legal Proceedings (10-K, {label})")
        return
    sents = [s for s in tx.filing_sentences(legal) if len(s) > 40 and not re.match(r"(?i)item\s*\d", s)]
    pointer = next((s for s in sents if re.search(r"\bNote \d{1,2}\b", s)), "")
    if pointer and len(" ".join(sents)) < 600:
        note = _region(
            text,
            r"(?:\d{1,2}\.\s*)?(?:Legal Proceedings|Litigation(?: and (?:Regulatory|Legal) Matters)?|"
            r"Contingencies)\.?",
            6000,
            need=r"litigation|lawsuit|proceeding|complaint|claims?",
        )
        found = [
            s
            for s in tx.filing_sentences(note)
            if 60 <= len(s) <= 420
            and re.search(r"litigation|lawsuit|proceeding|complaint|claim|investigat", s, re.I)
            and not re.search(r"forward-looking|Securities Litigation Reform", s, re.I)
        ]
        if found:
            out.findings.append(
                Finding(G, "legal", "Legal proceedings", third_person(found[0], short), found[0])
            )
            return
    if sents:
        s = sents[0]
        out.findings.append(Finding(G, "legal", "Legal proceedings", third_person(s, short), s))
    else:
        out.not_found.append(f"Item 3 Legal Proceedings (10-K, {label})")


def _best(region: str, need: str, prefer: str) -> str:
    cands = [s for s in tx.filing_sentences(region) if 40 <= len(s) <= 420 and re.search(need, s)]
    cands.sort(key=lambda s: (not re.search(prefer, s), len(s)))
    return cands[0] if cands else ""


def _auditor(text: str, out: Read, label: str) -> None:
    m = re.search(
        r"We have served as the (?:Company|Corporation|Firm|Partnership|Bank)[’']s auditor since (\d{4})",
        text,
    )
    firm = ""
    if m:
        before = text[max(0, m.start() - 15000) : m.start()]
        names = (
            re.findall(r"/s/\s*([A-Z][A-Za-z&.,' -]{2,60}?LLP)", before)
            or re.findall(r"(?m)^\s*([A-Z][A-Za-z&.,' -]{2,60}?LLP)\b", before)
            or re.findall(r"\baudited by ([A-Z][A-Za-z&.' -]{2,60}?LLP)", text)
        )
        firm = names[-1].strip() if names else ""
    if not firm:
        names = re.findall(r"/s/\s*([A-Z][A-Za-z&.,' -]{2,60}?LLP)", text)
        firm = names[0].strip() if names else ""
    if m:
        year = int(m.group(1))
        who = firm or "The auditor"
        out.findings.append(
            Finding(
                G,
                "auditor",
                "Auditor and tenure",
                f"{who} has audited the company since {year}, according to the auditor's report in the 10-K.",
                m.group(0),
                float(year),
                {"firm": firm, "since": year},
            )
        )
    elif firm:
        out.findings.append(
            Finding(
                G,
                "auditor",
                "Auditor",
                f"{firm} signs the auditor's report in the 10-K.",
                firm,
                None,
                {"firm": firm},
            )
        )
        out.not_found.append(f"the auditor's tenure (10-K auditor's report, {label})")
    else:
        out.not_found.append(f"the auditor (10-K auditor's report, {label})")


# ------------------------------------------------------------------ XBRL pay versus performance
def pay_vs_performance(facts: dict[str, Any]) -> tuple[list[Finding], dict[str, Any]]:
    """The pay-versus-performance table from SEC companyfacts (ECD taxonomy). Returns the findings and
    the filing they came from ({accn, filed, form}); ([], {}) when the company tags none."""
    ecd = (facts.get("facts") or {}).get("ecd") or {}

    def series(tag: str) -> list[dict[str, Any]]:
        units = (ecd.get(tag) or {}).get("units") or {}
        rows: list[dict[str, Any]] = next(iter(units.values()), [])
        latest: dict[str, dict[str, Any]] = {}
        for r in rows:
            if r.get("form", "").startswith("DEF 14A") and r.get("end"):
                prev = latest.get(r["end"])
                if prev is None or str(r.get("filed", "")) > str(prev.get("filed", "")):
                    latest[r["end"]] = r
        return [latest[k] for k in sorted(latest)]

    tot, cap, tsr, peer = (
        series("PeoTotalCompAmt"),
        series("PeoActuallyPaidCompAmt"),
        series("TotalShareholderRtnAmt"),
        series("PeerGroupTotalShareholderRtnAmt"),
    )
    if not tot:
        return [], {}
    last = tot[-1]
    src = {"accn": last.get("accn", ""), "filed": last.get("filed", ""), "form": last.get("form", "")}
    year = str(last["end"])[:4]
    out = [
        Finding(
            G,
            "ceo_pay",
            "CEO total pay",
            f"The CEO's total pay in the summary compensation table was "
            f"${last['val'] / 1e6:,.1f} million for "
            f"the fiscal year ended {last['end']}.",
            "PeoTotalCompAmt",
            float(last["val"]),
            {"end": last["end"], "tag": "ecd:PeoTotalCompAmt"},
        )
    ]
    if len(cap) >= 2 and len(tsr) >= 2:
        c0, c1 = cap[-2], cap[-1]
        t0, t1 = tsr[-2], tsr[-1]
        cap_chg = (c1["val"] - c0["val"]) / abs(c0["val"]) if c0["val"] else None
        tsr_chg = (t1["val"] - t0["val"]) / abs(t0["val"]) if t0["val"] else None
        p1 = peer[-1]["val"] if peer and peer[-1].get("end") == t1.get("end") else None
        first = tsr[0]
        text = (
            f"Compensation actually paid to the CEO was ${c1['val'] / 1e6:,.1f} million in FY{year[2:]} "
            f"against ${c0['val'] / 1e6:,.1f} million a year earlier, while $100 invested in the stock "
            f"{len(tsr)} years before was worth ${t1['val']:,.0f} (${t0['val']:,.0f} a year earlier"
            + (f"; the peer group: ${p1:,.0f}" if p1 else "")
            + ")."
        )
        out.append(
            Finding(
                G,
                "pay_alignment",
                "Pay versus performance",
                text,
                "PeoActuallyPaidCompAmt",
                None,
                {
                    "cap_change": cap_chg,
                    "tsr_change": tsr_chg,
                    "tsr": t1["val"],
                    "peer_tsr": p1,
                    "start": first.get("end"),
                    "tag": "ecd:PeoActuallyPaidCompAmt, ecd:TotalShareholderRtnAmt",
                },
            )
        )
    return out, src


# ------------------------------------------------------------------ materiality (industry library)
def is_material(topic: str, material: dict[str, str], topics: dict[str, Any]) -> bool | None:
    """Whether a finding's topic is material: an industry topic (``esg_topics``, any pillar) when the
    library holds it material for the industry; the board, pay, ownership, auditor, legal and
    cybersecurity-oversight facts always; headcount and turnover when human capital is material, else
    kept as context (False). None: an industry topic that is not material, so it is left out."""
    if topic in topics and topic != "human_capital":
        return True if topic in material else None
    if topic.startswith("human_capital"):
        return "human_capital" in material
    return True


def industry_modules(payload: dict[str, Any], sic: str = "") -> list[Any]:
    """The industry library modules that describe the company: Stage 2's fit (one per segment) and pack,
    else the module of its SIC code, else the generic module."""
    from erw.ingest import industry_library as lib

    fit = [m for m in (payload.get("industry_fit") or {}).get("modules") or [] if isinstance(m, dict)]
    ids = [str(m.get("module_id") or "") for m in fit]
    if payload.get("industry_pack_id"):
        ids.append(str(payload["industry_pack_id"]))
    mods = [m for m in (lib.module_by_id(i) for i in dict.fromkeys(ids) if i) if m is not None]
    if not mods and sic:
        m = lib.module_for_sic(sic)
        mods = [m] if m else []
    return mods or [m for m in [lib.module_by_id(lib.GENERIC_ID)] if m]


def material_topics(mods: list[Any]) -> dict[str, str]:
    """topic -> why it is material, with the industry named ("Software: customers trust ...")."""
    from erw.ingest import industry_library as lib

    out: dict[str, str] = {}
    for m in mods:
        for x in lib.esg_material(m.id):
            out.setdefault(str(x["topic"]), f"{m.label}: {x['why']}")
    return out


# ------------------------------------------------------------------ strengths and concerns
@dataclass
class Assessment:
    strengths: list[str] = field(default_factory=list)
    concerns: list[str] = field(default_factory=list)


SAY_ON_PAY_CONCERN = 0.70  # below this, proxy advisers expect the board to respond to shareholders
SAY_ON_PAY_STRONG = 0.90
INDEPENDENT_STRONG = 0.75
AUDITOR_LONG_YEARS = 20


def assess(items: list[dict[str, Any]], year: int) -> Assessment:
    """Governance strengths and concerns from Stage 2 ESG items (dicts with topic, value, extra). Each
    line states the rule it applies, so the reader can disagree with the threshold."""
    a = Assessment()
    by = {str(i.get("topic")): i for i in items}

    def ex(topic: str) -> dict[str, Any]:
        return (by.get(topic) or {}).get("extra") or {}

    v = (by.get("board_independence") or {}).get("value")
    if isinstance(v, (int, float)):
        if v >= INDEPENDENT_STRONG:
            a.strengths.append(f"a largely independent board ({v:.0%} of nominees)")
        elif v < 0.5:
            a.concerns.append(f"a board where only {v:.0%} of nominees are independent")
    kind = ex("board_leadership").get("kind")
    if kind == "split":
        a.strengths.append("separate chair and chief executive")
    elif kind == "combined" and not ex("board_leadership").get("lead"):
        a.concerns.append("a combined chair and chief executive without a lead independent director")
    elif kind == "combined":
        a.concerns.append(
            "a combined chair and chief executive (offset in part by a lead independent director)"
        )
    v = (by.get("say_on_pay") or {}).get("value")
    if isinstance(v, (int, float)):
        if v < SAY_ON_PAY_CONCERN:
            a.concerns.append(
                f"weak shareholder support for pay ({v:.0%} in the say-on-pay vote, below the "
                f"{SAY_ON_PAY_CONCERN:.0%} level at which proxy advisers expect a response)"
            )
        elif v >= SAY_ON_PAY_STRONG:
            a.strengths.append(f"strong shareholder support for pay ({v:.0%} in the say-on-pay vote)")
    if ex("control").get("dual_class"):
        a.concerns.append("more than one class of voting shares, which can separate control from ownership")
    elif ex("control").get("dual_class") is False:
        a.strengths.append("one share, one vote")
    since = ex("auditor").get("since")
    if isinstance(since, int) and year - since >= AUDITOR_LONG_YEARS:
        a.concerns.append(
            f"a long-serving auditor ({year - since} years; long tenure is a common independence question)"
        )
    v = (by.get("related_party") or {}).get("value")
    if v == 0:
        a.strengths.append("no related person transactions above the disclosure threshold")
    elif isinstance(v, (int, float)) and v > 0:
        a.concerns.append("related person transactions disclosed in the proxy")
    al = ex("pay_alignment")
    cc, tc = al.get("cap_change"), al.get("tsr_change")
    if isinstance(cc, (int, float)) and isinstance(tc, (int, float)):
        if (cc >= 0) == (tc >= 0):
            a.strengths.append("CEO compensation actually paid moved with shareholder returns last year")
        else:
            a.concerns.append(
                "CEO compensation actually paid moved against shareholder returns last year "
                f"({cc:+.0%} against {tc:+.0%})"
            )
    return a
