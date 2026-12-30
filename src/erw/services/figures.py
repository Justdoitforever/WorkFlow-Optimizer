"""Figures in the report that follow the approved stages.

A report used to hold its figures as typed text: once a target or an estimate was re-approved, every copy of
the old one stayed in the title, the sentences and the tables until somebody found it. Here each figure the
drafting engine writes is linked to what it is: a measure, year and case of the approved stages, or a line of
the valuation. The text stays plain text (the editor, the checks and the exports read it as before); the
links are kept beside it in ``ViewOutput.figures``.

* :func:`settle` runs whenever the report is saved. It carries every link through an edit by comparing the
  old and the new wording, so the words around a figure can change and the link holds. A figure the analyst
  types is theirs: it is marked as such and never changed. Text the engine writes is linked.
* :func:`refresh` runs when a new version starts on newer approved stages: every linked figure is written
  again in its own style, and each change is recorded (was, now, where) for the analyst to see.
* :func:`out_of_date` lists linked figures that do not show the approved value, for the report's checks.

Nothing is guessed. A figure is linked only when the text names its measure and the number is the approved
value to the last digit written. One that could be two different values, that the approved stages no longer
hold, or whose sign turned (the words around it would then be wrong) is left as it is and named.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from difflib import SequenceMatcher
from typing import Any

from erw.domain.models import StageId
from erw.services import report_numbers as rn
from erw.services import scorecard as sc

FIELDS = {"price_target": "Price target field", "fair_value_range": "Value range field"}
TEXTS = {
    "report_title": "Report title",
    "market_view": "Market view",
    "variant_view": "Variant view",
    "premortem": "Pre-mortem",
}
LISTS = {"risks": "Risks", "thesis_breaks": "Thesis breaks", "kpis_to_monitor": "KPIs to monitor"}
TARGET = "price target"
VS_PRICE = "vs_price"  # how: a value per share against today's share price
UPSIDE = "price target ÷ share price − 1"  # as report_numbers.references names it

_NUM = re.compile(rn._NUM)  # noqa: SLF001 - one definition of a written number
_WORDS = re.compile(r"\$?\d(?:[\d,.]*\d)?|[^\W\d_]+|\s+|.", re.S)
# the engine's name for a cash-flow definition, not a figure about other companies; same length when masked
_OWN_BASIS = re.compile(r"\bthe peers['’] basis\b", re.I)
_CONDITION = re.compile(
    r"\b(?:if|unless|should|would|could|were|every|each|per (?:1|one)|sensitiv\w+|threshold|trigger\w*"
    r"|hurdle|below|above|(?:change|move|shift|increase|decrease|rise|fall|swing)s? (?:in|of))\b",
    re.I,
)
_BOUND = re.compile(r"(?:below|above|over|under|than|least|most|exceed\w*|up to)\s*$", re.I)

Link = dict[str, Any]


# ------------------------------------------------------------------------------------ places
def _norm(text: Any) -> str:
    return " ".join(str(text).lower().split()).rstrip("?")


def _slots(view: dict[str, Any]) -> list[tuple[str, str, str, Callable[[str], None]]]:
    """(key, where, text, write) for every text of the report that can hold a figure. ``view`` must be a
    copy when ``write`` is used."""
    out: list[tuple[str, str, str, Callable[[str], None]]] = []

    def put(node: dict[str, Any], name: str) -> Callable[[str], None]:
        return lambda t: node.__setitem__(name, t)

    def lines(name: str) -> Callable[[str], None]:
        return lambda t: view.__setitem__(name, t.split("\n"))

    for s in view.get("sections") or []:
        if isinstance(s, dict) and s.get("id"):
            out.append(
                (f"section:{s['id']}", str(s.get("title") or ""), str(s.get("body") or ""), put(s, "body"))
            )
    for k, where in TEXTS.items():
        out.append((k, where, str(view.get(k) or ""), put(view, k)))
    for k, where in LISTS.items():
        items = view.get(k) or []
        if items and all(isinstance(x, str) and "\n" not in x for x in items):
            out.append((k, where, "\n".join(items), lines(k)))
    for a in view.get("key_question_answers") or []:
        if isinstance(a, dict) and a.get("question"):
            where = f"Answer: {str(a['question'])[:60]}"
            out.append(
                (f"answer:{_norm(a['question'])}", where, str(a.get("answer") or ""), put(a, "answer"))
            )
    for e in view.get("exhibits") or []:
        if isinstance(e, dict) and e.get("id"):
            for name in ("title", "caption"):
                out.append((f"exhibit:{e['id']}:{name}", "Exhibit", str(e.get(name) or ""), put(e, name)))
    return [x for x in out if x[2]]


def _copy(view: dict[str, Any]) -> dict[str, Any]:
    out = dict(view)
    for k in ("sections", "key_question_answers", "exhibits", "claims"):
        if isinstance(out.get(k), list):
            out[k] = [dict(x) if isinstance(x, dict) else x for x in out[k]]
    return out


def _digest(value: Any) -> str:
    return hashlib.sha1(str(value).encode()).hexdigest()[:12]


def _places(view: dict[str, Any]) -> dict[str, Any]:
    got = (view.get("figures") or {}).get("places")
    return got if isinstance(got, dict) else {}


# ------------------------------------------------------------------------------------ approved values
def approved(inherited: dict[str, Any], view: dict[str, Any] | None = None) -> rn.Refs:
    """The approved stages' figures. The headline target is Stage 5's, or the analyst's own when they set
    the report's target field themselves: the text then follows theirs."""
    own = (_places(view or {}).get("price_target") or {}).get("own")
    target = (view or {}).get("price_target")
    refs = rn.references(inherited, {"price_target": target} if own else {})
    val = inherited.get(StageId.VALUATION.key) or {}
    if not own:
        target = sc.price_target(val)
        if target is None:  # a valuation without a multiple: the report's target is its weighted value
            target = sc.weighted_value(val, inherited.get(StageId.FORECAST.key) or {})
    rest = [r for r in refs.flat.get("price_target", []) if r.case]
    refs.flat["price_target"] = [
        *([rn.Ref(float(target), "", TARGET)] if isinstance(target, (int, float)) else []),
        *rest,
    ]
    # the target and its probability-weighted value are listed under one source: name them apart
    pt = val.get("price_target") or {}
    each = [(TARGET, target), ("probability-weighted price target", pt.get("probability_weighted"))]
    amounts = {pt.get("target"), pt.get("probability_weighted")}
    refs.flat["value_per_share"] = [
        *(r for r in refs.flat.get("value_per_share", []) if r.case or r.value not in amounts),
        *(rn.Ref(float(v), "", name) for name, v in each if isinstance(v, (int, float))),
    ]
    return refs


def _field_value(key: str, inherited: dict[str, Any]) -> Any:
    val = inherited.get(StageId.VALUATION.key) or {}
    fc = inherited.get(StageId.FORECAST.key) or {}
    if key == "fair_value_range":
        return sc.value_range(val, fc)
    v = sc.price_target(val)
    v = v if v is not None else sc.weighted_value(val, fc)
    return round(v, 2) if v is not None else None


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) < 0.005
    return a is None and b is None


def _series(link: Link, refs: rn.Refs) -> list[float]:
    """The approved value(s) of a measure for a year: one, or none."""
    how, year = link["h"], link["y"]
    if how == "cagr":
        got = refs.cagr(link["m"], year, link["y2"], link["c"])
    else:
        got = refs.values(link["m"], year, link["c"], how)
    exact = [r for r in got if r.case == link["c"]] or [r for r in got if not r.case]
    return [r.value for r in exact]


def _flat(link: Link, refs: rn.Refs) -> list[float]:
    have = refs.flat.get(link["m"], [])
    got = [r.value for src in link["src"] for r in have if r.source == src and r.case in link["cs"]]
    if link["h"] == VS_PRICE:
        price = next((r.value for r in refs.flat.get("share_price", [])), None)
        return [v / price - 1 for v in got] if price else []
    return got


def _values(link: Link, refs: rn.Refs) -> list[float]:
    return _flat(link, refs) if link.get("src") else _series(link, refs)


def _address(f: rn.Finding, refs: rn.Refs) -> Link | None:
    """What a number is, when the text says so and exactly the approved value stands there."""
    value = f.value
    if f.status != rn.MATCH or not f.metric or not value or f.prior:
        return None
    digits = len(_NUM.search(f.text)[0].replace(",", "").replace(".", "").lstrip("0"))  # type: ignore[index]
    if _CONDITION.search(f.sentence) and digits < 4 and f.metric not in ("price_target", "upside"):
        return None  # "if growth fell to 8%": a round number in a condition says nothing about the model
    tol = f.tol * 1.02 + 1e-9

    def hit(v: float) -> bool:
        return abs(abs(v) - abs(value)) <= tol

    out: Link = {"m": f.metric, "h": f.how or "value", "l": f.label or f.metric}
    if refs.has_series(f.metric):
        case = f.case
        span = re.search(r"FY(\d{4}) to FY(\d{4})", f.source) if f.how == "cagr" else None
        year = int(span[1]) if span else f.year
        if span:
            out["y2"] = int(span[2])
        elif f.how == "cagr" or rn._NOT_ANNUAL.search(f.sentence) or rn._QUARTER.search(f.sentence):  # noqa: SLF001
            return None  # "NTM revenue growth of 14%" is no fiscal year's figure, whatever it equals
        if year is not None:
            link = {**out, "y": year, "c": case or "base"}
            got = _series(link, refs)
            # (another case's value, without the text saying so, is not linked)
            return {**link, "v": got[0]} if len(got) == 1 and hit(got[0]) else None
    hits = [r for r in refs.flat.get(f.metric, []) if hit(r.value) and (not f.case or r.case == f.case)]
    if not f.case:
        hits = [r for r in hits if r.case in ("", "weighted")] or hits
    sources = []
    for r in hits:
        all_of = {round(x.value, 6) for x in refs.flat[f.metric] if (x.source, x.case) == (r.source, r.case)}
        if len(all_of) == 1 and r.source not in sources:  # a line that gives one value names it
            sources.append(r.source)
    if not sources:
        return None
    if f.metric == "upside" and UPSIDE in sources:
        sources = [UPSIDE]  # with nothing else said, the upside is the one to the target
    return {**out, "src": sources, "cs": sorted({r.case for r in hits}), "v": hits[0].value}


def _write(link: Link, value: float) -> str:
    """A value in the style the figure is written in ("$46.7bn", "12.5%", "13.0x")."""
    m = _NUM.search(link["t"])
    assert m is not None
    d = len(m[0].split(".")[1]) if "." in m[0] else 0
    num = f"{abs(value) / link['k']:,.{d}f}"
    if "," not in m[0] and abs(value) / link["k"] >= 1000 and len(m[0].split(".")[0]) > 3:
        num = num.replace(",", "")
    if "cell" in link:  # a table cell is the number and its sign, nothing else
        return ("-" if value < 0 else "") + link["t"][: m.start()].lstrip("-") + num + link["t"][m.end() :]
    return link["t"][: m.start()] + num + link["t"][m.end() :]


def _now(link: Link, refs: rn.Refs) -> tuple[str | None, float | None, str]:
    """(the figure as it should read, its value, why it cannot be written)."""
    got = _values(link, refs)
    if not got:
        return None, None, "the approved stages no longer hold it"
    texts = {_write(link, v) for v in got}
    if len(texts) > 1:
        return None, None, f"it could now be {' or '.join(sorted(texts))}"
    if "cell" not in link and (got[0] < 0) != (link["v"] < 0) and texts != {link["t"]}:
        sign = "negative" if got[0] < 0 else "positive"
        return next(iter(texts)), None, f"it turned {sign}, so the words around it have to change too"
    return next(iter(texts)), got[0], ""


# ------------------------------------------------------------------------------------ linking a text
def links_in(text: str, refs: rn.Refs) -> list[Link]:
    """The figures of an engine-written text that are values of the approved stages."""
    masked = _OWN_BASIS.sub(lambda m: re.sub(r"\w", " ", m[0]).replace("'", " ").replace("’", " "), text)
    out = []
    for f in rn.scan(masked, refs):
        if text[f.start : f.end] != f.text or _BOUND.search(text[max(0, f.start - 14) : f.start]):
            continue
        m = _NUM.search(f.text)
        written = float(m[0].replace(",", "")) if m else 0.0
        link = _address(f, refs)
        if link is None or not written or f.value is None:
            continue
        link |= {"s": f.start, "t": f.text, "k": abs(f.value) / written}
        row = text[text.rfind("\n", 0, f.start) + 1 : f.start]
        if row.lstrip().startswith("|") and re.fullmatch(r"\s*-?", row.rsplit("|", 1)[1]):
            minus = row.endswith("-")
            link |= {"cell": 1, "s": f.start - minus, "t": "-" * minus + f.text}
        if _write(link, link["v"]) == link["t"]:
            out.append(link)
    return sorted([*out, *_by_value(masked, refs, out)], key=lambda x: x["s"])


_GROWTH_GAP = re.compile(
    r"\W*(?:(?:up|down|growth of|an? (?:increase|decrease|rise|decline) of|growing|rising|falling)"
    r"\s+[+\-−–]?)?$",
    re.I,
)
_VS_PRICE = re.compile(r"\bupside\b|\bdownside to\b|\b(?:share|current|market) price\b", re.I)
_AMOUNT = re.compile(r"\$\d[\d,]*\.\d\d(?![\d%]|\s?(?:[bmkt]n?\b|million|billion|trillion|thousand))", re.I)


def _by_value(text: str, refs: rn.Refs, have: list[Link]) -> list[Link]:
    """Figures the engine writes without naming the measure beside them ("our DCF ($348.21)", "+111% from
    the $156.67 share price"). An amount to the cent is the one approved value per share it equals; a
    percentage is a value against the share price only when it follows from the value before it and the
    sentence speaks of the price or the upside. Sentences about other companies or the Street are left out."""
    out: list[Link] = []
    at = 0
    for end in [*(m.end() for m in rn._SENTENCE.finditer(text)), len(text)]:  # noqa: SLF001
        sent, start, at = text[at:end], at, end
        if rn._EXTERNAL.search(sent) or (refs.external and refs.external.search(sent)):  # noqa: SLF001
            continue
        tokens = {t.start: t for t in rn.tokens(sent)}
        for m in _AMOUNT.finditer(sent):
            tok = tokens.get(m.start())
            if tok is None or tok.in_range or tok.bound:
                continue
            # "+111% from $156.67" is today's price; "raised from $330.19" is the target before
            for metric in (
                ("share_price",) if tok.prior else ("price_target", "share_price", "value_per_share")
            ):
                hits = [r for r in refs.flat.get(metric, []) if abs(r.value - tok.value) < 0.00501]
                named = [
                    r.source
                    for r in hits
                    if len({x.value for x in refs.flat[metric] if (x.source, x.case) == (r.source, r.case)})
                    == 1
                ]
                if named:
                    label = refs.metrics[metric]
                    out.append(
                        {"m": metric, "h": "value", "l": label.label, "src": list(dict.fromkeys(named)),
                         "cs": sorted({r.case for r in hits}), "v": hits[0].value, "s": start + m.start(),
                         "t": m[0], "k": 1.0}
                    )  # fmt: skip
                    break
        # "revenue of $46.7bn (+12.5% growth)", "$46.7bn, up 12.5%": the growth of the figure before it
        for x in have:
            end_x = x["s"] + len(x["t"])
            tok = min(
                (t for t in tokens.values() if start + t.start >= end_x), key=lambda t: t.start, default=None
            )
            if (
                not start <= x["s"] < end
                or tok is None
                or tok.kind != rn.PCT
                or x.get("src")
                or x["h"] != "value"
            ):
                continue
            gap, after = text[end_x : start + tok.start], sent[tok.end : tok.end + 12]
            if not _GROWTH_GAP.fullmatch(gap) or not (
                re.search(r"\w|\+", gap) or re.match(r"\s+growth", after)
            ):
                continue
            growth = {
                **x,
                "h": "growth",
                "l": f"{x['l']} growth",
                "s": start + tok.start,
                "t": tok.text,
                "k": 0.01,
            }
            got = _series(growth, refs)
            down = tok.negative or bool(re.search(r"down|declin|decreas|falling", gap, re.I))
            if (
                len(got) == 1
                and got[0]
                and (got[0] < 0) == down
                and _same_digits(tok, abs(got[0]), signed=False)
            ):
                out.append({**growth, "v": got[0]})
        price = next((r.value for r in refs.flat.get("share_price", [])), None)
        here = [x for x in [*have, *out] if start <= x["s"] < end]
        if not price:
            continue
        spoken = bool(_VS_PRICE.search(sent)) or any(x["m"] == "share_price" for x in here)
        worth = [x for x in here if x["m"] in ("price_target", "value_per_share") and x["h"] == "value"]
        for tok in tokens.values():
            before = [x for x in worth if x["s"] < start + tok.start]
            last = max(before, key=lambda x: x["s"], default=None)
            if last is None or tok.kind != rn.PCT or not _same_digits(tok, last["v"] / price - 1):
                continue
            gap = text[last["s"] + len(last["t"]) : start + tok.start]
            if not spoken and not re.fullmatch(r"\s*\([+\-−–]?", gap):  # "target $120.00 (+20%)"
                continue
            name = (
                "Upside to the price target" if last["m"] == "price_target" else f"{last['l']} vs the price"
            )
            out.append(
                {**last, "h": VS_PRICE, "l": name, "v": last["v"] / price - 1, "s": start + tok.start,
                 "t": tok.text, "k": 0.01}
            )  # fmt: skip
    return _unlink_overlaps(out, have)


def _same_digits(tok: rn.Token, value: float, signed: bool = True) -> bool:
    near = abs(tok.value - abs(value) * 100) <= 0.5 * 10.0**-tok.decimals + 1e-9
    return near and (not signed or tok.negative == (value < 0))


def _beside(text: str, links: list[Link], own: list[Link], changed: set[int]) -> dict[int, list[str]]:
    """For each changed figure, the figures of its sentence that are neither linked nor the analyst's: they
    may have to change with it."""
    known = {x["s"] for x in links} | {x["s"] for x in own}
    out: dict[int, list[str]] = {}
    at = 0
    for end in [*(m.end() for m in rn._SENTENCE.finditer(text)), len(text)]:  # noqa: SLF001
        here = [s for s in changed if at <= s < end]
        if here and not text[at:end].lstrip().startswith("|"):
            loose = [t.text for t in rn.tokens(text[at:end]) if t.start + at not in known]
            if loose:
                out[here[0]] = loose
        at = end
    return out


def _unlink_overlaps(new: list[Link], taken: list[Link]) -> list[Link]:
    spans = [(x["s"], x["s"] + len(x["t"])) for x in taken]
    return [n for n in new if not any(n["s"] < b and a < n["s"] + len(n["t"]) for a, b in spans)]


def _carry(old: str, new: str, marks: list[Link]) -> list[Link]:
    """``marks`` of the old text at their place in the new one: a figure is the same one when it was not
    itself touched. One whose surroundings were moved elsewhere in the text is found again by them."""
    head = 0
    while head < min(len(old), len(new)) and old[head] == new[head]:
        head += 1
    a = [(m.start(), m[0]) for m in _WORDS.finditer(old)]
    b = [(m.start(), m[0]) for m in _WORDS.finditer(new)]
    where: dict[int, int] = {}  # start of a word in the old text -> in the new one
    first = 0
    while first < min(len(a), len(b)) and a[first] == b[first] and a[first][0] + len(a[first][1]) <= head:
        where[a[first][0]] = b[first][0]
        first += 1
    last = 0
    while last < min(len(a), len(b)) - first and a[-1 - last][1] == b[-1 - last][1]:
        where[a[-1 - last][0]] = b[-1 - last][0]
        last += 1
    ta, tb = a[first : len(a) - last], b[first : len(b) - last]
    for i, j, n in SequenceMatcher(
        None, [w for _, w in ta], [w for _, w in tb], autojunk=False
    ).get_matching_blocks():
        for k in range(n):
            where[ta[i + k][0]] = tb[j + k][0]
    out = []
    for x in marks:
        s, t = x["s"], x["t"]
        at = where.get(s)
        if at is not None and new[at : at + len(t)] == t and not new[at + len(t) : at + len(t) + 1].isdigit():
            out.append({**x, "s": at})
            continue
        around = old[max(0, s - 20) : s + len(t) + 8]
        if len(around) > len(t) + 12 and new.count(around) == 1:
            out.append({**x, "s": new.index(around) + min(20, s)})
    return out


def _entry(text: str, links: list[Link], own: list[Link]) -> dict[str, Any]:
    out: dict[str, Any] = {"d": _digest(text), "links": sorted(links, key=lambda x: x["s"])}
    if own:
        out["own"] = sorted(own, key=lambda x: x["s"])
    return out


def settle(
    view: dict[str, Any],
    inherited: dict[str, Any],
    before: dict[str, Any] | None = None,
    *,
    typed: bool = False,
) -> dict[str, Any]:
    """``view`` with its links brought up to date after a change from ``before``. ``typed``: the change is
    the analyst's typing, so a new figure is theirs; otherwise it is the engine's and is linked."""
    have = _places(view)
    slots = _slots(view)
    fields = [k for k in FIELDS if view.get(k) is not None]
    done = all((have.get(k) or {}).get("d") == _digest(t) for k, _, t, _ in slots)
    done = done and all((have.get(k) or {}).get("d") == _digest(view[k]) for k in fields)
    if done and "figures" in view and set(have) == {k for k, *_ in slots} | set(fields):
        return view
    if before is not None:
        before = settle(before, inherited)
    was = _places(before or {})
    old_text = {k: t for k, _, t, _ in _slots(before or {})}
    places: dict[str, Any] = {}
    for k in fields:
        d = _digest(view[k])
        kept = next((e for e in (have.get(k), was.get(k)) if e and e.get("d") == d), None)
        own = typed and before is not None or not _same(view[k], _field_value(k, inherited))
        places[k] = kept or {"d": d, "own": own}
    refs = approved(inherited, {**view, "figures": {"places": places}})
    for k, _, text, _ in slots:
        d = _digest(text)
        kept = next((e for e in (have.get(k), was.get(k)) if e and e.get("d") == d), None)
        if kept:
            places[k] = kept
            continue
        base = was.get(k) or {}
        links = _carry(old_text[k], text, base.get("links") or []) if k in old_text else []
        own_marks = _carry(old_text[k], text, base.get("own") or []) if k in old_text else []
        if typed and before is not None:
            # a figure that was there before and is neither linked nor the analyst's stays unmarked
            marks = [{"s": t.start, "t": t.text} for t in rn.tokens(old_text.get(k, ""))]
            stood = _carry(old_text.get(k, ""), text, marks)
            tokens = [{"s": t.start, "t": t.text} for t in rn.tokens(text)]
            own_marks += _unlink_overlaps(tokens, [*links, *own_marks, *stood])
        else:
            links += _unlink_overlaps(links_in(text, refs), [*links, *own_marks])
        places[k] = _entry(text, links, own_marks)
    return {
        **view,
        "figures": {**(view.get("figures") or (before or {}).get("figures") or {}), "places": places},
    }


# ------------------------------------------------------------------------------------ following the stages
def _apply(text: str, links: list[Link], refs: rn.Refs) -> tuple[str, list[Link], list[Link], list[Link]]:
    """(new text, links at their new place, changes, figures left as they are)."""
    out, at, moved, changes, left = "", 0, [], [], []
    for x in links:
        s, t = x["s"], x["t"]
        now, value, why = _now(x, refs)
        out += text[at:s]
        if why:
            left.append({"l": x["l"], "t": t, "now": now or "", "why": why})
            now, value = t, x["v"]
        moved.append({**x, "s": len(out), "t": now, "v": value})
        if now != t:
            changes.append({"l": x["l"], "was": t, "now": now, "s": moved[-1]["s"]})
        out += str(now)
        at = s + len(t)
    return out + text[at:], moved, changes, left


def _claims(
    view: dict[str, Any], sid: str, old: str, new: str, old_links: list[Link], new_links: list[Link]
) -> None:
    """The section's tagged sentences, rewritten with the text they tag."""
    for c in view.get("claims") or []:
        t = str(c.get("text") or "") if isinstance(c, dict) and c.get("section_id") == sid else ""
        m = re.search(r"\s+".join(re.escape(w) for w in t.split()), old) if t.strip() else None
        if m is None:
            continue
        inside = [(a, b) for a, b in zip(old_links, new_links, strict=True) if m.start() <= a["s"] < m.end()]
        text = m[0]
        for a, b in reversed(inside):
            i = a["s"] - m.start()
            text = text[:i] + b["t"] + text[i + len(a["t"]) :]
        if text != m[0]:
            c["text"] = text if t == m[0] else " ".join(text.split())


def refresh(view: dict[str, Any], inherited: dict[str, Any]) -> dict[str, Any]:
    """The report with every linked figure at its approved value now. ``figures.changes`` lists what changed
    and ``figures.left`` what could not be written, each with where and why."""
    out = _copy(view)
    places = dict(_places(view))
    changes: list[dict[str, Any]] = []
    left: list[dict[str, Any]] = []
    for k, where in FIELDS.items():
        e = places.get(k)
        if not e or e.get("own") or out.get(k) is None:
            continue
        now = _field_value(k, inherited)
        if now is None:
            left.append(
                {
                    "key": k,
                    "where": where,
                    "l": where,
                    "t": shown(out[k]),
                    "why": "Stage 5 no longer gives it",
                }
            )
        elif not _same(now, out[k]):
            changes.append({"key": k, "where": where, "l": where, "was": shown(out[k]), "now": shown(now)})
            out[k] = now
            places[k] = {**e, "d": _digest(now)}
    refs = approved(inherited, {**out, "figures": {"places": places}})
    for k, where, text, write in _slots(out):
        e = places.get(k)
        if not e or e.get("d") != _digest(text) or not e.get("links"):
            continue
        new, links, ch, lf = _apply(text, e["links"], refs)
        loose = _beside(new, links, _carry(text, new, e.get("own") or []), {c["s"] for c in ch})
        changes += [{"key": k, "where": where, **c, "beside": loose.get(c["s"], [])} for c in ch]
        left += [{"key": k, "where": where, **x} for x in lf]
        if new == text:
            continue
        own = _carry(text, new, e.get("own") or [])
        if k.startswith("section:"):
            _claims(out, k.split(":", 1)[1], text, new, e["links"], links)
        write(new)
        places[k] = _entry(new, links, own)
    out["figures"] = {"places": places, "changes": changes, "left": left}
    from erw.services.report_doc import with_doc  # late: report_doc imports the stage specs

    return with_doc(out)


def shown(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return " to ".join(shown(v) for v in value)
    return f"${value:,.2f}" if isinstance(value, (int, float)) else str(value)


def follow_text(text: str, then: rn.Refs, now: rn.Refs) -> str:
    """A text the engine wrote on earlier approved stages, with its linked figures at today's values."""
    return _apply(text, links_in(text, then), now)[0] if text else text


# ------------------------------------------------------------------------------------ for the checks
def out_of_date(view: dict[str, Any], inherited: dict[str, Any]) -> list[dict[str, Any]]:
    """Linked figures that do not show the approved value: where, the figure, what it should be and why."""
    places = _places(view)
    out = []
    for k, where in FIELDS.items():
        e = places.get(k)
        if e and not e.get("own") and view.get(k) is not None:
            now = _field_value(k, inherited)
            if now is not None and not _same(now, view[k]):
                out.append(
                    {
                        "key": k,
                        "where": where,
                        "l": where,
                        "t": shown(view[k]),
                        "now": shown(now),
                        "why": "",
                        "s": -1,
                    }
                )
    refs = approved(inherited, view)
    for k, where, text, _ in _slots(view):
        e = places.get(k) or {}
        if e.get("d") != _digest(text):
            continue
        for x in e.get("links") or []:
            now, _value, why = _now(x, refs)
            if why or now != x["t"]:
                out.append(
                    {
                        "key": k,
                        "where": where,
                        "l": x["l"],
                        "t": x["t"],
                        "now": now or "",
                        "why": why,
                        "s": x["s"],
                    }
                )
    return out


def own_figures(view: dict[str, Any], inherited: dict[str, Any]) -> list[dict[str, Any]]:
    """Figures the analyst typed that are an approved value today: they stay as typed unless linked."""
    refs = None
    out = []
    for k, where, text, _ in _slots(view):
        e = _places(view).get(k) or {}
        if not e.get("own") or e.get("d") != _digest(text):
            continue
        refs = refs or approved(inherited, view)
        mine = {(x["s"], x["t"]) for x in e["own"]}
        for x in links_in(text, refs):
            if (x["s"], x["t"]) in mine:
                out.append({"key": k, "where": where, "l": x["l"], "t": x["t"], "s": x["s"], "link": x})
    return out


def count(view: dict[str, Any]) -> tuple[int, int]:
    """(figures that follow the approved stages, figures the analyst typed)."""
    linked = own = 0
    for k, e in _places(view).items():
        if k in FIELDS:
            linked, own = linked + (not e.get("own")), own + bool(e.get("own"))
        else:
            linked, own = linked + len(e.get("links") or []), own + len(e.get("own") or [])
    return linked, own


def keep(view: dict[str, Any], key: str, start: int) -> dict[str, Any]:
    """The figure at ``start`` becomes the analyst's own: it no longer follows the approved stages."""
    places = dict(_places(view))
    e = places.get(key)
    if not e:
        return view
    if key in FIELDS:
        places[key] = {**e, "own": True}
    else:
        gone = [x for x in e.get("links") or [] if x["s"] == start]
        if not gone:
            return view
        text = next((t for k, _, t, _ in _slots(view) if k == key), "")
        rest = [x for x in e["links"] if x["s"] != start]
        places[key] = _entry(text, rest, [*(e.get("own") or []), *({"s": x["s"], "t": x["t"]} for x in gone)])
    return {**view, "figures": {**view["figures"], "places": places}}


def follow(view: dict[str, Any], inherited: dict[str, Any], key: str, start: int) -> dict[str, Any]:
    """The figure at ``start`` follows the approved stages: an own figure is linked, a linked one that is
    out of date is written again."""
    out = _copy(view)
    places = dict(_places(view))
    e = places.get(key)
    if not e:
        return view
    if key in FIELDS:
        now = _field_value(key, inherited)
        if now is None:
            return view
        out[key] = now
        places[key] = {"d": _digest(now), "own": False}
    else:
        slot = next((x for x in _slots(out) if x[0] == key), None)
        if slot is None or e.get("d") != _digest(slot[2]):
            return view
        text, write = slot[2], slot[3]
        refs = approved(inherited, view)
        links = list(e.get("links") or [])
        own = [x for x in e.get("own") or [] if x["s"] != start]
        if not any(x["s"] == start for x in links):
            new = [x for x in links_in(text, refs) if x["s"] == start]
            if not new:
                return view
            places[key] = _entry(text, [*links, *new], own)
        else:
            i = next(n for n, x in enumerate(links) if x["s"] == start)
            now, value, _why = _now(links[i], refs)
            if now is None:
                return view
            v = value if value is not None else _values(links[i], refs)[0]
            fixed = {**links[i], "t": now, "v": v}
            new_text = text[:start] + now + text[start + len(links[i]["t"]) :]
            by = len(now) - len(links[i]["t"])
            shift = lambda x: {**x, "s": x["s"] + by} if x["s"] > start else x  # noqa: E731
            moved = [fixed if n == i else shift(x) for n, x in enumerate(links)]
            if key.startswith("section:"):
                _claims(out, key.split(":", 1)[1], text, new_text, links, moved)
            write(new_text)
            places[key] = _entry(new_text, moved, [shift(x) for x in own])
    out["figures"] = {**view["figures"], "places": places}
    return out


__all__ = [
    "approved",
    "count",
    "follow",
    "follow_text",
    "keep",
    "links_in",
    "out_of_date",
    "own_figures",
    "refresh",
    "settle",
    "shown",
]
