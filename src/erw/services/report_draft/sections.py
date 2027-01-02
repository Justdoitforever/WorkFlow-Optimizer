"""One writer per report topic. Each returns a :class:`Writer` whose sentences carry their claim type
and evidence; :mod:`erw.services.report_draft` assembles them under the template's section titles.

Claim types used:

* reported fact: the 10-K, the proxy, the approved Stage 3 history, an uploaded document's own words;
* consensus / guidance: the Street's figures and the company's guidance, named as such;
* analyst assumption: the approved Stage 4 forecast and Stage 5 valuation;
* analyst judgment: the rating, the thesis, the variant view and every "we think": drafted from the
  numbers by rule, for the analyst to accept, edit or reject ("draft for your judgment").
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.engine import basis as bs
from erw.services import report_numbers as rn
from erw.services import scorecard as sc
from erw.services.report_consistency import family
from erw.services.report_draft import build, outlook, watch
from erw.services.report_draft import business as bz
from erw.services.report_draft import industrial as industrial_text
from erw.services.report_draft import retail as retail_text
from erw.services.report_draft import saas as saas_text
from erw.services.report_draft import text as tx
from erw.services.report_draft.analysis import (
    Debate,
    Difference,
    Fin,
    adjustment_names,
    basis_unstated,
    broker_targets,
    earnings_compare,
    non_gaap_only,
    street,
    street_target,
)
from erw.services.report_draft.catalysts import Catalyst
from erw.services.report_draft.esg import Esg
from erw.services.report_draft.risks import Risk
from erw.services.report_draft.sources import Sources
from erw.services.report_draft.writer import (
    ASSUMPTION,
    CONSENSUS,
    FACT,
    GUIDANCE,
    JUDGMENT,
    SOURCE,
    Writer,
    fragment_url,
    join_names,
    money,
    musd,
    pct,
    short_quote,
    third_person,
    times,
)

OPINION = {"summary", "debates", "thesis", "variant", "premortem", "exit"}


@dataclass
class Ctx:
    src: Sources
    f: Fin
    diffs: list[Difference]
    debates: list[Debate]
    risks: list[Risk]
    catalysts: list[Catalyst]
    esg: Esg
    framing: str  # sell_side | buy_side
    rating: str = ""  # the report's rating, or the drafted suggestion
    notes: list[str] = field(default_factory=list)
    used: set[str] = field(default_factory=set)  # filing sentences already in the report
    has_variant_section: bool = False  # the template has its own variant-view section
    _sanity: Any = field(default=None, repr=False, compare=False)
    _numbers: Any = field(default=None, repr=False, compare=False)  # watch.numbers
    _watch: Any = field(default=None, repr=False, compare=False)  # watch.measures

    def sanity(self) -> Any:
        """The reasonableness review of the approved forecast and valuation (erw.engine.sanity.Result), or
        None when it could not be run (said in ``notes``; the report then carries no support sentences)."""
        if self._sanity is None:
            try:
                from erw.services import sanity

                self._sanity = sanity.for_report(self.d)
            except Exception as exc:  # noqa: BLE001 - the draft is written without it, and says so
                self._sanity = False
                self.notes.append(
                    "Assumption support from the reasonableness check was left out: it could not be run "
                    f"({type(exc).__name__}: {exc})."
                )
        return self._sanity or None

    @property
    def d(self) -> Any:
        return self.src.data

    def fresh(self, sentence: str) -> bool:
        """True the first time a filing sentence is used in the report (no sentence twice)."""
        key = " ".join(sentence.split())[:120]
        if key in self.used:
            return False
        self.used.add(key)
        return True

    def r(self, *stages: int) -> list[str]:
        return self.src.refs(*stages)

    @property
    def name(self) -> str:
        return self.src.short

    @property
    def target(self) -> float | None:
        return self.d.target

    @property
    def price(self) -> float | None:
        return self.d.price


def assumption_support(c: Ctx, w: Writer, stage: int) -> None:
    """Append the analyst's justifications of the reasonableness flags of one stage (4: forecast, 5:
    valuation) as assumption support: what we assume, the benchmark it sits outside, and why."""
    result = c.sanity()
    if result is None:
        return
    said = False
    for flag in result.justified:
        if flag.stage != stage:
            continue
        from erw.engine.sanity import support_sentence

        sentence = support_sentence(flag)
        if not sentence:
            continue
        if not said:
            w.lead("Assumptions outside their benchmarks")
            said = True
        w.say(sentence, ASSUMPTION, c.r(stage), urls=[flag.url] if flag.url else None).cite("key_assumptions")
    if said:
        w.end()


# ------------------------------------------------------------------ rating (a suggestion, by rule)
SELL_BANDS = ((0.15, "Buy"), (-0.10, "Hold"), (-9.0, "Sell"))
BUY_BANDS = (
    (0.15, "Own — medium conviction"),
    (-0.05, "Neutral (no position) — low conviction"),
    (-9.0, "Avoid"),
)


def suggested_rating(framing: str, upside: float | None) -> str:
    """A rating from the upside to the approved target (sell-side: Buy above +15%, Sell below -10%;
    buy-side: own above +15%, avoid below -5%). A starting point for the analyst, never decided here."""
    if upside is None:
        return ""
    for floor, label in BUY_BANDS if framing == "buy_side" else SELL_BANDS:
        if upside >= floor:
            return label
    return ""


def _upside(c: Ctx) -> float | None:
    return c.target / c.price - 1 if c.target and c.price else None


def _dcf_cross_text(c: Ctx) -> str:
    """'; the probability-weighted DCF value of $x is the cross-check', or why the DCF is not one: it fails
    its own checks (said in words, without figures), or the target is itself the DCF."""
    x = sc.dcf_cross_check(c.d.valuation, c.d.forecast)
    pt = c.d.valuation.get("price_target") or {}
    if pt.get("dcf_only"):
        return ""  # the target is the DCF: it cannot also check itself (the basis sentence says so)
    if x.get("value"):
        return f"; the {x['label']} of {money(x['value'])} is the cross-check"
    if x.get("short"):
        return f"; the DCF is not shown as a cross-check because {x['short']}"
    return ""


def _value_basis(c: Ctx) -> str:
    label = sc.price_target_label(c.d.valuation)
    return label or "the approved valuation"


# ------------------------------------------------------------------ thesis bullets (shared)
def thesis_points(c: Ctx) -> list[tuple[str, str, list[str], list[str]]]:
    """3-5 thesis points: (sentence, claim type, stage refs, doc refs). Built from where the model
    differs from the Street, the business's trend and what the price implies."""
    out: list[tuple[str, str, list[str], list[str]]] = []
    f = c.f
    up = _upside(c)
    if c.target and c.price and up is not None:
        out.append(
            (
                # the weighted value is in the summary's own sentence: next to the upside, the checks
                # read "+0% ... probability-weighted" as a case probability
                f"Our {money(c.target)} target ({_value_basis(c)}) is {pct(up, 0, sign=True)} from "
                f"{money(c.price)}",
                JUDGMENT,
                c.r(5),
                [],
            )
        )
    seen: set[str] = set()
    picks = []
    for x in c.diffs:
        if x.metric != "price target" and x.metric not in seen:
            seen.add(x.metric)
            picks.append(x)
    for diff in picks[:2]:
        side = "above" if diff.gap > 0 else "below"
        out.append(
            (
                f"Our {diff.year} {diff.metric} of {diff.ours_text()} is {diff.gap_text().lstrip('+-')} "
                f"{side} "
                f"{diff.who} at {diff.street_text()}, driven by {diff.driver}",
                JUDGMENT,
                c.r(4),
                diff.docs,
            )
        )
    cg, span = f.cagr("revenue")
    g1 = f.f("growth")
    if cg is not None and g1 is not None and len(out) < 4:
        # the verb compares one year with the year before; the compound rate is context (a company whose
        # growth fell from 60% to 22% "accelerates" to 27%, however high the multi-year average)
        g0 = f.h("growth")
        was = g0 if g0 is not None else cg
        verb = "accelerates to" if g1 > was + 0.005 else "slows to" if g1 < was - 0.005 else "holds at"
        out.append(
            (
                f"Revenue grew at a {pct(cg)} compound rate over {span}"
                + (f" and {pct(g0)} in {f.last}" if g0 is not None else "")
                + f"; in our base case growth {verb} {pct(g1)} in {f.fc_years[0]}",
                JUDGMENT,
                c.r(3, 4),
                [],
            )
        )
    om0, om1 = f.h("op_margin"), f.f("op_margin", 1 if len(f.fc_years) > 1 else 0)
    if om0 is not None and om1 is not None and len(out) < 5:
        word = "expands" if om1 > om0 + 0.002 else "contracts" if om1 < om0 - 0.002 else "is stable"
        yr = f.fc_years[1] if len(f.fc_years) > 1 else f.fc_years[0]
        out.append(
            (
                f"The operating margin {word} from {pct(om0)} in {f.last} to {pct(om1)} by {yr} in our base "
                "case",
                JUDGMENT,
                c.r(3, 4),
                [],
            )
        )
    when, g_rdcf, g_ours = _implied_growth(c, g1)
    if g_rdcf is not None and g_ours is not None and len(out) < 5:
        word = "below" if g_rdcf < g_ours else "above"
        out.append(
            (
                f"The share price implies {when} growth of {pct(g_rdcf)} (reverse DCF), {word} our "
                f"{pct(g_ours)}: "
                + (
                    "the market is pricing in less than we forecast"
                    if g_rdcf < g_ours
                    else "the market already prices in more than we forecast"
                ),
                JUDGMENT,
                c.r(4, 5),
                [],
            )
        )
    return out[:5]


# ------------------------------------------------------------------ summary
_CHART_CUES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (r"\btarget\b|probability-weighted|\bDCF value", ("valuation_summary", "football_field")),
    (r"reverse DCF|share price implies", ("reverse_dcf",)),
    (r"compound rate|revenue grew|growth (?:accelerates|slows|holds)", ("revenue",)),
    (r"operating margin|gross margin", ("margins",)),
    (r"\bStreet\b|consensus|brokers? (?:expect|forecast)", ("consensus",)),
    (r"free cash flow", ("fcf",)),
    (r"\bEPS\b", ("eps",)),
)


def _charts_for(text: str) -> list[str]:
    """The exhibits a drafted point relies on, by what it talks about (a target, margins, the Street)."""
    out: list[str] = []
    for pat, charts in _CHART_CUES:
        if re.search(pat, text):
            out += [ch for ch in charts if ch not in out]
    return out[:2]


def summary(c: Ctx) -> Writer:
    w = Writer()
    d, f = c.d, c.f
    up = _upside(c)
    as_of = d.as_of or ""
    if c.target and c.price:
        rating = c.rating or "a rating to be set"
        w.say(
            f"We rate {c.src.company} ({c.src.ticker}) {rating} with a 12-month price target of "
            f"{money(c.target)}, "
            f"{pct(up, 0, sign=True)} from the {money(c.price)} share price"
            + (f" as of {as_of}" if as_of else ""),
            JUDGMENT,
            c.r(5),
        ).cite("price")
        w.say(
            f"The target rests on {_value_basis(c)}" + _dcf_cross_text(c),
            ASSUMPTION,
            c.r(5),
        ).cite("valuation_summary")
    elif d.weighted and c.price:
        w.say(
            f"Our probability-weighted value for {c.src.company} ({c.src.ticker}) is {money(d.weighted)} "
            "per share, "
            f"{pct(d.weighted / c.price - 1, 0, sign=True)} from the {money(c.price)} share price; the "
            "approved valuation "
            "sets no separate price target",
            ASSUMPTION,
            c.r(5),
        ).cite("price", "valuation_summary", "football_field")
    else:
        w.raw("No approved valuation with a share price: the rating, target and upside cannot be drafted.")
    w.end()
    points = thesis_points(c)
    if points:
        w.say("The investment case in brief:", JUDGMENT, c.r(4, 5))
        for text, kind, refs, docs in points:
            w.bullet(text, kind, refs, docs=docs).cite(*_charts_for(text))
    rev, eps = f.f("revenue"), f.f("eps_diluted")
    if rev and f.fc_years:
        g0 = f.f("growth")
        line = f"We forecast {f.fc_years[0]} revenue of {musd(rev)}" + (
            f" ({pct(g0, 1, sign=True)} growth)" if g0 is not None else ""
        )
        if eps:
            line += f" and {'GAAP ' if f.non_gaap else ''}diluted EPS of {money(eps)}"
        w.say(line, ASSUMPTION, c.r(4)).cite("key_financials")
        s = street(c.src, "revenue", f.fc_years[0])
        if s:
            w.say(
                f"That is {pct(rev / s.median - 1, 1, sign=True)} against {s.who} at {musd(s.median)}",
                CONSENSUS,
                c.r(4),
                docs=s.docs(),
            ).cite("consensus")
        ng = _non_gaap_line(c, 0)
        if ng:
            w.say(ng, ASSUMPTION, c.r(4))
    if c.risks:
        names = [r.name.rstrip(".…") for r in c.risks[:3]]
        w.say(f"The main risks to the target: {'; '.join(names)} (see the risk section)", JUDGMENT, c.r(2))
    down = d.case_value("downside")
    if down and c.price:
        w.say(
            f"Our downside case values the shares at {money(down)} "
            f"({pct(down / c.price - 1, 0, sign=True)} vs the share price)",
            ASSUMPTION,
            c.r(5),
        ).cite("scenario_values")
    return w


# ------------------------------------------------------------------ business
def business(c: Ctx) -> Writer:
    """What the company sells, to whom and how it charges, its revenue mix with numbers, and how we model
    it: plain analyst language (erw.services.report_draft.business), each sentence cited."""
    w = Writer()
    src, d, f = c.src, c.d, c.f
    tenk = src.tenk
    biz = d.business or {}
    bmap = biz.get("business_map") or {}
    bmap = bmap if isinstance(bmap, dict) else {}
    # 1. what it sells, to whom, how it charges: the analyst's Stage 2 words first, else the 10-K's plain ones
    said: set[str] = set()
    analyst = [
        (key, str(bmap.get(key) or "").strip().rstrip("."))
        for key in ("what_it_sells", "customers", "pricing")
        if str(bmap.get(key) or "").strip()
    ]
    for key, text in analyst:
        lead = {
            "what_it_sells": f"{c.name} sells ",
            "customers": "Its customers: ",
            "pricing": "How it charges: ",
        }
        body = text[0].lower() + text[1:] if key == "what_it_sells" and not text[:2].isupper() else text
        w.say(lead[key] + body, FACT, c.r(2))
        said.add({"what_it_sells": "sells", "customers": "whom", "pricing": "charges"}[key])
    if tenk:
        own = tx.names_of(src.company, src.ticker)
        for line in bz.from_filing(tenk.parts.get("business", ""), own):
            if line.role in said or not c.fresh(line.source):
                continue
            text = re.sub(r"^Its (?=[A-Z])", "", third_person(line.text, c.name))  # "Its Acrobat apps"
            w.say(text, FACT, urls=[fragment_url(tenk.url, line.source)])
            said.add(line.role)
    mix = bz.revenue_types(d)
    if mix:
        w.say(bz.mix_sentence(c.name, *mix), FACT, c.r(3))
    if not tenk:
        w.note(
            f"The 10-K business section could not be used ({src.problem('10-K') or '10-K not read'}); this "
            "description uses the approved stages only"
        )
    w.end()
    # 2. segments and regions, with numbers (approved Stage 3 history)
    axes = d.axes()
    seg = next((a for a in axes if a.axis in ("segment", "product")), None)
    if seg is not None:
        n = seg.n_hist - 1
        yr = seg.periods[n]
        total = sum(v[n] or 0 for v in seg.members.values()) or None
        parts = []
        for m, vals in sorted(seg.members.items(), key=lambda kv: -(kv[1][n] or 0)):
            v, prev = vals[n], vals[n - 1] if n >= 1 else None
            g = v / prev - 1 if v and prev else None
            share = v / total if v and total else None
            parts.append(
                f"{m} ({musd(v)}, {pct(share, 0)} of the total"
                + (f", {pct(g, 1, sign=True)} year on year)" if g is not None else ")")
            )
        w.say(
            f"{c.name} reports {len(seg.members)} "
            f"{'segments' if seg.axis == 'segment' else 'revenue lines'}. In {yr}: {join_names(parts)}",
            FACT,
            c.r(3),
        ).cite(f"segments_{seg.axis}")
        if tenk:
            for m in list(seg.members)[:4]:
                s = _about(tenk.parts.get("business", ""), m)
                p = bz.plain(s) if s else ""
                if p and c.fresh(s):
                    w.say(third_person(p, c.name), FACT, urls=[fragment_url(tenk.url, s)])
    geo = next((a for a in axes if a.axis == "geography"), None)
    if geo is not None:
        n = geo.n_hist - 1
        total = sum(v[n] or 0 for v in geo.members.values()) or None
        parts = [
            f"{m} {pct((v[n] or 0) / total, 0)}"
            for m, v in sorted(geo.members.items(), key=lambda kv: -(kv[1][n] or 0))
            if total
        ]
        w.say(f"By region, {geo.periods[n]} revenue split {join_names(parts)}", FACT, c.r(3)).cite(
            "segments_geography"
        )
    elif seg is None and not mix:
        w.say(f"{c.name} reports revenue as one line, with no split by segment or region", FACT, c.r(3))
    w.end()
    # 3. customers: concentration and who they are, where the 10-K says it plainly
    if tenk and "whom" not in said:
        for s in _customers(tenk.parts.get("business", "")):
            p = bz.plain(s)
            if p and c.fresh(s):
                w.say(third_person(p, c.name), FACT, urls=[fragment_url(tenk.url, s)])
                break
    w.end()
    # 4. how we model it
    rev_drv = [
        str(x.get("name"))
        for x in biz.get("driver_tree") or []
        if isinstance(x, dict) and x.get("name") and str(x.get("kind") or "revenue") != "cost"
    ]
    cost_drv = [
        str(x.get("name"))
        for x in biz.get("driver_tree") or []
        if isinstance(x, dict) and str(x.get("kind")) == "cost"
    ]
    built = build.revenue_build(d.forecast)
    if built:
        # how the approved Stage 4 model builds revenue, read from the model itself (never the industry
        # pack's driver names: four companies with four builds all said "customers x ARPU ...")
        w.say(f"We model revenue from {built}", ASSUMPTION, c.r(4)).cite("revenue_build")
    elif rev_drv:
        w.say(
            f"Stage 2 names {join_names(bz.lc_names(rev_drv[:4]))} as the revenue drivers; no forecast is "
            "approved yet, so the report cannot say how revenue is modelled",
            ASSUMPTION,
            c.r(2),
        )
    if cost_drv:
        w.say(f"The main cost drivers are {join_names(bz.lc_names(cost_drv[:4]))}", ASSUMPTION, c.r(2))
    gm, om = f.h("gross_margin"), f.h("op_margin")
    if not f.financial and gm is not None and om is not None:
        w.say(
            f"In {f.last} the gross margin was {pct(gm)} and the operating margin {pct(om)}, so operating "
            f"expenses absorbed {(gm - om) * 100:.1f} points of the gross margin",
            FACT,
            c.r(3),
        )
    elif om is not None:
        w.say(f"In {f.last} the operating margin was {pct(om)}", FACT, c.r(3))
    elif f.h("net_margin") is not None:
        w.say(f"In {f.last} the net margin was {pct(f.h('net_margin'))}", FACT, c.r(3))
    kpis = watch.measures(c).named
    if kpis:
        w.say(f"We track {join_names(bz.lc_names(kpis[:5]))} each quarter", JUDGMENT, c.r(2))
    w.end()
    outlook.kpi_business(c, w)
    return w


_OVERVIEW = re.compile(
    r"\b(?:is a|is one of|is the|was "
    r"founded|provides?|offers?|develops?|designs?|operates?|sells?|serves?|helps?|enables?|makes?|manufactures?)\b",
    re.I,
)


def _overview(src: Sources) -> list[str]:
    """The opening sentences of Item 1 that say what the company is and does (up to three)."""
    text = (src.tenk.parts.get("business", "") if src.tenk else "")[:15000]
    # the "Item 1. Business" heading line would glue onto the first sentence (and be skipped with it)
    text = re.sub(r"(?im)^[ \t]*item\s*1\s*[.:\-–—]?\s*business\.?[ \t]*$", "", text)
    out = []
    own = tx.names_of(src.company, src.ticker)
    for s in tx.filing_sentences(text):
        if (
            len(s) < 60
            or len(s) > 420
            or tx.boilerplate(s)
            or re.search(r"\bitem\s*1\b|forward-looking|incorporated by reference|website", s, re.I)
        ):
            continue
        if _OVERVIEW.search(s) and (re.match(r"^(?:We|Our)\b", s) or tx.mentions(s, own)):
            out.append(s)
        if len(out) >= 3:
            break
    return out


def _about(text: str, member: str) -> str:
    """The first sentence of Item 1 that names a segment or product line and says what it is."""
    words = [
        w
        for w in re.findall(r"[A-Za-z][A-Za-z&-]+", member)
        if w.lower() not in ("and", "the", "of", "other")
    ]
    if not words:
        return ""
    pat = re.compile(r"\b" + r"\W+".join(re.escape(x) for x in words) + r"\b", re.I)
    for s in tx.filing_sentences(text[:60000]):
        if (
            50 <= len(s) <= 380
            and pat.search(s)
            and re.search(
                r"\b(?:includes?|consists?|provides?|offers?|comprises?|serves?|helps?|enables?|segment)\b",
                s,
                re.I,
            )
            and not tx.boilerplate(s)
        ):
            return s
    return ""


def _customers(text: str) -> list[str]:
    out = []
    for s in tx.filing_sentences(text[:80000]):
        if (
            50 <= len(s) <= 380
            and re.search(r"\bcustomers?\b", s, re.I)
            and re.search(
                r"\b(?:include|range|consist|serve|such as|accounted for|no single|largest)\b", s, re.I
            )
            and not tx.boilerplate(s)
        ):
            out.append(s)
        if len(out) >= 2:
            break
    return out


# ------------------------------------------------------------------ industry
def industry(c: Ctx) -> Writer:
    w = Writer()
    src, d = c.src, c.d
    biz = d.business or {}
    label = _industry_label(str(biz.get("industry_pack_id") or ""))
    if label:
        article = "an" if label[:1].lower() in "aeio" else "a"
        w.say(f"We analyse {c.name} as {article} {label} business", ASSUMPTION, c.r(2))
    ind_drivers = [
        str(x.get("name"))
        for x in biz.get("driver_tree") or []
        if isinstance(x, dict) and x.get("name") and str(x.get("kind") or "revenue") != "cost"
    ]
    if ind_drivers:
        w.say(
            f"We read demand in the industry through {join_names(bz.lc_names(ind_drivers[:4]))}",
            ASSUMPTION,
            c.r(2),
        )
    ext = [x for x in biz.get("external_factors") or [] if isinstance(x, dict) and x.get("factor")]
    if ext:
        parts = []
        for x in ext[:4]:
            sens = re.sub(
                r"^(?:high|medium|low):\s*", "", str(x.get("sensitivity") or "").strip(), flags=re.I
            )
            sens = sens.replace("Item 1A Risk Factors", "the 10-K risk factors")
            direction = {"+": "a tailwind", "-": "a headwind"}.get(str(x.get("direction") or "").strip(), "")
            parts.append(
                f"{str(x['factor']).lower()}"
                + (
                    f" ({direction}; {sens[0].lower() + sens[1:]})"
                    if direction and sens
                    else f" ({sens})"
                    if sens
                    else ""
                )
            )
        w.say(f"The outside factors that matter most are {join_names(parts)}", FACT, c.r(2))
    size = _market_size(src)
    if size:
        s, url, doc = size
        w.say(third_person(s, c.name), FACT, urls=[url] if url else None, docs=[doc] if doc else None)
    else:
        w.note(
            "Neither the 10-K nor the uploaded reports give a market-size figure; growth is judged from the "
            "company's own history"
        )
    w.end()
    # competitors: who names them
    peers = [p for p in biz.get("peers") or [] if isinstance(p, dict) and (p.get("ticker") or p.get("name"))]
    if peers:

        def nm(p: dict[str, Any]) -> str:
            name = str(p.get("name") or "")
            if name.isupper():  # EDGAR's upper-case names: "EXAMPLE SOFTWARE CORP" -> "Example Software Corp"
                name = " ".join(
                    w if len(w) <= 3 and w in ("AG", "NV", "SA") else w.capitalize() for w in name.split()
                )
            return f"{name} ({p.get('ticker')})" if name and p.get("ticker") else str(name or p.get("ticker"))

        mgmt = [nm(p) for p in peers if str(p.get("tier")) == "management"]
        by_rivals = _named_by_rivals(peers)
        brokers = [p for p in peers if str(p.get("tier")) in ("analyst", "document") and p not in by_rivals]
        rest = [nm(p) for p in peers if str(p.get("tier")) not in ("management", "analyst", "document")]
        in_10k, on_calls = _management_named(peers)
        if in_10k:
            w.say(
                f"In its 10-K, management names {join_names([nm(p) for p in in_10k])} among its competitors",
                FACT,
                c.r(2),
            )
        if on_calls:
            latest = max(on_calls, key=lambda x: x[1].get("published") or "")
            q = latest[1]
            said = short_quote(str(q.get("quote") or ""), 30)
            w.say(
                f"On its earnings calls, management names {join_names([nm(p) for p, _ in on_calls])} as "
                f"competitors; most recently, on {q.get('published')}: “{said}”",
                FACT,
                c.r(2),
            )
        if brokers:
            who = sorted({str(n).split(" (")[0] for p in brokers for n in p.get("named_by") or []})
            w.say(
                f"Brokers compare it with {join_names([nm(p) for p in brokers])}"
                + (f" ({join_names(who[:4])})" if who else ""),
                FACT,
                c.r(2),
            )
        if by_rivals:
            w.say(
                f"{join_names([nm(p) for p in by_rivals])} name"
                + ("s" if len(by_rivals) == 1 else "")
                + " the company as a competitor in "
                + ("its own 10-K" if len(by_rivals) == 1 else "their own 10-Ks"),
                FACT,
                c.r(2),
            )
        if rest and (mgmt or brokers or by_rivals):
            w.say(f"The approved peer set also includes {join_names(rest)}", FACT, c.r(2))
        if not (mgmt or brokers or by_rivals):
            w.say(f"The approved peer set is {join_names([nm(p) for p in peers])}", FACT, c.r(2))
    reason = str(biz.get("peer_set_reason") or "").strip()
    if reason:
        w.say(f"Why public peers are few: {reason.rstrip('.')}", FACT, c.r(2))
    if src.tenk:
        s = _competition(src)
        if s and c.fresh(s):
            w.say(third_person(s, c.name), FACT, urls=[fragment_url(src.tenk.url, s)])
    w.end()
    moat = str(biz.get("moat") or "").strip()
    if moat:
        w.say(f"Competitive position: {moat.rstrip('.')}", JUDGMENT, c.r(2))
    comps = _comps_lines(c)
    for line in comps:
        w.say(line[0], line[1], c.r(5))
    if comps:
        w.cite("comps", "comps_fit")
    rev, om = c.f.h("revenue"), c.f.h("op_margin")
    if not comps and rev and om is not None and not c.f.financial:
        w.say(
            f"For scale, {c.name} reported {c.f.last} revenue of {musd(rev)} at an operating margin of "
            f"{pct(om)}",
            FACT,
            c.r(3),
        )
        w.note("Stage 5 has no approved figures for the peers, so they are not compared here")
    elif not comps and rev and c.f.financial:
        ni = c.f.h("net_income")
        w.say(
            f"For scale, {c.name} reported {c.f.last} revenue of {musd(rev)}"
            + (f" and net income of {musd(ni)}" if ni else ""),
            FACT,
            c.r(3),
        )
        w.note("Stage 5 has no approved figures for the peers, so they are not compared here")
    return w


def _industry_label(pack: str) -> str:
    if not pack:
        return ""
    try:
        from erw.ingest.industry_library import modules  # type: ignore[attr-defined]

        for m in modules():
            if str(getattr(m, "id", "") or getattr(m, "pack_id", "")) == pack:
                return str(getattr(m, "name", "") or getattr(m, "label", "") or pack)
    except Exception:  # noqa: BLE001 - the label is cosmetic: fall back to the id in words
        pass
    words = pack.replace("_", " ").split()
    return " ".join(w.upper() if len(w) <= 4 and w in ("saas", "reits", "ep") else w for w in words).replace(
        "SAAS", "SaaS"
    )


def _market_size(src: Sources) -> tuple[str, str, str] | None:
    pat = re.compile(
        r"\b(?:addressable market|market (?:size|opportunity)|TAM|industry (?:is|was) "
        r"(?:expected|estimated|projected))\b",
        re.I,
    )
    money_ = re.compile(r"\$\s?\d[\d.,]*\s?(?:billion|trillion|bn|tn|b)\b", re.I)
    if src.tenk:
        for part in ("business", "mdna"):
            for s in tx.filing_sentences(src.tenk.parts.get(part, "")):
                if 40 <= len(s) <= 380 and pat.search(s) and money_.search(s):
                    return s, fragment_url(src.tenk.url, s), ""
    own = tx.names_of(src.company, src.ticker)
    for rec in src.docs:
        for no, page in enumerate(rec.get("text") or [], start=1):
            if not isinstance(page, str):
                continue
            for s in tx.sentences(page):
                if 40 <= len(s) <= 320 and pat.search(s) and money_.search(s) and not tx.boilerplate(s):
                    if str(rec.get("scope")) == "sector" and not tx.mentions(s, own):
                        continue
                    who = rec.get("broker") or rec.get("title") or "an uploaded document"
                    return (
                        f"{who} puts it this way: “{short_quote(s, 35)}”",
                        "",
                        f"{rec.get('doc_id')} p.{no}",
                    )
    return None


_CALL_SOURCES = ("earnings_call", "8-K", "company_presentation", "conference_transcript")
_FILINGS = ("10-K", "10-Q", "20-F", "40-F")
_RIVAL = "Rival's own 10-K"  # erw.agents.stage2_research.RIVAL_LOCATOR


def _rival_src(x: dict[str, Any]) -> bool:
    """A source that is another company's 10-K naming this one, not this company's own filing."""
    return str(x.get("locator") or "").startswith(_RIVAL)


def _own_filing(x: dict[str, Any]) -> bool:
    return str(x.get("source_type")) in _FILINGS and not _rival_src(x)


def _named_by_rivals(peers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Peers whose only naming source is their own 10-K naming this company."""
    out = []
    for p in peers:
        srcs = [x for x in p.get("sources") or [] if isinstance(x, dict)]
        if str(p.get("tier")) == "document" and srcs and all(_rival_src(x) for x in srcs):
            out.append(p)
    return out


def _management_named(
    peers: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], dict[str, Any]]]]:
    """Management-named peers split by where management names them: the 10-K, or its calls (with the
    newest call quote). A peer named in both is in both."""
    in_10k, on_calls = [], []
    for p in peers:
        if str(p.get("tier")) != "management":
            continue
        srcs = [x for x in p.get("sources") or [] if isinstance(x, dict)]
        if any(_own_filing(x) for x in srcs):
            in_10k.append(p)
        calls = [x for x in srcs if str(x.get("source_type")) in _CALL_SOURCES and x.get("quote")]
        calls = [x for x in calls if "analyst question" not in str(x.get("locator") or "").lower()]
        if calls:
            on_calls.append((p, max(calls, key=lambda x: str(x.get("published") or ""))))
        elif not any(str(x.get("source_type")) in _FILINGS for x in srcs):
            in_10k.append(p)  # hand-labelled or older peers with no source to tell: as before
    return in_10k, on_calls


def _competition(src: Sources) -> str:
    text = (src.tenk.parts.get("competition") or src.tenk.parts.get("business", "")) if src.tenk else ""
    for s in tx.filing_sentences(text):
        if (
            60 <= len(s) <= 400
            and re.search(r"\bcompet\w*\b", s, re.I)
            and re.search(r"\b(?:basis|factors?|principal|differentiat\w*|advantage|position)\b", s, re.I)
        ):
            return s
    return ""


def _comps_lines(c: Ctx) -> list[tuple[str, str]]:
    """Peer comparisons from the approved Stage 5 comps (multiples, growth, margins), when present."""
    comps = c.d.valuation.get("comps") or {}
    rows = comps.get("peers") if isinstance(comps, dict) else comps if isinstance(comps, list) else None
    out: list[tuple[str, str]] = []
    if not isinstance(rows, list) or not rows:
        return out
    for key, label in (("pe", "P/E"), ("ev_ebitda", "EV/EBITDA"), ("ev_sales", "EV/sales"), ("pb", "P/B")):
        vals = [
            float(r[key])
            for r in rows
            if isinstance(r, dict) and isinstance(r.get(key), (int, float)) and r.get(key) and r[key] > 0
        ]
        mine = (
            comps.get("company", {}).get(key)
            if isinstance(comps, dict) and isinstance(comps.get("company"), dict)
            else None
        )
        if len(vals) >= 2:
            from statistics import median

            line = (
                f"Across {len(vals)} peers in the approved comps, the median {label} is {times(median(vals))}"
            )
            if isinstance(mine, (int, float)):
                line += f", against {times(mine)} for {c.name}"
            out.append((line, ASSUMPTION))
            break
    return out


# ------------------------------------------------------------------ debates, thesis, variant
def debates_section(c: Ctx) -> Writer:
    w = Writer()
    if not c.debates:
        has_notes = any(r.get("doc_type") == "broker_report" for r in c.src.docs)
        why = (
            "the uploaded broker reports have no sentences about this company's drivers and KPIs with a view "
            "for or against"
            if has_notes
            else "no broker reports are uploaded for this company"
        )
        w.raw(
            f"_No debate could be drafted: {why}, and no terminal export gives the range of the Street's "
            "estimates. Add broker reports or a consensus export (Stage 5, Street data), or write the "
            "debates by hand._"
        )
        return w
    for i, deb in enumerate(c.debates, start=1):
        w.lead(f"Debate {i}: {deb.topic}")
        w.end()
        if deb.kind == "spread":
            # numbers from a consensus export: no broker says why, so the sides are the range itself
            for side, qs in (("Bull end", deb.bull), ("Bear end", deb.bear)):
                for q in qs:
                    w.bullet(f"{side}: {q.text} ({q.broker}, as of {q.date})", CONSENSUS, docs=[q.doc_ref])
            stance = _stance(c, deb)
            if stance:
                w.say(stance, JUDGMENT, c.r(4))
            w.say(
                "The export gives the range, not the reasons: read the high and low brokers' notes for the "
                "arguments",
                FACT,
                c.r(4),
            )
            w.end()
            continue
        if deb.bull:
            for q in deb.bull:
                w.bullet(f"Bull case ({q.cite}): “{q.text}”", FACT, docs=[q.doc_ref])
        else:
            w.bullet("Bull case: no broker in the uploaded reports argues this side", FACT, c.r(4))
        if deb.bear:
            for q in deb.bear:
                w.bullet(f"Bear case ({q.cite}): “{q.text}”", FACT, docs=[q.doc_ref])
        else:
            w.bullet("Bear case: no broker in the uploaded reports argues this side", FACT, c.r(4))
        stance = _stance(c, deb)
        if stance:
            w.say(stance, JUDGMENT, c.r(4))
        w.end()
    return w


def _stance(c: Ctx, deb: Debate) -> str:
    """Where our model stands on a debate: our figure for the measure the debate is about, against the
    Street where there is one. Never another measure's figure, and never a side read from how many quotes
    each has. A debate about no measure gets the matching forecast difference, else our growth."""
    refs = watch.numbers(c)
    asked = {family(k) for _, _, ks in rn._mentions(deb.topic, refs) for k in ks[:1]}  # noqa: SLF001
    if asked:
        for diff in c.diffs:
            if {family(k) for _, _, ks in rn._mentions(diff.metric, refs) for k in ks[:1]} & asked:  # noqa: SLF001
                return (
                    f"Where we stand: our {diff.year} {diff.metric} is {diff.ours_text()} against "
                    f"{diff.street_text()} for {diff.who}, because of {diff.driver}"
                )
    own = watch.stance(c, deb.topic)
    if own:
        return own
    words = tx.words_of(deb.topic)
    for diff in c.diffs:
        if words & tx.words_of(diff.metric + " " + diff.driver):
            return (
                f"Where we stand: our {diff.year} {diff.metric} is {diff.ours_text()} against "
                f"{diff.street_text()} for {diff.who}, because of {diff.driver}"
            )
    g = c.f.f("growth")
    if g is not None and c.f.fc_years:
        return (
            f"Where we stand: the model has no line for this; our base case has {pct(g)} revenue growth in "
            f"{c.f.fc_years[0]}, and which side that supports is for your judgment"
        )
    return ""


def thesis(c: Ctx) -> Writer:
    w = Writer()
    pts = thesis_points(c)
    if pts:
        n = len(pts)
        w.say(f"Our case for {c.name} rests on {n} point{'s' if n != 1 else ''}:", JUDGMENT, c.r(4, 5))
        for text, kind, refs, docs in pts:
            w.bullet(text, kind, refs, docs=docs).cite(*_charts_for(text))
    if not c.has_variant_section:
        variant(c, w)
    return w


def variant(c: Ctx, w: Writer | None = None) -> Writer:
    """Where we differ from consensus and the brokers, why, and what would prove us right or wrong."""
    w = w or Writer()
    w.lead("Variant view")
    big = [x for x in c.diffs if x.size >= 0.02][:3]
    if big:
        for x in big:
            side = "above" if x.gap > 0 else "below"
            w.say(
                f"Our {x.year} {x.metric} of {x.ours_text()} is {x.gap_text().lstrip('+-')} {side} {x.who} "
                f"({x.street_text()}); the difference comes from {x.driver}",
                JUDGMENT,
                c.r(*x.stages),
                docs=x.docs,
            )
    elif c.diffs:
        x = c.diffs[0]
        w.say(
            f"Our estimates sit close to the Street: the largest gap is the {x.year} {x.metric}, "
            f"{x.gap_text()} against {x.who}",
            JUDGMENT,
            c.r(4),
            docs=x.docs,
        )
    else:
        w.say(
            "No Street estimates were found in the uploaded documents or the imported consensus, so the "
            "variant view is measured against what the share price implies",
            JUDGMENT,
            c.r(5),
        )
    when, g_rdcf, g1 = _implied_growth(c, c.f.f("growth"))
    if g_rdcf is not None:
        w.say(
            f"At {money(c.price)} the reverse DCF implies {when} revenue growth of {pct(g_rdcf)}"
            + (f", against {pct(g1)} in our base case" if g1 is not None else ""),
            ASSUMPTION,
            c.r(5),
        )
    bridge = gaap_bridge(c, 0)
    if bridge:
        for sentence in bridge[0]:
            w.say(sentence, ASSUMPTION, c.r(4), urls=bridge[1])
    if not c.f.non_gaap and any(non_gaap_only(c.src, "eps", y) for y in c.f.fc_years[:2]):
        w.say(
            "The brokers' EPS estimates are on a non-GAAP basis, so they are not compared with our GAAP "
            "EPS here",
            CONSENSUS,
            c.r(4),
        )
    w.end()
    proof = proof_points(c)
    if proof:
        w.lead("What would prove us right or wrong")
        for text in proof:
            w.bullet(text, JUDGMENT, c.r(4))
    return w


def proof_points(c: Ctx) -> list[str]:
    """Measurable signals: the base case's figures against the downside case's, for the first forecast
    year that is still mostly ahead. A year with half or more of its quarters reported cannot prove the
    view wrong (dress rehearsal 2: "FY26E growth 11.9% vs 11.8%" with three quarters reported), so the
    next year is used; a signal whose base and downside are within half a point is left out."""
    d, f = c.d, c.f
    out: list[str] = []
    if not f.fc_years:
        return out
    from erw.exhibits import outlook as ol

    cy = ol.current_year(d.forecast or {})
    i = 1 if cy is not None and len(cy.reported) >= 2 and len(f.fc_years) > 1 else 0
    y = f.fc_years[i]
    g_b = f.f("growth", i)
    rev_d = d.fc_line("revenue", "downside")
    prev = (rev_d[i - 1] if i and len(rev_d) > i else None) if i else f.h("revenue")
    if g_b is not None and rev_d and len(rev_d) > i and prev:
        g_d = rev_d[i] / prev - 1 if rev_d[i] else None
        if g_d is not None and g_b - g_d >= 0.005:
            out.append(
                f"Right if {y} revenue growth runs at {pct(g_b)} or better (our base case); wrong if it "
                f"slows towards {pct(g_d)} (our downside case)"
            )
    om_b = f.f("op_margin", i)
    oi_d = d.fc_line("operating_income", "downside")
    if om_b is not None and oi_d and rev_d and len(oi_d) > i and len(rev_d) > i and rev_d[i]:
        om_d = oi_d[i] / rev_d[i]
        if abs(om_d - om_b) >= 0.001:
            out.append(
                f"Right if the {y} operating margin holds near {pct(om_b)}; wrong if it falls towards "
                f"{pct(om_d)}"
            )
    see = watch.measures(c)
    if see.modelled:
        line = (
            f"Watch {see.said(3)} each quarter: two quarters behind the base-case path would break the thesis"
        )
        if see.followed:  # reported by the company, but there is no path of ours to be behind
            line += f". We also follow {see.said(2, followed=True)}, which our model does not forecast"
        out.append(line)
    return out


# ------------------------------------------------------------------ estimates / financial analysis
BANK_TABLE = (
    ("Net interest income", "net_interest_income", "m"),
    ("Net interest margin", "nim", "%"),
    ("Noninterest income", "fee_income", "m"),
    ("Efficiency ratio", "efficiency_ratio", "%"),
    ("Provision for credit losses", "provision", "m"),
    ("ROTCE", "rotce", "%"),
    ("CET1 ratio", "cet1_ratio", "%"),
    ("Tangible book value per share ($)", "tbvps", "$"),
)


SAAS_TABLE = (
    ("Ending ARR", "arr", "m"),
    ("Net revenue retention", "nrr", "%"),
    ("Billings", "billings", "m"),
    ("Current RPO", "crpo", "m"),
    ("FCF less SBC", "fcf_less_sbc", "m"),
    ("Rule of 40", "rule_of_40", "%"),
)


def _table(c: Ctx) -> list[list[str]]:
    f = c.f
    hist_n = min(3, len(f.years))
    fc_n = min(2, len(f.fc_years))
    cols = f.years[-hist_n:] + [y for y in f.fc_years[:fc_n]]
    if not cols:
        return []

    def series(item: str, fc_item: str | None = None) -> list[float | None]:
        h: list[float | None] = list((f.hist.get(item) or [])[-hist_n:]) if hist_n else []
        pad: list[float | None] = [None] * (hist_n - len(h))
        fc: list[float | None] = list((f.fc.get(fc_item or item) or [])[:fc_n])
        tail: list[float | None] = [None] * (fc_n - len(fc))
        return pad + h + fc + tail

    rows = [["$ millions"] + cols]

    def add(label: str, vals: list[float | None], fmt: str) -> None:
        if sum(v is not None for v in vals) < 2:
            return
        cells = []
        for v in vals:
            if v is None:
                cells.append("-")
            elif fmt == "m":
                cells.append(f"{v:,.0f}")
            elif fmt == "%":
                cells.append(f"{v * 100:.1f}%")
            else:
                cells.append(f"{v:,.2f}")
        rows.append([label] + cells)

    def bank(item: str) -> list[float | None]:
        """A bank (or SaaS) template line: the reported base year in the last history column, then the
        forecast."""
        vals = list(f.bank.get(item) or f.saas.get(item) or f.retail.get(item) or [])
        h: list[float | None] = [None] * hist_n
        if hist_n and vals:
            h[-1] = vals[0]
        fc = vals[1 : fc_n + 1]
        return h + fc + [None] * (fc_n - len(fc))

    add("Revenue", series("revenue"), "m")
    add("Revenue growth", series("growth"), "%")
    if f.is_bank:  # a bank is read through its spread, credit, costs, returns and capital, not margins
        for label, item, fmt in BANK_TABLE:
            add(label, bank(item), fmt)
    else:
        if not f.financial:
            add("Gross margin", series("gross_margin"), "%")
        add("Operating income", series("operating_income"), "m")
        add("Operating margin", series("op_margin"), "%")
    if f.is_saas:  # the SaaS template's lines (what the company reports, or the model calculates)
        for label, item, fmt in SAAS_TABLE:
            add(label, bank(item), fmt)
    for label, item, fmt in retail_text.TABLE:  # the retail template's lines; none for another company
        if f.retail.get(item):
            vals, past = bank(item), retail_text.reported(c.d, item)
            shown = [v if v is not None else past.get(y) for v, y in zip(vals, cols, strict=True)]
            add(label, shown, fmt)
    if f.non_gaap:
        add("Non-GAAP operating margin", series("op_margin_ng"), "%")
    add("Net income", series("net_income"), "m")
    add("GAAP diluted EPS ($)" if f.non_gaap else "Diluted EPS ($)", series("eps_diluted"), "$")
    if f.non_gaap:
        add("Non-GAAP EPS ($)", series("eps_ng"), "$")
    return rows if len(rows) > 2 else []


def estimates(c: Ctx, full: bool = False) -> Writer:
    """Estimates (sell-side) or the whole financial analysis (``full``: CFA layout)."""
    w = Writer()
    f, d = c.f, c.d
    rows = _table(c)
    if rows:
        w.table(
            rows,
            "History is from the approved Stage 3 (company filings); estimates are the approved Stage 4 "
            "base case",
            SOURCE,
            c.r(3, 4),
        )
    if c.src.share_basis_note:
        # per-share history is not what older filings printed: say why, once, under the table
        w.note(c.src.share_basis_note)
        w.end()
    for note in c.src.growth_notes:
        # growth that includes an acquisition: organic where the filings give it, flagged where they don't
        w.note(note)
        w.end()
    cg, span = f.cagr("revenue")
    if cg is not None:
        w.say(
            f"Revenue increased at a compound annual growth rate (CAGR) of {pct(cg)} over {span} to "
            f"{musd(f.h('revenue'))} in {f.last}",
            FACT,
            c.r(3),
        ).cite("revenue")
    for i in range(min(2, len(f.fc_years))):
        g, rev = f.f("growth", i), f.f("revenue", i)
        if rev is None:
            continue
        line = f"We forecast {f.fc_years[i]} revenue of {musd(rev)} ({pct(g, 1, sign=True)} growth)"
        om, eps = f.f("op_margin", i), f.f("eps_diluted", i)
        gw = "GAAP " if f.non_gaap else ""
        if om is not None and not f.is_bank:
            line += f", {'a GAAP' if gw else 'an'} operating margin of {pct(om)}"
        if eps is not None:
            line += f" and {gw}diluted EPS of {money(eps)}"
        w.say(line, ASSUMPTION, c.r(4)).cite(*(("margins", "eps") if i == 0 else ()))
        if f.is_bank and (bank_line := _bank_forecast(f, i)):
            w.say(f"That rests on {bank_line}", ASSUMPTION, c.r(4))
        if f.is_saas and (saas_line := _saas_forecast(f, i)):
            w.say(saas_line, ASSUMPTION, c.r(4))
        ng = _non_gaap_line(c, i)
        if ng:
            w.say(ng, ASSUMPTION, c.r(4))
    retail_text.calendar_note(d, w, min(2, len(f.fc_years)), c.r(4))
    w.end()
    # against the Street and guidance
    if f.non_gaap:
        _street_lines_non_gaap(c, w)
    for i in range(min(2, len(f.fc_years))):
        if f.non_gaap:
            break
        y = f.fc_years[i]
        for metric, ours, fmt in (
            ("revenue", f.f("revenue", i), musd),
            ("eps", f.f("eps_diluted", i), money),
        ):
            s = street(c.src, metric, y, gaap_only=metric == "eps")
            if metric == "eps" and ours and s is None and basis_unstated(c.src, "eps", y):
                w.note(
                    f"The brokers' {y} EPS figures do not say whether they are GAAP or non-GAAP, so they are "
                    "not set against our GAAP EPS"
                )
                continue
            if ours and s and s.median:
                kind = GUIDANCE if s.kind == "guidance" else CONSENSUS
                label = "revenue" if metric == "revenue" else "GAAP EPS"
                w.say(
                    f"Our {y} {label} of {fmt(ours)} is {pct(ours / s.median - 1, 1, sign=True)} against "
                    f"{s.who} at {fmt(s.median)}",
                    kind,
                    c.r(4),
                    docs=s.docs(),
                ).cite("consensus")
            elif ours and metric == "eps" and non_gaap_only(c.src, "eps", y):
                w.say(
                    f"The brokers publish {y} EPS only on a non-GAAP basis, so it is not set against our "
                    "GAAP EPS",
                    CONSENSUS,
                    c.r(4),
                )
    if not d.street_rows:
        w.say(
            "No Street estimates are available in the uploaded documents or an imported consensus file, so "
            "the estimates stand without a consensus comparison",
            FACT,
            c.r(4),
        )
    guidance = [g for g in (d.forecast or {}).get("guidance_track") or [] if isinstance(g, dict)]
    gline = _guidance_line(c, guidance)
    if gline:
        w.say(gline[0], GUIDANCE, c.r(4), docs=gline[1])
    w.end()
    # estimate changes: against our last approved estimates (erw.services.estimate_history)
    _estimate_changes(c, w)
    w.end()
    if full:
        _profitability(c, w)
        _cash_and_balance(c, w)
    else:
        _cash_line(c, w)
    saas_text.estimates_lines(c, w)
    industrial_text.estimates_lines(c, w)
    kp = [] if outlook.kpi_table(c, w) else _kpi_table(c)
    if kp:
        w.table(
            kp,
            "KPI values are those the company reported in the uploaded documents and filings",
            SOURCE,
            c.r(2, 3),
        )
    outlook.near_term(c, w)
    return w


def _street_lines_non_gaap(c: Ctx, w: Writer) -> None:
    """Our estimates against the Street when the draft compares on non-GAAP: revenue as before, EPS and
    the operating margin like with like (non-GAAP to non-GAAP where both sides have it, else GAAP to
    GAAP), the GAAP figure and the reconciliation once, and a note for any figure not compared."""
    f = c.f
    for i in range(min(2, len(f.fc_years))):
        y = f.fc_years[i]
        rev = f.f("revenue", i)
        s = street(c.src, "revenue", y)
        if rev and s and s.median:
            w.say(
                f"Our {y} revenue of {musd(rev)} is {pct(rev / s.median - 1, 1, sign=True)} against "
                f"{s.who} at {musd(s.median)}",
                GUIDANCE if s.kind == "guidance" else CONSENSUS,
                c.r(4),
                docs=s.docs(),
            )
        for metric in ("eps", "operating_margin"):
            cmp = earnings_compare(c.src, f, metric, i)
            x = cmp.diff
            if x is None:
                if cmp.note:
                    w.note(cmp.note)
                continue
            fig = street(c.src, metric, y, basis=cmp.basis)
            gap = x.gap_text() if x.unit == "pct" else pct(x.gap, 1, sign=True)
            w.say(
                f"Our {y} {x.metric} of {x.ours_text()} is {gap} against {x.who} at {x.street_text()}",
                GUIDANCE if fig is not None and fig.kind == "guidance" else CONSENSUS,
                c.r(4),
                docs=x.docs,
            )
    bridge = gaap_bridge(c, 0)
    if bridge:
        for sentence in bridge[0]:
            w.say(sentence, ASSUMPTION, c.r(4), urls=bridge[1])


def _non_gaap_line(c: Ctx, i: int) -> str:
    """Our non-GAAP operating margin and EPS for forecast year ``i`` (the Stage 4 layer), when the draft
    compares on non-GAAP. Every figure names its basis."""
    f = c.f
    if not f.non_gaap or i >= len(f.fc_years):
        return ""
    om, eps = f.f("op_margin_ng", i), f.f("eps_ng", i)
    parts = []
    if om is not None:
        parts.append(f"a non-GAAP operating margin of {pct(om)}")
    if eps is not None:
        parts.append(f"non-GAAP EPS of {money(eps)}")
    if not parts:
        return ""
    return f"On the non-GAAP basis the Street uses, our {f.fc_years[i]} forecast is {join_names(parts)}"


def gaap_bridge(c: Ctx, i: int = 0) -> tuple[list[str], list[str]] | None:
    """From non-GAAP back to GAAP for forecast year ``i``: our GAAP EPS against our non-GAAP EPS, then
    the adjustments behind the difference, which are the company's own reconciliation lines carried into
    the forecast (cited to the 8-K exhibit they were read from). Returns (sentences, urls)."""
    f = c.f
    if not f.non_gaap or i >= len(f.fc_years):
        return None
    ng_eps = f.f("eps_ng", i)
    g_eps = f.f("eps_diluted", i)
    if g_eps is None:
        g_eps = f.f("eps_gaap_layer", i)
    if ng_eps is None or not g_eps or g_eps <= 0:
        return None
    out = [f"Our {f.fc_years[i]} GAAP diluted EPS is {money(g_eps)}, against non-GAAP EPS of {money(ng_eps)}"]
    items = adjustment_names(f, i)
    if items:
        # the adjustments in a sentence of their own, with no number: the checks read a figure next to
        # "stock-based compensation" as that line's value or growth
        out.append(
            "The difference is the company's own reconciliation carried into our forecast: non-GAAP "
            f"earnings leave out {join_names(items)}, net of their tax effect"
        )
    src = f.layer.get("base_source") or {}
    url = str(src.get("url") or "") if isinstance(src, dict) else ""
    return out, [url] if url else []


def _target_basis_lines(c: Ctx, eb: str, note: str) -> list[str]:
    """What earnings the target multiple uses (Stage 5's ``earnings_basis``) and, when that is not the
    basis the draft compares with the Street on, that the two differ."""
    out = []
    why = note.split(":", 1)[1].strip().rstrip(".") if ":" in note else ""
    out.append(
        f"The target multiple is applied to {bs.label(eb)} earnings" + (f", following {why}" if why else "")
    )
    draft = c.f.basis
    if eb != draft:
        out.append(
            f"Our estimates are compared with the Street on a {bs.label(draft)} basis, while the target "
            f"uses {bs.label(eb)} earnings: the two are not mixed in any one comparison"
        )
    return out


def _implied_growth(c: Ctx, first: float | None) -> tuple[str, float | None, float | None]:
    """(the year in words, the growth the share price implies for it, ours for the same year). A year that
    is almost over is held at the base case, so the implied growth is often the second year's: it is never
    set against ``first``, our first year's, unless the path does not say which year it is."""
    if not sc.general_dcf_is_ours(c.d.valuation):
        return "", None, None
    got = sc.reverse_dcf_first_year(c.d.valuation)
    if got is None:
        return "", None, None
    year, implied, ours = got
    return (year if year else "first-year"), implied, (ours if year else first)


def _guidance_line(c: Ctx, track: list[dict[str, Any]]) -> tuple[str, list[str]] | None:
    for g in track:
        metric = str(g.get("metric") or g.get("line") or "").lower()
        if "revenue" not in metric:
            continue
        lo, hi = g.get("low"), g.get("high")
        val = g.get("value") or g.get("guidance")
        # one fiscal-year style in the report: "Q4 FY2026" -> "Q4 FY26"
        period = re.sub(r"\bFY ?20(\d\d)\b", r"FY\1", str(g.get("period") or ""))
        ours = g.get("ours") or g.get("model")
        rate = str(g.get("unit") or "") == "pct" or metric.endswith("growth")
        if rate:  # guided as growth: 0.20 is 20%, not dollars
            if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo != hi:
                text = f"Company guidance for {period} revenue growth is {pct(lo)} to {pct(hi)}"
            elif isinstance(val, (int, float)):
                text = f"Company guidance for {period} revenue growth is {pct(val)}"
            else:
                continue
            return text, [str(g.get("doc_id"))] if g.get("doc_id") else []
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
            text = f"Company guidance for {period} revenue is {musd(lo)} to {musd(hi)}"
        elif isinstance(val, (int, float)):
            text = f"Company guidance for {period} revenue is {musd(val)}"
        else:
            continue
        if isinstance(ours, (int, float)):
            text += f"; our model has {musd(ours)}"
        return text, [str(g.get("doc_id"))] if g.get("doc_id") else []
    return None


def _estimate_changes(c: Ctx, w: Writer) -> None:
    """Old versus new, in the words of the "Estimate changes" exhibit (the report checks read them back
    against the same table). When the earlier versions could not be read, nothing is said about them:
    "first report" is only written when the records were read and hold no earlier version."""
    from erw.engine import estimate_changes as ec

    d = c.d
    if d.estimates is None:
        if d.estimates_error:
            c.notes.append(
                f"Estimate changes: our earlier approved estimates could not be read ({d.estimates_error}), "
                "so no change is reported"
            )
        return
    t = d.estimate_table()
    if t is None or not t.rows:
        return
    for sentence in ec.sentences(t):
        w.say(sentence, FACT if sentence.startswith("These are") else ASSUMPTION, c.r(4, 5))
    w.cite("estimate_changes")
    for name, why in t.left_out:
        c.notes.append(f"Estimate changes: {name} left out, {why}")


def _saas_forecast(f: Fin, i: int) -> str:
    """The SaaS lines of one forecast year's sentence: ARR and NRR (if the company reports them), billings,
    FCF less SBC and the Rule of 40."""
    y = f.fc_years[i] if i < len(f.fc_years) else ""
    parts = []
    if (arr := f.s("arr", i + 1)) is not None:
        nrr = f.s("nrr", i + 1)
        parts.append(
            f"ending ARR of {musd(arr)}" + (f" at net revenue retention of {pct(nrr, 0)}" if nrr else "")
        )
    elif (crpo := f.s("crpo", i + 1)) is not None:
        parts.append(f"current RPO of {musd(crpo)}")
    if (bill := f.s("billings", i + 1)) is not None:
        parts.append(f"billings of {musd(bill)}")
    if (less := f.s("fcf_less_sbc", i + 1)) is not None:
        parts.append(f"free cash flow less stock compensation of {musd(less)}")
    if (r40 := f.s("rule_of_40", i + 1)) is not None:
        parts.append(f"a Rule of 40 score of {pct(r40, 0)}")
    return f"For {y} that means {join_names(parts)}" if y and len(parts) >= 2 else ""


def _saas_metrics(c: Ctx, w: Writer) -> None:
    """A SaaS company's operating metrics: the reported base year against the last forecast year, and
    what the company does not report (so the model does not estimate)."""
    f = c.f
    n = max((len(v) for v in f.saas.values()), default=0) - 1
    last = f.fc_years[n - 1] if 0 < n <= len(f.fc_years) else ""
    for label, item, kind in (
        ("ending annual recurring revenue (ARR)", "arr", "m"),
        ("net revenue retention", "nrr", "%"),
        ("gross revenue retention", "grr", "%"),
        ("current remaining performance obligations (cRPO)", "crpo", "m"),
        ("free cash flow less stock-based compensation", "fcf_less_sbc", "m"),
        ("Rule of 40 score", "rule_of_40", "%"),
    ):
        v0 = f.s(item, 0)
        if v0 is None:
            continue
        show = musd if kind == "m" else (lambda v: pct(v, 0))
        w.say(f"The {label} was {show(v0)} in {f.last}", FACT, c.r(3, 4))
        v1 = f.s(item, n) if last else None
        if v1 is not None:
            w.say(f"We forecast {show(v1)} by {last}", ASSUMPTION, c.r(4))
    missing = [m for m in f.saas_info.get("not_reported") or [] if m in ("ARR", "Net revenue retention")]
    if missing:
        names = join_names([m if m == "ARR" else m.lower() for m in missing])
        # what the approved history holds, not what the company does: a broker may quote the figure
        w.note(f"The approved history has no figure for {names}, so the model does not estimate it")


def _bank_forecast(f: Fin, i: int) -> str:
    """The bank lines of one forecast year's sentence: NIM, provisions and ROTCE (whichever exist)."""
    parts = []
    if (nim := f.b("nim", i + 1)) is not None:
        parts.append(f"a net interest margin of {pct(nim, 2)}")
    if (prov := f.b("provision", i + 1)) is not None:
        parts.append(f"provisions for credit losses of {musd(prov)}")
    if (rotce := f.b("rotce", i + 1)) is not None:
        parts.append(f"a ROTCE of {pct(rotce)}")
    return join_names(parts)


def _bank_profitability(c: Ctx, w: Writer) -> None:
    """A bank's profitability: spread, cost efficiency, credit cost and returns on tangible equity, the
    reported base year against the last forecast year (the bank template, erw.engine.bank_model)."""
    f = c.f
    n = len(f.bank.get("nim") or []) - 1
    last = f.fc_years[n - 1] if 0 < n <= len(f.fc_years) else ""
    for label, item, decimals in (
        ("net interest margin", "nim", 2),
        ("efficiency ratio (noninterest expense over revenue)", "efficiency_ratio", 1),
        ("cost of credit (provisions over average loans)", "credit_cost", 2),
        ("return on tangible common equity (ROTCE)", "rotce", 1),
    ):
        v0 = f.b(item, 0)
        if v0 is None:
            continue
        w.say(f"The {label} was {pct(v0, decimals)} in {f.last}", FACT, c.r(3, 4))
        v1 = f.b(item, n) if last else None
        if v1 is not None:
            w.say(f"We forecast {pct(v1, decimals)} by {last}", ASSUMPTION, c.r(4))
        if item == "nim":
            spread = _bank_spread(f)
            if spread:
                w.say(f"In {f.last} the margin rested on {spread}", FACT, c.r(3, 4))


def _bank_spread(f: Fin) -> str:
    """What the base year's margin rests on: the yields earned and the costs paid (the spread build)."""
    parts = []
    for label, item in (
        ("a yield on loans of", "loan_yield"),
        ("a yield on cash, securities and other earning assets of", "other_yield"),
        ("a cost of interest-bearing deposits of", "deposit_cost"),
        ("a cost of borrowings and other funding of", "funding_cost"),
    ):
        v = f.b(item, 0)
        if v is not None:
            parts.append(f"{label} {pct(v, 2)}")
    if not any(p.startswith("a yield on loans") for p in parts) and (y := f.b("asset_yield", 0)):
        parts.insert(0, f"a yield on earning assets of {pct(y, 2)}")
    if not any("deposits" in p for p in parts) and (cf := f.b("cost_of_funds", 0)):
        parts.append(f"a cost of funds of {pct(cf, 2)}")
    return join_names(parts) if len(parts) >= 2 else ""


def _profitability(c: Ctx, w: Writer) -> None:
    f = c.f
    w.lead("Profitability")
    if f.is_bank:
        _bank_profitability(c, w)
        w.end()
        return
    if not f.financial and f.h("gross_margin", 0) is not None and f.h("gross_margin") is not None:
        w.say(
            f"The gross margin moved from {pct(f.h('gross_margin', 0))} in {f.years[0]} to "
            f"{pct(f.h('gross_margin'))} in {f.last}",
            FACT,
            c.r(3),
        )
    if f.h("op_margin", 0) is not None and f.h("op_margin") is not None:
        w.say(
            f"The operating margin moved from {pct(f.h('op_margin', 0))} to {pct(f.h('op_margin'))} over "
            "the same years",
            FACT,
            c.r(3),
        ).cite("margins")
    if f.h("net_margin") is not None:
        w.say(
            f"Net income was {musd(f.h('net_income'))} in {f.last}, a net margin of {pct(f.h('net_margin'))}",
            FACT,
            c.r(3),
        )
    roe = f.h("roe")
    if roe is not None:
        w.say(f"Return on average equity (ROE) was {pct(roe)} in {f.last}", FACT, c.r(3)).cite("roe")
    if f.is_saas:
        _saas_metrics(c, w)
    retail_text.metrics(c, w)
    w.end()


def _cash_and_balance(c: Ctx, w: Writer) -> None:
    f = c.f
    w.lead("Cash flow and balance sheet")
    if not f.financial:
        fcf, cfo = f.h("fcf"), f.h("cfo")
        if fcf is not None and cfo is not None:
            ni = f.h("net_income")
            line = f"In {f.last} operating cash flow was {musd(cfo)} and free cash flow was {musd(fcf)}"
            if ni:
                line += f", a free-cash-flow conversion of {pct(fcf / ni, 0)} of net income"
            w.say(line, FACT, c.r(3)).cite("fcf")
    bb, dv = f.h("buybacks"), f.h("dividends")
    if bb or dv:
        parts = []
        if bb:
            parts.append(f"repurchased {musd(abs(bb))} of shares")
        if dv:
            parts.append(f"paid {musd(abs(dv))} in dividends")
        w.say(f"In {f.last} {c.name} {join_names(parts)}", FACT, c.r(3)).cite("capital_returns")
    cash = (f.h("cash") or 0) + (f.h("securities") or 0)
    debt = f.h("debt")
    if debt is not None and cash and not f.financial:
        net = cash - debt
        held = f"cash of {musd(f.h('cash'))}" if f.h("cash") is not None else ""
        if f.h("securities"):
            held += f"{' and ' if held else ''}investments of {musd(f.h('securities'))}"
        w.say(
            f"At the {f.last} year end it held {held} against debt of {musd(debt)}, "
            f"net {'cash' if net >= 0 else 'debt'} of {musd(abs(net))}",
            FACT,
            c.r(3),
        )
    if f.is_bank:
        _bank_capital(c, w)
    elif f.financial and (eq := f.h("equity")) and (ta := f.h("total_assets")):
        w.say(
            f"Equity was {pct(eq / ta)} of total assets at the {f.last} year end "
            f"(leverage of {times(ta / eq)})",
            FACT,
            c.r(3),
        )
    w.end()


def _bank_capital(c: Ctx, w: Writer) -> None:
    """CET1 and tangible book from the bank template. CET1 is shown only when the analyst entered it (it
    is not in SEC XBRL); otherwise the text says capital was not modelled, never a ratio."""
    f = c.f
    cet0 = f.b("cet1_ratio", 0)
    n = len(f.bank.get("tbvps") or []) - 1
    last = f.fc_years[n - 1] if 0 < n <= len(f.fc_years) else ""
    if cet0 is not None:
        w.say(f"The CET1 ratio was {pct(cet0)} at the {f.last} year end", FACT, c.r(3, 4))
        cet1 = f.b("cet1_ratio", n) if last else None
        if cet1 is not None:
            w.say(
                f"We forecast {pct(cet1)} by {last}, with buybacks limited to the capital above the CET1 "
                "target",
                ASSUMPTION,
                c.r(4),
            )
    else:
        w.note(
            "CET1 and risk-weighted assets are not in the SEC XBRL data and none were entered, so the "
            "forecast does not model regulatory capital"
        )
    t0, t1 = f.b("tbvps", 0), f.b("tbvps", n) if last else None
    if t0 is not None:
        line = f"Tangible book value per share was {money(t0)} in {f.last}"
        w.say(line, FACT, c.r(3, 4))
        if t1 is not None:
            w.say(f"We forecast {money(t1)} by {last}", ASSUMPTION, c.r(4))


def _cash_line(c: Ctx, w: Writer) -> None:
    """The sell-side estimates' one line on cash: free cash flow and its conversion, or a bank's ROE."""
    f = c.f
    fcf, ni = f.h("fcf"), f.h("net_income")
    if not f.financial and fcf is not None:
        line = f"Free cash flow was {musd(fcf)} in {f.last}"
        if ni:
            line += f", {pct(fcf / ni, 0)} of net income"
        w.say(line, FACT, c.r(3)).cite("fcf")
        w.end()
    elif f.financial and f.h("roe") is not None:
        w.say(f"Return on average equity (ROE) was {pct(f.h('roe'))} in {f.last}", FACT, c.r(3)).cite("roe")
        w.end()


def _period_order(p: str) -> tuple[int, int]:
    m = re.search(r"(?:Q([1-4]) )?FY ?(\d{2,4})", p)
    if not m:
        return (0, 0)
    y = int(m.group(2))
    return (y + 2000 if y < 100 else y, int(m.group(1) or 5))


def kpi_key(text: str) -> str:
    """A KPI name or metric id in one comparable form: "kpi.arr_growth" and "ARR growth" -> "arr growth"."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("kpi.", "")).strip()


def period_order(p: str) -> tuple[int, int]:
    """Sort key for "Q3 FY2025" / "FY25" / "2025" periods (a full year sorts after its quarters)."""
    m = re.search(r"(?:Q([1-4])\s*)?(?:FY\s*)?((?:19|20)?\d{2})\b", p)
    if not m:
        return (0, 0)
    y = int(m.group(2))
    return (y + 2000 if y < 100 else y, int(m.group(1) or 5))


def _kpi_table(c: Ctx) -> list[list[str]]:
    """The Stage 2 KPIs with the latest values the company reported (uploaded documents, Stage 3)."""
    names = [
        str(k.get("name"))
        for k in (c.d.business or {}).get("kpis") or []
        if isinstance(k, dict) and k.get("name")
    ]
    rep = [k for k in c.d.kpis or [] if isinstance(k, dict)]
    if not names or not rep:
        return []
    rows = [["KPI", "Latest value", "Period"]]
    for n in names:
        # by name, not by a shared word: "ARR growth" is not a product line's ARR
        want = kpi_key(n)
        hits = [
            k
            for k in rep
            if want in (kpi_key(str(k.get("label") or "")), kpi_key(str(k.get("metric") or "")))
        ]
        hit = max(hits, key=lambda k: period_order(str(k.get("period") or ""))) if hits else None
        if hit and isinstance(hit.get("value"), (int, float)):
            unit = str(hit.get("unit") or "")
            v = float(hit["value"])
            val = (
                f"{v * 100:.1f}%" if unit == "pct" else musd(v) if unit in ("usd_m", "musd") else f"{v:,.2f}"
            )
            rows.append([n, val, str(hit.get("period") or "")])
    return rows if len(rows) > 1 else []


# ------------------------------------------------------------------ valuation
def valuation(c: Ctx) -> Writer:
    w = Writer()
    d = c.d
    val = d.valuation or {}
    if not val:
        w.raw("_No approved valuation: this section needs an approved Stage 5._")
        return w
    pt = val.get("price_target") or {}
    dcf = sc.dcf_used(val)  # False for a business the DCF does not fit (a bank): no DCF sentence then
    # an industry template with a DCF of its own: the general DCF's methods, grid and reverse DCF describe
    # another valuation, so they are shown only where the two agree
    own_dcf = bool(sc.template_dcf(val))
    ours = sc.general_dcf_is_ours(val)
    if c.target:
        label = sc.price_target_label(val)
        line = f"We set the 12-month price target at {money(c.target)}"
        if label:
            line += f" using {label}"
        eb = str(pt.get("earnings_basis") or "")
        named = eb == bs.NON_GAAP or (c.f.non_gaap and eb == bs.GAAP)
        if pt.get("target_date"):
            what = f"forward {bs.label(eb)} earnings" if named else "forward earnings"
            what = FORWARD_METRIC.get(str(pt.get("metric") or ""), what)
            line += f", applied to the {what} of the 12 months to {pt['target_date']}"
        w.say(line, ASSUMPTION, c.r(5)).cite("valuation_summary", "football_field")
        if named:
            for sentence in _target_basis_lines(c, eb, str(pt.get("earnings_basis_note") or "")):
                w.say(sentence, ASSUMPTION, c.r(4, 5))
        cur = pt.get("current_multiple")
        implied = pt.get("dcf_implied_multiple")
        if isinstance(cur, (int, float)) and isinstance(pt.get("multiple"), (int, float)):
            w.say(
                f"The shares trade at {times(cur)} on the same basis, against our {times(pt['multiple'])}",
                ASSUMPTION,
                c.r(5),
            ).cite("band_", "comps", "sens_target_multiple_x_metric")
        src = pt.get("multiple_source") or {}
        derived = src.get("kind") == "dcf_implied"
        if derived:
            w.say(
                "That multiple is the one our DCF implies, so this method restates the DCF and is not an "
                "independent check on it"
                + ("; the price target is in effect the DCF alone" if pt.get("dcf_only") else ""),
                ASSUMPTION,
                c.r(5),
            )
        elif src.get("kind") == "unrecorded":
            w.say("No source is recorded for that multiple", ASSUMPTION, c.r(5))
        elif src.get("kind") == "analyst":
            w.say("That multiple is our judgment, with the reasons set out in Stage 5", ASSUMPTION, c.r(5))
        elif src.get("name"):
            w.say(f"That multiple comes from {src['name']}", ASSUMPTION, c.r(5))
        if isinstance(implied, (int, float)) and dcf and ours and not derived:
            w.say(f"Our DCF implies {times(implied)}, a cross-check on the multiple", ASSUMPTION, c.r(5))
        if not dcf:
            for x in pt.get("cross_checks") or []:
                v = _f((x or {}).get("value"))
                if v is not None and x.get("label"):
                    w.say(f"{x['label']} gives {money(v)} per share as a cross-check", ASSUMPTION, c.r(5))
    saas_text.valuation_lines(c, w)
    industrial_text.valuation_lines(c, w)
    methods = [
        m
        for m in val.get("methods") or []
        if isinstance(m, dict)
        and str(m.get("case", "base")).lower() == "base"
        and isinstance(m.get("value_per_share"), (int, float))
    ]
    if methods and dcf and not own_dcf:
        parts = [f"{_method_name(str(m.get('method')))} {money(m['value_per_share'])}" for m in methods]
        wts = [m.get("weight") for m in methods]
        line = f"Base-case values by method: {join_names(parts)}"
        cite_methods = ("valuation_summary", "football_field") if not c.target else ()
        if all(isinstance(x, (int, float)) and x for x in wts) and len(wts) > 1:
            # a blend ratio, not "60% weight": the checks read "N%" next to a case as its probability
            line += ", blended " + ":".join(f"{round(float(x) * 100):d}" for x in wts)  # type: ignore[arg-type]
        w.say(line, ASSUMPTION, c.r(5)).cite(*cite_methods)
    w.end()
    wb = val.get("wacc_build") or {}
    wacc = _f(wb.get("wacc"))
    if wacc is not None:
        parts = []
        for key, label in (
            ("risk_free", "a risk-free rate of"),
            ("equity_risk_premium", "an equity risk premium of"),
            ("erp", "an equity risk premium of"),
        ):
            v = _f(wb.get(key))
            if v is not None and not any(label in p for p in parts):
                parts.append(f"{label} {pct(v)}")
        beta = _f(wb.get("beta"))
        if beta is not None:
            parts.append(f"a beta of {beta:.2f}")
        coe = _f(wb.get("cost_of_equity"))
        if dcf:
            line = f"The DCF discounts at a WACC of {pct(wacc)}"
        elif coe is not None:
            line = f"The cost of equity is {pct(coe)}"
        else:
            line = ""
        if line and parts:
            line += f", built from {join_names(parts)}"
        if line:
            w.say(line, ASSUMPTION, c.r(5))
        tg = _f(wb.get("terminal_growth"))
        if tg is not None:
            tv = sc.terminal_value_share(val) if dcf else None
            w.say(
                f"Terminal growth is {pct(tg)}"
                + (f", and the terminal value is {pct(tv, 0)} of enterprise value" if tv is not None else ""),
                ASSUMPTION,
                c.r(5),
            )
    cases = [(cs, d.case_value(cs)) for cs in ("downside", "base", "upside")]
    cases = [(cs, v) for cs, v in cases if v is not None]
    if len(cases) >= 2:
        wts = d.weights
        parts = [
            f"{cs} {money(v)}" + (f" ({pct(wts[cs], 0)} probability)" if cs in wts else "") for cs, v in cases
        ]
        w.say(f"Scenario values per share: {join_names(parts)}", ASSUMPTION, c.r(4, 5)).cite(
            "scenario_values", "scenarios"
        )
        from erw.engine import shocks

        for cs in ("downside", "upside"):
            built = shocks.summary(d.forecast, cs)
            if built:
                w.say(
                    f"The {cs} case assumes: "
                    + "; ".join(f"{s['label'].lower()} ({s['effects'][0]['text']})" for s in built),
                    ASSUMPTION,
                    c.r(4),
                ).cite("case_risks")
        moved = {
            cs: _f(((pt.get("cases") or {}).get(cs) or {}).get("multiple")) for cs in ("downside", "upside")
        }
        base_x = _f(pt.get("multiple"))
        if base_x and all(moved.values()) and any(abs(x / base_x - 1) > 0.005 for x in moved.values() if x):
            w.say(
                f"The multiple moves with the case: {times(moved['downside'])} in the downside case and "
                f"{times(moved['upside'])} in the upside case, against {times(base_x)} in the base case",
                ASSUMPTION,
                c.r(5),
            )
        if d.case_weighted:  # the same basis as the case values above
            w.say(f"Weighted by probability they give {money(d.case_weighted)}", ASSUMPTION, c.r(4, 5))
    sens = _sensitivity_line(val) if dcf and ours else ""
    if sens:
        w.say(sens, ASSUMPTION, c.r(5)).cite("sens_wacc_x_terminal_growth", "sens_exit_multiple_x_wacc")
    when, g_rdcf, _ = _implied_growth(c, None) if dcf and ours else ("", None, None)
    if g_rdcf is not None:
        w.say(
            f"The reverse DCF shows the {money(c.price)} share price implies {when} revenue growth of "
            f"{pct(g_rdcf)}",
            ASSUMPTION,
            c.r(5),
        ).cite("reverse_dcf")
    w.end()
    bt = broker_targets(c.src)
    if bt.get("n"):
        docs = [
            f"{v['doc_id']} p.{v['page']}" if v.get("page") else str(v.get("doc_id"))
            for v in bt.get("latest") or []
            if v.get("doc_id")
        ]
        line = (
            f"Broker price targets in the uploaded reports range from {money(bt['low'])} to "
            f"{money(bt['high'])} (median {money(bt['median'])}, {bt['n']} "
            f"broker{'s' if bt['n'] != 1 else ''})"
        )
        w.say(line, CONSENSUS, c.r(5), docs=docs).cite("broker_targets", "broker_history")
        if c.target and bt.get("median"):
            w.say(
                f"Our target is {pct(c.target / bt['median'] - 1, 0, sign=True)} against that median",
                JUDGMENT,
                c.r(5),
                docs=docs,
            )
    st = street_target(c.src)
    if st:
        line = f"The {st.text}"
        if st.ratings:
            line += f"; ratings {st.ratings_text}"
        w.say(line, CONSENSUS, c.r(5), docs=[st.doc_id] if st.doc_id else None)
        if c.target and not bt.get("n"):
            w.say(
                f"Our target is {pct(c.target / st.value - 1, 0, sign=True)} against that {st.stat}",
                JUDGMENT,
                c.r(5),
            )
    _positioning(c, w, val)
    up = _upside(c)
    sug = suggested_rating(c.framing, up)
    if up is not None and sug:
        # the bands in a sentence of their own: the checks read a percentage next to "upside" as the upside
        bands = (
            "own at a target 15% or more above the price, neutral from 5% below, avoid lower"
            if c.framing == "buy_side"
            else "Buy at a target 15% or more above the price, Hold from 10% below to 15% above, Sell lower"
        )
        w.say(f"Our rating bands: {bands}", JUDGMENT, c.r(5))
        line = f"The {pct(up, 0, sign=True)} upside to the target points to {sug}"
        if c.rating and c.rating.lower() != sug.lower():
            line += f"; the report's rating is {c.rating}, a judgment beyond the bands"
        w.say(line, JUDGMENT, c.r(5))
    retail_text.lease_note(d, w)
    return w


def _positioning(c: Ctx, w: Writer, val: dict[str, Any]) -> None:
    """Who is buying and selling the shares: the market signals accepted in Stage 5 (insider transactions,
    13F ownership, short interest), each a reported fact with its source."""
    newest: dict[str, dict[str, Any]] = {}
    for s in val.get("market_signals") or []:
        if isinstance(s, dict) and s.get("key") and s.get("reading"):
            newest[str(s["key"])] = s
    if not newest:
        return
    w.lead("Ownership and positioning")
    for s in newest.values():
        text = str(s["reading"]).strip().rstrip(".")
        w.say(text, FACT, c.r(5), urls=[str(s["url"])] if s.get("url") else None)


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# what a price target's multiple is applied to, by its forward metric (P/E and EV multiples: earnings)
FORWARD_METRIC = {
    "bvps": "forward book value per share",
    "ffops": "forward FFO per share",
    "revenue": "forward revenue",
    "fcf": "forward free cash flow",
}


def _method_name(m: str) -> str:
    named = {"dcf": "DCF", "comps": "peer multiples", "ddm": "dividend discount", "nav": "NAV"}
    if "_" in m and m.lower() not in ("residual_income",):
        return " ".join(named.get(w, w) for w in m.lower().split("_"))
    return _method_name_one(m)


def _method_name_one(m: str) -> str:
    return {
        "dcf": "DCF",
        "comps": "peer multiples",
        "ddm": "dividend discount",
        "residual_income": "residual income",
        "sotp": "sum of the parts",
        "nav": "NAV",
    }.get(m.lower(), m.replace("_", " "))


def _sensitivity_line(val: dict[str, Any]) -> str:
    """The range of a sensitivity grid of the approved valuation ({"grid": {row: {col: value}}})."""
    sens = val.get("sensitivities") or {}
    if not isinstance(sens, dict):
        return ""
    for key, what in (
        ("wacc_x_terminal_growth", "WACC and terminal-growth"),
        ("wacc_growth", "WACC and terminal-growth"),
        ("exit_multiple_x_wacc", "exit-multiple and WACC"),
    ):
        block = sens.get(key)
        grid = block.get("grid") if isinstance(block, dict) else None
        vals: list[float] = []
        if isinstance(grid, dict):
            for row in grid.values():
                if isinstance(row, dict):
                    vals += [float(v) for v in row.values() if isinstance(v, (int, float))]
        elif isinstance(grid, list):
            vals = [
                float(v) for row in grid if isinstance(row, list) for v in row if isinstance(v, (int, float))
            ]
        if len(vals) >= 4:
            return (
                f"Across the {what} sensitivity grid the DCF value ranges from "
                f"{money(min(vals))} to {money(max(vals))} per share"
            )
    return ""


# ------------------------------------------------------------------ risks
def risks(c: Ctx) -> Writer:
    w = Writer()
    if not c.risks:
        w.raw(
            "_No company-specific risk could be drafted: "
            f"{c.src.problem('10-K') or 'the 10-K risk factors were not read'}, and the uploaded broker "
            "reports name none. Write the risks by hand._"
        )
        outlook.scenario_warnings(c, w)
        return w
    w.say(
        f"We see {len(c.risks)} company-specific risks to the target. Probability and impact are rated 1 to "
        "5 by rule from the filings, the brokers and the model, and feed the risk matrix",
        JUDGMENT,
        c.r(2, 4, 5),
    ).cite("risk_matrix")
    cushion = _cushion(c)
    if cushion:
        # what limits the damage from any risk is said once, here: not as "the mitigant" of each of them
        w.say(f"Against all of them, {cushion}", FACT, c.r(3))
    w.end()
    outlook.scenario_warnings(c, w)
    for i, r in enumerate(c.risks, start=1):
        # a short title (erw.services.report_draft.risks.title), then the headline sentence as the body
        w.lead(f"{i}. {r.name}")
        w.say(
            r.description,
            FACT if r.sources or r.quotes else JUDGMENT,  # our own wording when no document names the risk
            [] if r.sources or r.quotes else c.r(4),
            urls=[u for u in r.sources if u.startswith("http")],
            docs=[u for u in r.sources if not u.startswith("http")],
        )
        for q in r.quotes[:1]:
            w.say(f"{q.broker} also flags it: “{short_quote(q.text, 28)}”", FACT, docs=[q.doc_ref])
        w.say(
            f"Probability {r.probability} of 5 and impact {r.impact} of 5 ({r.why_rated})",
            JUDGMENT,
            c.r(2, 4),
        )
        if r.mitigation:
            w.say(
                f"Mitigation: {r.mitigation}",
                FACT,
                urls=[r.mitigation_source] if r.mitigation_source else None,
            )
        else:
            where = "the 10-K (Items 1 and 7)" if r.from_10k and c.src.tenk else "the documents read"
            w.note(f"Mitigation: none specific to this risk was found in {where}; state yours")
        if r.downside:
            w.say(f"In the model: {r.downside}", ASSUMPTION, c.r(4, 5))
        w.end()
    return w


def _cushion(c: Ctx) -> str:
    """The balance sheet or margin that limits the damage from any risk, as one fact, or "" when the
    figures show no cushion (net debt with no cash figure, an operating loss): none is claimed then."""
    f = c.f
    cash = (f.h("cash") or 0) + (f.h("securities") or 0)
    debt = f.h("debt")
    if not f.financial and debt is not None and cash:
        net = cash - debt
        if net >= 0:
            return (
                f"net cash of {musd(net)} at the {f.last} year end limits the financial damage while "
                "management responds"
            )
        return (
            f"cash and investments of {musd(cash)} at the {f.last} year end give time to respond, against "
            f"debt of {musd(debt)}"
        )
    om = f.h("op_margin")
    if om is not None and om > 0:
        return f"an operating margin of {pct(om)} in {f.last} leaves a cushion before losses"
    return ""


# ------------------------------------------------------------------ catalysts
def catalysts(c: Ctx) -> Writer:
    w = Writer()
    if not c.catalysts:
        w.raw("_No dated forward event was found in the filings or the uploaded documents._")
        return w
    for cat in c.catalysts:
        when = cat.when if cat.date else "date not found"
        line = f"{cat.event}: {when}"
        if cat.basis:
            line += f" ({cat.basis})"
        w.bullet(
            line,
            cat.claim,
            c.r(1) if not cat.sources else None,
            urls=[s for s in cat.sources if s.startswith("http")],
            docs=[s for s in cat.sources if not s.startswith("http")],
        )
    w.cite("catalysts")
    w.end()
    first = next((x for x in c.catalysts if "results" in x.event.lower()), None)
    if first and c.f.fc_years:
        see = watch.measures(c).said(2)
        growth = c.f.f("growth")
        path = f" ({pct(growth)} revenue growth)" if growth is not None else ""
        w.say(
            f"At the next results, {see or 'revenue'} against our {c.f.fc_years[0]} path"
            f"{path} is what would move the shares toward or away from the target",
            JUDGMENT,
            c.r(4),
        )
    return w


# ------------------------------------------------------------------ ESG
GOV_ORDER = (
    "board_independence",
    "board_leadership",
    "board_tenure",
    "board_diversity",
    "committees",
    "auditor",
    "related_party",
    "cyber_governance",
    "legal",
)
PAY_ORDER = ("ceo_pay", "pay_mix", "pay_measures", "pay_ratio", "say_on_pay", "pay_alignment")
OWN_ORDER = ("major_holders", "insider_ownership", "control")


def _esg_say(w: Writer, c: Ctx, x: Any) -> None:
    # one way of writing years in the report ("FY25", as the rest of the draft does)
    text = re.sub(r"\b[Ff]iscal (?:[Yy]ear )?20(\d{2})\b", r"FY\1", x.text)
    w.say(
        text,
        FACT,
        c.r(2) if x.from_stage else None,
        urls=[x.source] if x.source.startswith("http") else None,
    )


def _ordered(facts: list[Any], order: tuple[str, ...]) -> list[Any]:
    rank = {t: i for i, t in enumerate(order)}
    return sorted(facts, key=lambda x: rank.get(x.topic, len(rank)))


def _esg_risk(c: Ctx, label: str, topic: str) -> str:
    """The name of a listed risk about an ESG topic (by the topic's words), or ""."""
    from erw.ingest import industry_library as lib

    words = (lib.esg_topics().get(topic) or {}).get("words") or []
    if not words:
        return ""
    pat = re.compile(r"\b(?:" + "|".join(words) + r")", re.I)
    for r in c.risks:
        if pat.search(r.name) or pat.search(r.description):
            return r.name
    return ""


SHORT_GOV = ("say_on_pay", "board_independence", "board_leadership", "pay_alignment", "control")


def esg_short(c: Ctx) -> Writer:
    """ESG and governance in a sell-side note (an optional section): one paragraph. The factors material
    to the industry, the few governance facts a reader of a note needs (say on pay, board independence
    and leadership, pay versus performance, voting control), the governance view, and the material E or S
    topics that are among the risks to the price target. Same facts and labels as the CFA section."""
    from erw.ingest import industry_library as lib
    from erw.services.esg_governance import Assessment

    w = Writer()
    e = c.esg
    stage = c.r(2)
    topics = lib.esg_topics()
    labels = [str((topics.get(t) or {}).get("label") or t).lower() for t in e.material]
    if e.analyst_material:
        w.say(
            "The material ESG factors in our research are " + join_names(e.analyst_material),
            ASSUMPTION,
            stage,
        )
    elif labels:
        w.say(
            f"For {e.industry or 'a company of this kind'}, the ESG factors most likely to move value are "
            f"{join_names(labels[:3])}",
            ASSUMPTION,
            stage,
        )
    gov = {x.topic: x for x in e.facts if x.topic in SHORT_GOV}
    for t in SHORT_GOV:
        if t in gov:
            _esg_say(w, c, gov[t])
    a = e.assessment or Assessment()
    if a.concerns:
        w.say(f"Governance concerns, on our reading: {join_names(a.concerns[:3])}", JUDGMENT, stage)
    elif a.strengths:
        w.say(f"Governance strengths, on our reading: {join_names(a.strengths[:3])}", JUDGMENT, stage)
    ties: list[tuple[str, str]] = []
    for x in e.facts:
        if x.pillar in ("environmental", "social") and x.material:
            risk = _esg_risk(c, x.label, x.topic)
            if risk and risk not in [r for _, r in ties]:
                ties.append((x.label, risk))
    for lab, risk in ties[:2]:
        w.say(
            f"{lab[:1].upper() + lab[1:]} is among the risks to our price target (“{risk}”)",
            JUDGMENT,
            stage,
        )
    if not ties:
        es = [x for x in e.facts if x.pillar in ("environmental", "social") and x.material]
        if es:
            _esg_say(w, c, es[0])
    if not gov and not e.facts:
        proxy_missing = [m for m in e.unreadable if m.startswith("DEF 14A")]
        w.note(
            (
                f"The proxy statement could not be used ({proxy_missing[0].split(': ', 1)[-1]}); "
                if proxy_missing
                else ""
            )
            + "no ESG and governance facts are recorded in Stage 2: run its suggestions to add them"
        )
    w.end()
    return w


def esg(c: Ctx, short: bool = False) -> Writer:
    """Environmental, social and governance (CFA layout): the factors material to the industry, the
    board, pay alignment and ownership, the material E and S risks and what they mean for the risk list
    and the cost of equity, and a scorecard. Facts are labelled and cited; the assessment is judgment.
    ``short``: the sell-side note's one-paragraph version (:func:`esg_short`)."""
    if short:
        return esg_short(c)
    w = Writer()
    e = c.esg
    by: dict[str, list[Any]] = {}
    for x in e.facts:
        by.setdefault(x.pillar, []).append(x)
    stage = c.r(2)
    # what matters for this industry
    mat_labels = []
    from erw.ingest import industry_library as lib

    topics = lib.esg_topics()
    for t in e.material:
        lab = str((topics.get(t) or {}).get("label") or t).lower()
        mat_labels.append(lab)
    if e.analyst_material:
        w.say(
            "The material ESG factors recorded in our Stage 2 research are " + join_names(e.analyst_material),
            ASSUMPTION,
            stage,
        )
    elif mat_labels:
        w.say(
            f"For {e.industry or 'a company of this kind'}, the ESG factors most likely to move value are "
            f"{join_names(mat_labels[:5])}, alongside governance",
            ASSUMPTION,
            stage,
        )
    if e.analyst_governance:
        w.say(f"Our governance notes: {e.analyst_governance.rstrip('.')}", JUDGMENT, stage)
    w.end()
    # governance
    w.lead("Governance: the board")
    gov = _ordered(by.get("governance", []), GOV_ORDER)
    for x in gov:
        _esg_say(w, c, x)
    proxy_missing = [m for m in e.unreadable if m.startswith("DEF 14A")]
    if proxy_missing:
        w.note(
            f"The proxy statement could not be used ({proxy_missing[0].split(': ', 1)[-1]}), so the board, "
            "executive pay and ownership are not covered here; add them by hand"
        )
    w.end()
    pay = _ordered(by.get("pay", []), PAY_ORDER)
    if pay:
        w.lead("Management incentives and pay")
        for x in pay:
            _esg_say(w, c, x)
        w.end()
    own = _ordered(by.get("ownership", []), OWN_ORDER)
    if own:
        w.lead("Ownership and shareholder rights")
        for x in own:
            _esg_say(w, c, x)
        w.end()
    from erw.services.esg_governance import Assessment

    a = e.assessment or Assessment()
    if a.strengths or a.concerns:
        w.lead("Our governance view")
        if a.strengths:
            w.say(f"Governance strengths, on our reading: {join_names(a.strengths)}", JUDGMENT, stage)
        if a.concerns:
            w.say(f"Governance concerns, on our reading: {join_names(a.concerns)}", JUDGMENT, stage)
        w.end()
    # environmental and social
    for pillar, label in (("environmental", "Environmental"), ("social", "Social")):
        w.lead(label)
        facts = sorted(by.get(pillar, []), key=lambda x: not x.material)
        if facts:
            for x in facts[:3]:
                _esg_say(w, c, x)
        else:
            missing = [
                lab
                for t, lab in zip(e.material, mat_labels, strict=False)
                if (topics.get(t) or {}).get("pillar") == label[0]
            ]
            w.note(
                "Not found in the filings read: "
                + (join_names(missing) if missing else f"{pillar} disclosures")
                + "; add the company's sustainability report if this factor is material"
            )
        w.end()
    # what it means for the thesis and the valuation
    ties = []
    for x in by.get("environmental", []) + by.get("social", []):
        if not x.material:
            continue
        risk = _esg_risk(c, x.label, x.topic)
        if risk and (x.label, risk) not in ties:
            ties.append((x.label, risk))
    wb = (c.d.valuation or {}).get("wacc_build") or {}

    def num(v: Any) -> float | None:  # an input is {"value": ...}; a computed rate is a number
        return _f(v.get("value") if isinstance(v, dict) else v)

    prem = num(wb.get("size_premium"))
    if prem is None and any(num(wb.get(k)) is not None for k in ("wacc", "cost_of_equity")):
        prem = 0.0  # a discount-rate build without a company-specific premium
    if ties or a.concerns or isinstance(prem, (int, float)):
        w.lead("What it means for the thesis and the valuation")
        for lab, risk in ties[:3]:
            w.say(
                f"{lab[:1].upper() + lab[1:]} is carried in our risk assessment as “{risk}”", JUDGMENT, stage
            )
        if isinstance(prem, (int, float)) and prem > 0:
            w.say(
                f"The cost of equity includes a company-specific premium of {pct(float(prem))}, set in the "
                "valuation",
                ASSUMPTION,
                c.r(5),
            )
        elif isinstance(prem, (int, float)):
            w.say(
                "The cost of equity carries no company-specific premium, so these ESG and governance factors "
                "enter the valuation through the risk list and the scenarios, not the discount rate",
                ASSUMPTION,
                c.r(5),
            )
        if a.concerns:
            w.note(
                "If you judge a governance concern above material to value, add a company-specific premium "
                "to the cost of equity in Stage 5 or a risk with its downside"
            )
        w.end()
    # scorecard
    rows = [["Factor", "Pillar", "Material for the industry", "What the filings show"]]
    for x in gov[:4] + pay[-2:] + own[:1] + by.get("environmental", [])[:2] + by.get("social", [])[:2]:
        pillar_name = {"environmental": "E", "social": "S"}.get(x.pillar, "G")
        fy = re.sub(r"\b[Ff]iscal (?:[Yy]ear )?20(\d{2})\b", r"FY\1", x.text)  # the report's year style
        rows.append([x.name or x.label, pillar_name, "Yes" if x.material else "No", short_quote(fy, 18)])
    if len(rows) >= 4:
        w.table(
            rows,
            "ESG scorecard: the facts above as recorded from the company's filings (proxy statement, 8-K "
            "vote results, 10-K and XBRL)",
            SOURCE,
        )
    if not e.from_stage2 and e.facts:
        w.note(
            "Stage 2 recorded no ESG and governance facts, so these were read from the proxy statement and "
            "10-K for this draft; run Stage 2's suggestions to add the say-on-pay vote and pay versus "
            "performance"
        )
    if e.not_found and not proxy_missing:
        w.note(f"Not found in the filings' text: {join_names(e.not_found[:6])}")
    w.end()
    return w


# ------------------------------------------------------------------ disclosures
def disclosures(c: Ctx, template_extra: str = "") -> Writer:
    w = Writer()
    w.say(
        "This is personal research written for learning purposes; it is not a research report of a "
        "regulated firm and is not investment advice",
        FACT,
        c.r(1),
    )
    sources = []
    if c.src.tenk:
        sources.append(f"the {c.src.tenk.label}")
    if c.src.proxy:
        sources.append(f"the proxy statement ({c.src.proxy.label})")
    brokers = sorted(
        {str(r.get("broker")) for r in c.src.docs if r.get("doc_type") == "broker_report" and r.get("broker")}
    )
    if brokers:
        sources.append(f"broker reports by {join_names(brokers)} (the author's own copies)")
    if c.d.price_source:
        sources.append(f"share prices from {c.d.price_source}")
    if sources:
        w.say(
            f"Sources: {join_names(sources)}, and the approved stages of this research run",
            FACT,
            c.r(1, 2, 3, 4, 5),
        )
    w.say(
        "Sentences are labelled as reported fact, consensus, guidance, model assumption or the author's "
        "judgment; the drafting rules wrote the first draft from approved data, and the author reviewed it",
        FACT,
        c.r(1),
    )
    if template_extra:
        w.say(template_extra, FACT, c.r(1))
    if c.src.problems:
        w.raw("_Sources that could not be read for this draft: " + "; ".join(c.src.problems) + "._")
    return w


# ------------------------------------------------------------------ buy-side topics
def expected_return(c: Ctx) -> Writer:
    w = valuation(c)
    d = c.d
    rules = [r for r in (c.src.brief.get("decision_rules") or []) if isinstance(r, dict)]
    exp = sc.expected_value(d.valuation, d.forecast)
    if exp and c.price:
        w.say(
            f"Expected return to the {sc.expected_basis(d.valuation)}: "
            f"{pct(exp / c.price - 1, 0, sign=True)}",
            ASSUMPTION,
            c.r(5),
        )
    for r in rules:
        if r.get("metric") == "expected_return" and isinstance(r.get("threshold"), (int, float)):
            w.say(
                f"The brief's hurdle is an expected return of {pct(r['threshold'], 0)} to "
                f"{r.get('action') or 'own'}",
                FACT,
                c.r(1),
            )
            break
    return w


def downside(c: Ctx) -> Writer:
    w = Writer()
    d = c.d
    down = d.case_value("downside")
    if down is None:
        w.raw("_No downside case in the approved valuation._")
        return w
    w.say(
        f"Our downside case values the shares at {money(down)}"
        + (f", {pct(down / c.price - 1, 0, sign=True)} from {money(c.price)}" if c.price else ""),
        ASSUMPTION,
        c.r(5),
    )
    built = [r for r in c.risks if r.in_case]
    if built:
        w.say(
            f"It is built from {len(built)} of our named risks"
            if len(built) > 1
            else "It is built on one named risk",
            ASSUMPTION,
            c.r(4),
        )
        for r in built:
            w.bullet(f"{r.name}: {r.downside.removeprefix('the downside case has ')}", ASSUMPTION, c.r(4))
        w.cite("case_risks", "risk_matrix")
    elif c.risks:
        w.say(
            "The risks that would take it there: "
            + "; ".join(
                f"{r.name} (probability {r.probability}, impact {r.impact} of 5)" for r in c.risks[:3]
            ),
            JUDGMENT,
            c.r(2, 4),
        ).cite("risk_matrix")
    for text in proof_points(c)[:2]:
        w.say(text, JUDGMENT, c.r(4))
    return w


def exit_triggers(c: Ctx) -> Writer:
    w = Writer()
    for text in proof_points(c):
        w.bullet(text.replace("Right if", "Hold while").replace("; wrong if", "; sell if"), JUDGMENT, c.r(4))
    return w


def premortem(c: Ctx) -> Writer:
    w = Writer()
    big = [x for x in c.diffs if x.metric != "price target"][:1]
    if not c.risks and not big:
        w.raw("_No drafted risks or Street differences to draft a pre-mortem from; write it by hand._")
        return w
    w.say("If this call is wrong in 12 months, the most likely reasons are:", JUDGMENT, c.r(2, 4))
    for r in c.risks[:3]:
        w.bullet(f"{r.name}: {r.downside or 'the downside case'}", JUDGMENT, c.r(4, 5))
    for x in big:
        w.bullet(
            f"The Street was right on {x.metric}: {x.who} at {x.street_text()} against our {x.ours_text()}",
            JUDGMENT,
            c.r(4),
            docs=x.docs,
        )
    return w


def kpis_monitor(c: Ctx) -> Writer:
    w = Writer()
    see = watch.measures(c)
    if not see.named:
        w.raw("_No KPI approved in Stage 2 has a figure in the approved stages._")
        return w
    for n in see.modelled[:6]:
        w.bullet(f"{n}: check each quarter against the base-case path", JUDGMENT, c.r(2, 4))
    for n in see.followed[: max(0, 6 - len(see.modelled))]:
        w.bullet(f"{n}: follow each quarter; our model does not forecast it", JUDGMENT, c.r(2, 3))
    return w
