"""Stage 6 consistency checks: the report against the approved model, and against itself.

Six groups, all rule-based (no AI model), all computed from the run's own data:

* ``numbers``: every number with a unit in the report text and tables is matched to the approved
  Stage 3-5 figures (erw.services.report_numbers). A number that contradicts the model is an error with
  both values, its place in the text and, where it is safe, a one-click replacement. A number that
  cannot be matched is "unverified", not an error.
* ``consistency``: price target, share price and upside agree wherever they appear and
  upside = target / price - 1; the target field agrees with Stage 5; scenario values and probabilities
  match Stage 5 and sum to 100%; the rating agrees with the text (and with the template's rating bands,
  when a template defines any); fiscal periods are labelled one way.
* ``contradictions``: the report's statements against each other, text, tables and exhibits together
  (erw.services.report_consistency): one measure with two values, "not reported" next to a figure, a verb
  its own numbers do not support, a table row that is not the sum of its parts.
* ``claims``: every claim has evidence, the evidence still exists and is the approved version, the claim
  type fits what is cited, and no claim is still AI-generated.
* ``exhibits``: references point to exhibits that exist; each exhibit has data, a title and a source;
  exhibits whose data changed since the report was drafted are flagged.
* ``freshness``: upstream stages re-approved since the draft (what changed, which sections quote it),
  and the price and consensus as-of dates.

Levels: ``error`` blocks Stage 6 approval (:func:`blocking` feeds ``ViewStage.context_issues``, the
stage's one approval rule); ``warning`` and ``unverified`` never block. Checks that need the database
(document store, stage versions, Street dates, exhibit data) run only with a :class:`Context`; without
one they are skipped, and checks that do not apply to a company are skipped silently.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from erw.domain.models import ClaimType, StageId
from erw.services import figures
from erw.services import report_consistency as co
from erw.services import report_numbers as rn
from erw.services import scorecard as sc
from erw.services.bounded import Bounded

ERROR, WARNING, UNVERIFIED, PASS = "error", "warning", "unverified", "pass"
GROUPS = {
    "numbers": "Numbers match the model",
    "consistency": "Internal consistency",
    "contradictions": "The report agrees with itself",
    "figures": "Figures that follow the approved stages",
    "claims": "Claims and evidence",
    "exhibits": "Exhibits",
    "freshness": "Freshness",
}
PRICE_MAX_AGE_DAYS = 7
CONSENSUS_MAX_AGE_DAYS = 90
TEXT_FIELDS = {
    "report_title": "Report title",
    "market_view": "Market view",
    "variant_view": "Variant view",
    "position_size": "Position size",
    "premortem": "Pre-mortem",
}
LIST_FIELDS = {"risks": "Risks", "thesis_breaks": "Thesis breaks", "kpis_to_monitor": "KPIs to monitor"}


@dataclass
class Item:
    id: str  # stable code: "numbers.mismatch", "consistency.upside", "claims.no_evidence", ...
    group: str
    level: str  # error | warning | unverified | pass
    text: str
    where: str = ""  # "Valuation" (section title), "Claim 3", "Exhibit 2", "Price target field"
    target: str = ""  # section id, or "fields" / "claims" / "exhibits" (as report_doc.Check.target)
    found: str = ""
    expected: str = ""
    snippet: str = ""  # the sentence or table row
    start: int = -1  # span of ``found`` in the section body (-1 when not tied to text)
    end: int = -1
    fix: dict[str, Any] | None = None  # see apply_fix
    fix_label: str = ""
    metric: str = ""  # the model metric a number was matched to

    @property
    def section_id(self) -> str:
        """The report section the item is in ("" for fields, claims, exhibits and whole-report items)."""
        return "" if self.target in ("fields", "claims", "exhibits", "questions", "sections") else self.target


@dataclass
class Report:
    items: list[Item] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # checks that could not run, and why

    def counts(self) -> dict[str, int]:
        out = dict.fromkeys((ERROR, WARNING, UNVERIFIED, PASS), 0)
        for i in self.items:
            out[i.level] += 1
        return out

    def of(self, level: str) -> list[Item]:
        return [i for i in self.items if i.level == level]

    @property
    def errors(self) -> list[Item]:
        return self.of(ERROR)


@dataclass
class Context:
    """What the pure checks cannot see in the payloads (loaded by :func:`load_context`)."""

    today: date = field(default_factory=date.today)
    outputs: dict[str, dict[str, Any]] = field(default_factory=dict)  # output id -> stage, version, status
    parents: list[str] = field(default_factory=list)  # upstream versions this Stage 6 version was built on
    approved: dict[int, dict[str, Any]] = field(default_factory=dict)  # stage -> current approved version
    status: str = ""
    note: str = ""
    doc_ids: set[str] | None = None  # the run's document store (None = not loaded)
    street_dates: list[str] = field(default_factory=list)
    data: Any = None  # exhibits' ReportData on the draft's inputs
    current_data: Any = None  # the same on the currently approved stages, when they differ


# ------------------------------------------------------------------------------------ helpers
def _num(v: Any) -> float | None:
    return sc._num(v)  # noqa: SLF001


def _money(v: float) -> str:
    return f"${v:,.2f}"


def _close(a: float, b: float, rel: float = 0.02, floor: float = 0.5) -> bool:
    return abs(a - b) <= max(floor, rel * abs(b))


def _sections(view: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in view.get("sections") or [] if isinstance(s, dict)]


def texts(view: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    """Every text the checks read: (target, where, text, fix key). Sections first, then the fields."""
    out = []
    secs = _sections(view)
    for s in secs:
        out.append(
            (str(s.get("id") or ""), str(s.get("title") or "Section"), str(s.get("body") or ""), "section")
        )
    if not secs and (view.get("report_doc") or "").strip():
        out.append(("fields", "Report", str(view["report_doc"]), ""))
    for key, label in TEXT_FIELDS.items():
        if isinstance(view.get(key), str) and view[key].strip():
            out.append(("fields", label, view[key], ""))
    for key, label in LIST_FIELDS.items():
        for i, x in enumerate(view.get(key) or [], start=1):
            if isinstance(x, str) and x.strip():
                out.append(("fields", f"{label} {i}", x, ""))
    for a in view.get("key_question_answers") or []:
        if isinstance(a, dict) and str(a.get("answer") or "").strip():
            out.append(("questions", "Key question answer", str(a["answer"]), ""))
    for n, e in enumerate(view.get("exhibits") or [], start=1):
        if isinstance(e, dict):
            for k in ("title", "caption"):
                if str(e.get(k) or "").strip():
                    out.append(("exhibits", f"Exhibit {n} {k}", str(e[k]), ""))
    return out


# ------------------------------------------------------------------------------------ 1. numbers
_ID = {
    "price_target": "consistency.price_target",
    "upside": "consistency.upside",
    "share_price": "consistency.share_price",
}


def number_items(view: dict[str, Any], refs: rn.Refs, read: list[co.Text] | None = None) -> list[Item]:
    """``read``: filled with every text and the numbers found in it, for the contradiction rules."""
    out: list[Item] = []
    for target, where, text, kind in texts(view):
        scanned = rn.scan(text, refs)
        if read is not None and target not in ("questions", "exhibits"):  # both are read in their own right
            place = co.Place(where, target)
            read.append(co.Text(place, text, scanned, "section" if kind == "section" else "field"))
        for f in scanned:
            group = "consistency" if f.metric in _ID else "numbers"
            item = Item(
                "", group, PASS, "", where, target, f.text, f.expected, f.sentence[:240], f.start, f.end
            )
            item.metric = f.metric
            what = f.label or "number"
            if f.status == rn.MATCH:
                item.id, item.text = f"{group}.match", f"{f.text} = {what} ({f.source})"
            elif f.status == rn.ROUNDING:
                item.id, item.level = "numbers.rounding", WARNING
                item.text = f"{f.text} is {what}, but the model value rounds to {f.expected} ({f.source})"
            elif f.status == rn.MISMATCH and f.strict:
                item.id, item.level = _ID.get(f.metric, "numbers.mismatch"), ERROR
                item.text = f"{f.text} is given for {what}; the approved value is {f.expected} ({f.source})"
                if f.replacement and kind == "section":
                    item.fix = {
                        "kind": "replace",
                        "section_id": target,
                        "start": f.start,
                        "end": f.end,
                        "old": f.text,
                        "new": f.replacement,
                    }
                    item.fix_label = f"Update to {f.replacement}"
            elif f.status == rn.MISMATCH:
                item.id, item.level = "numbers.no_such_value", WARNING
                item.text = (
                    f"{f.text} ({what}) matches no approved value; the nearest is {f.expected} ({f.source})"
                )
            else:
                item.id, item.level = "numbers.unverified", UNVERIFIED
                item.text = f"{f.text}: {f.reason or 'not in the approved stages'}"
            out.append(item)
    return out


# ------------------------------------------------------------------------------------ 2. consistency
_STYLE_NAMES = {"FY2026": "FY2026", "FY26": "FY26", "fiscal 2026": "fiscal 2026"}
_RATING_CUE = re.compile(
    r"\b(?:rat(?:e|es|ed|ing)|recommend\w*|initiat\w+|reiterat\w+|maintain\w*|upgrad\w+|downgrad\w+)\b[^.;\n]{0,40}",
    re.I,
)


def target_values(valuation: dict[str, Any], forecast: dict[str, Any]) -> list[tuple[float, str]]:
    """Stage 5 values a report's price target may stand on, the preferred one first."""
    pt = valuation.get("price_target") or {}
    scen = valuation.get("scenarios") or {}
    out = [
        (pt.get("target"), "Stage 5 price target"),
        (pt.get("probability_weighted"), "Stage 5 probability-weighted target"),
        (sc.weighted_value(valuation, forecast), "Stage 5 probability-weighted value"),
        (scen.get("expected_target"), "Stage 5 expected target"),
        (scen.get("expected_dcf"), "Stage 5 expected DCF value"),
        (sc.case_value(valuation, "base"), "Stage 5 base-case value"),
    ]
    out += [
        (m.get("value_per_share"), f"Stage 5 {m.get('method')} (base case)")
        for m in valuation.get("methods") or []
        if isinstance(m, dict) and str(m.get("case", "base")).lower() == "base"
    ]
    return [(float(v), label) for v, label in ((_num(v), label) for v, label in out) if v is not None]


def consistency_items(view: dict[str, Any], inherited: dict[str, Any], refs: rn.Refs) -> list[Item]:
    out: list[Item] = []
    valuation = inherited.get(StageId.VALUATION.key) or {}
    forecast = inherited.get(StageId.FORECAST.key) or {}
    target = _num(view.get("price_target")) if not isinstance(view.get("price_target"), dict) else None
    allowed = target_values(valuation, forecast)
    if target is not None and allowed:
        hit = next((a for a in allowed if _close(target, a[0])), None)
        if hit:
            out.append(
                Item(
                    "consistency.target_vs_valuation",
                    "consistency",
                    PASS,
                    f"Price target {_money(target)} agrees with the {hit[1]} ({_money(hit[0])})",
                    "Price target field",
                    "fields",
                )
            )
        else:
            best = allowed[0]
            out.append(
                Item(
                    "consistency.target_vs_valuation",
                    "consistency",
                    ERROR,
                    f"Price target {_money(target)} matches no approved Stage 5 value "
                    f"(the {best[1]} is {_money(best[0])})",
                    "Price target field",
                    "fields",
                    _money(target),
                    _money(best[0]),
                    fix={"kind": "set_field", "field": "price_target", "value": round(best[0], 2)},
                    fix_label=f"Set the target to {_money(best[0])}",
                )
            )
    rng = [x for x in (view.get("fair_value_range") or []) if isinstance(x, (int, float))]
    values = [r.value for r in refs.flat.get("value_per_share", []) if "range field" not in r.source]
    for x in rng:
        if values and not any(_close(float(x), v) for v in values):
            out.append(
                Item(
                    "consistency.value_range",
                    "consistency",
                    WARNING,
                    f"Value range end {_money(float(x))} matches no approved Stage 5 value",
                    "Value range field",
                    "fields",
                    _money(float(x)),
                )
            )
    # scenario probabilities
    scen = valuation.get("scenarios") or {}
    weights = [c.get("probability") for c in (scen.get("cases") or {}).values() if isinstance(c, dict)]
    weights = weights or list((forecast.get("case_weights") or {}).values())
    probs = [float(w) for w in weights if isinstance(w, (int, float))]
    if len(probs) >= 2:
        total = sum(probs)
        ok = abs(total - 1.0) < 1e-6
        out.append(
            Item(
                "consistency.probabilities",
                "consistency",
                PASS if ok else ERROR,
                f"Scenario probabilities sum to {total:.0%}" + ("" if ok else ", not 100%"),
                "Stage 5 scenarios",
                "fields",
            )
        )
    # rating: the field against what the text says, and against the template's bands if it has any
    from erw.domain.stages.stage6_templates import report_template  # late: avoids an import cycle

    template = report_template(view, inherited)
    rating = str(view.get("rating_or_conviction") or "").strip()
    words = {o.split()[0].lower(): o for o in template.rating_options}
    mine = rating.split()[0].lower() if rating else ""
    if mine in words:
        for target_id, where, text, _ in texts(view):
            for m in _RATING_CUE.finditer(text):
                if re.match(r"rating bands?\b", m.group(0), re.I):
                    continue  # the bands themselves name every rating ("Buy at ..., Hold ..., Sell lower")
                said = [w for w in words if re.search(rf"\b{re.escape(w)}\b", m.group(0), re.I)]
                if said and mine not in said:
                    out.append(
                        Item(
                            "consistency.rating",
                            "consistency",
                            WARNING,
                            f"The text reads “{m.group(0).strip()[:60]}” but the rating field is “{rating}”",
                            where,
                            target_id,
                            m.group(0).strip()[:60],
                            rating,
                            start=m.start(),
                            end=m.end(),
                        )
                    )
    bands = getattr(template, "rating_bands", None) or {}
    price = sc.share_price(valuation)
    if rating in bands and target is not None and price:
        low, high = bands[rating]
        upside = target / price - 1
        ok = (low is None or upside >= low) and (high is None or upside <= high)
        out.append(
            Item(
                "consistency.rating_band",
                "consistency",
                PASS if ok else WARNING,
                f"Rating “{rating}” with {upside:+.0%} upside is "
                + ("inside" if ok else "outside")
                + f" the {template.name} band for that rating",
                "Rating field",
                "fields",
            )
        )
    # fiscal period labels
    styles: dict[str, int] = {}
    for target_id, where, text, _ in texts(view):
        for p in rn.periods(text):
            if p.style in _STYLE_NAMES:
                styles[p.style] = styles.get(p.style, 0) + 1
            actual = p.year in refs.hist_years and p.year not in refs.fc_years
            if (p.suffix == "E" and actual) or (
                p.suffix == "A" and refs.hist_years and p.year > max(refs.hist_years)
            ):
                kind = "a reported year" if p.suffix == "E" else "a forecast year"
                out.append(
                    Item(
                        "consistency.period_suffix",
                        "consistency",
                        WARNING,
                        f"{text[p.start : p.end]} is marked “{p.suffix}” but FY{p.year} is {kind} "
                        "in the model",
                        where,
                        target_id,
                        text[p.start : p.end],
                        start=p.start,
                        end=p.end,
                    )
                )
    if len(styles) > 1:
        seen = ", ".join(
            f"{_STYLE_NAMES[k]} style ×{n}" for k, n in sorted(styles.items(), key=lambda x: -x[1])
        )
        out.append(
            Item(
                "consistency.period_labels",
                "consistency",
                WARNING,
                f"Fiscal years are written in more than one way ({seen}); use one",
                "Whole report",
                "sections",
            )
        )
    elif styles:
        out.append(
            Item(
                "consistency.period_labels",
                "consistency",
                PASS,
                "Fiscal years are labelled one way",
                "Whole report",
            )
        )
    return out


# ------------------------------------------------------------------------------------ 3. claims
_DATE = re.compile(
    r"\b(?:20\d{2}-\d{2}-\d{2}|\d{1,2} [A-Z][a-z]{2,8} 20\d{2}|[A-Z][a-z]{2,8} \d{1,2},? 20\d{2}|as of)\b"
)
_REF = re.compile(r"^stage(\d):(.*)$")
_STREET = re.compile(r"street|consensus|broker|estimate|capital ?iq|yahoo|factset|bloomberg|doc_", re.I)


METHOD_WORDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "ev_sales": ("EV/NTM revenue", ("ntm revenue", "ev/sales", "ev/revenue")),
    "ev_fcf": ("EV/FCF", ("ev/ntm fcf", "ev/fcf", "free cash flow")),
    "pe": ("P/E", ("p/e", "price/earnings", "earnings multiple")),
    "dcf": ("the DCF", ("dcf", "discounted cash flow")),
    "ev_ebitda": ("EV/EBITDA", ("ev/ebitda",)),
}


def method_items(view: dict[str, Any], inherited: dict[str, Any]) -> list[Item]:
    """A price target set on weighted methods (Stage 5 ``price_target.weights``): the report's target equals
    the weighted sum, and the valuation text names each weighted method and the multiple's basis (NTM;
    non-GAAP EPS for a non-GAAP P/E)."""
    valuation = inherited.get(StageId.VALUATION.key) or {}
    pt = valuation.get("price_target") or {}
    ws = [w for w in pt.get("weights") or [] if isinstance(w, dict) and _num(w.get("value")) is not None]
    if not ws:
        return []
    out: list[Item] = []
    blended = sum((_num(w.get("weight")) or 0.0) * (_num(w.get("value")) or 0.0) for w in ws)
    parts = " + ".join(
        f"{(_num(w.get('weight')) or 0):.0%} {w.get('label')} ({_money(_num(w['value']) or 0)})" for w in ws
    )
    target = _num(view.get("price_target")) if not isinstance(view.get("price_target"), dict) else None
    if target is not None:
        if _close(target, blended):
            out.append(
                Item(
                    "consistency.target_methods",
                    "consistency",
                    PASS,
                    f"Price target {_money(target)} is the weighted methods: {parts}",
                    "Price target field",
                    "fields",
                )
            )
        else:
            alone = _num(pt.get("primary_target"))
            why = (
                " It is the primary method alone; Stage 5 weights the methods."
                if alone is not None and _close(target, alone)
                else ""
            )
            out.append(
                Item(
                    "consistency.target_methods",
                    "consistency",
                    WARNING,
                    f"Price target {_money(target)} is not the weighted methods ({parts} = "
                    f"{_money(blended)}).{why}",
                    "Price target field",
                    "fields",
                    _money(target),
                    _money(blended),
                    fix={"kind": "set_field", "field": "price_target", "value": round(blended, 2)},
                    fix_label=f"Set the target to {_money(blended)}",
                )
            )
    secs = [x for x in _sections(view) if "valuation" in str(x.get("title") or "").lower()]
    if not secs:
        return out
    body = " ".join(str(x.get("body") or "") for x in secs).lower()
    sid, title = str(secs[0].get("id") or ""), str(secs[0].get("title") or "Valuation")
    for w in ws:
        m = str(w.get("method") or "")
        name, words = METHOD_WORDS.get(m, (str(w.get("label") or m), (str(w.get("label") or m).lower(),)))
        if not any(x in body for x in words):
            out.append(
                Item(
                    "consistency.method_named",
                    "consistency",
                    WARNING,
                    f"The valuation text does not name {name}, weighted {(_num(w.get('weight')) or 0):.0%} "
                    "in the price target",
                    title,
                    sid,
                )
            )
    methods = {str(w.get("method")) for w in ws}
    if "ev_sales" in methods and "ntm" not in body:
        out.append(
            Item(
                "consistency.multiple_basis",
                "consistency",
                WARNING,
                "The valuation text does not say the revenue multiple is on next-twelve-month (NTM) revenue",
                title,
                sid,
            )
        )
    pe: dict[str, Any] = next((r for r in pt.get("cross_checks") or [] if r.get("method") == "pe"), {})
    if "pe" in methods and pe.get("earnings_basis") == "non_gaap" and "non-gaap" not in body:
        out.append(
            Item(
                "consistency.multiple_basis",
                "consistency",
                WARNING,
                "The P/E in the price target is on non-GAAP EPS: the valuation text should say so",
                title,
                sid,
            )
        )
    return out


def claim_items(view: dict[str, Any], inherited: dict[str, Any], ctx: Context | None) -> list[Item]:
    from erw.services import report_doc as rd  # late: report_doc reads this module's results

    out: list[Item] = []
    claims = [c for c in view.get("claims") or [] if isinstance(c, dict)]
    lost = set(rd.unanchored_claims(view))
    titles = {str(s.get("id")): str(s.get("title") or "") for s in _sections(view)}
    for i, c in enumerate(claims):
        where = f"Claim {i + 1}" + (
            f" in “{titles[c['section_id']]}”" if c.get("section_id") in titles else ""
        )
        short = str(c.get("text") or "")[:70]
        ctype = str(c.get("claim_type") or ClaimType.AI_GENERATED.value)
        ev = [str(x) for x in c.get("evidence_ids") or []]
        obj = [str(x) for x in c.get("object_refs") or []]
        n0 = len(out)

        def add(code: str, level: str, text: str, where: str = where, short: str = short) -> None:
            out.append(Item(f"claims.{code}", "claims", level, text, where, "claims", snippet=short))

        if ctype == ClaimType.AI_GENERATED.value:
            add("unreviewed", ERROR, "Still AI-generated: review it and give it a claim type")
        elif ctype != ClaimType.ANALYST_JUDGMENT.value and not (ev or obj):
            add("no_evidence", ERROR, f"No evidence for this {ctype.replace('_', ' ')}: “{short}”")
        stages = {int(m.group(1)) for r in obj if (m := _REF.match(r))}
        cites_doc = any(
            e.startswith(("http", "doc_", "ev_")) for e in [*ev, *obj]
        )  # older claims keep URLs in refs
        if ctype == ClaimType.REPORTED_FACT.value and (ev or obj) and not cites_doc and 3 not in stages:
            add(
                "type",
                WARNING,
                "A reported fact should cite a filing or the Stage 3 history, not only the model",
            )
        if ctype == ClaimType.CONSENSUS.value and (ev or obj):
            blob = " ".join([*ev, *obj, str(c.get("text") or "")])
            if not _STREET.search(" ".join([*ev, *obj])) and not cites_doc:
                add(
                    "type",
                    WARNING,
                    "A consensus claim should cite Street data (a broker report or a data export)",
                )
            elif not str(c.get("as_of") or "").strip() and not _DATE.search(blob):
                add(
                    "type",
                    WARNING,
                    "A consensus claim should say the date the consensus was taken (“as of …”)",
                )
        if ctype == ClaimType.GUIDANCE.value and (ev or obj) and not cites_doc and not stages & {3, 4}:
            add("type", WARNING, "Guidance should cite the company document it comes from")
        if i in lost:
            add("unanchored", WARNING, f"The tagged text is no longer in its section: “{short}”")
        for r in obj:
            m = _REF.match(r)
            if not m:
                continue
            stage, name = int(m.group(1)), m.group(2)
            key = StageId(stage).key if 1 <= stage <= 5 else ""
            if not name.startswith("out_"):
                if key and key not in inherited:
                    add(
                        "evidence_missing",
                        WARNING,
                        f"Cites Stage {stage}, which this report has no approved input for",
                    )
                continue
            if ctx is None:
                continue
            rec = ctx.outputs.get(name)
            now = ctx.approved.get(stage) or {}
            if rec is None:
                add(
                    "evidence_missing",
                    WARNING,
                    f"Cites a Stage {stage} version that no longer exists ({name})",
                )
            elif now and now.get("output_id") != name:
                add(
                    "evidence_superseded",
                    WARNING,
                    f"Cites Stage {stage} v{rec.get('version')} ({rec.get('status')}); "
                    f"v{now.get('version')} is approved now",
                )
        if ctx is not None and ctx.doc_ids is not None:
            for e in ev:
                if e.startswith("doc_") and e not in ctx.doc_ids:
                    add(
                        "evidence_missing",
                        WARNING,
                        f"Cites document {e}, which is no longer in the run's document store",
                    )
        if len(out) == n0:
            add("ok", PASS, "Evidence and claim type are in order")
    return out


# ------------------------------------------------------------------------------------ 4. exhibits
_LITERAL = re.compile(r"\b(?:Exhibits?|Figures?|Charts?)\s+(\d{1,2})\b")


def exhibit_items(view: dict[str, Any], ctx: Context | None, refs: rn.Refs | None = None) -> list[Item]:
    from erw.exhibits import catalog as excat
    from erw.exhibits import report as exr

    out: list[Item] = []
    ordered = exr.ordered(view)
    by_section = {str(s.get("id")): str(s.get("title") or "") for s in _sections(view)}
    for title, tag in exr.broken_refs(view):
        sid = next((k for k, v in by_section.items() if v == title), "sections")
        out.append(
            Item(
                "exhibits.bad_ref",
                "exhibits",
                ERROR,
                f"{tag} refers to an exhibit that is not in the report",
                title,
                sid,
                tag,
            )
        )
    for s in _sections(view):
        body = str(s.get("body") or "")
        for m in _LITERAL.finditer(body):
            n = int(m.group(1))
            if m.group(0).lower().startswith("exhibit") and not 1 <= n <= len(ordered):
                has = f"the report has {len(ordered)}" if ordered else "the report has no exhibits"
                out.append(
                    Item(
                        "exhibits.bad_ref",
                        "exhibits",
                        ERROR,
                        f"“{m.group(0)}” does not exist: {has}",
                        str(s.get("title") or ""),
                        str(s.get("id") or ""),
                        m.group(0),
                        start=m.start(),
                        end=m.end(),
                    )
                )
    # an exhibit the text never refers to: the reader is not told what it shows or why it is there
    every = [text for _t, _w, text, _k in texts(view)]
    cited = {m.group(1) for text in every for m in exr.REF.finditer(text)}
    by_number = {n: str(e.get("id")) for n, e in ordered}
    cited |= {
        by_number[int(m.group(1))]
        for text in every
        for m in _LITERAL.finditer(text)
        if m.group(0).lower().startswith("exhibit") and int(m.group(1)) in by_number
    }
    for n, e in ordered:
        where = f"Exhibit {n}"
        n0 = len(out)

        def add(code: str, text: str, where: str = where) -> None:
            out.append(Item(f"exhibits.{code}", "exhibits", WARNING, text, where, "exhibits"))

        if excat.get(str(e.get("chart"))) is None:
            add("unknown", f"Unknown chart type “{e.get('chart')}”")
            continue
        if not e.get("section_id") or str(e.get("section_id")) not in by_section:
            add("orphan", "Not placed in any section")
        if ctx is not None and ctx.data is not None:
            try:
                b = exr.built(ctx.data, e)
            except Exception as exc:  # noqa: BLE001 - one broken chart must not stop the checks
                add("missing", f"Could not be built from the approved stages ({type(exc).__name__})")
                continue
            if b.missing or b.empty:
                add("missing", f"No data in the approved stages: {b.missing or 'nothing to draw'}")
            else:
                if not exr.title(e, b).strip():
                    add("no_title", "Has no title")
                other = _other_headline(exr.title(e, b), view, refs)
                if other:
                    add("headline", other)
                if not (b.source or "").strip():
                    add("no_source", "Has no source line")
                if ctx.current_data is not None:
                    try:
                        cur = exr.built(ctx.current_data, e)
                        same = (b.table == cur.table) and (
                            (b.fig.to_json() if b.fig is not None else "")
                            == (cur.fig.to_json() if cur.fig is not None else "")
                        )
                    except Exception:  # noqa: BLE001
                        same = True
                    if not same:
                        add(
                            "stale",
                            "Built from an older version: the approved stages have changed its data since "
                            "this report was drafted",
                        )
        if str(e.get("id")) not in cited:
            add(
                "uncited",
                f"No text refers to it: put [[{e.get('id')}]] (prints “Exhibit {n}”) in the sentence "
                "that uses its figures",
            )
        if len(out) == n0:
            out.append(Item("exhibits.ok", "exhibits", PASS, exr.chart_name(e), where, "exhibits"))
    return out


def _other_headline(title: str, view: dict[str, Any], refs: rn.Refs | None) -> str:
    """Warning text when an exhibit's title leads with a value per share (or its upside) that is an
    approved figure but not the report's price target: the reader sees two different targets."""
    target = _num(view.get("price_target")) if not isinstance(view.get("price_target"), dict) else None
    if refs is None or target is None or not title:
        return ""
    prices = [r.value for r in refs.flat.get("share_price", [])]
    for f in rn.scan(title, refs):
        if f.status != rn.MATCH or f.expected_value is None:
            continue
        if any(_close(f.expected_value, p, 0.001, 0.01) for p in prices):
            continue  # the share price itself, quoted beside a value
        if f.metric not in ("value_per_share", "price_target"):
            continue
        if _close(f.expected_value, target):
            return ""  # it leads with the target; a value named after it (a cross-check) is labelled
        if f.metric == "price_target":
            continue  # a target that differs from the field is the number check's error, not this one
        if re.search(r"\b(?:bull|bear|base|upside|downside|case|range|low|high)\b", title, re.I):
            continue  # a scenario or a range is meant to differ from the target
        return (
            f"Its title leads with {f.text} ({f.source.replace('Stage 5 valuation ', '').strip('()')}), "
            f"but the report's price target is {_money(target)}: retitle it or say which is the target"
        )
    return ""


# ------------------------------------------------------------------------------------ 5. freshness
# a bank's headline lines (the bank template) are its spread, credit cost, returns and capital; a SaaS
# company's (the SaaS template) its ARR, billings, FCF less SBC and Rule of 40
HEADLINES = (
    "revenue",
    "operating_income",
    "eps_diluted",
    "fcf",
    "nim",
    "provision",
    "rotce",
    "cet1_ratio",
    "tbvps",
    "arr",
    "nrr",
    "billings",
    "fcf_less_sbc",
    "rule_of_40",
)


def _headline(inherited: dict[str, Any]) -> dict[str, float]:
    refs = rn.references(inherited)
    out: dict[str, float] = {}
    for m in HEADLINES:
        for y, v in sorted((refs.series.get(m, {}).get("base") or {}).items()):
            if y in refs.fc_years:
                out[f"{m}|{refs.metrics[m].label} FY{y}"] = v
    for m in ("share_price", "wacc", "terminal_growth", "value_per_share", "diluted_shares", "net_debt"):
        for r in refs.flat.get(m, [])[:1]:
            out[f"{m}|{refs.metrics[m].label}"] = r.value
    return out


def freshness_items(
    view: dict[str, Any], inherited: dict[str, Any], ctx: Context, numbers: list[Item]
) -> list[Item]:
    out: list[Item] = []
    current = {StageId(s).key: (rec.get("payload") or {}) for s, rec in ctx.approved.items()}
    changed_stages = []
    for stage in StageId.VIEW.upstream:
        rec = ctx.approved.get(int(stage))
        if rec and ctx.parents and rec.get("output_id") not in ctx.parents:
            old = next(
                (
                    ctx.outputs[p]
                    for p in ctx.parents
                    if (ctx.outputs.get(p) or {}).get("stage") == int(stage)
                ),
                {},
            )
            changed_stages.append((stage, old.get("version"), rec.get("version"), rec.get("approved_at")))
    if changed_stages:
        before, after = _headline(inherited), _headline({**inherited, **current})
        moved = {
            k: (before.get(k), v)
            for k, v in after.items()
            if before.get(k) is not None and abs(before[k] - v) > 1e-9
        }
        metrics = {k.split("|")[0] for k in moved}
        lines = "; ".join(f"{k.split('|')[1]} {a:,.4g} → {b:,.4g}" for k, (a, b) in list(moved.items())[:8])
        outside = ("fields", "exhibits", "questions")
        affected = sorted({i.where for i in numbers if i.metric in metrics and i.target not in outside})
        for stage, v_old, v_new, when in changed_stages:
            day = f" on {str(when)[:10]}" if when else ""
            out.append(
                Item(
                    "freshness.upstream",
                    "freshness",
                    WARNING,
                    f"Stage {int(stage)} was re-approved{day} (v{v_old or '?'} → v{v_new}) after this report "
                    "was drafted"
                    + (f". Changed: {lines}" if lines else "")
                    + (f". Sections quoting model numbers: {', '.join(affected[:8])}" if affected else "")
                    + ". Re-run Stage 6 on the new inputs, or re-approve it unchanged with a note.",
                    f"Stage {int(stage)}",
                    "fields",
                )
            )
    elif ctx.status == "stale":
        out.append(
            Item(
                "freshness.upstream", "freshness", WARNING, ctx.note or "An upstream stage changed", "Stage 6"
            )
        )
    elif ctx.parents:
        out.append(
            Item(
                "freshness.upstream",
                "freshness",
                PASS,
                "Built on the currently approved Stages 1–5",
                "Stage 6",
            )
        )
    valuation = inherited.get(StageId.VALUATION.key) or {}
    price = (valuation.get("inputs") or {}).get("share_price") or (valuation.get("wacc_build") or {}).get(
        "share_price"
    )
    when = (price.get("date") if isinstance(price, dict) else None) or (valuation.get("results") or {}).get(
        "valuation_date"
    )
    if sc.share_price(valuation) is not None:
        out.append(_dated("freshness.price", "Share price", when, ctx.today, PRICE_MAX_AGE_DAYS, "Stage 5"))
    if ctx.street_dates:
        out.append(
            _dated(
                "freshness.consensus",
                "Street consensus",
                max(ctx.street_dates),
                ctx.today,
                CONSENSUS_MAX_AGE_DAYS,
                "Street data",
            )
        )
    return out


def _dated(code: str, what: str, when: Any, today: date, max_age: int, where: str) -> Item:
    try:
        d = date.fromisoformat(str(when)[:10])
    except ValueError:
        return Item(code, "freshness", UNVERIFIED, f"{what}: no as-of date recorded", where, "fields")
    age = (today - d).days
    old = age > max_age
    return Item(
        code,
        "freshness",
        WARNING if old else PASS,
        f"{what} as of {d:%d %b %Y} ({age} day{'s' if age != 1 else ''} old"
        + (f"; older than {max_age} days: refresh it at {where}" if old else "")
        + ")",
        where,
        "fields",
    )


# ------------------------------------------------------------------------------------ entry points
def estimate_change_items(view: dict[str, Any], ctx: Context) -> list[Item]:
    """Every "We raise / lower / keep ..." sentence against the estimate-changes table (the exhibit's
    numbers: our approved versions and consensus). Direction, % change and new value must agree; a change
    claimed with no previous version is an error too."""
    from erw.engine import estimate_changes as ec

    data = ctx.data
    table = data.estimate_table() if data is not None and hasattr(data, "estimate_table") else None
    if table is None:
        return []
    out: list[Item] = []
    for target, where, text, fix_key in texts(view):
        for bad in ec.check_text(text, table):
            start = text.find(bad["found"])
            out.append(
                Item(
                    "consistency.estimate_change",
                    "consistency",
                    ERROR,
                    f"The estimate change does not match the Estimate changes table: {bad['expected']}.",
                    where,
                    target,
                    found=bad["found"],
                    expected=bad["expected"],
                    snippet=bad["snippet"],
                    start=start if fix_key == "section" else -1,
                    end=start + len(bad["found"]) if fix_key == "section" and start >= 0 else -1,
                )
            )
    return out


def contradiction_items(
    view: dict[str, Any],
    inherited: dict[str, Any],
    refs: rn.Refs,
    read: list[co.Text],
    ctx: Context | None,
    skipped: list[str],
) -> list[Item]:
    """The report's own statements against each other (erw.services.report_consistency)."""
    shown, why = co.exhibit_tables(view, inherited, ctx.data if ctx is not None else None)
    if why and ctx is not None:  # without the run's records some exhibits have no data: not worth a line
        skipped.append(why)
    res = co.check(read, refs, view, inherited, shown)
    out = [
        Item(
            f"contradictions.{c.rule}",
            "contradictions",
            c.level,
            c.text[:1].upper() + c.text[1:],
            c.place.where,
            c.place.target,
            c.found,
            c.expected,
            c.snippet,
            c.start,
            c.end,
        )
        for c in res.items
    ]
    if not out and (res.compared or res.tables):
        text = f"{res.compared} statements and {res.tables} tables compared with each other: none disagree"
        out.append(Item("contradictions.none", "contradictions", PASS, text, "Whole report"))
    return out


def run(view: dict[str, Any], inherited: dict[str, Any], ctx: Context | None = None) -> Report:
    """All checks. Without ``ctx`` the database-backed checks are skipped (and listed in ``skipped``)."""
    rep = Report()
    view, inherited = view or {}, inherited or {}
    refs = rn.references(inherited, view)
    read: list[co.Text] = []
    numbers = number_items(view, refs, read)
    rep.items += numbers
    rep.items += consistency_items(view, inherited, refs)
    rep.items += method_items(view, inherited)
    rep.items += contradiction_items(view, inherited, refs, read, ctx, rep.skipped)
    rep.items += figure_items(view, inherited, rep.errors)
    rep.items += claim_items(view, inherited, ctx)
    rep.items += exhibit_items(view, ctx, refs)
    if ctx is not None:
        rep.items += freshness_items(view, inherited, ctx, numbers)
        rep.items += estimate_change_items(view, ctx)
    else:
        rep.skipped.append(
            "Freshness, cited versions and exhibit data were not checked (they need the run's records)."
        )
    if not (refs.series or refs.flat):
        rep.skipped.append("No approved Stage 3–5 figures to compare numbers with.")
    order = {ERROR: 0, WARNING: 1, UNVERIFIED: 2, PASS: 3}
    rep.items.sort(key=lambda i: (order[i.level], list(GROUPS).index(i.group)))
    return rep


def figure_items(view: dict[str, Any], inherited: dict[str, Any], errors: list[Item]) -> list[Item]:
    """The figures linked to the approved stages (erw.services.figures): what changed with the stages,
    what could not be written again, and which figures are the analyst's own."""
    out: list[Item] = []
    data = view.get("figures") or {}
    if data.get("problem"):
        text = f"The report's figures could not be linked to the approved stages ({data['problem']}): they "
        return [Item("figures.problem", "figures", WARNING, text + "do not follow them", "Whole report")]

    def target(key: str) -> str:
        head = key.split(":", 1)
        return (
            head[1]
            if head[0] == "section"
            else {"answer": "questions", "exhibit": "exhibits"}.get(head[0], "fields")
        )

    said = {(i.target, i.start, i.found) for i in errors}
    for x in figures.out_of_date(view, inherited):
        t = target(x["key"])
        if (t, x["s"], x["t"]) in said or (x["s"] < 0 and any(i.target == t and i.fix for i in errors)):
            continue  # the number checks already say it, with their own fix
        blocks = bool(x["now"])
        text = f"{x['t']} is given for {x['l']}; " + (
            f"the approved value is {x['now']}" if blocks else f"{x['why']}, so it was left as it is"
        )
        if blocks and x["why"]:
            text += f" ({x['why']})"
        item = Item("figures.out_of_date", "figures", ERROR if blocks else WARNING, text, x["where"], t)
        item.found, item.expected, item.start = x["t"], x["now"], x["s"]
        rewrite = blocks and not x["why"]
        item.fix = {"kind": "follow_figure" if rewrite else "keep_figure", "key": x["key"], "start": x["s"]}
        item.fix["label"] = x["t"]
        item.fix_label = f"Update to {x['now']}" if rewrite else "Keep it as my own figure"
        out.append(item)
    by_place: dict[tuple[str, str], list[str]] = {}
    for c in data.get("changes") or []:
        by_place.setdefault((str(c["where"]), str(c["key"])), []).append(f"{c['l']} {c['was']} → {c['now']}")
    for (where, key), what in by_place.items():
        n = len(what)
        text = f"{n} figure{'s' if n != 1 else ''} updated from the approved stages: " + "; ".join(what)
        text += ". Read the sentences around them"
        beside = list(
            dict.fromkeys(t for c in data["changes"] if str(c["key"]) == key for t in c.get("beside", []))
        )
        text += f": they also hold figures that are not linked ({', '.join(beside)})." if beside else "."
        out.append(Item("figures.updated", "figures", WARNING, text, where, target(key)))
    linked, own = figures.count(view)
    if linked or own:
        text = f"{linked} figures follow the approved stages; {own} you typed stay as you wrote them"
        out.append(Item("figures.linked", "figures", PASS, text, "Whole report"))
    for x in figures.own_figures(view, inherited):
        text = f"{x['t']} ({x['l']}) is your own figure and equals the approved value today"
        item = Item("figures.own", "figures", PASS, text, x["where"], target(x["key"]), x["t"])
        item.fix = {"kind": "follow_figure", "key": x["key"], "start": x["s"], "label": x["t"]}
        item.fix_label = "Follow the approved value"
        out.append(item)
    return out


BLOCKING_GROUPS = ("numbers", "consistency", "contradictions", "figures", "exhibits")
_RUNS: Bounded[str, Report] = Bounded(4)  # whole reports, so only the few being edited


def _pure(view: dict[str, Any], inherited: dict[str, Any]) -> Report:
    """The checks without the database, kept per content: the gate bar, the editor and the attention list
    ask on every edit, and the answer rarely changes."""
    key = hashlib.sha1(json.dumps([view, inherited], sort_keys=True, default=str).encode()).hexdigest()
    hit = _RUNS.get(key)
    if hit is None:
        hit = _RUNS[key] = run(view, inherited)
    return hit


def blocking(view: dict[str, Any], inherited: dict[str, Any]) -> list[str]:
    """Approval issues for ``ViewStage.context_issues``: the errors that only these checks find (claims
    without evidence and unreviewed AI claims are already in the stage's own rule)."""
    try:
        rep = _pure(view, inherited)
    except Exception:  # noqa: BLE001 - a checker fault must never make a report unapprovable
        return []
    out = [f"{i.where}: {i.text}" if i.where else i.text for i in rep.errors if i.group in BLOCKING_GROUPS]
    return list(dict.fromkeys(out))


def attention(wf: Any, run_id: str) -> list[dict[str, Any]]:
    """The report's contradictions that do not block approval, for the "Needs your attention" list (the
    errors are on the approval checklist, which the list already shows). None once Stage 6 is approved."""
    cur = wf.current(run_id, StageId.VIEW)
    if cur is None or cur.status.value == "approved" or not cur.payload:
        return []
    rep = _pure(cur.payload, cur.input.inherited)
    return [
        {
            "id": i.id,
            "stage": int(StageId.VIEW),
            "label": f"The report disagrees with itself ({i.where})",
            "text": i.text,
            "where": f"Stage 6, Checks tab: {i.where}",
            "source": "",
            "severity": "low",
        }
        for i in rep.of(WARNING)
        if i.group == "contradictions"
    ]


def apply_fix(
    view: dict[str, Any], fix: dict[str, Any], inherited: dict[str, Any] | None = None
) -> tuple[dict[str, Any], str]:
    """Apply a one-click fix. Returns (payload, message); the payload is unchanged if the text moved."""
    out = dict(view)
    if fix.get("kind") == "set_field":
        out[str(fix["field"])] = fix.get("value")
        return out, f"Set {str(fix['field']).replace('_', ' ')} to {fix.get('value')}."
    if fix.get("kind") in ("follow_figure", "keep_figure"):
        key, start = str(fix.get("key")), int(fix.get("start", -1))
        if fix["kind"] == "keep_figure":
            done, said = figures.keep(view, key, start), "stays as you wrote it"
        else:
            done, said = figures.follow(view, inherited or {}, key, start), "follows the approved stages"
        if done is view:
            return view, "The text changed since the check ran: run the checks again."
        return done, f"{fix.get('label') or 'The figure'} now {said}."
    if fix.get("kind") != "replace":
        return view, "Nothing to apply."
    secs = [dict(s) for s in _sections(view)]
    sec = next((s for s in secs if s.get("id") == fix.get("section_id")), None)
    if sec is None:
        return view, "That section is no longer in the report."
    body, old, new = str(sec.get("body") or ""), str(fix["old"]), str(fix["new"])
    a, b = int(fix.get("start", -1)), int(fix.get("end", -1))
    if body[a:b] != old:
        if body.count(old) != 1:
            return view, "The text changed since the check ran: run the checks again."
        a = body.index(old)
        b = a + len(old)
    sec["body"] = body[:a] + new + body[b:]
    out["sections"] = secs
    flat_old, flat_new = " ".join(body.split()), " ".join(sec["body"].split())
    claims = []
    for c in view.get("claims") or []:
        text = " ".join(str(c.get("text") or "").split())
        if c.get("section_id") == sec.get("id") and old in text and text in flat_old and text not in flat_new:
            moved = text.replace(old, new, 1)
            c = {**c, "text": moved} if moved in flat_new else c  # keep the claim on its sentence
        claims.append(c)
    if claims:
        out["claims"] = claims
    return out, f"Replaced {old} with {new} in “{sec.get('title', '')}”."


def results(view: dict[str, Any], inherited: dict[str, Any], run_id: str | None = None) -> list[Any]:
    """The checks in the shared ``CheckResult`` shape (erw.services.check_result): the report rubric's
    "report agrees with the model" criterion reads this. No database writes."""
    from erw.services.check_result import CheckResult

    ctx = None
    if run_id:
        try:
            ctx = load_context(run_id, view, inherited)
        except Exception:  # noqa: BLE001 - the pure checks still run
            ctx = None
    status = {ERROR: "fail", WARNING: "partial", UNVERIFIED: "judgment", PASS: "pass"}
    return [
        CheckResult(
            id=i.id,
            status=status[i.level],
            title=f"{i.where}: {i.text}" if i.where else i.text,
            evidence=i.snippet or i.found,
            fix=i.fix_label
            or (i.text if i.group == "contradictions" else "")  # its text ends with what to do
            or (f"Change {i.found} to {i.expected}" if i.level == ERROR and i.expected else ""),
            stage="view",
            target=i.target,
            group=GROUPS[i.group],
        )
        for i in run(view, inherited, ctx).items
    ]


def load_context(run_id: str, view: dict[str, Any], inherited: dict[str, Any], wf: Any = None) -> Context:
    """Read what the pure checks cannot see: stage versions, the document store, Street dates and the
    exhibits' data. Reads only. ``wf`` is a StageWorkflow (the app's by default)."""
    from erw.exhibits import data as exdata

    ctx = Context()
    if wf is None:
        from app.services import workflow  # late: the app layer owns the database session

        wf = workflow()
    for stage in StageId:
        for o in wf.history(run_id, stage, proposals=False):
            ctx.outputs[o.output_id] = {
                "stage": int(stage),
                "version": o.version,
                "status": str(o.status.value),
            }
            if o.status.value == "approved" and stage != StageId.VIEW:
                ctx.approved[int(stage)] = {
                    "output_id": o.output_id,
                    "version": o.version,
                    "approved_at": o.approved_at,
                    "payload": o.payload,
                }
    cur = wf.current(run_id, StageId.VIEW)
    if cur is not None:
        ctx.parents, ctx.status, ctx.note = list(cur.parent_output_ids), str(cur.status.value), cur.note or ""
    brief = inherited.get(StageId.BRIEF.key) or {}
    ticker = str((brief.get("company") or {}).get("ticker") or "")
    extra: dict[str, Any] = {}
    try:
        extra = exdata.load_context(ticker, run_id)
    except Exception:  # noqa: BLE001
        extra = {}
    try:
        from erw.services import research_docs

        ctx.doc_ids = {str(d.get("doc_id")) for d in research_docs.documents(run_id, with_text=False)}
    except Exception:  # noqa: BLE001
        ctx.doc_ids = None
    street = extra.get("street")
    for row in [*(getattr(street, "rows", None) or []), *(getattr(street, "views", None) or [])]:
        d = str(row.get("report_date") or row.get("as_of") or row.get("date") or "")[:10]
        if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", d):
            ctx.street_dates.append(d)
    if inherited:
        ctx.data = exdata.gather(inherited, view, **extra)
        current = {StageId(s).key: rec["payload"] for s, rec in ctx.approved.items()}
        if ctx.parents and any(rec["output_id"] not in ctx.parents for rec in ctx.approved.values()):
            ctx.current_data = exdata.gather({**inherited, **current}, view, **extra)
    return ctx
