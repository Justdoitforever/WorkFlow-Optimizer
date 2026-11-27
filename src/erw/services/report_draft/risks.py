"""Risks for the report: the company's own 10-K risk factors and the brokers' risk sections, ranked by
how closely they bear on this run's model, each with a probability and an impact (feeding the risk
matrix), a mitigation, and its link to the downside case.

Rules, not opinions: probability and impact are scored from what the run shows (whether brokers raise
the risk, whether it touches a Stage 2 driver or KPI, how far the downside case falls) and are labelled
as a draft for the analyst's judgment. Ranking: risks the brokers also raise, then those that touch the
model's drivers, then the 10-K's own order (companies list their most material risks first); factors
every listed company carries (currency, cyber, debt, tax, the share price) come last. Broker sentences
that are boilerplate (disclosures, surveys, ratings keys) or about another company are left out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from erw.services.report_draft import text as tx
from erw.services.report_draft.analysis import Fin, Quote, broker_sentences
from erw.services.report_draft.sources import Sources
from erw.services.report_draft.writer import fragment_url, pct, pts, short_quote, third_person

_MODAL = re.compile(
    r"\b(?:could|may|might|adversely|harm|depend\w*|subject to|exposed?|risks?|fail\w*|unable)\b", re.I
)
# factors every listed company carries: ranked after the company-specific ones
GENERIC = re.compile(
    r"\b(?:price of (?:our|its) (?:common )?stock|stock price|share price|volatil\w+ (?:of|in) (?:our|the) "
    r"(?:stock|share)|anti-?takeover|delaware law|charter documents|bylaws|dividend policy|internal "
    r"controls?|"
    r"catastrophic events?|natural disasters?|pandemics?|forward-looking statements|accounting (?:standards|"
    r"pronouncements|rules)|foreign currency|exchange rates?|indebtedness|debt obligations|credit ratings?|"
    r"financial markets|banking partners|tax (?:rates?|laws?|liabilities|audits?)|security incidents?|"
    r"cyber\w*|information technology systems|service interruptions?|litigation|legal proceedings|"
    r"intellectual property|key personnel|hybrid work|impairment|goodwill|insurance coverage)\b",
    re.I,
)
BROKER_RISK = re.compile(
    r"\b(?:downside risks?|risks? to (?:our|the) (?:rating|price target|view|thesis|estimates)|key risks?|"
    r"bear case|risks? include)\b",
    re.I,
)
MITIGANT = re.compile(
    r"\b(?:diversif\w+|hedg\w+|mitigat\w+|offset\w*|long-term (?:contracts?|agreements?)|multi-year "
    r"(?:contracts?|agreements?)|insurance|investment[- ]grade|credit facility|sufficient (?:liquidity|cash)|"
    r"reserves?|redundan\w+|second sources?|multiple suppliers|backup|contingency)\b",
    re.I,
)
# what a risk acts on, so its link to the downside case names the right line
REVENUE_WORDS = re.compile(
    r"\b(?:demand|compet\w+|customers?|sales|revenue|pricing|prices|adoption|innovat\w+|market share|"
    r"subscri\w+|bookings|churn|retention|volume|traffic|deposits?|loans?|members?|users?)\b",
    re.I,
)
# a bank's risks act on its credit cost and its spread (the bank template, erw.engine.bank_model)
CREDIT_WORDS = re.compile(
    r"\b(?:credit (?:loss(?:es)?|quality|risk|cycle)|loan losses|defaults?|delinquenc\w+|charge-?offs?|"
    r"provisions?|borrowers?)\b",
    re.I,
)
RATE_WORDS = re.compile(
    r"\b(?:interest rates?|rate (?:cuts?|environment)|net interest (?:margin|income)|"
    r"deposit (?:costs?|betas?)|yield curve|funding costs?)\b",
    re.I,
)
MARGIN_WORDS = re.compile(
    r"\b(?:costs?|margins?|expenses?|inflation|wages?|labor|supply|suppliers?|manufactur\w+|commodit\w+|"
    r"credit losses|provisions?|charge-?offs?|investment in|spending)\b",
    re.I,
)
_LEAD_IN = re.compile(
    r"^(?:further|in addition|additionally|also|moreover|as a result|similarly|finally),?\s+", re.I
)


@dataclass
class Risk:
    name: str
    description: str  # one sentence, report prose
    probability: int  # 1-5
    impact: int  # 1-5
    why_rated: str
    mitigation: str = ""
    mitigation_source: str = ""  # url / doc ref behind the mitigation sentence
    downside: str = ""
    sources: list[str] = field(default_factory=list)  # urls / doc refs
    quotes: list[Quote] = field(default_factory=list)
    from_10k: bool = False

    @property
    def matrix_line(self) -> str:
        return f"{self.name} | {self.probability} | {self.impact}"


@dataclass
class _Factor:
    headline: str
    body: str
    group: str
    order: int = 0


def _headline(line: str, nxt: str) -> bool:
    """A risk headline: one sentence that starts a new thought (capital letter, no bullet), names a
    possible harm, and is followed by a longer explanation."""
    return (
        50 <= len(line) <= 420
        and line.endswith(".")
        and line[:1].isupper()
        and len(nxt) > max(len(line), 250)
        and bool(_MODAL.search(line))
    )


def tenk_factors(risk_text: str) -> list[_Factor]:
    """Item 1A as (headline, body, group heading) triples, in the filing's order."""
    lines = [ln.strip() for ln in risk_text.split("\n") if ln.strip()]
    out: list[_Factor] = []
    group = ""
    i = 0
    while i < len(lines):
        ln = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if (
            len(ln) < 100
            and not ln.endswith(".")
            and re.match(r"^(?:Risks?|[A-Z][a-z]+(?: [A-Za-z,&'-]+){0,8})$", ln)
        ):
            group = ln
            i += 1
            continue
        if _headline(ln, nxt):
            body = []
            j = i + 1
            while j < len(lines) and not _headline(lines[j], lines[j + 1] if j + 1 < len(lines) else ""):
                if len(lines[j]) < 100 and not lines[j].endswith("."):
                    break
                body.append(lines[j])
                j += 1
            out.append(_Factor(ln, " ".join(body), group, len(out)))
            i = j
            continue
        i += 1
    return out


def short_name(headline: str, company: str) -> str:
    """A risk's name from its headline: the condition before "could / may / which", in report prose,
    at most about twelve words, cut at a natural break."""
    full = _LEAD_IN.sub("", third_person(headline, company).rstrip("."))
    s = re.split(r",? (?:which|and if|and,? as a result)\b", full)[0]
    m = re.match(
        r"^(?:If|Because|As|Should) (.+?), (?=(?:its|it|the|this|that|such|these|there)\b|[A-Z][A-Za-z]+ "
        r"(?:may|could|might|will|would)\b)",
        s,
    )
    if m:
        s = m.group(1)
    else:
        s = re.split(
            r"\b(?:could|may|might|would|can|will) (?:have|harm|adversely|materially|negatively|cause|result|"
            r"reduce|affect|subject|impair|disrupt|lead|limit|increase|decrease|damage|expose)\b",
            s,
        )[0]
    s = re.sub(r"^(?:the )?(?:risks? (?:of|that|related to|associated with) )", "", s, flags=re.I).strip(
        " ,;:"
    )
    s = re.sub(r"\s+(?:and|or|have caused and|has caused and|have|has|is|are)$", "", s).strip(" ,;:")
    if len(s.split()) < 3:
        s = full
    words = s.split()
    if len(words) > 12:
        cut = " ".join(words[:12])
        m2 = re.match(r"^(.{25,}?)(?:,| or | and | in | to | of )[^,]*$", cut)
        s = (m2.group(1) if m2 else cut).rstrip(",;: ")
    s = re.sub(r"[,;:]?\s+(?:and|or|but|which|that|to|of|in|with)$", "", s.rstrip(".…")).strip(" ,;:")
    return s[:1].upper() + s[1:]


def _model_words(src: Sources) -> set[str]:
    """Words of the run's model drivers, KPIs and outside factors (approved Stage 2)."""
    biz = src.data.business or {}
    words: set[str] = set()
    for k in ("driver_tree", "kpis"):
        for x in biz.get(k) or []:
            if isinstance(x, dict):
                words |= tx.words_of(str(x.get("name") or "") + " " + str(x.get("definition") or ""))
    for f in biz.get("external_factors") or []:
        if isinstance(f, dict):
            words |= tx.words_of(str(f.get("factor") or ""))
    return words


def _backing(fac_words: set[str], quotes: list[Quote], used: set[str]) -> list[Quote]:
    return [q for q in quotes if q.text not in used and len(fac_words & tx.words_of(q.text)) >= 2][:2]


def build(src: Sources, f: Fin, limit: int = 6) -> list[Risk]:
    """The report's risks, most material first."""
    words = _model_words(src)
    quotes = [
        q for q in broker_sentences(src) if re.search(r"\brisks?\b|\bdownside\b|\bbear\b", q.text, re.I)
    ]
    tenk = src.tenk
    factors = tenk_factors(tenk.parts.get("risk", "")) if tenk else []

    def rank(x: _Factor) -> tuple[int, int, int, int]:
        fw = tx.words_of(x.headline)
        generic = 1 if GENERIC.search(x.headline) or "general" in x.group.lower() else 0
        brokers = 1 if any(len(fw & tx.words_of(q.text)) >= 2 for q in quotes) else 0
        model = len(fw & words)
        return (generic, -brokers, -min(model, 3), x.order)

    out: list[Risk] = []
    used: set[str] = set()
    for fac in sorted(factors, key=rank):
        if len(out) >= limit:
            break
        fw = tx.words_of(fac.headline)
        name = short_name(fac.headline, src.short)
        if any(
            len(tx.words_of(r.name) & tx.words_of(name)) >= max(2, len(tx.words_of(name)) - 1) for r in out
        ):
            continue
        backing = _backing(fw, quotes, used)
        used |= {q.text for q in backing}
        url = fragment_url(tenk.url, fac.headline) if tenk else ""
        out.append(_rate(src, f, fac, name, fw, backing, url, words))
    # broker risks the 10-K headlines did not cover
    for q in quotes:
        if len(out) >= limit:
            break
        if q.text in used or not BROKER_RISK.search(q.text):
            continue
        used.add(q.text)
        qw = tx.words_of(q.text)
        name = short_quote(
            re.sub(
                r"^.*?(?:risks? (?:include|to [^:]+?)|key risks?|bear case)[:,]?\s*", "", q.text, flags=re.I
            ),
            12,
        ).rstrip(".…")
        if len(name.split()) < 3 or any(len(qw & tx.words_of(r.name)) >= 2 for r in out):
            continue
        r = Risk(
            name=name[:1].upper() + name[1:],
            description=f"{q.broker} lists it among the risks to its view: “{short_quote(q.text, 30)}”",
            probability=3,
            impact=3,
            why_rated="raised by a broker; not among the 10-K risk headlines matched here",
            sources=[q.doc_ref],
            quotes=[q],
        )
        r.downside = _downside(src, f, q.text)
        out.append(r)
    return out


def _rate(
    src: Sources,
    f: Fin,
    fac: _Factor,
    name: str,
    fw: set[str],
    backing: list[Quote],
    url: str,
    words: set[str],
) -> Risk:
    prob, why = 2, []
    if backing:
        prob += 1
        why.append(f"raised by {', '.join(sorted({q.broker for q in backing}))}")
    if fac.order < 5 and not GENERIC.search(fac.headline):
        prob += 1
        why.append(f"among the first five risk factors the 10-K lists ({fac.group or 'Item 1A'})")
    checks = [x for x in ((src.data.forecast or {}).get("model_checks") or []) if isinstance(x, dict)]
    if any(
        len(fw & tx.words_of(str(x.get("title") or x.get("name") or x.get("text") or ""))) >= 2
        for x in checks
    ):
        prob += 1
        why.append("a Stage 4 model check flags it")
    impact = 2
    hit = fw & words
    if len(hit) >= 2:
        impact += 1
        why.append(f"it bears on the model's drivers ({', '.join(sorted(hit)[:3])})")
    if REVENUE_WORDS.search(fac.headline):
        impact += 1
    drop = _downside_drop(src)
    if drop is not None and drop <= -0.2:
        impact += 1
    r = Risk(
        name=name,
        description=_LEAD_IN.sub("", third_person(fac.headline, src.short)),
        probability=max(1, min(5, prob)),
        impact=max(1, min(5, impact)),
        why_rated="; ".join(why) or "named in the 10-K risk factors",
        sources=[url] if url else [],
        quotes=backing,
        from_10k=True,
    )
    r.description = r.description[:1].upper() + r.description[1:]
    r.mitigation, r.mitigation_source = _mitigation(src, fw)
    r.downside = _downside(src, f, fac.headline + " " + fac.body[:400])
    return r


def _mitigation(src: Sources, fw: set[str]) -> tuple[str, str]:
    """A sentence from the 10-K (Item 1 or 7) that names what limits this risk, else ("", "")."""
    tenk = src.tenk
    if not tenk:
        return "", ""
    best: tuple[int, str] = (0, "")
    for part in ("business", "mdna"):
        for s in tx.filing_sentences(tenk.parts.get(part, "")):
            if len(s) > 380 or not MITIGANT.search(s) or tx.boilerplate(s):
                continue
            n = len(fw & tx.words_of(s))
            if n > best[0]:
                best = (n, s)
    if best[0] >= 2:
        s = best[1]
        return third_person(s, src.short), fragment_url(tenk.url, s)
    return "", ""


def _downside_drop(src: Sources) -> float | None:
    d = src.data
    down, base = d.case_value("downside"), d.case_value("base")
    return down / base - 1 if down and base else None


def _bank_downside(src: Sources, text: str, yr: str, i: int) -> str:
    """A bank risk through the downside case's provisions (credit) or net interest margin (rates)."""
    d = src.data
    if CREDIT_WORDS.search(text):
        b, dn = d.fc_line("provision", "base"), d.fc_line("provision", "downside")
        if len(b) > i and len(dn) > i and b[i] and dn[i] is not None:
            return (
                f"a credit loss of this kind is what the downside case models: {yr} provisions for credit "
                f"losses {pct(dn[i] / b[i] - 1, 0, sign=True)} against the base case"
            )
    if RATE_WORDS.search(text):
        b, dn = d.fc_line("nim", "base"), d.fc_line("nim", "downside")
        if len(b) > i and len(dn) > i and b[i] is not None and dn[i] is not None:
            return (
                f"the rate side of this risk is what the downside case models: a {yr} net interest margin "
                f"{pts(dn[i] - b[i], 2).replace(' pts', ' points')} against the base case"
            )
    return ""


def _downside(src: Sources, f: Fin, text: str) -> str:
    """How the risk would show in the approved downside case, through the line it acts on: revenue for a
    demand or competition risk, the margin for a cost risk, the value otherwise."""
    d = src.data
    yr = f.fc_years[1] if len(f.fc_years) > 1 else (f.fc_years[0] if f.fc_years else "")
    i = 1 if len(f.fc_years) > 1 else 0
    if f.is_bank:
        bank = _bank_downside(src, text, yr, i)
        if bank:
            return bank
    rev_b, rev_d = d.fc_line("revenue", "base"), d.fc_line("revenue", "downside")
    oi_b, oi_d = d.fc_line("operating_income", "base"), d.fc_line("operating_income", "downside")
    if REVENUE_WORDS.search(text) and len(rev_b) > i and len(rev_d) > i and rev_b[i] and rev_d[i]:
        return (
            f"a demand shortfall of this kind is what the downside case models: {yr} revenue "
            f"{pct(rev_d[i] / rev_b[i] - 1, 1, sign=True)} against the base case"
        )
    if (
        MARGIN_WORDS.search(text)
        and len(oi_b) > i
        and len(oi_d) > i
        and len(rev_b) > i
        and len(rev_d) > i
        and rev_b[i]
        and rev_d[i]
        and oi_b[i] is not None
        and oi_d[i] is not None
    ):
        return (
            f"the cost side of this risk is what the downside case models: a {yr} operating margin "
            f"{pts(oi_d[i] / rev_d[i] - oi_b[i] / rev_b[i]).replace(' pts', ' points')} against the base case"
        )
    down = d.case_value("downside")
    if down is not None:
        return (
            f"not modelled as a separate line; the downside case value of ${down:,.2f} per share is the "
            "reference for its effect"
        )
    return ""
