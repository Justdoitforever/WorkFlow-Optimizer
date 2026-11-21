"""Which uploads the run's document store reads, and how non-PDF files become pages of text.

The store (:mod:`erw.services.research_docs`) reads every document as pages of positioned words
(:class:`erw.ingest.pdf_pages.PdfRead`), so one extractor serves every format:

* ``.pdf``: text layer, OCR for scanned pages (:func:`erw.ingest.pdf_pages.read_pdf`);
* ``.txt`` / ``.md``: plain text (form feeds split pages);
* ``.docx``: the paragraphs and table rows of the Word file, read from its XML (no extra dependency);
  page breaks the author inserted split pages;
* ``.xlsx`` / ``.xlsm`` / ``.csv``: one page per sheet, one row per line with cells separated by wide
  gaps, so the table reader sees columns. The rows themselves are also returned (``sheets``) so the
  spreadsheet importers (Stage 3 financials, broker models, Capital IQ / terminal exports) can read them.

Anything else is refused with :class:`UnsupportedFile`, which says what to do instead.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from typing import Any
from xml.etree import ElementTree as ET

from erw.ingest.pdf_pages import Page, PdfRead, Row, Word, read_text, scrub

TEXT = (".txt", ".md")
WORD = (".docx",)
SHEET = (".xlsx", ".xlsm", ".csv")
PDF = (".pdf",)
SUPPORTED = PDF + TEXT + WORD + SHEET
ACCEPT = ",".join(SUPPORTED)  # for dcc.Upload
MAX_SHEET_ROWS = 400  # per sheet, for the page text (the importers read the rows themselves)
CELL_GAP = 40.0  # x distance between cells: wider than any word gap, so cells read as columns


class UnsupportedFile(ValueError):
    """An upload the store cannot read; the message says why and what to do."""


def kind_of(filename: str, data: bytes = b"") -> str:
    """pdf | text | word | sheet, or raises :class:`UnsupportedFile`."""
    name = filename.lower()
    if name.endswith(PDF) or data[:5] == b"%PDF-":
        return "pdf"
    if name.endswith(TEXT):
        return "text"
    if name.endswith(WORD):
        return "word"
    if name.endswith(SHEET):
        return "sheet"
    ext = name.rsplit(".", 1)[-1] if "." in name else "(no extension)"
    hint = {
        "doc": "Save it as .docx (File > Save As) or PDF.",
        "xls": "Save it as .xlsx.",
        "ppt": "Save it as PDF (File > Export).",
        "pptx": "Save it as PDF (File > Export).",
        "rtf": "Save it as .docx or .txt.",
        "htm": "Print it to PDF, or save the page as .txt.",
        "html": "Print it to PDF, or save the page as .txt.",
        "png": "Put the image in a PDF; scanned PDFs are read with OCR.",
        "jpg": "Put the image in a PDF; scanned PDFs are read with OCR.",
        "jpeg": "Put the image in a PDF; scanned PDFs are read with OCR.",
    }.get(ext, "")
    raise UnsupportedFile(
        f".{ext} files are not read. Supported: PDF, Word (.docx), text (.txt, .md), Excel (.xlsx, .xlsm) "
        f"and CSV.{(' ' + hint) if hint else ''}"
    )


# ------------------------------------------------------------------ Word
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _para_text(p: ET.Element) -> tuple[str, bool]:
    """(text, page break before or inside) of one ``w:p``."""
    parts: list[str] = []
    brk = False
    for el in p.iter():
        if el.tag == _W + "t" and el.text:
            parts.append(el.text)
        elif el.tag == _W + "tab":
            parts.append("\t")
        elif el.tag == _W + "br" and el.get(_W + "type") == "page":
            brk = True
        elif el.tag == _W + "pageBreakBefore":
            brk = True
    return "".join(parts), brk


def docx_text(data: bytes) -> str:
    """The text of a .docx: paragraphs in order, table rows as tab-separated cells, page breaks as form
    feeds (so :func:`erw.ingest.pdf_pages.read_text` splits pages there)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise UnsupportedFile(f"Not a readable Word file ({exc}). Save it again as .docx or PDF.") from exc
    body = ET.fromstring(xml).find(_W + "body")
    if body is None:
        return ""
    out: list[str] = []
    for child in body:
        if child.tag == _W + "p":
            text, brk = _para_text(child)
            if brk:
                out.append("\f")
            out.append(text)
        elif child.tag == _W + "tbl":
            for tr in child.iter(_W + "tr"):
                cells = []
                for tc in tr.iter(_W + "tc"):
                    cells.append(" ".join(_para_text(p)[0] for p in tc.iter(_W + "p")).strip())
                out.append("\t".join(cells))
    return "\n".join(out).replace("\n\f\n", "\f")


# ------------------------------------------------------------------ spreadsheets
def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.6g}" if abs(v) < 1e15 else f"{v:.0f}"
    if hasattr(v, "isoformat"):
        return str(v.isoformat())[:10]
    return re.sub(r"\s+", " ", str(v)).strip()


def sheets_of(data: bytes, filename: str) -> dict[str, list[list[str]]]:
    """Every sheet's rows as text cells (trailing empty cells and empty rows dropped)."""
    if filename.lower().endswith(".csv"):
        text = data.decode("utf-8-sig", errors="replace")
        grids = {"Sheet1": [list(r) for r in csv.reader(io.StringIO(text))]}
    else:
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        except Exception as exc:  # noqa: BLE001 - shown to the analyst
            raise UnsupportedFile(f"Not a readable Excel file ({exc}). Save it again as .xlsx.") from exc
        grids = {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets}
    out: dict[str, list[list[str]]] = {}
    for name, rows in grids.items():
        clean = []
        for r in rows:
            cells = [_cell(v) for v in r]
            while cells and not cells[-1]:
                cells.pop()
            if any(cells):
                clean.append(cells)
        if clean:
            out[str(name)] = clean
    return out


def sheet_pages(sheets: dict[str, list[list[str]]]) -> PdfRead:
    """One page per sheet; cells placed at fixed column positions so tables read by column."""
    pages = []
    for n, (name, rows) in enumerate(sheets.items(), 1):
        out_rows = [Row(0.0, [Word(0.0, 6.0 * len(name), 0.0, 10.0, name)])]
        for y, cells in enumerate(rows[:MAX_SHEET_ROWS], 1):
            words: list[Word] = []
            for j, c in enumerate(cells):
                x = j * CELL_GAP * 6
                for k, tok in enumerate(c.split()):
                    words.append(Word(x + k * 30.0, x + k * 30.0 + 6.0 * len(tok), y * 12.0, 10.0, tok))
            if words:
                out_rows.append(Row(y * 12.0, words))
        width = max((w.x1 for r in out_rows for w in r.words), default=1.0)
        pages.append(Page(n, scrub(out_rows), False, width))
    return PdfRead(pages)


def read_upload(data: bytes, filename: str) -> tuple[PdfRead, str, dict[str, list[list[str]]]]:
    """(pages, kind, sheets) for any supported upload other than PDF (PDFs: ``pdf_pages.read_pdf``)."""
    kind = kind_of(filename, data)
    if kind == "word":
        return read_text(docx_text(data)), kind, {}
    if kind == "sheet":
        sheets = sheets_of(data, filename)
        return sheet_pages(sheets), kind, sheets
    return read_text(data.decode("utf-8-sig", errors="replace")), kind, {}


__all__ = [
    "ACCEPT",
    "SUPPORTED",
    "UnsupportedFile",
    "docx_text",
    "kind_of",
    "read_upload",
    "sheet_pages",
    "sheets_of",
]
