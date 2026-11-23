# Working on this repo (people and Claude sessions)

Several Claude sessions work on this repo at the same time. These rules keep them out of each other's
way and keep http://127.0.0.1:8050 showing exactly what is on `origin/main`.

## Design principles (every change)

The owner's rule: *"make sure that all future changes keep in mind that a goal of the workflow is
flexibility and general usability. I want the workflow to work across any industry and company that I
choose to research, I want applicable information to be recognized and non applicable information to be
excluded."*

- **Any company, any industry.** Nothing may be written for one company or one sector only (no ticker,
  company name or sector-specific list in the logic). Industry-specific knowledge goes in a table keyed by
  industry: the industry library, `src/erw/ingest/industry_library.json` (one module per industry: SIC
  codes, measures, the Stage 2 pack, and the KPI families). Add an industry there, not in code, and always
  keep a generic fallback for companies no module covers.
- **Recognize what applies, exclude what doesn't, and say why.** A KPI, line item, driver or document is
  proposed only when it fits the run's company and industry (no ARR for a bank, no loan book for a
  software company; a note about another company is context, not the company's own numbers). Anything
  left out is listed with the reason, and the analyst can override it.
- **A source that cannot be read is reported, never guessed around.** The owner's rule: *"make sure that
  such issues will never result in the usage of false or wrong data"* (in a test run without the SEC
  contact, "ARR" in a broker note became the peer Armour Residential REIT). When SEC EDGAR, a price source
  or a document cannot be read, the code proposes nothing for that item and says so, naming the source and
  the error. It never falls back to a weaker match that can produce a wrong fact, and never turns "could
  not check" into a statement about the company ("not listed", "files no 8-K", "does not report it").
  Every fallback path needs a test that feeds it the failure and asserts no fact comes out.
- **US equities for now.** Build for SEC filers (EDGAR, XBRL, US GAAP, USD). Non-US documents may be used
  to test general logic (duplicates, classification, company matching), but don't add non-US data sources.

## Every session works in its own git worktree

- Start each session with the app's **worktree** option (or `git worktree add --detach <dir> origin/main`).
  Never edit the shared checkout `C:\Users\rz648\WorkFlow-Optimizer`: that folder belongs to the user. It
  holds the real database (`data/erw.db`, `data/backups/`) and `.env`, which the live server reads.
- Run `uv sync` in the worktree: each worktree has its own `.venv`, so reinstalling never breaks
  another session's tests or server.
- Land finished work straight on `main`, rebased, never a merge commit, never a force-push:

  ```bash
  git fetch origin
  git rebase origin/main
  uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q
  git push origin HEAD:main
  ```

  If the push is rejected because `main` moved, repeat the three steps. If the rebase conflicts, resolve
  it keeping both sides' intent, rerun the checks, and say in your report which files conflicted and how.
- Stage only your own paths (`git add <paths>`, never `git add -A`), and look at
  `git diff --cached --stat` before committing.

## Nobody starts a server on 8050

Port 8050 belongs to the **live server** (below). Sessions never start, stop or restart anything on
8050, and never kill another session's processes.

For a UI check, run your worktree's code on a throwaway port **8060 or above** with a **copy** of the
database:

```bash
uv run python scripts/copy_db.py
```

```powershell
$env:ERW_PORT = "8061"; $env:ERW_DEBUG = "0"; uv run python -m app
```

Stop that server when you are done. The copy lives in your worktree's `data/` (ignored by git).

A worktree has no `.env`, so a test server sends SEC no contact and `www.sec.gov` answers 403 (ticker
list, filing pages, 8-K exhibits), which makes Stage 2 peers and the earnings-release reader behave
unlike the live site. The owner allows test servers to use the SEC contact from the main checkout's
`.env` (it goes to the SEC only, as on the live server). Load it into the environment before starting the
server, without printing it:

```powershell
$env:ERW_SEC_USER_AGENT = ((Get-Content C:\Users\rz648\WorkFlow-Optimizer\.env | Where-Object { $_ -match '^ERW_SEC_USER_AGENT=' } | Select-Object -First 1) -replace '^ERW_SEC_USER_AGENT=', '').Trim('"').Trim("'")
```

Never print that value, write it to a file, or send it anywhere but SEC EDGAR.

## Live server

`scripts/start-live.cmd` (run from the main checkout) starts a supervisor that serves `origin/main` on
8050 and follows it:

- Code runs from a clean clone in `C:\Users\rz648\WorkFlow-Optimizer-live` (`repo\` plus two slots `a\`
  and `b\`, each with its own `.venv`). Nobody edits that folder.
- Every 45 s it fetches `origin/main`. When main moves it prepares the idle slot (`uv sync`, database
  backup and Alembic migrations if the schema changed), starts the app there, checks `/healthz` and the
  page layout, then switches the proxy on 8050 over and stops the old app. A commit that fails to start
  is logged and the previous one keeps serving.
- Data stays in the main checkout: the apps run with `ERW_HOME=C:\Users\rz648\WorkFlow-Optimizer`, which
  makes `erw.config` read `.env`, `data/erw.db` and `data/cache` from there. Backups before migrations go
  to `data/backups/erw-live-*.db` (newest 10 kept).
- The page footer says which commit is live: "Running commit abc1234 (committed …, started …)".
- It also reads the app's memory from `/healthz` on every check and, past 600 MB
  (`--memory-limit-mb`, or `ERW_LIVE_MEMORY_LIMIT_MB`; 0 = off), starts a fresh copy of the same commit
  and switches over like a deploy. Why, and what the app should hold: `docs/perf/memory.md`.
- A change to `scripts/live_server.py` itself takes effect when the supervisor is next started
  (`scripts\stop-live.cmd`, then `scripts\start-live.cmd`): the user does that, sessions don't.
- `WorkFlow-Optimizer-live\status.json` has the commit, last restart and last error;
  `WorkFlow-Optimizer-live\logs\live.log` the history; `logs\app-a.log` / `app-b.log` each app's output.
- Stop it with `scripts\stop-live.cmd` (or close its window).

So after pushing to `main`, the live site shows your change within a few minutes (up to about 45 s
to notice the push, then `uv sync` and the app's start-up; longer when dependencies change). To check
it, read the footer or `GET http://127.0.0.1:8050/healthz`, which returns the running commit.
