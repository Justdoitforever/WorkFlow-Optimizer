"""Which measures the report tells the reader to follow, and where our model stands on one of them.

The Stage 2 KPI list names what matters in the industry; a company may report only some of it and the
approved model may forecast fewer still. A report that says "two quarters below the base-case path" about a
measure with no path, or watches one it never gives a figure for, contradicts itself. So each KPI is sorted
by what the approved stages hold, for any company:

* ``modelled``: the approved forecast has it, so there is a path to compare each quarter with;
* ``followed``: the company reports it and the model does not forecast it: named, with no path claimed;
* ``left``: neither, or a name no figure can be tied to: not named, and listed for the analyst.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from erw.domain.models import StageId
from erw.ingest import name_check
from erw.services import report_numbers as rn
from erw.services.report_consistency import family
from erw.services.report_draft.business import lc_names
from erw.services.report_draft.writer import join_names, money, musd, pct


@dataclass
class Watch:
    modelled: list[str] = field(default_factory=list)
    followed: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    about: dict[str, str] = field(default_factory=dict)  # name -> the subject it measures

    @property
    def named(self) -> list[str]:
        return [*self.modelled, *self.followed]

    def said(self, n: int, *, followed: bool = False) -> str:
        """Up to ``n`` of them as a sentence names them ("free cash flow margin and ARR growth"), one per
        subject: the margin and the amount of the same measure would say one thing twice."""
        out: list[str] = []
        seen: set[str] = set()
        for name in self.followed if followed else self.modelled:
            about = self.about.get(name, name)
            if about not in seen:
                seen.add(about)
                out.append(name)
        return join_names(lc_names(out[:n]))


def numbers(c: Any) -> rn.Refs:
    """The approved figures by measure (report_numbers.Refs), read once per draft."""
    if c._numbers is None:
        inherited = c.src.inherited or {
            StageId.BUSINESS.key: c.d.business or {},
            StageId.FORECAST.key: c.d.forecast or {},
            StageId.VALUATION.key: c.d.valuation or {},
        }
        c._numbers = rn.references(inherited)
    return c._numbers


def measures(c: Any) -> Watch:
    if c._watch is not None:
        return c._watch  # type: ignore[no-any-return]
    from erw.services.report_draft.sections import kpi_key

    refs = numbers(c)
    got = [k for k in c.d.kpis or [] if isinstance(k, dict)]
    reported = {kpi_key(str(k.get(x) or "")) for k in got for x in ("label", "metric")}
    w = Watch()
    for k in (c.d.business or {}).get("kpis") or []:
        name = str(k.get("name") or "") if isinstance(k, dict) else ""
        if not name or not name_check.well_formed(name):  # a sentence fragment is not a KPI's name
            continue
        key = rn.measure_of(name, refs)
        w.about[name] = family(key) if key else name
        if key and refs.modelled(key):
            w.modelled.append(name)
        elif (key and refs.reported(key)) or kpi_key(name) in reported:
            w.followed.append(name)
        else:
            w.left.append(name)
    # the lines every model has, when the industry's own measures are not in this one
    f = c.f
    have = {rn.measure_of(n, refs) for n in w.modelled}
    usual = [
        ("revenue", "Revenue growth", f.f("growth") is not None),
        ("nim", "Net interest margin", bool(f.is_bank)),
        ("credit_cost", "Cost of credit", bool(f.is_bank)),
        ("operating_margin", "Operating margin", f.f("op_margin") is not None and not f.financial),
        ("eps_diluted", "Diluted EPS", f.f("eps_diluted") is not None),
    ]
    for key, name, ok in usual:
        if len(w.modelled) < 2 and ok and key not in have:
            w.modelled.append(name)
            w.about[name] = family(key)
    if w.left:
        c.notes.append(
            "Not named as measures to watch, because no approved stage holds a figure for them: "
            + ", ".join(w.left)
            + ". Approve the company's values in Stage 3 to bring them in."
        )
    c._watch = w
    return w


def _fmt(v: float, kind: str) -> str:
    if kind == rn.PCT:
        return pct(v)
    if kind == rn.PER_SHARE:
        return money(v)
    return musd(v) if kind == rn.MONEY else f"{v:,.1f}"


def stance(c: Any, topic: str) -> str:
    """Our model's own figure for the measure a debate is about, or that the model does not forecast it.
    "" when the topic names no measure (a debate on competition, say)."""
    refs = numbers(c)
    keys = list(dict.fromkeys(k for _, _, ks in rn._mentions(topic, refs) for k in ks[:1]))  # noqa: SLF001
    keys = [k for k in keys if refs.metrics[k].kind != rn.MULTIPLE]
    if not keys:
        return ""
    if c.f.non_gaap:  # the Street's basis, which is the one the brokers argue on
        keys = [rn.NON_GAAP_OF.get(k, k) if refs.modelled(rn.NON_GAAP_OF.get(k, "")) else k for k in keys]
    for k in keys:
        m = refs.metrics[k]
        base = {y: v for y, v in refs.series.get(k, {}).get("base", {}).items() if y in refs.fc_years}
        if not base:
            continue
        y = min(base)
        hist = refs.series[k].get("", {})
        keep = m.label[:2].isupper() or m.label.startswith("Non")  # "FCF margin", "Non-GAAP EPS"
        name = m.label if keep else m.label[0].lower() + m.label[1:]
        text = f"our base case puts {name} at {_fmt(base[y], m.kind)} in FY{y % 100:02d}E"
        if y - 1 in hist and y - 1 not in refs.fc_years:
            text += f", against {_fmt(hist[y - 1], m.kind)} in FY{(y - 1) % 100:02d}"
        return f"Where we stand: {text}; which side that supports is for your judgment"
    label = refs.metrics[keys[0]].label
    return f"Where we stand: our model does not forecast {label}, so it takes no side in this debate"
