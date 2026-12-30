"""Report quality: score a Stage 6 draft against a rubric and list what is missing or thin.

Rubrics are data (``rubrics/*.json``): categories, criteria with points, and for each criterion either
checks computed from the run (``erw.services.report_quality.checks``) or ``"judgment": true``. Design
note: ``docs/design/report-quality-rubric.md``.

What the score means:

* **Checked automatically**: criteria with checks. Each check is pass (1), partial (0.5) or fail (0);
  a criterion earns its points times the average of its checks.
* **Needs your judgment**: criteria about the quality of the argument. No rule scores them. The analyst
  ticks the ones the report meets; ticked points are reported separately as self-assessed.
* **Does not apply**: a criterion whose checks do not apply to this company (or that the analyst
  excludes) is left out of the score, with the reason shown.

The score is advisory. It never blocks approval and is not part of the review gate.

The analyst's choices live in the Stage 6 payload: ``view["quality"] = {"rubric": id, "self": [criterion
ids ticked], "excluded": [criterion ids set aside]}``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from erw.services.check_result import FAIL, JUDGMENT, NA, PARTIAL, PASS, CheckResult
from erw.services.report_quality import checks as ck

RUBRIC_DIR = Path(__file__).parent / "rubrics"
EXCLUDED_BY_ANALYST = "Set aside by the analyst as not applicable to this company."


# ------------------------------------------------------------------ rubric files
@lru_cache(maxsize=1)
def topics() -> dict[str, dict[str, list[str]]]:
    raw = json.loads((RUBRIC_DIR / "topics.json").read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if isinstance(v, dict)}


@lru_cache(maxsize=1)
def rubrics() -> dict[str, dict[str, Any]]:
    """Every rubric file, by id, in display order."""
    found = []
    for path in sorted(RUBRIC_DIR.glob("*.json")):
        if path.name == "topics.json":
            continue
        r = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(r, dict) and r.get("id") and r.get("categories"):
            found.append(r)
    found.sort(key=lambda r: (r.get("order", 99), r["id"]))
    return {r["id"]: r for r in found}


def options() -> list[dict[str, str]]:
    return [{"label": r["name"], "value": rid} for rid, r in rubrics().items()]


def default_id(inherited: dict[str, Any], view: dict[str, Any] | None = None) -> str:
    """The rubric the report's template is scored on (the CFA Research Challenge layout on the CFA
    rubric), else the one the Stage 1 framing selects (each rubric lists the framings it is the default
    for)."""
    from erw.domain.stages.stage6_templates import report_template  # late: keeps this module light

    all_ = rubrics()
    own = report_template(view or {}, inherited or {}).rubric
    if (view or {}).get("layout") and own in all_:
        return own
    framing = str(((inherited or {}).get("brief") or {}).get("framing") or "buy_side")
    return next((rid for rid, r in all_.items() if framing in (r.get("default_for") or [])), next(iter(all_)))


def chosen(view: dict[str, Any], inherited: dict[str, Any]) -> dict[str, Any]:
    """The analyst's quality settings with defaults filled: {"rubric", "self", "excluded"}."""
    raw = view.get("quality")
    q: dict[str, Any] = raw if isinstance(raw, dict) else {}
    rid = str(q.get("rubric") or "")
    return {
        "rubric": rid if rid in rubrics() else default_id(inherited, view),
        "self": [str(x) for x in q.get("self") or []],
        "excluded": [str(x) for x in q.get("excluded") or []],
    }


def with_settings(
    view: dict[str, Any], rubric: str, ticked: list[str], excluded: list[str]
) -> dict[str, Any]:
    out = dict(view)
    out["quality"] = {"rubric": rubric, "self": sorted(set(ticked)), "excluded": sorted(set(excluded))}
    return out


def points(rubric: dict[str, Any]) -> float:
    return float(sum(c.get("points", 0) for cat in rubric["categories"] for c in cat["criteria"]))


# ------------------------------------------------------------------ results
@dataclass
class Criterion:
    id: str
    text: str
    points: float
    kind: str  # "auto" | "judgment" | "requirement"
    status: str  # pass | partial | fail | na | judgment
    score: float | None = None  # 0..1 for scored criteria
    checks: list[CheckResult] = field(default_factory=list)
    guidance: str = ""
    ticked: bool = False
    reason: str = ""  # why it is not applicable

    @property
    def earned(self) -> float:
        return self.points * (self.score or 0.0) if self.kind == "auto" and self.score is not None else 0.0


@dataclass
class Category:
    id: str
    name: str
    note: str
    criteria: list[Criterion]

    def _sum(self, kind: str, applicable: bool = True) -> float:
        return sum(c.points for c in self.criteria if c.kind == kind and (c.status != NA) == applicable)

    @property
    def points(self) -> float:
        return sum(c.points for c in self.criteria)

    @property
    def auto_points(self) -> float:
        return self._sum("auto")

    @property
    def earned(self) -> float:
        return sum(c.earned for c in self.criteria)

    @property
    def judgment_points(self) -> float:
        return self._sum("judgment")

    @property
    def self_points(self) -> float:
        return sum(c.points for c in self.criteria if c.kind == "judgment" and c.ticked and c.status != NA)

    @property
    def excluded_points(self) -> float:
        return sum(c.points for c in self.criteria if c.status == NA)

    @property
    def pct(self) -> float | None:
        return self.earned / self.auto_points if self.auto_points else None


@dataclass
class Gap:
    criterion: str
    category: str
    title: str
    status: str
    evidence: str
    fix: str
    stage: str
    target: str
    lost: float  # points this gap costs; 0 for unscored requirements


@dataclass
class Quality:
    rubric_id: str
    rubric_name: str
    source: str
    categories: list[Category]
    gaps: list[Gap]

    def _total(self, attr: str) -> float:
        return float(sum(getattr(c, attr) for c in self.categories))

    @property
    def auto_points(self) -> float:
        return self._total("auto_points")

    @property
    def earned(self) -> float:
        return self._total("earned")

    @property
    def judgment_points(self) -> float:
        return self._total("judgment_points")

    @property
    def self_points(self) -> float:
        return self._total("self_points")

    @property
    def excluded_points(self) -> float:
        return self._total("excluded_points")

    @property
    def pct(self) -> float | None:
        """Share of the automatically checkable points earned (0..1); None when nothing is checkable."""
        return self.earned / self.auto_points if self.auto_points else None

    @property
    def self_total(self) -> float | None:
        """Automatic points plus the analyst's own ticks, out of 100 (applicable points only)."""
        base = self.auto_points + self.judgment_points
        return 100 * (self.earned + self.self_points) / base if base else None

    @property
    def excluded(self) -> list[Criterion]:
        return [c for cat in self.categories for c in cat.criteria if c.status == NA]

    @property
    def judgment(self) -> list[Criterion]:
        return [c for cat in self.categories for c in cat.criteria if c.kind == "judgment" and c.status != NA]

    def criteria(self) -> list[Criterion]:
        return [c for cat in self.categories for c in cat.criteria]


# ------------------------------------------------------------------ evaluation
SKIP_GROUPS = ("claims",)  # the rubric has its own evidence criterion
# checks the rubric scores with a criterion of its own: an exhibit no text cites ("exhibits.referenced")
SKIP_IDS = ("exhibits.uncited",)
CONTRADICTIONS = "consistency.the_report_agrees_with_itself"  # the group of report_consistency's findings


def _consistency(
    view: dict[str, Any], inherited: dict[str, Any], run_id: str | None = None
) -> list[CheckResult] | None:
    """Results of the report-versus-model checks (``erw.services.report_checks``), one line per group.
    None when that module is not installed; the rubric then falls back to the editor's number check.

    Reads ``report_checks.results(view, inherited, run_id) -> list[CheckResult]``; an older
    ``run(view, inherited)`` whose items carry ``level`` (error / warning / unverified / pass) is read
    too. Any fail makes the group a fail, partials alone a partial; "judgment" (a number that could not
    be verified) is counted in the evidence and never scored."""
    try:
        from erw.services import report_checks as rc  # type: ignore[attr-defined,unused-ignore]

        if hasattr(rc, "results"):
            items = list(rc.results(view, inherited, run_id))
        else:
            items = list(getattr(rc.run(view, inherited), "items", None) or [])
    except Exception:  # noqa: BLE001 - absent or failing provider: use the fallback
        return None
    if not items:  # nothing to compare (no report text or no approved figures): not a pass
        return None
    level = {"error": FAIL, "warning": PARTIAL, "unverified": JUDGMENT, "pass": PASS}
    groups: dict[str, list[tuple[str, Any]]] = {}
    for item in items:
        group = str(getattr(item, "group", "") or "Consistency")
        if group.lower().startswith(SKIP_GROUPS) or str(getattr(item, "id", "")) in SKIP_IDS:
            continue
        status = str(getattr(item, "status", "") or level.get(str(getattr(item, "level", "")), ""))
        groups.setdefault(group, []).append((status, item))
    out = []
    for group, rows in groups.items():
        fails = [i for s, i in rows if s == FAIL]
        partials = [i for s, i in rows if s == PARTIAL]
        unverified = [i for s, i in rows if s == JUDGMENT]
        worst = (fails or partials or [None])[0]
        ev = f"{len(fails)} errors, {len(partials)} warnings" + (
            f", {len(unverified)} figures that could not be verified." if unverified else "."
        )
        fix = ""
        if worst is not None:
            fix = str(getattr(worst, "fix", "") or "") if isinstance(getattr(worst, "fix", ""), str) else ""
            fix = fix or str(getattr(worst, "evidence", "") or getattr(worst, "text", "") or "")
            fix = fix or str(getattr(worst, "title", ""))
        out.append(
            CheckResult(
                f"consistency.{group.lower().replace(' ', '_')}",
                FAIL if fails else PARTIAL if partials else PASS,
                group
                if group.lower().startswith("the report agrees")
                else f"Report agrees with the model: {group[:1].lower() + group[1:]}",
                ev if worst is not None else "No disagreements found.",
                fix,
                "view",
                str(getattr(worst, "target", "") or getattr(worst, "section_id", "") or "sections")
                if worst is not None
                else "",
                group=group,
            )
        )
    return out


def evaluate(
    view: dict[str, Any],
    inherited: dict[str, Any],
    *,
    rubric: str | None = None,
    data: Any = None,
    prior_reports: int | None = None,
    run_id: str | None = None,
) -> Quality:
    """Score a Stage 6 draft. ``view`` is the payload as the editor sees it (with ``sections``);
    ``inherited`` the approved Stage 1-5 payloads by stage key; ``data`` the exhibit layer's ReportData
    when the caller has it (it carries Street data and prices); ``prior_reports`` the number of earlier
    completed reports on the company. Pure: reads only what it is given."""
    inherited = inherited or {}
    settings = chosen(view, inherited)
    rid = rubric if rubric in rubrics() else settings["rubric"]
    r = rubrics()[rid]
    ctx = ck.Ctx(view=view, inherited=inherited, topics=topics(), data=data, prior_reports=prior_reports)
    ext = _consistency(view, inherited, run_id)
    if ext is not None:
        # the report against the model, and the report against itself: a criterion each
        own = [r for r in ext if r.id == CONTRADICTIONS]
        ctx.external["consistency"] = [r for r in ext if r.id != CONTRADICTIONS]
        ctx.external["contradictions"] = own
    cats = []
    for cat in r["categories"]:
        crits = [_criterion(ctx, c, settings) for c in cat["criteria"]]
        cats.append(Category(str(cat["id"]), str(cat["name"]), str(cat.get("note") or ""), crits))
    return Quality(rid, str(r["name"]), str(r.get("source") or ""), cats, _gaps(cats))


def _criterion(ctx: ck.Ctx, spec: dict[str, Any], settings: dict[str, Any]) -> Criterion:
    cid, text, pts = str(spec["id"]), str(spec["text"]), float(spec.get("points", 0))
    judgment = bool(spec.get("judgment"))
    kind = "judgment" if judgment else "auto" if pts > 0 else "requirement"
    base = Criterion(
        cid, text, pts, kind, JUDGMENT if judgment else NA, guidance=str(spec.get("guidance") or "")
    )
    if cid in settings["excluded"]:
        base.status, base.reason = NA, EXCLUDED_BY_ANALYST
        return base
    why = ck.not_applicable(ctx, spec)
    if why:
        base.status, base.reason = NA, why
        return base
    if judgment:
        base.ticked = cid in settings["self"]
        return base
    results: list[CheckResult] = []
    for i, chk in enumerate(spec.get("checks") or []):
        results += ck.run(ctx, chk, f"{cid}#{i + 1}", text)
    base.checks = results
    scored = [x.score for x in results if x.score is not None]
    if not scored:
        base.status = NA
        base.reason = next((x.reason for x in results if x.reason), "No check applies to this company.")
        return base
    base.score = sum(scored) / len(scored)
    base.status = PASS if base.score >= 0.999 else FAIL if base.score <= 0.001 else PARTIAL
    return base


def _gaps(cats: list[Category]) -> list[Gap]:
    """Everything short of a pass, biggest loss of points first, then unscored requirements (fails
    before partials). A check that fails only because a section is missing or empty is folded into
    that section's own gap (its points are added there), so one missing section is one gap."""
    out: list[Gap] = []
    by_section: dict[str, Gap] = {}
    waiting: list[tuple[str, Gap]] = []
    for cat in cats:
        for c in cat.criteria:
            if c.kind == "judgment" or c.status in (PASS, NA):
                continue
            n = len([x for x in c.checks if x.score is not None]) or 1
            for x in c.checks:
                if x.status not in (FAIL, PARTIAL):
                    continue
                lost = c.points * (1 - (x.score or 0.0)) / n
                gap = Gap(c.id, cat.name, x.title, x.status, x.evidence, x.fix, x.stage, x.target, lost)
                kind, _, topic = x.group.partition(":")
                if kind == "needs":
                    waiting.append((topic, gap))
                    continue
                if kind == "section":
                    by_section.setdefault(topic, gap)
                out.append(gap)
    for topic, gap in waiting:
        host = by_section.get(topic)
        if host is None:
            out.append(gap)
        else:
            host.lost += gap.lost
    out.sort(key=lambda g: (-g.lost, g.status != FAIL))
    return out


# ------------------------------------------------------------------ one-line summaries
def summary(q: Quality) -> dict[str, Any]:
    """Numbers for a one-line display: {"rubric", "pct", "gaps", "judgment_points", "self_points", "text"}."""
    scored = [g for g in q.gaps if g.lost > 0]
    pct = q.pct
    if pct is None:
        text = f"Quality ({q.rubric_name}): nothing can be checked yet"
    else:
        text = (
            f"Quality score {round(100 * pct)}% of what can be checked automatically "
            f"({q.rubric_name}): {len(scored)} gap{'' if len(scored) == 1 else 's'}"
        )
        if q.judgment_points:
            text += (
                f"; {q.judgment_points:g} of {q.auto_points + q.judgment_points:g} points need your judgment"
            )
    return {
        "rubric": q.rubric_name,
        "pct": pct,
        "gaps": len(scored),
        "judgment_points": q.judgment_points,
        "self_points": q.self_points,
        "text": text,
    }


def summary_line(
    view: dict[str, Any],
    inherited: dict[str, Any],
    run_id: str | None = None,
    rubric: str | None = None,
    data: Any = None,
) -> str | None:
    """One information line for places outside the editor (approval checklist, Coverage). None when
    there is no report to score. Never an approval issue: the score is advisory. ``data``: the exhibit
    layer's ReportData when the caller has it; without it the run's Street data and price history are
    not seen, so exhibits that need them count as unavailable."""
    if not view or not (view.get("sections") or view.get("report_doc")):
        return None
    from erw.services import report_doc as rd

    try:
        return str(
            summary(
                evaluate(rd.ensure_sections(view), inherited or {}, rubric=rubric, data=data, run_id=run_id)
            )["text"]
        )
    except Exception:  # noqa: BLE001 - an information line must never break its host
        return None
