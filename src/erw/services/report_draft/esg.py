"""ESG and governance facts from the proxy statement (DEF 14A) and the 10-K, each with its source.

What is read: board independence and leadership, governance practices the proxy lists, the CEO's pay mix
and pay ratio, the largest holders and insiders' ownership (DEF 14A); headcount and the environmental and
social passages of Item 1 and Item 1A (10-K); the material ESG factors and governance notes approved in
Stage 2. A fact that is not found is reported as not found in that document's text, never as something
the company lacks; a document that cannot be read is reported with its error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from erw.services.report_draft import text as tx
from erw.services.report_draft.sources import Sources
from erw.services.report_draft.writer import fragment_url, third_person

_WORDS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen"
).split()
NUM = r"(\d{1,2}|" + "|".join(_WORDS[1:]) + ")"
WORDNUM = {w: i for i, w in enumerate(_WORDS)}
ENV = re.compile(
    r"\b(?:climate|greenhouse|emissions?|carbon|renewable|net[- ]zero|energy "
    r"(?:use|consumption|efficien\w+)|water use|waste)\b",
    re.I,
)
SOCIAL = re.compile(
    r"\b(?:privacy|data protection|diversity|inclusion|human rights|employee "
    r"(?:engagement|safety|wellbeing)|workplace safety|community|accessib\w+)\b",
    re.I,
)
GOV_PRACTICE = re.compile(
    r"\b(?:independen\w+|lead (?:independent )?director|stand for election annually|annual(?:ly)? "
    r"elect\w+|majority vot\w+|"
    r"proxy access|clawback|stock ownership guidelines|no (?:poison pill|classified "
    r"board)|declassif\w+|special meetings?|"
    r"say-on-pay|hedging and pledging)\b",
    re.I,
)


@dataclass
class EsgFact:
    pillar: str  # environmental | social | governance | ownership | pay
    text: str  # report prose
    source: str  # url (with text fragment) or stage ref
    from_stage: bool = False


@dataclass
class Esg:
    facts: list[EsgFact] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)  # "<what> (<document>)"
    unreadable: list[str] = field(default_factory=list)  # problems with the documents themselves


def _n(text: str) -> int | None:
    t = text.lower()
    return int(t) if t.isdigit() else WORDNUM.get(t)


def read(src: Sources) -> Esg:
    out = Esg()
    _proxy(src, out)
    _tenk(src, out)
    biz = src.data.business or {}
    mat = [str(x) for x in biz.get("esg_material") or [] if str(x).strip()]
    if mat:
        out.facts.insert(
            0,
            EsgFact(
                "material",
                "The approved Stage 2 business review names these material ESG factors: "
                + ", ".join(mat)
                + ".",
                "stage2",
                True,
            ),
        )
    gov = str(biz.get("mgmt_governance") or "").strip()
    if gov:
        out.facts.append(
            EsgFact(
                "governance", f"Stage 2 management and governance notes: {gov.rstrip('.')}.", "stage2", True
            )
        )
    return out


def _proxy(src: Sources, out: Esg) -> None:
    p = src.proxy
    if p is None or not p.text:
        out.unreadable.append(src.problem("DEF 14A") or "DEF 14A: the proxy statement was not read")
        return
    text = p.text
    label = f"proxy statement ({p.label})"

    def add(pillar: str, sentence: str, quote: str) -> None:
        out.facts.append(EsgFact(pillar, sentence, fragment_url(p.url, quote)))

    m = re.search(
        rf"\b{NUM} of (?:(?:our|the) )?{NUM} (?:director )?(?:nominees|directors|board "
        rf"members)[^.\n]{{0,40}}?\bindependent",
        text,
        re.I,
    )
    if m and _n(m.group(1)) is not None and _n(m.group(2)):
        a, b = _n(m.group(1)), _n(m.group(2))
        add(
            "governance",
            f"{a} of the {b} director nominees are independent, according to the {label}.",
            m.group(0),
        )
    else:
        out.not_found.append(f"board independence count ({label})")
    if re.search(
        r"\bChair of the Board and (?:Chief Executive Officer|CEO)\b|\bCEO and "
        r"Chair(?:man)?\b|\bChair(?:man)? and CEO\b",
        text,
    ):
        lead = re.search(r"\b(?:independent lead director|lead independent director)\b", text, re.I)
        add(
            "governance",
            "The roles of chair and chief executive are combined"
            + (", with an independent lead director." if lead else "."),
            (lead.group(0) if lead else "Chair of the Board"),
        )
    elif re.search(r"\bindependent (?:Chair|Chairman|Chairperson)\b", text):
        add("governance", "The board has an independent chair.", "independent Chair")
    practices = []
    for line in text.split("\n"):
        ln = line.strip(" •●▪-\t")
        if (
            20 <= len(ln) <= 160
            and len(ln.split()) >= 4
            and GOV_PRACTICE.search(ln)
            and not ln.endswith(":")
            and ln[:1].isupper()
            and sum(w[:1].islower() for w in ln.split()) >= 2
        ):
            if ln not in practices and not re.search(
                r"\b(?:FOR|AGAINST)\b|registered public accounting|^Proposal", ln
            ):
                practices.append(ln)
        if len(practices) >= 4:
            break
    if practices:
        add(
            "governance",
            "Governance practices the proxy highlights: " + "; ".join(x.rstrip(".") for x in practices) + ".",
            practices[0],
        )
    pay = next(
        (
            s
            for s in tx.sentences(text)
            if re.search(r"\bCEO", s)
            and re.search(r"\d{2}% (?:performance-based|at[- ]risk)", s)
            and len(s) < 400
        ),
        "",
    )
    if pay:
        add("pay", third_person(pay, src.short).replace("Our CEO", "The CEO"), pay)
    else:
        out.not_found.append(f"the CEO's pay mix ({label})")
    m = re.search(r"\b(?:ratio|was)\D{0,60}?(\d{1,4}(?:,\d{3})?)\s?(?:to|:)\s?1\b", text)
    if m and "pay ratio" in text.lower():
        add("pay", f"The CEO pay ratio reported in the proxy is {m.group(1)} to 1.", m.group(0))
    holders = []
    for line in text.split("\n"):
        h = re.match(
            r"^\s*([A-Z][A-Za-z.,&'’ -]{2,60}?)\s*([\d,]{7,})\s*(?:\(\d+\))?\s*(\d{1,2}\.\d{1,2})%\s*$", line
        )
        if h:
            holders.append((h.group(1).strip(" ,"), float(h.group(3)), line.strip()))
    if holders:
        top = ", ".join(f"{n} ({v:.1f}%)" for n, v, _ in holders[:3])
        add("ownership", f"The largest shareholders listed in the proxy are {top}.", holders[0][2])
    else:
        out.not_found.append(f"5% holders ({label})")
    m = re.search(
        r"All (?:current )?(?:directors and (?:current )?executive officers|executive officers and "
        r"directors) as a group[^\n]{0,80}(?:\n[^\n]{0,20})?",
        text,
    )
    if m:
        pctm = re.search(r"(\d{1,2}\.\d{1,2})%", m.group(0))
        star = "*" in m.group(0)
        if pctm:
            add(
                "ownership",
                f"Insider ownership: directors and executive officers as a group own {pctm.group(1)}% of "
                "the shares.",
                m.group(0),
            )
        elif star:
            add(
                "ownership",
                "Insider ownership: directors and executive officers as a group own less than 1% of the "
                "shares.",
                m.group(0),
            )
    if re.search(r"\bClass B\b[^.]{0,120}\bvotes? per share\b|\bdual[- ]class\b", text, re.I):
        m = re.search(r"[^.]{0,200}\bClass B\b[^.]{0,120}\bvotes? per share\b[^.]*\.", text, re.I)
        if m:
            add(
                "ownership",
                "The proxy describes more than one class of voting shares: " + tx.sentences(m.group(0))[0]
                if tx.sentences(m.group(0))
                else m.group(0),
                m.group(0),
            )


def _tenk(src: Sources, out: Esg) -> None:
    t = src.tenk
    if t is None:
        out.unreadable.append(src.problem("10-K") or "10-K: not read")
        return
    biz = t.parts.get("business", "")
    m = re.search(
        r"[^.\n]{0,160}\b(?:approximately |about )?([\d,]{3,}) (?:full-time |total |global "
        r")?employees\b[^.\n]{0,160}\.",
        biz,
    )
    if m:
        out.facts.append(
            EsgFact(
                "social", third_person(m.group(0).strip(), src.short), fragment_url(t.url, m.group(0).strip())
            )
        )
    else:
        out.not_found.append(f"headcount (10-K Item 1, {t.label})")
    for pillar, pat in (("environmental", ENV), ("social", SOCIAL)):
        found = 0
        for part in ("business", "risk"):
            for s in tx.filing_sentences(t.parts.get(part, "")):
                if 60 <= len(s) <= 320 and pat.search(s) and not tx.boilerplate(s):
                    out.facts.append(EsgFact(pillar, third_person(s, src.short), fragment_url(t.url, s)))
                    found += 1
                    break
            if found:
                break
        if not found:
            out.not_found.append(f"{pillar} disclosures (10-K Items 1 and 1A, {t.label})")
