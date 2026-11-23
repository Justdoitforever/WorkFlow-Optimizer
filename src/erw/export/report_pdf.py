"""Research report as PDF (Stage 6 editor and Coverage downloads), laid out like a sell-side note.

* **Front page**: a header band (company, ticker, rating, target, price, date), the title and the first
  section (the summary) in the main column, and a sidebar with the key-data table and the first section's
  exhibits (by default the price chart, key financials and valuation summary).
* **Body**: two columns; each section's text, then its exhibits, each with "Exhibit N: <takeaway>", a
  units line, the chart or table, a note, the source line and the analyst's caption. Text references
  (``[[ex_..]]``) print as "Exhibit N".
* **Appendix** (one column): catalysts, risks, thesis breaks, KPIs, key questions, claims and evidence, and
  the disclaimer.

Why reportlab: it is pure Python (BSD), already a dependency, installs from a wheel on Windows, macOS and
Linux and needs no system libraries. WeasyPrint needs GTK/Pango DLLs on Windows; printing HTML with
Playwright needs a separate ~150 MB browser download and a browser process per export. Charts are Plotly
figures turned into PNG by kaleido (erw.exhibits.render), which uses the Chrome or Edge already
installed; without one, each chart prints as a small data table instead.

Text uses Segoe UI when Windows has it (the app's UI font), else Helvetica, whose Windows-1252 character
set gets close replacements for characters outside it.
"""

from __future__ import annotations

import html
import io
import re
from datetime import date
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    FrameBreak,
    Image,
    KeepInFrame,
    KeepTogether,
    ListFlowable,
    ListItem,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from erw.services import report_doc as rd

NAVY = colors.HexColor("#10161d")
BLUE = colors.HexColor("#1e4f8a")
MUTED = colors.HexColor("#5d6874")
BORDER = colors.HexColor("#cbd2da")
SOFT = colors.HexColor("#f3f5f8")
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
_REPLACE = {
    "≥": ">=",
    "≤": "<=",
    "≈": "~",
    "→": "->",
    "×": "x",
    "−": "-",
    "σ": "sd",
    "\u00a0": " ",
    "\u202f": " ",
}

PAGE_W, PAGE_H = LETTER
MARGIN = 0.6 * inch
GAP = 0.25 * inch
COL_W = (PAGE_W - 2 * MARGIN - GAP) / 2
SIDE_W = 2.45 * inch
BAND_H = 0.95 * inch

_FONTS: dict[str, str] = {}


def fonts() -> dict[str, str]:
    """Regular / bold / italic font names: Segoe UI when available, else Helvetica."""
    if _FONTS:
        return _FONTS
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    win = Path("C:/Windows/Fonts")
    files = {"r": "segoeui.ttf", "b": "segoeuib.ttf", "i": "segoeuii.ttf", "bi": "segoeuiz.ttf"}
    try:
        if all((win / files[k]).is_file() for k in ("r", "b", "i")):
            for k, f in files.items():
                if (win / f).is_file():
                    pdfmetrics.registerFont(TTFont(f"ERW-{k}", str(win / f)))
            from reportlab.lib.fonts import addMapping

            bi = "ERW-bi" if (win / files["bi"]).is_file() else "ERW-b"
            addMapping("ERW-r", 0, 0, "ERW-r")
            addMapping("ERW-r", 1, 0, "ERW-b")
            addMapping("ERW-r", 0, 1, "ERW-i")
            addMapping("ERW-r", 1, 1, bi)
            _FONTS.update(r="ERW-r", b="ERW-b", i="ERW-i", ttf="1")
            return _FONTS
    except Exception:  # noqa: BLE001 - fall back to the built-in fonts
        pass
    _FONTS.update(r="Helvetica", b="Helvetica-Bold", i="Helvetica-Oblique")
    return _FONTS


def _safe(text: str) -> str:
    if fonts().get("ttf"):
        return text.replace("\u202f", " ")
    for a, b in _REPLACE.items():
        text = text.replace(a, b)
    return text.encode("cp1252", "replace").decode("cp1252")


def _inline(text: str, marks: list[tuple[str, str]] | None = None) -> str:
    """Markdown inline -> reportlab paragraph markup (escaped), with claim highlights."""
    out = html.escape(_safe(str(text)), quote=False)
    for claim_text, ctype in marks or []:
        t = html.escape(_safe(" ".join(claim_text.split())), quote=False)
        pattern = r"\s+".join(re.escape(w) for w in t.split())
        m = re.search(pattern, out) if pattern else None
        if m:
            bg = CLAIM_BG.get(ctype, "#EEF1F5")
            out = out[: m.start()] + f'<span backColor="{bg}">{m.group(0)}</span>' + out[m.end() :]
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"<i>\1</i>", out)
    out = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r'<link href="\2" color="#1e4f8a">\1</link>', out)
    return out


def _styles() -> dict[str, ParagraphStyle]:
    f = fonts()
    body = ParagraphStyle(
        "body", fontName=f["r"], fontSize=9.2, leading=12.6, alignment=TA_LEFT, spaceAfter=5, textColor=NAVY
    )
    return {
        "title": ParagraphStyle("title", parent=body, fontName=f["b"], fontSize=17, leading=21, spaceAfter=4),
        "meta": ParagraphStyle("meta", parent=body, fontSize=8, textColor=MUTED, spaceAfter=8),
        "h2": ParagraphStyle(
            "h2",
            parent=body,
            fontName=f["b"],
            fontSize=11.5,
            leading=14,
            textColor=BLUE,
            spaceBefore=8,
            spaceAfter=4,
            keepWithNext=1,
        ),
        "side_h": ParagraphStyle(
            "side_h",
            parent=body,
            fontName=f["b"],
            fontSize=8.5,
            leading=11,
            textColor=BLUE,
            spaceBefore=2,
            spaceAfter=3,
        ),
        "body": body,
        "cell": ParagraphStyle("cell", parent=body, fontSize=7.6, leading=9.4, spaceAfter=0),
        "cellb": ParagraphStyle(
            "cellb", parent=body, fontName=f["b"], fontSize=7.6, leading=9.4, spaceAfter=0
        ),
        "ex_title": ParagraphStyle(
            "ex_title", parent=body, fontName=f["b"], fontSize=8.6, leading=10.8, spaceBefore=6, spaceAfter=1
        ),
        "cell_s": ParagraphStyle("cell_s", parent=body, fontSize=6.6, leading=8.2, spaceAfter=0),
        "cellb_s": ParagraphStyle(
            "cellb_s", parent=body, fontName=f["b"], fontSize=6.6, leading=8.2, spaceAfter=0
        ),
        "ex_units": ParagraphStyle(
            "ex_units", parent=body, fontSize=7.4, leading=9, textColor=MUTED, spaceAfter=2
        ),
        "small": ParagraphStyle("small", parent=body, fontSize=7.2, leading=9, textColor=MUTED, spaceAfter=2),
        "band": ParagraphStyle(
            "band", parent=body, fontName=f["b"], fontSize=15, leading=18, textColor=colors.white
        ),
        "band_s": ParagraphStyle("band_s", parent=body, fontSize=8.5, leading=11, textColor=colors.white),
    }


def _table(
    rows: list[list[str]],
    st: dict[str, ParagraphStyle],
    widths: list[float] | None = None,
    head: bool = True,
    small: bool = False,
) -> Table:
    cell, cellb = ("cell_s", "cellb_s") if small else ("cell", "cellb")
    data = [
        [
            Paragraph(_inline(c), st[cellb] if (head and r == 0) or c_i == 0 else st[cell])
            for c_i, c in enumerate(row)
        ]
        for r, row in enumerate(rows)
    ]
    t = Table(data, hAlign="LEFT", repeatRows=1 if head else 0, colWidths=widths)
    style = [
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, NAVY) if head else ("LINEABOVE", (0, 0), (-1, 0), 0.8, NAVY),
        ("LINEBELOW", (0, -1), (-1, -1), 0.6, NAVY),
        ("LINEBELOW", (0, 1), (-1, -2), 0.25, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]
    t.setStyle(TableStyle(style))
    return t


def narrow(rows: list[list[str]], keep: int = 4) -> list[list[str]]:
    """At most ``keep`` data columns for a narrow column: two either side of the first estimate (E)
    column, else the last ones."""
    if not rows or len(rows[0]) <= keep + 1:
        return rows
    head = rows[0]
    first_e = next((i for i, h in enumerate(head) if i and str(h).rstrip().endswith("E")), None)
    if first_e is not None:
        lo = max(1, min(first_e - keep // 2, len(head) - keep))
    else:
        lo = len(head) - keep
    cols = [0, *range(lo, lo + keep)]
    return [[r[i] for i in cols if i < len(r)] for r in rows]


def _widths(rows: list[list[str]], width: float, style: ParagraphStyle | None = None) -> list[float] | None:
    """Column widths for an exhibit table. With a cell ``style``, each value column is as wide as its
    longest word in that style (bold, the widest case), so numbers and headers never break mid-word; the
    label column takes the rest. A table wider than ``width`` is then shrunk as a whole by ``_fit``.
    Without a style: label column ~30% (at least 0.9 in), the rest shared."""
    n = max((len(r) for r in rows), default=0)
    if n < 2:
        return None
    if style is None:
        first = max(0.9 * inch, 0.3 * width) if n > 2 else 0.42 * width
        first = min(first, width * 0.5)
        return [first] + [(width - first) / (n - 1)] * (n - 1)
    from reportlab.pdfbase.pdfmetrics import stringWidth

    bold = fonts()["b"]
    pad = 6.5  # left + right cell padding and a little air

    def word(c: int) -> float:
        words = [w for r in rows if c < len(r) for w in re.sub(r"[*_`]", "", str(r[c])).split()]
        return max((stringWidth(w, bold, style.fontSize) for w in words), default=0.0) + pad

    need = [word(c) for c in range(n)]
    # value columns at least their longest word, sharing any room left over the label column's minimum
    spare = width - sum(need)
    if spare <= 0:
        return need
    label = need[0] + spare * 0.6
    rest = spare * 0.4 / (n - 1)
    return [label] + [w + rest for w in need[1:]]


def _fit(flow: Any, width: float, height: float = 9 * inch) -> KeepInFrame:
    return KeepInFrame(width, height, [flow], mode="shrink", fakeWidth=False)  # shrink to the width too


def _blocks(md: str, st: dict[str, ParagraphStyle], marks: list[tuple[str, str]], width: float) -> list[Any]:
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
                n = max(len(r) for r in rows)
                out += [_fit(_table([r + [""] * (n - len(r)) for r in rows], st), width), Spacer(1, 5)]
            continue
        if re.match(r"^\s*[-*] ", line):
            items = []
            while i < len(lines) and re.match(r"^\s*[-*] ", lines[i]):
                items.append(
                    ListItem(Paragraph(_inline(re.sub(r"^\s*[-*] ", "", lines[i]), marks), st["body"]))
                )
                i += 1
            out.append(ListFlowable(items, bulletType="bullet", start="•", leftIndent=10))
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


# ------------------------------------------------------------------ exhibits
def _exhibit_flow(
    n: int,
    e: dict[str, Any],
    b: Any,
    png: bytes | None,
    st: dict[str, ParagraphStyle],
    width: float,
    keep: bool = True,
) -> list[Any]:
    from erw.exhibits import render
    from erw.exhibits import report as exr

    parts: list[Any] = [Paragraph(f"Exhibit {n}: {_inline(exr.title(e, b))}", st["ex_title"])]
    if b.units:
        parts.append(Paragraph(_inline(b.units), st["ex_units"]))
    if b.missing:
        parts.append(Paragraph(_inline(f"({b.missing})"), st["small"]))
    elif b.table:
        tight = width < 3 * inch
        rows = narrow(b.table) if tight else b.table
        small = "cell_s" if tight and len(rows[0]) > 3 else "cell"
        parts.append(
            _fit(_table(rows, st, _widths(rows, width, st[small]), small=small == "cell_s"), width, 5 * inch)
        )
    elif png:
        img = ImageReader(io.BytesIO(png))
        iw, ih = img.getSize()
        parts.append(Image(io.BytesIO(png), width=width, height=width * ih / iw))
    elif b.fig is not None:
        rows = render.figure_table(b.fig)
        if rows:
            parts.append(_fit(_table(rows, st), width, 4 * inch))
    if b.note:
        parts.append(Paragraph(_inline(b.note), st["small"]))
    if b.source:
        parts.append(Paragraph(_inline(b.source), st["small"]))
    if (e.get("caption") or "").strip():
        parts.append(Paragraph(_inline(str(e["caption"]).strip()), st["body"]))
    parts.append(Spacer(1, 4))
    return [KeepTogether(parts)] if keep else parts


def _render_exhibits(view: dict[str, Any], data: Any) -> tuple[dict[str, Any], dict[str, bytes]]:
    """(built exhibit per id, PNG per id) for every exhibit in the report."""
    from erw.exhibits import catalog, render
    from erw.exhibits import report as exr

    if data is None:
        return {}, {}
    key = exr.data_key(data)
    first = str(((view.get("sections") or [{}])[0]).get("id", ""))
    built: dict[str, Any] = {}
    figs = {}
    for _, e in exr.ordered(view):
        b = exr.built(data, e, key)
        built[e["id"]] = b
        if b.fig is not None and not b.missing:
            c = catalog.get(str(e.get("chart")))
            size = "front" if e.get("section_id") == first else (c.size if c else "column")
            figs[e["id"]] = render.print_figure(b.fig, size)
    return built, render.pngs(figs) if figs else {}


# ------------------------------------------------------------------ front page
def _key_data(view: dict[str, Any], data: Any) -> list[list[str]]:
    def money(v: Any) -> str:
        return f"${v:,.2f}" if isinstance(v, (int, float)) else "-"

    price = getattr(data, "price", None) if data is not None else None
    target = view.get("price_target")
    rows = [["Rating / view", str(view.get("rating_or_conviction") or "-")]]
    rows.append(["Price target / value", money(target)])
    if price:
        rows.append(
            ["Share price", money(price) + (f" ({data.as_of})" if data is not None and data.as_of else "")]
        )
        if isinstance(target, (int, float)):
            rows.append(["Implied return", f"{target / price - 1:+.1%}"])
    rng = [x for x in view.get("fair_value_range") or [] if isinstance(x, (int, float))]
    if len(rng) == 2:
        rows.append(["Fair value range", f"{money(rng[0])} - {money(rng[1])}"])
    if data is not None:
        shares = ((data.valuation.get("inputs") or {}).get("bridge") or {}).get("diluted_shares")
        if price and isinstance(shares, (int, float)) and shares > 0:
            cap = price * shares
            rows.append(["Market cap", f"${cap / 1000:,.1f}bn" if cap >= 1000 else f"${cap:,.0f}m"])
        if data.prices:
            from erw.exhibits.catalog import _date_back

            yr = [p for t, p in data.prices if t >= _date_back(data, 365)]
            if yr:
                rows.append(["52-week range", f"{money(min(yr))} - {money(max(yr))}"])
    if view.get("position_size"):
        rows.append(["Position", str(view["position_size"])])
    return rows


def _band(canvas: Any, view: dict[str, Any], company: str, ticker: str, data: Any, meta: str) -> None:
    st = _styles()
    canvas.saveState()
    canvas.setFillColor(NAVY)
    canvas.rect(0, PAGE_H - BAND_H, PAGE_W, BAND_H, stroke=0, fill=1)
    left = Paragraph(_inline(f"{company} ({ticker})" if ticker else company or "Research report"), st["band"])
    left.wrapOn(canvas, 4.6 * inch, BAND_H)
    left.drawOn(canvas, MARGIN, PAGE_H - 0.5 * inch)
    sub = Paragraph(_inline(meta or f"Equity research · {date.today():%d %B %Y}"), st["band_s"])
    sub.wrapOn(canvas, 4.6 * inch, BAND_H)
    sub.drawOn(canvas, MARGIN, PAGE_H - 0.78 * inch)
    rating = str(view.get("rating_or_conviction") or "").strip()
    target = view.get("price_target")
    right = []
    if rating:
        right.append(f"<b>{_inline(rating)}</b>")
    if isinstance(target, (int, float)):
        price = getattr(data, "price", None) if data is not None else None
        right.append(
            f"Target ${target:,.2f}"
            + (f" · price ${price:,.2f} ({target / price - 1:+.0%})" if price else "")
        )
    if right:
        p = Paragraph(
            "<br/>".join(right),
            ParagraphStyle("r", parent=st["band_s"], alignment=2, fontSize=9.5, leading=13),
        )
        w, h = p.wrapOn(canvas, 2.9 * inch, BAND_H)
        p.drawOn(canvas, PAGE_W - MARGIN - 2.9 * inch, PAGE_H - 0.22 * inch - h)
    canvas.restoreState()


def report_pdf(
    view: dict[str, Any],
    company: str = "",
    ticker: str = "",
    meta: str = "",
    data: Any = None,
) -> bytes:
    """PDF bytes for a Stage 6 payload. ``data`` (erw.exhibits.data.ReportData) adds the exhibits; without
    it the report prints its text, tables and claims only."""
    from erw.exhibits import report as exr

    st = _styles()
    view = rd.ensure_sections(view, f"{company} ({ticker})" if company and ticker else company or ticker)
    claims = [c for c in view.get("claims") or [] if isinstance(c, dict)]
    nums = exr.numbers(view)
    built, images = _render_exhibits(view, data)
    sections = [s for s in view.get("sections") or [] if isinstance(s, dict)]

    def section_flow(s: dict[str, Any], width: float, with_exhibits: bool = True) -> list[Any]:
        body = exr.resolve_refs((s.get("body") or "").strip(), nums)
        exs = exr.in_section(view, str(s.get("id"))) if with_exhibits else []
        if not body and not exs:
            return []
        marks = [
            (exr.resolve_refs(str(c.get("text", "")), nums), str(c.get("claim_type", "")))
            for c in claims
            if c.get("section_id") == s.get("id")
        ]
        flow: list[Any] = [Paragraph(_inline(s.get("title", "")), st["h2"])]
        flow += _blocks(body, st, marks, width)
        for n, e in exs:
            b = built.get(e["id"])
            if b is not None:
                flow += _exhibit_flow(n, e, b, images.get(e["id"]), st, width)
        return flow

    # ---------------- front page: main column (title + first section) | sidebar (key data + exhibits)
    main_w = PAGE_W - 2 * MARGIN - SIDE_W - GAP
    front_h = PAGE_H - BAND_H - 0.25 * inch - 0.75 * inch
    main: list[Any] = [
        Paragraph(_inline(view.get("report_title") or f"{company} research report"), st["title"])
    ]
    main.append(Paragraph(_inline(meta or f"{company} ({ticker}) · {date.today():%d %b %Y}"), st["meta"]))
    if sections:
        main += section_flow(sections[0], main_w, with_exhibits=False)
    side: list[Any] = [
        Paragraph("Key data", st["side_h"]),
        _table(_key_data(view, data), st, [1.0 * inch, SIDE_W - 1.0 * inch], head=False),
    ]
    if sections:
        for n, e in exr.in_section(view, str(sections[0].get("id"))):
            b = built.get(e["id"])
            if b is not None:
                side += _exhibit_flow(n, e, b, images.get(e["id"]), st, SIDE_W, keep=False)
    flow: list[Any] = [
        KeepInFrame(main_w, front_h, main, mode="shrink"),
        FrameBreak(),
        KeepInFrame(SIDE_W, front_h, side, mode="shrink"),
        NextPageTemplate("body"),
        PageBreak(),
    ]

    # ---------------- body: two columns
    body_flow: list[Any] = []
    for s in sections[1:]:
        body_flow += section_flow(s, COL_W)
    for n, e in exr.orphans(view):
        b = built.get(e["id"])
        if b is not None:
            body_flow += _exhibit_flow(n, e, b, images.get(e["id"]), st, COL_W)
    flow += body_flow or [Paragraph("No further sections.", st["small"])]

    # ---------------- appendix: one column
    flow += [NextPageTemplate("one"), PageBreak()]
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
                    leftIndent=10,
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
        legend = " ".join(
            f'<span backColor="{bg}">&nbsp;{CLAIM_NAMES[k]}&nbsp;</span>' for k, bg in CLAIM_BG.items()
        )
        flow.append(Paragraph("Claim highlights in the text: " + legend, st["small"]))
        rows = [["Type", "Claim", "Evidence"]]
        for c in claims:
            refs = ", ".join([*(c.get("evidence_ids") or []), *(c.get("object_refs") or [])]) or "none"
            rows.append(
                [
                    CLAIM_NAMES.get(str(c.get("claim_type")), str(c.get("claim_type"))),
                    exr.resolve_refs(str(c.get("text", "")), nums),
                    refs,
                ]
            )
        flow.append(_table(rows, st, [0.9 * inch, 3.6 * inch, PAGE_W - 2 * MARGIN - 4.5 * inch]))
    flow += [
        Spacer(1, 10),
        Paragraph("Disclaimer", st["h2"]),
        Paragraph(_inline(view.get("disclaimer") or ""), st["body"]),
        Paragraph(
            _inline(
                "Exhibits are drawn from the run's approved stage outputs (company filings via SEC XBRL, the "
                "analyst's forecast and valuation) and any third-party data named in each source line."
            ),
            st["small"],
        ),
    ]

    buf = io.BytesIO()
    doc_title = _safe(view.get("report_title") or "Research report")
    head_text = _safe(f"{company} ({ticker})" if ticker else company)

    def _front(canvas: Any, doc: Any) -> None:
        _band(canvas, view, company, ticker, data, meta)
        _footer(canvas, doc)

    def _footer(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont(fonts()["r"], 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(
            MARGIN, 0.45 * inch, "Personal research for educational purposes only. Not investment advice."
        )
        canvas.drawRightString(PAGE_W - MARGIN, 0.45 * inch, f"Page {doc.page}")
        canvas.restoreState()

    def _later(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setStrokeColor(NAVY)
        canvas.setLineWidth(0.8)
        canvas.line(MARGIN, PAGE_H - 0.52 * inch, PAGE_W - MARGIN, PAGE_H - 0.52 * inch)
        canvas.setFont(fonts()["b"], 7.5)
        canvas.setFillColor(NAVY)
        canvas.drawString(MARGIN, PAGE_H - 0.47 * inch, head_text)
        canvas.setFont(fonts()["r"], 7.5)
        canvas.drawRightString(PAGE_W - MARGIN, PAGE_H - 0.47 * inch, doc_title[:90])
        canvas.restoreState()
        _footer(canvas, doc)

    top = PAGE_H - 0.65 * inch
    bottom = 0.7 * inch
    front_top = PAGE_H - BAND_H - 0.2 * inch
    doc = BaseDocTemplate(
        buf,
        pagesize=LETTER,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=0.65 * inch,
        bottomMargin=bottom,
        title=doc_title,
        author="Equity Research Workbench",
    )
    doc.addPageTemplates(
        [
            PageTemplate(
                "front",
                [
                    Frame(
                        MARGIN,
                        bottom,
                        main_w,
                        front_top - bottom,
                        id="main",
                        leftPadding=0,
                        rightPadding=0,
                        topPadding=0,
                    ),
                    Frame(
                        PAGE_W - MARGIN - SIDE_W,
                        bottom,
                        SIDE_W,
                        front_top - bottom,
                        id="side",
                        leftPadding=6,
                        rightPadding=0,
                        topPadding=0,
                        showBoundary=0,
                    ),
                ],
                onPage=_front,
            ),
            PageTemplate(
                "body",
                [
                    Frame(MARGIN, bottom, COL_W, top - bottom, id="c1", leftPadding=0, rightPadding=0),
                    Frame(
                        MARGIN + COL_W + GAP,
                        bottom,
                        COL_W,
                        top - bottom,
                        id="c2",
                        leftPadding=0,
                        rightPadding=0,
                    ),
                ],
                onPage=_later,
            ),
            PageTemplate(
                "one",
                [
                    Frame(
                        MARGIN,
                        bottom,
                        PAGE_W - 2 * MARGIN,
                        top - bottom,
                        id="one",
                        leftPadding=0,
                        rightPadding=0,
                    )
                ],
                onPage=_later,
            ),
        ]
    )
    doc.build(flow)
    return buf.getvalue()
