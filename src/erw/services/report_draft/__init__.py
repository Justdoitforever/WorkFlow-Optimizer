"""The Stage 6 drafting engine: a complete first draft of the report from the run's approved data.

Rule-based, no AI model. :func:`draft` writes every section of the report's template (sell-side note,
CFA Research Challenge layout or buy-side memo, :mod:`erw.domain.stages.stage6_templates`) from:

* the approved Stage 1-5 outputs (history, forecast, valuation, peers, drivers, KPIs);
* the company's 10-K (business, risk factors, MD&A) and proxy statement (DEF 14A) on SEC EDGAR;
* the run's uploaded documents (broker reports and transcripts) and the Street estimates read from them.

Every sentence is a claim with its type (reported fact, consensus, guidance, model assumption, or the
analyst's judgment) and its evidence (stage output, filing link with a text fragment, document page), so
the editor shows what is fact and what is drafted opinion. Nothing is approved here: the Stage 6 agent
turns the draft into proposals the analyst accepts, edits or rejects, and the opinion sections (thesis,
variant view, debates, rating) are labelled "draft for your judgment".

A source that cannot be read is reported in the draft and in the agent's notes, and nothing is drafted
from it (``Sources.problems``).

**AI hook.** :data:`REWRITER` is ``None`` and nothing sets it. An AI model could later rewrite drafted
sentences for style: set it to a callable ``(sentence, claim_type, section_title) -> sentence``. The
engine applies it per claimed sentence and keeps each sentence's claim type and evidence, so a rewrite
never loses its label. Every rewrite is checked before it is used (:func:`same_figures`): a sentence whose
numbers, dates, fiscal years or exhibit references differ from the rule-based one is not used, and the
rule-based sentence stays. The report checks then compare every number with the approved model as usual.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from erw.domain.stages.stage6_templates import ReportTemplate, substantive
from erw.engine import basis as bs
from erw.ingest import name_check
from erw.services.report_draft import analysis, answers, catalysts, esg, risks, sections, update
from erw.services.report_draft import text as tx
from erw.services.report_draft.sources import Sources, load
from erw.services.report_draft.writer import Refs, Writer, link_exhibits, money, pct

__all__ = ["REWRITER", "Draft", "DraftSection", "Refs", "Sources", "draft", "link_section", "load"]

REWRITER: Callable[[str, str, str], str] | None = None

OPINION_LABEL = (
    "Draft for your judgment: drafted by rule from the approved model; edit it into your own view."
)
FACT_LABEL = "Drafted from approved data and the filings: every sentence is labelled with its source."


@dataclass
class DraftSection:
    id: str
    topic: str
    title: str
    body: str
    claims: list[dict[str, Any]]
    opinion: bool
    after: list[str]

    @property
    def label(self) -> str:
        return OPINION_LABEL if self.opinion else FACT_LABEL

    def proposal_value(self) -> dict[str, Any]:
        """The ``draft_sections[]`` value (erw.services.report_doc.merge_drafts reads it)."""
        return {
            "title": self.title,
            "body": self.body,
            "label": self.label,
            "id": self.id,
            "_after": self.after,
            "_claims": self.claims,
        }


@dataclass
class Draft:
    title: str
    sections: list[DraftSection]
    rating: str  # suggested by rule (or the report's own); judgment
    fields: dict[str, Any]
    catalysts: list[catalysts.Catalyst]
    risks: list[risks.Risk]
    differences: list[analysis.Difference]
    debates: list[analysis.Debate]
    problems: list[str] = field(default_factory=list)
    conclusions: dict[int, str] = field(default_factory=dict)  # stage -> drafted conclusion (judgment)
    names: list[str] = field(default_factory=list)  # the company's names (not evidence for an answer)
    _answerer: answers.Answerer | None = field(default=None, repr=False)

    def conclusion(self, stage: int) -> str:
        """A drafted conclusion for a key question assigned to ``stage`` ("" when none fits)."""
        return self.conclusions.get(stage) or ""

    def answer(self, question: str) -> answers.Answer:
        """A key question's own answer, from the draft's labelled sentences that bear on it; a sentence
        given to one question is not given to another (erw.services.report_draft.answers). Ask the
        questions in the brief's order."""
        if self._answerer is None:
            self._answerer = answers.Answerer(self.sections, self.names)
        return self._answerer.answer(question)

    @property
    def matrix_settings(self) -> str:
        return "\n".join(r.matrix_line for r in self.risks)


WRITERS: dict[str, Callable[..., Writer]] = {
    "summary": sections.summary,
    "business": sections.business,
    "industry": sections.industry,
    "debates": sections.debates_section,
    "thesis": sections.thesis,
    "variant": sections.variant,
    "estimates": sections.estimates,
    "financials": lambda c: sections.estimates(c, full=True),
    "valuation": sections.valuation,
    "expected_return": sections.expected_return,
    "risks": sections.risks,
    "downside": sections.downside,
    "catalysts": sections.catalysts,
    "exit": sections.exit_triggers,
    "premortem": sections.premortem,
    "kpis": sections.kpis_monitor,
    "esg": sections.esg,
    "disclosures": sections.disclosures,
    **update.WRITERS,  # the earnings update note's own sections
}
# section topic -> the stage whose justified reasonableness flags it carries as assumption support
SUPPORT_STAGE = {"estimates": 4, "financials": 4, "valuation": 5}


def draft(
    src: Sources, template: ReportTemplate, view: dict[str, Any] | None = None, *, exhibit_marks: bool = False
) -> Draft:
    """The whole first draft for ``template``. Pure apart from :data:`REWRITER` (None by default).

    ``exhibit_marks``: keep the chart markers (``[[chart:revenue]]``, :meth:`Writer.cite`) in section
    bodies and claims, for the caller to turn into exhibit tags once it knows the report's exhibits
    (:func:`link_section`); by default they are dropped."""
    view = view or {}
    f = analysis.fin(src)
    diffs = analysis.differences(src, f)
    deb = analysis.debates(src)
    rk = risks.build(src, f)
    cats = catalysts.build(src)
    es = esg.read(src)
    framing = template.framing.value
    d = src.data
    value = d.target or d.weighted
    upside = value / d.price - 1 if value and d.price else None
    rating = str(view.get("rating_or_conviction") or "").strip() or sections.suggested_rating(framing, upside)
    if rating and rating not in template.rating_options:
        rating = ""
    c = sections.Ctx(src, f, diffs, deb, rk, cats, es, framing, rating)
    c.has_variant_section = "variant" in [s.topic for s in template.sections]
    topics = [s.topic for s in template.sections]
    out: list[DraftSection] = []
    for i, spec in enumerate(template.sections):
        if not spec.topic or spec.topic not in WRITERS:
            continue
        if spec.topic == "disclosures":
            w = sections.disclosures(c, template.disclaimer_extra)
        elif spec.topic == "esg" and spec.short:
            w = sections.esg(c, short=True)  # the optional ESG paragraph of a sell-side note
        else:
            w = WRITERS[spec.topic](c)
        if spec.topic in SUPPORT_STAGE:  # the analyst's justified reasonableness flags
            sections.assumption_support(c, w, SUPPORT_STAGE[spec.topic])
        if spec.topic == "thesis" and "debates" not in topics and deb:
            w.lead("Key debates")
            w.end()
            dw = sections.debates_section(c)
            w.blocks += dw.blocks
            w.claims += dw.claims
        body = w.body()
        if not substantive(body):
            continue
        claims = w.claims
        if not exhibit_marks:
            body = link_exhibits(body, {})
            claims = [{**cl, "text": link_exhibits(str(cl.get("text") or ""), {})} for cl in claims]
        if REWRITER is not None:
            body, claims = _rewrite(body, claims, spec.title)
        claims = [_dated(cl, src) for cl in claims]
        out.append(
            DraftSection(
                id=f"s{i + 1}",
                topic=spec.topic,
                title=spec.title,
                body=body,
                claims=claims,
                opinion=spec.topic in sections.OPINION or spec.topic in update.OPINION,
                after=[s.title for s in template.sections[:i]],
            )
        )
    title = _title(src, d, rating)
    return Draft(
        title,
        out,
        rating,
        _fields(c, template),
        cats,
        rk,
        diffs,
        deb,
        [*src.problems, *src.notes],
        _conclusions(c),
        names=[*tx.names_of(src.company, src.ticker), src.short],
    )


def _dated(claim: dict[str, Any], src: Sources) -> dict[str, Any]:
    """A consensus claim with the date its consensus was taken (``as_of``): the newest report date among
    the broker documents it cites, else the run's as-of date (when its Street figures were read). A claim
    of another type, or one already dated, is returned as it is; with no date known none is made up, and
    the report checks then say the claim has none."""
    if claim.get("claim_type") != "consensus" or claim.get("as_of"):
        return claim
    cited = {str(e) for e in claim.get("evidence_ids") or []}
    dates = sorted(
        str(rec.get("report_date") or "")[:10]
        for rec in src.docs
        if str(rec.get("doc_id") or "") in cited and str(rec.get("report_date") or "").strip()
    )
    when = dates[-1] if dates else str(getattr(src.data, "as_of", "") or "")[:10]
    return {**claim, "as_of": when} if when else claim


def _conclusions(c: sections.Ctx) -> dict[int, str]:
    """One drafted sentence per stage, for the key questions: the target (5), the biggest difference
    from the Street or the growth path (4), the history's trend (3), the competitive position (2)."""
    pts = sections.thesis_points(c)
    out: dict[int, str] = {}

    def first(pred: Callable[[str], bool]) -> str:
        return next((p[0] for p in pts if pred(p[0])), "")

    out[5] = first(lambda t: "target" in t or "DCF" in t)
    out[4] = first(lambda t: "Street" in t or "broker" in t or "consensus" in t or "base case growth" in t)
    out[3] = first(lambda t: "compound rate" in t or "operating margin" in t)
    moat = str((c.d.business or {}).get("moat") or "").strip()
    if moat:
        out[2] = f"Our read of the competitive position: {moat.rstrip('.')}."
    out[6] = pts[0][0] if pts else ""
    return {k: (v if v.endswith(".") else v + ".") for k, v in out.items() if v}


def link_section(value: dict[str, Any], chart_ids: dict[str, str]) -> dict[str, Any]:
    """A drafted section's proposal value (:meth:`DraftSection.proposal_value`) with its chart markers
    turned into exhibit tags: ``chart_ids`` maps a chart key to the id of its exhibit in the report (or
    proposed with it). Markers with no exhibit are dropped; each claim gets the same text as the body."""
    out = dict(value)
    out["body"] = link_exhibits(str(value.get("body") or ""), chart_ids)
    out["_claims"] = [
        {**cl, "text": link_exhibits(str(cl.get("text") or ""), chart_ids)}
        for cl in value.get("_claims") or []
        if isinstance(cl, dict)
    ]
    return out


def _title(src: Sources, d: Any, rating: str) -> str:
    who = f"{src.company} ({src.ticker})" if src.ticker else src.company
    if d.target and d.price:
        return (
            f"{who}: {rating + ', ' if rating else ''}12-month target {money(d.target)} "
            f"({pct(d.target / d.price - 1, 0, sign=True)})"
        )
    if d.weighted and d.price:
        return f"{who}: value {money(d.weighted)} per share ({pct(d.weighted / d.price - 1, 0, sign=True)})"
    return f"{who}: research report"


def _case_targets(valuation: dict[str, Any]) -> tuple[float, float] | None:
    """Bear and bull price targets when Stage 5 set the target from a multiple: the range then spans the
    same method as the headline target, not the DCF cross-check. None when there is no such target."""
    cases = (valuation.get("price_target") or {}).get("cases") or {}
    lo, hi = ((cases.get(k) or {}).get("target") for k in ("downside", "upside"))
    ok = [float(x) for x in (lo, hi) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0]
    return (ok[0], ok[1]) if len(ok) == 2 else None


def _fields(c: sections.Ctx, template: ReportTemplate) -> dict[str, Any]:
    d = c.d
    out: dict[str, Any] = {}
    if d.target:
        out["price_target"] = round(float(d.target), 2)
    lo, hi = _case_targets(d.valuation) or (d.case_value("downside"), d.case_value("upside"))
    if lo is not None and hi is not None:
        out["fair_value_range"] = [round(min(lo, hi), 2), round(max(lo, hi), 2)]
    if c.rating:
        out["rating_or_conviction"] = c.rating
    out["market_view"] = _market_view(c)
    vw = sections.variant(c)
    out["variant_view"] = (
        " ".join(b for b in vw.body().split("\n\n") if not b.startswith("- "))
        .replace("**Variant view.** ", "")
        .split(" **What would")[0]
        .strip()
    )
    out["thesis_breaks"] = sections.proof_points(c)
    if template.framing.value == "buy_side":
        out["kpis_to_monitor"] = [
            str(k.get("name"))
            for k in (d.business or {}).get("kpis") or []
            if isinstance(k, dict) and k.get("name") and name_check.well_formed(str(k.get("name")))
        ][:6]
        pm = sections.premortem(c).body()
        if not pm.startswith("_"):  # a note that nothing could be drafted is not a pre-mortem
            out["premortem"] = pm
    out["risks"] = [r.name for r in c.risks]
    # fields are plain text: no exhibit markers (an exhibit is cited from the section text)
    out = {k: _unmarked(v) for k, v in out.items()}
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def _unmarked(v: Any) -> Any:
    """A field value without chart markers (strings, and strings in lists)."""
    if isinstance(v, str):
        return link_exhibits(v, {})
    if isinstance(v, list):
        return [_unmarked(x) for x in v]
    return v


def _market_view(c: sections.Ctx) -> str:
    from erw.services import scorecard as sc

    parts = []
    f = c.f
    # the model's first forecast year; without a model, the Street's first full fiscal year
    street_years = sorted(
        {
            str(r.get("period"))
            for r in analysis.street_rows(c.src)
            if re.fullmatch(r"FY\d{4}", str(r.get("period") or ""))
        }
    )
    year = f.fc_years[0] if f.fc_years else (street_years[0] if street_years else "")
    if year:
        s = analysis.street(c.src, "revenue", year)
        if s:
            parts.append(f"{year} revenue: {s.who} at {analysis._fmt(s.median, 'usd_m')}")
        eps = _street_eps(c, year)
        if eps:
            parts.append(eps)
    bt = analysis.broker_targets(c.src)
    if bt.get("n"):
        parts.append(
            f"broker targets: median {money(bt['median'])} (range {money(bt['low'])} to "
            f"{money(bt['high'])}, {bt['n']} broker{'s' if bt['n'] != 1 else ''})"
        )
    st = analysis.street_target(c.src)
    if st:
        parts.append(st.text + (f", ratings {st.ratings_text}" if st.ratings else ""))
    g = sc.reverse_dcf_first_year_growth(c.d.valuation)
    if g is not None:
        parts.append(f"the share price implies {pct(g)} first-year revenue growth (reverse DCF)")
    return ("Market expectations: " + "; ".join(parts) + ".") if parts else ""


def _street_eps(c: sections.Ctx, year: str) -> str:
    """The Street's EPS for ``year`` with its basis named: non-GAAP first (the Street's usual headline),
    then GAAP, then a figure whose basis is not stated (said so)."""
    for basis in (bs.NON_GAAP, bs.GAAP, bs.UNKNOWN):
        rows = [
            r for r in analysis.street_rows(c.src) if r.get("metric") == "eps" and r.get("basis") == basis
        ]
        if not rows:
            continue
        s = analysis.street(c.src, "eps", year, basis=basis) if basis else None
        if s is None and basis == bs.UNKNOWN:
            fy = analysis._fy(year)
            vals = [
                r for r in rows if str(r.get("period")) == fy and analysis._num(r.get("value")) is not None
            ]
            if not vals:
                continue
            r = vals[0]
            return f"{year} EPS (basis not stated): {r.get('broker')} at {money(float(r['value']))}"
        if s:
            return f"{year} {bs.label(basis)} EPS: {s.who} at {money(s.median)}"
    return ""


_FIGURE = re.compile(
    r"\[\[[a-z]+:[a-z0-9_]+\]\]|\[\[ex_[0-9a-z]+\]\]|\b(?:Q[1-4] )?FY\d{2,4}[AE]?\b|"
    r"[-+]?\$?\d[\d,]*(?:\.\d+)?(?:%| ?(?:bn|m|x|pts|billion|million))?"
)


def same_figures(old: str, new: str) -> bool:
    """A rewrite says the same figures as the rule-based sentence: the same numbers (with their units),
    fiscal years, dates and exhibit references, each as often. Wording may change; figures may not."""
    return sorted(_FIGURE.findall(old)) == sorted(_FIGURE.findall(new))


def _rewrite(body: str, claims: list[dict[str, Any]], title: str) -> tuple[str, list[dict[str, Any]]]:
    """Apply :data:`REWRITER` sentence by sentence, keeping each sentence's label and evidence. A rewrite
    that changes a figure (:func:`same_figures`) is not used."""
    assert REWRITER is not None
    out = []
    for cl in claims:
        old = str(cl.get("text") or "")
        try:
            new = " ".join(str(REWRITER(old, str(cl.get("claim_type") or ""), title)).split())
        except Exception:  # noqa: BLE001 - a failing rewriter leaves the rule-based sentence
            new = old
        if new and old and old in body and same_figures(old, new):
            body = body.replace(old, new, 1)
            out.append({**cl, "text": new})
        else:
            out.append(cl)
    return body, out
