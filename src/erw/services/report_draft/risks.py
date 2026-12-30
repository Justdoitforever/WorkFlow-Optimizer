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
    in_case: bool = False  # one of the risks the downside case is built from (erw.engine.shocks)

    @property
    def matrix_line(self) -> str:
        return f"{self.name} | {self.probability} | {self.impact}"


@dataclass
class _Factor:
    headline: str
    body: str
    group: str
    order: int = 0


# a sentence that carries on from the one before it ("All of these outcomes could ...", "Although more
# likely in times of stress, ..."): part of a risk factor's explanation, never its headline
_CONTINUES = re.compile(
    r"^(?:all|any|each|both|either|none|some|many|most|much) of (?:these|those|the foregoing|this|that|them)\b"  # noqa: E501
    r"|^(?:these|those|this|that|such|it|they|there can be|there is no|there are no|although|though|while|"
    r"whereas|however|furthermore|moreover|in addition|additionally|also|further|more broadly|similarly|"
    r"likewise|for example|for instance|as a result|consequently|accordingly|in particular|in that event|"
    r"in such|if so|even if|any such|other|similar|actions by)\b",
    re.I,
)


def _headline(line: str, nxt: str) -> bool:
    """A risk headline: one sentence that starts a new thought (capital letter, no bullet, not carrying on
    from the sentence before), names a possible harm, and is followed by a longer explanation."""
    return (
        50 <= len(line) <= 420
        and line.endswith(".")
        and line[:1].isupper()
        and not _CONTINUES.match(line)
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


_BREAK = {
    "in", "of", "for", "with", "including", "and", "or", "to", "by", "from", "on", "at", "that", "which",
    "as", "such", "if", "when", "where", "while", "because", "through", "into", "across", "among", "not",
}  # fmt: skip
_ADJ = r"\w+(?:ant|ent|ive|al|ous|ful|ic|able|ible|ing|ed)"
_CONSEQUENCE = (
    r"(?:could|may|might|would|can|will) (?:not )?(?:also )?(?:in the future )?(?:be |become |have |cause |"
    r"result |"
    r"lead |adversely|negatively|materially|significantly|harm|affect|impair|disrupt|reduce|increase|"
    r"decrease|subject|expose|limit|damage|suffer|require|trigger|put|make|create|incur|impact|weaken|"
    r"hurt|threaten|negatively)"
)
_HARM = re.compile(r"\b(?:can|will) (?:\w+ )?(?:affect|harm|hurt|reduce|impair|disrupt)\w*\b", re.I)
_CO = "CO"  # the company, wherever the headline names it
# jurisdictions listed before a noun ("federal, state and foreign tax rates"): dropped from a long title
_PLACES = r"(?:federal|state|local|foreign|international|domestic|national|provincial|municipal|regional)"
_GERUND = {"incur": "incurring", "occur": "occurring", "commit": "committing", "permit": "permitting"}
# (pattern, replacement) on a clause whose subject may be the company (CO): what the risk is, as a noun
_PHRASES: tuple[tuple[str, str], ...] = (
    (r"^there (?:is|are|may be|could be) (?:a |an )?(.+)$", r"\1"),
    (r"^changes (?:in|to) or (?:failure|inability) to comply with (.+)$", r"Compliance with changing \1"),
    (r"^CO (?:\w+ ){0,2}?(?:is|are|be) unable to (.+)$", r"Inability to \1"),
    (r"^CO (?:may|could|might|would) not be able to (.+)$", r"Inability to \1"),
    (
        r"^CO (?:may |could |might |would )?(?:does not|do not|did not|not|fails? to|failed to) (.+)$",
        r"Failure to \1",
    ),
    (
        r"^CO (?:may |could |might )?(?:be |is |are )?unsuccessful (?:at |in )?(\w+ing)\b(.*)$",
        r"Failure to \1\2",
    ),
    (r"^CO (?:may |could |might )?(?:be |is |are )?unsuccessful (?:at |in )?(.+)$", r"Failure in \1"),
    (
        r"^(?:CO|(?:\w+ )?business(?:es)?|operations) (?:is|are|may be|could be) (?:highly |heavily |substantially )?"  # noqa: E501
        r"dependent (?:up)?on (.+)$",
        r"Dependence on \1",
    ),
    (r"^CO (?:depends?|relies?) (?:up)?on (.+)$", r"Dependence on \1"),
    (r"^CO (?:is|are) (?:a )?holding company and depends? on (.+)$", r"Dependence on \1"),
    (
        r"^CO receives? (?:a )?(?:\w+ )?(?:amount|portion|share|percentage|majority) of (?:its )?revenue from (.+)$",  # noqa: E501
        r"Dependence on \1",
    ),
    (
        r"^(?:CO|(?:\w+ )?business(?:es)?|operations) (?:faces?|is exposed to|are exposed to|is subject to|are subject to|"  # noqa: E501
        r"has been subject to) (?:the burden and )?(?:\w+ )?risks? (?:associated with|relating to|related to|of|from|"  # noqa: E501
        r"inherent in) (.+)$",
        r"Risks of \1",
    ),
    (r"^CO (?:is|are)(?:, and (?:may|could) (?:\w+ ){0,4}become,)? subject to (.+)$", r"\1"),
    (r"^CO (?:has been|have been|is|are|may become|could become) subject to (.+)$", r"\1"),
    (r"^CO (?:is|are) (?:involved in|party to) (.+)$", r"\1"),
    (r"^CO (?:faces?|participates? in|operates? in|competes? in|confronts?) (.+)$", r"\1"),
    (r"^CO seeks? to (.+)$", r"Plans to \1"),
    (r"^(.+?) exposes? CO to .*$", r"\1"),
    (r"^(.+?) (?:has|have) (?:resulted|may result|could result) in (.+)$", r"\2"),
    (r"^(.+?) (?:is|are|was|were|be|been|become|becomes) (?:damaged|harmed)$", r"Damage to \1"),
    (r"^(.+?) (?:is|are|was|were|be|been|become|becomes) impaired$", r"Impairment of \1"),
    (r"^(.+?) (?:is|are|was|were|be|been) (?:disrupted|interrupted)$", r"Disruption of \1"),
    (r"^(.+?) (?:is|are) (?:vital|critical|important|essential|integral) to\b.*$", r"\1"),
    (r"^(.+?) (?:is|are) (?:a )?(?:\w+ )?part of\b.*$", r"\1"),
    (r"^(.+?) (?:is|are) subject to (.+)$", r"\2"),
    (r"^(.+?) (?:have|has|may) (?:in the past )?fluctuated?\b.*$", r"Fluctuations in \1"),
    (r"^(.+?) (?:fails?|failed) to (.+)$", r"Failure to \2"),
    (r"^(?:issues|matters|uncertaint(?:y|ies)|risks?|developments) (?:relating|related) to (.+)$", r"\1"),
    (r"^CO (?:is|are) able to (.+)$", r"Ability to \1"),
    (
        r"^(?:\w+ ){1,5}(?:has|have|contains?) ((?:\w+ )*?(?:cycles?|exposure|concentration|dependence|requirements))\b.*$",  # noqa: E501
        r"\1",
    ),
)


def _title(headline: str, company: str, names: list[str] | None = None) -> tuple[str, str]:
    """(title, the prepared headline it was cut from). A risk's title in 3 to 7 words, built from its
    headline (a 10-K risk-factor heading or a broker's
    risk sentence) the way a broker names a risk: "Damage to reputation or brands", "Inability to
    maintain sales channels", "Legal risks from civil and governmental proceedings". The headline itself
    stays the risk's description. Rules about how risk factors are worded, nothing about any company."""
    s = _LEAD_IN.sub("", third_person(headline, company).rstrip(". "))
    # one sentence: the first that names a harm ("We seek to expand in existing markets. A new warehouse
    # may draw members away ..." -> the second)
    sents = re.split(r"(?<=[a-z)])\. (?=[A-Z])", s)
    s = next(
        (
            x
            for i, x in enumerate(sents)
            if (_MODAL.search(x) or _HARM.search(x)) and not (i and _CONTINUES.match(x))
        ),
        sents[0],
    )
    s = _acronyms(s)
    s = re.sub(r"\s*\([^()]*\)", "", s)
    s = re.sub(r"\b(\w+) or perceived \1\b", r"\1", s, flags=re.I)
    s = re.sub(r"^(?:over|in|during|since|from time to time|historically)\b[^,]{0,40}, ", "", s, flags=re.I)
    own = [re.sub(r"[\s&,.]+$", "", n) for n in [company, *(names or [])]]
    own += [n.replace(" ", "") for n in own if " " in n]  # "JPMorgan Chase" is also "JPMorganChase"
    for n in sorted({x for x in own if len(x) > 1}, key=len, reverse=True):
        sfx = r"(?:,? (?:&\s*Co\.?|Inc\.?|Corp\.?|Corporation|Company|Ltd\.?|plc))?"
        s = re.sub(rf"\b{re.escape(n)}{sfx}(?:’s|'s|’|')\s+", "", s, flags=re.I)  # its own X -> X
        s = re.sub(rf"\b{re.escape(n)}{sfx}(?![\w’'])", _CO, s, flags=re.I)
    s = re.sub(r"\b(?:the (?:Firm|Company|Bank|Corporation))\b(?:’s|'s)?", _CO, s)
    s = re.sub(r"\b(?:its|their|it’s)\s+", "", s, flags=re.I)
    s = re.sub(r"\b(?:It|it)\b", _CO, s)  # "us" in the filing, "it" in report prose: the company
    s = re.sub(r"\bCO(?:’s|'s)\s+", "", s)
    cands: list[str] = []
    cond = r"^(?:If|Should|Because|In the event that|To the extent that) (.+?)"
    m = re.match(cond + r", (?=CO\b|(?:\w+ ){0,3}?(?:may|could|might|would|will|can)\b)", s) or re.match(
        cond + r", ", s
    )
    if m and re.match(r"^CO (?:is|are|were|becomes?) able to\b", m.group(1)):
        s = s[m.end() :]  # "In the event that we are able to sell X, we may not ...": the risk follows
    elif m:
        cands.append(m.group(1))
    m = re.match(
        r"^(?:actions|efforts|steps) to (?:\w+ly )?(\w+) (.+?),? (?:could|may|might) result in "
        r"(?:\w+ )?costs\b",
        s,
    )
    if m:  # "Actions to protect our IP rights could result in substantial costs"
        cands.append(f"Cost of {_ing(m.group(1))} {m.group(2)}")
    m = re.match(r"^(.+?) exposes? CO to (.+)$", s)
    if m and len(f"{m.group(2)} from {m.group(1)}".split()) <= 7:  # "Counterparty risks from commercial ..."
        first = m.group(1) if m.group(1)[:2].isupper() else m.group(1)[:1].lower() + m.group(1)[1:]
        cands.append(f"{m.group(2)} from {first}")
    m = re.search(r".\bCO (?:may|could|might) not be able to (.+)$", s)
    if m and not s.startswith(
        _CO
    ):  # "Our IP portfolio is a valuable asset and we may not be able to protect it"
        cands.append(f"Inability to {m.group(1)}")
    m = re.search(r"\b(?:could|may|might) (?:\w+ ){0,3}?suffer if (.+)$", s)
    if m:
        cands.append(m.group(1))
    m = re.search(
        r"\b(?:affected|harmed|hurt|impacted|disrupted) (?:\w+ )?by (.+)$|\blosses (?:arising|resulting) "
        r"from (.+)$",
        s,
    )
    if m:
        cands.append(m.group(1) or m.group(2))
    m = re.match(r"^((?:\w+ ){0,3}\w+) (?:may|could|might) (?:be unable|not be able|fail) to (.+)$", s)
    if m and not m.group(1).startswith(_CO):
        what = re.split(r",? or (?:may|could|might)\b", m.group(2))[0]
        cands.append(f"{m.group(1)} failing to {what}")
    parts = re.split(rf",? \b{_CONSEQUENCE}\b", s, maxsplit=1)
    if len(parts) > 1:
        cands.append(parts[0])
    m = re.match(
        r"^((?:[\w-]+ ){0,3}[\w-]+) (?:may|could|might) (?!be\b|not\b|have\b|also\b|\w+ly\b)(\w+) (.+)$", s
    )
    if m and not cands and not m.group(1).startswith(_CO):  # "A new warehouse may draw members away from ..."
        what = re.split(r",? and (?:\w+ly )?(?:affect|harm|hurt|reduce|impair|lower)\w*\b", m.group(3))[0]
        cands.append(f"{m.group(1)} {_ing(m.group(2))} {what}")
    short = ""
    for cand in cands:
        t = _noun_phrase(cand)
        if len(t.split()) >= 3:
            return t, s
        short = short or t
    if short:  # a one- or two-word risk ("Climate change"): what the company is exposed to
        return f"Exposure to {short[0].lower() + short[1:] if not short[:2].isupper() else short}", s
    t = _noun_phrase(re.split(r",? (?:which|and,? if|and,? as a result|and if)\b", s)[0])
    return (t if len(t.split()) >= 3 else ""), s


def _repairs(s: str) -> list[str]:
    """Other titles for a prepared headline (``_title``'s second value), tried when the first is not a
    well-formed noun phrase. Each reads the title off the heading's own grammar; none invents words."""
    out: list[str] = []
    s = re.sub(r"^(?:If|Should|Because|In the event that|To the extent that) ", "", s)
    # "CO may be subject to (risks from) X", "CO is required to comply with X": the thing itself
    m = re.match(
        r"^CO (?:(?:may|could|might|will) (?:also )?be|is|are) (?:subject to|required to comply with|"
        r"exposed to)(?: (?:risks?|liabilit(?:y|ies)|claims) (?:from|related to|relating to|associated with|"
        r"arising from))? (.+)$",
        s,
    )
    if m:
        out.append(_noun_phrase(re.split(r" that (?:could|may|might)\b", m.group(1))[0]))
    # "(Its) success depends in part on X": dependence on X; "Demand for pumps depends on capital
    # spending": demand for pumps dependent on capital spending
    m = re.match(
        r"^(.+?) (?:depends?|relies|rely|is dependent|are dependent)"
        r"(?: \w+ly| in (?:large )?part| to a \w+ extent)? (?:up)?on (.+)$",
        s,
        re.I,
    )
    if m and not re.search(r"\bCO\b", m.group(1)):
        generic = re.match(
            r"^(?:future )?(?:success|growth|business|performance|results|revenue|ability to \w+)$",
            m.group(1),
            re.I,
        )
        out.append(
            _noun_phrase(
                f"Dependence on {m.group(2)}" if generic else f"{m.group(1)} dependent on {m.group(2)}"
            )
        )
    # the subject, when it is not the company: "Sales to larger enterprise customers may involve ..."
    m = re.match(
        r"^((?:[\w’'&/-]+,? ){1,7}?[\w’'&/-]+),? (?:may|could|might|would|will|can|do|does|did|is|are|"
        r"was|were|has|have)\b",
        s,
    )
    if m and not re.search(r"\bCO\b", m.group(1)):
        out.append(_noun_phrase(m.group(1)))
    return [t for t in out if t]


def title(headline: str, company: str, names: list[str] | None = None) -> str:
    """A risk's title in 2 to 7 words, a well-formed noun phrase (``erw.ingest.name_check``), or "" when
    none can be made from the heading: the caller then leaves the risk out and says so. A fragment of the
    heading ("Failure to -scale", "Sales to larger enterprise customers may involve") is never a title."""
    from erw.ingest import name_check

    t, prepared = _title(headline, company, names)
    for cand in [t, *_repairs(prepared)]:
        if cand and name_check.well_formed(cand, "title"):
            return cand
    return ""


def _ing(verb: str) -> str:
    """ "sell" -> "selling", "draw" -> "drawing", "protect" -> "protecting", "incur" -> "incurring"."""
    verb = verb.lower()
    if verb in _GERUND:
        return _GERUND[verb]
    return verb[:-1] + "ing" if verb.endswith("e") and not verb.endswith("ee") else verb + "ing"


def _base(verb: str) -> str:
    """A third-person verb's base form: "does" -> "do", "relies" -> "rely", "faces" -> "face"."""
    v = verb.lower()
    if v in ("does", "goes"):
        return v[:-2]
    if v.endswith("ies") and len(v) > 4:
        return v[:-3] + "y"
    if re.search(r"(?:ss|sh|ch|x|z)es$", v):
        return v[:-2]
    if v.endswith("s") and not v.endswith(("ss", "us", "is")):
        return v[:-1]
    return v


def _infinitive(stem: str) -> str:
    """The verb of a gerund's stem: "innovat" -> "innovate", "implement" -> "implement", "plann" -> "plan"."""
    if len(stem) > 3 and stem[-1] == stem[-2] and stem[-1] not in "lsz":
        return stem[:-1]
    if re.search(r"(?:at|iz|ys|uc|rv|lv|ov|ag|et|ic|ur|ut|it|in|as|os|ud|id)$", stem) and not re.search(
        r"(?:ain|oin|een|it(?<=uit)|ait|eat|oat)$", stem
    ):
        return stem + "e"
    return stem


def _acronyms(s: str) -> str:
    """ "environmental, social or governance (ESG) goals" -> "ESG goals": a spelled-out list followed by its
    acronym is shortened to the acronym (the initials must match)."""

    def one(m: re.Match[str]) -> str:
        acr, words = m.group(2), m.group(1).split()
        heads = [w.strip(",") for w in words if w.strip(",").lower() not in ("and", "or", "of", "the", "&")]
        if len(heads) < len(acr):
            return m.group(0)
        tail = heads[-len(acr) :]
        if "".join(w[0] for w in tail).upper() != acr:
            return m.group(0)
        first = max(i for i, w in enumerate(words) if w.strip(",") == tail[0])
        return " ".join([*words[:first], acr])

    return re.sub(r"((?:[\w-]+,? ){1,8}[\w-]+) \(([A-Z]{2,6})\)", one, s)


def _short_lists(s: str) -> str:
    """A long title's lists, shortened: places before a noun go ("federal, state and foreign tax rates" ->
    "tax rates"), a list of modifiers keeps two ("legislative, judicial, accounting and economic factors" ->
    "legislative, judicial and other factors"), a trailing "and other X" item goes ("laws, rules,
    regulations and other obligations" -> "laws, rules and regulations"), and a title opening with two
    adjectives keeps the second ("Stringent and changing data privacy laws" -> "Changing data privacy
    laws")."""
    s = re.sub(rf"\b{_PLACES}(?:, {_PLACES})*,? (?:and|or) {_PLACES} ", "", s, flags=re.I)
    m = re.search(r"\b([\w-]+), ([\w-]+), (?:[\w-]+, )*(?:[\w-]+,? )?(?:and|or) [\w-]+ (?=([\w-]+))", s)
    if m and m.group(3).lower() not in _BREAK and m.group(3).lower() != "other":
        s = f"{s[: m.start()]}{m.group(1)}, {m.group(2)} and other {s[m.end() :]}"
    t = re.sub(r",? (?:and|or) (?:[\w-]+ (?:and|or) )?other(?: [\w-]+)+$", "", s)
    if t != s and t.count(",") >= 2:
        head, _, last = t.rpartition(", ")
        s = f"{head} and {last}"
    return re.sub(rf"^({_ADJ}) and ({_ADJ}) ", lambda m: m.group(2).capitalize() + " ", s)


def _noun_phrase(clause: str) -> str:
    """A clause as a short noun phrase (at most 7 words), or "" when it cannot be made one."""
    s = clause.strip(" ,;:.")
    s = re.sub(r"\b(?:resulting|arising|stemming) from\b", "from", s)
    s = re.sub(
        r"^(?:any )?(?:actual or perceived|perceived or actual|actual or alleged|real or perceived) ",
        "",
        s,
        flags=re.I,
    )
    full = s
    s = re.sub(r"\s+(?:have|has|had) \w+ed(?: and)?$", "", s)
    s = re.sub(
        r",? (?:including|such as|on which|that|which|whether|as well as|combined with|due to|in response to|"
        r"as a result of|specific to|(?:required|imposed|mandated) by|and (?:some|all|any|many|each|none) of "
        r"(?:these|those|them|which))\b.*$|, (?:impacting|affecting|limiting|"
        r"restricting|reducing)\b.*$",
        "",
        s,
    )
    s = re.sub(r"^(?:any|a|an|the|certain|significant|substantial)\s+", "", s, flags=re.I)
    s = re.sub(r"^(?:any|a|an|the|significant|substantial)\s+", "", s, flags=re.I)
    s = re.sub(r"^(?:a )?(?:number|variety|range|series|portion) of\s+", "", s, flags=re.I)
    s = re.sub(r"\ball or (?:any|part|some) of (?:the )?", "", s)
    s = re.sub(r"\baway from\b", "from", s)
    s = re.sub(r"\bthat (?:targets?|affects?|appl(?:y|ies) to|covers?|restricts?)\b", "on", s)
    s = re.sub(
        r"\b(controls|restrictions|limits|bans|rules) (?:restricting|limiting) (?:CO )?(?:the )?ability to "
        r"(?:sell|export|ship|serve|offer) ",
        r"\1 on ",
        s,
    )
    for pat, rep in _PHRASES:
        if re.search(pat, s, re.I):
            s = re.sub(pat, rep, s, count=1, flags=re.I)
            break
    else:
        m = re.match(r"^CO (?:may |might |could |will )?(?:not )?(\w+) (.+)$", full)
        if m:  # "CO may sell products that ..." -> "Selling products ..."
            verb = m.group(1).lower()
            if verb in ("is", "are", "be", "has", "have", "was", "were", "may", "can", "could", "might"):
                return ""
            if verb in _BREAK or verb in ("the", "a", "an", "its", "their"):
                return ""  # "CO or its providers ...": no verb follows the company
            if not re.match(r"^CO (?:may|might|could|will)\b", full):
                verb = _base(verb)  # "CO does business" -> "Doing business"
            s = f"{_ing(verb).capitalize()} {m.group(2)}"
        elif re.match(r"^CO\b", s):
            return ""
    s = re.sub(
        r"^(Failure to|Inability to) (\w+?)ing\b", lambda m: f"{m.group(1)} {_infinitive(m.group(2))}", s
    )
    s = re.sub(r"^(?:any|a|an|the|certain|significant|substantial)\s+", "", s, flags=re.I)
    s = re.sub(r"\b(?:these|those|such) (?=\w)", "", s)  # they point back at a sentence the title lacks
    s = re.sub(r"\b(?:CO|it) with\b", "", s)  # "provide us with quality merchandise" -> "provide quality ..."
    if re.search(r"\bCO\b", s):
        s = re.sub(r"\s*\bCO\b\s*", " ", s)
    s = re.sub(r"\b(?:a|an) (?:number|variety|range|series|portion) of ", "", s)
    s = re.sub(r"^(?:a )?(?:number|variety|range|series|portion) of\s+", "", s, flags=re.I)
    s = re.sub(r"^(Dependence on) (?:the )?(?:financial )?(?:performance|results|success) of ", r"\1 ", s)
    s = re.sub(r"\s+", " ", s).strip(" ,;:")
    if len(s.split()) > 7:
        s = re.sub(r"\bto (\w+)(?:, \w+)*,? and \w+\b", r"to \1", s)  # "to develop, manage and maintain"
    if len(s.split()) > 7:
        s = _short_lists(s)
    if len(s.split()) > 7:
        first, _, rest = s.partition(" ")
        rest = re.sub(rf"\b{_ADJ} and {_ADJ} (?=\w)", "", rest)  # "relevant and comprehensive digital"
        rest = re.sub(
            r"(?<![\w-])(?:a|an|the|any|these|those|such|certain|significant|substantial|potential|"
            r"[\w-]+(?:ally|ively|ently|antly|ously|fully|ingly|edly|ately)|timely)\b\s*",
            "",
            rest,
        )
        rest = re.sub(r"\b(to|not) (?:and|or) ", r"\1 ", rest)  # "to timely and cost-effectively scale"
        rest = re.sub(
            r"\bto (\w+) or (\w+) (to|with|for|on)\b", r"to \2 \3", rest
        )  # "identify or respond to"
        s = f"{first} {rest}".strip()
    words = s.split()
    if len(words) > 7:  # a list opening the title: its first item ("Security incidents, improper access ...")
        comma = next((j for j in range(7) if words[j].endswith(",")), 0)
        if comma and not words[0].endswith("ing") and not any(w.lower() in _BREAK for w in words[:comma]):
            words = words[: comma + 1]
    if len(words) > 7:
        # cut at the last joining word within seven words, unless that leaves a list hanging ("X, Y");
        # else before the list starts
        cut = next((j for j in range(7, 2, -1) if words[j].lower() in _BREAK), 0)
        if cut and any(w.endswith(",") for w in words[max(0, cut - 2) : cut]):
            cut = 0
        if not cut:
            cut = next((j for j in range(3, 8) if words[j - 1].endswith(",")), 0)
        words = words[:cut] if cut else words[:7]
    while words and (words[-1].lower().strip(",;:") in _BREAK or words[-1].lower() in ("a", "an", "the")):
        words.pop()
    t = " ".join(words).strip(" ,;:")
    if len(words) < len(s.split()) and re.search(r"\bto \w+$", t):
        # the cut fell between a verb and its object ("Failure to expand | and train direct sales force"):
        # keep the first verb with the object, or give up rather than print half a phrase
        m = re.match(r"^(.*\bto \w+) (?:and|or) \w+ (.+)$", s)
        words = f"{m.group(1)} {m.group(2)}".split()[:7] if m else []
        while words and words[-1].lower().strip(",;:") in _BREAK:
            words.pop()
        t = " ".join(words).strip(" ,;:")
        if re.search(r"\bto \w+$", t):
            return ""
    t = re.sub(r"^(?:the|a|an) ", "", t, flags=re.I)
    return t[:1].upper() + t[1:] if t else ""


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
    own = tx.names_of(src.company, src.ticker)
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
    mitigants: set[str] = set()  # 10-K sentences already given as a mitigant: none is said twice
    untitled: list[str] = []
    for fac in sorted(factors, key=rank):
        if len(out) >= limit:
            break
        fw = tx.words_of(fac.headline)
        name = title(fac.headline, src.short, own)
        if not name:
            untitled.append(short_quote(fac.headline, 16))
            continue
        if any(
            len(tx.words_of(r.name) & tx.words_of(name)) >= max(2, len(tx.words_of(name)) - 1) for r in out
        ):
            continue
        backing = _backing(fw, quotes, used)
        used |= {q.text for q in backing}
        url = fragment_url(tenk.url, fac.headline) if tenk else ""
        out.append(_rate(src, f, fac, name, fw, backing, url, words, mitigants))
    if untitled:
        src.notes.append(
            f"{len(untitled)} 10-K risk factor{'s' if len(untitled) > 1 else ''}: no well-formed title "
            "could be made from the heading, so the risk is left out (a fragment is never printed). Add by "
            "hand if material: " + "; ".join(f"“{u}”" for u in untitled[:4])
        )
    # broker risks the 10-K headlines did not cover
    for q in quotes:
        if len(out) >= limit:
            break
        if q.text in used or not BROKER_RISK.search(q.text):
            continue
        used.add(q.text)
        qw = tx.words_of(q.text)
        rest = re.sub(
            r"^.*?(?:risks? (?:include|to [^:]+?)|key risks?|bear case)[:,]?\s*", "", q.text, flags=re.I
        )
        # the broker's own heading ("Slower cloud migration: ...") when it is a title, else one from the text
        head = re.match(r"^([A-Z][\w ,&/'’-]{8,60}?):\s", rest)
        name = head.group(1) if head and 3 <= len(head.group(1).split()) <= 7 else title(rest, src.short, own)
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
    return case_risks(src, f, out, factors)[:limit]


def case_risks(src: Sources, f: Fin, risks: list[Risk], factors: list[_Factor]) -> list[Risk]:
    """The risks the downside case is built from, first and under the same names, then the others.

    Each case risk takes the drafted 10-K or broker risk that names the same thing (the risk's own words in
    the industry library), or the company's risk factor that does, with its description, source and
    mitigation. Without one it is described by its mechanism and says that no filing was matched."""
    from erw.engine import shocks

    rest = list(risks)
    out: list[Risk] = []

    def hits(words: list[str], text: str) -> int:
        return sum(1 for w in words if w.lower() in text.lower())

    for s in shocks.summary(src.data.forecast, "downside"):
        words = list(s["words"])
        match = max(rest, key=lambda r: hits(words, f"{r.name} {r.description}"), default=None)
        if match is not None and hits(words, f"{match.name} {match.description}"):
            rest.remove(match)
            r = match
        else:
            fac = max(factors, key=lambda x: hits(words, x.headline), default=None)
            if fac is not None and hits(words, fac.headline) and src.tenk:
                fw = tx.words_of(fac.headline)
                url = fragment_url(src.tenk.url, fac.headline)
                r = _rate(src, f, fac, s["label"], fw, [], url, _model_words(src))
            else:
                r = Risk(s["label"], str(s["risk"] or s["label"]).rstrip("."), 3, 3, "")
                r.why_rated = "no matching risk factor was found in the documents read"
        r.name, r.in_case = s["label"], True
        r.impact = max(r.impact, 4)
        r.why_rated = "; ".join(x for x in ("the downside case is built on it", r.why_rated) if x)
        r.downside = "the downside case has " + " and ".join(
            f"{e['text']} (size from {e['basis_name']})" for e in s["effects"]
        )
        out.append(r)
    if out:
        for r in rest:  # the case is built on the risks above, not on these
            r.downside = re.sub(
                r"^.*? is what the downside case models: ",
                "the downside case is not built on this risk; for scale, it has ",
                r.downside,
            )
    return [*out, *rest]


def _rate(
    src: Sources,
    f: Fin,
    fac: _Factor,
    name: str,
    fw: set[str],
    backing: list[Quote],
    url: str,
    words: set[str],
    mitigants: set[str] | None = None,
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
    r.mitigation, r.mitigation_source = _mitigation(src, fw, mitigants)
    r.downside = _downside(src, f, fac.headline + " " + fac.body[:400])
    return r


# wording that states a mitigant outright; other MITIGANT words ("reserves", "offset", "insurance") also
# turn up in accounting text, so they need more of the risk's own words around them
_STRONG_MITIGANT = re.compile(
    r"\b(?:diversif\w+|hedg\w+|mitigat\w+|redundan\w+|second sources?|multiple suppliers|backup|"
    r"contingency|long-term (?:contracts?|agreements?)|multi-year (?:contracts?|agreements?))\b",
    re.I,
)


_ACCOUNTING = re.compile(
    r"\b(?:(?:expenses?|costs?|revenues?|income|liabilit(?:y|ies)|assets?) (?:also |primarily |generally )?"
    r"(?:includes?|consists?|comprises?|represents?)|consists? (?:primarily |mainly )?of|"
    r"(?:primarily|mainly|largely) (?:related|due|attributable) to|net cash (?:used|provided)|"
    r"(?:increased|decreased|declined|grew) (?:by )?\$?\d)",
    re.I,
)


def _mitigation(src: Sources, fw: set[str], used: set[str] | None = None) -> tuple[str, str]:
    """A sentence from the 10-K (Item 1 or 7) that names what limits **this** risk, else ("", ""): it
    must share the risk's own words (two with outright mitigant wording, three otherwise) and must not
    already be the mitigant of another risk (``used``). No sentence found is said as such by the caller;
    one sentence is never repeated under several risks (SaaS rehearsal gap 9)."""
    tenk = src.tenk
    if not tenk:
        return "", ""
    used = used if used is not None else set()
    best: tuple[int, str] = (0, "")
    for part in ("business", "mdna"):
        for s in tx.filing_sentences(tenk.parts.get(part, "")):
            if len(s) > 380 or s in used or not MITIGANT.search(s) or tx.boilerplate(s):
                continue
            if _ACCOUNTING.search(s):
                continue  # what a line item includes, or why a cash flow moved: not what limits a risk
            n = len(fw & tx.words_of(s))
            if n < (2 if _STRONG_MITIGANT.search(s) else 3):
                continue
            if n > best[0]:
                best = (n, s)
    if best[0]:
        s = best[1]
        used.add(s)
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
