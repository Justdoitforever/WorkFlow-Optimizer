"""How an edit to one case reaches the others (Stage 4: assumptions grid, sliders, revenue build).

The analyst edits the case selected on the page. ``SCOPES``:

* ``case``: that case only (the default, as before);
* ``all``: the same value in every case;
* ``offset``: an edit to the base case moves upside and downside by the same amount, so each keeps its
  distance from base (an edit to upside or downside changes that case only: it is its offset).

Pure functions over the stored values; rows a driver tree owns (method "Driver tree ...") are never written
here: their values come from the tree.
"""

from __future__ import annotations

import copy
from typing import Any

SCOPES = {
    "case": "This case only",
    "all": "All cases",
    "offset": "Base edits move upside and downside too (keep their offsets)",
}
CASES = ("base", "upside", "downside")


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, tuple[float | None, float | None]]:
    """period -> (old, new) for every value that changed between two {period: value} maps."""
    out = {}
    for p in set(before) | set(after):
        a, b = _f(before.get(p)), _f(after.get(p))
        if a != b and not (a is not None and b is not None and abs(a - b) < 1e-12):
            out[p] = (a, b)
    return out


def _targets(case: str, scope: str) -> list[str]:
    if scope == "all":
        return [c for c in CASES if c != case]
    if scope == "offset" and case == "base":
        return ["upside", "downside"]
    return []


def _moved(target: Any, old: float | None, new: float | None, scope: str) -> float | None:
    if scope == "all" or new is None:
        return new
    t = _f(target)
    if t is None or old is None:
        return new
    return round(t + (new - old), 10)


def spread_assumptions(
    before: dict[str, Any], after: dict[str, Any], case: str, scope: str, locked_prefix: str = "Driver tree"
) -> dict[str, Any]:
    """``after`` with the edits made to ``case`` (versus ``before``) carried to the other cases per
    ``scope``. Rows missing in another case, and rows a driver tree owns, are left alone."""
    targets = _targets(case, scope)
    if not targets:
        return after
    old_rows = {
        (a.get("case", "base"), a.get("driver")): a.get("values") or {}
        for a in before.get("assumptions") or []
    }
    edited = {
        a.get("driver"): changes(old_rows.get((case, a.get("driver")), {}), a.get("values") or {})
        for a in after.get("assumptions") or []
        if a.get("case", "base") == case
    }
    edited = {d: c for d, c in edited.items() if c}
    if not edited:
        return after
    out = copy.deepcopy(after)
    for a in out.get("assumptions") or []:
        if a.get("case", "base") not in targets or a.get("driver") not in edited:
            continue
        if str(a.get("method") or "").startswith(locked_prefix):
            continue
        vals = dict(a.get("values") or {})
        for p, (old, new) in edited[a["driver"]].items():
            v = _moved(vals.get(p), old, new, scope)
            if v is None:
                vals.pop(p, None)
            else:
                vals[p] = v
        a["values"] = vals
        a["method"] = "Analyst input" + (" (all cases)" if scope == "all" else " (offset kept from base)")
    return out


def spread_tree(before: dict[str, Any], after: dict[str, Any], case: str, scope: str) -> dict[str, Any]:
    """A driver tree with the input-node edits made to ``case`` carried to the other cases per ``scope``."""
    targets = _targets(case, scope)
    if not targets:
        return after
    old_nodes = {n["key"]: n for n in before.get("nodes") or []}
    out = copy.deepcopy(after)
    for n in out.get("nodes") or []:
        if n.get("role", "input") != "input":
            continue
        vals = n.get("values") or {}
        diff = changes(
            ((old_nodes.get(n["key"]) or {}).get("values") or {}).get(case) or {}, vals.get(case) or {}
        )
        if not diff:
            continue
        for c in targets:
            cv = dict(vals.get(c) or vals.get("base") or {})
            for p, (old, new) in diff.items():
                v = _moved(cv.get(p), old, new, scope)
                if v is None:
                    cv.pop(p, None)
                else:
                    cv[p] = v
            vals[c] = cv
        n["values"] = vals
    return out
