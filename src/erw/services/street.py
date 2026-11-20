"""Gather Street data for a company: uploaded broker reports first, then the optional Yahoo fallback.

Returns plain rows in the shared broker-estimate shape (see :mod:`erw.engine.consensus`). The uploaded
documents' extractor lives in its own module (built alongside this one); it is imported lazily and its
absence is not an error, so the Street chips keep working with whatever is available.
"""

from __future__ import annotations

import importlib
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from erw.ingest import street_yahoo

# Where the uploaded-documents extractor publishes ``broker_estimates(ticker, run_id) -> (rows, views)``
# (or a dict with "estimates" and "views"). First module found wins.
EXTRACTOR_MODULES = ("erw.services.research_docs", "erw.ingest.research_docs", "erw.services.broker_docs")
_MEMO: dict[tuple[str, str], tuple[float, StreetData]] = {}
MEMO_SECONDS = 60.0


@dataclass
class StreetData:
    rows: list[dict[str, Any]] = field(default_factory=list)
    views: list[dict[str, Any]] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)  # what was consulted, for the footer

    @property
    def empty(self) -> bool:
        return not self.rows and not self.views


def _split(out: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if isinstance(out, dict):
        return list(out.get("estimates") or out.get("rows") or []), list(out.get("views") or [])
    if isinstance(out, (tuple, list)) and len(out) == 2:
        return list(out[0] or []), list(out[1] or [])
    return [], []


def _as_dicts(items: list[Any]) -> list[dict[str, Any]]:
    out = []
    for i in items:
        if isinstance(i, dict):
            out.append(i)
        elif hasattr(i, "model_dump"):
            out.append(i.model_dump())
        elif hasattr(i, "__dataclass_fields__"):
            out.append({k: getattr(i, k) for k in i.__dataclass_fields__})
    return out


def uploaded(ticker: str, run_id: str | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Broker estimates and views from the analyst's uploaded reports (empty until the extractor exists)."""
    for name in EXTRACTOR_MODULES:
        try:
            mod = importlib.import_module(name)
        except ImportError:
            continue
        fn = getattr(mod, "broker_estimates", None)
        if fn is None:
            continue
        try:
            rows, views = _split(fn(ticker, run_id))
        except Exception:  # an extractor problem must never break the input pages
            return [], []
        return _as_dicts(rows), _as_dicts(views)
    return [], []


def load(
    ticker: str,
    run_id: str | None = None,
    cache_dir: Path | None = None,
    use_yahoo: bool = True,
    yahoo_fetch: Any = None,
) -> StreetData:
    """Everything the Street chips need for one company (memoised for a minute per run)."""
    ticker = (ticker or "").strip().upper()
    memo_key = (ticker, run_id or "")
    hit = _MEMO.get(memo_key)
    if hit and time.time() - hit[0] < MEMO_SECONDS and yahoo_fetch is None:
        return hit[1]
    data = StreetData()
    if not ticker:
        return data
    rows, views = uploaded(ticker, run_id)
    if rows or views:
        data.rows += rows
        data.views += views
        data.sources.append(f"{len({r.get('doc_id') for r in [*rows, *views]})} uploaded report(s)")
    if use_yahoo and street_yahoo.enabled():
        if cache_dir is None:
            from erw.config import settings

            cache_dir = settings().cache_dir
        y_rows, y_views = street_yahoo.to_rows(street_yahoo.load(ticker, cache_dir, fetch=yahoo_fetch))
        if y_rows or y_views:
            data.rows += y_rows
            data.views += y_views
            data.sources.append(street_yahoo.SOURCE)
    _MEMO[memo_key] = (time.time(), data)
    return data


def clear_memo() -> None:
    _MEMO.clear()
