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

from dataclasses import dataclass, field
from typing import Any

from erw.domain.models import Framing


@dataclass(frozen=True)
class SectionSpec:
    title: str
    guidance: str  # what to write, shown in the editor
    required: bool = False  # must have text before approval (when the report has sections)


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

    def section_titles(self) -> list[str]:
        return [s.title for s in self.sections]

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
                if s is not None and not str(s.get("body") or "").strip():
                    out.append(f"{self.name}: section '{spec.title}' is empty")
        return out


def _norm(text: str) -> str:
    return " ".join(str(text).lower().replace("&", "and").split())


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
        ),
        SectionSpec(
            "Key debates",
            "The questions the market argues about (use the brief's key questions) and where you stand on "
            "each, with the evidence.",
        ),
        SectionSpec(
            "Investment thesis",
            "Why the stock should re-rate (or de-rate): business drivers, competitive position, what the "
            "market is missing.",
        ),
        SectionSpec(
            "Estimates and changes",
            "Your revenue, margin and EPS estimates for the next two years and what changed since the last "
            "report; consensus beside them if you have a licensed source, otherwise say so.",
        ),
        SectionSpec(
            "Valuation and price target basis",
            "How the price target is set: method(s), key assumptions (discount rate, terminal growth or exit "
            "multiple, peer multiples) and weights. Every number traces to the approved valuation.",
            required=True,
        ),
        SectionSpec(
            "Risks to rating and price target",
            "What could stop the price target being reached, specific to this company (not generic market "
            "risk), with the direction of each.",
            required=True,
        ),
        SectionSpec("Catalysts", "Dated events that could move the stock toward or away from the target."),
        SectionSpec(
            "Disclosures and analyst certification",
            "Rating definitions, holdings / conflicts, and a certification that the views reflect the "
            "analyst's own opinion. For this personal tool: state that it is personal research, not a "
            "regulated research report.",
            required=True,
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
        ),
        SectionSpec(
            "Variant view",
            "What the price implies (reverse DCF / consensus) versus what you think, and why you are right "
            "where the market is wrong. No variant view usually means no position.",
            required=True,
        ),
        SectionSpec(
            "Thesis and key questions",
            "The thesis in three or four points, and the answer to each of the brief's key questions with "
            "its evidence.",
        ),
        SectionSpec(
            "Expected return vs hurdle",
            "Value by case and the probability-weighted value, expected return against the hurdle, and the "
            "decision scorecard result.",
        ),
        SectionSpec(
            "Downside case and risk budget",
            "How bad the downside case is, what it would take, and the position size that downside allows.",
        ),
        SectionSpec("Catalysts and timeline", "What should prove the thesis right or wrong, and by when."),
        SectionSpec(
            "Thesis breaks and exit triggers",
            "Measurable signals that would make you sell or cut the position (e.g. a KPI below a level for "
            "two quarters).",
            required=True,
        ),
        SectionSpec(
            "Pre-mortem",
            "Assume the call is wrong in 12 months: the most likely reasons, and what you would see first.",
        ),
        SectionSpec("KPIs to monitor", "The few numbers to check every quarter, with their thresholds."),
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
)

TEMPLATES: dict[str, ReportTemplate] = {t.framing.value: t for t in (BUY_SIDE, SELL_SIDE)}


def template_for(framing: Any) -> ReportTemplate:
    """Template for a brief's framing (``Framing`` or its string value); buy-side if unknown."""
    key = framing.value if isinstance(framing, Framing) else str(framing or "")
    return TEMPLATES.get(key, BUY_SIDE)


def framing_of(inherited: dict[str, Any]) -> str:
    """Framing from a stage's inherited input (the approved brief); buy-side if not set."""
    return str(((inherited or {}).get("brief") or {}).get("framing") or Framing.BUY_SIDE.value)
