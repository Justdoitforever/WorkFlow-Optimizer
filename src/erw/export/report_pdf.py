"""Research report as PDF (Stage 6 editor and Coverage downloads).

Rendered with reportlab (BSD licence, pure Python, works on Windows/macOS/Linux). The Markdown subset
the editor produces is converted directly: ``#``/``##`` headings, paragraphs, ``**bold**`` and
``*italic*``, ``- `` bullet lists, pipe tables and links. Tagged claims are highlighted in their claim
colour, with a legend, so the PDF keeps the fact / judgment distinction. Built-in fonts use the
Windows-1252 character set; characters outside it are replaced with close equivalents.
"""

from __future__ import annotations

import html
import io
import re
from datetime import date
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from erw.services import report_doc as rd

NAVY = colors.HexColor("#0E1A2B")
MUTED = colors.HexColor("#64748B")
BORDER = colors.HexColor("#CBD5E1")
CLAIM_BG = {
    "reported_fact": "#E3F4EE",
    "guidance": "#E8EFFF",
    "consensus": "#F1E9FE",
    "analyst_assumption": "#FDF3E2",
    "analyst_judgment": "#FCE7F3",
    "ai_generated": "#EEF1F5",
}
CLAIM_NAMES = {
    "reported_fact": "Fact",
    "guidance": "Guidance",
    "consensus": "Consensus",
    "analyst_assumption": "Assumption",
    "analyst_judgment": "Judgment",
    "ai_generated": "AI draft",
}
_REPLACE = {"≥": ">=", "≤": "<=", "≈": "~", "→": "->", "×": "x", "−": "-", " ": " ", " ": " "}


def _safe(text: str) -> str:
    for a, b in _REPLACE.items():
        text = text.replace(a, b)
    return text.encode("cp1252", "replace").decode("cp1252").replace("?", "?")


def _inline(text: str, marks: list[tuple[str, str]] | None = None) -> str:
    """Markdown inline -> reportlab paragraph markup (escaped), with claim highlights."""
    out = html.escape(_safe(text), quote=False)
    for claim_text, ctype in marks or []:
        t = html.escape(_safe(" ".join(claim_text.split())), quote=False)
        pattern = r"\s+".join(re.escape(w) for w in t.split())
        m = re.search(pattern, out) if pattern else None
        if m:
            bg = CLAIM_BG.get(ctype, "#EEF1F5")
            out = out[: m.start()] + f'<span backColor="{bg}">{m.group(0)}</span>' + out[m.end() :]
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"<i>\1</i>", out)
    out = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r'<link href="\2" color="#1D4ED8">\1</link>', out)
    return out


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    body = ParagraphStyle(
        "body",
        parent=base["BodyText"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        alignment=TA_LEFT,
        spaceAfter=6,
    )
    return {
        "title": ParagraphStyle(
            "title",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=18,
            leading=22,
            textColor=NAVY,
            spaceAfter=4,
        ),
        "meta": ParagraphStyle("meta", parent=body, fontSize=8.5, textColor=MUTED, spaceAfter=10),
        "h2": ParagraphStyle(
            "h2",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=12.5,
            leading=16,
            textColor=NAVY,
            spaceBefore=10,
            spaceAfter=4,
        ),
        "body": body,
        "cell": ParagraphStyle("cell", parent=body, fontSize=8.5, leading=11, spaceAfter=0),
        "small": ParagraphStyle("small", parent=body, fontSize=8, leading=10, textColor=MUTED),
    }


def _table(rows: list[list[str]], st: dict[str, ParagraphStyle], widths: list[float] | None = None) -> Table:
    data = [[Paragraph(_inline(c), st["cell"]) for c in r] for r in rows]
    t = Table(data, hAlign="LEFT", repeatRows=1, colWidths=widths)
    t.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F3F5F8")),
                ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return t


def _blocks(md: str, st: dict[str, ParagraphStyle], marks: list[tuple[str, str]]) -> list[Any]:
    """Flowables for a Markdown body."""
    out: list[Any] = []
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            i += 1
            continue
        if line.lstrip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            if rows:
                width = max(len(r) for r in rows)
                out += [_table([r + [""] * (width - len(r)) for r in rows], st), Spacer(1, 6)]
            continue
        if re.match(r"^\s*[-*] ", line):
            items = []
            while i < len(lines) and re.match(r"^\s*[-*] ", lines[i]):
                items.append(
                    ListItem(Paragraph(_inline(re.sub(r"^\s*[-*] ", "", lines[i]), marks), st["body"]))
                )
                i += 1
            out.append(ListFlowable(items, bulletType="bullet", start="•", leftIndent=12))
            continue
        if line.startswith("## ") or line.startswith("### "):
            out.append(Paragraph(_inline(line.lstrip("#").strip()), st["h2"]))
            i += 1
            continue
        para = [line.strip()]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(r"^\s*([-*] |\||#)", lines[i]):
            para.append(lines[i].strip())
            i += 1
        out.append(Paragraph(_inline(" ".join(para), marks), st["body"]))
    return out


def report_pdf(view: dict[str, Any], company: str = "", ticker: str = "", meta: str = "") -> bytes:
    """PDF bytes for a Stage 6 payload (sections if present, else ``report_doc``)."""
    st = _styles()
    view = rd.ensure_sections(view, f"{company} ({ticker})" if company and ticker else company or ticker)
    claims = [c for c in view.get("claims") or [] if isinstance(c, dict)]
    flow: list[Any] = [
        Paragraph(_inline(view.get("report_title") or f"{company} research report"), st["title"])
    ]
    flow.append(
        Paragraph(_inline(meta or f"{company} ({ticker}) · generated {date.today():%d %b %Y}"), st["meta"])
    )
    facts = [
        ("View", view.get("rating_or_conviction") or "-"),
        (
            "Value / target",
            f"${view['price_target']:,.2f}" if isinstance(view.get("price_target"), (int, float)) else "-",
        ),
        (
            "Fair value range",
            " - ".join(
                f"${x:,.2f}" for x in view.get("fair_value_range") or [] if isinstance(x, (int, float))
            )
            or "-",
        ),
        ("Position", view.get("position_size") or "-"),
    ]
    flow += [_table([[k for k, _ in facts], [v for _, v in facts]], st), Spacer(1, 8)]
    if any(c.get("section_id") for c in claims):
        legend = " ".join(
            f'<span backColor="{bg}">&nbsp;{CLAIM_NAMES[k]}&nbsp;</span>' for k, bg in CLAIM_BG.items()
        )
        flow.append(Paragraph("Claim highlights: " + legend, st["small"]))
    for s in view.get("sections") or []:
        body = (s.get("body") or "").strip()
        if not body:
            continue
        marks = [
            (str(c.get("text", "")), str(c.get("claim_type", "")))
            for c in claims
            if c.get("section_id") == s.get("id")
        ]
        flow.append(Paragraph(_inline(s.get("title", "")), st["h2"]))
        flow += _blocks(body, st, marks)
    lists = [
        (
            "Catalysts",
            [
                f"{c.get('event', '')}{' (' + c['date'] + ')' if c.get('date') else ''}"
                for c in view.get("catalysts") or []
                if isinstance(c, dict)
            ],
        ),
        ("Risks", view.get("risks") or []),
        ("Thesis breaks", view.get("thesis_breaks") or []),
        ("KPIs to monitor", view.get("kpis_to_monitor") or []),
    ]
    for title, items in lists:
        if items:
            flow.append(Paragraph(title, st["h2"]))
            flow.append(
                ListFlowable(
                    [ListItem(Paragraph(_inline(str(x)), st["body"])) for x in items],
                    bulletType="bullet",
                    start="•",
                    leftIndent=12,
                )
            )
    answers = [a for a in view.get("key_question_answers") or [] if isinstance(a, dict) and a.get("answer")]
    if answers:
        flow.append(Paragraph("Key questions", st["h2"]))
        for a in answers:
            flow.append(Paragraph(f"<b>{_inline(a.get('question', ''))}</b>", st["body"]))
            flow.append(Paragraph(_inline(a.get("answer", "")), st["body"]))
    if claims:
        flow.append(Paragraph("Claims and evidence", st["h2"]))
        rows = [["Type", "Claim", "Evidence"]]
        for c in claims:
            refs = ", ".join([*(c.get("evidence_ids") or []), *(c.get("object_refs") or [])]) or "none"
            rows.append(
                [
                    CLAIM_NAMES.get(str(c.get("claim_type")), str(c.get("claim_type"))),
                    str(c.get("text", "")),
                    refs,
                ]
            )
        flow.append(_table(rows, st, [0.95 * inch, 3.4 * inch, 2.65 * inch]))
    flow += [Spacer(1, 12), Paragraph(_inline(view.get("disclaimer") or ""), st["small"])]

    buf = io.BytesIO()

    def _footer(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(0.75 * inch, 0.5 * inch, _safe(f"{company} ({ticker}) research report"))
        canvas.drawRightString(LETTER[0] - 0.75 * inch, 0.5 * inch, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        buf,
        pagesize=LETTER,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=0.7 * inch,
        bottomMargin=0.8 * inch,
        title=_safe(view.get("report_title") or "Research report"),
        author="Equity Research Workbench",
    )
    doc.build(flow, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()
