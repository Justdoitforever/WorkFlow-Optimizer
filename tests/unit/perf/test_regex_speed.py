"""No pattern may slow down explosively on the text filings contain (catastrophic backtracking).

One such pattern kept Stage 3 busy for more than 15 minutes on a company with wide tables. Each compiled
pattern in ``erw.ingest`` and ``erw.nlp`` is run on inputs that grow step by step; the test stops at the
first step that is slow, so a bad pattern fails here instead of hanging the run."""

from __future__ import annotations

import importlib
import pkgutil
import re
import time

import pytest

import erw.ingest
import erw.nlp

LIMIT_S = 0.5
GROWING = {
    "wide row with a dash": lambda k: "Machinery, Power & Energy Sales" + " ".join(["24,427"] * k) + " — 45",
    "glued digits": lambda k: "Sales " + "1" * (4 * k) + "—",
    "long sentence": lambda k: "the net sales of our products and services " * k + "—",
    "list": lambda k: "sales, volume, " * k + "—",
    "spaces": lambda k: "Net" + " " * (4 * k) + "—",
}


def _patterns() -> list[tuple[str, re.Pattern[str]]]:
    out: dict[str, tuple[str, re.Pattern[str]]] = {}
    for package in (erw.ingest, erw.nlp):
        for info in pkgutil.iter_modules(package.__path__, package.__name__ + "."):
            for name, value in vars(importlib.import_module(info.name)).items():
                for p in value if isinstance(value, (list, tuple)) else [value]:
                    if isinstance(p, re.Pattern) and isinstance(p.pattern, str):
                        out.setdefault(p.pattern, (f"{info.name}.{name}", p))
    return list(out.values())


@pytest.mark.slow
def test_no_pattern_backtracks_explosively():
    patterns = _patterns()
    assert len(patterns) > 100
    slow = []
    for name, pattern in patterns:
        for what, text in GROWING.items():
            for k in range(1, 11):
                start = time.perf_counter()
                pattern.search(text(k))
                took = time.perf_counter() - start
                if took > LIMIT_S:
                    slow.append(f"{name} on a {what} of {k}: {took:.1f} s")
                    break
    assert not slow
