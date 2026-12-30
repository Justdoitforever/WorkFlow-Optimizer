"""Earnings update: a new run built from a company's approved run when new results are on SEC EDGAR.

:func:`create` is the analyst's one click ("Create update"). It needs a check that found new results
(:mod:`erw.services.new_filings`): when EDGAR could not be read, or nothing new was filed, it creates
nothing and says so. Otherwise it starts a run of type ``earnings_update`` linked to the approved run
(``run_update``), and:

* **Stages 1 and 2** (the brief and the business) are carried over from the approved run and approved
  again with a note that says so: nothing in them changed, the analyst approved them before, and the
  click that creates the update is the analyst's. If one of them no longer passes its approval checks it
  is left as a draft for the analyst.
* **Stage 3** starts as a draft holding the approved history. The Stage 3 agent proposes only the periods
  it does not hold yet (the new quarter), and Run all accepts the figures that equal SEC XBRL.
* **Stages 4 to 6** start, when the analyst gets to them, from the approved run's payload for that stage
  (:func:`seed`, called by ``StageWorkflow`` for a stage's first draft): the assumptions, the valuation
  method and inputs, the rating and the risks are carried, never reset. The Stage 4 agent then rolls the
  model forward (the reported quarter replaces its estimate, ``schedules.current_year``), and the earlier
  approved forecast stays the baseline of the estimate-changes table
  (:mod:`erw.services.estimate_history` reads every approved version of the company).
* **Stage 6** is laid out as the short update note (layout ``earnings_update``,
  :mod:`erw.services.report_draft.update`).

Nothing is approved beyond Stages 1 and 2, and nothing is drafted when there are no new results.

The comparisons the note makes are computed here, pure and testable: :func:`results` (the new quarter or
year against our earlier estimate and the Street's), :func:`guidance_changes`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median
from typing import Any

from erw.db.tables_auto import RunUpdateRow
from erw.domain.models import RunType, StageId, utcnow
from erw.engine import basis as bs
from erw.engine import quarters as qt

UPDATE_LAYOUT = "earnings_update"
CARRIED_APPROVED = (StageId.BRIEF, StageId.BUSINESS)
# Stage 6 fields that carry into the update note: the standing view. The text, the target and the dated
# catalysts are written afresh from the updated model.
VIEW_CARRIED = (
    "rating_or_conviction",
    "position_size",
    "risks",
    "thesis_breaks",
    "kpis_to_monitor",
    "disclaimer",
)
IN_LINE = 0.005  # within half a percent of an estimate is "in line"


class UpdateError(Exception):
    """An update could not be created; the message is for the analyst."""


# ------------------------------------------------------------------ what was reported
@dataclass(frozen=True)
class Line:
    key: str  # Stage 3 line
    label: str
    unit: str  # usd_m | usd
    street_metric: str
    basis: str  # "" when the figure is the same on a GAAP and an adjusted basis
    estimate_key: str  # the line in engine.estimate_changes.headline
    per_share: bool = False


LINES: tuple[Line, ...] = (
    Line("revenue", "Revenue", "usd_m", "revenue", "", "revenue"),
    Line("operating_income", "Operating income, GAAP", "usd_m", "", bs.GAAP, "operating_income"),
    Line("net_income", "Net income, GAAP", "usd_m", "", bs.GAAP, "net_income"),
    Line("eps_diluted", "Diluted EPS, GAAP", "usd", "eps", bs.GAAP, "eps_gaap", per_share=True),
)


@dataclass
class ResultRow:
    line: Line
    actual: float
    year_ago: float | None = None
    ours: float | None = None
    ours_how: str = ""  # how our estimate was made, or why there is none
    street: float | None = None
    street_n: int = 0
    street_note: str = ""  # why no Street figure is compared
    unaudited: bool = False  # the figure is from the earnings release, not from a 10-Q or 10-K

    def _gap(self, other: float | None) -> float | None:
        if other is None:
            return None
        if self.line.per_share:
            return self.actual - other
        return self.actual / other - 1 if other else None

    @property
    def vs_ours(self) -> float | None:
        return self._gap(self.ours)

    @property
    def vs_street(self) -> float | None:
        return self._gap(self.street)

    @property
    def growth(self) -> float | None:
        if self.year_ago is None or not self.year_ago or self.line.per_share:
            return None
        return self.actual / abs(self.year_ago) - (1 if self.year_ago > 0 else -1)


@dataclass
class Results:
    period: str  # "Q3 FY2026" or "FY2026"
    quarter: bool
    rows: list[ResultRow] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def unaudited(self) -> list[str]:
        """The lines whose figure is from the earnings release (unaudited), by label."""
        return [r.line.label for r in self.rows if r.unaudited]


def verdict(gap: float | None, per_share: bool = False) -> str:
    """ "above" | "below" | "in line with", for a gap to an estimate."""
    if gap is None:
        return ""
    if abs(gap) <= (0.005 if per_share else IN_LINE):
        return "in line with"
    return "above" if gap > 0 else "below"


def unaudited(source: Any) -> bool:
    """True for a Stage 3 figure read from an earnings release (not from a 10-Q or 10-K)."""
    from erw.ingest.release_tables import MARK

    return MARK in str(source or "")


def _facts(history: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The history's fact rows, filed figures first: where a release and a 10-Q or 10-K both give a
    cell, the filed one is the one read (the readers below take the first row per cell)."""
    rows = [f for f in (history or {}).get("facts") or [] if isinstance(f, dict)]
    return sorted(rows, key=lambda f: unaudited(f.get("source")))


def _fy_ends(history: dict[str, Any] | None) -> list[str]:
    ends = set()
    for f in _facts(history):
        m = qt.FULL_YEAR.match(str(f.get("period") or "").strip())
        if m and f.get("status", "approved") == "approved":
            ends.add(m.group(2))
    return sorted(ends)


def _annual(history: dict[str, Any] | None, item: str) -> dict[int, float]:
    from erw.engine.statements import item_key

    out: dict[int, float] = {}
    for f in _facts(history):
        if f.get("status", "approved") != "approved" or item_key(str(f.get("line_item") or "")) != item:
            continue
        m = qt.FULL_YEAR.match(str(f.get("period") or "").strip())
        v = qt._millions(f)
        if m and v is not None:
            out.setdefault(int(m.group(2)[:4]), v)
    return out


def _annual_sources(history: dict[str, Any] | None, item: str) -> dict[int, str]:
    """The source of each fiscal year's figure in :func:`_annual` (same row per year)."""
    from erw.engine.statements import item_key

    out: dict[int, str] = {}
    for f in _facts(history):
        if f.get("status", "approved") != "approved" or item_key(str(f.get("line_item") or "")) != item:
            continue
        m = qt.FULL_YEAR.match(str(f.get("period") or "").strip())
        if m and qt._millions(f) is not None:
            out.setdefault(int(m.group(2)[:4]), str(f.get("source") or ""))
    return out


def _street(
    rows: list[dict[str, Any]], line: Line, period: str, before: str
) -> tuple[float | None, int, str]:
    """The Street's figure for a line and period from notes dated before the results: (median, how many
    brokers, why not). A figure on another accounting basis, or with no date, is never compared."""
    if not line.street_metric:
        return None, 0, ""
    quarter = qt.qkey(period) != (0, 0)
    mine = []
    for r in rows:
        if not isinstance(r, dict) or r.get("peer") or r.get("metric") != line.street_metric:
            continue
        p = str(r.get("period") or "").replace(" ", "")
        same = qt.qkey(str(r.get("period") or "")) == qt.qkey(period) if quarter else p == period
        if same and isinstance(r.get("value"), (int, float)) and not isinstance(r.get("value"), bool):
            mine.append(r)
    if not mine:
        return None, 0, f"no Street estimate for {period} in the documents and exports loaded"
    if line.basis:
        on_basis = [r for r in mine if r.get("basis") == line.basis]
        if not on_basis:
            return (
                None,
                0,
                f"the Street's {period} figures are not on a {bs.label(line.basis)} basis, so no beat or "
                "miss is stated against the reported figure",
            )
        mine = on_basis
    dated = [r for r in mine if str(r.get("report_date") or "") and str(r["report_date"]) < before]
    if not dated:
        return None, 0, f"no Street estimate for {period} dated before the results ({before})"
    latest: dict[str, dict[str, Any]] = {}
    for r in dated:
        who = str(r.get("broker") or "?")
        if who not in latest or str(r["report_date"]) > str(latest[who]["report_date"]):
            latest[who] = r
    return median(float(r["value"]) for r in latest.values()), len(latest), ""


def results(
    history: dict[str, Any] | None,
    base_history: dict[str, Any] | None,
    base_forecast: dict[str, Any] | None = None,
    base_valuation: dict[str, Any] | None = None,
    street_rows: list[dict[str, Any]] | None = None,
    released: str = "",
) -> Results | None:
    """The newest period the approved history holds that the earlier run's history did not, line by line,
    against our earlier estimate and the Street's. None when the history holds no new period (nothing is
    compared, and the note says so). ``released``: the date the results were filed (YYYY-MM-DD)."""
    from erw.engine import estimate_changes as ec

    facts, old = _facts(history), _facts(base_history)
    if not facts:
        return None
    ends = _fy_ends(history)
    now_q = qt.quarterly(facts, "revenue", ends)
    old_q = qt.quarterly(old, "revenue", _fy_ends(base_history) or ends)
    # New = later than anything the earlier run held. A period the earlier run simply did not list (an
    # older quarter the agent has added since) is not a result to report, and where the earlier run's
    # periods cannot be read at all nothing is called new.
    old_years = set(_annual(base_history, "revenue"))
    last_year = max(old_years, default=None)
    new_years = sorted(y for y in _annual(history, "revenue") if last_year is not None and y > last_year)
    last_q = max((qt.qkey(k) for k in old_q), default=None)
    if last_q is None and last_year is not None:
        last_q = (last_year, 4)  # no quarters before: a quarter is new when it follows the last full year
    new_quarters = sorted(
        (k for k in now_q if last_q is not None and qt.qkey(k) > last_q and k not in old_q), key=qt.qkey
    )
    street_rows = street_rows or []
    before = released or "9999-12-31"
    head = ec.headline(base_forecast, base_valuation) if base_forecast else {"values": {}}

    if new_years:
        year = new_years[-1]
        out = Results(f"FY{year}", quarter=False)
        for line in LINES:
            annual = _annual(history, line.key)
            if year not in annual:
                continue
            row = ResultRow(line, annual[year], annual.get(year - 1))
            row.unaudited = unaudited(_annual_sources(history, line.key).get(year))
            ours = (head.get("values") or {}).get(line.estimate_key, {}).get(year)
            if ours is not None:
                row.ours, row.ours_how = float(ours), "our earlier approved base case"
            else:
                row.ours_how = f"our earlier model had no {line.label.split(',')[0].lower()} for FY{year}"
            row.street, row.street_n, row.street_note = _street(street_rows, line, f"FY{year}", before)
            out.rows.append(row)
        return out if out.rows else None

    if not new_quarters:
        return None
    label = new_quarters[-1]
    fy, q = qt.qkey(label)
    out = Results(label, quarter=True)
    block = ((base_forecast or {}).get("schedules") or {}).get("current_year") or {}
    est = qt.estimate(block, (base_forecast or {}).get("guidance_track") or [], "base") if block else None
    for line in LINES:
        series = qt.quarterly(facts, line.key, ends)
        cell = series.get(label)
        if cell is None:
            continue
        if cell.get("derived") and line.per_share:
            out.notes.append(
                f"{line.label} for {label} is not reported on its own (the annual report gives the year), "
                "and a per-share figure is not derived by subtraction"
            )
            continue
        prior = series.get(qt.qlabel(q, fy - 1))
        row = ResultRow(line, float(cell["value"]), float(prior["value"]) if prior else None)
        row.unaudited = unaudited(cell.get("source"))
        if line.key == "revenue" and est and label in (est.get("remaining") or {}):
            row.ours = float(est["remaining"][label])
            row.ours_how = str((est.get("methods") or {}).get(label) or "our earlier approved base case")
        else:
            row.ours_how = (
                f"our earlier model had no quarterly estimate of {line.label.split(',')[0].lower()} for "
                f"{label} (it forecasts years)"
            )
        row.street, row.street_n, row.street_note = _street(street_rows, line, label, before)
        out.rows.append(row)
    return out if out.rows else None


# ------------------------------------------------------------------ guidance
@dataclass(frozen=True)
class GuidanceChange:
    metric: str
    period: str
    kind: str  # new | raised | lowered | narrowed | widened | unchanged | withdrawn
    now: dict[str, Any] | None
    before: dict[str, Any] | None

    @property
    def doc_id(self) -> str:
        return str((self.now or self.before or {}).get("doc_id") or "")


def _mid(g: dict[str, Any]) -> tuple[float | None, float | None, float | None]:
    def num(v: Any) -> float | None:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    lo, hi, val = num(g.get("low")), num(g.get("high")), num(g.get("value"))
    if val is None and lo is not None and hi is not None:
        val = (lo + hi) / 2
    return val, lo if lo is not None else val, hi if hi is not None else val


def _latest(track: list[dict[str, Any]] | None) -> dict[tuple[str, str, str], dict[str, Any]]:
    """The newest row per (metric, period, basis). GAAP and non-GAAP guidance for the same line are two
    rows and are never merged or compared with each other."""
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    for g in track or []:
        if not isinstance(g, dict) or _mid(g)[0] is None:
            continue
        key = (
            str(g.get("metric") or "").lower(),
            str(g.get("period") or "").replace(" ", "").upper(),
            str(g.get("basis") or "").lower(),
        )
        if not key[0] or not key[1]:
            continue
        if key not in out or str(g.get("report_date") or "") >= str(out[key].get("report_date") or ""):
            out[key] = g
    return out


def guidance_changes(
    now: list[dict[str, Any]] | None, before: list[dict[str, Any]] | None
) -> list[GuidanceChange]:
    """Accepted guidance in the updated model against the earlier approved model, by metric and period.
    Unchanged rows are included (the note says guidance was reiterated); a period only the earlier model
    had is "withdrawn" only in the sense that the updated model holds no guidance for it."""
    a, b = _latest(now), _latest(before)
    out: list[GuidanceChange] = []
    for key in sorted(set(a) | set(b), key=lambda k: (k[1], k[0], k[2])):
        g, old = a.get(key), b.get(key)
        if g is None:
            out.append(GuidanceChange(key[0], key[1], "withdrawn", None, old))
            continue
        if old is None:
            out.append(GuidanceChange(key[0], key[1], "new", g, None))
            continue
        mid, lo, hi = _mid(g)
        omid, olo, ohi = _mid(old)
        assert mid is not None and omid is not None and lo is not None and hi is not None
        assert olo is not None and ohi is not None
        tol = max(abs(omid), 1.0) * 0.0005
        if abs(mid - omid) > tol:
            kind = "raised" if mid > omid else "lowered"
        elif abs((hi - lo) - (ohi - olo)) > tol:
            kind = "narrowed" if (hi - lo) < (ohi - olo) else "widened"
        else:
            kind = "unchanged"
        out.append(GuidanceChange(key[0], key[1], kind, g, old))
    return out


# ------------------------------------------------------------------ the link, and what a stage starts from
def link(session: Any, run_id: str) -> RunUpdateRow | None:
    return session.get(RunUpdateRow, run_id)  # type: ignore[no-any-return]


def roll(stage: StageId, payload: dict[str, Any]) -> dict[str, Any]:
    """The approved run's payload as the update's first draft of ``stage``. Pure. Stages 3 to 5 carry
    whole (the agents add the new period and re-propose what depends on it). Stage 6 keeps the standing
    view and becomes the update note: its text, target and catalysts are drafted afresh."""
    if stage != StageId.VIEW:
        return dict(payload)
    out = {k: payload[k] for k in VIEW_CARRIED if k in payload}
    out["layout"] = UPDATE_LAYOUT
    return out


@dataclass
class Seed:
    payload: dict[str, Any]
    note: str
    overrides: dict[str, Any] = field(default_factory=dict)
    user_inputs: list[Any] = field(default_factory=list)
    inherited: dict[str, Any] | None = None  # the approved stages the carried payload was written on


def revalued(payload: dict[str, Any], forecast_row: Any) -> tuple[dict[str, Any], str]:
    """The carried valuation recalculated on the update run's approved forecast, with the inputs the
    analyst approved (methods, weights, discount rate, multiples: none is changed here). A valuation typed
    by hand has no inputs to recalculate from and is carried as it is; so is one the engine cannot
    recalculate, and the note says so (Stage 5 then asks for Calculate before it can be approved)."""
    inputs = payload.get("inputs")
    forecast = dict(forecast_row.payload_json or {}) if forecast_row is not None else {}
    if not inputs or not forecast:
        if not inputs:
            return payload, (
                "valuation carried as approved: it holds no engine inputs (typed by hand), so it was not "
                "recalculated on the new forecast and is yours to revise"
            )
        return payload, "valuation carried as approved"
    from erw.engine import valuation as val

    try:
        out = val.compute(forecast, inputs)
    except Exception as exc:  # noqa: BLE001 - the carried valuation stays, marked out of date by Stage 5
        return payload, f"not recalculated on the new forecast ({type(exc).__name__}: {exc}): press Calculate"
    return {**payload, **out}, "recalculated on the new forecast with the inputs you approved"


def rolled_forecast(payload: dict[str, Any], history_row: Any) -> tuple[dict[str, Any], str]:
    """The carried forecast's assumptions moved onto the forecast years the update's approved history
    gives (the roll-forward of a model). For each driver the analyst approved:

    * the years still forecast keep the analyst's values;
    * a year that has since been reported drops out;
    * a forecast year the earlier model did not reach takes the last year's value, and the driver's
      rationale says so (an assumption for the analyst to edit, as the horizon moves out by a year);
    * a driver with no value for any of the forecast years (typed for other periods, or in a form the
      model cannot read) is left out, so the Stage 4 agent proposes its history-anchored default instead.

    When the forecast years cannot be worked out, the assumptions are carried as they are and the note
    says so."""
    rows = payload.get("assumptions")
    facts = (dict(history_row.payload_json or {}) if history_row is not None else {}).get("facts") or []
    if not isinstance(rows, list) or not rows:
        return payload, "no assumptions to roll forward"
    from erw.engine.history import base_year, history_table

    try:
        base = base_year(history_table(facts))
    except Exception as exc:  # noqa: BLE001 - reported in the stage's note; nothing is changed
        return payload, f"assumptions carried as approved: the base year could not be read ({exc})"
    periods = list((base or {}).get("periods") or [])
    if not periods:
        return payload, "assumptions carried as approved: Stage 3 gives no base year to roll them onto"
    kept: list[Any] = []
    dropped: set[str] = set()
    extended: set[str] = set()
    for row in rows:
        values = row.get("values") if isinstance(row, dict) else None
        if not isinstance(values, dict) or not any(p in values for p in periods):
            dropped.add(str(row.get("driver") if isinstance(row, dict) else row))
            continue
        last = next(values[p] for p in reversed(list(values)) if p in periods)
        new_values: dict[str, Any] = {}
        added: list[str] = []
        for p in periods:
            if p in values:
                new_values[p] = last = values[p]
            else:
                new_values[p] = last
                added.append(p)
        new_row = {**row, "values": new_values}
        if added:
            extended.add(str(row.get("driver")))
            new_row["rationale"] = (
                f"{str(row.get('rationale') or '').rstrip('. ')}. {', '.join(added)} added at the earnings "
                "update: the nearest year's value carried, to be reviewed."
            ).lstrip(". ")
        kept.append(new_row)
    how = [f"{len(kept)} assumption row(s) kept on {periods[0]} to {periods[-1]}"]
    if extended:
        how.append(f"{len(extended)} driver(s) extended to the new forecast years at the nearest value")
    if dropped:
        how.append(
            f"{len(dropped)} driver(s) not carried because they hold no value for these years "
            f"({', '.join(sorted(dropped)[:6])}{'…' if len(dropped) > 6 else ''}): the agent proposes them"
        )
    out = {**payload, "assumptions": kept}
    # the year-in-progress block is the earlier run's: once its year is reported it is not carried (the
    # model would set the new first forecast year to last year's estimate); the agents propose the new one
    schedules = payload.get("schedules") or {}
    block = schedules.get("current_year") or {}
    if block and not qt.same_year(block, base):
        out["schedules"] = {k: v for k, v in schedules.items() if k not in ("current_year", "quarters")}
        how.append(
            f"the year-in-progress figures for {qt.block_year(block)} are not carried: that year is "
            f"reported, and the Stage 4 agents propose {periods[0][:6]}'s own quarters or guidance"
        )
    return out, "; ".join(how)


def seed(repo: Any, run_id: str, stage: StageId) -> Seed | None:
    """What the first draft of ``stage`` in an update run starts from: the payload of the approved run it
    updates (:func:`roll`) and the inputs the analyst added to that stage there. None for any other
    run, or when that run has no approved output of the stage."""
    from erw.domain.models import StageInput

    row = link(repo.s, run_id)
    if row is None:
        return None
    base = repo.approved(row.base_run_id, stage)
    if base is None:
        return None
    had = StageInput.model_validate(base.input_json)
    payload = roll(stage, dict(base.payload_json or {}))
    note = f"carried from the approved run {row.base_run_id} (v{base.version}) for the earnings update"
    if stage == StageId.FORECAST:
        payload, how = rolled_forecast(payload, repo.approved(run_id, StageId.HISTORY))
        note += f"; {how}"
    if stage == StageId.VALUATION:
        payload, how = revalued(payload, repo.approved(run_id, StageId.FORECAST))
        note += f"; {how}"
    return Seed(
        payload,
        note,
        dict(had.overrides),
        list(had.user_inputs),
        dict(had.inherited),
    )


def carry_documents(base_run_id: str, run_id: str, base: Any = None) -> int:
    """Copy the approved run's uploaded documents (broker reports, transcripts, exports) to the update
    run, so its Street figures, guidance and call readings start from the same evidence. Returns how
    many were copied. Raises ``OSError`` when the store cannot be read or written."""
    import json
    import shutil

    from erw.services import research_docs

    src, dst = research_docs._dir(base_run_id, base), research_docs._dir(run_id, base)
    if not src.exists():
        return 0
    dst.mkdir(parents=True, exist_ok=True)
    n = 0
    for path in sorted(src.iterdir()):
        target = dst / path.name
        if target.exists():
            continue
        if path.is_dir():
            shutil.copytree(path, target)
            continue
        if path.suffix == ".json" and path.name.startswith("doc_"):
            rec = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(rec, dict) and rec.get("run_id") == base_run_id:
                rec["run_id"] = run_id
            target.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            n += 1
        else:
            shutil.copy2(path, target)
    return n


def context(run_id: str | None, session_factory: Any = None) -> dict[str, Any] | None:
    """What the update note needs about the run it updates: the filings, and the earlier approved
    history, forecast, valuation and view. None when ``run_id`` is not an update run."""
    if not run_id:
        return None
    if session_factory is None:
        from erw.db.session import get_sessionmaker

        session_factory = get_sessionmaker()
    from erw.services.repository import Repository

    with session_factory() as s:
        row = link(s, run_id)
        if row is None:
            return None
        repo = Repository(s)
        base: dict[str, Any] = {}
        approved_at = ""
        for stage in (StageId.HISTORY, StageId.FORECAST, StageId.VALUATION, StageId.VIEW):
            out = repo.approved(row.base_run_id, stage)
            base[stage.key] = dict(out.payload_json or {}) if out is not None else {}
            if out is not None and stage == StageId.VIEW:
                when = getattr(out, "approved_at", None) or getattr(out, "created_at", None)
                approved_at = when.date().isoformat() if when else ""
        try:
            title = repo.get_run(row.base_run_id).title
        except Exception:  # noqa: BLE001 - the earlier run's title is a label only
            title = row.base_run_id
        return {
            "base_run_id": row.base_run_id,
            "base_title": title,
            "base_approved": approved_at,
            "since": row.since,
            "filings": list(row.filings or []),
            "base": base,
        }


# ------------------------------------------------------------------ creating the update
@dataclass
class Created:
    run_id: str
    message: str
    carried: list[int] = field(default_factory=list)  # stages carried over as approved
    held: dict[int, str] = field(default_factory=dict)  # stage -> why it was left as a draft
    documents: int = 0  # uploaded documents copied from the approved run
    documents_error: str = ""


def create(wf: Any, runs: Any, base_run_id: str, check: Any = None) -> Created:
    """Create the update run for ``base_run_id`` (a company's latest completed run). ``check``: the
    :class:`erw.services.new_filings.FilingCheck` to act on (default: the stored one). Raises
    :class:`UpdateError`, creating nothing, when EDGAR could not be checked or shows no new results."""
    from erw.services import new_filings as nf
    from erw.services.repository import Repository
    from erw.services.stale import WorkflowError

    factory = wf.Session
    if check is None:
        notice = nf.notice_for_run(factory, base_run_id)
        check = notice.check if notice is not None else None
    if check is None:
        raise UpdateError("Check SEC EDGAR for new results first (Check for updates).")
    if not check.ok:
        raise UpdateError(f"No update was created: {check.sentence()} Nothing is drafted on a guess.")
    if not check.filings:
        raise UpdateError(f"No results yet: {check.sentence()} No update was created and nothing is drafted.")
    with factory() as s:
        repo = Repository(s)
        base = repo.get_run(base_run_id)
        missing = [int(st) for st in StageId if repo.approved(base_run_id, st) is None]
        payloads = {
            st: dict(repo.approved(base_run_id, st).payload_json or {})  # type: ignore[union-attr]
            for st in CARRIED_APPROVED
            if int(st) not in missing
        }
    if missing:
        raise UpdateError(
            "An update starts from a completed run: this one has no approved Stage "
            + ", ".join(str(n) for n in missing)
            + "."
        )
    newest = check.filings[0]
    what = "results" if newest.is_release else newest.form
    title = f"{base.ticker or base.title} update: {what} filed {newest.filed}"
    run = runs.start(title, base.ticker, run_type=RunType.EARNINGS_UPDATE, framing=base.framing)
    with factory.begin() as s:
        s.add(
            RunUpdateRow(
                run_id=run.run_id,
                base_run_id=base_run_id,
                ticker=base.ticker,
                since=check.since,
                filings=[
                    {
                        "form": f.form,
                        "accession": f.accession,
                        "filed": f.filed,
                        "report_date": f.report_date,
                        "items": f.items,
                        "url": f.url,
                        "label": f.label,
                    }
                    for f in check.filings
                ],
                created_at=utcnow(),
            )
        )
    out = Created(run.run_id, "")
    try:
        out.documents = carry_documents(base_run_id, run.run_id)
    except (OSError, ValueError) as exc:
        out.documents_error = f"{type(exc).__name__}: {exc}"
    for st in CARRIED_APPROVED:
        note = (
            f"Carried over unchanged from the approved run “{base.title}” ({base_run_id}) for the earnings "
            "update: nothing in it was changed."
        )
        wf.create_draft(run.run_id, st, payloads[st], note=note)
        try:
            wf.approve_stage(run.run_id, st, note=note)
            out.carried.append(int(st))
        except WorkflowError as exc:
            out.held[int(st)] = str(exc)
            break  # a later stage cannot be carried on top of one that is not approved
    if len(out.carried) == len(CARRIED_APPROVED):
        wf.create_draft(
            run.run_id, StageId.HISTORY, note=f"approved history of {base_run_id}; new periods to add"
        )
    parts = [f"Update run created for {check.sentence()[:-1].replace('New since', 'the filings since')}."]
    if out.carried:
        parts.append(
            f"Stage{'s' if len(out.carried) > 1 else ''} {' and '.join(str(n) for n in out.carried)} carried "
            "over as approved, unchanged."
        )
    for n, why in out.held.items():
        parts.append(f"Stage {n} was carried as a draft, not approved: {why}")
    if out.documents:
        parts.append(f"{out.documents} uploaded document{'s' if out.documents != 1 else ''} carried over.")
    if out.documents_error:
        parts.append(
            f"The approved run's uploaded documents could not be carried over ({out.documents_error}): "
            "upload them again for Street figures and guidance."
        )
    if not nf.has_statements(check.filings):
        parts.append(
            "Only the earnings release is filed so far: Stage 3 reads its figures, marked unaudited, and the "
            "10-Q or 10-K replaces them when it is filed."
        )
    parts.append("Press Run all to add the new period and roll the model forward.")
    out.message = " ".join(parts)
    return out
