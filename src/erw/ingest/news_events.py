"""What a filing or a press release is, and how much it matters: the rules behind the news alerts.

Pure functions over text and EDGAR's filing list (no I/O). Nothing here names a company or an industry:

* :data:`EVENTS` is the general table: every event type with its importance and the part of the research
  it touches (:mod:`erw.services.news_suggest` turns that into the suggested update).
* :func:`classify_filing` reads the form type and, for an 8-K, its item numbers (SEC's own
  classification of what the filing reports). The filing's text, when it could be read, only *refines*
  that: an Item 5.02 that names the chief executive or finance chief is an executive change, one about a
  director or a pay plan is a board change; an Item 1.01 about a credit agreement is financing.
  Without the text the item's own meaning stands.
* :func:`classify_release` reads a press-release headline (and its text when read) with the same topic
  rules.
* Industry-specific event types (a trial read-out for a drug company, a traffic release for an airline, a
  rate case for a utility) are in the industry library (``news_events`` on each module) and apply only to
  companies of that industry.
* :func:`insider_filing` and :func:`holder_filing` read the structured Form 4 and Schedule 13D/13G data.

Importance: 4 critical, 3 major, 2 notable, 1 routine. Only 3 and 4 count in the alert badge.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any

CRITICAL, MAJOR, NOTABLE, ROUTINE = 4, 3, 2, 1
MAJOR_FROM = MAJOR
IMPORTANCE_LABEL = {CRITICAL: "Critical", MAJOR: "Major", NOTABLE: "Notable", ROUTINE: "Routine"}

# what an event touches: "update" (the earnings-update flow), a stage number, "mna" (the M&A tab)
Affect = tuple[Any, str]


@dataclass(frozen=True)
class EventType:
    key: str
    label: str
    importance: int
    affects: tuple[Affect, ...] = ()


def _e(key: str, label: str, importance: int, *affects: Affect) -> EventType:
    return EventType(key, label, importance, tuple(affects))


_GOV = (2, "Stage 2 holds the governance read (board, leadership, auditor, holders): check it still stands.")
EVENTS: dict[str, EventType] = {
    e.key: e
    for e in [
        _e(
            "bankruptcy",
            "Bankruptcy or receivership",
            CRITICAL,
            (6, "The view and rating assume a going concern."),
            (5, "Equity value now depends on what the restructuring leaves shareholders."),
        ),
        _e(
            "delisting",
            "Delisting or listing-rule notice",
            CRITICAL,
            (6, "A listing at risk belongs in the view and its risks."),
        ),
        _e(
            "restatement",
            "Earlier financial statements can no longer be relied on",
            CRITICAL,
            (3, "The reported history the model is built on may change."),
            (6, "A restatement is a risk the report must state."),
        ),
        _e(
            "change_of_control",
            "Change in control",
            CRITICAL,
            ("mna", "Model the transaction and what holders receive."),
            (6, "The view has to say what the change of control means for the shares."),
        ),
        _e(
            "tender_offer",
            "Tender offer",
            CRITICAL,
            ("mna", "Compare the offer with your valuation."),
            (5, "An offer price is a market reference for the price target."),
        ),
        _e(
            "results",
            "Results",
            MAJOR,
            (
                "update",
                "New reported figures: add the period, roll the model forward and write the update note.",
            ),
        ),
        _e(
            "guidance",
            "Guidance or outlook",
            MAJOR,
            (4, "Compare the company's new guidance with your forecast drivers."),
        ),
        _e(
            "acquisition",
            "Acquisition or disposal",
            MAJOR,
            ("mna", "Model the deal (price, financing, accretion) in the M&A tab."),
            (4, "Growth and margins change with the business bought or sold."),
        ),
        _e(
            "split",
            "Stock split or stock dividend",
            MAJOR,
            (3, "Per-share history and share counts must be on the new basis."),
            (5, "Share count and price per share in the valuation change with the split."),
        ),
        _e(
            "executive_change",
            "Chief executive or senior officer change",
            MAJOR,
            _GOV,
            (6, "A change at the top is a risk, or a catalyst, the view should name."),
        ),
        _e("board_change", "Director or pay arrangement change", NOTABLE, _GOV),
        _e(
            "auditor_change",
            "Change of auditor",
            MAJOR,
            _GOV,
            (6, "Say in the risks why the auditor changed, if the filing says."),
        ),
        _e(
            "impairment",
            "Material impairment",
            MAJOR,
            (3, "A one-off charge in the reported history, to be kept out of the run-rate."),
            (4, "A smaller asset base changes depreciation and returns in the forecast."),
        ),
        _e(
            "restructuring",
            "Restructuring or exit costs",
            MAJOR,
            (4, "Cost drivers and one-off charges in the forecast."),
            (3, "One-off charges to mark in the reported history."),
        ),
        _e(
            "material_agreement",
            "Material agreement",
            MAJOR,
            (2, "A new or ended material contract can change the business map."),
            (4, "Check whether the agreement changes revenue, cost or financing drivers."),
        ),
        _e(
            "cyber_incident",
            "Material cybersecurity incident",
            MAJOR,
            (6, "A risk the report should state, with any cost the company gives."),
        ),
        _e(
            "annual_report",
            "Annual report (10-K)",
            MAJOR,
            (2, "The 10-K restates the business, segments, risks and competitors: refresh Stage 2."),
            (3, "Audited full-year figures: refresh the reported history."),
        ),
        _e(
            "quarterly_report",
            "Quarterly report (10-Q)",
            MAJOR,
            ("update", "The filed quarter replaces the unaudited release figures."),
        ),
        _e(
            "late_filing",
            "Late-filing notice",
            MAJOR,
            (6, "A report filed late is a warning sign to state in the risks."),
        ),
        _e("proxy", "Proxy statement", MAJOR, _GOV),
        _e(
            "merger_filing",
            "Merger filing",
            MAJOR,
            ("mna", "The filing gives the terms: model the deal in the M&A tab."),
        ),
        _e(
            "insider_trade",
            "Large insider trade",
            MAJOR,
            (6, "Nothing in the model changes. Insider buying or selling can support or question the view."),
        ),
        _e(
            "new_holder",
            "New holder above 5%",
            MAJOR,
            _GOV,
            (6, "A new large holder, above all an activist (13D), belongs in the view."),
        ),
        _e("holder_update", "Large holder changed its stake", ROUTINE, _GOV),
        _e(
            "insider_cluster",
            "Several insiders trading the same way",
            MAJOR,
            (
                6,
                "Nothing in the model changes. Several insiders buying or selling together can support "
                "or question the view.",
            ),
        ),
        _e("financing", "Debt or financing", NOTABLE, (4, "Debt, interest and maturities in the forecast.")),
        _e(
            "equity_issuance",
            "Shares issued",
            NOTABLE,
            (5, "The share count used for value per share."),
        ),
        _e(
            "capital_return",
            "Buyback or dividend",
            NOTABLE,
            (4, "Buybacks and dividends in the forecast's cash use and share count."),
        ),
        _e("legal", "Legal or regulatory matter", NOTABLE, (6, "A risk to state in the report.")),
        _e("vote_results", "Shareholder vote results", ROUTINE, _GOV),
        _e("bylaws", "Charter or bylaw change", ROUTINE),
        _e("results_date", "Date of a results call or event", ROUTINE),
        _e(
            "results_materials",
            "Results presentation or supplement",
            NOTABLE,
            (
                "update",
                "The slides or supplement that go with a results release: read with it in the update.",
            ),
        ),
        _e("disclosure", "Company disclosure", NOTABLE),
        _e("press_release", "Press release", NOTABLE),
        _e("other", "Other filing", ROUTINE),
    ]
}

# ------------------------------------------------------------------ 8-K items (SEC Form 8-K)
ITEM_EVENTS: dict[str, str] = {
    "1.01": "material_agreement",
    "1.02": "material_agreement",
    "1.03": "bankruptcy",
    "1.05": "cyber_incident",
    "2.01": "acquisition",
    "2.02": "results",
    "2.03": "financing",
    "2.04": "financing",
    "2.05": "restructuring",
    "2.06": "impairment",
    "3.01": "delisting",
    "3.02": "equity_issuance",
    "3.03": "bylaws",
    "4.01": "auditor_change",
    "4.02": "restatement",
    "5.01": "change_of_control",
    "5.02": "executive_change",
    "5.03": "bylaws",
    "5.07": "vote_results",
    "7.01": "disclosure",
    "8.01": "disclosure",
}
ITEM_TITLES: dict[str, str] = {
    "1.01": "Entry into a material definitive agreement",
    "1.02": "Termination of a material definitive agreement",
    "1.03": "Bankruptcy or receivership",
    "1.05": "Material cybersecurity incidents",
    "2.01": "Completion of acquisition or disposition of assets",
    "2.02": "Results of operations and financial condition",
    "2.03": "Creation of a direct financial obligation",
    "2.04": "Triggering events that accelerate a financial obligation",
    "2.05": "Costs associated with exit or disposal activities",
    "2.06": "Material impairments",
    "3.01": "Notice of delisting or failure to satisfy a listing rule",
    "3.02": "Unregistered sales of equity securities",
    "3.03": "Material modification to rights of security holders",
    "4.01": "Changes in registrant's certifying accountant",
    "4.02": "Non-reliance on previously issued financial statements",
    "5.01": "Changes in control of registrant",
    "5.02": "Departure or appointment of directors or officers; compensatory arrangements",
    "5.03": "Amendments to articles of incorporation or bylaws; change in fiscal year",
    "5.07": "Submission of matters to a vote of security holders",
    "7.01": "Regulation FD disclosure",
    "8.01": "Other events",
    "9.01": "Financial statements and exhibits",
}

# ------------------------------------------------------------------ other forms
FORM_EVENTS: dict[str, str] = {
    "10-K": "annual_report",
    "10-K/A": "annual_report",
    "10-KT": "annual_report",
    "10-Q": "quarterly_report",
    "10-Q/A": "quarterly_report",
    "NT 10-K": "late_filing",
    "NT 10-Q": "late_filing",
    "DEF 14A": "proxy",
    "DEFM14A": "merger_filing",
    "PREM14A": "merger_filing",
    "S-4": "merger_filing",
    "SC TO-T": "tender_offer",
    "SC TO-I": "tender_offer",
    "SC 14D9": "tender_offer",
    "25": "delisting",
    "25-NSE": "delisting",
    "15-12B": "delisting",
    "15-12G": "delisting",
}
EIGHT_K = ("8-K", "8-K/A")
INSIDER_FORMS = ("4", "4/A")
AMENDED_ANNUAL = ("10-K/A",)


def holder_form(form: str) -> str:
    """ "13D" or "13G" for a beneficial-ownership schedule (old "SC 13D" and new "SCHEDULE 13D" names,
    amendments included), else ""."""
    m = re.fullmatch(r"(?:SC|SCHEDULE) 13([DG])(?:/A)?", form.strip().upper())
    return f"13{m.group(1)}" if m else ""


def is_amendment(form: str) -> bool:
    return form.strip().upper().endswith("/A")


# ------------------------------------------------------------------ topics found in text
@dataclass(frozen=True)
class Topic:
    kind: str
    pattern: re.Pattern[str]
    importance: int = 0  # 0 = the event type's own


def _t(kind: str, pattern: str, importance: int = 0) -> Topic:
    return Topic(kind, re.compile(pattern, re.I), importance)


_OFFICER = (
    r"chief\s+(?:executive|financial|operating)\s+officer|\bCEO\b|\bCFO\b|\bCOO\b|"
    r"principal\s+(?:executive|financial)\s+officer|(?<!vice )president\s+and\s+chief"
)
_CHANGE = (
    r"resign|retire|step(?:s|ped|ping)?\s+down|depart|terminat|appoint|nam(?:ed|es)|succeed|successor|"
    r"transition|elected\s+as|will\s+(?:join|become|serve\s+as)"
)
# Ordered: the first topic found decides the kind. Each needs wording that states the event, not a word
# that merely appears in boilerplate.
TOPICS: tuple[Topic, ...] = (
    _t("bankruptcy", r"\bchapter\s+(?:7|11)\b|voluntary\s+petition|bankruptcy\s+(?:court|code|protection)"),
    _t(
        "restatement",
        r"should\s+no\s+longer\s+be\s+relied\s+upon|non-?reliance\s+on\s+previously|"
        r"restate(?:ment)?\s+(?:of\s+)?(?:its|the|previously)\b[^.]{0,60}financial\s+statements",
    ),
    _t(
        "split",
        r"\b(?:stock|share)\s+split\b|\b\w+-for-\w+\s+(?:forward\s+|reverse\s+)?(?:stock\s+)?split|"
        r"reverse\s+split|stock\s+dividend\s+of\s+\w+\s+(?:additional\s+)?share",
    ),
    _t(
        "acquisition",
        r"\b(?:to|will|has\s+agreed\s+to|agreement\s+to|agreed\s+to)\s+(?:acquire|be\s+acquired|merge|"
        r"divest|sell\s+(?:its|the)\b)|\b(?:completes?|completed|completion\s+of|closes|closed|closing\s+of)"
        r"\s+(?:the\s+|its\s+)?(?:previously\s+announced\s+)?(?:acquisition|merger|sale|divestiture|"
        r"disposition|spin-?off)|agreement\s+and\s+plan\s+of\s+merger|merger\s+agreement|"
        r"definitive\s+agreement\s+to\s+(?:acquire|sell|merge|be\s+acquired)|\bspin-?off\s+of\b",
    ),
    _t(
        "guidance",
        r"\b(?:rais|lower|increas|reduc|updat|revis|reaffirm|reiterat|withdr[ae]w|narrow|initiat|provid|"
        r"issu|cut)\w*\s+(?:its\s+|the\s+|their\s+)?(?:[\w-]+\s+){0,4}(?:guidance|outlook|forecast)\b|"
        r"\b(?:guidance|outlook)\s+(?:for|of)\s+(?:the\s+)?(?:fiscal|full|first|second|third|fourth|"
        r"year|quarter|20\d\d)",
    ),
    _t(
        "results_date",
        r"\b(?:to|will)\s+(?:announce|report|release|host|hold|webcast|present|discuss|participate)\b"
        r"[^.]{0,120}\b(?:results|earnings|conference|investor\s+day|webcast)\b",
    ),
    _t(
        "results_materials",
        r"\b(?:earnings|results)\s+(?:presentation|slides|supplement)\b|"
        r"\b(?:presentation\s+slides|financial\s+supplement|supplemental\s+(?:financial\s+)?information)\b"
        r"[^.]{0,60}\b(?:earnings|results|quarter)\b",
    ),
    _t(
        "results",
        r"\b(?:reports?|reported|announces?|announced|posts?)\s+(?:\w+\s+){0,5}(?:first|second|third|"
        r"fourth|1st|2nd|3rd|4th|full|fiscal|quarter(?:ly)?|year-?end|annual|q[1-4])\b[^.]{0,80}"
        r"(?:results|earnings|revenue)|\b(?:first|second|third|fourth|q[1-4]|full[- ]year|fiscal)\b"
        r"[^.]{0,40}\b(?:financial\s+)?results\b",
    ),
    _t("impairment", r"\b(?:impairment\s+charge|goodwill\s+impairment|material\s+impairment)"),
    _t(
        "restructuring",
        r"\brestructuring\s+(?:plan|program|charge)|workforce\s+reduction|reduction\s+in\s+force|"
        r"\blay(?:ing)?\s*off\b|\blayoffs?\b",
    ),
    _t(
        "executive_change",
        rf"(?:{_OFFICER})[^.]{{0,160}}(?:{_CHANGE})|(?:{_CHANGE})[^.]{{0,160}}(?:{_OFFICER})",
    ),
    _t("auditor_change", r"(?:dismiss|engag|appoint|resign)\w*[^.]{0,80}independent\s+registered\s+public"),
    _t(
        "cyber_incident",
        r"cybersecurity\s+incident|unauthori[sz]ed\s+(?:access|actor|third\s+party)|ransomware|data\s+breach",
    ),
    _t(
        "financing",
        r"credit\s+(?:agreement|facility)|\bindenture\b|senior\s+notes|notes\s+due\s+20\d\d|term\s+loan|"
        r"revolving\s+(?:credit\s+)?facility|\bpric(?:es|ed|ing)\b[^.]{0,60}\b(?:notes|offering|debentures)",
    ),
    _t(
        "capital_return",
        r"(?:share|stock)\s+repurchase|buyback|repurchase\s+(?:program|authori[sz]ation)|"
        r"\bdeclares?\b[^.]{0,60}\bdividend|dividend\s+(?:increase|of\s+\$)",
    ),
    _t(
        "legal",
        r"\bsubpoena|consent\s+order|settlement\s+(?:agreement\s+)?with\s+the|\blawsuit\b|"
        r"class\s+action|\bcomplaint\s+(?:filed|against)|civil\s+investigative\s+demand|"
        r"department\s+of\s+justice|wells\s+notice",
    ),
)
# topics allowed to replace a generic kind (a Regulation FD or "other events" 8-K, a press release)
_GENERIC = {"disclosure", "press_release", "other"}
# topics worth a second tag on a filing whose items already say what it is
_ALSO = {"guidance", "acquisition", "split", "capital_return", "restructuring", "impairment"}


@dataclass
class Event:
    kind: str
    importance: int
    label: str
    tags: list[str] = field(default_factory=list)  # every event type the item touches, the main one first
    industry: dict[str, Any] | None = None  # the industry-library event that matched
    refined: bool = False  # the text changed what the form or item alone said

    @property
    def major(self) -> bool:
        return self.importance >= MAJOR_FROM

    @property
    def affects(self) -> tuple[Affect, ...]:
        if self.industry is not None:
            return tuple(
                (a.get("stage"), str(a.get("why") or "")) for a in self.industry.get("affects") or []
            )
        return EVENTS[self.kind].affects if self.kind in EVENTS else ()


def _event(kind: str, importance: int = 0, **kw: Any) -> Event:
    et = EVENTS.get(kind) or EVENTS["other"]
    return Event(kind=kind, importance=importance or et.importance, label=et.label, tags=[kind], **kw)


def topics_in(text: str) -> list[Topic]:
    """The general topics a text states, in the order of :data:`TOPICS`."""
    return [t for t in TOPICS if t.pattern.search(text or "")]


def industry_events(module_id: str | None) -> list[dict[str, Any]]:
    """The module's own event types (``news_events`` in the industry library): [{key, label, words,
    importance, affects: [{stage, why}]}]. [] for a module without any, or an unknown one."""
    if not module_id:
        return []
    from erw.ingest import industry_library as lib

    for m in lib._raw().get("modules") or []:
        if m.get("id") == module_id:
            return [dict(e) for e in m.get("news_events") or [] if e.get("key") and e.get("words")]
    return []


def industry_match(text: str, module_id: str | None) -> dict[str, Any] | None:
    """The first industry event whose wording the text contains, or None."""
    for e in industry_events(module_id):
        try:
            if re.search("|".join(f"(?:{w})" for w in e["words"]), text or "", re.I):
                return e
        except re.error:
            continue  # a broken pattern in the library matches nothing
    return None


def _industry_event(e: dict[str, Any]) -> Event:
    return Event(
        kind=str(e["key"]),
        importance=int(e.get("importance") or MAJOR),
        label=str(e.get("label") or e["key"]),
        tags=[str(e["key"])],
        industry=e,
        refined=True,
    )


def items_of(items: str) -> list[str]:
    return [x.strip() for x in str(items or "").split(",") if x.strip()]


def classify_filing(form: str, items: str = "", text: str = "", module_id: str | None = None) -> Event | None:
    """What one EDGAR filing is. None for a form the alerts do not follow (a prospectus supplement, an
    S-8, a Form 144): those are counted, not listed. ``text``: the filing's prose when it was read; ""
    leaves the form and items to speak for themselves."""
    form = form.strip().upper()
    if form in EIGHT_K:
        return _classify_8k(items, text, module_id)
    kind = FORM_EVENTS.get(form)
    if kind is None:
        return None
    ev = _event(kind)
    if form in AMENDED_ANNUAL:
        ev.importance = NOTABLE  # usually the Part III information; a restatement comes with an 8-K 4.02
        ev.label = "Amended annual report (10-K/A)"
    return ev


def _classify_8k(items: str, text: str, module_id: str | None) -> Event:
    codes = [c for c in items_of(items) if c != "9.01"]
    kinds = list(dict.fromkeys(ITEM_EVENTS.get(c, "other") for c in codes)) or ["other"]
    best = max(kinds, key=lambda k: (EVENTS[k].importance, -kinds.index(k)))
    ev = _event(best)
    ev.tags = [best] + [k for k in kinds if k != best]
    found = topics_in(text)
    topic_kinds = [t.kind for t in found]
    if best == "executive_change" and text and "executive_change" not in topic_kinds:
        # Item 5.02 also covers directors and pay plans: the text names no senior officer changing
        ev = _event("board_change", refined=True)
        ev.tags = ["board_change"] + [k for k in kinds if k != best]
    elif best == "material_agreement" and "financing" in topic_kinds and "acquisition" not in topic_kinds:
        ev = _event("financing", refined=True)
        ev.tags = ["financing"] + [k for k in kinds if k != best]
    if ev.kind in _GENERIC:
        ind = industry_match(text, module_id)
        if ind is not None:
            out = _industry_event(ind)
            out.tags += [k for k in ev.tags if k not in out.tags]
            return out
        if found:
            first = found[0]
            new = _event(first.kind, first.importance, refined=True)
            new.tags = [first.kind] + [k for k in ev.tags if k != first.kind]
            ev = new
    # a results release that also gives guidance, a disclosure that also announces a buyback ...
    for k in topic_kinds:
        if k in _ALSO and k not in ev.tags:
            ev.tags.append(k)
    return ev


def classify_release(headline: str, text: str = "", module_id: str | None = None) -> Event:
    """What a press release is, from its headline (and its opening text when read). A release the rules
    do not recognise stays a plain "press release": notable, not counted as major."""
    head = f"{headline}. {text[:1500]}" if text else headline
    ind = industry_match(headline, module_id)
    if ind is not None:
        return _industry_event(ind)
    found = topics_in(headline) or topics_in(head)
    if not found:
        return _event("press_release")
    first = found[0]
    ev = _event(first.kind, first.importance)
    ev.tags = list(dict.fromkeys(t.kind for t in found))
    return ev


# ------------------------------------------------------------------ Form 4 (insider trades)
# An insider trade is "large" relative to the company. Thresholds are a share of the company's market
# value (the trade's own price times the shares outstanding on the cover of the latest 10-K or 10-Q),
# between a floor and a cap; with no share count, the floor applies and the item says so.
BUY_FLOOR_USD = 100_000.0  # an officer's or director's open-market purchase
BUY_CAP_USD = 1_000_000.0
BUY_SHARE = 0.00001  # 0.001% of market value
SELL_FLOOR_USD = 1_000_000.0  # a sale, or a purchase by a holder who is not an officer or director
SELL_CAP_USD = 25_000_000.0
SELL_SHARE = 0.0001  # 0.01% of market value
SELL_HOLDING_SHARE = 0.5  # ... or a sale of half of what the insider held
CLUSTER_BUY_USD = 25_000.0  # the smallest purchase that counts towards a cluster (and is listed at all)
CLUSTER_MIN = 3  # insiders trading the same way ...
CLUSTER_DAYS = 14  # ... within this many days
LARGE_STAKE_CHANGE = 2.0  # points of the class: an amended 13D/13G that moves this much is major
BUY_MAJOR_USD, SELL_MAJOR_USD = BUY_FLOOR_USD, SELL_FLOOR_USD  # the fixed thresholds, as floors


def insider_thresholds(market_value: float | None) -> tuple[float, float]:
    """(purchase threshold, sale threshold) in dollars for a company of this market value."""
    if not market_value or market_value <= 0:
        return BUY_FLOOR_USD, SELL_FLOOR_USD
    return (
        min(max(BUY_SHARE * market_value, BUY_FLOOR_USD), BUY_CAP_USD),
        min(max(SELL_SHARE * market_value, SELL_FLOOR_USD), SELL_CAP_USD),
    )


@dataclass
class InsiderFiling:
    issuer_cik: str
    owner: str
    role: str
    bought_usd: float = 0.0
    sold_usd: float = 0.0
    bought_shares: float = 0.0
    sold_shares: float = 0.0
    first: str = ""  # first and last transaction date
    last: str = ""
    held_after: float | None = None
    plan: bool = False  # the filing says the trades were made under a Rule 10b5-1 plan
    other_codes: list[str] = field(default_factory=list)  # grants, exercises, tax withholding ...
    insider: bool = False  # an officer or a director (a 10% owner alone is an investor)
    exercise_sale: bool = False  # every sale was on a day options were exercised, for no more shares
    price: float = 0.0  # the last open-market price in the form

    @property
    def open_market(self) -> bool:
        return self.bought_usd > 0 or self.sold_usd > 0

    @property
    def buying(self) -> bool:
        return self.bought_usd >= self.sold_usd

    @property
    def sold_share(self) -> float | None:
        """The share of the insider's holding that was sold (None when the form gives no holding)."""
        if self.held_after is None or self.sold_shares <= 0:
            return None
        return self.sold_shares / (self.sold_shares + self.held_after)

    @property
    def planned(self) -> bool:
        """A sale that says nothing about the insider's view: scheduled in advance, or made to cover an
        option exercise."""
        return self.sold_usd > 0 and (self.plan or self.exercise_sale)

    @property
    def listed(self) -> bool:
        """Worth a line under the routine switch (smaller trades are only counted)."""
        return self.bought_usd >= CLUSTER_BUY_USD or self.sold_usd >= SELL_FLOOR_USD

    def rank(self, market_value: float | None = None) -> int:
        """MAJOR, NOTABLE or ROUTINE for a company of this market value (None: not known)."""
        buy_at, sell_at = insider_thresholds(market_value)
        if self.buying and self.bought_usd > 0:
            if self.bought_usd >= (buy_at if self.insider else sell_at):
                return MAJOR
            return NOTABLE if self.bought_usd >= BUY_FLOOR_USD else ROUTINE
        if self.sold_usd >= SELL_FLOOR_USD and not self.planned:
            half = self.sold_share is not None and self.sold_share >= SELL_HOLDING_SHARE
            return MAJOR if self.sold_usd >= sell_at or half else NOTABLE
        return ROUTINE

    @property
    def importance(self) -> int:
        return self.rank(None)


def _tag(xml: str, name: str) -> str:
    # the value may be followed by a footnote reference before the closing tag
    m = re.search(rf"<{name}>\s*(?:<value>)?\s*([^<]*?)\s*<", xml, re.S)
    return html.unescape(m.group(1)).strip() if m else ""


def _num(s: str) -> float | None:
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


def insider_filing(xml: str) -> InsiderFiling | None:
    """A Form 4's ownership XML: who, in what role, and the open-market purchases (code P) and sales
    (code S) of non-derivative securities. None when the document is not ownership XML."""
    if "<ownershipDocument" not in xml:
        return None
    cik = re.sub(r"\D", "", _tag(xml, "issuerCik")).zfill(10)
    owners = [html.unescape(o) for o in re.findall(r"<rptOwnerName>\s*([^<]+?)\s*</rptOwnerName>", xml)]
    roles = []
    if _tag(xml, "isOfficer") in ("1", "true"):
        roles.append(_tag(xml, "officerTitle") or "officer")
    if _tag(xml, "isDirector") in ("1", "true"):
        roles.append("director")
    if _tag(xml, "isTenPercentOwner") in ("1", "true"):
        roles.append("10% owner")
    out = InsiderFiling(
        issuer_cik=cik,
        owner=" and ".join(dict.fromkeys(o.title() if o.isupper() else o for o in owners[:3])),
        role=", ".join(roles),
        plan=_tag(xml, "aff10b5One") in ("1", "true"),
        insider=_tag(xml, "isOfficer") in ("1", "true") or _tag(xml, "isDirector") in ("1", "true"),
    )
    dates: list[str] = []
    exercised: dict[str, float] = {}  # shares received from option exercises (code M), by day
    sold_on: dict[str, float] = {}
    for block in re.findall(r"<nonDerivativeTransaction>(.*?)</nonDerivativeTransaction>", xml, re.S):
        code = _tag(block, "transactionCode")
        shares = _num(_tag(block, "transactionShares"))
        price = _num(_tag(block, "transactionPricePerShare"))
        after = _num(_tag(block, "sharesOwnedFollowingTransaction"))
        when = _tag(block, "transactionDate")
        if after is not None:
            out.held_after = after
        if code in ("P", "S") and shares and price:
            if code == "P":
                out.bought_usd += shares * price
                out.bought_shares += shares
            else:
                out.sold_usd += shares * price
                out.sold_shares += shares
                sold_on[when] = sold_on.get(when, 0.0) + shares
            out.price = price
            if when:
                dates.append(when)
        else:
            if code == "M" and shares:
                exercised[when] = exercised.get(when, 0.0) + shares
            if code and code not in out.other_codes:
                out.other_codes.append(code)
    if dates:
        out.first, out.last = min(dates), max(dates)
    out.exercise_sale = bool(sold_on) and all(
        exercised.get(day, 0.0) >= n * 0.999 for day, n in sold_on.items()
    )
    return out


def money(v: float) -> str:
    if abs(v) >= 1e12:
        return f"${v / 1e12:,.2f} trillion"
    if abs(v) >= 1e9:
        return f"${v / 1e9:,.2f} billion"
    if abs(v) >= 1e6:
        return f"${v / 1e6:,.1f} million"
    return f"${v:,.0f}"


def insider_headline(f: InsiderFiling) -> str:
    who = f.owner or "An insider"
    role = f" ({f.role})" if f.role else ""
    parts = []
    if f.bought_usd:
        parts.append(f"bought {f.bought_shares:,.0f} shares for {money(f.bought_usd)}")
    if f.sold_usd:
        parts.append(f"sold {f.sold_shares:,.0f} shares for {money(f.sold_usd)}")
    how = ""
    if f.sold_usd and f.plan:
        how = " under a 10b5-1 plan"
    elif f.sold_usd and f.exercise_sale:
        how = " on exercising options"
    return f"{who}{role} {' and '.join(parts)}{how}"


def insider_lines(f: InsiderFiling) -> list[str]:
    """The filing's own data in sentences (nothing beyond what the form states)."""
    out = []
    span = f.first if f.first == f.last else f"{f.first} to {f.last}"
    if f.bought_usd:
        avg = f.bought_usd / f.bought_shares
        out.append(
            f"Open-market purchases of {f.bought_shares:,.0f} shares at an average ${avg:,.2f} "
            f"({money(f.bought_usd)}), {span}."
        )
    if f.sold_usd:
        avg = f.sold_usd / f.sold_shares
        out.append(
            f"Open-market sales of {f.sold_shares:,.0f} shares at an average ${avg:,.2f} "
            f"({money(f.sold_usd)}), {span}."
        )
    if f.held_after is not None:
        out.append(f"Shares held after the last reported transaction: {f.held_after:,.0f}.")
    if f.sold_share is not None:
        out.append(f"The sales were {f.sold_share:.0%} of the shares held before them.")
    if f.exercise_sale:
        out.append("Every sale was made on a day options were exercised, for no more shares than exercised.")
    out.append(
        "The form says the trades were made under a Rule 10b5-1 trading plan (set up in advance)."
        if f.plan
        else "The form does not mark the trades as made under a Rule 10b5-1 plan."
    )
    return out


@dataclass
class Trade:
    """One insider's listed trade, as the cluster rule needs it."""

    key: str  # the item it came from
    owner: str
    date: str  # YYYY-MM-DD
    buying: bool
    usd: float


def clusters(trades: list[Trade]) -> list[list[Trade]]:
    """Groups of :data:`CLUSTER_MIN` or more different insiders trading the same way within
    :data:`CLUSTER_DAYS` days, earliest first; a trade belongs to one group."""
    from datetime import date as _date

    out: list[list[Trade]] = []
    for buying in (True, False):
        side = sorted((t for t in trades if t.buying == buying and t.date), key=lambda t: (t.date, t.key))
        i = 0
        while i < len(side):
            start = _date.fromisoformat(side[i].date)
            group = [t for t in side[i:] if (_date.fromisoformat(t.date) - start).days <= CLUSTER_DAYS]
            if len({t.owner.casefold() for t in group}) >= CLUSTER_MIN:
                out.append(group)
                i += len(group)
            else:
                i += 1
    return out


# ------------------------------------------------------------------ Schedule 13D / 13G (5% holders)
@dataclass
class HolderFiling:
    issuer_cik: str
    holders: list[str]
    percent: float | None = None
    shares: float | None = None
    event_date: str = ""
    rule: str = ""  # "b", "c" or "d": the paragraph of Rule 13d-1 a Schedule 13G says it is filed under
    person_types: list[str] = field(default_factory=list)  # IA, HC, IN, CO ... as the filing gives them
    filer_cik: str = ""

    @property
    def institution(self) -> bool:
        """Filed under Rule 13d-1(b): a bank, adviser, fund or their parent holding the shares in the
        ordinary course of business, without the purpose of changing control (what index and other
        asset managers file under)."""
        return self.rule == "b"


def holder_filing(xml: str) -> HolderFiling | None:
    """A Schedule 13D or 13G filed as structured data: the issuer, the reporting persons and the largest
    stake reported. None when the document is not one (older filings are plain HTML)."""
    if "<edgarSubmission" not in xml or "<issuerCik>" not in xml.replace("<issuerCIK>", "<issuerCik>"):
        return None
    xml = xml.replace("issuerCIK>", "issuerCik>")
    cik = re.sub(r"\D", "", _tag(xml, "issuerCik")).zfill(10)
    names = list(
        dict.fromkeys(html.unescape(n).strip() for n in re.findall(r"<reportingPersonName>([^<]+)<", xml))
    )
    pcts = [p for p in (_num(x) for x in re.findall(r"<(?:classPercent|percentOfClass)>([^<]+)<", xml)) if p]
    shares = [
        s
        for s in (
            _num(x)
            for x in re.findall(
                r"<(?:reportingPersonBeneficiallyOwnedAggregateNumberOfShares|aggregateAmountOwned)>([^<]+)<",
                xml,
            )
        )
        if s
    ]
    when = _tag(xml, "eventDateRequiresFilingThisStatement") or _tag(xml, "dateOfEvent")
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", when)
    return HolderFiling(
        issuer_cik=cik,
        holders=names,
        percent=max(pcts) if pcts else None,
        shares=max(shares) if shares else None,
        event_date=f"{m.group(3)}-{m.group(1)}-{m.group(2)}" if m else when,
        rule=_rule(xml),
        person_types=list(
            dict.fromkeys(
                t.strip().upper()
                for t in re.findall(r"<(?:typeOfReportingPerson|typeOfPersonFiling)>([^<]+)<", xml)
            )
        ),
        filer_cik=re.sub(r"\D", "", _tag(xml, "cik")).zfill(10) if _tag(xml, "cik") else "",
    )


def _rule(xml: str) -> str:
    found = set(re.findall(r"Rule\s+13d-1\(([bcd])\)", xml, re.I))
    return found.pop().lower() if len(found) == 1 else ""


_SUBJECT = re.compile(
    r'companyName">\s*(?P<name>.*?)\s*\((?P<role>Subject|Filed by|Issuer|Reporting)\)'
    r".*?CIK.*?(?P<cik>\d{10})",
    re.S | re.I,
)


def index_parties(index_html: str) -> dict[str, list[tuple[str, str]]]:
    """A filing index page's parties: role ("subject", "filed by") -> [(name, cik)]."""
    out: dict[str, list[tuple[str, str]]] = {}
    for m in _SUBJECT.finditer(index_html):
        name = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group("name"))).strip()
        out.setdefault(m.group("role").lower(), []).append((name, m.group("cik")))
    return out


__all__ = [
    "CRITICAL",
    "EVENTS",
    "IMPORTANCE_LABEL",
    "ITEM_EVENTS",
    "ITEM_TITLES",
    "MAJOR",
    "MAJOR_FROM",
    "NOTABLE",
    "ROUTINE",
    "Event",
    "EventType",
    "HolderFiling",
    "InsiderFiling",
    "Trade",
    "classify_filing",
    "classify_release",
    "clusters",
    "holder_filing",
    "holder_form",
    "index_parties",
    "industry_events",
    "industry_match",
    "insider_filing",
    "insider_headline",
    "insider_lines",
    "insider_thresholds",
    "is_amendment",
    "items_of",
    "money",
    "topics_in",
]
