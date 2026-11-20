""" "Compare versions": what changed between two versions of a stage's output (blueprint 6.3).

Works for every stage. Pick two versions (defaults: the latest against the one before it) and get a
readable list of changes: values changed (with the % change for numbers), fields or rows added and
removed. Lists of records are matched by what identifies them (a fact by line item + period, a peer
by ticker, an assumption by driver + case, a method by method + case, ...), so re-ordering is not a
change. Read-only: nothing here edits a version.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
from dash import MATCH, Input, Output, State, html

from app.components.stage_panel import pid
from erw.domain.models import StageId

# fields that identify a record in a list, tried in order (single fields or combinations)
ID_KEYS: list[tuple[str, ...]] = [
    ("proposal_id",),
    ("evidence_id",),
    ("line_item", "period"),
    ("driver", "case"),
    ("method", "case"),
    ("ticker",),
    ("name",),
    ("title",),
    ("event",),
    ("factor",),
    ("case",),
    ("item",),
    ("period", "item"),
    ("id",),
]
MAX_ROWS = 300


# ------------------------------------------------------------------ pure helpers (tested)
def _id(rec: dict[str, Any], index: int) -> str:
    for keys in ID_KEYS:
        if all(rec.get(k) not in (None, "") for k in keys):
            return " · ".join(str(rec[k]) for k in keys)
    return f"#{index + 1}"


def flatten(value: Any, path: str = "") -> dict[str, Any]:
    """Path -> scalar. Lists of records are keyed by identity; lists of plain values by position."""
    out: dict[str, Any] = {}
    if isinstance(value, dict):
        if not value and path:
            out[path] = {}
        for k, v in value.items():
            out.update(flatten(v, f"{path} › {k}" if path else str(k)))
    elif isinstance(value, list):
        if value and all(isinstance(x, dict) for x in value):
            seen: dict[str, int] = {}
            for i, rec in enumerate(value):
                rid = _id(rec, i)
                seen[rid] = seen.get(rid, 0) + 1
                if seen[rid] > 1:
                    rid = f"{rid} ({seen[rid]})"
                out.update(flatten(rec, f"{path} › [{rid}]"))
        elif value and all(not isinstance(x, (dict, list)) for x in value):
            out[path] = "; ".join(str(x) for x in value)
        elif not value and path:
            out[path] = []
        else:
            for i, x in enumerate(value):
                out.update(flatten(x, f"{path} › [{i + 1}]"))
    else:
        out[path or "(value)"] = value
    return out


def _count(value: Any) -> int:
    return max(len(flatten(value)), 1)


def diff(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, Any]]:
    """Rows {path, kind: changed|added|removed, old, new, pct} from version a to version b.

    A top-level section that exists in only one version is one row ("whole section, N values"), not one
    row per value. Rows are ordered: changed, then added, then removed."""
    rows: list[dict[str, Any]] = []
    for key in [k for k in a if k not in b]:
        rows.append(
            {
                "path": key,
                "kind": "removed",
                "old": f"whole section ({_count(a[key])} values)",
                "new": None,
                "pct": None,
            }
        )
    for key in [k for k in b if k not in a]:
        rows.append(
            {
                "path": key,
                "kind": "added",
                "old": None,
                "new": f"whole section ({_count(b[key])} values)",
                "pct": None,
            }
        )
    common = [k for k in a if k in b]
    fa = flatten({k: a[k] for k in common})
    fb = flatten({k: b[k] for k in common})
    for path in list(dict.fromkeys([*fa, *fb])):
        if path in fa and path not in fb:
            rows.append({"path": path, "kind": "removed", "old": fa[path], "new": None, "pct": None})
        elif path in fb and path not in fa:
            rows.append({"path": path, "kind": "added", "old": None, "new": fb[path], "pct": None})
        elif fa[path] != fb[path]:
            old, new = fa[path], fb[path]
            pct = None
            if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (old, new)) and old:
                pct = new / old - 1
            rows.append({"path": path, "kind": "changed", "old": old, "new": new, "pct": pct})
    rows = _collapse(_collapse(rows, "removed", fb), "added", fa)
    order = {"changed": 0, "added": 1, "removed": 2}
    return sorted(rows, key=lambda r: order[r["kind"]])


SEP = " › "


def _prefixes(paths: Any) -> set[str]:
    out: set[str] = set()
    for p in paths:
        parts = p.split(SEP)
        out.update(SEP.join(parts[: i + 1]) for i in range(len(parts)))
    return out


def _collapse(rows: list[dict[str, Any]], kind: str, other: dict[str, Any]) -> list[dict[str, Any]]:
    """Fold rows of ``kind`` whose whole sub-section is absent on the other side into one row each."""
    present = _prefixes(other)
    groups: dict[str, list[dict[str, Any]]] = {}
    keep: list[dict[str, Any]] = []
    for r in rows:
        if r["kind"] != kind:
            keep.append(r)
            continue
        parts = r["path"].split(SEP)
        key = next(
            (
                SEP.join(parts[: i + 1])
                for i in range(len(parts) - 1)
                if SEP.join(parts[: i + 1]) not in present
            ),
            None,
        )
        if key is None:
            keep.append(r)
        else:
            groups.setdefault(key, []).append(r)
    for key, members in groups.items():
        if len(members) == 1:
            keep.append(members[0])
            continue
        if key.endswith("]"):  # one record (a row of a table): show its fields
            text = "; ".join(
                f"{m['path'].split(SEP)[-1]}: {_show(m['old'] if kind == 'removed' else m['new'])}"
                for m in members
            )
        else:
            text = f"whole section ({len(members)} values)"
        keep.append(
            {
                "path": key,
                "kind": kind,
                "old": text if kind == "removed" else None,
                "new": text if kind == "added" else None,
                "pct": None,
            }
        )
    return keep


def _show(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        return f"{v:,.4g}" if abs(v) < 1 else f"{v:,.2f}"
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)
    s = str(v)
    return s if len(s) <= 160 else s[:159] + "…"


def version_options(versions: list[Any]) -> list[dict[str, Any]]:
    out = []
    for v in versions:
        when = f"{v.created_at:%d %b %Y %H:%M}" if getattr(v, "created_at", None) else ""
        status = v.status.value if hasattr(v.status, "value") else str(v.status)
        out.append({"label": f"v{v.version} · {status} · {when}", "value": v.version})
    return out


def default_pair(versions: list[Any]) -> tuple[int | None, int | None]:
    """(older, newer): the latest version against the one before it."""
    nums = sorted(v.version for v in versions)
    if not nums:
        return None, None
    return (nums[-2] if len(nums) > 1 else nums[-1]), nums[-1]


# ------------------------------------------------------------------ layout
def section(stage: StageId) -> html.Div:
    return html.Div(
        [
            html.Div(
                [html.I(className="bi bi-arrow-left-right"), "Compare versions"], className="erw-form-title"
            ),
            html.Div(
                [
                    dbc.Select(id=pid("vd-a", stage), size="sm", placeholder="Older version"),
                    html.Span("→", className="erw-muted"),
                    dbc.Select(id=pid("vd-b", stage), size="sm", placeholder="Newer version"),
                ],
                className="d-flex gap-2 align-items-center mb-2",
            ),
            html.Div(id=pid("vd-out", stage)),
        ],
        className="erw-report-block mt-2",
    )


def diff_view(rows: list[dict[str, Any]], a: int, b: int) -> Any:
    if a == b:
        return html.Small("Pick two different versions.", className="erw-muted")
    if not rows:
        return html.Small(f"No differences between v{a} and v{b}.", className="erw-muted")
    counts = {k: sum(1 for r in rows if r["kind"] == k) for k in ("changed", "added", "removed")}
    shown = rows[:MAX_ROWS]
    body = [
        html.Tr(
            [
                html.Td(html.Span(r["kind"], className=f"erw-diff erw-diff-{r['kind']}")),
                html.Td(r["path"], className="erw-diff-path"),
                html.Td(_show(r["old"]), className="erw-diff-old"),
                html.Td(
                    [
                        _show(r["new"]),
                        html.Span(f" ({r['pct']:+.1%})", className="erw-muted")
                        if r["pct"] is not None
                        else None,
                    ],
                    className="erw-diff-new",
                ),
            ]
        )
        for r in shown
    ]
    return html.Div(
        [
            html.Div(
                f"v{a} → v{b}: {counts['changed']} changed, {counts['added']} added, "
                f"{counts['removed']} removed"
                + (f" (first {MAX_ROWS} shown)" if len(rows) > MAX_ROWS else ""),
                className="fw-semibold mb-2",
            ),
            html.Div(
                html.Table(
                    [
                        html.Thead(
                            html.Tr([html.Th(""), html.Th("Field"), html.Th(f"v{a}"), html.Th(f"v{b}")])
                        ),
                        html.Tbody(body),
                    ],
                    className="table table-sm erw-diff-table",
                ),
                className="table-responsive erw-diff-wrap",
            ),
        ]
    )


# ------------------------------------------------------------------ callbacks
def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    from app.services import workflow  # late import: keeps this module importable without a database

    @app.callback(
        Output(pid("vd-a", MATCH), "options"),
        Output(pid("vd-b", MATCH), "options"),
        Output(pid("vd-a", MATCH), "value"),
        Output(pid("vd-b", MATCH), "value"),
        Input(pid("history", MATCH), "children"),
        State("research-run", "value"),
        State(pid("history", MATCH), "id"),
    )
    def _versions(_history, run_id, comp_id):  # type: ignore[no-untyped-def]
        if not run_id:
            return [], [], None, None
        versions = workflow().history(run_id, StageId(comp_id["stage"]))
        opts = version_options(sorted(versions, key=lambda v: v.version, reverse=True))
        a, b = default_pair(versions)
        return opts, opts, a, b

    @app.callback(
        Output(pid("vd-out", MATCH), "children"),
        Input(pid("vd-a", MATCH), "value"),
        Input(pid("vd-b", MATCH), "value"),
        State("research-run", "value"),
        State(pid("vd-out", MATCH), "id"),
    )
    def _diff(a, b, run_id, comp_id):  # type: ignore[no-untyped-def]
        if not run_id or a is None or b is None:
            return html.Small("No versions yet: create a draft first.", className="erw-muted")
        a, b = int(a), int(b)
        versions = {v.version: v for v in workflow().history(run_id, StageId(comp_id["stage"]))}
        if a not in versions or b not in versions:
            return html.Small("Version not found.", className="erw-muted")
        return diff_view(diff(versions[a].payload, versions[b].payload), a, b)
