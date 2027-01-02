"""A small evaluator for the Excel formulas the model export writes, to check the workbook's numbers
against the app without Excel or LibreOffice.

Supports: numbers, cell references (``C5``, ``$B$7``, ``IS!C5``, ``'Sheet name'!C5``), + - * / ^ with
unary minus, comparison ``>`` / ``<`` / ``>=`` / ``<=`` / ``=`` / ``<>``, parentheses, string literals
(evaluate to NaN), and MAX, MIN, IF, SUM (of arguments, not ranges), ROUND, ISNUMBER (of one cell) and
SUMPRODUCT (of two same-sized row ranges). Anything else raises, so the test fails loudly if the export
starts writing formulas this cannot check.
"""

from __future__ import annotations

import re
from typing import Any

from openpyxl import Workbook

TOKEN = re.compile(
    r"\s*(?:(?P<num>\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
    r'|(?P<str>"[^"]*")'
    r"|(?P<range>(?:(?:'[^']+'|[A-Za-z_][A-Za-z0-9_]*)!)?\$?[A-Z]{1,3}\$?\d+:\$?[A-Z]{1,3}\$?\d+)"
    r"|(?P<ref>(?:'[^']+'|[A-Za-z_][A-Za-z0-9_]*)!\$?[A-Z]{1,3}\$?\d+|\$?[A-Z]{1,3}\$?\d+)"
    r"|(?P<fn>[A-Z]+)\("
    r"|(?P<op>>=|<=|<>|[-+*/^(),<>=]))"
)


class Evaluator:
    def __init__(self, wb: Workbook) -> None:
        self.wb = wb
        self.cache: dict[tuple[str, str], float] = {}
        self.stack: set[tuple[str, str]] = set()

    def value(self, sheet: str, addr: str) -> float:
        key = (sheet, addr.replace("$", ""))
        if key in self.cache:
            return self.cache[key]
        if key in self.stack:
            raise ValueError(f"circular reference at {sheet}!{addr}")
        self.stack.add(key)
        raw = self.wb[sheet][key[1]].value
        if isinstance(raw, str) and raw.startswith("="):
            v = self.formula(sheet, raw[1:])
        elif isinstance(raw, (int, float)):
            v = float(raw)
        elif raw is None:
            v = 0.0
        else:
            raise ValueError(f"non-numeric cell {sheet}!{addr}: {raw!r}")
        self.stack.discard(key)
        self.cache[key] = v
        return v

    def formula(self, sheet: str, text: str) -> float:
        tokens: list[tuple[str, str]] = []
        pos = 0
        while pos < len(text):
            m = TOKEN.match(text, pos)
            if not m or m.end() == pos:
                if text[pos:].strip() == "":
                    break
                raise ValueError(f"cannot parse {text!r} at {pos}")
            kind = m.lastgroup or ""
            tokens.append((kind, m.group(kind)))
            pos = m.end()
        self.toks, self.i, self.sheet = tokens, 0, sheet
        v = self._compare()
        if self.i != len(tokens):
            raise ValueError(f"trailing tokens in {text!r}")
        return v

    # recursive descent: compare > add > mul > unary > atom
    def _peek(self) -> tuple[str, str] | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def _take(self) -> tuple[str, str]:
        t = self.toks[self.i]
        self.i += 1
        return t

    def _compare(self) -> float:
        v = self._add()
        t = self._peek()
        if t and t[0] == "op" and t[1] in (">", "<", ">=", "<=", "=", "<>"):
            op = self._take()[1]
            w = self._add()
            return float({">": v > w, "<": v < w, ">=": v >= w, "<=": v <= w, "=": v == w, "<>": v != w}[op])
        return v

    def _add(self) -> float:
        v = self._mul()
        while (t := self._peek()) and t[0] == "op" and t[1] in "+-":
            op = self._take()[1]
            w = self._mul()
            v = v + w if op == "+" else v - w
        return v

    def _mul(self) -> float:
        v = self._unary()
        while (t := self._peek()) and t[0] == "op" and t[1] in "*/":
            op = self._take()[1]
            w = self._unary()
            v = v * w if op == "*" else v / w
        return v

    def _unary(self) -> float:
        v = self._signed()
        if self._peek() == ("op", "^"):  # a power binds tighter than * and /
            self._take()
            return float(v ** self._unary())
        return v

    def _signed(self) -> float:
        t = self._peek()
        if t and t == ("op", "-"):
            self._take()
            return -self._signed()
        if t and t == ("op", "+"):
            self._take()
            return self._signed()
        return self._atom()

    def _args(self) -> list[float]:
        args = [self._compare()]
        while self._peek() == ("op", ","):
            self._take()
            args.append(self._compare())
        if self._take() != ("op", ")"):
            raise ValueError("expected )")
        return args

    def _atom(self) -> float:
        kind, text = self._take()
        if kind == "num":
            return float(text)
        if kind == "str":
            return float("nan")
        if kind == "ref":
            if "!" in text:
                sheet, addr = text.rsplit("!", 1)
                sheet = sheet.strip("'")
            else:
                sheet, addr = self.sheet, text
            saved = (self.toks, self.i, self.sheet)
            v = self.value(sheet, addr)
            self.toks, self.i, self.sheet = saved
            return v
        if kind == "fn" and text == "ISNUMBER":
            k, ref = self._take()
            if k != "ref" or self._take() != ("op", ")"):
                raise ValueError("ISNUMBER takes one cell")
            sheet, addr = ref.rsplit("!", 1) if "!" in ref else (self.sheet, ref)
            raw = self.wb[sheet.strip("'")][addr.replace("$", "")].value
            return float(isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.startswith("=")))
        if kind == "fn" and text == "SUMPRODUCT":
            ranges = []
            while True:
                k, rng = self._take()
                if k != "range":
                    raise ValueError("SUMPRODUCT takes ranges")
                ranges.append(self._range(rng))
                if self._take() == ("op", ")"):
                    break
            return float(sum(a * b for a, b in zip(ranges[0], ranges[1], strict=True)))
        if kind == "fn":
            args = self._args()
            if text == "MAX":
                return max(args)
            if text == "MIN":
                return min(args)
            if text == "SUM":
                return sum(args)
            if text == "ROUND":
                return round(args[0], int(args[1]) if len(args) > 1 else 0)
            if text == "IF":
                return args[1] if args[0] else (args[2] if len(args) > 2 else 0.0)
            raise ValueError(f"unsupported function {text}")
        if (kind, text) == ("op", "("):
            v = self._compare()
            if self._take() != ("op", ")"):
                raise ValueError("expected )")
            return v
        raise ValueError(f"unexpected token {text!r}")

    def _range(self, text: str) -> list[float]:
        """A one-row range's values, left to right."""
        from openpyxl.utils import column_index_from_string, get_column_letter

        sheet, cells = text.rsplit("!", 1) if "!" in text else (self.sheet, text)
        sheet = sheet.strip("'")
        a, b = (x.replace("$", "") for x in cells.split(":"))
        row_a, row_b = re.sub(r"[A-Z]+", "", a), re.sub(r"[A-Z]+", "", b)
        if row_a != row_b:
            raise ValueError("only one-row ranges")
        c0, c1 = (
            column_index_from_string(re.sub(r"\d+", "", a)),
            column_index_from_string(re.sub(r"\d+", "", b)),
        )
        saved = (self.toks, self.i, self.sheet)
        out = [self.value(sheet, f"{get_column_letter(c)}{row_a}") for c in range(c0, c1 + 1)]
        self.toks, self.i, self.sheet = saved
        return out


def evaluate_all(wb: Workbook) -> dict[tuple[str, str], Any]:
    """Every formula cell's value, keyed by (sheet, address)."""
    ev = Evaluator(wb)
    out = {}
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    out[(ws.title, c.coordinate)] = ev.value(ws.title, c.coordinate)
    return out
