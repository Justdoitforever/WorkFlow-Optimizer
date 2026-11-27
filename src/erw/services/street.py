"""Gather Street data for a company: uploaded broker reports first, then the optional Yahoo fallback.

Returns plain rows in the shared broker-estimate shape (see :mod:`erw.engine.consensus`). The uploaded
documents' extractor lives in its own module (built alongside this one); it is imported lazily and its
absence is not an error, so the Street chips keep working with whatever is available.
"""

from __future__ import annotations

import importlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from erw.ingest import street_ciq, street_yahoo, terminal_export
from erw.services.bounded import Bounded

# Where the uploaded-documents extractor publishes ``broker_estimates(ticker, run_id) -> (rows, views)``
# (or a dict with "estimates" and "views"). First module found wins.
EXTRACTOR_MODULES = ("erw.services.research_docs", "erw.ingest.research_docs", "erw.services.broker_docs")
_MEMO: Bounded[tuple[str, str], tuple[float, StreetData]] = Bounded(16)
MEMO_SECONDS = 60.0


@dataclass
class StreetData:
    rows: list[dict[str, Any]] = field(default_factory=list)
    views: list[dict[str, Any]] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)  # what was consulted, for the footer
    peer_rows: list[dict[str, Any]] = field(default_factory=list)  # peers' estimates (terminal export)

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


# ------------------------------------------------------------------ Capital IQ exports (per company)
def street_dir() -> Path:
    """Where imported consensus snapshots live: ``data/street`` next to the cache (outside git)."""
    from erw.config import settings

    return settings().cache_dir.parent / "street"


def _ciq_file(ticker: str, base: Path | None = None) -> Path:
    return (base or street_dir()) / f"ciq_{ticker.strip().upper()}.json"


def import_ciq(ticker: str, data: bytes, filename: str, base: Path | None = None) -> dict[str, Any]:
    """Parse a Capital IQ export and keep it as this company's consensus snapshot (replaces the last one).

    Raises ValueError when the file holds no recognisable consensus table."""
    if not ticker:
        raise ValueError("This run has no ticker.")
    parsed = street_ciq.parse(data, filename)
    if not parsed["rows"] and not parsed["views"]:
        raise ValueError(
            "No consensus table found: expected a header row of fiscal years (FY2026, FY Nov-2026 ...) "
            "and rows such as Revenue, EBIT Margin %, EPS, Target Price with Mean / Median / High / Low."
        )
    parsed["ticker"] = ticker.strip().upper()
    path = _ciq_file(ticker, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(parsed, indent=1, default=str), encoding="utf-8")
    clear_memo()
    return parsed


def load_ciq(ticker: str, base: Path | None = None) -> dict[str, Any] | None:
    path = _ciq_file(ticker, base)
    if not ticker or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def remove_ciq(ticker: str, base: Path | None = None) -> bool:
    path = _ciq_file(ticker, base)
    if path.is_file():
        path.unlink()
        clear_memo()
        return True
    return False


def _terminal_file(ticker: str, base: Path | None = None) -> Path:
    return (base or street_dir()) / f"terminal_{ticker.strip().upper()}.json"


def import_terminal(
    ticker: str, data: bytes, filename: str, base: Path | None = None, company: str = ""
) -> dict[str, Any]:
    """Parse a terminal export (the filled template, or a Bloomberg / Capital IQ / FactSet screen exported
    as it is) and add it to this company's snapshot: each part the file holds (company data, consensus,
    peers, multiple history) replaces that part, the others are kept from earlier files. Raises ValueError
    with the reasons when it is refused (then nothing is stored)."""
    if not ticker:
        raise ValueError("This run has no ticker.")
    parsed = terminal_export.parse(data, filename, ticker, company)
    if parsed.get("errors"):
        raise ValueError(" ".join(parsed["errors"]))
    parsed["ticker"] = ticker.strip().upper()
    snap = terminal_export.merge(load_terminal(ticker, base), parsed)
    snap["ticker"] = parsed["ticker"]
    path = _terminal_file(ticker, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snap, indent=1, default=str), encoding="utf-8")
    clear_memo()
    snap["read_now"] = sorted(parsed.get("parts") or {})
    return snap


def load_terminal(ticker: str, base: Path | None = None) -> dict[str, Any] | None:
    path = _terminal_file(ticker, base)
    if not ticker or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def remove_terminal(ticker: str, base: Path | None = None) -> bool:
    path = _terminal_file(ticker, base)
    if path.is_file():
        path.unlink()
        clear_memo()
        return True
    return False


def quarter_lines(ticker: str, base: Path | None = None) -> list[dict[str, Any]]:
    """The terminal export's quarterly consensus in the shape of the brokers' forecast lines
    (``research_docs.forecast_lines``): one line per metric and basis, the export as its one "broker"
    (flagged ``aggregator`` so it is named as a consensus, not a broker)."""
    term = load_terminal(ticker, base)
    if not term:
        return []
    part = (term.get("parts") or {}).get("consensus") or {}
    label = f"{part.get('source') or term.get('source') or 'Terminal export'} consensus"
    lines: dict[tuple[str, str], dict[str, Any]] = {}
    for e in term.get("estimates") or []:
        period = str(e.get("period") or "")
        value = e.get("mean") if e.get("mean") is not None else e.get("median")
        if not period.startswith("Q") or value is None:
            continue
        key = (str(e["metric"]), str(e.get("basis") or ""))
        ln = lines.setdefault(
            key,
            {
                "metric": key[0],
                "label": e.get("label") or key[0],
                "unit": e.get("unit") or "",
                "basis": key[1],
                "aggregator": True,
                "brokers": {label: {}},
                "sources": [
                    {
                        "broker": label,
                        "doc_id": f"terminal:{part.get('filename') or term.get('filename')}",
                        "doc_title": part.get("filename") or term.get("filename"),
                        "report_date": part.get("as_of") or term.get("as_of"),
                        "page": None,
                        "kind": "aggregator",
                    }
                ],
            },
        )
        ln["brokers"][label][period] = value
    return list(lines.values())


def load(
    ticker: str,
    run_id: str | None = None,
    cache_dir: Path | None = None,
    use_yahoo: bool = True,
    yahoo_fetch: Any = None,
    street_base: Path | None = None,
) -> StreetData:
    """Everything the Street chips need for one company (memoised for a minute per run)."""
    ticker = (ticker or "").strip().upper()
    memo_key = (ticker, run_id or "")
    hit = _MEMO.get(memo_key)
    if hit and time.time() - hit[0] < MEMO_SECONDS and yahoo_fetch is None and street_base is None:
        return hit[1]
    data = StreetData()
    if not ticker:
        return data
    rows, views = uploaded(ticker, run_id)
    if rows or views:
        data.rows += rows
        data.views += views
        data.sources.append(f"{len({r.get('doc_id') for r in [*rows, *views]})} uploaded report(s)")
    ciq = load_ciq(ticker, street_base)
    if ciq:
        data.rows += list(ciq.get("rows") or [])
        data.views += list(ciq.get("views") or [])
        data.sources.append(f"Capital IQ export ({ciq.get('filename')}, as of {ciq.get('as_of')})")
    term = load_terminal(ticker, street_base)
    if term:
        rows = list(term.get("rows") or [])
        data.rows += [r for r in rows if not r.get("peer")]
        data.peer_rows += [r for r in rows if r.get("peer")]
        data.views += list(term.get("views") or [])
        files = term.get("files") or [term]
        data.sources += [
            f"{f.get('source')} export ({f.get('filename')}, as of {f.get('as_of')})" for f in files
        ]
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
