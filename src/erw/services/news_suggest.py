"""Suggested updates: what a news item touches in the analyst's research, and the action to offer.

Nothing is applied here. :func:`suggest` maps an item to suggestions the bubble shows as buttons, each
naming the stage (or the M&A tab, or the earnings-update flow) and why:

* the general event types' targets are in :data:`erw.ingest.news_events.EVENTS`; an industry event's
  are in the industry library (stored on the item when it was classified);
* results or a 10-Q for a company with a completed run offer the existing earnings update
  (:mod:`erw.services.update_run`), or open the update run already made for it;
* a company on the watchlist with no run gets one suggestion: start a run;
* an item whose filing date is not after the filings the approved run is built on is "already in your
  research"; an event type that touches nothing says so.

:func:`research` reads where each company's research stands with small queries (no stage payloads).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from erw.db.tables import ResearchRunRow, StageOutputRow
from erw.db.tables_auto import FilingCheckRow, RunUpdateRow
from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.ingest import news_events as ne
from erw.services.news import Item, norm_ticker

STAGE, UPDATE, OPEN_RUN, START, MNA, NONE = "stage", "update", "open_run", "start", "mna", "none"


@dataclass(frozen=True)
class Research:
    """Where one company's research stands."""

    ticker: str
    run_id: str  # the run a stage link opens: the newest run still in progress, else the latest completed
    title: str = ""
    done: bool = False  # that run is completed (Stage 6 approved)
    master_run_id: str = ""  # the latest completed run ("" when none)
    update_run_id: str = ""  # an update run already made from the master
    data_date: str = ""  # the newest filing the master's approved history is built on, when known


@dataclass(frozen=True)
class Suggestion:
    action: str  # stage | update | open_run | start | mna | none
    label: str  # the button (or, for "none", the statement)
    why: str
    stage: int = 0
    run_id: str = ""
    ticker: str = ""


def research(session_factory: Any) -> dict[str, Research]:
    """Ticker -> where its research stands, for every company with a run."""
    with session_factory() as s:
        runs = s.execute(
            select(
                ResearchRunRow.run_id, ResearchRunRow.ticker, ResearchRunRow.title, ResearchRunRow.created_at
            )
        ).all()
        stage6: dict[str, tuple[int, str, Any]] = {}
        for run_id, version, status, approved_at in s.execute(
            select(
                StageOutputRow.run_id,
                StageOutputRow.version,
                StageOutputRow.status,
                StageOutputRow.approved_at,
            ).where(StageOutputRow.stage == int(StageId.VIEW))
        ):
            if run_id not in stage6 or version > stage6[run_id][0]:
                stage6[run_id] = (version, status, approved_at)
        updates = s.execute(
            select(RunUpdateRow.run_id, RunUpdateRow.base_run_id, RunUpdateRow.created_at)
        ).all()
        checks = {r.ticker: (r.run_id, r.since) for r in s.scalars(select(FilingCheckRow))}
    by_ticker: dict[str, list[Any]] = {}
    for row in runs:
        t = norm_ticker(row.ticker)
        if t:
            by_ticker.setdefault(t, []).append(row)
    out: dict[str, Research] = {}
    for ticker, rows in by_ticker.items():
        rows.sort(key=lambda r: r.created_at)
        done = [r for r in rows if stage6.get(r.run_id, (0, "", None))[1] == "approved"]
        done.sort(key=lambda r: (str(stage6[r.run_id][2] or ""), r.created_at))
        master = done[-1] if done else None
        open_runs = [r for r in rows if r not in done]
        target = open_runs[-1] if open_runs else master
        assert target is not None
        update = ""
        if master is not None:
            mine = sorted((u for u in updates if u.base_run_id == master.run_id), key=lambda u: u.created_at)
            update = mine[-1].run_id if mine else ""
        check = checks.get(ticker)
        out[ticker] = Research(
            ticker=ticker,
            run_id=target.run_id,
            title=target.title,
            done=target is master,
            master_run_id=master.run_id if master is not None else "",
            update_run_id=update,
            data_date=check[1] if check and master is not None and check[0] == master.run_id else "",
        )
    return out


def _stage_name(n: int) -> str:
    try:
        return STAGES[StageId(n)].title  # "4. Forecast"
    except (ValueError, KeyError):
        return f"Stage {n}"


def affects(item: Item) -> list[ne.Affect]:
    """What the item touches, the main event type's targets first, each target once."""
    industry = item.detail.get("industry")
    found: list[ne.Affect] = []
    if isinstance(industry, dict):
        found += [(a.get("stage"), str(a.get("why") or "")) for a in industry.get("affects") or []]
    for tag in item.tags:
        if tag in ne.EVENTS:
            found += list(ne.EVENTS[tag].affects)
    seen: set[Any] = set()
    out = []
    for target, why in found:
        if target not in seen:
            seen.add(target)
            out.append((target, why))
    return out


def suggest(item: Item, res: Research | None) -> list[Suggestion]:
    """The updates to offer for one item. Always at least one entry: when nothing is affected, a "none"
    suggestion says so."""
    t = item.ticker
    targets = affects(item)
    if res is None:
        return [
            Suggestion(
                START,
                f"Start a research run on {t}",
                f"{t} is on your watchlist with no research yet, so there is nothing to update. A run "
                "started now reads this news with the company's other filings.",
                ticker=t,
            )
        ]
    if not targets:
        return [
            Suggestion(
                NONE,
                "Nothing in your research is affected",
                f"A {item.label.lower()} changes no input of the model or the report.",
                ticker=t,
            )
        ]
    out: list[Suggestion] = []
    for target, why in targets:
        if target == "update":
            out.append(_update(item, res, why))
        elif target == "mna":
            out.append(Suggestion(MNA, "Open the M&A tab", why, ticker=t))
        elif isinstance(target, int) and 1 <= target <= 6:
            where = "the approved run" if res.done else "the run in progress"
            out.append(
                Suggestion(
                    STAGE,
                    f"Open Stage {_stage_name(target)}",
                    f"{why} Opens {where}, “{res.title}”.",
                    stage=target,
                    run_id=res.run_id,
                    ticker=t,
                )
            )
    return out or [Suggestion(NONE, "Nothing in your research is affected", "", ticker=t)]


def _update(item: Item, res: Research, why: str) -> Suggestion:
    t = item.ticker
    if res.update_run_id and res.run_id == res.update_run_id:
        return Suggestion(
            OPEN_RUN,
            "Open the update run",
            f"{why} An earnings-update run is already in progress for the approved run.",
            run_id=res.update_run_id,
            ticker=t,
        )
    if not res.master_run_id or not res.done:
        return Suggestion(
            STAGE,
            f"Open Stage {_stage_name(3)}",
            "New reported figures: the run in progress reads them when Stage 3's agent is run again. "
            f"Opens “{res.title}”.",
            stage=3,
            run_id=res.run_id,
            ticker=t,
        )
    if res.data_date and item.event_date <= res.data_date:
        return Suggestion(
            NONE,
            "Already in your research",
            f"The approved run is built on filings up to {res.data_date}, which includes this one.",
            ticker=t,
        )
    if res.update_run_id:
        return Suggestion(
            OPEN_RUN,
            "Open the update run",
            f"{why} An earnings-update run already exists for the approved run.",
            run_id=res.update_run_id,
            ticker=t,
        )
    return Suggestion(
        UPDATE,
        "Run the earnings update",
        f"{why} Creates a new run from the approved one (Stages 1 and 2 carried over) and starts Run all; "
        "nothing in the approved run changes.",
        run_id=res.master_run_id,
        ticker=t,
    )


__all__ = ["Research", "Suggestion", "affects", "research", "suggest"]
