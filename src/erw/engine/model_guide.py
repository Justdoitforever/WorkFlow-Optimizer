"""The model guide for a run: how this company's industry is normally modelled and valued, and what the
run already has of it.

The industry library holds one guide per industry (``industry_model_guides.json``, read through
:func:`erw.ingest.industry_library.model_guide`): the build, what it needs, the metrics to watch, the
valuation methods and what misleads. :func:`resolve` turns it into what the pages show for one run:

* which industry, and how it was recognised (the Stage 2 industry, else the SEC SIC code). When neither is
  known the guide says so and names no industry: "could not tell" is never turned into "general company";
* for each figure the build needs, whether Stage 3 has it (and from which line) or where the company
  publishes it, so the analyst knows what to add;
* whether the industry build can start, and which build the forecast is using now;
* the valuation methods as practitioners use them, with the ones the workbench does not compute said so.

Pure: no I/O. Nothing here names a company or an industry; all of that is data.
"""

from __future__ import annotations

from typing import Any

from erw.engine import driver_tree as dt
from erw.engine import methods as mt

UNKNOWN = (
    "The industry is not known yet: no SEC SIC code was read for this company and Stage 2 has not set an "
    "industry. No industry build is suggested until one of them is there."
)


def module_of(business: dict[str, Any] | None, sic_text: str = "") -> tuple[str, str]:
    """(industry module id, how it was recognised); ("", why not) when nothing says which industry."""
    from erw.ingest import industry_library as il

    business = business or {}
    pack = str(business.get("industry_pack_id") or "")
    if pack:
        return pack, "the industry set in Stage 2"
    sic = str(
        (business.get("business_map") or {}).get("industry_sic") or business.get("industry_sic") or sic_text
    )
    code = mt.sic_code(sic)
    if not code:
        return "", UNKNOWN
    m = il.module_for_sic(code)
    if m is None:
        return il.GENERIC_ID, f"SEC SIC code {sic.strip()}, which no industry of the library covers"
    return m.id, f"SEC SIC code {sic.strip()}"


def _lines(facts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Stage 3's approved lines: key -> {label, years (fiscal years with a value), units}."""
    from erw.engine.history import fy_label, history_table

    t = history_table(facts)
    units: dict[str, set[str]] = {}
    for f in facts:
        units.setdefault(str(f.get("line_item") or ""), set()).add(str(f.get("unit") or "").lower())
    out: dict[str, dict[str, Any]] = {}
    for k in dict.fromkeys([*t.lines, *t.flows, *t.stocks]):
        vals = t.flows.get(k) or t.stocks.get(k) or {}
        if not vals:
            continue
        label = str((t.lines.get(k) or {}).get("label") or k)
        if label == k and k.startswith("co.balance."):
            label = k.rsplit(".", 1)[-1]
        years = sorted({fy_label(e) for e in vals if e in t.fy_ends})
        if years:
            out[k] = {"label": label, "years": years, "units": units.get(k) or set()}
    return out


def _have(need: dict[str, Any], lines: dict[str, dict[str, Any]], segments: int) -> dict[str, Any] | None:
    """The Stage 3 line that gives a needed figure ({label, years}), or None."""
    from erw.ingest import kpi_vocab as kv

    kind, measure = str(need.get("kind") or ""), str(need.get("measure") or "")
    if kind == "components":
        return {"label": f"{segments} revenue lines", "years": []} if segments >= 2 else None
    for key, ln in lines.items():
        label = str(ln["label"])
        if key.startswith("co.segments.") and not key.startswith("co.segments.filed."):
            continue  # revenue by segment is not an operating measure
        if key.startswith("co.balance.") and kind not in dt.STATEMENT_KINDS:
            continue
        if kind and dt.classify_kpi(label) == kind:
            return {"label": label, "years": ln["years"]}
        if not kind and measure and kv.canonical(label) == measure:
            return {"label": label, "years": ln["years"]}
    return None


def active_build(forecast: dict[str, Any] | None) -> dict[str, str]:
    """The build the forecast uses now: {pattern, label} for the company's revenue trees, or the template."""
    sched = (forecast or {}).get("schedules") or {}
    base = sched.get("base") or {}
    template = str(base.get("template") or "")
    if template:
        return {"pattern": "", "label": f"the {template} forecast template", "template": template}
    used = [t for t in dt.trees_of(sched) if t.get("active", True)]
    if not used:
        return {}
    labels = list(
        dict.fromkeys(dt.PATTERNS.get(str(t.get("pattern")), dt.PATTERNS["growth"]).label for t in used)
    )
    return {"pattern": str(used[0].get("pattern") or ""), "label": ", ".join(labels), "template": ""}


def resolve(
    business: dict[str, Any] | None,
    facts: list[dict[str, Any]] | None,
    forecast: dict[str, Any] | None = None,
    sic_text: str = "",
) -> dict[str, Any]:
    """The guide for one run (see the module docstring). ``facts``: Stage 3's rows; None when Stage 3 has
    not been read (then no figure is marked present or missing: the page says Stage 3 is not there yet)."""
    module, how = module_of(business, sic_text)
    return for_module(module, how, facts, forecast)


def for_module(
    module: str,
    how: str,
    facts: list[dict[str, Any]] | None = None,
    forecast: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The guide of one industry module, recognised ``how`` (see :func:`resolve`)."""
    from erw.ingest import industry_library as il

    if not module:
        return {"known": False, "module": "", "label": "", "how": how or UNKNOWN, "generic": True}
    guide = il.model_guide(module)
    label = il.labels().get(module, module)
    out: dict[str, Any] = {
        **guide,
        "known": True,
        "label": label,
        "how": how,
        "stage3": facts is not None,
    }
    lines = _lines(facts) if facts else {}
    base = ((forecast or {}).get("schedules") or {}).get("base") or {}
    segments = len([s for s in base.get("segments") or [] if s.get("line_id")])
    needs = []
    for n in guide.get("needs") or []:
        got = _have(n, lines, segments) if facts is not None else None
        needs.append({**n, "have": got is not None, "line": (got or {}).get("label", "")})
    out["needs"] = needs
    required = [n for n in needs if n.get("required")]
    out["missing"] = [n for n in required if not n["have"]] if facts is not None else []
    out["ready"] = bool(required) and not out["missing"] and facts is not None
    build = dict(guide.get("build") or {})
    build["patterns"] = [p for p in build.get("patterns") or [] if p in dt.PATTERNS]
    build["pattern_labels"] = [dt.PATTERNS[p].label for p in build["patterns"]]
    out["build"] = build
    out["active"] = active_build(forecast)
    val = dict(guide.get("valuation") or {})
    out["valuation"] = {
        **val,
        "primary": _method(str(val.get("primary") or "")),
        "cross": [m for m in (_method(str(k)) for k in val.get("cross") or []) if m],
        "excluded": [
            {**_method(str(e.get("method"))), "why": str(e.get("why") or "")}  # type: ignore[dict-item]
            for e in val.get("excluded") or []
            if str(e.get("method")) in mt.METHODS
        ],
    }
    return out


def _method(key: str) -> dict[str, str] | None:
    return {"method": key, "label": mt.METHODS[key][0]} if key in mt.METHODS else None


def build_note(guide: dict[str, Any]) -> str:
    """One paragraph for the Stage 4 agent's notes: the industry's build and whether it can start."""
    if not guide.get("known"):
        return str(guide.get("how") or "")
    if guide.get("template"):
        return ""
    build = guide.get("build") or {}
    if guide.get("generic") or not build.get("patterns"):
        return (
            f"{guide.get('label') or 'This industry'}: no industry build exists yet, so the general build is "
            "used (see the model guide for what that leaves out)."
        )
    head = f"{guide['label']}: the industry build is {build.get('label')}."
    missing = guide.get("missing") or []
    if missing:
        return (
            f"{head} It cannot start yet: Stage 3 has no "
            + "; no ".join(f"{n['label']} ({n['where']})" for n in missing)
            + ". Until then the general build is used."
        )
    optional = [
        str(n.get("label"))
        for n in guide.get("needs") or []
        if guide.get("stage3") and not n.get("required") and not n.get("have")
    ]
    if optional and not [n for n in guide.get("needs") or [] if n.get("required")]:
        # a build with no required line still starts; what it would use and Stage 3 lacks is named
        return f"{head} It runs on what Stage 3 holds; not in Stage 3: " + "; ".join(optional) + "."
    return f"{head} Stage 3 has what it needs."


__all__ = ["UNKNOWN", "active_build", "build_note", "for_module", "module_of", "resolve"]
