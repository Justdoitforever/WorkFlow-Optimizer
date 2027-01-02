"""Everything report exhibits read, gathered once per report from the run's approved stages.

Only approved data enters (the ``inherited`` payloads Stage 6 was built on), plus optional context that
is labelled where it is shown: Street consensus and broker views (uploaded reports, Capital IQ, Yahoo),
reported KPIs from uploaded documents and a share-price history. Money is in $ millions as in the
engine; per-share values in $.

Readers are tolerant of both Stage 3 fact shapes (``erw.engine.history``) and both Stage 4 statement
shapes (the linked model's ``periods`` + line lists, and the older ``{year: {line: value}}``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from erw.domain.models import StageId
from erw.engine.history import SEGMENT_PREFIX, HistoryTable, fy_label, history_table
from erw.services import scorecard as sc

CASES = ("base", "upside", "downside")
# legacy Stage 4 line names -> linked-model names
LEGACY = {"ebit": "operating_income", "fcf": "unlevered_fcf"}
AXIS_TITLES = {"segment": "segment", "product": "product line", "geography": "geography"}
FINANCIAL_PACKS = ("bank", "insur", "financ", "reit", "broker", "asset_manag", "lend")


def short_year(label: str) -> str:
    """ "FY2025" -> "FY25", "FY2026E" -> "FY26E" (report axis labels)."""
    m = re.fullmatch(r"FY(\d{4})([AE]?)", str(label).strip())
    if not m:
        return str(label)
    return f"FY{m.group(1)[2:]}{'E' if m.group(2) == 'E' else ''}"


@dataclass
class Axis:
    """Revenue split on one axis (segments, product lines or geography), history and forecast."""

    axis: str
    title: str
    periods: list[str]  # short labels, history then forecast
    n_hist: int
    members: dict[str, list[float | None]]  # label -> values per period
    sources: list[str] = field(default_factory=list)


@dataclass
class ReportData:
    company: str = ""
    ticker: str = ""
    framing: str = ""
    as_of: str = ""
    hist: HistoryTable = field(default_factory=HistoryTable)
    store_data: dict[str, Any] = field(default_factory=dict)  # a retailer's store figures (Stage 3)
    business: dict[str, Any] = field(default_factory=dict)
    forecast: dict[str, Any] = field(default_factory=dict)
    valuation: dict[str, Any] = field(default_factory=dict)
    view: dict[str, Any] = field(default_factory=dict)
    street_rows: list[dict[str, Any]] = field(default_factory=list)
    broker_views: list[dict[str, Any]] = field(default_factory=list)
    # each broker's rating / target notes, oldest first (erw.services.research_docs.broker_history)
    broker_history: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    street_sources: list[str] = field(default_factory=list)
    kpis: list[dict[str, Any]] = field(default_factory=list)
    # the brokers' forecasts by line (erw.services.research_docs.forecast_lines): read for their quarters
    quarter_lines: list[dict[str, Any]] = field(default_factory=list)
    quarter_lines_error: str = ""  # why the brokers' quarterly figures could not be read ("" = read)
    prices: list[tuple[str, float]] = field(default_factory=list)
    price_source: str = ""
    filings: str = "Company filings (SEC 10-K, XBRL)"
    # our approved estimate versions for this company (erw.services.estimate_history.history_for);
    # None = not loaded (tests, or the records could not be read: then no table, never "first version")
    estimates: dict[str, Any] | None = None
    estimates_error: str = ""

    # ------------------------------------------------------------------ classification
    @property
    def financial(self) -> bool:
        """Banks, insurers and other balance-sheet businesses: no gross margin, no classified balance sheet,
        free cash flow not meaningful. Read from the industry pack when there is one, else from the
        statements' shape."""
        pack = str(self.business.get("industry_pack_id") or "").lower()
        if pack:
            return any(k in pack for k in FINANCIAL_PACKS)
        flows, stocks = self.hist.flows, self.hist.stocks
        return (
            bool(flows.get("revenue"))
            and not flows.get("cogs")
            and not flows.get("gross_profit")
            and not flows.get("operating_income")
            and not stocks.get("current_assets")
        )

    # ------------------------------------------------------------------ history
    @property
    def fy_ends(self) -> list[str]:
        return self.hist.fy_ends

    @property
    def hist_labels(self) -> list[str]:
        return [short_year(fy_label(e)) for e in self.fy_ends]

    def annual(self, item: str) -> list[float | None]:
        return [self.hist.flow(item, e) for e in self.fy_ends]

    def reported_fcf(self) -> list[float | None]:
        """Free cash flow in the reported years: cash from operations - capex, less the capitalised software
        the SaaS template deducts (so a software company's reported FCF is the model's, one definition)."""
        from erw.engine.saas_model import cap_software_by_year  # late: keeps the exhibits import light

        cap = cap_software_by_year(self.forecast)
        return [
            c - abs(x) - cap.get(int(str(e)[:4]), 0.0) if c is not None and x is not None else None
            for c, x, e in zip(self.annual("cfo"), self.annual("capex"), self.fy_ends, strict=False)
        ]

    def forecast_fcf(self, case: str = "base") -> tuple[list[float | None], str]:
        """(free cash flow per estimate year, basis): the forecast's cash from operations - capex, the
        definition the reported years use. ``basis`` is "" then, or "unlevered FCF" for a forecast with no
        cash flow statement, so a table never puts two definitions in one row without saying so."""
        cfo, capex = self.fc_line("cash_from_operations", case), self.fc_line("capex", case)
        out = [
            c - abs(x) if c is not None and x is not None else None for c, x in zip(cfo, capex, strict=False)
        ]
        if any(v is not None for v in out):
            return out, ""
        return self.fc_line("unlevered_fcf", case), "unlevered FCF"

    def capitalises_software(self) -> bool:
        from erw.engine.saas_model import cap_software_by_year

        return bool(cap_software_by_year(self.forecast))

    def year_end(self, item: str) -> list[float | None]:
        return [self.hist.stock(item, e) for e in self.fy_ends]

    def has(self, item: str, n: int = 3) -> bool:
        return sum(v is not None for v in self.annual(item)) >= n

    # ------------------------------------------------------------------ forecast
    def statement(self, case: str = "base") -> dict[str, Any]:
        st = (self.forecast.get("statements") or {}).get(case)
        return st if isinstance(st, dict) else {}

    @property
    def cases(self) -> list[str]:
        return [c for c in CASES if self.statement(c)]

    def fc_periods(self, case: str = "base") -> list[str]:
        st = self.statement(case)
        if "periods" in st:
            return [short_year(p) for p in st["periods"] if not str(p).endswith("A")]
        return [short_year(_legacy_label(k)) for k, v in st.items() if isinstance(v, dict)]

    def fc_line(self, item: str, case: str = "base") -> list[float | None]:
        """Forecast values (estimate years only) for a statement line."""
        st = self.statement(case)
        if "periods" in st:
            periods = list(st["periods"])
            vals: list[Any] | None = None
            if item == "unlevered_fcf":
                vals = st.get("unlevered_fcf")
            else:
                # capital and ratios: the bank template's CET1, NIM, ROTCE, ... (erw.engine.bank_model)
                for part in ("income_statement", "cash_flow", "balance_sheet", "capital", "ratios"):
                    if item in (st.get(part) or {}):
                        vals = st[part][item]
                        break
            if not vals:
                return []
            return [_num(v) for p, v in zip(periods, vals, strict=False) if not str(p).endswith("A")]
        names = {item, *(k for k, v in LEGACY.items() if v == item)}
        out = []
        for _, row in st.items():
            if isinstance(row, dict):
                out.append(next((_num(row[n]) for n in names if n in row), None))
        return out if any(v is not None for v in out) else []

    def combined(self, item: str, case: str = "base") -> tuple[list[str], list[float | None], int]:
        """(labels, values, n_hist): history then base-case forecast for one line."""
        hist = self.annual(item)
        fc = self.fc_line(item, case)
        labels = self.hist_labels + (self.fc_periods(case)[: len(fc)] if fc else [])
        return labels, hist + fc, len(hist)

    # ------------------------------------------------------------------ valuation
    @property
    def price(self) -> float | None:
        return sc.share_price(self.valuation)

    @property
    def weighted(self) -> float | None:
        return sc.weighted_value(self.valuation, self.forecast)

    def case_value(self, case: str) -> float | None:
        """The case's value on the price target's method (bear/bull multiple), else its DCF value."""
        return sc.target_case_value(self.valuation, case)

    @property
    def case_weighted(self) -> float | None:
        """Probability-weighted value on the same basis as ``case_value``."""
        return sc.target_weighted_value(self.valuation, self.forecast)

    @property
    def weights(self) -> dict[str, float]:
        return {
            str(k).lower(): float(v)
            for k, v in (self.forecast.get("case_weights") or {}).items()
            if isinstance(v, (int, float))
        }

    @property
    def target(self) -> float | None:
        t = self.view.get("price_target")
        if isinstance(t, (int, float)):
            return float(t)
        return sc.price_target(self.valuation)  # the approved Stage 5 target until the report sets its own

    # ------------------------------------------------------------------ estimate changes
    def estimate_table(self, settings: str = "") -> Any:
        """The estimate-changes table (erw.engine.estimate_changes.Table) for the approved forecast and
        target, against the last approved version and the baseline ``settings`` names ("baseline: E2").
        None when the version history was not loaded or there is no linked-model forecast."""
        from erw.engine import estimate_changes as ec

        if self.estimates is None:
            return None
        return ec.table_from_history(
            self.estimates,
            self.forecast,
            self.valuation,
            street_rows=[r for r in self.street_rows if isinstance(r, dict)],
            views=self.broker_views,
            financial=self.financial,
            baseline=settings,
        )

    # ------------------------------------------------------------------ segments
    def axes(self) -> list[Axis]:
        """Every revenue split that is worth a chart: at least two lines that add up to revenue (within 5%)
        in the latest year, none above 95% of the total, and at least two years of history."""
        out = []
        if not self.fy_ends:
            return []
        rev_end = self.fy_ends[-1]
        rev = self.hist.flow("revenue", rev_end)
        if not rev:
            return []
        for axis in AXIS_TITLES:
            best: Axis | None = None
            for _head, keys in sorted(self._heads(axis).items()):
                latest: dict[str, float] = {}
                for k in keys:
                    v = self.hist.flow(k, rev_end)
                    if v is not None:
                        latest[k] = v
                if len(latest) < 2 or abs(sum(latest.values()) / rev - 1) > 0.05:
                    continue
                if max(latest.values()) / rev > 0.95 or min(latest.values()) < -0.05 * rev:
                    continue
                ax = self._axis(axis, sorted(latest, key=lambda k: -(latest[k] or 0)))
                if ax and ax.n_hist >= 2 and (best is None or len(ax.members) > len(best.members)):
                    best = ax
            if best:
                out.append(best)
        return out

    def _heads(self, axis: str) -> dict[str, list[str]]:
        heads: dict[str, list[str]] = {}
        for k, ln in self.hist.lines.items():
            parent = str(ln.get("parent") or "") or ".".join(k.split(".")[:4])
            parts = parent.split(".")
            if len(parts) != 4 or not parent.startswith(f"{SEGMENT_PREFIX}{axis}."):
                continue
            concept = parts[3]
            if "revenue" not in concept or "cost" in concept or "percent" in concept:
                continue
            label = str(ln.get("label") or k).lower()
            if "total" in label or ln.get("style") in ("heading", "ratio") or k == parent:
                continue
            heads.setdefault(parent, []).append(k)
        return heads

    def _axis(self, axis: str, keys: list[str], top: int = 6) -> Axis | None:
        labels = self.hist_labels
        members: dict[str, list[float | None]] = {}
        for k in keys:
            members[str(self.hist.lines[k].get("label") or k)] = [self.hist.flow(k, e) for e in self.fy_ends]
        # keep years where every kept line reports
        keep = [i for i in range(len(labels)) if all(v[i] is not None for v in members.values())]
        if len(keep) < 2:
            return None
        members = {m: [v[i] for i in keep] for m, v in members.items()}
        periods = [labels[i] for i in keep]
        n_hist = len(periods)
        # forecast: the linked model's segment lines when it modelled this axis
        seg = (self.statement("base").get("segments") or {}).get("lines") or []
        by_id = {s.get("line_id"): s for s in seg if isinstance(s, dict)}
        if keys and all(k in by_id for k in keys):
            fc_periods = self.fc_periods("base")
            all_periods = list(self.statement("base").get("periods") or [])
            est = [i for i, p in enumerate(all_periods) if not str(p).endswith("A")]
            for k in keys:
                label = str(self.hist.lines[k].get("label") or k)
                vals = by_id[k].get("values") or []
                members[label] = members[label] + [_num(vals[i]) if i < len(vals) else None for i in est]
            periods = periods + fc_periods[: len(est)]
        if len(members) > top:
            names = list(members)
            other = [
                sum(v or 0 for v in vals)
                for vals in zip(*(members[n] for n in names[top - 1 :]), strict=False)
            ]
            members = {n: members[n] for n in names[: top - 1]}
            members["Other"] = list(other)
        sources = sorted({self.hist.sources.get(f"{k}@{e}", "") for k in keys for e in self.fy_ends} - {""})
        return Axis(axis, AXIS_TITLES[axis], periods, n_hist, members, sources)

    # ------------------------------------------------------------------ dates
    def as_of_date(self) -> date:
        try:
            return date.fromisoformat(self.as_of[:10])
        except ValueError:
            return date.today()


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _legacy_label(k: str) -> str:
    m = re.fullmatch(r"FY(\d{2})", str(k))
    return f"FY20{m.group(1)}E" if m else str(k)


def gather(
    inherited: dict[str, Any],
    view: dict[str, Any] | None = None,
    *,
    run_id: str | None = None,
    street: Any = None,
    broker_views: list[dict[str, Any]] | None = None,
    broker_history: dict[str, list[dict[str, Any]]] | None = None,
    kpis: list[dict[str, Any]] | None = None,
    prices: list[tuple[str, float]] | None = None,
    price_source: str = "",
    quarter_lines: list[dict[str, Any]] | None = None,
    quarter_lines_error: str = "",
    estimates: dict[str, Any] | None = None,
    estimates_error: str = "",
) -> ReportData:
    """ReportData from the Stage 6 inherited payloads. Optional sources are passed in (tests, the PDF
    export) or loaded with :func:`load_context` (the app)."""
    brief = inherited.get(StageId.BRIEF.key) or {}
    company = brief.get("company") or {}
    hist = inherited.get(StageId.HISTORY.key) or {}
    d = ReportData(
        company=str(company.get("name") or company.get("ticker") or ""),
        ticker=str(company.get("ticker") or "").upper(),
        framing=str(brief.get("framing") or ""),
        as_of=str(brief.get("as_of_date") or ""),
        hist=history_table([f for f in hist.get("facts") or [] if isinstance(f, dict)]),
        store_data=hist.get("store_data") or {},
        business=inherited.get(StageId.BUSINESS.key) or {},
        forecast=inherited.get(StageId.FORECAST.key) or {},
        valuation=inherited.get(StageId.VALUATION.key) or {},
        view=view or {},
        broker_views=list(broker_views or []),
        broker_history={str(k): list(v or []) for k, v in (broker_history or {}).items()},
        kpis=list(kpis or []),
        prices=list(prices or []),
        price_source=price_source,
        quarter_lines=list(quarter_lines or []),
        quarter_lines_error=quarter_lines_error,
        estimates=estimates,
        estimates_error=estimates_error,
    )
    if street is not None:
        d.street_rows = list(getattr(street, "rows", []) or [])
        d.broker_views = d.broker_views or list(getattr(street, "views", []) or [])
        d.street_sources = list(getattr(street, "sources", []) or [])
    return d


def load_context(ticker: str, run_id: str | None) -> dict[str, Any]:
    """Optional sources for :func:`gather` (Street data, uploaded broker views and KPIs, price history).
    Every part is best-effort: a failure leaves that part empty and its charts are simply not offered."""
    out: dict[str, Any] = {}
    try:
        from erw.services import street

        out["street"] = street.load(ticker, run_id)
    except Exception:  # noqa: BLE001
        pass
    try:
        from erw.services import research_docs

        out["kpis"] = research_docs.reported_kpis(run_id)
    except Exception:  # noqa: BLE001
        pass
    try:
        from erw.services import research_docs

        out["broker_history"] = research_docs.broker_history(run_id)
    except Exception:  # noqa: BLE001
        pass
    if run_id:
        try:
            from erw.services import research_docs

            out["quarter_lines"] = research_docs.forecast_lines(run_id)
        except Exception as exc:  # noqa: BLE001 - reported: the quarterly comparison says it could not be read
            out["quarter_lines_error"] = f"{type(exc).__name__}: {exc}"
        try:  # a terminal export's quarterly consensus, named as such (not as a broker)
            from erw.services import street as street_svc

            out["quarter_lines"] = [*(out.get("quarter_lines") or []), *street_svc.quarter_lines(ticker)]
        except Exception as exc:  # noqa: BLE001 - reported like the brokers' lines
            out["quarter_lines_error"] = f"{type(exc).__name__}: {exc}"
    if run_id:
        try:
            from erw.db.session import get_sessionmaker
            from erw.services import estimate_history

            out["estimates"] = estimate_history.history_for(get_sessionmaker(), ticker, run_id)
        except Exception as exc:  # noqa: BLE001 - reported: the estimate-changes table says it could not be read
            out["estimates_error"] = f"{type(exc).__name__}: {exc}"
    try:
        from erw.config import settings
        from erw.ingest import prices_tiingo

        prices, source = prices_tiingo.weekly(ticker, settings().cache_dir)
        if prices:
            out["prices"], out["price_source"] = prices, source
    except Exception:  # noqa: BLE001
        pass
    return out
