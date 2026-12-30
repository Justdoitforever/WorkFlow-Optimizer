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
  (equal once numbers are masked): that pair is a replacement. Nothing is replaced on a looser match;
* a drafted sentence the fresh draft no longer produces at all is listed for the analyst to review, and
  left as it is.

Accepting the proposal replaces exactly those sentences (``erw.services.report_doc.merge_drafts``); the
rest of the section, the analyst's edits included, is untouched. Nothing is replaced without the proposal
being accepted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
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


@dataclass
class Stale:
    replace: list[tuple[str, str]] = field(default_factory=list)  # (sentence in the report, fresh sentence)
    gone: list[str] = field(default_factory=list)  # drafted, still in the report, no longer produced
    claims: list[dict[str, Any]] = field(default_factory=list)  # the fresh claims of ``replace``

    def __bool__(self) -> bool:
        return bool(self.replace)


def find(view: dict[str, Any], section: dict[str, Any], fresh_claims: list[dict[str, Any]]) -> Stale:
    """What in ``section`` (a report section with real text) is stale against the fresh draft's claims."""
    body = str(section.get("body") or "")
    sid = section.get("id")
    old = [
        str(c.get("text") or "").strip()
        for c in view.get("claims") or []
        if isinstance(c, dict) and c.get("section_id") == sid and str(c.get("text") or "").strip()
    ]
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
            out.replace.append((t, plain(twins[0]["text"]) + ("." if t.rstrip().endswith(".") else "")))
            out.claims.append(twins[0])
        elif not twins:
            out.gone.append(t)
    return out


def summary(title: str, st: Stale, limit: int = 3) -> str:
    """What changed, in words, for the proposal's rationale and body."""
    n = len(st.replace)
    lines = [
        f"{n} drafted sentence{'s' if n != 1 else ''} in “{title}” no longer match"
        f"{'es' if n == 1 else ''} the approved stages."
    ]
    for old, new in st.replace[:limit]:
        lines.append(f"Was: “{old}” Now: “{new}”")
    if n > limit:
        lines.append(f"And {n - limit} more.")
    if st.gone:
        lines.append(
            f"{len(st.gone)} other drafted sentence{'s' if len(st.gone) != 1 else ''} the approved stages "
            f"no longer produce (left as {'they are' if len(st.gone) != 1 else 'it is'}; review): "
            + "; ".join(f"“{g[:110]}”" for g in st.gone[:2])
        )
    return " ".join(lines)


def proposal_value(section: dict[str, Any], st: Stale) -> dict[str, Any]:
    """The ``draft_sections[]`` value of a redraft: ``_replace`` pairs instead of a new body."""
    shown = "\n".join(f"- Was: {old}\n  Now: {new}" for old, new in st.replace)
    return {
        "title": str(section.get("title") or ""),
        "id": section.get("id"),
        "body": (
            "_Redraft: accepting replaces only the sentences below. Everything else in the section, your "
            "own edits included, stays as it is._\n\n" + shown
        ),
        "label": "redraft of sentences whose figures changed",
        "_replace": [[old, new] for old, new in st.replace],
        "_claims": st.claims,
    }


__all__ = ["Stale", "find", "proposal_value", "skeleton", "summary"]
