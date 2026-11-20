"""The analyst's edits to Stage 3 statement lines: rename, move, hide / show, add a line, and adjust a
reported value with a reason (the original stays on the fact as ``reported_value``).

Every edit is appended to the draft payload, never written over what the filing or an import said:
line edits go to ``lines`` (``erw.engine.statements.Layout`` applies them in order on top of the company
layout), value adjustments go to ``facts`` as approved facts (the last fact for a cell wins). ``edits``
lists them for the page and ``remove_edit`` undoes one.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from erw.engine import statements as S

STATEMENT_NAMES = {
    "income": "Income statement",
    "balance": "Balance sheet",
    "cash_flow": "Cash flow statement",
    "segments": "Segments & KPIs",
}


class EditError(ValueError):
    """An edit that can't be applied; the message is shown to the analyst."""


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M")


def _with_line(payload: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "lines": [*(payload.get("lines") or []), {"status": "approved", **spec}]}


def _stamp(edit: str, analyst: str, note: str = "") -> dict[str, Any]:
    return {"edit": edit, "by": analyst, "at": _now(), "note": note}


def rename(payload: dict[str, Any], line_id: str, label: str, analyst: str = "analyst") -> dict[str, Any]:
    label = (label or "").strip()
    if not line_id or not label:
        raise EditError("Pick a line and type its new name.")
    return _with_line(payload, {"line_id": line_id, "label": label, **_stamp("rename", analyst)})


def move(
    payload: dict[str, Any], line_id: str, statement: str, parent: str = "", analyst: str = "analyst"
) -> dict[str, Any]:
    if not line_id or statement not in STATEMENT_NAMES:
        raise EditError("Pick a line and the statement to move it to.")
    if parent == line_id:
        raise EditError("A line can't sit under itself.")
    spec = {"line_id": line_id, "statement": statement, "parent": parent or "", **_stamp("move", analyst)}
    return _with_line(payload, spec)


def hide(
    payload: dict[str, Any], line_id: str, hidden: bool = True, analyst: str = "analyst"
) -> dict[str, Any]:
    if not line_id:
        raise EditError("Pick a line.")
    spec = {"line_id": line_id, "hidden": hidden, **_stamp("hide" if hidden else "show", analyst)}
    return _with_line(payload, spec)


def add_line(
    payload: dict[str, Any],
    label: str,
    statement: str,
    parent: str = "",
    kind: str = "",
    analyst: str = "analyst",
) -> tuple[dict[str, Any], str]:
    """A new (empty) line; give it values with ``adjust``. Returns the payload and the new line id."""
    label = (label or "").strip()
    if not label or statement not in STATEMENT_NAMES:
        raise EditError("Type the new line's name and pick its statement.")
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:40] or "line"
    taken = {str(ln.get("line_id")) for ln in payload.get("lines") or []}
    taken |= {str(f.get("line_item")) for f in payload.get("facts") or []}
    line_id, n = f"user.{statement}.{slug}", 2
    while line_id in taken:
        line_id, n = f"user.{statement}.{slug}_{n}", n + 1
    spec = {
        "line_id": line_id,
        "label": label,
        "statement": statement,
        "parent": parent or "",
        "kind": kind or ("stock" if statement == "balance" else "flow"),
        **_stamp("add", analyst),
    }
    return _with_line(payload, spec), line_id


def period_of(col: S.Column, stock: bool) -> str:
    """The fact period string for a statement column (one the engine maps back to the same column)."""
    if stock and col.end:
        return f"at {col.end}"
    if col.kind == "FY":
        return f"FY{col.fy}"
    if col.kind == "Q":
        return f"Q{col.q} FY{col.fy}"
    raise EditError("LTM figures are derived; adjust the quarters or the fiscal year instead.")


def _filed_period(facts: list[dict[str, Any]], col: S.Column, stock: bool, line_id: str) -> str | None:
    """The period text the filings already use for ``col`` (e.g. ``FY 2025-01-27..2026-01-25``), so an
    adjustment reads like a filed fact downstream (Stage 4's history table needs the dated form)."""
    parsed = [(f, S.parse_period(str(f.get("period", "")))) for f in facts]
    fy_ends = sorted({p.end for _, p in parsed if p and p.kind == "FY" and p.end})
    found: str | None = None
    for f, p in parsed:
        if p is None or (p.kind == "I") != stock or p.kind == "YTD":
            continue
        c = S._column(p, fy_ends)
        if c is None or c.key != col.key or not p.end:
            continue
        if f.get("line_item") == line_id:
            return str(f["period"])
        found = found or str(f["period"])
    return found


def adjust(
    payload: dict[str, Any],
    line_id: str,
    column: str,
    value: float | None,
    reason: str,
    analyst: str = "analyst",
) -> dict[str, Any]:
    """Set a line's value for one period (``column`` = a column label such as ``FY2025`` or ``Q2 FY2027``),
    keeping the value it replaces as ``reported_value``. Money is in $ millions, ratios as a percent."""
    reason = (reason or "").strip()
    if not line_id or not column or value is None:
        raise EditError("Pick a line and a period and type the new value.")
    if not reason:
        raise EditError("Say why the value changes (the reason stays with the figure).")
    facts = payload.get("facts") or []
    lines = payload.get("lines") or []
    basis = "quarterly" if column.startswith("Q") else "annual"
    sts = S.build(facts, basis, include_proposed=False, lines=lines)
    row = next((r for st in sts.values() if (r := st.row(line_id)) is not None), None)
    statement = next((k for k, st in sts.items() if st.row(line_id) is not None), "")
    cols = next(iter(sts.values())).columns if sts else []
    col = next((c for c in cols if c.label == column), None)
    if col is None:
        raise EditError(f"No {column} column in the statements yet.")
    lay = S.layout(facts, lines)
    stock = line_id in lay.stock_keys or statement == "balance"
    style = row.style if row else "item"
    if style == "heading":
        raise EditError("Headings have no numbers; pick a line under it.")
    old = row.cells.get(col.key) if row else None
    if style == "ratio":
        new_value, unit, scale = float(value) / 100, "pure", 1
    elif style == "per_share":
        new_value, unit, scale = float(value), "USD/shares", 1
    else:
        new_value, unit, scale = float(value), "USD", 1_000_000
    fact: dict[str, Any] = {
        "line_item": line_id,
        "period": _filed_period(facts, col, stock, line_id) or period_of(col, stock),
        "value": new_value,
        "unit": unit,
        "scale": scale,
        "source": f"Analyst adjustment by {analyst}: {reason}",
        "status": "approved",
        "adjustment": {"reason": reason, "by": analyst, "at": _now(), "source": "analyst"},
    }
    if old is not None:
        fact["reported_value"] = old.value
        fact["adjustment"]["replaced_source"] = old.source[:200]
    if row is not None and row.custom and not any(f.get("line_item") == line_id for f in facts):
        fact.update({"line_label": row.label, "statement": statement, "style": style})
    return {**payload, "facts": [*facts, fact]}


def edits(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The analyst's edits, newest first: {kind: line|fact, index, text}."""
    out = []
    # names as before the edits (a hidden line still has one): the filing layout and the facts
    base = [ln for ln in payload.get("lines") or [] if not ln.get("edit")]
    names = {k: d.label for k, d in S.layout(payload.get("facts") or [], base).defs.items()}
    for i, ln in enumerate(payload.get("lines") or []):
        kind = ln.get("edit")
        if not kind:
            continue  # the company layout from the filing, not an edit
        lid = str(ln.get("line_id"))
        name = names.get(lid, lid)
        text = {
            "rename": f"Renamed {name} to “{ln.get('label')}”",
            "move": f"Moved {name} to the {STATEMENT_NAMES.get(str(ln.get('statement')), '')}"
            + (f" under {names.get(str(ln.get('parent')), ln.get('parent'))}" if ln.get("parent") else ""),
            "hide": f"Hid {name}",
            "show": f"Showed {name} again",
            "add": f"Added “{ln.get('label')}” to the {STATEMENT_NAMES.get(str(ln.get('statement')), '')}",
        }.get(str(kind), f"{kind} {name}")
        out.append({"kind": "line", "index": i, "text": text, "by": ln.get("by", ""), "at": ln.get("at", "")})
    for i, f in enumerate(payload.get("facts") or []):
        adj = f.get("adjustment") or {}
        if adj.get("source") != "analyst":
            continue
        lid = str(f.get("line_item"))
        old = f.get("reported_value")
        was = f" (was {old:,.2f})" if isinstance(old, (int, float)) else " (new)"
        out.append(
            {
                "kind": "fact",
                "index": i,
                "text": f"{names.get(lid, lid)} {f.get('period')}: {f.get('value'):,.2f}{was}. "
                + str(adj.get("reason") or ""),
                "by": adj.get("by", ""),
                "at": adj.get("at", ""),
            }
        )
    return sorted(out, key=lambda e: e["at"], reverse=True)


def remove_edit(payload: dict[str, Any], kind: str, index: int) -> dict[str, Any]:
    """Undo one edit (only analyst edits can be removed this way)."""
    field = "lines" if kind == "line" else "facts"
    items = list(payload.get(field) or [])
    if not 0 <= index < len(items):
        raise EditError("That edit is no longer there.")
    item = items[index]
    is_edit = (
        bool(item.get("edit"))
        if kind == "line"
        else (item.get("adjustment") or {}).get("source") == "analyst"
    )
    if not is_edit:
        raise EditError("Only your own edits can be undone here.")
    del items[index]
    return {**payload, field: items}
