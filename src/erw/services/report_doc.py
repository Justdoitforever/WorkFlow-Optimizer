"""Stage 6 report editor logic (blueprint 2.2 F, 6.2). Pure functions on the Stage 6 payload (dicts).

* Sections: the report is edited as a title plus sections (``sections`` in the payload). Older payloads
  only have ``report_doc``; :func:`ensure_sections` splits it into sections once (on "## " headings, else
  on paragraphs that open with a bold lead such as ``**View.**``). :func:`assemble` rebuilds
  ``report_doc`` from the sections so every reader of ``report_doc`` (Coverage, exports) keeps working.
* Claims: a claim tags an exact sentence of a section (``claim.section_id`` + ``claim.text``).
  :func:`highlight` marks tagged sentences for the preview; :func:`unanchored_claims` lists tagged text
  that no longer appears in its section.
* Checks: :func:`editor_checks` lists what blocks approval or needs a look: unsupported claims, unanswered
  key questions, numbers in the text that do not match the approved valuation, missing disclaimer, decision
  scorecard result.
* Insert helpers: Markdown tables built only from approved Stage 3-5 outputs, each returned with the
  claims that tag its numbers.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from erw.domain.models import ClaimType, StageId
from erw.domain.stages import STAGES
from erw.services import scorecard as sc

DEFAULT_SECTIONS = [
    "Summary & view",
    "Key questions",
    "Thesis",
    "Valuation",
    "Earnings quality",
    "Risks & thesis breaks",
    "Catalysts",
    "Pre-mortem",
]
CLAIM_TYPES = [c.value for c in ClaimType]
REF_STAGES = {
    "stage3:history": "Stage 3 history (approved)",
    "stage4:forecast": "Stage 4 forecast (approved)",
    "stage5:valuation": "Stage 5 valuation (approved)",
    "stage2:business": "Stage 2 business (approved)",
    "stage1:brief": "Stage 1 brief (approved)",
}


def new_id() -> str:
    return f"sec_{uuid4().hex[:8]}"


# ------------------------------------------------------------------ sections <-> report_doc
_BOLD_LEAD = re.compile(r"^\*\*(?P<title>[^*\n]{2,60}?)[.:]?\*\*\s*(?P<rest>.*)", re.S)


def split_report_doc(doc: str) -> tuple[str, list[dict[str, str]]]:
    """(title, sections) from a Markdown report. Headings "## X" start sections; otherwise paragraphs
    that open with a bold lead ("**Risks.** ...") do. Text before the first section is "Summary"."""
    lines = (doc or "").strip().splitlines()
    title = ""
    if lines and lines[0].startswith("# "):
        title = lines[0][2:].strip()
        lines = lines[1:]
    body = "\n".join(lines).strip()
    if not body:
        return title, []
    sections: list[dict[str, str]] = []
    if re.search(r"^## ", body, re.M):
        current: dict[str, str] | None = None
        intro: list[str] = []
        for line in body.splitlines():
            if line.startswith("## "):
                current = {"id": new_id(), "title": line[3:].strip(), "body": ""}
                sections.append(current)
            elif current is None:
                intro.append(line)
            else:
                current["body"] += line + "\n"
        if "\n".join(intro).strip():
            sections.insert(0, {"id": new_id(), "title": "Summary", "body": "\n".join(intro).strip()})
    else:
        current = None
        for para in re.split(r"\n\s*\n", body):
            m = _BOLD_LEAD.match(para.strip())
            if m:
                current = {"id": new_id(), "title": m["title"].strip().rstrip("."), "body": m["rest"].strip()}
                sections.append(current)
            elif current is None:
                current = {"id": new_id(), "title": "Summary", "body": para.strip()}
                sections.append(current)
            else:
                current["body"] = (current["body"] + "\n\n" + para.strip()).strip()
    for i, s in enumerate(sections, start=1):
        s["body"] = s["body"].strip()
        s["id"] = f"s{i}"  # stable ids: the same report_doc always splits into the same ids
    return title, sections


def ensure_sections(
    view: dict[str, Any], company: str = "", titles: list[str] | None = None
) -> dict[str, Any]:
    """Payload with ``sections`` (and ``report_title``) filled: split from ``report_doc`` for older
    payloads, or the default outline for an empty report: ``titles`` (the framing template's
    sections, erw.domain.stages.stage6_templates) or DEFAULT_SECTIONS. Returns a new dict."""
    out = dict(view or {})
    if out.get("sections"):
        return out
    title, sections = split_report_doc(out.get("report_doc") or "")
    if not sections:
        outline = titles or DEFAULT_SECTIONS
        sections = [{"id": f"s{i}", "title": t, "body": ""} for i, t in enumerate(outline, start=1)]
    out["sections"] = sections
    out["report_title"] = (
        out.get("report_title") or title or (f"{company}: research report" if company else "")
    )
    return out


def assemble(view: dict[str, Any]) -> str:
    """``report_doc`` Markdown from the title and sections (empty sections are left out). Exhibit
    references (``[[ex_..]]``) read "Exhibit N" and each exhibit leaves a numbered title line under its
    section; the charts themselves are drawn by the report view and the PDF / Markdown exports."""
    from erw.exhibits import report as exr  # late: exhibits import plotly

    nums = exr.numbers(view)
    parts = []
    if (view.get("report_title") or "").strip():
        parts.append(f"# {view['report_title'].strip()}")
    for s in view.get("sections") or []:
        body = exr.resolve_refs((s.get("body") or "").strip(), nums)
        lines = [
            f"*Exhibit {n}: {(e.get('title') or '').strip() or exr.chart_name(e)}*"
            for n, e in exr.in_section(view, str(s.get("id")))
        ]
        if body or lines:
            parts.append("\n\n".join([f"## {s.get('title', '').strip()}", *([body] if body else []), *lines]))
    return "\n\n".join(parts).strip() + ("\n" if parts else "")


def with_doc(view: dict[str, Any]) -> dict[str, Any]:
    """Payload with ``report_doc`` rebuilt from the sections (only when there are sections)."""
    out = dict(view)
    if out.get("sections"):
        out["report_doc"] = assemble(out)
    return out


def move_section(view: dict[str, Any], sid: str, delta: int) -> dict[str, Any]:
    out = dict(view)
    secs = list(out.get("sections") or [])
    idx = next((i for i, s in enumerate(secs) if s.get("id") == sid), None)
    if idx is None:
        return out
    j = max(0, min(len(secs) - 1, idx + delta))
    secs.insert(j, secs.pop(idx))
    out["sections"] = secs
    return with_doc(out)


def remove_section(view: dict[str, Any], sid: str) -> dict[str, Any]:
    out = dict(view)
    out["sections"] = [s for s in out.get("sections") or [] if s.get("id") != sid]
    out["claims"] = [c for c in out.get("claims") or [] if c.get("section_id") != sid]
    out["exhibits"] = [e for e in out.get("exhibits") or [] if e.get("section_id") != sid]
    return with_doc(out)


def add_section(view: dict[str, Any], title: str, body: str = "") -> tuple[dict[str, Any], str]:
    out = dict(view)
    sid = new_id()
    out["sections"] = [
        *(out.get("sections") or []),
        {"id": sid, "title": title.strip() or "New section", "body": body},
    ]
    return with_doc(out), sid


def _key(title: str) -> str:
    return " ".join(str(title).lower().replace("&", "and").split())


def merge_drafts(view: dict[str, Any]) -> dict[str, Any]:
    """Apply accepted drafted sections (``draft_sections``, written by the Stage 6 drafting engine
    through the proposal flow) to the report and return the new payload without ``draft_sections``.

    A draft is ``{id, title, body, _after: [titles before it in the outline], _claims: [...]}``. It fills
    the section with the same title when that section has no real text (placeholders do not count), is
    added below the existing text otherwise, and is inserted after the last section of ``after`` that
    the report has when the report has no such section (with the draft's ``id`` when it is free, so
    exhibits proposed for that section land in it). Its claims (one per drafted sentence, with claim
    type and evidence) join ``claims`` tied to the section. A draft with ``_replace`` ([[old sentence, new
    sentence], ...]) is a redraft: it replaces those sentences where they still stand and adds nothing."""
    from erw.domain.stages.stage6_templates import substantive

    out = dict(view)
    drafts = [d for d in out.pop("draft_sections", None) or [] if isinstance(d, dict)]
    if not drafts:
        return out
    secs = [dict(s) for s in out.get("sections") or [] if isinstance(s, dict)]
    if not secs and (out.get("report_doc") or "").strip():
        title, secs = split_report_doc(out["report_doc"])
        out["report_title"] = out.get("report_title") or title
    claims = list(out.get("claims") or [])
    for d in drafts:
        title = str(d.get("title") or "").strip() or "Draft"
        text = str(d.get("body") or "").strip()
        if not text:
            continue
        sec = next((s for s in secs if _key(s.get("title", "")) == _key(title)), None)
        pairs = [p for p in d.get("_replace") or [] if isinstance(p, (list, tuple)) and len(p) == 2]
        if pairs:
            # a redraft of stale sentences (erw.services.report_draft.stale): only a sentence that still
            # stands in the text word for word is replaced; the rest of the section is not touched
            if sec is None:
                continue
            fresh = [c for c in d.get("_claims") or [] if isinstance(c, dict) and c.get("text")]
            for old_text, new_text in pairs:
                old_text, new_text = str(old_text), str(new_text)
                if not old_text or str(sec.get("body") or "").count(old_text) != 1:
                    continue  # the analyst changed it since the redraft was proposed: leave it
                sec["body"] = str(sec["body"]).replace(old_text, new_text)
                # the claims of the replaced text give way to those of the new text, in their place
                was = [
                    i
                    for i, c in enumerate(claims)
                    if isinstance(c, dict)
                    and c.get("section_id") == sec["id"]
                    and str(c.get("text") or "").strip()
                    and str(c["text"]).strip() in old_text
                ]
                now = [{**c, "section_id": sec["id"]} for c in fresh if str(c["text"]).strip() in new_text]
                if len(was) == 1 and len(now) == 1:
                    now = [{**claims[was[0]], **now[0]}]
                elif was and not now:
                    now = [{**claims[was[0]], "text": new_text}]
                at = was[0] if was else len(claims)
                claims = [c for i, c in enumerate(claims) if i not in was]
                claims[at:at] = now
            continue
        if sec is None:
            taken = {s.get("id") for s in secs}
            sid = str(d.get("id") or "")
            sid = sid if sid and sid not in taken else new_id()
            sec = {"id": sid, "title": title, "body": text}
            after = {_key(t) for t in d.get("_after") or d.get("after") or []}
            idx = max((i + 1 for i, s in enumerate(secs) if _key(s.get("title", "")) in after), default=None)
            secs.insert(idx if idx is not None else (0 if not after else len(secs)), sec)
        elif substantive(str(sec.get("body") or "")):
            sec["body"] = str(sec["body"]).rstrip() + "\n\n" + text
        else:
            sec["body"] = text
        for c in d.get("_claims") or []:
            if isinstance(c, dict) and str(c.get("text") or "").strip():
                claims.append({**c, "section_id": sec["id"]})
    out["sections"] = secs
    out["claims"] = claims
    return with_doc(out)


def section_by_title(view: dict[str, Any], title: str) -> dict[str, Any] | None:
    t = title.lower()
    return next((s for s in view.get("sections") or [] if str(s.get("title", "")).lower() == t), None)


def append_to_section(view: dict[str, Any], title: str, text: str) -> tuple[dict[str, Any], str]:
    """Append ``text`` to the section titled ``title`` (created at the end if missing)."""
    out = dict(view)
    secs = [dict(s) for s in out.get("sections") or []]
    target = next((s for s in secs if str(s.get("title", "")).lower() == title.lower()), None)
    if target is None:
        out["sections"] = secs
        return add_section(out, title, text)
    target["body"] = ((target.get("body") or "").rstrip() + "\n\n" + text).strip()
    out["sections"] = secs
    return with_doc(out), str(target["id"])


# ------------------------------------------------------------------ claims
def tag_claim(
    view: dict[str, Any], section_id: str, text: str, claim_type: str, refs: list[str]
) -> tuple[dict[str, Any], str]:
    """Add a claim tagging ``text`` in a section. Returns (payload, error message or "")."""
    text = " ".join((text or "").split())
    if not text:
        return view, "Paste the sentence to tag."
    sec = next((s for s in view.get("sections") or [] if s.get("id") == section_id), None)
    if sec is None:
        return view, "Pick the section the sentence is in."
    if text not in " ".join((sec.get("body") or "").split()):
        return view, "That exact text is not in the section; copy it from the section text."
    if claim_type not in CLAIM_TYPES:
        claim_type = ClaimType.AI_GENERATED.value
    out = dict(view)
    out["claims"] = [
        *(out.get("claims") or []),
        {
            "text": text,
            "claim_type": claim_type,
            "evidence_ids": [r for r in refs if r.startswith("http")],
            "object_refs": [r for r in refs if not r.startswith("http")],
            "section_id": section_id,
        },
    ]
    return out, ""


def unanchored_claims(view: dict[str, Any]) -> list[int]:
    """Indexes of claims tied to a section whose text no longer contains the claim."""
    bodies = {s.get("id"): " ".join((s.get("body") or "").split()) for s in view.get("sections") or []}
    out = []
    for i, c in enumerate(view.get("claims") or []):
        sid = c.get("section_id") or ""
        if sid and " ".join(str(c.get("text", "")).split()) not in bodies.get(sid, ""):
            out.append(i)
    return out


def highlight(body: str, claims: list[dict[str, Any]]) -> str:
    """Section Markdown with tagged sentences wrapped in ``<mark class="erw-hl erw-hl-<type>">``. The
    body is HTML-escaped first so only these marks are HTML (render with dangerously_allow_html)."""
    text = html.escape(body or "", quote=False)
    for c in sorted(claims, key=lambda c: -len(str(c.get("text", "")))):
        t = html.escape(" ".join(str(c.get("text", "")).split()), quote=False)
        if not t:
            continue
        ct = str(c.get("claim_type") or "ai_generated")
        pattern = r"\s+".join(re.escape(w) for w in t.split())
        open_tag = f'<mark class="erw-hl erw-hl-{ct}" title="{ct.replace("_", " ")}">'
        m = re.search(pattern, text)
        if m and "<mark" not in text[max(0, m.start() - 60) : m.start()]:
            text = text[: m.start()] + open_tag + m.group(0) + "</mark>" + text[m.end() :]
    return text


# ------------------------------------------------------------------ evidence options
_URL = re.compile(r"https?://[^\s\"'<>)\]]+")


def evidence_options(inherited: dict[str, Any]) -> list[dict[str, str]]:
    """Evidence choices: the approved upstream stage outputs, then every source URL they cite."""
    opts = [
        {"label": label, "value": ref} for ref, label in REF_STAGES.items() if ref.split(":")[1] in inherited
    ]
    seen: set[str] = set()
    text = repr(inherited)
    for url in _URL.findall(text):
        url = url.rstrip(".,;'\\")
        if url not in seen:
            seen.add(url)
            short = url.split("//", 1)[-1]
            opts.append({"label": short if len(short) < 70 else short[:67] + "…", "value": url})
    return opts


# ------------------------------------------------------------------ number check
_MONEY = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)(?!\s?[BbMmKkTt%])")
_KEYWORDS = re.compile(r"\b(value|target|price|fair|worth|per share)\b", re.I)


def approved_values(valuation: dict[str, Any], forecast: dict[str, Any], view: dict[str, Any]) -> list[float]:
    vals: list[float] = []
    for v in (
        sc.share_price(valuation),
        sc.weighted_value(valuation, forecast),
        *(sc.case_value(valuation, c) for c in ("base", "upside", "downside")),
    ):
        if v is not None:
            vals.append(float(v))
    for row in valuation.get("football_field") or []:
        if isinstance(row, dict):
            for k in ("low", "high", "blended"):
                if isinstance(row.get(k), (int, float)):
                    vals.append(float(row[k]))
    for m in valuation.get("methods") or []:
        if isinstance(m, dict) and isinstance(m.get("value_per_share"), (int, float)):
            vals.append(float(m["value_per_share"]))
    if isinstance(view.get("price_target"), (int, float)):
        vals.append(float(view["price_target"]))
    for x in view.get("fair_value_range") or []:
        if isinstance(x, (int, float)):
            vals.append(float(x))
    return vals


def number_mismatches(
    view: dict[str, Any], valuation: dict[str, Any], forecast: dict[str, Any]
) -> list[tuple[str, float]]:
    """Per-share dollar amounts in sentences about value / target / price that match no approved
    valuation figure (within 1% or $0.50). Returns (section title, amount)."""
    known = approved_values(valuation, forecast, view)
    if not known:
        return []
    out = []
    for s in view.get("sections") or []:
        for sentence in re.split(r"(?<=[.!?])\s+|\n", s.get("body") or ""):
            if not _KEYWORDS.search(sentence):
                continue
            for m in _MONEY.finditer(sentence):
                amount = float(m.group(1).replace(",", ""))
                if amount < 1:
                    continue
                if not any(abs(amount - k) <= max(0.5, 0.01 * k) for k in known):
                    out.append((str(s.get("title", "")), amount))
    return out


# ------------------------------------------------------------------ checks
@dataclass
class Check:
    level: str  # "block" | "warn" | "ok" | "info"
    text: str
    target: str = ""  # section id / "claims" / "questions" / "fields"


@dataclass
class EditorChecks:
    items: list[Check] = field(default_factory=list)

    @property
    def blocking(self) -> list[Check]:
        return [c for c in self.items if c.level == "block"]


def editor_checks(view: dict[str, Any], inherited: dict[str, Any]) -> EditorChecks:
    """Everything the checks panel shows. "block" items are exactly the Stage 6 approval issues."""
    spec = STAGES[StageId.VIEW]
    out = EditorChecks()
    issues = list(spec.approval_issues(view))
    ctx_fn = getattr(spec, "context_issues", None)
    if ctx_fn is not None:
        try:
            model = spec.parse(view)
            issues += list(ctx_fn(model, inherited))
        except Exception:  # noqa: BLE001 - invalid payload is already reported by approval_issues
            pass
    for text in issues:
        target = "claims" if "claim" in text else "questions" if "question" in text else "fields"
        out.items.append(Check("block", text, target))
    claims = view.get("claims") or []
    for i in unanchored_claims(view):
        out.items.append(
            Check(
                "warn",
                f"Claim {i + 1} text is no longer in its section: '{str(claims[i].get('text', ''))[:50]}'",
                "claims",
            )
        )
    from erw.exhibits import catalog as excat
    from erw.exhibits import report as exr

    for title, tag in exr.broken_refs(view):
        out.items.append(
            Check("warn", f"{tag} in '{title}' refers to an exhibit that is not in the report", "sections")
        )
    for n, e in exr.ordered(view):
        if excat.get(str(e.get("chart"))) is None:
            out.items.append(
                Check("warn", f"Exhibit {n} has an unknown chart type '{e.get('chart')}'", "exhibits")
            )
    for n, _e in exr.orphans(view):
        out.items.append(
            Check("warn", f"Exhibit {n} is not in any section: pick a section for it", "exhibits")
        )
    valuation = inherited.get(StageId.VALUATION.key) or {}
    forecast = inherited.get(StageId.FORECAST.key) or {}
    # numbers against the model: errors are among the approval issues above (erw.services.report_checks,
    # through the stage's approval rule); warnings and unverified numbers are on the editor's Checks tab
    changed = (view.get("figures") or {}).get("changes") or []
    if changed:
        n, one = len(changed), len(changed) == 1
        text = f"{n} figure{'' if one else 's'} updated from the approved stages: see the Checks tab"
        out.items.append(Check("warn", text, "fields"))
    brief = inherited.get(StageId.BRIEF.key) or {}
    rules = brief.get("decision_rules") or []
    if rules:
        results = sc.evaluate(rules, valuation, forecast)
        out.items.append(Check("info", "Scorecard: " + sc.summary(results), "fields"))
    untagged = [
        s
        for s in view.get("sections") or []
        if (s.get("body") or "").strip() and not any(c.get("section_id") == s.get("id") for c in claims)
    ]
    if untagged:
        names = ", ".join(str(s.get("title", "")) for s in untagged[:4])
        out.items.append(Check("info", f"No tagged claims yet in: {names}", "sections"))
    if not out.items or not out.blocking:
        out.items.insert(0, Check("ok", "Nothing blocks approval.", ""))
    return out


# ------------------------------------------------------------------ insert helpers
def _money(v: float | None) -> str:
    return f"${v:,.2f}" if v is not None else "-"


def valuation_table(inherited: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Markdown table of value per case, weighted value and price, with its claims ("" if no data)."""
    val = inherited.get(StageId.VALUATION.key) or {}
    fc = inherited.get(StageId.FORECAST.key) or {}
    weights = {str(k).lower(): v for k, v in (fc.get("case_weights") or {}).items()}
    rows = []
    for case in ("base", "upside", "downside"):
        v = sc.case_value(val, case)
        if v is not None:
            w = weights.get(case)
            rows.append(
                f"| {case.title()} | {f'{w:.0%}' if isinstance(w, (int, float)) else '-'} | {_money(v)} |"
            )
    if not rows:
        return "", []
    weighted, price = sc.weighted_value(val, fc), sc.share_price(val)
    lines = ["| Case | Weight | Value per share |", "|---|---|---|", *rows]
    if weighted is not None:
        lines.append(f"| **Probability-weighted** | 100% | **{_money(weighted)}** |")
    text = "\n".join(lines)
    claims = []
    if weighted is not None and price:
        sentence = (
            f"Probability-weighted value is {_money(weighted)} per share vs a {_money(price)} price "
            f"({weighted / price - 1:+.0%})."
        )
        text += "\n\n" + sentence
        claims.append(
            {
                "text": sentence,
                "claim_type": ClaimType.ANALYST_ASSUMPTION.value,
                "object_refs": ["stage5:valuation"],
                "evidence_ids": [],
            }
        )
    return text, claims


def scenario_table(inherited: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Revenue and operating income by case for the forecast years, from the approved forecast."""
    fc = inherited.get(StageId.FORECAST.key) or {}
    stmts = fc.get("statements") or {}
    if not isinstance(stmts, dict) or not stmts:
        return "", []
    lines: list[str] = []
    years: list[str] = []
    for case, by_year in stmts.items():
        if not isinstance(by_year, dict):
            continue
        rows = {y: r for y, r in by_year.items() if isinstance(r, dict)}
        if not rows:
            continue
        if not years:
            years = list(rows)[:6]
            lines = ["| Case | Item | " + " | ".join(years) + " |", "|---|---|" + "---|" * len(years)]
        for item in ("revenue", "ebit", "operating_income", "fcf"):
            if any(item in rows.get(y, {}) for y in years):
                vals = [rows.get(y, {}).get(item) for y in years]
                cells = [f"{v:,.0f}" if isinstance(v, (int, float)) else "-" for v in vals]
                lines.append(
                    f"| {case.title()} | {item.replace('_', ' ')} ($m) | " + " | ".join(cells) + " |"
                )
    if len(lines) <= 2:
        return "", []
    weights = fc.get("case_weights") or {}
    text = "\n".join(lines)
    claims = []
    if weights:
        parts = ", ".join(f"{k} {v:.0%}" for k, v in weights.items() if isinstance(v, (int, float)))
        sentence = f"Forecast case weights are {parts}."
        text += "\n\n" + sentence
        claims.append(
            {
                "text": sentence,
                "claim_type": ClaimType.ANALYST_ASSUMPTION.value,
                "object_refs": ["stage4:forecast"],
                "evidence_ids": [],
            }
        )
    return text, claims


def key_financials(inherited: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Last three fiscal years of headline reported numbers from approved Stage 3 facts."""
    hist = inherited.get(StageId.HISTORY.key) or {}
    facts = [
        f
        for f in hist.get("facts") or []
        if isinstance(f, dict) and f.get("status", "approved") == "approved"
    ]
    items = ["Revenue", "Gross profit", "Operating income", "Net income", "Cash from operations"]
    annual = sorted(
        {str(f.get("period")) for f in facts if re.fullmatch(r"FY\d{2,4}", str(f.get("period", "")))}
    )[-3:]
    if not annual:
        return "", []
    table = {(str(f.get("line_item")), str(f.get("period"))): f for f in facts}
    lines = ["| $ millions | " + " | ".join(annual) + " |", "|---|" + "---|" * len(annual)]
    for item in items:
        cells = []
        for p in annual:
            f = table.get((item, p))
            v = f.get("value") if f else None
            scale = (f or {}).get("scale") or 1
            if isinstance(v, (int, float)) and scale and scale != 1_000_000:
                v = v * scale / 1_000_000
            cells.append(f"{v:,.0f}" if isinstance(v, (int, float)) else "-")
        if any(c != "-" for c in cells):
            lines.append(f"| {item} | " + " | ".join(cells) + " |")
    if len(lines) <= 2:
        return "", []
    sources = sorted({str(table[(i, p)].get("source", "")) for i in items for p in annual if (i, p) in table})
    urls = sorted({u for s in sources for u in _URL.findall(s)})
    text = "\n".join(lines) + f"\n\nSource: approved Stage 3 history ({len(sources)} filing references)."
    rev = [table.get(("Revenue", p)) for p in annual]
    claims = []
    if all(r and isinstance(r.get("value"), (int, float)) for r in rev[-2:]) and len(annual) >= 2:
        a, b = rev[-2]["value"], rev[-1]["value"]  # type: ignore[index]
        sentence = f"Revenue grew {b / a - 1:+.0%} in {annual[-1]} (reported)."
        text += " " + sentence
        claims.append(
            {
                "text": sentence,
                "claim_type": ClaimType.REPORTED_FACT.value,
                "object_refs": ["stage3:history"],
                "evidence_ids": urls[:3],
            }
        )
    return text, claims


def insert_block(
    view: dict[str, Any], section_title: str, text: str, claims: list[dict[str, Any]]
) -> dict[str, Any]:
    """Append a helper's text to a section and add its claims tied to that section."""
    out, sid = append_to_section(view, section_title, text)
    out["claims"] = [*(out.get("claims") or []), *({**c, "section_id": sid} for c in claims if c.get("text"))]
    return out
