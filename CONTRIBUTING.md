# Contributing

The rules for working on this repo, for people and for Claude sessions, are in [AGENTS.md](AGENTS.md):
design principles, one worktree per session, how work lands on `main`, the live server. This page is the
short version of the part everyone needs every day: what to run before pushing.

## Before you push

```bash
git fetch origin
git rebase origin/main
uv run python scripts/prepush.py
git push origin HEAD:main
```

`scripts/prepush.py` runs, in order, and stops at the first failure:

1. `uv run ruff check .` and `uv run ruff format --check .`
2. `uv run mypy`
3. `uv run pytest -q`: the **fast tier**, every test not marked `slow` (about a minute)
4. `uv run python scripts/test_changed.py --slow-only`: the slow tests of the areas you changed

Push only if it passes. The **whole suite, slow tests included, runs in GitHub Actions on every push to
`main`**; you do not run it yourself, except with `scripts/prepush.py --full` when you changed shared code
and CI is not running.

After pushing:

```bash
uv run python scripts/ci_status.py
```

Green, red (it names the failing job and step) or not running at all (exit code 2). A red `main` is fixed
before anything else lands on it. A failed run on `main` also opens an issue titled "CI is red on main",
closed by the next green run.

## While you work

```bash
uv run python scripts/test_changed.py          # tests for the files you changed, plus a smoke set
uv run python scripts/test_changed.py --list   # only show which tests that is, and why
uv run pytest tests/unit/stage4 -q --slow      # one area, everything in it
uv run pytest path/to/test_x.py::test_name     # one test (runs even if it is marked slow)
```

Run one test process at a time: this project is developed on a laptop with 7.7 GB of RAM, and parallel
runs are what make a one-minute suite take ten. `pytest-xdist` is not installed. To try it on a machine
with memory to spare: `uv run --with pytest-xdist pytest -q -n 2`.

## Writing tests

- **Fast by default.** A test that takes more than about a second on its own, measures time or memory, or
  starts a process gets `@pytest.mark.slow`. The marker moves a test to CI and to changed-area runs; it
  is never a way to stop a failing test from running.
- **No network.** `tests/conftest.py` refuses every connection that is not to this computer and fails the
  test that tried. Give the code a stub client, or a file from `tests/fixtures/`.
- **No model downloads.** FinBERT tests use a keyword stand-in; the real model runs only with
  `ERW_FINBERT_TEST=1`.
- **A database** comes from the `db_url`, `session_factory` or `wf` fixtures: a private copy, per test,
  of a database migrated once per run.
- **No real sleeps.** Pass a clock, or wait on the thing itself.
- **Heavy libraries** (plotly figures, pypdfium2, reportlab, kaleido, torch) are imported inside the test
  or the function that needs them, not at the top of a test module that mostly does not.
- Never delete a test or loosen an assertion to save time.

Background and measurements: [docs/perf/tests.md](docs/perf/tests.md) (tests),
[docs/perf/memory.md](docs/perf/memory.md) (the server's memory), [docs/perf/README.md](docs/perf/README.md)
(page speed).
