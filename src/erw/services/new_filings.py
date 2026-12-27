"""New results on SEC EDGAR since a company's approved run: the trigger for an earnings update.

For a company with a completed run, :func:`check` asks EDGAR's filing list
(``data.sec.gov/submissions``, through :class:`erw.ingest.sec.SecClient`) for what was filed after the
run's **data date** (:func:`data_date`: the filing date of the newest filing its approved Stage 3 history
is built on):

* a 10-Q or 10-K (or an amendment): new reported figures;
* an 8-K with Item 2.02 ("Results of Operations and Financial Condition"): the earnings release.

Nothing else counts as new results (an 8-K about a director, an S-8, a proxy).

**When EDGAR cannot be read nothing is said about new filings.** The check comes back ``ok=False`` with
the error, and every reader shows "could not check", never "nothing new".

The check runs when the Coverage page is opened (at most once every :data:`RECHECK_S` per company) or
when the analyst presses "Check for updates" (always a fresh look). There is no background daemon. The
last result per company is kept in ``filing_check`` so pages draw it without touching the network.

Other code that needs "what did this company file since a date" can use :func:`filings_since` on a
submissions document with its own ``forms``.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select

from erw.db.tables_auto import FilingCheckRow, RunUpdateRow
from erw.domain.models import StageId, utcnow

RESULT_FORMS = ("10-Q", "10-K", "10-Q/A", "10-K/A")
RELEASE_FORMS = ("8-K", "8-K/A")
RELEASE_ITEM = "2.02"
RECHECK_S = 6 * 3600  # an opened page looks again after this long; the button always looks
_FILED = re.compile(r"\bfiled\s+(\d{4}-\d{2}-\d{2})")


@dataclass(frozen=True)
class Filing:
    form: str
    accession: str
    filed: str  # YYYY-MM-DD
    report_date: str = ""  # the period the filing reports on
    items: str = ""  # 8-K items
    url: str = ""

    @property
    def is_release(self) -> bool:
        return self.form in RELEASE_FORMS

    @property
    def label(self) -> str:
        if self.is_release:
            return f"Earnings release (8-K Item {RELEASE_ITEM}) filed {self.filed}"
        period = f" for the period to {self.report_date}" if self.report_date else ""
        return f"{self.form}{period}, filed {self.filed}"


@dataclass
class FilingCheck:
    ticker: str
    ok: bool
    since: str = ""
    filings: list[Filing] = field(default_factory=list)
    error: str = ""
    cik: str = ""
    run_id: str = ""  # the approved run the check was made against
    checked_at: datetime | None = None

    @property
    def has_new(self) -> bool:
        return self.ok and bool(self.filings)

    def sentence(self) -> str:
        """The check in one sentence, never claiming "nothing new" when EDGAR could not be read."""
        if not self.ok:
            return f"SEC EDGAR could not be checked for new filings ({self.error or 'no answer'})."
        if not self.filings:
            return f"No new 10-Q, 10-K or earnings release on SEC EDGAR since {self.since}."
        newest = self.filings[0]
        more = f" and {len(self.filings) - 1} more" if len(self.filings) > 1 else ""
        return f"New since {self.since}: {newest.label}{more}."


# ------------------------------------------------------------------ pure
def data_date(history: dict[str, Any] | None, fallback: str = "") -> str:
    """The date of the newest filing an approved Stage 3 history is built on (from the facts' sources:
    "10-Q 0001045810-26-000082 filed 2026-11-12; ..."); ``fallback`` when no fact cites a filing."""
    found = [
        m.group(1)
        for f in (history or {}).get("facts") or []
        if isinstance(f, dict) and f.get("status", "approved") != "rejected"
        for m in [_FILED.search(str(f.get("source") or ""))]
        if m
    ]
    return max(found) if found else fallback


def filings_since(
    submissions: dict[str, Any],
    since: str,
    *,
    forms: tuple[str, ...] = RESULT_FORMS,
    release_forms: tuple[str, ...] = RELEASE_FORMS,
    cik: str = "",
) -> list[Filing]:
    """Filings in a submissions document filed after ``since`` (YYYY-MM-DD): the given forms, and the
    release forms that carry Item 2.02. Newest first."""
    from erw.ingest.sec import filing_url

    recent = (submissions.get("filings") or {}).get("recent") or {}
    names = recent.get("form") or []
    n = len(names)

    def col(key: str) -> list[Any]:
        return list(recent.get(key) or [""] * n) + [""] * n

    filed, accession, report, items, primary = (
        col("filingDate"),
        col("accessionNumber"),
        col("reportDate"),
        col("items"),
        col("primaryDocument"),
    )
    cik = cik or str(submissions.get("cik") or "")
    out: list[Filing] = []
    for i, form in enumerate(names):
        day = str(filed[i] or "")
        if not day or day <= since:
            continue
        its = str(items[i] or "")
        is_release = form in release_forms and RELEASE_ITEM in [x.strip() for x in its.split(",")]
        if form not in forms and not is_release:
            continue
        acc = str(accession[i] or "")
        url = filing_url(cik, acc, str(primary[i] or "")) if cik and acc else ""
        out.append(Filing(str(form), acc, day, str(report[i] or ""), its, url))
    return sorted(out, key=lambda f: (f.filed, f.accession), reverse=True)


def has_statements(filings: list[Filing]) -> bool:
    """Whether a 10-Q or 10-K is among them: only then does SEC's XBRL hold the new quarter's figures.
    An earnings release alone comes days before the 10-Q; the figures are in its text, not in XBRL."""
    return any(not f.is_release for f in filings)


# ------------------------------------------------------------------ the check, stored per company
def _to_check(row: FilingCheckRow) -> FilingCheck:
    return FilingCheck(
        ticker=row.ticker,
        ok=bool(row.ok),
        since=row.since,
        filings=[Filing(**f) for f in row.filings or []],
        error=row.error,
        cik=row.cik,
        run_id=row.run_id,
        checked_at=row.checked_at,
    )


def _store(session_factory: Any, chk: FilingCheck) -> None:
    with session_factory.begin() as s:
        row = s.get(FilingCheckRow, chk.ticker)
        values = {
            "cik": chk.cik,
            "run_id": chk.run_id,
            "since": chk.since,
            "ok": chk.ok,
            "error": chk.error,
            "filings": [asdict(f) for f in chk.filings],
            "checked_at": chk.checked_at or utcnow(),
        }
        if row is None:
            s.add(FilingCheckRow(ticker=chk.ticker, **values))
        else:
            for k, v in values.items():
                setattr(row, k, v)


def stored(session_factory: Any) -> dict[str, FilingCheck]:
    """The last check per ticker (no network)."""
    with session_factory() as s:
        return {r.ticker: _to_check(r) for r in s.scalars(select(FilingCheckRow))}


def check_company(
    session_factory: Any, company: Any, client: Any = None, *, fresh: bool = True
) -> FilingCheck:
    """Look on EDGAR for new results since the company's latest completed run, and store the answer.
    ``company``: an :class:`erw.services.coverage.Company`. ``fresh``: ask EDGAR even when its filing
    list was fetched recently. Never raises: a failure is a check with ``ok=False`` and the error."""
    master = company.master
    history = master.payloads.get(StageId.HISTORY) or {}
    approved = master.approved_at.date().isoformat() if master.approved_at else ""
    since = data_date(history, approved)
    chk = FilingCheck(
        ticker=company.ticker,
        ok=False,
        since=since,
        cik=str(company.cik or ""),
        run_id=master.run.run_id,
        checked_at=utcnow(),
    )
    try:
        if client is None:
            from erw.ingest.sec import default_client

            client = default_client()
        if not chk.cik:
            match = client.resolve(company.ticker)
            chk.cik = match.cik if match else ""
        if not chk.cik:
            chk.error = f"{company.ticker} was not found on SEC EDGAR"
        elif not since:
            chk.error = "the approved run has no dated filing to compare with"
        else:
            sub = client.submissions(chk.cik, max_age_s=0 if fresh else RECHECK_S)
            chk.filings = filings_since(sub, since, cik=chk.cik)
            chk.ok = True
    except Exception as exc:  # noqa: BLE001 - offline, EDGAR refused: "could not check", stored as such
        chk.ok, chk.filings, chk.error = False, [], f"{type(exc).__name__}: {exc}"
    _store(session_factory, chk)
    return chk


def due(chk: FilingCheck | None, master_run_id: str, now: datetime | None = None) -> bool:
    """Whether an opened page should look again: never checked, checked against an older run, the last
    check failed, or it is older than :data:`RECHECK_S`."""
    if chk is None or chk.run_id != master_run_id or not chk.ok or chk.checked_at is None:
        return True
    at = chk.checked_at if chk.checked_at.tzinfo else chk.checked_at.replace(tzinfo=utcnow().tzinfo)
    return ((now or utcnow()) - at).total_seconds() > RECHECK_S


def check_all(session_factory: Any, client: Any = None, *, force: bool = False) -> dict[str, FilingCheck]:
    """Check every covered company that is due (all of them with ``force``). Returns ticker -> check."""
    from erw.services import coverage

    have = stored(session_factory)
    out: dict[str, FilingCheck] = {}
    for co in coverage.companies(session_factory):
        last = have.get(co.ticker)
        if force or due(last, co.master.run.run_id):
            out[co.ticker] = check_company(session_factory, co, client, fresh=force)
        elif last is not None:
            out[co.ticker] = last
    return out


# ------------------------------------------------------------------ what a run should show
@dataclass(frozen=True)
class Notice:
    ticker: str
    check: FilingCheck
    base_run_id: str  # the approved run an update would start from
    update_run_id: str = ""  # an update already started for these filings

    @property
    def text(self) -> str:
        if self.update_run_id and self.check.has_new:
            return self.check.sentence() + " An update run is already open for it."
        return self.check.sentence()


def notices(session_factory: Any) -> dict[str, Notice]:
    """Ticker -> the notice for every covered company that has been checked (no network)."""
    from erw.services import coverage

    have = stored(session_factory)
    out: dict[str, Notice] = {}
    with session_factory() as s:
        updates = list(s.scalars(select(RunUpdateRow)))
    for co in coverage.companies(session_factory):
        chk = have.get(co.ticker)
        master = co.master.run.run_id
        if chk is None or chk.run_id != master:
            continue
        open_update = next(
            (
                u.run_id
                for u in sorted(updates, key=lambda u: u.created_at, reverse=True)
                if u.base_run_id == master
            ),
            "",
        )
        out[co.ticker] = Notice(co.ticker, chk, master, open_update)
    return out


def notice_for_run(session_factory: Any, run_id: str | None) -> Notice | None:
    """The notice to show on a run's page: only on the company's latest completed run (the one an update
    starts from), and only when a check has been made."""
    if not run_id:
        return None
    # two small reads: the Coverage list (every completed run's payloads) is not loaded for a page draw
    with session_factory() as s:
        row = s.scalars(select(FilingCheckRow).where(FilingCheckRow.run_id == run_id)).first()
        if row is None:
            return None
        update = s.scalars(
            select(RunUpdateRow.run_id)
            .where(RunUpdateRow.base_run_id == run_id)
            .order_by(RunUpdateRow.created_at.desc())
        ).first()
        return Notice(row.ticker, _to_check(row), run_id, update or "")
