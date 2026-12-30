"""Drafted sentences of a decided section that no longer match the approved stages.

The drafting engine proposes a section once; after the analyst accepts it, a later run of the Stage 6 agent
left it alone, even when the forecast or the valuation behind its figures had been re-approved since (SaaS
rehearsal gap 9: a price target changed and the valuation section still printed the old one). This module
finds the stale sentences so the agent can propose a redraft that shows what changed.

Rules:

* only a sentence the engine drafted and the analyst did not touch can be stale: it is one of the report's
  claims for that section and still stands in the section's text word for word. A sentence the analyst
  edited or wrote is not in that set and is never proposed for replacement;
* it is stale when the fresh draft no longer contains it but contains the same sentence with other figures
  (equal once numbers are masked): that pair is a replacement;
* a paragraph the analyst did not touch, with a sentence worded differently now, is replaced whole by the one
  fresh paragraph in its place;
* a table is replaced only when it is still what the engine wrote on the earlier approved inputs, and a
  report field (target, range, rating, title, views) likewise. An analyst's own figure is never replaced;
* anything else the fresh draft no longer produces is listed for the analyst to review, and left as it is.

Accepting the proposal replaces exactly those sentences (``erw.services.report_doc.merge_drafts``); the
rest of the section, the analyst's edits included, is untouched. Nothing is replaced without the proposal
being accepted.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field as dc_field
from difflib import SequenceMatcher
from typing import Any

_MARKS = re.compile(r"\s*\(?\[\[(?:ex_|chart:)\w+\]\](?:,\s*\[\[(?:ex_|chart:)\w+\]\])*\)?")
_NUMBER = re.compile(r"[-+−]?\$?\d[\d,]*(?:\.\d+)?")


def plain(text: str) -> str:
    """A sentence without its exhibit marks (their ids differ from one draft to the next)."""
    return re.sub(r"\s+", " ", _MARKS.sub("", str(text or ""))).strip().rstrip(".")


def skeleton(text: str) -> str:
    """A sentence with its figures masked: two sentences with the same skeleton say the same thing about
    different numbers."""
    s = _MARKS.sub("", str(text or ""))
    return re.sub(r"\s+", " ", _NUMBER.sub("#", s)).strip().rstrip(".")


# report fields the engine fills from the approved stages, and what the page calls them
FIELDS = {
    "price_target": "The price target",
    "fair_value_range": "The value range",
    "rating_or_conviction": "The rating",
    "report_title": "The report title",
    "market_view": "The market view",
    "variant_view": "The variant view",
    "premortem": "The pre-mortem",
}


def field(draft: Any, key: str) -> Any:
    """What a draft writes in a report field."""
    return draft.title if key == "report_title" else draft.fields.get(key)


def shown(value: Any) -> str:
    if isinstance(value, list):
        return " to ".join(shown(v).rstrip(".") for v in value) + "."
    text = f"{value:,.2f}" if isinstance(value, float) else str(value)
    return text if text.endswith(".") else text + "."


@dataclass
class Stale:
    replace: list[tuple[str, str]] = dc_field(default_factory=list)  # (text in the report, fresh text)
    gone: list[str] = dc_field(default_factory=list)  # drafted, still in the report, no longer produced
    claims: list[dict[str, Any]] = dc_field(default_factory=list)  # the fresh claims of ``replace``
    tables: list[str] = dc_field(default_factory=list)  # tables with other figures, perhaps the analyst's

    edited: list[str] = dc_field(default_factory=list)  # old figures left in sentences the analyst edited

    def __bool__(self) -> bool:
        return bool(self.replace)

    def review(self) -> str:
        """What the analyst has to look at, because nothing is proposed for it."""
        parts = []
        if self.gone:
            one = len(self.gone) == 1
            parts.append(
                f"{len(self.gone)} drafted sentence{'' if one else 's'} the approved stages no longer "
                f"produce (left as {'it is' if one else 'they are'}; review): "
                + "; ".join(f"“{g[:110]}”" for g in self.gone[:3])
                + "."
            )
        if self.edited:
            parts.append(
                "a sentence you edited still has a figure that changed (left as it is; review): "
                + "; ".join(self.edited[:3])
                + "."
            )
        if self.tables:
            parts.append(
                "a table whose figures differ from the approved stages and that may hold your own figures "
                "(left as it is; review): " + "; ".join(self.tables[:3]) + "."
            )
        return " ".join(parts)


def _blocks(body: str) -> list[str]:
    return [b.strip() for b in str(body or "").split("\n\n") if b.strip()]


def _cells(block: str) -> list[list[str]]:
    return [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in block.splitlines()]


def _is_table(block: str) -> bool:
    return block.startswith("|") and "\n|" in block


def _table_changes(old: str, new: str) -> list[str]:
    """The rows that changed, "Revenue: 46,707 | 53,671 → 46,707 | 54,900"."""
    a = {r[0]: r[1:] for r in _cells(old)}
    return [
        f"{r[0]}: {' | '.join(a[r[0]]) if r[0] in a else 'new row'} → {' | '.join(r[1:])}"
        for r in _cells(new)
        if a.get(r[0]) != r[1:]
    ]


def _untouched(block: str, drafted: list[str]) -> bool:
    """Whether a paragraph holds drafted sentences and nothing else (labels and bullets aside)."""
    for t in sorted(drafted, key=len, reverse=True):
        block = block.replace(t, " ")
    return not re.search(r"\w", re.sub(r"\*\*[^*]+\*\*", " ", block))


def find(
    view: dict[str, Any],
    section: dict[str, Any],
    fresh_claims: list[dict[str, Any]],
    fresh_body: str = "",
    old_bodies: Sequence[str] = (),
) -> Stale:
    """What in ``section`` (a report section with real text) is stale against the fresh draft: its claims
    and its text. ``old_bodies``: what the engine wrote for the section on the earlier approved inputs, which
    shows whether a table is still the engine's."""
    body = str(section.get("body") or "")
    sid = section.get("id")
    old = [
        str(c.get("text") or "").strip()
        for c in view.get("claims") or []
        if isinstance(c, dict) and c.get("section_id") == sid and str(c.get("text") or "").strip()
    ]
    edited = [t for t in dict.fromkeys(old) if t not in body]
    old = [t for t in dict.fromkeys(old) if body.count(t) == 1]  # drafted and untouched, once in the text
    fresh = [c for c in fresh_claims if isinstance(c, dict) and str(c.get("text") or "").strip()]
    texts = {plain(c["text"]) for c in fresh}
    by_skeleton: dict[str, list[dict[str, Any]]] = {}
    for c in fresh:
        by_skeleton.setdefault(skeleton(c["text"]), []).append(c)
    out = Stale()
    for t in old:
        if plain(t) in texts:
            continue
        twins = [
            c for c in by_skeleton.get(skeleton(t), []) if plain(c["text"]) not in {plain(o) for o in old}
        ]
        if len(twins) == 1 and _NUMBER.search(t):
            out.replace.append((t, str(twins[0]["text"]).strip()))
            out.claims.append(twins[0])
        elif not twins:
            out.gone.append(t)
    if fresh_body:
        _paragraphs(out, body, fresh_body, old, fresh)
        _tables(out, body, fresh_body, old_bodies)
    left = body
    for was, _ in out.replace:
        left = left.replace(was, " ")
    standing = set(_NUMBER.findall(left))
    for t in edited:
        twins = by_skeleton.get(skeleton(t), [])
        if len(twins) != 1:
            continue
        for was, now in zip(
            _NUMBER.findall(plain(t)), _NUMBER.findall(plain(twins[0]["text"])), strict=False
        ):
            if was != now and was in standing:
                out.edited.append(f"{was} is now {now}")
    out.edited = list(dict.fromkeys(out.edited))
    return out


def _paragraphs(out: Stale, body: str, fresh_body: str, old: list[str], fresh: list[dict[str, Any]]) -> None:
    """A paragraph with a sentence worded differently now ("our first estimates" becomes "we raise ...") is
    replaced whole, when it holds the engine's sentences only and exactly one fresh paragraph stands in its
    place: the paragraphs before and after it say the same things in both texts."""
    a, b = _blocks(body), _blocks(fresh_body)
    match = SequenceMatcher(None, [skeleton(x) for x in a], [skeleton(x) for x in b], autojunk=False)
    for op, i1, i2, j1, j2 in match.get_opcodes():
        if op != "replace" or i2 - i1 != 1 or j2 - j1 != 1:
            continue
        was, now = a[i1], b[j1]
        inside = [t for t in old if t in was]
        if _is_table(was) or _is_table(now) or not _untouched(was, inside) or body.count(was) != 1:
            continue
        if not any(t in out.gone for t in inside):
            continue
        out.gone = [t for t in out.gone if t not in inside]
        keep = [k for k, (o, _) in enumerate(out.replace) if o not in inside]
        out.replace = [out.replace[k] for k in keep] + [(was, now)]
        out.claims = [out.claims[k] for k in keep] + [c for c in fresh if str(c["text"]).strip() in now]


def _tables(out: Stale, body: str, fresh_body: str, old_bodies: Sequence[str]) -> None:
    """A table still exactly as the engine wrote it on the earlier inputs is replaced by today's; one that
    differs from both is only named."""
    now = [b for b in _blocks(fresh_body) if _is_table(b)]
    before = [[b for b in _blocks(o) if _is_table(b)] for o in old_bodies]
    for was in (b for b in _blocks(body) if _is_table(b)):
        if was in now or body.count(was) != 1:
            continue
        at = next((o.index(was) for o in before if was in o and len(o) == len(now)), None)
        if at is not None and _cells(now[at])[0][0] == _cells(was)[0][0]:
            out.replace.append((was, now[at]))
        elif any(_cells(n)[0] == _cells(was)[0] for n in now):
            out.tables.append("the table headed “" + " | ".join(_cells(was)[0][:4]) + "”")


def _was_now(old: str, new: str) -> tuple[str, str]:
    if not _is_table(old):
        return plain(old) + ".", plain(new) + "."
    rows = [c.split(" → ") for c in _table_changes(old, new)]
    label = "table, "
    return (
        label + "; ".join(r[0] for r in rows) + ".",
        label + "; ".join(f"{r[0].split(':')[0]}: {r[1]}" for r in rows) + ".",
    )


def summary(title: str, st: Stale, limit: int = 3) -> str:
    """What changed, in words, for the proposal's rationale and body."""
    n = len(st.replace)
    lines = [
        f"{n} drafted passage{'s' if n != 1 else ''} in “{title}” no longer match"
        f"{'es' if n == 1 else ''} the approved stages."
    ]
    for old, new in st.replace[:limit]:
        was, now = _was_now(old, new)
        lines.append(f"Was: “{was}” Now: “{now}”")
    if n > limit:
        lines.append(f"And {n - limit} more.")
    if st.review():
        lines.append("Not changed: " + st.review())
    return " ".join(lines)


def proposal_value(section: dict[str, Any], st: Stale) -> dict[str, Any]:
    """The ``draft_sections[]`` value of a redraft: ``_replace`` pairs instead of a new body."""
    pairs = [_was_now(old, new) for old, new in st.replace]
    return {
        "title": str(section.get("title") or ""),
        "id": section.get("id"),
        "body": (
            "_Redraft: accepting replaces only the passages below. Everything else in the section, your "
            "own edits included, stays as it is._\n\n"
            + "\n".join(f"- Was: {w}\n  Now: {n}" for w, n in pairs)
        ),
        "label": "redraft of passages whose figures changed",
        "_replace": [[old, new] for old, new in st.replace],
        "_claims": st.claims,
    }


__all__ = ["FIELDS", "Stale", "field", "find", "proposal_value", "shown", "skeleton", "summary"]
