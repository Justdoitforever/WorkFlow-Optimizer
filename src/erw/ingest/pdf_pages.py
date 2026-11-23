"""Read an uploaded PDF into positioned words, page by page (text layer first, OCR for scanned pages).

Many research PDFs are "printed to PDF" as page images (no text layer). For those pages the reader uses an
OCR engine if one is installed, in this order:

* ``winocr``: the OCR engine built into Windows 10/11 (free, fast, ~0.5 s a page);
* ``rapidocr_onnxruntime``: a free cross-platform engine (slower; optional, not installed by default).

Each page becomes rows of words with x positions, so tables can be read by column. Lines that only carry
licence banners ("provided for the exclusive use of ...") and analyst contact details (e-mails, phone
numbers) are dropped before anything is stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

MIN_TEXT_CHARS = 40  # a page with less text than this is treated as an image
OCR_SCALE = 3.0  # render scale for OCR (3 x 72 dpi)

BANNER = re.compile(
    r"exclusive use of|provided for the (?:exclusive )?use|distributed on:|downloaded by|for the use of\b|"
    r"^\s*dallas\.?\s*$|licensed to",
    re.I,
)
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
PHONE = re.compile(r"\(?\+?\d[\d\s()-]{8,}\d\)?")


@dataclass
class Word:
    x0: float
    x1: float
    y: float  # centre line, from the top of the page
    h: float
    text: str

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass
class Row:
    y: float
    words: list[Word] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


@dataclass
class Page:
    no: int  # 1-based
    rows: list[Row]
    ocr: bool = False
    width: float = 0.0

    @property
    def text(self) -> str:
        """Reading-order text. Each row is split at wide gaps; if many pieces start at the same x right of
        a third of the page (a second column or sidebar), pieces from there on are read after the main
        column, so sentences from the two columns don't interleave."""
        if not self.width:
            return "\n".join(r.text for r in self.rows)
        heights = sorted(w.h for r in self.rows for w in r.words) or [10.0]
        gutter = 3.5 * heights[len(heights) // 2]  # a column gap, wider than justified word spacing
        split: list[list[list[Word]]] = []
        for r in self.rows:
            pieces: list[list[Word]] = []
            for w in r.words:
                if pieces and w.x0 - pieces[-1][-1].x1 < gutter:
                    pieces[-1].append(w)
                else:
                    pieces.append([w])
            split.append(pieces)
        starts = [p[0].x0 for ps in split for p in ps if p[0].x0 > self.width / 3 and len(p) >= 3]
        col = 0.0
        if starts:
            bucket = self.width / 50
            counts: dict[int, int] = {}
            for x in starts:
                counts[int(x // bucket)] = counts.get(int(x // bucket), 0) + 1
            b, n = max(counts.items(), key=lambda kv: (kv[1], -kv[0]))
            if n >= 6:
                col = b * bucket - bucket
        main: list[str] = []
        side: list[str] = []
        for pieces in split:
            for piece in pieces:
                text = " ".join(w.text for w in piece)
                (side if col and piece[0].x0 >= col else main).append(text)
        return "\n".join(main + ([""] + side if side else []))


# ------------------------------------------------------------------ grouping and cleaning
def group_rows(words: list[Word]) -> list[Row]:
    """Words into rows by vertical position (tolerant of slight skew), each row sorted left to right."""
    rows: list[Row] = []
    hs = sorted(w.h for w in words) or [10.0]
    typical = hs[len(hs) // 2]  # glyph boxes vary ("'" vs "we" vs "Q4"); compare with typical text height
    for w in sorted(words, key=lambda w: (w.y, w.x0)):
        if rows and abs(rows[-1].y - w.y) < 0.6 * max(typical, w.h, 1.0):
            row = rows[-1]
            row.words.append(w)
            row.y = sum(x.y for x in row.words) / len(row.words)
        else:
            rows.append(Row(w.y, [w]))
    for r in rows:
        r.words.sort(key=lambda w: w.x0)
    return rows


def scrub(rows: list[Row]) -> list[Row]:
    """Drop licence banners; remove e-mail addresses and phone numbers from what is kept."""
    out = []
    for r in rows:
        if BANNER.search(r.text):
            continue
        words = [w for w in r.words if not EMAIL.search(w.text)]
        text = " ".join(w.text for w in words)
        if PHONE.fullmatch(text.strip()) or re.fullmatch(r"[\s()+\d-]{10,}", text):
            continue
        if words:
            out.append(Row(r.y, words))
    return out


def page_from_words(no: int, words: list[Word], ocr: bool, width: float) -> Page:
    return Page(no, scrub(group_rows(words)), ocr, width)


# ------------------------------------------------------------------ text layer
def _text_words(page: Any, height: float) -> list[Word]:
    tp = page.get_textpage()
    try:
        return _words_of(tp, height)
    finally:
        tp.close()


def _words_of(tp: Any, height: float) -> list[Word]:
    n = tp.count_chars()
    text = tp.get_text_range(0, n) if n else ""
    words: list[Word] = []
    cur: list[tuple[str, tuple[float, float, float, float]]] = []

    def flush() -> None:
        if not cur:
            return
        x0 = min(b[0] for _, b in cur)
        x1 = max(b[2] for _, b in cur)
        bot = min(b[1] for _, b in cur)
        top = max(b[3] for _, b in cur)
        words.append(Word(x0, x1, height - (bot + top) / 2, max(top - bot, 1.0), "".join(c for c, _ in cur)))
        cur.clear()

    # get_text_range may differ in length from count_chars (generated line breaks); index chars directly
    for i in range(n):
        ch = tp.get_text_range(i, 1) if len(text) != n else text[i]
        if not ch or ch.isspace() or ch == "\x00":
            flush()
            continue
        box = tp.get_charbox(i)
        # glyph boxes are tight, so only a wide gap (a column break without a space) or a new line splits
        h = max(box[3] - box[1], cur[-1][1][3] - cur[-1][1][1] if cur else 1.0, 1.0)
        if cur and (box[0] - cur[-1][1][2] > 1.2 * h or abs(box[1] - cur[-1][1][1]) > 0.6 * h):
            flush()
        cur.append((ch, box))
    flush()
    return words


# ------------------------------------------------------------------ OCR
def ocr_engine() -> str:
    """Name of the OCR engine available here ("" when none)."""
    try:
        import winocr  # noqa: F401

        return "winocr"
    except Exception:  # noqa: BLE001 - any import problem means "not available"
        pass
    try:
        import rapidocr_onnxruntime  # noqa: F401

        return "rapidocr"
    except Exception:  # noqa: BLE001
        return ""


_RAPID: Any = None


def ocr_fix(text: str) -> str:
    """Common OCR slips in financial text: "S315" -> "$315", "0f" -> "of"."""
    t = re.sub(r"^([(~]?)S(?=\d)", lambda m: m.group(1) + "$", text)
    return {"0f": "of", "0n": "on", "t0": "to"}.get(t, t)


def _ocr_words(image: Any, engine: str) -> list[Word]:
    words: list[Word] = []
    if engine == "winocr":
        import winocr

        res = winocr.recognize_pil_sync(image, "en")
        for line in res.get("lines", []):
            for w in line.get("words", []):
                r = w["bounding_rect"]
                words.append(
                    Word(r["x"], r["x"] + r["width"], r["y"] + r["height"] / 2, r["height"], w["text"])
                )
    elif engine == "rapidocr":
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR

        global _RAPID
        _RAPID = _RAPID or RapidOCR()
        res, _ = _RAPID(np.array(image))
        for box, text, _conf in res or []:
            xs, ys = [p[0] for p in box], [p[1] for p in box]
            h = max(ys) - min(ys)
            # RapidOCR returns text runs; split into words with proportional x positions
            parts = text.split()
            total = max(sum(len(p) for p in parts) + len(parts) - 1, 1)
            pos = 0
            for p in parts:
                x0 = min(xs) + (max(xs) - min(xs)) * pos / total
                x1 = min(xs) + (max(xs) - min(xs)) * (pos + len(p)) / total
                words.append(Word(x0, x1, (min(ys) + max(ys)) / 2, h, p))
                pos += len(p) + 1
    for w in words:
        w.text = ocr_fix(w.text)
    return words


# ------------------------------------------------------------------ entry point
@dataclass
class PdfRead:
    pages: list[Page]
    ocr_engine: str = ""
    ocr_pages: list[int] = field(default_factory=list)
    unreadable_pages: list[int] = field(default_factory=list)  # image pages with no OCR engine


def read_pdf(data: bytes, ocr: bool = True) -> PdfRead:
    """Positioned words for every page of a PDF. Coordinates are PDF points for text pages and scaled
    image pixels for OCR pages (only relative positions within a page are used)."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(data)
    engine = ocr_engine() if ocr else ""
    out = PdfRead([], engine)
    try:
        for i in range(len(doc)):
            page = doc[i]
            try:
                width, height = page.get_size()
                words = _text_words(page, height)
                if sum(len(w.text) for w in words) >= MIN_TEXT_CHARS:
                    out.pages.append(page_from_words(i + 1, words, False, width))
                    continue
                if not engine:
                    out.unreadable_pages.append(i + 1)
                    out.pages.append(Page(i + 1, [], False, width))
                    continue
                out.pages.append(
                    page_from_words(i + 1, _ocr_words(_render(page), engine), True, width * OCR_SCALE)
                )
                out.ocr_pages.append(i + 1)
            finally:
                page.close()  # one page's objects at a time, not the whole document's until it is closed
    finally:
        doc.close()
    return out


def _render(page: Any) -> Any:
    """The page as an RGB image for OCR. The PDF library's bitmap (about 17 MB for a letter page at this
    scale) is freed as soon as the image is copied out of it, not when the garbage collector gets to it."""
    bitmap = page.render(scale=OCR_SCALE)
    try:
        pil = bitmap.to_pil()
        image = pil.convert("RGB")
        if image is pil:  # already RGB: ``to_pil`` may share the bitmap's memory, so take a copy
            image = pil.copy()
        return image
    finally:
        bitmap.close()


def read_text(text: str) -> PdfRead:
    """A plain-text upload as one-word-per-token pages (form feeds split pages)."""
    pages = []
    for n, chunk in enumerate(text.split("\f"), 1):
        rows = []
        for y, line in enumerate(chunk.splitlines()):
            x = 0.0
            words = []
            for m in re.finditer(r"\S+", line):
                words.append(Word(m.start() * 6.0, m.end() * 6.0, y * 12.0, 10.0, m.group()))
                x = m.end()
            if words:
                rows.append(Row(y * 12.0, words))
        pages.append(Page(n, scrub(rows), False, max(x, 1) * 6.0))
    return PdfRead(pages)


__all__ = ["Page", "PdfRead", "Row", "Word", "group_rows", "ocr_engine", "read_pdf", "read_text", "scrub"]
