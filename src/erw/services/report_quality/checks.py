"""The checks a rubric can name (``"check": "<name>"`` in a rubric file), and what they read.

Every check is computed from the run's real data: the Stage 6 draft (sections, fields, claims, exhibits),
the approved Stage 1-5 payloads it was built on, and optional run context (Street data, earlier reports).
A check returns pass, partial or fail with what it found and one specific fix, or "na" with the reason
when it does not apply to this company (a single-segment company has no segment analysis to write; a
bank has no free-cash-flow chart).

What these checks can judge: whether something is present, complete and consistent. They read section
titles, word counts, key words, counts and fields. They cannot judge whether an argument is right or
well made; rubric criteria of that kind are marked ``"judgment": true`` and never get a computed score.

Nothing here names a company, a ticker or a sector: section topics and key words come from
``topics.json`` and the rubric files; what applies is read from the approved stages.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from erw.domain.models import StageId
from erw.services.check_result import FAIL, NA, PARTIAL, PASS, CheckResult

VIEW = StageId.VIEW.key
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’%./-]*")
BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+\S")
PAGE_WORDS = 650  # words on a dense research page (text only)
EXHIBIT_WORDS = 110  # room one column exhibit takes, in words


@dataclass
class Outcome:
    """What a check function returns; :func:`run` turns it into a CheckResult."""

    status: str
    evidence: str = ""
    fix: str = ""
    stage: str = VIEW
    target: str = ""
    reason: str = ""
    # "section:<topic>" on a section check; "needs:<topic>" on a check that fails only because that
    # section is missing or empty (the gap list folds it into the section's own gap)
    group: str = ""


@dataclass
class Ctx:
    """Everything a check may read. ``data`` is the exhibit layer's ReportData (built lazily from the
    payloads when not passed in); ``prior_reports`` the number of earlier completed reports on this
    company (None when unknown); ``external`` results from other check providers, keyed by provider."""

    view: dict[str, Any]
    inherited: dict[str, Any]
    topics: dict[str, dict[str, list[str]]]
    data: Any = None
    prior_reports: int | None = None
    external: dict[str, list[CheckResult]] = field(default_factory=dict)
    _built: list[tuple[int, dict[str, Any], Any]] | None = None

    # ------------------------------------------------------------------ payloads
    def stage(self, sid: StageId) -> dict[str, Any]:
        v = self.inherited.get(sid.key)
        return v if isinstance(v, dict) else {}

    @property
    def brief(self) -> dict[str, Any]:
        return self.stage(StageId.BRIEF)

    @property
    def business(self) -> dict[str, Any]:
        return self.stage(StageId.BUSINESS)

    @property
    def forecast(self) -> dict[str, Any]:
        return self.stage(StageId.FORECAST)

    @property
    def valuation(self) -> dict[str, Any]:
        return self.stage(StageId.VALUATION)

    @property
    def d(self) -> Any:
        if self.data is None:
            from erw.exhibits.data import gather  # late: the exhibit layer imports plotly

            self.data = gather(self.inherited, self.view)
        return self.data

    # ------------------------------------------------------------------ report text
    @property
    def sections(self) -> list[dict[str, Any]]:
        return [s for s in self.view.get("sections") or [] if isinstance(s, dict)]

    def of_topic(self, topic: str) -> list[dict[str, Any]]:
        """Sections whose title matches a topic (``"a|b"`` = either topic)."""
        out = []
        for s in self.sections:
            title = norm(str(s.get("title", "")))
            if any(_title_matches(title, self.topics.get(t) or {}) for t in topic.split("|")):
                out.append(s)
        return out

    def text(self, topic: str = "") -> str:
        """Body text of a topic's sections (all sections when ``topic`` is empty)."""
        secs = self.of_topic(topic) if topic else self.sections
        return "\n\n".join(body(s) for s in secs)

    def exhibits(self) -> list[tuple[int, dict[str, Any], Any]]:
        """(number, exhibit, Built) for every exhibit in the report, in reading order."""
        if self._built is None:
            from erw.exhibits import report as exr

            d = self.d
            key = exr.data_key(d)
            self._built = [(n, e, exr.built(d, e, key)) for n, e in exr.ordered(self.view)]
        return self._built

    def topic_label(self, topic: str) -> str:
        first = topic.split("|")[0]
        return str(((self.topics.get(first) or {}).get("label") or [first.replace("_", " ")])[0])

    def suggested_title(self, topic: str) -> str:
        first = topic.split("|")[0]
        return str(((self.topics.get(first) or {}).get("title") or [self.topic_label(topic).capitalize()])[0])


def body(section: dict[str, Any]) -> str:
    """A section's text without placeholders (TODO lines, "TODO: your conclusion" prompts): a skeleton
    is not content."""
    from erw.domain.stages.stage6_templates import substantive

    return substantive(str(section.get("body") or ""))


def norm(text: str) -> str:
    return " ".join(text.lower().replace("&", "and").split())


def _title_matches(title: str, spec: dict[str, list[str]]) -> bool:
    if any(k in title for k in spec.get("not") or []):
        return False
    return any(k in title for k in spec.get("any") or [])


def words(text: str) -> int:
    """Words of prose: Markdown table rows and exhibit tags are not counted."""
    lines = [ln for ln in (text or "").splitlines() if not ln.lstrip().startswith("|")]
    return len(WORD.findall(re.sub(r"\[\[ex_[0-9a-z]+\]\]", " ", "\n".join(lines))))


def mentions(text: str, keywords: list[str]) -> bool:
    """True when any key word occurs as a word start ("margin" finds "margins"); key words of up to
    four letters ("roe", "tam", "ceo") must be whole words."""
    low = text.lower()
    return any(
        re.search(r"(?<![a-z])" + re.escape(k.lower()) + (r"(?![a-z])" if len(k.strip()) <= 4 else ""), low)
        for k in keywords
    )


def _items(value: Any) -> list[str]:
    out = []
    for v in value or []:
        t = str(v.get("event", "") if isinstance(v, dict) else v).strip()
        if t:
            out.append(t)
    return out


def _own_history_bands(val: dict[str, Any]) -> list[str]:
    """The multiples Stage 5 supports with the company's own trading history: the bands it charts, or the
    history the target multiple itself was taken from."""
    bands = [k for k, v in (val.get("multiple_bands") or {}).items() if v]
    pt = val.get("price_target") or {}
    if not bands and (pt.get("multiple_source") or {}).get("kind") == "own_history":
        bands = [str(pt.get("label") or pt.get("method") or "the target multiple")]
    return bands


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# ------------------------------------------------------------------ what applies to this company
def _methods(c: Ctx) -> dict[str, str]:
    """Valuation method family -> label, for every method the approved Stage 5 values the shares with."""
    out: dict[str, str] = {}
    val = c.valuation

    def add(name: Any, label: Any = "") -> None:
        key = str(name or "").strip().lower()
        if not key:
            return
        fam = "dcf" if key.startswith("dcf") else key
        out.setdefault(fam, str(label or key).replace("_", " "))

    for m in val.get("methods") or []:
        if isinstance(m, dict) and isinstance(m.get("value_per_share"), (int, float)):
            add(m.get("method"))
    for r in val.get("football_field") or []:
        if isinstance(r, dict) and r.get("kind") == "method":
            add(r.get("method") or r.get("label"), r.get("label"))
    add((val.get("price_target") or {}).get("method"))
    return out


INTRINSIC = ("dcf", "ddm", "residual_income", "nav", "sotp", "dividend")


def _has_multiple(c: Ctx) -> bool:
    return any(not m.startswith(INTRINSIC) for m in _methods(c))


def _applies(c: Ctx, cond: str) -> str:
    """ "" when the condition holds, else the reason the check does not apply to this company."""
    if cond == "multi_segment":
        if not c.stage(StageId.HISTORY).get("facts"):
            return "No approved Stage 3 history yet, so the revenue split is not known."
        if not c.d.axes():
            return (
                "The approved Stage 3 history has no revenue split by segment, product or geography, so "
                "segment analysis is left out. If the company does report segments, approve them in "
                "Stage 3 and this criterion returns."
            )
    elif cond == "non_financial":
        if c.d.financial:
            return (
                "Balance-sheet business (bank, insurer or similar): gross margin, free cash flow and "
                "enterprise-value measures do not apply."
            )
    elif cond == "has_dcf":
        if _methods(c) and "dcf" not in _methods(c):
            return "No DCF among the approved Stage 5 methods, so a discount-rate build does not apply."
    elif cond == "has_multiple":
        if _methods(c) and not _has_multiple(c):
            return "No multiple-based method among the approved Stage 5 methods."
    elif cond == "has_prior_report":
        if not c.prior_reports:
            return (
                "First report on this company in the workbench: there are no earlier estimates to "
                "show changes against."
            )
    elif cond == "has_key_questions":
        if not [q for q in c.brief.get("key_questions") or [] if str((q or {}).get("question", "")).strip()]:
            return "The Stage 1 brief has no key questions."
    elif cond in ("sell_side", "buy_side"):
        if str(c.brief.get("framing") or "buy_side") != cond:
            return f"Applies to {cond.replace('_', '-')} framing only (Stage 1 brief)."
    return ""


# ------------------------------------------------------------------ checks: sections and text
def section(c: Ctx, p: dict[str, Any]) -> Outcome:
    """A section on a topic exists and has enough prose (``min_words``)."""
    topic = str(p["topic"])
    need = int(p.get("min_words", 80))
    label = c.topic_label(topic)
    secs = c.of_topic(topic)
    group = f"section:{topic.split('|')[0]}"
    if not secs:
        title = c.suggested_title(topic)
        return Outcome(
            FAIL,
            f"No section on {label}.",
            f"Add a section titled “{title}”.{_material(p)}",
            target=f"add-section:{title}",
            group=group,
        )
    n = sum(words(body(s)) for s in secs)
    names = ", ".join(f"“{s.get('title', '')}”" for s in secs[:3])
    first = str(secs[0].get("id") or "")
    if n == 0:
        return Outcome(FAIL, f"{names} is empty.", f"Write {names}.{_material(p)}", target=first, group=group)
    if n < need:
        return Outcome(
            PARTIAL,
            f"{names}: {_plural(n, 'word')}; this rubric expects at least {need}.",
            f"Develop {names} (about {need - n} more words).{_material(p)}",
            target=first,
            group=group,
        )
    return Outcome(PASS, f"{names}: {n} words.", group=group)


def _material(p: dict[str, Any]) -> str:
    return f" {p['material']}" if p.get("material") else ""


def covers(c: Ctx, p: dict[str, Any]) -> Outcome:
    """The topic's sections mention each of the named points (key words; presence, not quality)."""
    topic = str(p.get("topic") or "")
    groups: dict[str, list[str]] = p["groups"]
    text = c.text(topic)
    label = c.topic_label(topic) if topic else "the report"
    if not text.strip():
        return Outcome(
            FAIL,
            f"No text on {label} yet.",
            f"Write the section on {label} first.",
            target=_first(c, topic),
            group=f"needs:{topic.split('|')[0]}",
        )
    found = [g for g, kws in groups.items() if mentions(text, kws)]
    missing = [g for g in groups if g not in found]
    need = int(p.get("min", len(groups)))
    secs = c.of_topic(topic) if topic else c.sections
    target = str(secs[0].get("id") or "") if secs else ""
    ev = f"Mentions {', '.join(found) or 'none of the points'}." + (
        f" Not found: {', '.join(missing)}." if missing else ""
    )
    if len(found) >= need:
        return Outcome(PASS, ev)
    fix = f"Cover {', '.join(missing)} in the section on {label}."
    return Outcome(PARTIAL if found else FAIL, ev, fix, target=target)


def _first(c: Ctx, topic: str) -> str:
    """Where to send the analyst for a topic: its first section, else "add a section"."""
    secs = c.of_topic(topic) if topic else c.sections
    if secs:
        return str(secs[0].get("id") or "")
    return f"add-section:{c.suggested_title(topic)}" if topic else "sections"


def bullets(c: Ctx, p: dict[str, Any]) -> Outcome:
    """The topic's sections set out their points as a list (``min`` bullet or numbered lines)."""
    topic = str(p["topic"])
    need = int(p.get("min", 3))
    secs = c.of_topic(topic)
    n = sum(1 for ln in c.text(topic).splitlines() if BULLET.match(ln))
    label = c.topic_label(topic)
    target = str(secs[0].get("id") or "") if secs else f"add-section:{c.suggested_title(topic)}"
    if n >= need:
        return Outcome(PASS, f"{n} bullet points in the section on {label}.")
    return Outcome(
        PARTIAL if n else FAIL,
        f"{_plural(n, 'bullet point')} in the section on {label}; readers expect at least {need}.",
        f"Set the thesis out as {need} or more bullet points (one line each, starting with “- ”).",
        target=target,
    )


def length(c: Ctx, p: dict[str, Any]) -> Outcome:
    """Estimated length of the body against a page range (text words plus room for exhibits)."""
    lo, hi = float(p.get("min_pages", 0)), float(p.get("max_pages", 0))
    n = words(c.text())
    ex = len(c.view.get("exhibits") or [])
    pages = (n + ex * EXHIBIT_WORDS) / PAGE_WORDS
    ev = f"About {pages:.1f} pages ({n:,} words, {_plural(ex, 'exhibit')}); estimated, not measured."
    if hi and pages > hi:
        return Outcome(
            PARTIAL, ev, f"Cut to {hi:g} pages or move detail to an appendix section.", target="sections"
        )
    if lo and pages < lo:
        status = PARTIAL if pages >= lo / 2 else FAIL
        return Outcome(status, ev, f"The format runs {lo:g} to {hi:g} pages: develop the thin sections.")
    return Outcome(PASS, ev)


# ------------------------------------------------------------------ checks: the view fields
def front_page(c: Ctx, p: dict[str, Any]) -> Outcome:
    """The recommendation, target, current price and upside the front page states (the PDF front page
    prints them from the report fields and the approved Stage 5 share price)."""
    want = list(p.get("items") or ["rating", "target", "price", "upside"])
    v = c.view
    price = c.d.price
    target = v.get("price_target")
    have = {
        "rating": bool(str(v.get("rating_or_conviction") or "").strip()),
        "target": isinstance(target, (int, float)),
        "price": bool(price),
        "upside": bool(price) and isinstance(target, (int, float)),
        "date": bool(str(c.brief.get("as_of_date") or "").strip()),
        "range": len([x for x in v.get("fair_value_range") or [] if isinstance(x, (int, float))]) == 2,
        "position": bool(str(v.get("position_size") or "").strip()),
    }
    names = {
        "rating": "recommendation",
        "target": "price target",
        "price": "current share price",
        "upside": "upside to the target",
        "date": "price date",
        "range": "value range",
        "position": "position size",
    }
    missing = [k for k in want if not have.get(k)]
    found = [names[k] for k in want if have.get(k)]
    ev = f"Front page states: {', '.join(found) or 'nothing yet'}."
    if have["upside"] and price:
        ev += f" Target ${float(target):,.2f} vs ${price:,.2f} ({float(target) / price - 1:+.0%})."  # type: ignore[arg-type]
    if not missing:
        return Outcome(PASS, ev)
    in_stage5 = [k for k in missing if k in ("price", "upside") and have["target"]]
    if in_stage5 and len(in_stage5) == len(missing):
        return Outcome(
            PARTIAL,
            ev,
            "No share price in the approved Stage 5 valuation, so the upside cannot be shown: enter "
            "the share price in Stage 5.",
            stage=StageId.VALUATION.key,
        )
    fix = f"Fill in the {', '.join(names[k] for k in missing if k not in ('price', 'upside', 'date'))}"
    if fix.endswith("the "):
        fix = "Set the as-of date in the Stage 1 brief"
        return Outcome(PARTIAL, ev, fix + ".", stage=StageId.BRIEF.key)
    return Outcome(PARTIAL if found else FAIL, ev, fix + " on the “View & fields” tab.", target="fields")


def fields(c: Ctx, p: dict[str, Any]) -> Outcome:
    """Named report fields are filled (``keys``: field -> label; list fields need ``min`` items)."""
    keys: dict[str, str] = p["keys"]
    need = int(p.get("min", 1))
    missing: list[str] = []
    found: list[str] = []
    for key, label in keys.items():
        v = c.view.get(key)
        ok = len(_items(v)) >= need if isinstance(v, list) else bool(str(v or "").strip())
        (found if ok else missing).append(label)
    ev = f"Filled: {', '.join(found) or 'none'}." + (f" Empty: {', '.join(missing)}." if missing else "")
    if not missing:
        return Outcome(PASS, ev)
    more = f" (at least {need} each)" if need > 1 else ""
    return Outcome(
        PARTIAL if found else FAIL,
        ev,
        f"Fill in {', '.join(missing)}{more} on the “View & fields” tab.",
        target="fields",
    )


def risks(c: Ctx, p: dict[str, Any]) -> Outcome:
    """At least ``min`` risks listed in the report's risk field."""
    need = int(p.get("min", 3))
    n = len(_items(c.view.get("risks")))
    if n >= need:
        return Outcome(PASS, f"{n} risks listed.")
    return Outcome(
        PARTIAL if n else FAIL,
        f"{_plural(n, 'risk')} listed; this rubric expects at least {need}.",
        f"List {need - n} more company-specific risk{'s' if need - n > 1 else ''} (View & fields, Risks).",
        target="fields",
    )


def risks_rated(c: Ctx, p: dict[str, Any]) -> Outcome:
    """Every listed risk has a probability and an impact (the risk matrix exhibit's ratings)."""
    from erw.exhibits.catalog import risk_ratings

    listed = _items(c.view.get("risks"))
    if not listed:
        return Outcome(
            FAIL, "No risks listed yet.", "List the risks first (View & fields, Risks).", target="fields"
        )
    rated: list[tuple[str, int, int]] = []
    for e in c.view.get("exhibits") or []:
        if isinstance(e, dict) and e.get("chart") == "risk_matrix":
            rated += risk_ratings(str(e.get("settings") or ""))
    names = {norm(r[0]) for r in rated}
    done = [r for r in listed if norm(r) in names or any(norm(r)[:25] and norm(r)[:25] in n for n in names)]
    n = max(len(done), min(len(rated), len(listed)))
    ev = f"{n} of {len(listed)} risks rated for probability and impact."
    if n >= len(listed):
        return Outcome(PASS, ev)
    has = any(isinstance(e, dict) and e.get("chart") == "risk_matrix" for e in c.view.get("exhibits") or [])
    return Outcome(
        PARTIAL if n else FAIL,
        ev,
        (
            "In the “Risk matrix” exhibit's settings, rate each risk"
            if has
            else "Add the “Risk matrix” exhibit and rate each risk in its settings"
        )
        + ": one line per risk as “risk | probability 1-5 | impact 1-5”.",
        target="exhibits",
    )


def risks_mitigated(c: Ctx, p: dict[str, Any]) -> Outcome:
    """The risk section says what offsets each risk (counts mitigation words against the risk count)."""
    kws = list(
        p.get("keywords") or ["mitigat", "offset", "hedg", "partly protected", "cushion", "limits the"]
    )
    listed = _items(c.view.get("risks"))
    text = c.text("risks").lower()
    secs = c.of_topic("risks")
    target = str(secs[0].get("id") or "") if secs else "add-section:Investment risks"
    if not text.strip():
        return Outcome(
            FAIL, "No risk section text yet.", "Write the risk section.", target=target, group="needs:risks"
        )
    hits = sum(len(re.findall(r"(?<![a-z])" + re.escape(k), text)) for k in kws)
    need = max(1, len(listed))
    ev = f"{_plural(hits, 'mention')} of a mitigant in the risk section for {_plural(len(listed), 'risk')}."
    if hits >= need:
        return Outcome(PASS, ev)
    return Outcome(
        PARTIAL if hits else FAIL,
        ev,
        "For each risk, add one sentence starting “Mitigation:” saying what limits it.",
        target=target,
    )


def catalysts(c: Ctx, p: dict[str, Any]) -> Outcome:
    """At least ``min`` catalysts; with ``dated`` every one needs a date."""
    need = int(p.get("min", 2))
    cats = [
        x for x in c.view.get("catalysts") or [] if isinstance(x, dict) and str(x.get("event", "")).strip()
    ]
    dated = [x for x in cats if str(x.get("date") or "").strip()]
    if p.get("dated"):
        if not cats:
            return Outcome(
                FAIL, "No catalysts listed.", "List the catalysts as “event | date”.", target="fields"
            )
        ev = f"{len(dated)} of {_plural(len(cats), 'catalyst')} dated."
        if len(dated) == len(cats):
            return Outcome(PASS, ev)
        undated = ", ".join(f"“{str(x['event'])[:40]}”" for x in cats if x not in dated)
        return Outcome(
            PARTIAL if dated else FAIL,
            ev,
            f"Add a date (or quarter) to {undated}: “event | YYYY-MM-DD”.",
            target="fields",
        )
    if len(cats) >= need:
        return Outcome(PASS, f"{len(cats)} catalysts listed.")
    return Outcome(
        PARTIAL if cats else FAIL,
        f"{_plural(len(cats), 'catalyst')} listed; this rubric expects at least {need}.",
        f"List {need - len(cats)} more (View & fields, Catalysts: “event | date”).",
        target="fields",
    )


def key_questions(c: Ctx, p: dict[str, Any]) -> Outcome:
    """Every key question of the Stage 1 brief has an answer in the report."""
    from erw.domain.stages.stage6_view import norm_question

    qs = [str((q or {}).get("question", "")).strip() for q in c.brief.get("key_questions") or []]
    qs = [q for q in qs if q]
    answered = {
        norm_question(a.get("question", ""))
        for a in c.view.get("key_question_answers") or []
        if isinstance(a, dict) and str(a.get("answer") or "").strip()
    }
    n = sum(norm_question(q) in answered for q in qs)
    ev = f"{n} of {_plural(len(qs), 'key question')} answered."
    if n == len(qs):
        return Outcome(PASS, ev)
    return Outcome(
        PARTIAL if n else FAIL,
        ev,
        "Answer the open questions on the “Key questions” tab.",
        target="questions",
    )


def disclaimer(c: Ctx, p: dict[str, Any]) -> Outcome:
    if str(c.view.get("disclaimer") or "").strip():
        return Outcome(PASS, "Disclaimer present.")
    return Outcome(FAIL, "No disclaimer.", "Fill in the disclaimer (View & fields).", target="fields")


# ------------------------------------------------------------------ checks: claims
def claims(c: Ctx, p: dict[str, Any]) -> Outcome:
    """``what: "evidence"``: every tagged claim has a type and evidence. ``what: "coverage"``: the share
    of written sections with at least one tagged claim (``min_share``)."""
    cl = [x for x in c.view.get("claims") or [] if isinstance(x, dict)]
    if p.get("what") == "coverage":
        written = [s for s in c.sections if words(str(s.get("body") or "")) >= 30]
        if not written:
            return Outcome(FAIL, "No written sections yet.", "Write the report sections first.")
        tagged = [s for s in written if any(x.get("section_id") == s.get("id") for x in cl)]
        share = len(tagged) / len(written)
        need = float(p.get("min_share", 0.6))
        ev = f"{len(tagged)} of {len(written)} written sections have a tagged claim with its evidence."
        if share >= need:
            return Outcome(PASS, ev)
        bare = next(s for s in written if s not in tagged)
        return Outcome(
            PARTIAL if tagged else FAIL,
            ev,
            f"Tag the main factual sentence of “{bare.get('title', '')}” and pick its evidence "
            "(Write tab, “Tag a claim”).",
            target=str(bare.get("id") or ""),
        )
    if not cl:
        return Outcome(
            FAIL,
            "No claims tagged, so no statement in the report is tied to evidence.",
            "Tag the key factual sentences and pick their evidence (Write tab, “Tag a claim”).",
            target="claims",
        )
    bad = [
        x
        for x in cl
        if x.get("claim_type") == "ai_generated"
        or (x.get("claim_type") != "analyst_judgment" and not (x.get("evidence_ids") or x.get("object_refs")))
    ]
    ev = f"{len(cl) - len(bad)} of {_plural(len(cl), 'claim')} typed and supported by evidence."
    if not bad:
        return Outcome(PASS, ev)
    return Outcome(
        PARTIAL if len(bad) < len(cl) else FAIL,
        ev,
        f"Give evidence or a claim type to: “{str(bad[0].get('text', ''))[:60]}” (Claims tab).",
        target="claims",
    )


# ------------------------------------------------------------------ checks: exhibits
def exhibits(c: Ctx, p: dict[str, Any]) -> Outcome:
    """``what``: "count" (``min``, ``partial_min``), "sourced" (every exhibit draws and has a source line),
    "referenced" (share of exhibits the text refers to by its tag, ``min_share``)."""
    what = str(p.get("what") or "count")
    ex = c.exhibits()
    if what == "count":
        need, part = int(p.get("min", 8)), int(p.get("partial_min", max(1, int(p.get("min", 8)) // 2)))
        n = len(ex)
        ev = f"{_plural(n, 'exhibit')} in the report; this rubric expects at least {need}."
        if n >= need:
            return Outcome(PASS, f"{n} exhibits in the report.")
        return Outcome(
            PARTIAL if n >= part else FAIL,
            ev,
            "Add exhibits from the suggestions on the Exhibits tab (“Add the suggested set”).",
            target="exhibits",
        )
    if not ex:
        return Outcome(
            FAIL, "No exhibits in the report.", "Add exhibits on the Exhibits tab.", target="exhibits"
        )
    if what == "sourced":
        broken = [n for n, _e, b in ex if b.missing]
        bare = [n for n, _e, b in ex if not b.missing and not str(b.source or "").strip()]
        ok = len(ex) - len(broken) - len(bare)
        ev = f"{ok} of {_plural(len(ex), 'exhibit')} drawn with a source line."
        if not broken and not bare:
            return Outcome(PASS, ev)
        parts = []
        if broken:
            parts.append(
                f"Exhibit {', '.join(map(str, broken))} cannot be drawn: fix its settings or remove it"
            )
        if bare:
            parts.append(f"Exhibit {', '.join(map(str, bare))} has no source: name it in the caption")
        return Outcome(PARTIAL if ok else FAIL, ev, "; ".join(parts) + ".", target="exhibits")
    # referenced
    text = c.text()
    cited = [n for n, e, _b in ex if f"[[{e['id']}]]" in text]
    share = len(cited) / len(ex)
    need_share = float(p.get("min_share", 0.5))
    ev = f"The text refers to {len(cited)} of {_plural(len(ex), 'exhibit')} by number."
    if share >= need_share:
        return Outcome(PASS, ev)
    first = next((n, e) for n, e, _b in ex if n not in cited)
    return Outcome(
        PARTIAL if cited else FAIL,
        ev,
        f"Refer to the exhibits where the text uses them, e.g. paste [[{first[1]['id']}]] "
        f"(prints “Exhibit {first[0]}”) into its section.",
        target="exhibits",
    )


def exhibit(c: Ctx, p: dict[str, Any]) -> Outcome:
    """One of the named charts (``charts``: keys or key prefixes ending in ``_``) is in the report.
    When none can be drawn for this run: "na" with the chart's own reason (``unavailable: "na"``), or a
    fail whose fix is ``unavailable_fix`` (data the analyst can add). ``text_any`` + ``text_topic``:
    key words that earn a partial when the text covers the point without an exhibit."""
    from erw.exhibits import catalog

    wanted = [str(k) for k in p["charts"]]
    label = str(p.get("label") or "exhibit")

    def hit(key: str) -> bool:
        return any(key == w or (w.endswith("_") and key.startswith(w)) for w in wanted)

    placed = [(n, e, b) for n, e, b in c.exhibits() if hit(str(e.get("chart")))]
    good = [n for n, _e, b in placed if not b.missing]
    if good:
        return Outcome(PASS, f"Exhibit {', '.join(map(str, good))}: {label}.")
    if placed:  # in the report, but it cannot be drawn as it stands
        n, _e, b = placed[0]
        return Outcome(
            PARTIAL,
            f"Exhibit {n} ({label}) is in the report but cannot be drawn.",
            f"Exhibit {n}: {str(b.missing).rstrip('.')}.",
            target="exhibits",
        )
    offered = [ch for ch, _why in catalog.available(c.d) if hit(ch.key)]
    in_text = bool(p.get("text_any")) and mentions(
        c.text(str(p.get("text_topic") or "")), list(p["text_any"])
    )
    if offered:
        name = offered[0].name
        return Outcome(
            PARTIAL if in_text else FAIL,
            f"No {label} in the report"
            + (" (the text mentions it, without the numbers side by side)." if in_text else "."),
            f"Add the “{name}” exhibit (Exhibits tab, suggestions).",
            target="exhibits",
        )
    defs = [d for k, d in catalog.CATALOG.items() if hit(k)]
    needs = "; or ".join(d.needs for d in defs) if defs else label
    if str(p.get("unavailable") or "na") == "na":
        return Outcome(NA, reason=f"No {label} can be drawn for this company ({needs}).")
    stage = str(p.get("unavailable_stage") or VIEW)
    return Outcome(
        PARTIAL if in_text else FAIL,
        f"No {label}, and the run has no data for one ({needs}).",
        str(p.get("unavailable_fix") or f"Add the data for it: {needs}."),
        stage=stage,
        target="documents" if stage != VIEW else "exhibits",
    )


# ------------------------------------------------------------------ checks: approved stages
def stage5(c: Ctx, p: dict[str, Any]) -> Outcome:
    """What the approved Stage 5 valuation contains (``what``): "methods" (``min`` distinct methods),
    "sensitivity", "scenarios" (``min`` valued cases), "discount_rate" (``min`` sourced inputs),
    "multiple_support" (peer set of ``min`` names or the stock's own multiple history), "reverse_dcf"."""
    what = str(p["what"])
    val = c.valuation
    stage = StageId.VALUATION.key
    if not val:
        return Outcome(FAIL, "No approved Stage 5 valuation.", "Complete and approve Stage 5.", stage=stage)
    if what == "methods":
        need = int(p.get("min", 2))
        ms = _methods(c)
        ev = f"{_plural(len(ms), 'valuation method')}: {', '.join(ms.values()) or 'none'}."
        if len(ms) >= need:
            return Outcome(PASS, ev)
        return Outcome(
            PARTIAL if ms else FAIL,
            ev,
            f"Add {'a second' if need == 2 else 'another'} valuation method in Stage 5 as a cross-check "
            "(one that fits this business) and re-approve.",
            stage=stage,
        )
    if what == "sensitivity":
        grids = [
            k for k, v in (val.get("sensitivities") or {}).items() if isinstance(v, dict) and v.get("grid")
        ]
        if grids:
            return Outcome(PASS, f"{_plural(len(grids), 'sensitivity grid')} in Stage 5.")
        return Outcome(
            FAIL,
            "No sensitivity analysis in Stage 5.",
            "Calculate the sensitivity grid in Stage 5.",
            stage=stage,
        )
    if what == "scenarios":
        need = int(p.get("min", 3))
        cases = [k for k in ("base", "upside", "downside") if c.d.case_value(k) is not None]
        named = [k for k, v in (val.get("scenarios") or {}).items() if isinstance(v, dict) and v]
        n = max(len(cases), len(named))
        ev = f"{_plural(n, 'valued case')} ({', '.join(cases or named) or 'none'})."
        if n >= need:
            return Outcome(PASS, ev)
        return Outcome(
            PARTIAL if n else FAIL,
            ev,
            "Value the upside and downside cases as well as the base case (Stage 4 cases, then Stage 5).",
            stage=stage,
        )
    if what == "discount_rate":
        need = int(p.get("min", 3))
        build = {
            k: v
            for k, v in (val.get("wacc_build") or {}).items()
            if isinstance(v, dict) and k != "share_price"
        }
        sourced = [k for k, v in build.items() if str(v.get("source") or "").strip()]
        ev = f"{len(sourced)} of {_plural(len(build), 'discount-rate input')} with a stated source."
        if len(sourced) >= need and len(sourced) == len(build):
            return Outcome(PASS, ev)
        return Outcome(
            PARTIAL if sourced else FAIL,
            ev,
            "Give every discount-rate input its source in Stage 5 (risk-free rate, beta, risk premium).",
            stage=stage,
        )
    if what == "multiple_support":
        need = int(p.get("min", 3))
        comps = val.get("comps") or {}
        peers = [r for r in comps.get("rows") or [] if isinstance(r, dict)] or [
            r for r in (val.get("inputs") or {}).get("peers") or [] if isinstance(r, dict)
        ]
        bands = _own_history_bands(val)
        ev = f"{_plural(len(peers), 'peer')} in the Stage 5 comparison" + (
            f"; own multiple history for {', '.join(bands)}." if bands else "; no multiple history."
        )
        if len(peers) >= need or bands:
            return Outcome(PASS, ev)
        reason = str(c.business.get("peer_set_reason") or "").strip()
        return Outcome(
            PARTIAL if peers else FAIL,
            ev + (f" Stage 2 says why public peers are few: {reason[:120]}" if reason else ""),
            f"Not enough public peers for a peer set of {need}: support the target multiple with the "
            "stock's own multiple range in Stage 5 (import its multiple history)."
            if reason
            else f"Support the target multiple in Stage 5: a peer set of at least {need} companies, or "
            "the stock's own multiple range.",
            stage=stage,
        )
    if what == "reverse_dcf":
        if (val.get("reverse_dcf") or {}).get("implied_growth_path"):
            return Outcome(PASS, "Stage 5 shows what the share price implies (reverse DCF).")
        return Outcome(
            FAIL, "No market-implied view in Stage 5.", "Run the reverse DCF in Stage 5.", stage=stage
        )
    return Outcome(NA, reason=f"Unknown Stage 5 check “{what}”.")


def history(c: Ctx, p: dict[str, Any]) -> Outcome:
    """The approved Stage 3 history covers at least ``min_years`` fiscal years."""
    need = int(p.get("min_years", 3))
    n = len(c.d.fy_ends)
    stage = StageId.HISTORY.key
    if n >= need:
        return Outcome(PASS, f"{n} fiscal years of approved history.")
    return Outcome(
        PARTIAL if n else FAIL,
        f"{_plural(n, 'fiscal year')} of approved history; this rubric expects at least {need}.",
        f"Approve at least {need} fiscal years of reported results in Stage 3.",
        stage=stage,
    )


def forecast(c: Ctx, p: dict[str, Any]) -> Outcome:
    """The approved Stage 4 forecast covers at least ``min_years`` estimate years."""
    need = int(p.get("min_years", 2))
    n = len(c.d.fc_periods("base")) if c.d.statement("base") else 0
    stage = StageId.FORECAST.key
    if n >= need:
        return Outcome(PASS, f"{n} forecast years in the approved base case.")
    return Outcome(
        PARTIAL if n else FAIL,
        f"{_plural(n, 'forecast year')} in the approved base case; this rubric expects at least {need}.",
        f"Forecast at least {need} years in Stage 4 and approve.",
        stage=stage,
    )


def peers(c: Ctx, p: dict[str, Any]) -> Outcome:
    """Stage 2 names at least ``min`` peers, and the report's text or a peer exhibit uses them. A named
    competitor with no public data (a private company) counts: the report can still compare the company
    with it in words. With fewer than ``min`` and a stated reason, the criterion does not apply."""
    need = int(p.get("min", 3))
    ps = [
        x
        for x in c.business.get("peers") or []
        if isinstance(x, dict) and (str(x.get("ticker") or "").strip() or str(x.get("name") or "").strip())
    ]
    public = sum(1 for x in ps if str(x.get("ticker") or "").strip() and x.get("listed", True) is not False)
    stage = StageId.BUSINESS.key
    if len(ps) < need:
        reason = str(c.business.get("peer_set_reason") or "").strip()
        if reason:
            return Outcome(NA, reason=f"Stage 2 states why the peer set is small: {reason[:120]}")
        return Outcome(
            PARTIAL if ps else FAIL,
            f"{_plural(len(ps), 'peer')} in the approved Stage 2 ({public} public); this rubric expects "
            f"at least {need}.",
            f"Name at least {need} competitors in Stage 2 (private ones count), or state there why there "
            "are fewer.",
            stage=stage,
        )
    text = c.text()
    named = [x for x in ps if _names(x, text)]
    shown = any(str(e.get("chart", "")).startswith("comps") for _n, e, b in c.exhibits() if not b.missing)
    ev = f"{len(ps)} peers in Stage 2; the report names {len(named)}" + (
        " and has a peer comparison exhibit." if shown else "; no peer comparison exhibit."
    )
    if shown or len(named) >= min(need, len(ps)):
        return Outcome(PASS, ev)
    return Outcome(
        PARTIAL if named else FAIL,
        ev,
        "Compare the company with its Stage 2 peers in the text, or add the peer comparison exhibit.",
        target="exhibits",
    )


def _names(peer: dict[str, Any], text: str) -> bool:
    ticker, name = str(peer.get("ticker") or "").strip(), str(peer.get("name") or "").strip()
    if ticker and re.search(r"(?<![A-Za-z])" + re.escape(ticker) + r"(?![A-Za-z])", text):
        return True
    return bool(name) and name.split()[0].lower() in text.lower() and len(name.split()[0]) > 3


def kpis(c: Ctx, p: dict[str, Any]) -> Outcome:
    """The KPIs chosen for this company in Stage 2 are reported with their numbers: in a KPI or
    revenue-build exhibit, or in a table in the text (``min_share`` of them). Naming them in prose
    alone earns a partial. Not applicable when Stage 2 names none."""
    names = [str(k.get("name") or "").strip() for k in c.business.get("kpis") or [] if isinstance(k, dict)]
    names = [n for n in names if n]
    if not names:
        return Outcome(NA, reason="The approved Stage 2 names no KPIs for this company.")
    shown = [
        n
        for n, e, b in c.exhibits()
        if not b.missing and str(e.get("chart", "")).startswith(("kpi", "revenue_build"))
    ]
    text = c.text()
    tables = "\n".join(ln for ln in text.splitlines() if ln.lstrip().startswith("|"))
    tabled = [n for n in names if _kpi_named(n, tables)]
    named = [n for n in names if _kpi_named(n, text)]
    need = float(p.get("min_share", 0.5))
    if shown:
        return Outcome(PASS, f"Exhibit {', '.join(map(str, shown))} reports the company's KPIs.")
    ev = (
        f"Of the {len(names)} KPIs chosen in Stage 2, {len(tabled)} are in a table and {len(named)} are "
        "named in the text; no KPI exhibit."
    )
    if len(tabled) / len(names) >= need:
        return Outcome(PASS, ev)
    missing = [n for n in names if n not in tabled][:4]
    return Outcome(
        PARTIAL if named else FAIL,
        ev,
        "Show the KPIs this company is judged on with their history and your estimates, in a KPI "
        f"exhibit or a table: {', '.join(missing)}.",
        target=_first(c, "estimates|financials"),
    )


def _kpi_named(name: str, text: str) -> bool:
    """A KPI is named when its full name, or its abbreviation (an upper-case word of the name, or the
    part in brackets), occurs in the text."""
    plain = re.sub(r"\(.*?\)", " ", name).strip()
    if plain and plain.lower() in text.lower():
        return True
    short = re.findall(r"\(([^)]{2,12})\)", name) + [w for w in plain.split() if w.isupper() and len(w) >= 2]
    return any(re.search(r"(?<![A-Za-z])" + re.escape(s) + r"(?![A-Za-z])", text) for s in short)


def stage2(c: Ctx, p: dict[str, Any]) -> Outcome:
    """Named parts of the approved Stage 2 are filled (``keys``: field -> label)."""
    from erw.domain.stages.stage2_business import esg_summary

    keys: dict[str, str] = p["keys"]
    # the material ESG factors and governance notes may be typed by the analyst or come from the
    # accepted ESG and governance facts (esg_items)
    biz = {**c.business, **{k: v for k, v in esg_summary(c.business).items() if v and not c.business.get(k)}}
    stage = StageId.BUSINESS.key
    found = [label for k, label in keys.items() if biz.get(k)]
    missing = [label for k, label in keys.items() if not biz.get(k)]
    ev = f"Stage 2 has: {', '.join(found) or 'none of these'}." + (
        f" Missing: {', '.join(missing)}." if missing else ""
    )
    if not missing:
        return Outcome(PASS, ev)
    return Outcome(
        PARTIAL if found else FAIL, ev, f"Record {', '.join(missing)} in Stage 2 and re-approve.", stage=stage
    )


def estimate_changes(c: Ctx, p: dict[str, Any]) -> Outcome:
    """The estimates section says what changed since the last report (only when there is one)."""
    need = int(p.get("min_words", 40))
    kws = [
        "previous",
        "prior",
        "was ",
        "from ",
        "raise",
        "cut",
        "lower",
        "increase",
        "revis",
        "unchanged",
        "old",
    ]
    secs = c.of_topic("estimates")
    text = c.text("estimates")
    target = str(secs[0].get("id") or "") if secs else "add-section:Estimates and changes"
    if words(text) >= need and mentions(text, kws):
        return Outcome(PASS, "The estimates section describes changes since the last report.")
    return Outcome(
        PARTIAL if words(text) else FAIL,
        f"{_plural(c.prior_reports or 0, 'earlier report')} on this company; the estimates section "
        "does not say what changed.",
        "Add old versus new revenue, margin and EPS estimates and the reason for each change.",
        target=target,
    )


# ------------------------------------------------------------------ checks: other providers
def consistency(c: Ctx, p: dict[str, Any]) -> list[CheckResult] | Outcome:
    """The report agrees with the approved model. Results come from the report-versus-model checks when
    that provider is installed (``external["consistency"]``); otherwise from the editor's own check of
    per-share dollar amounts against the approved valuation."""
    ext = c.external.get("consistency")
    if ext is not None:
        return ext or [
            CheckResult("consistency.none", PASS, "Report agrees with the model", "No disagreements found.")
        ]
    from erw.services import report_doc as rd

    if not c.valuation:
        return Outcome(
            FAIL,
            "No approved Stage 5 valuation to check the text against.",
            "Approve Stage 5.",
            stage=StageId.VALUATION.key,
        )
    bad = rd.number_mismatches(c.view, c.valuation, c.forecast)  # type: ignore[attr-defined,unused-ignore]
    if not bad:
        return Outcome(PASS, "Every per-share value in the text matches an approved Stage 5 figure.")
    title, amount = bad[0]
    sec = next((s for s in c.sections if s.get("title") == title), {})
    return Outcome(
        PARTIAL if len(bad) < 3 else FAIL,
        f"{_plural(len(bad), 'per-share amount')} in the text match no approved Stage 5 value.",
        f"${amount:,.2f} in “{title}” matches no approved value: correct it or re-approve Stage 5.",
        target=str(sec.get("id") or "sections"),
    )


def contradictions(c: Ctx, p: dict[str, Any]) -> list[CheckResult] | Outcome:
    """The report's statements agree with each other (erw.services.report_consistency)."""
    ext = c.external.get("contradictions")
    if ext:
        return ext
    return Outcome(NA, "The report has no statements to compare with each other yet.")


CHECKS: dict[str, Callable[[Ctx, dict[str, Any]], Any]] = {
    f.__name__: f
    for f in (
        section,
        covers,
        bullets,
        length,
        front_page,
        fields,
        risks,
        risks_rated,
        risks_mitigated,
        catalysts,
        key_questions,
        disclaimer,
        claims,
        exhibits,
        exhibit,
        stage5,
        history,
        forecast,
        peers,
        stage2,
        kpis,
        estimate_changes,
        consistency,
        contradictions,
    )
}


def run(c: Ctx, spec: dict[str, Any], cid: str, title: str) -> list[CheckResult]:
    """Run one check entry of a rubric. ``spec``: {"check": name, "applies_if": condition, "title":
    optional, ...parameters}. Never raises: a check that breaks on a malformed payload reports "na"."""
    name = str(spec.get("check") or "")
    label = str(spec.get("title") or title)
    fn = CHECKS.get(name)
    if fn is None:
        return [CheckResult(cid, NA, label, reason=f"Unknown check “{name}” in the rubric file.")]
    for cond in _conditions(spec):
        why = _applies(c, cond)
        if why:
            return [CheckResult(cid, NA, label, reason=why)]
    try:
        out = fn(c, spec)
    except Exception as e:  # noqa: BLE001 - a rubric must never break the editor
        return [CheckResult(cid, NA, label, reason=f"Could not be checked ({type(e).__name__}: {e}).")]
    if isinstance(out, list):
        return out
    return [
        CheckResult(
            cid, out.status, label, out.evidence, out.fix, out.stage, out.target, out.reason, out.group
        )
    ]


def _conditions(spec: dict[str, Any]) -> list[str]:
    cond = spec.get("applies_if")
    return [cond] if isinstance(cond, str) else [str(x) for x in cond or []]


def not_applicable(c: Ctx, spec: dict[str, Any]) -> str:
    """Reason a whole criterion does not apply ("" when it does)."""
    for cond in _conditions(spec):
        why = _applies(c, cond)
        if why:
            return why
    return ""
