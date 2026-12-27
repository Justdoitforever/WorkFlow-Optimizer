"""Stage 6 report templates: one for buy-side framing, one for sell-side (blueprint 1.4, 2.2 F).

The brief's ``framing`` (Stage 1) picks the template. Both use the same analysis; they answer a
different question for a different reader:

* **Sell-side** (broker research, published to clients): a rating from a fixed scale, a 12-month price
  target with the valuation basis behind it, the risks that could stop the target being reached, key
  debates, estimate changes, and a disclosures / analyst-certification block.
* **Buy-side** (internal memo to a portfolio manager / investment committee): own / avoid / trim with a
  conviction level, a position size, the variant view against what the market prices in, expected
  return against the hurdle, the downside case, exit triggers (thesis breaks), a pre-mortem, and the
  KPIs to monitor.

A template gives the editor its default sections (each with writing guidance), the rating choices and
labels, and the framing's approval checks (``issues``): the rating must come from the template's scale,
the template's required fields must be filled, and a required section must have text when the report
has it. Older reports (one ``report_doc``, or another outline) still load and approve.

This is a learning tool for personal research, not a compliance system: the sell-side template mirrors
the structure regulated research uses (e.g. price-target basis and risks, analyst certification) but
nothing here makes a report compliant with FINRA Rule 2241 or Regulation AC.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

from erw.domain.models import Framing


@dataclass(frozen=True)
class SectionSpec:
    title: str
    guidance: str  # what to write, shown in the editor
    required: bool = False  # must have text before approval (when the report has sections)
    # what the drafting engine (erw.services.report_draft) writes here: summary | business | industry |
    # debates | thesis | variant | estimates | financials | valuation | expected_return | risks | downside
    # | catalysts | exit | premortem | kpis | esg | disclosures
    topic: str = ""
    # an optional section (ReportTemplate.optional): the title of the section it goes before ("" = last),
    # and whether the drafting engine writes its short version (a sell-side note's ESG paragraph)
    before: str = ""
    short: bool = False


@dataclass(frozen=True)
class FieldSpec:
    key: str  # ViewOutput field
    label: str  # how this template names it
    min_items: int = 1  # for list fields
    required: bool = True


@dataclass(frozen=True)
class ReportTemplate:
    framing: Framing
    name: str
    reader: str
    purpose: str
    rating_label: str
    rating_options: tuple[str, ...]
    target_label: str
    sections: tuple[SectionSpec, ...]
    fields: tuple[FieldSpec, ...]
    disclaimer_extra: str = ""
    labels: dict[str, str] = field(default_factory=dict)  # ViewOutput field -> label in this template
    # a layout other than the framing's own (ViewOutput.layout): "" for the framing's default template
    layout: str = ""
    rubric: str = ""  # the report-quality rubric this template is scored on by default
    # sections the analyst can choose to add (ViewOutput.optional_sections lists their topics)
    optional: tuple[SectionSpec, ...] = ()

    @property
    def key(self) -> str:
        return self.layout or self.framing.value

    def with_options(self, chosen: Any) -> ReportTemplate:
        """This template with the optional sections the analyst chose (by topic), each placed before
        the section it names. Unknown topics, or a template without options, change nothing."""
        want = {str(x) for x in chosen or ()}
        picks = [o for o in self.optional if o.topic in want]
        if not picks:
            return self
        sections = list(self.sections)
        for o in picks:
            at = next((i for i, x in enumerate(sections) if _norm(x.title) == _norm(o.before)), len(sections))
            sections.insert(at, o)
        return replace(self, sections=tuple(sections))

    def section_titles(self) -> list[str]:
        return [s.title for s in self.sections]

    def topic_of(self, title: str) -> str:
        """The drafting topic of a section of this template ("" for a section it does not define)."""
        t = _norm(title)
        return next((s.topic for s in self.sections if _norm(s.title) == t), "")

    def guidance(self, title: str) -> str:
        t = _norm(title)
        return next((s.guidance for s in self.sections if _norm(s.title) == t), "")

    def label(self, key: str, default: str = "") -> str:
        return self.labels.get(key) or next((f.label for f in self.fields if f.key == key), default or key)

    def issues(self, view: dict[str, Any]) -> list[str]:
        """What this framing still needs before the report can be approved."""
        out: list[str] = []
        rating = str(view.get("rating_or_conviction") or "").strip()
        if not rating:
            out.append(f"{self.name}: {self.rating_label.lower()} is empty")
        elif rating not in self.rating_options:
            out.append(
                f"{self.name}: {self.rating_label.lower()} must be one of: {', '.join(self.rating_options)}"
            )
        for f in self.fields:
            if not f.required:
                continue
            value = view.get(f.key)
            if isinstance(value, list):
                n = len(
                    [v for v in value if str(v if not isinstance(v, dict) else v.get("event", v)).strip()]
                )
                if n < f.min_items:
                    need = f"at least {f.min_items}" if f.min_items > 1 else "at least one"
                    out.append(f"{self.name}: {f.label.lower()} needs {need}")
            elif value is None or (isinstance(value, str) and not value.strip()):
                out.append(f"{self.name}: {f.label.lower()} is empty")
        sections = [s for s in view.get("sections") or [] if isinstance(s, dict)]
        if sections:
            by_title = {_norm(s.get("title", "")): s for s in sections}
            for spec in self.sections:
                if not spec.required:
                    continue
                s = by_title.get(_norm(spec.title))
                # a required section must have text when the report has it; reports started from another
                # outline (or with renamed sections) are not blocked: the required fields cover the content
                if s is not None and not substantive(str(s.get("body") or ""), spec.guidance):
                    out.append(f"{self.name}: section '{spec.title}' is empty")
        return out


def _norm(text: str) -> str:
    return " ".join(str(text).lower().replace("&", "and").split())


# A placeholder line: a TODO / TBD / "[to come]" marker, or the skeleton's "your conclusion" prompts
_PLACEHOLDER = re.compile(
    r"^\s*(?:[-*>]\s*)?(?:\*\*)?(?:(?:todo|tbd|placeholder)\b|\[(?:to come|tbd|todo|insert)[^\]]*\]).*$",
    re.I | re.M,
)
_PROMPT = re.compile(r"\bTODO\b[^.\n]*[.:]?", re.I)


def substantive(body: str, guidance: str = "") -> str:
    """The text of a section without placeholders: TODO / TBD lines, inline "TODO: ..." prompts and the
    template's own "what to write" guidance pasted in. "" when nothing real is left, so a skeleton or an
    accepted outline never satisfies a "section is empty" check."""
    text = _PLACEHOLDER.sub("", str(body or ""))
    text = _PROMPT.sub("", text)
    if guidance:
        text = text.replace(guidance, "")
    return text.strip() if re.search(r"[A-Za-z]{2,}", text) else ""


SELL_SIDE = ReportTemplate(
    framing=Framing.SELL_SIDE,
    name="Sell-side report",
    reader="Clients of a broker; published widely",
    purpose="A rating and a 12-month price target, the valuation basis for the target and the risks to it.",
    rating_label="Rating",
    rating_options=("Buy", "Overweight", "Hold", "Neutral", "Underweight", "Sell"),
    target_label="12-month price target",
    sections=(
        SectionSpec(
            "Investment summary",
            "Rating, 12-month price target and the upside or downside to it, in two or three sentences, then "
            "the two or three reasons. The first paragraph is what most readers read.",
            required=True,
            topic="summary",
        ),
        SectionSpec(
            "Key debates",
            "The questions the market argues about (use the brief's key questions) and where you stand on "
            "each, with the evidence.",
            topic="debates",
        ),
        SectionSpec(
            "Investment thesis",
            "Why the stock should re-rate (or de-rate): business drivers, competitive position, what the "
            "market is missing.",
            topic="thesis",
        ),
        SectionSpec(
            "Business description",
            "What the company sells, to whom, how it is organised (segments with their share of revenue and "
            "growth) and how it makes money. From the 10-K and the approved history.",
            topic="business",
        ),
        SectionSpec(
            "Industry and competitive position",
            "The industry's drivers and outside factors, the competitors that matter (named by management "
            "and by the brokers) and how the company compares with them.",
            topic="industry",
        ),
        SectionSpec(
            "Estimates and changes",
            "Your revenue, margin and EPS estimates for the next two years and what changed since the last "
            "report; consensus beside them if you have a licensed source, otherwise say so.",
            topic="estimates",
        ),
        SectionSpec(
            "Valuation and price target basis",
            "How the price target is set: method(s), key assumptions (discount rate, terminal growth or exit "
            "multiple, peer multiples) and weights. Every number traces to the approved valuation.",
            required=True,
            topic="valuation",
        ),
        SectionSpec(
            "Risks to rating and price target",
            "What could stop the price target being reached, specific to this company (not generic market "
            "risk), with the direction of each.",
            required=True,
            topic="risks",
        ),
        SectionSpec(
            "Catalysts",
            "Dated events that could move the stock toward or away from the target.",
            topic="catalysts",
        ),
        SectionSpec(
            "Disclosures and analyst certification",
            "Rating definitions, holdings / conflicts, and a certification that the views reflect the "
            "analyst's own opinion. For this personal tool: state that it is personal research, not a "
            "regulated research report.",
            required=True,
            topic="disclosures",
        ),
    ),
    fields=(
        FieldSpec("price_target", "12-month price target"),
        FieldSpec("risks", "Risks to the price target", min_items=2),
        FieldSpec("catalysts", "Catalysts"),
        FieldSpec("market_view", "Market expectations / consensus"),
    ),
    disclaimer_extra=(
        "Analyst certification: the views expressed accurately reflect the author's personal views about "
        "the subject company and its securities. Not a research report of a FINRA member firm."
    ),
    labels={
        "rating_or_conviction": "Rating",
        "price_target": "12-month price target",
        "fair_value_range": "Bear / bull value range",
        "variant_view": "Where we differ from consensus",
        "thesis_breaks": "What would make us change the rating",
    },
    rubric="sell_side_note",
    optional=(
        SectionSpec(
            "ESG and governance",
            "Optional. A short paragraph: the ESG factors material to this industry, the governance view "
            "(board, pay alignment, ownership) and whether any of it is a risk to the price target. From "
            "the ESG and governance facts accepted in Stage 2.",
            topic="esg",
            before="Catalysts",
            short=True,
        ),
    ),
)

# The CFA Institute Research Challenge written report: a sell-side style call (rating, 12-month target)
# laid out under the competition's scored headings (business description, industry overview and
# competitive positioning, investment summary, valuation, financial analysis, investment risks, ESG).
CFA_RESEARCH_CHALLENGE = ReportTemplate(
    framing=Framing.SELL_SIDE,
    layout="cfa_research_challenge",
    name="CFA Research Challenge report",
    reader="Research Challenge judges; written like an initiation for investors",
    purpose="A buy / hold / sell call with a 12-month target, under the competition's scored headings.",
    rating_label="Recommendation",
    rating_options=("Buy", "Overweight", "Hold", "Neutral", "Underweight", "Sell"),
    target_label="12-month price target",
    sections=(
        SectionSpec(
            "Investment summary",
            "The recommendation, target and upside, then the thesis in three to five points with the "
            "valuation and the main risks. Judges read this first.",
            required=True,
            topic="summary",
        ),
        SectionSpec(
            "Business description",
            "What the company sells, to whom, its segments with their share of revenue and growth, and how "
            "it makes money (revenue and cost drivers).",
            topic="business",
        ),
        SectionSpec(
            "Industry overview and competitive positioning",
            "Industry size, growth and drivers, the competitors that matter, and the company's position and "
            "advantages against them.",
            topic="industry",
        ),
        SectionSpec(
            "Investment thesis and variant view",
            "Where your view differs from the market's (consensus and the brokers), why, and what would "
            "prove you right or wrong; the key debates with both sides.",
            topic="thesis",
        ),
        SectionSpec(
            "Financial analysis",
            "History and forecast: growth, profitability, cash generation, the balance sheet and returns on "
            "capital, with your estimates beside consensus.",
            topic="financials",
        ),
        SectionSpec(
            "Valuation",
            "Methods and why they fit, key assumptions (discount rate, terminal value, multiples), the "
            "scenarios and the sensitivity of the target.",
            required=True,
            topic="valuation",
        ),
        SectionSpec(
            "Investment risks",
            "The company-specific risks with probability, impact and mitigation, and how each would show up "
            "in the downside case.",
            required=True,
            topic="risks",
        ),
        SectionSpec(
            "Environmental, social and governance",
            "The material ESG factors for this company, the board, management pay and ownership, from the "
            "proxy statement and the 10-K.",
            topic="esg",
        ),
        SectionSpec(
            "Catalysts",
            "Dated events that could move the stock toward or away from the target.",
            topic="catalysts",
        ),
        SectionSpec(
            "Disclosures",
            "Personal research for the competition, not a regulated research report; sources and conflicts.",
            required=True,
            topic="disclosures",
        ),
    ),
    fields=SELL_SIDE.fields,
    disclaimer_extra=SELL_SIDE.disclaimer_extra,
    labels=dict(SELL_SIDE.labels) | {"rating_or_conviction": "Recommendation"},
    rubric="cfa_research_challenge",
)

BUY_SIDE = ReportTemplate(
    framing=Framing.BUY_SIDE,
    name="Buy-side memo",
    reader="Portfolio manager / investment committee (internal)",
    purpose="Whether to own it, how much, and what would make us sell: a decision, not a publication.",
    rating_label="Recommendation and conviction",
    rating_options=(
        "Own — high conviction",
        "Own — medium conviction",
        "Neutral (no position) — low conviction",
        "Avoid",
        "Trim",
        "Exit",
    ),
    target_label="Value per share (probability-weighted)",
    sections=(
        SectionSpec(
            "Recommendation and sizing",
            "Own / avoid / trim / exit, conviction, proposed position size and entry level. One paragraph "
            "a portfolio manager can act on.",
            required=True,
            topic="summary",
        ),
        SectionSpec(
            "Variant view",
            "What the price implies (reverse DCF / consensus) versus what you think, and why you are right "
            "where the market is wrong. No variant view usually means no position.",
            required=True,
            topic="variant",
        ),
        SectionSpec(
            "Thesis and key questions",
            "The thesis in three or four points, and the answer to each of the brief's key questions with "
            "its evidence.",
            topic="thesis",
        ),
        SectionSpec(
            "Expected return vs hurdle",
            "Value by case and the probability-weighted value, expected return against the hurdle, and the "
            "decision scorecard result.",
            topic="expected_return",
        ),
        SectionSpec(
            "Downside case and risk budget",
            "How bad the downside case is, what it would take, and the position size that downside allows.",
            topic="downside",
        ),
        SectionSpec(
            "Catalysts and timeline",
            "What should prove the thesis right or wrong, and by when.",
            topic="catalysts",
        ),
        SectionSpec(
            "Thesis breaks and exit triggers",
            "Measurable signals that would make you sell or cut the position (e.g. a KPI below a level for "
            "two quarters).",
            required=True,
            topic="exit",
        ),
        SectionSpec(
            "Pre-mortem",
            "Assume the call is wrong in 12 months: the most likely reasons, and what you would see first.",
            topic="premortem",
        ),
        SectionSpec(
            "KPIs to monitor", "The few numbers to check every quarter, with their thresholds.", topic="kpis"
        ),
    ),
    fields=(
        FieldSpec("position_size", "Position size"),
        FieldSpec("variant_view", "Variant view"),
        FieldSpec("thesis_breaks", "Thesis breaks / exit triggers"),
        FieldSpec("premortem", "Pre-mortem"),
        FieldSpec("kpis_to_monitor", "KPIs to monitor"),
    ),
    labels={
        "rating_or_conviction": "Recommendation and conviction",
        "price_target": "Value per share (probability-weighted)",
        "fair_value_range": "Downside / upside value range",
        "market_view": "What the price implies",
        "risks": "Risks",
    },
    rubric="buy_side_memo",
)

TEMPLATES: dict[str, ReportTemplate] = {t.framing.value: t for t in (BUY_SIDE, SELL_SIDE)}
# report layouts the analyst can pick in Stage 6 (ViewOutput.layout), each for one framing
LAYOUTS: dict[str, ReportTemplate] = {t.layout: t for t in (CFA_RESEARCH_CHALLENGE,)}


UPDATE_LAYOUT = "earnings_update"


def update_note(base: ReportTemplate) -> ReportTemplate:
    """The earnings update note for a framing: a short "first take" after results. It keeps the
    framing's rating scale, target label and disclosures, and replaces the sections with the update's
    own (drafted by erw.services.report_draft.update). The same for any company and industry."""
    disclosures = next((s for s in base.sections if s.topic == "disclosures"), None)
    target = next((f for f in base.fields if f.key == "price_target"), None)
    sections = [
        SectionSpec(
            "Results versus our estimate and consensus",
            "The reported lines of the new quarter or year: the change on a year earlier, and the beat or "
            "miss against our earlier estimate and the Street's, each with its accounting basis.",
            required=True,
            topic="update_results",
        ),
        SectionSpec(
            "Guidance changes",
            "What management raised, lowered, narrowed, added or left unchanged, from the release and the "
            "call, against the guidance in our earlier model.",
            topic="update_guidance",
        ),
        SectionSpec(
            "Estimate changes",
            "Our estimates after the results against the earlier approved ones: old, new and % change.",
            topic="update_estimates",
        ),
        SectionSpec(
            "What changed in the thesis",
            "Whether the results support or challenge the thesis, and which thesis breakers to recheck.",
            topic="update_thesis",
        ),
        SectionSpec(
            f"{base.rating_label.split(' and ')[0]} and price target",
            f"Whether the {base.rating_label.lower()} and the target hold after the results, and why.",
            required=True,
            topic="update_rating",
        ),
        SectionSpec(
            "Catalysts",
            "The next dated events that could move the stock toward or away from the target.",
            topic="catalysts",
        ),
    ]
    if disclosures is not None:
        sections.append(disclosures)
    return replace(
        base,
        name="Earnings update note",
        reader=base.reader,
        purpose="A first take after results: what was reported against expectations, and what it changes.",
        sections=tuple(sections),
        fields=tuple(f for f in (target, FieldSpec("catalysts", "Catalysts")) if f is not None),
        layout=UPDATE_LAYOUT,
        optional=(),
    )


def template_for(framing: Any, layout: str = "", options: Any = ()) -> ReportTemplate:
    """Template for a brief's framing (``Framing`` or its string value); buy-side if unknown. ``layout``
    (the report's ``layout`` field) picks another layout of the same framing, e.g. the CFA Research
    Challenge report for a sell-side call; a layout of another framing is ignored. The earnings update
    note (``UPDATE_LAYOUT``) exists for every framing."""
    key = framing.value if isinstance(framing, Framing) else str(framing or "")
    base = TEMPLATES.get(key, BUY_SIDE)
    if str(layout or "") == UPDATE_LAYOUT:
        return update_note(base)
    alt = LAYOUTS.get(str(layout or ""))
    t = alt if alt is not None and alt.framing == base.framing else base
    return t.with_options(options)


def layouts_for(framing: Any) -> list[ReportTemplate]:
    """The framing's own template first, then the other layouts the analyst can choose for it."""
    base = template_for(framing)
    return [base, *(t for t in LAYOUTS.values() if t.framing == base.framing)]


def framing_of(inherited: dict[str, Any]) -> str:
    """Framing from a stage's inherited input (the approved brief); buy-side if not set."""
    return str(((inherited or {}).get("brief") or {}).get("framing") or Framing.BUY_SIDE.value)


def report_template(view: dict[str, Any] | None, inherited: dict[str, Any]) -> ReportTemplate:
    """The template a Stage 6 report follows: the brief's framing and the report's chosen layout."""
    view = view or {}
    return template_for(framing_of(inherited), str(view.get("layout") or ""), view.get("optional_sections"))
