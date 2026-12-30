"""Stock splits, reverse splits and stock dividends: found in the filings, and applied to figures filed
before them.

A company's XBRL facts are on the share basis of the filing that reported them. After a 4-for-1 split the
next 10-Q restates the comparatives it shows, but the fiscal years of the last 10-K stay on the old basis
until the next 10-K. Reading the latest filed value per period therefore gives a mix: some periods at four
times the shares of others, and EPS four times too high against today's price.

What counts as evidence, in this order:

1. **A restated comparative.** The same period of a share-count concept (weighted diluted, weighted basic,
   shares outstanding, shares issued) filed twice with values that differ by a factor. This is the
   filings confirming the change, and it dates it: the first filing that carries the new value is on the
   new basis, and so is every filing after it.
2. **The split-ratio fact** (``us-gaap:StockholdersEquityNoteStockSplitConversionRatio1``), which gives the
   exact ratio. Filers tag a reverse split either way round (10 or 0.1), so the direction is taken from
   the restated share counts, never from the fact alone.
3. **Restated EPS** for the same period, as a second witness of the same factor.

A change is applied when a restated share count is confirmed by a second restated share count, by the
ratio fact or by restated EPS. Anything less is reported as unclear and nothing is changed: a ratio fact
with no restated comparative yet (a split announced in the last filing), or a single restated count.
The price source's split list may be passed in as a cross-check. It can date a split the filings have
tagged but not yet restated for; it is never evidence on its own.

Not handled, and said so by :func:`limits`: share classes with different economic rights (the filings'
total is used as it is), ADRs (the ratio of depositary shares to ordinary shares is not read: US filers
only), and tracking stocks.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from typing import Any

RATIO_CONCEPT = "StockholdersEquityNoteStockSplitConversionRatio1"
SHARE_CONCEPTS = (
    "WeightedAverageNumberOfDilutedSharesOutstanding",
    "WeightedAverageNumberOfSharesOutstandingBasic",
    "CommonStockSharesOutstanding",
    "CommonStockSharesIssued",
)
EPS_CONCEPTS = ("EarningsPerShareDiluted", "EarningsPerShareBasic")
FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "40-F")
SHARE_UNIT, PER_SHARE_UNIT = "shares", "USD/shares"
MIN_CHANGE = 0.02  # a restated count within 2% is a correction, not a change of share basis
# a count refiled at about 1,000 or 1,000,000 times (or a thousandth) is a filing made in the wrong scale and
# corrected, not a split, unless the split-ratio fact says so
SCALE_SLIP = (1_000.0, 1_000_000.0)
FILED_RE = re.compile(r"filed (\d{4}-\d{2}-\d{2})")
KIND = "share_basis"  # FactRef.adjustment["kind"] of a figure restated here


@dataclass(frozen=True)
class Split:
    """One change of share basis. ``factor`` = new shares for each old share: 4.0 for a 4-for-1 split,
    0.1 for a 1-for-10 reverse split, 1.05 for a 5% stock dividend."""

    factor: float
    switch: str  # ISO date: a filing filed on or after it is on the new basis
    last_old: str = ""  # the latest filing date known to be on the old basis
    evidence: list[str] = field(default_factory=list)
    ratio_fact: bool = False
    effective: str = ""  # the date the price source gives, when it was passed in and agrees

    @property
    def label(self) -> str:
        return describe(self.factor)

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "label": self.label}

    @staticmethod
    def from_dict(d: dict[str, Any]) -> Split | None:
        try:
            factor, switch = float(d["factor"]), str(d["switch"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (factor > 0 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", switch)):
            return None
        return Split(
            factor=factor,
            switch=switch,
            last_old=str(d.get("last_old") or ""),
            evidence=[str(e) for e in d.get("evidence") or []],
            ratio_fact=bool(d.get("ratio_fact")),
            effective=str(d.get("effective") or ""),
        )


@dataclass
class SplitReport:
    splits: list[Split] = field(default_factory=list)  # confirmed, oldest first
    unclear: list[str] = field(default_factory=list)  # sentences: seen, not confirmed, nothing changed
    open: list[str] = field(default_factory=list)  # the date each unclear change was first seen

    def as_dict(self) -> dict[str, Any]:
        return {"splits": [s.as_dict() for s in self.splits], "unclear": list(self.unclear)}


def describe(factor: float) -> str:
    """ "4-for-1 stock split", "1-for-10 reverse stock split", "5% stock dividend"."""
    fr = Fraction(factor).limit_denominator(100)
    if abs(float(fr) - factor) > 0.003 * factor:
        return f"change of share basis (shares x {factor:.4g})"
    if fr.denominator == 1:
        return f"{fr.numerator}-for-1 stock split"
    if fr.numerator == 1:
        return f"1-for-{fr.denominator} reverse stock split"
    if 1 < factor < 1.25:
        return f"{(factor - 1) * 100:.3g}% stock dividend"
    kind = "stock split" if factor > 1 else "reverse stock split"
    return f"{fr.numerator}-for-{fr.denominator} {kind}"


def limits() -> str:
    """What the share restatement does not cover, in one sentence for the page and the report."""
    return (
        "Not handled: share classes with different economic rights (the filings' total share count is "
        "used as filed), ADR ratios (depositary shares per ordinary share are not read), and tracking "
        "stocks."
    )


# ---------------------------------------------------------------------------------------------- detection
@dataclass(frozen=True)
class _Obs:
    concept: str
    period: tuple[str, str]
    factor: float  # new shares per old share implied by the two filings
    old_filed: str
    new_filed: str
    old: float
    new: float


def _rows(cf: dict[str, Any], concept: str, unit: str) -> list[dict[str, Any]]:
    node = ((cf.get("facts") or {}).get("us-gaap") or {}).get(concept) or {}
    return [
        r
        for r in (node.get("units") or {}).get(unit) or []
        if r.get("form") in FORMS and isinstance(r.get("val"), (int, float)) and r.get("filed")
    ]


def _observations(cf: dict[str, Any], concepts: tuple[str, ...], unit: str, invert: bool) -> list[_Obs]:
    """Every period a later filing reported with a different value: one observation per change."""
    out: list[_Obs] = []
    for concept in concepts:
        by_period: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in _rows(cf, concept, unit):
            by_period.setdefault((str(r.get("start") or ""), str(r.get("end") or "")), []).append(r)
        for period, versions in by_period.items():
            versions.sort(key=lambda r: str(r["filed"]))
            for a, b in zip(versions, versions[1:], strict=False):
                old, new = float(a["val"]), float(b["val"])
                if old == new or old == 0 or new == 0 or (old > 0) != (new > 0):
                    continue
                factor = old / new if invert else new / old
                if abs(math.log(factor)) < math.log(1 + MIN_CHANGE):
                    continue
                if str(a["filed"]) == str(b["filed"]):
                    continue  # two values in one filing: a dimension, not a restatement
                out.append(_Obs(concept, period, factor, str(a["filed"]), str(b["filed"]), old, new))
    return out


def _ratio_facts(cf: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(_rows(cf, RATIO_CONCEPT, "pure"), key=lambda r: str(r["filed"]))


def _near(a: float, b: float, tol: float) -> bool:
    return abs(math.log(a / b)) <= tol


def _snap(observed: float, ratios: list[float]) -> tuple[float, bool]:
    """The exact factor behind an observed one: the tagged ratio (either way round) when it agrees, else
    a simple fraction within 0.3%, else the observed value."""
    for r in ratios:
        for cand in (r, 1 / r):
            if cand > 0 and _near(observed, cand, 0.015):
                return cand, True
    fr = Fraction(observed).limit_denominator(50)
    if fr > 0 and _near(observed, float(fr), 0.003):
        return float(fr), False
    return observed, False


def detect(cf: dict[str, Any] | None, price_splits: list[tuple[str, float]] | None = None) -> SplitReport:
    """Confirmed changes of share basis in a company's XBRL facts, and what was seen but not confirmed.

    ``price_splits``: optional (ISO date, new shares per old share) from the price source, as a cross-check.
    """
    report = SplitReport()
    if not cf:
        return report
    share_obs = _observations(cf, SHARE_CONCEPTS, SHARE_UNIT, invert=False)
    eps_obs = _observations(cf, EPS_CONCEPTS, PER_SHARE_UNIT, invert=True)
    ratio_rows = _ratio_facts(cf)
    ratios = sorted({float(r["val"]) for r in ratio_rows if float(r["val"]) > 0 and float(r["val"]) != 1})
    matched_ratio: set[float] = set()

    # group the restated share counts by the factor they imply, the best-supported factor first
    groups: dict[float, list[_Obs]] = {}
    for o in share_obs:
        key = next((k for k in groups if _near(k, o.factor, 0.01)), None)
        groups.setdefault(o.factor if key is None else key, []).append(o)
    pending = sorted(groups.values(), key=lambda g: -len({(o.concept, o.period) for o in g}))
    singles: list[_Obs] = []
    for group in pending:
        rest = list(group)
        while rest:
            switch = min(o.new_filed for o in rest)
            event = [o for o in rest if o.old_filed < switch]
            rest = [o for o in rest if o.old_filed >= switch]
            if not event:  # cannot happen (new_filed > old_filed), kept so the loop always ends
                break
            observed = sorted(o.factor for o in event)[len(event) // 2]
            if _is_product(observed, event, report.splits):
                continue  # one refiling across two splits already found
            factor, tagged = _snap(observed, ratios)
            if not tagged and any(
                _near(observed, k, 0.05) or _near(1 / observed, k, 0.05) for k in SCALE_SLIP
            ):
                continue
            witnesses = {(o.concept, o.period) for o in event}
            eps = [
                e
                for e in eps_obs
                if e.old_filed < switch <= e.new_filed
                and abs(e.old / factor - e.new) <= 0.0051 + 0.01 * abs(e.new)
            ]
            if len(witnesses) < 2 and not tagged and not eps:
                singles.extend(event)
                continue
            if tagged:
                matched_ratio |= {r for r in ratios if _near(r, factor, 0.015) or _near(1 / r, factor, 0.015)}
            first = min(event, key=lambda o: (o.new_filed, o.concept))
            evidence = [
                f"{len(witnesses)} share count(s) refiled at {factor:.4g}x: e.g. {first.concept} for the "
                f"period ending {first.period[1]} was {first.old:,.0f} in the filing of {first.old_filed} "
                f"and {first.new:,.0f} in the filing of {first.new_filed}"
            ]
            if tagged:
                evidence.append(f"the split-ratio fact (us-gaap:{RATIO_CONCEPT}) gives the same ratio")
            if eps:
                e = eps[0]
                evidence.append(
                    f"EPS for the period ending {e.period[1]} was refiled from {e.old:g} to {e.new:g}"
                )
            report.splits.append(
                Split(
                    factor=factor,
                    switch=switch,
                    last_old=max(o.old_filed for o in event),
                    evidence=evidence,
                    ratio_fact=tagged,
                )
            )
    report.splits.sort(key=lambda s: s.switch)

    for o in singles:
        if any(
            s.last_old <= o.old_filed < s.switch or _near(s.factor, o.factor, 0.01) for s in report.splits
        ):
            continue
        report.open.append(o.new_filed)
        report.unclear.append(
            f"{o.concept} for the period ending {o.period[1]} was {o.old:,.0f} in the filing of "
            f"{o.old_filed} and {o.new:,.0f} in the filing of {o.new_filed} ({o.factor:.4g}x), with no "
            "second restated share count, no split-ratio fact and no restated EPS to confirm a change of "
            "share basis. Share and per-share figures are left as filed."
        )

    report.splits = [_later_old_filing(cf, s) for s in report.splits]
    report.splits = _with_prices(report.splits, price_splits)
    report.unclear += _tagged_only(cf, ratio_rows, matched_ratio, report, price_splits)
    report.splits.sort(key=lambda s: s.switch)
    for date, factor in price_splits or []:
        if not any(_near(s.factor, factor, 0.015) and _window(s, date) for s in report.splits):
            first_filed = min(
                (str(r["filed"]) for c in SHARE_CONCEPTS for r in _rows(cf, c, SHARE_UNIT)), default=""
            )
            if first_filed and date > first_filed and not any(date in u for u in report.unclear):
                report.open.append(date)
                report.unclear.append(
                    f"The price source lists a {describe(factor)} on {date}, but no filing confirms it "
                    "(no restated share count and no split-ratio fact). A price source alone is not "
                    "evidence: share and per-share figures are left as filed."
                )
    return report


def _later_old_filing(cf: dict[str, Any], s: Split) -> Split:
    """A filing between the last restated comparative's first filing and the switch can still be on the old
    basis (a 10-Q filed just before the split took effect restates nothing). It is, when the share count
    it reports for its own latest period, times the factor, is what the first filing on the new basis
    reports for its latest period (within 15%: buybacks and issuance in between). That narrows the window
    in which a dated document (a broker note) could be on either basis."""
    current: dict[str, tuple[str, float]] = {}  # filing date -> (latest period end, weighted shares)
    for r in _rows(cf, SHARE_CONCEPTS[0], SHARE_UNIT):
        filed, end = str(r["filed"]), str(r.get("end") or "")
        if filed not in current or end > current[filed][0]:
            current[filed] = (end, float(r["val"]))
    ref = current.get(s.switch)
    if not ref or ref[1] <= 0:
        return s
    between = sorted((f for f in current if s.last_old < f < s.switch), reverse=True)
    for filed in between:
        val = current[filed][1]
        if val > 0 and _near(val * s.factor, ref[1], 0.15):
            return Split(s.factor, s.switch, filed, s.evidence, s.ratio_fact, s.effective)
    return s


def _is_product(observed: float, event: list[_Obs], found: list[Split]) -> bool:
    """One period refiled after two (or more) splits shows their product: not a split of its own."""
    for o in event:
        inside = [s for s in found if o.old_filed < s.switch <= o.new_filed]
        if len(inside) < 2 or not _near(math.prod(s.factor for s in inside), observed, 0.015):
            return False
    return bool(event)


def _window(s: Split, date: str) -> bool:
    """A split effective on ``date`` is the one the filings confirm when the date lies between the last
    filing on the old basis and the first on the new one (with a few days of slack either side: a filing
    made just before the effective date may already be restated)."""
    return (not s.last_old or date >= _shift(s.last_old, -10)) and date <= _shift(s.switch, 10)


def dated(splits: list[Split], date: str) -> bool:
    """Whether a split the price source dates ``date`` is one the filings confirm."""
    return any(_window(s, date) for s in splits)


def _shift(iso: str, days: int) -> str:
    from datetime import date, timedelta

    return (date.fromisoformat(iso) + timedelta(days=days)).isoformat()


def _with_prices(splits: list[Split], price_splits: list[tuple[str, float]] | None) -> list[Split]:
    out = []
    for s in splits:
        hit = next(
            (d for d, f in price_splits or [] if _near(f, s.factor, 0.015) and _window(s, d)),
            "",
        )
        if hit:
            s = Split(
                s.factor,
                s.switch,
                s.last_old,
                [*s.evidence, f"the price source dates it {hit}"],
                s.ratio_fact,
                hit,
            )
        out.append(s)
    return out


def _tagged_only(
    cf: dict[str, Any],
    ratio_rows: list[dict[str, Any]],
    matched: set[float],
    report: SplitReport,
    price_splits: list[tuple[str, float]] | None,
) -> list[str]:
    """A split-ratio fact that no restated share count confirms. When the company filed share counts
    before the fact, those may be on the old basis: with the price source agreeing on ratio and date the
    split is applied from that date (two sources, the filing first); otherwise it is reported and
    nothing changes. A fact older than every filed share count (a split before the IPO) needs nothing."""
    out: list[str] = []
    seen: set[float] = set()
    share_filed = sorted({str(r["filed"]) for c in SHARE_CONCEPTS for r in _rows(cf, c, SHARE_UNIT)})
    for row in ratio_rows:
        ratio = float(row["val"])
        if ratio <= 0 or ratio == 1 or ratio in matched or ratio in seen:
            continue
        seen.add(ratio)
        first = min(str(r["filed"]) for r in ratio_rows if float(r["val"]) == ratio)
        if not any(f < first for f in share_filed):
            continue
        price = next(
            (
                (d, f)
                for d, f in price_splits or []
                if (_near(f, ratio, 0.015) or _near(f, 1 / ratio, 0.015)) and d >= _shift(first, -120)
            ),
            None,
        )
        if price and not any(f >= price[0] for f in share_filed):
            # tagged in a filing, effective since the latest filing: every filed figure is on the old basis
            report.splits.append(
                Split(
                    factor=price[1],
                    switch=price[0],
                    last_old=share_filed[-1],
                    evidence=[
                        f"the split-ratio fact (us-gaap:{RATIO_CONCEPT} = {ratio:g}) in the filing of "
                        f"{first}",
                        f"the price source dates a {describe(price[1])} {price[0]}, after the latest filing "
                        f"({share_filed[-1]})",
                    ],
                    ratio_fact=True,
                    effective=price[0],
                )
            )
            continue
        report.open.append(first)
        out.append(
            f"The filing of {first} tags a stock split ratio of {ratio:g} (us-gaap:{RATIO_CONCEPT}), but no "
            "later filing restates an earlier share count yet, so which figures are on the old basis "
            "cannot be told from the filings. Share and per-share figures are left as filed: check EPS and "
            "the share count against today's share price."
        )
    return out


# -------------------------------------------------------------------------------------------- application
def factor_at(splits: list[Split], filed: str) -> float:
    """New shares per share as counted in a filing of ``filed``: the product of every later split."""
    return math.prod(s.factor for s in splits if s.switch > filed) if filed else 1.0


def filed_date(source: Any) -> str:
    m = FILED_RE.search(str(source or ""))
    return m.group(1) if m else ""


def restate_value(value: float, unit: str, factor: float) -> float:
    return value * factor if unit == SHARE_UNIT else value / factor


def restate_rows(
    rows: list[dict[str, Any]], splits: list[Split]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Stage 3 fact rows on today's share basis: a share count filed before a split is multiplied by its
    factor, a per-share figure divided. The filed value stays on the row as ``reported_value`` with the
    reason. Always worked out from the filed value, so running it again changes nothing, and running it
    with a split taken away puts the filed value back.

    Left alone and counted: a row the analyst adjusted, and a share or per-share row with no filing date in
    its source (an import or a typed figure, whose basis the filings cannot tell).
    Returns (rows, {"restated": n, "undated": [..labels..], "analyst": n})."""
    out: list[dict[str, Any]] = []
    info: dict[str, Any] = {"restated": 0, "undated": [], "analyst": 0}
    for row in rows:
        unit, adj = row.get("unit"), row.get("adjustment") or {}
        if adj.get("kind") == KIND:  # back to the filed value first
            row = {k: v for k, v in row.items() if k not in ("adjustment", "reported_value")}
            row["value"] = adj.get("filed_value", row.get("value"))
            adj = {}
        value = row.get("value")
        if not splits or unit not in (SHARE_UNIT, PER_SHARE_UNIT) or not isinstance(value, (int, float)):
            out.append(row)
            continue
        if adj or row.get("reported_value") is not None:
            info["analyst"] += 1
            out.append(row)
            continue
        filed = filed_date(row.get("source"))
        if not filed:
            info["undated"].append(f"{row.get('line_label') or row.get('line_item')} {row.get('period')}")
            out.append(row)
            continue
        todo = [s for s in splits if s.switch > filed]
        if not todo:
            out.append(row)
            continue
        factor = math.prod(s.factor for s in todo)
        out.append(
            {
                **row,
                "value": round(restate_value(float(value), str(unit), factor), 4),
                "reported_value": value,
                "adjustment": {
                    "kind": KIND,
                    "source": "filings",
                    "factor": factor,
                    "filed_value": value,
                    "reason": (
                        f"Restated for the {' and the '.join(s.label for s in todo)}: filed {filed}, before "
                        f"the first filing on the new share basis ({todo[-1].switch}). "
                        + ("Shares x " if unit == SHARE_UNIT else "Per-share figure / ")
                        + f"{factor:.6g}."
                    ),
                },
            }
        )
        info["restated"] += 1
    return out, info


def splits_of(share_basis: Any) -> list[Split]:
    """The confirmed splits stored on a Stage 3 payload (``share_basis``)."""
    raw = (share_basis or {}).get("splits") if isinstance(share_basis, dict) else None
    return [s for d in raw or [] if isinstance(d, dict) and (s := Split.from_dict(d)) is not None]


def note(share_basis: Any) -> str:
    """One sentence for a page, the Excel model or the report: what was applied, or "" when nothing was."""
    splits = splits_of(share_basis)
    if not splits:
        return ""
    parts = [f"{s.label} (filings on the new basis from {s.switch})" for s in splits]
    return (
        "Share counts and per-share figures are on today's share basis: figures filed earlier were "
        "restated for the " + "; the ".join(parts) + "."
    )


def dated_before(splits: list[Split], date: str) -> tuple[float, bool]:
    """For a per-share figure from a document dated ``date`` (a broker note, a price): the factor to today's
    basis, and whether that is certain. The filings bound each split between the last filing on the old
    basis and the first on the new one; a document dated inside that window is uncertain unless the price
    source dated the split."""
    factor, sure = 1.0, True
    for s in splits:
        if s.effective:
            if date < s.effective:
                factor *= s.factor
        elif s.last_old and date <= s.last_old:
            factor *= s.factor
        elif date < s.switch:
            sure = False
    return factor, sure


# ------------------------------------------------------------------------------- carried to Stages 4 and 5
BASIS_STEP = 1.34  # share counts further apart than this are not buybacks or issuance in a normal year
PRICE_METHOD_RE = re.compile(r"Share price \$[\d,.]+ \((\d{4}-\d{2}-\d{2})")
DILUTION_DEFAULT = "3-yr net share change"
STEP_3 = (
    "Stage 3: press Run agent (it starts a new draft), accept the suggestion for “share basis”, and approve "
    "the stage."
)
STEP_4 = (
    "Stage 4: press Run agent (it starts a new draft on the new history), accept the base year and the "
    "historical ratios, and approve the stage. Re-approving it unchanged would keep the old share count."
)
STEP_5 = (
    "Stage 5: press Run agent (it starts a new draft on the new forecast), accept the share price and the "
    "equity bridge if they are suggested, and press Calculate valuation."
)


def _number(v: Any) -> float | None:
    v = v.get("value") if isinstance(v, dict) else v
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def _shares(facts: list[dict[str, Any]], end: str = "") -> list[tuple[str, str, float]]:
    """(period end, period, shares in single units) of the approved diluted share counts, oldest first."""
    out = []
    for f in facts or []:
        if f.get("line_item") != "diluted_shares" or f.get("status", "approved") != "approved":
            continue
        period, value = str(f.get("period") or ""), _number(f.get("value"))
        last = re.findall(r"\d{4}-\d{2}-\d{2}", period)
        if value and last and (not end or (last[-1] == end and period.startswith("FY"))):
            out.append((last[-1], period, value * float(f.get("scale") or 1)))
    return sorted(out)


def apart(a: float | None, b: float | None) -> bool:
    return bool(a and b and not 1 / BASIS_STEP <= a / b <= BASIS_STEP)


def base_mismatch(history: dict[str, Any], base: dict[str, Any]) -> str:
    """Why the Stage 4 base year is not on the share basis of the approved Stage 3 history, or "".

    Only when a split is recorded on one side: a base-year share count the analyst changed for another
    reason is theirs."""
    splits = splits_of(history.get("share_basis"))
    if not splits and not base.get("share_basis_note"):
        return ""
    model = _number(base.get("diluted_shares"))
    rows = _shares(history.get("facts") or [], str(base.get("fy_end") or ""))
    if not model or not rows:
        return ""
    now = rows[-1][2] / 1e6
    # each split still missing from (or left over in) the base year moves the count by its factor
    off = [math.prod(s.factor for s in splits[i:]) for i in range(len(splits))]
    if splits and not any(_near(now / model, k, 0.03) for k in off if not _near(k, 1, 0.01)):
        return ""
    if not splits and not apart(now, model):
        return ""
    return (
        f"share basis: the base year {base.get('label') or ''} holds {model:,.1f}M diluted shares, and the "
        f"approved Stage 3 history holds {now:,.1f}M for the same year"
        + (f" after the {splits[-1].label}" if splits else "")
        + ". EPS and the multiples would be off by that factor."
    )


def restate_drivers(payload: dict[str, Any]) -> dict[str, Any]:
    """Stage 4 drivers on the base year's share basis, when the base year carries a split.

    * A buyback price worked out from a share price dated before the split is divided by its factor. The
      date is in the driver's own method text; a price without one (typed by the analyst) is left alone.
    * The untouched default for new shares ("3-yr net share change") is worked out again: read off a
      history on two bases it took the split for issuance.
    Running it again changes nothing."""
    schedules = payload.get("schedules") or {}
    base = schedules.get("base") or {}
    splits = splits_of(base.get("share_basis"))
    if not splits:
        return payload
    rows, changed = [], False
    for a in payload.get("assumptions") or []:
        method = str(a.get("method") or "")
        hit = PRICE_METHOD_RE.match(method) if a.get("driver") == "buyback_price" else None
        if hit and "restated" not in method:
            factor, sure = dated_before(splits, hit.group(1))
            if sure and factor != 1:
                a = {
                    **a,
                    "values": {
                        k: round(v / factor, 4) if isinstance(v, (int, float)) else v
                        for k, v in (a.get("values") or {}).items()
                    },
                    "method": f"{method}; restated: dated before the "
                    + " and the ".join(s.label for s in splits)
                    + f", so divided by {factor:g}",
                }
                changed = True
        elif a.get("driver") == "dilution_pct" and method.startswith(DILUTION_DEFAULT):
            from erw.engine.forecast import default_value  # late import: ingest -> engine

            value, how = default_value("dilution_pct", base, schedules.get("base_rates") or {})
            if how == method and any(v != value for v in (a.get("values") or {}).values()):
                a = {**a, "values": dict.fromkeys(a.get("values") or {}, value)}
                changed = True
        rows.append(a)
    return {**payload, "assumptions": rows} if changed else payload


def price_mismatch(splits: list[Split], share_price: Any) -> str:
    """Why the share price is not on today's share basis (it is dated before a split), or ""."""
    if not isinstance(share_price, dict) or not _number(share_price):
        return ""
    day = str(share_price.get("date") or "")[:10]
    if not splits or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return ""
    factor, sure = dated_before(splits, day)
    if not sure or factor == 1:
        return ""
    return (
        f"The share price is dated {day}, before the {splits[-1].label}, and the share count is on today's "
        f"basis: market cap and upside are off by a factor of {max(factor, 1 / factor):g}. Enter a price "
        "from after the split."
    )


def carry_over(
    history: dict[str, Any], forecast: dict[str, Any] | None = None, valuation: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Where a run's share figures are on two bases, and what the analyst has to do about it, in order:
    ``{"problem": sentence, "steps": [...], "certain": bool}``, or None when they agree.

    It reads only what the run holds, so it also covers runs made before splits were recorded. Without a
    recorded split the cause is not known (``certain`` False): the steps let the agent check the filings,
    and nothing is restated from the share counts alone."""
    base = ((forecast or {}).get("schedules") or {}).get("base") or {}
    inputs = (valuation or {}).get("inputs") or {}
    splits = splits_of(history.get("share_basis"))
    if not splits and not (history.get("share_basis") or {}).get("checked"):
        rows = _shares(history.get("facts") or [])
        years = [r for r in rows if r[1].startswith("FY")]
        later = [r for r in rows if years and not r[1].startswith("FY") and r[0] > years[-1][0]]
        pairs = [(years[-1], later[-1])] if years and later else []
        pairs += list(zip(years, years[1:], strict=False))
        for a, b in pairs:
            if apart(a[2], b[2]):
                return {
                    "problem": (
                        f"Diluted shares go from {a[2] / 1e6:,.1f}M ({a[1]}) to {b[2] / 1e6:,.1f}M ({b[1]}) "
                        "in the approved history, and no stock split is recorded. If the company split its "
                        "shares, EPS, multiples and the price target mix two share bases."
                    ),
                    "steps": [
                        STEP_3 + " When the filings confirm no split, the suggestion says so (the change is "
                        "new shares: an offering, a merger), and accepting it clears this notice.",
                        STEP_4,
                        STEP_5,
                    ],
                    "certain": False,
                }
    if base:
        why = base_mismatch(history, base)
        if why:
            return {
                "problem": why[0].upper() + why[1:],
                "steps": [STEP_4, STEP_5],
                "certain": True,
            }
    model = _number(base.get("diluted_shares"))
    bridge = _number((inputs.get("bridge") or {}).get("diluted_shares"))
    if splits and apart(model, bridge):
        return {
            "problem": (
                f"The equity bridge holds {bridge:,.1f}M diluted shares and the forecast {model:,.1f}M, and "
                f"the history records a {splits[-1].label}: the bridge is on the old share basis."
            ),
            "steps": [STEP_5],
            "certain": True,
        }
    stale = price_mismatch(splits, inputs.get("share_price"))
    if stale:
        return {"problem": stale, "steps": [STEP_5], "certain": True}
    return None
