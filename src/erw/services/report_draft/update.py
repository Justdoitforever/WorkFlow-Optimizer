"""The earnings update note: a short "first take" after results, drafted by rule from the updated model.

Sections (the ``earnings_update`` layout, :func:`erw.domain.stages.stage6_templates.update_note`):

* **Results versus our estimate and consensus**: each reported line of the new period, its change on a
  year earlier, and the beat or miss against our earlier approved estimate and the Street's figure, each
  with its accounting basis in the label (:func:`erw.services.update_run.results`);
* **Guidance changes**: accepted guidance in the updated model against the earlier one;
* **Estimate changes**: old, new and % change, in the words of the estimate-changes exhibit;
* **What changed in the thesis** and **Rating and price target**: drafts for the analyst's judgment.

Every sentence is a labelled claim with its evidence, like the rest of the drafting engine. Where there
is nothing to compare with (no earlier estimate for the quarter, a Street figure on another basis or
dated after the results, no new period in the approved history) the note says so and states no beat or
miss: nothing is filled in.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from erw.ingest.release_tables import MARK as RELEASE_MARK
from erw.services import update_run as ur
from erw.services.report_draft import analysis, sections
from erw.services.report_draft.sections import Ctx
from erw.services.report_draft.writer import (
    ASSUMPTION,
    CONSENSUS,
    FACT,
    GUIDANCE,
    JUDGMENT,
    SOURCE,
    Writer,
    join_names,
    money,
    musd,
    pct,
)

OPINION = {"update_thesis", "update_rating"}
NOT_AN_UPDATE = (
    "_This run is not linked to an earlier approved run, so there are no earlier estimates, guidance or "
    "rating to compare with. An update note is drafted in an update run: start one from a completed run "
    "when new results are filed (the notice on the run, or Coverage)._"
)
POSITIVE, NEUTRAL, NEGATIVE = (
    ("buy", "overweight", "own"),
    ("hold", "neutral"),
    ("sell", "underweight", "avoid"),
)


def _u(c: Ctx) -> dict[str, Any] | None:
    u = getattr(c.src, "update", None)
    return u if isinstance(u, dict) and u else None


def _fmt(v: float | None, unit: str) -> str:
    if v is None:
        return "n/a"
    return money(v) if unit == "usd" else musd(v)


def _gap(gap: float | None, per_share: bool) -> str:
    if gap is None:
        return "n/a"
    return (("+" if gap >= 0 else "-") + money(abs(gap))) if per_share else pct(gap, 1, sign=True)


def _against(row: ur.ResultRow, gap: float | None, what: str) -> str:
    """ "1.2% above our estimate of $5,915m" / "in line with ..."."""
    v = ur.verdict(gap, row.line.per_share)
    if v == "in line with":
        return f"in line with {what}"
    size = money(abs(gap or 0.0)) if row.line.per_share else pct(abs(gap or 0.0))
    return f"{size} {v} {what}"


def _released(u: dict[str, Any]) -> str:
    days = [
        str(f.get("filed") or "") for f in u.get("filings") or [] if isinstance(f, dict) and f.get("filed")
    ]
    return min(days) if days else ""


def results_of(c: Ctx) -> ur.Results | None:
    u = _u(c)
    if u is None:
        return None
    base = u.get("base") or {}
    return ur.results(
        u.get("history"),
        base.get("history"),
        base.get("forecast"),
        base.get("valuation"),
        analysis.street_rows(c.src),
        released=_released(u),
    )


# ------------------------------------------------------------------ results
def _results_source(from_release: int, rows: int, period: str) -> str:
    """Where the table's reported figures are from: filings, the earnings release, or both (starred)."""
    filed = "Company filings (SEC XBRL, as approved in Stage 3)"
    if not from_release:
        return filed
    release = "the company's earnings release, unaudited (as approved in Stage 3)"
    if from_release == rows:
        return f"* {release[:1].upper() + release[1:]}; year-ago figures from company filings"
    return f"{filed}; * {release}"


def results(c: Ctx) -> Writer:
    w = Writer()
    u = _u(c)
    if u is None:
        return w.raw(NOT_AN_UPDATE)
    for f in [f for f in u.get("filings") or [] if isinstance(f, dict)][:3]:
        label = str(f.get("label") or f.get("form") or "a filing")
        text = f"{c.name} filed: {label[:1].lower() + label[1:]}"
        w.say(text, FACT, urls=[str(f["url"])] if f.get("url") else None)
    res = results_of(c)
    if res is None:
        statements = any(
            isinstance(f, dict) and str(f.get("form") or "").upper().startswith(("10-Q", "10-K"))
            for f in u.get("filings") or []
        )
        w.note(
            "The approved Stage 3 history holds no period that the earlier run did not have, so no result "
            "is compared here. "
            + (
                "The earlier run already held the period this report covers (from the earnings release, or "
                "typed in), or Stage 3 has not taken the new period yet: check Stage 3"
                if statements
                else "Only the earnings release is filed so far. Stage 3's agents read its statements "
                "(marked earnings release, unaudited): run them, accept the new period, approve Stage 3 and "
                "draft this note again. If they proposed nothing for the new period, the release could not "
                "be read or tied to the filed figures, and Stage 3's notes say why"
            )
        )
        return w
    from_release = res.unaudited
    if from_release:
        which = "The" if len(from_release) == len(res.rows) else f"The {join_names(from_release)}"
        w.note(
            f"{which} {res.period} figures below are from the earnings release and are unaudited: Stage 3 "
            "does not hold them from a 10-Q or 10-K yet. Run Stage 3 again when the report is filed"
        )
    w.end()
    table = [["Line", res.period, "Year ago", "Our estimate", "vs ours", "Consensus", "vs consensus"]]
    for row in res.rows:
        ln = row.line
        text = f"{ln.label} for {res.period} was {_fmt(row.actual, ln.unit)}"
        g = row.growth
        if g is not None and row.year_ago is not None:
            way = "up" if g >= 0 else "down"
            text += f", {way} {pct(abs(g))} from {_fmt(row.year_ago, ln.unit)} a year earlier"
        elif row.year_ago is not None:
            text += f", against {_fmt(row.year_ago, ln.unit)} a year earlier"
        if row.unaudited:
            text += f" ({RELEASE_MARK})"
        w.say(text, FACT, c.r(3))
        if row.ours is not None:
            w.say(
                f"That is {_against(row, row.vs_ours, f'our estimate of {_fmt(row.ours, ln.unit)}')} "
                f"({row.ours_how})",
                ASSUMPTION,
                c.r(4),
            )
        elif row.ours_how:
            w.note(f"No beat or miss against our estimate: {row.ours_how}")
        if row.street is not None:
            who = f"{row.street_n} broker{'s' if row.street_n != 1 else ''}, notes dated before the results"
            w.say(
                f"Against the Street it is "
                f"{_against(row, row.vs_street, f'the consensus of {_fmt(row.street, ln.unit)}')} ({who})",
                CONSENSUS,
                docs=_street_docs(c, ln, res.period),
            )
        elif row.street_note:
            w.note(f"No beat or miss against the Street: {row.street_note}")
        w.end()
        table.append(
            [
                f"{ln.label}*" if row.unaudited else ln.label,
                _fmt(row.actual, ln.unit),
                _fmt(row.year_ago, ln.unit),
                _fmt(row.ours, ln.unit),
                _gap(row.vs_ours, ln.per_share),
                _fmt(row.street, ln.unit),
                _gap(row.vs_street, ln.per_share),
            ]
        )
    w.table(
        table,
        _results_source(len(from_release), len(res.rows), res.period)
        + "; our earlier approved model; broker notes dated before the results. n/a = nothing to compare "
        "with (see the text)",
        SOURCE,
    )
    for note in res.notes:
        w.note(note)
    return w


def _street_docs(c: Ctx, line: ur.Line, period: str) -> list[str]:
    from erw.engine import quarters as qt

    quarter = qt.qkey(period) != (0, 0)
    out = []
    for r in analysis.street_rows(c.src):
        if r.get("metric") != line.street_metric or not r.get("doc_id"):
            continue
        p = str(r.get("period") or "")
        if (qt.qkey(p) == qt.qkey(period)) if quarter else p.replace(" ", "") == period:
            out.append(str(r["doc_id"]))
    return list(dict.fromkeys(out))[:6]


# ------------------------------------------------------------------ guidance
def _g_value(g: dict[str, Any]) -> str:
    unit = str(g.get("unit") or "usd_m")

    def one(v: Any) -> str:
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            return ""
        if unit == "pct":
            return pct(float(v))
        if unit == "usd":
            return money(float(v))
        return musd(float(v)) if unit in ("usd_m", "") else f"{float(v):,.2f}"

    lo, hi, val = one(g.get("low")), one(g.get("high")), one(g.get("value"))
    if lo and hi and lo != hi:
        return f"{lo} to {hi}"
    return val or lo or hi


_BASIS = {"gaap": "GAAP", "non_gaap": "non-GAAP", "non-gaap": "non-GAAP"}
_METRIC = {"eps": "EPS", "fcf": "free cash flow", "arr": "ARR", "capex": "capital expenditure"}


def _g_name(ch: ur.GuidanceChange) -> str:
    """ "FY2027 non-GAAP EPS": the period as the company wrote it, the basis when the row states one."""
    row = ch.now or ch.before or {}
    period = str(row.get("period") or ch.period).strip()
    basis = _BASIS.get(str(row.get("basis") or "").lower(), "")
    metric = _METRIC.get(ch.metric, ch.metric.replace("_", " "))
    return " ".join(x for x in (period, basis, metric) if x)


def guidance(c: Ctx) -> Writer:
    w = Writer()
    u = _u(c)
    if u is None:
        return w.raw(NOT_AN_UPDATE)
    now = (c.d.forecast or {}).get("guidance_track") or []
    before = ((u.get("base") or {}).get("forecast") or {}).get("guidance_track") or []
    changes = ur.guidance_changes(now, before)
    if not changes:
        return w.raw(
            "_Neither the updated model nor the earlier one holds accepted guidance. Guidance read from the "
            "earnings release and the call is proposed in Stage 4 (the guidance track): accept it there, "
            "approve the stage and draft this note again. Nothing is said about guidance until then._"
        )
    moved = [ch for ch in changes if ch.kind in ("raised", "lowered", "narrowed", "widened", "new")]
    for ch in moved:
        assert ch.now is not None
        docs = [ch.doc_id] if ch.doc_id else None
        refs = None if docs else c.r(4)
        if ch.kind == "new":
            w.bullet(f"New guidance: {_g_name(ch)} of {_g_value(ch.now)}", GUIDANCE, refs, docs=docs)
        else:
            assert ch.before is not None
            verb = {
                "raised": "raised to",
                "lowered": "lowered to",
                "narrowed": "narrowed to",
                "widened": "widened to",
            }[ch.kind]
            w.bullet(
                f"{_g_name(ch)[:1].upper() + _g_name(ch)[1:]} guidance {verb} {_g_value(ch.now)} from "
                f"{_g_value(ch.before)}",
                GUIDANCE,
                refs,
                docs=docs,
            )
    same = [ch for ch in changes if ch.kind == "unchanged"]
    for ch in same:
        assert ch.now is not None
        docs = [ch.doc_id] if ch.doc_id else None
        w.bullet(
            f"{_g_name(ch)[:1].upper() + _g_name(ch)[1:]} guidance unchanged at {_g_value(ch.now)}",
            GUIDANCE,
            None if docs else c.r(4),
            docs=docs,
        )
    gone = [ch for ch in changes if ch.kind == "withdrawn"]
    if gone:
        names = ", ".join(f"{_g_name(ch)} ({_g_value(ch.before or {})})" for ch in gone[:6])
        w.raw(
            f"_The updated model holds no guidance for: {names}. That is what was accepted in Stage 4, not a "
            "statement that the company withdrew it._"
        )
    return w


# ------------------------------------------------------------------ estimates
def estimates(c: Ctx) -> Writer:
    w = Writer()
    before = len(w.claims)
    u = _u(c)
    table = c.d.estimate_table() if c.d.estimates is not None else None
    if u is not None and table is not None and table.rows:
        from erw.engine import estimate_changes as ec

        if any(s.startswith("These are") for s in ec.sentences(table)):
            # an update is never a first report: the earlier run's estimates were not read as a version
            base = u.get("base") or {}
            head = (
                ec.headline(base.get("forecast") or {}, base.get("valuation")) if base.get("forecast") else {}
            )
            why = (
                "the estimate history does not hold the earlier run's forecast as an earlier version"
                if any((head.get("values") or {}).values())
                else "the earlier run's forecast does not hold the lines the comparison reads (it was not "
                "built by the forecast model)"
            )
            return w.raw(f"_No estimate change is reported: {why}, so old and new are not compared._")
    sections._estimate_changes(c, w)
    w.end()
    if len(w.claims) == before:
        why = (
            f"our earlier approved estimates could not be read ({c.d.estimates_error})"
            if c.d.estimates is None and c.d.estimates_error
            else "no earlier approved estimates were found to compare with"
        )
        w.raw(f"_No estimate change is reported: {why}._")
    return w


# ------------------------------------------------------------------ thesis (judgment)
def thesis(c: Ctx) -> Writer:
    w = Writer()
    u = _u(c)
    if u is None:
        return w.raw(NOT_AN_UPDATE)
    res = results_of(c)
    rev = next((r for r in (res.rows if res else []) if r.line.key == "revenue"), None)
    if res is None:
        w.note("No new period is in the approved history, so the thesis is not tested against results here")
    elif rev is not None and rev.ours is not None:
        v = ur.verdict(rev.vs_ours)
        read = {"above": "supports", "below": "challenges", "in line with": "is consistent with"}[v]
        w.say(
            f"On the numbers, {res.period} {read} the thesis: revenue was {v} our estimate",
            JUDGMENT,
            c.r(3, 4),
        )
    elif rev is not None and rev.growth is not None:
        w.say(
            f"We had no estimate for {res.period} to test the thesis against; revenue "
            f"{'grew' if rev.growth >= 0 else 'fell'} {pct(abs(rev.growth))} on a year earlier",
            JUDGMENT,
            c.r(3),
        )
    t = c.d.estimate_table() if c.d.estimates is not None else None
    row = next((r for r in (t.rows if t else []) if r.key == "revenue" and r.prev and r.new), None)
    if row is not None and row.prev:
        chg = row.new / row.prev - 1
        # the size of the change is in "Estimate changes", where it is checked against the table
        how = "is unchanged" if abs(chg) < 0.0005 else f"moves {'up' if chg > 0 else 'down'}"
        w.say(f"Our FY{row.year} revenue estimate {how} after the results", ASSUMPTION, c.r(4))
    w.end()
    pts = sections.thesis_points(c)[:3]
    if pts:
        w.lead("The thesis rests on")
        w.end()
        for text, kind, refs, docs in pts:
            w.bullet(text, kind, refs, docs=docs or None)
    breaks = [str(b).strip() for b in (c.d.view or {}).get("thesis_breaks") or [] if str(b).strip()]
    if breaks:
        w.lead("What would change the view (from the earlier report): check each against these results")
        w.end()
        for b in breaks[:5]:
            w.bullet(b, JUDGMENT, c.r(6) or c.r(4))
    return w


# ------------------------------------------------------------------ rating and target (judgment)
def _side(rating: str) -> int | None:
    low = rating.strip().lower()
    for i, words in enumerate((POSITIVE, NEUTRAL, NEGATIVE)):
        if low.startswith(words):
            return i
    return None


def rating(c: Ctx) -> Writer:
    w = Writer()
    u = _u(c)
    if u is None:
        return w.raw(NOT_AN_UPDATE)
    old = (u.get("base") or {}).get("view") or {}
    old_rating = str(old.get("rating_or_conviction") or "").strip()
    old_target = old.get("price_target")
    old_target = (
        float(old_target)
        if isinstance(old_target, (int, float)) and not isinstance(old_target, bool)
        else None
    )
    when = f" (approved {u['base_approved']})" if u.get("base_approved") else ""
    if old_rating or old_target:
        bits = [
            f"a {old_rating} rating" if old_rating else "",
            f"a target of {money(old_target)}" if old_target else "",
        ]
        w.say(
            f"Our earlier report{when} had {' and '.join(b for b in bits if b)}", JUDGMENT, c.r(6) or c.r(5)
        )
    target, price = c.target, c.price
    if not target:
        w.note(
            "The updated valuation gives no price target yet: set it in Stage 5, approve the stage and draft "
            "this note again. Nothing is said about whether the target holds until then"
        )
        return w
    text = f"The updated valuation gives a target of {money(target)}"
    if old_target:
        chg = target / old_target - 1
        text += (
            ", unchanged"
            if abs(chg) < 0.0005
            else f", {'up' if chg > 0 else 'down'} {pct(abs(chg))} from {money(old_target)}"
        )
    w.say(text, ASSUMPTION, c.r(5))
    upside = target / price - 1 if price else None
    if upside is None:
        w.note("No share price was read, so the upside to the target and the rating are not tested")
        return w
    w.say(
        f"At the share price of {money(price)} that is {pct(abs(upside))} "
        f"{'upside' if upside >= 0 else 'downside'}",
        ASSUMPTION,
        c.r(5),
    )
    held = old_rating or c.rating
    suggested = sections.suggested_rating(c.framing, upside)
    a, b = _side(held), _side(suggested)
    if not held or a is None or b is None:
        w.say(
            f"On the rating bands that upside maps to {suggested}"
            if suggested
            else "The rating is yours to set",
            JUDGMENT,
            c.r(5),
        )
    elif a == b:
        w.say(f"On the rating bands the {held} rating holds", JUDGMENT, c.r(5))
    else:
        w.say(
            f"On the rating bands that upside maps to {suggested}, not {held}: the rating needs your "
            "decision",
            JUDGMENT,
            c.r(5),
        )
    return w


WRITERS: dict[str, Callable[..., Writer]] = {
    "update_results": results,
    "update_guidance": guidance,
    "update_estimates": estimates,
    "update_thesis": thesis,
    "update_rating": rating,
}
