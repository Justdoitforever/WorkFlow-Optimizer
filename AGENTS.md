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
  codes, measures, the Stage 2 pack, and the KPI families; how each industry is modelled and valued is in
  `industry_model_guides.json` beside it, same module ids). Add an industry there, not in code, and always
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
  uv run python scripts/prepush.py
  git push origin HEAD:main
  ```

  If the push is rejected because `main` moved, repeat the three steps. If the rebase conflicts, resolve
  it keeping both sides' intent, rerun the checks, and say in your report which files conflicted and how.
  What `prepush.py` runs, and why not the whole suite every time, is in "Tests" below.
- Stage only your own paths (`git add <paths>`, never `git add -A`), and look at
  `git diff --cached --stat` before committing.

## Tests: what to run, and when

One test process at a time on this laptop: it has 7.7 GB of RAM, and several sessions running the whole
suite at once is what made each run take ten minutes (alone it takes about one). Never add
`pytest-xdist` workers to the default run; they multiply memory.

| When | Command | What it runs | Time here |
|---|---|---|---|
| While working | `uv run python scripts/test_changed.py` | The tests for the files you changed (by area and by name), their slow tests included, plus a small smoke set. `--list` shows the selection. | 10 to 30 s |
| Before every push | `uv run python scripts/prepush.py` | `ruff check`, `ruff format --check`, `mypy`, then the **fast tier** (`uv run pytest -q`: every test not marked `slow`), then the slow tests of the areas you changed. Stops at the first failure. | about 1.5 min |
| On every push to `main` | GitHub Actions (`.github/workflows/ci.yml`) | Lint, types and the **whole suite, slow tests included** (`pytest --slow`), on Linux. Windows and the setup scripts run weekly and on request. | none of yours |
| After pushing, and before starting on top of `main` | `uv run python scripts/ci_status.py` | Says whether CI on `main` is green, red (with the failing step) or **not running at all**. | 5 s |

Rules:

- **Push only if `prepush.py` passes.** Do not run the whole suite as well: CI does.
- **`uv run pytest -q` is the fast tier**, not everything: tests marked `@pytest.mark.slow` show as
  skipped. `--slow` runs them too; a slow test named on the command line (`pytest path::test`) runs.
- **If `ci_status.py` says CI is red**, the push that turned it red is fixed before anything else lands;
  tell the user. **If it says CI is not running** (exit code 2: billing, minutes used up), nothing is
  checking the slow tests or the other platforms: tell the user, and for a change to shared code (the
  database, the domain models, `tests/conftest.py`, dependencies) run `uv run python scripts/prepush.py
  --full` instead.
- **Mark a test `slow`** when it takes more than about a second on its own, measures time or memory, or
  starts a process (PDF export, image export, OCR, subprocesses). Do not mark a test slow to hide a
  failure, and never delete or loosen a test to make the run shorter.
- **No test reaches the network.** `tests/conftest.py` refuses any connection that is not to this
  computer and fails the test that tried, even when the code caught the error. Pass a stub client or use
  the files in `tests/fixtures/`. No test loads a model: FinBERT tests use a keyword stand-in.
- **Use the `db_url` / `session_factory` / `wf` fixtures** for a database: each test gets its own copy of
  one database migrated once per run. Do not call `init_db` on a fresh file in a test.
- No real `time.sleep` in a test: pass a clock, or wait on the thing itself (a process, an event).

How this was measured, and what is marked slow: `docs/perf/tests.md`.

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

## News check (the bell in the header)

The app checks SEC EDGAR and company investor-relations sites for news on every company with a run or on
the watchlist, in a background thread of the app itself (`src/erw/services/news_schedule.py`): daily or
weekly, with a catch-up about 25 s after start. It starts only on the live server (port 8050, or
`ERW_HOME` set), so **a test server on 8060+ does not check by itself**; "Check now" works everywhere, and
`ERW_NEWS_SCHEDULE=1` turns the schedule on for a test server (`0` turns it off on the live one).
`ERW_NEWS_TONE=0` skips the FinBERT tone marks. The live server's two slots share one claim in the
database (`news_state`), so a deploy never runs two checks at once. Rules for what counts as major:
`docs/industry-nuances.md`, "News alerts".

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
