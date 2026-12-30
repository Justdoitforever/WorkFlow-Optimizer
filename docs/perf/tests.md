# Lighter tests: what was measured and what changed (2026-11-23)

The complaint: 1,100+ tests, every session runs all of them before each push, often several sessions at
once, and a run takes more than ten minutes on the development laptop (Windows 11, 7.7 GB of RAM).

## What the suite costs on its own

Measured on that laptop with one test process and no other session testing, `origin/main` at `0392a83`
plus the memory change (`12153cd`):

| | Before |
|---|---:|
| Tests | 1,142 passed, 1 skipped |
| Whole run | 68 to 95 s (three runs: 95, 68, 59 with the changes half in) |
| Collection (importing every test module) | 8.6 s |
| Peak memory of the pytest process | 236 to 280 MB resident |
| Slowest tests | uploads memory check 7.4 s, patch property check 4.2 s, hash-seed check 1.8 s, then nothing over 1.7 s |
| Database set-up | 45 ms a test that uses a database (Alembic migrations on a new file each time) |

So the suite was never ten minutes of work. The ten minutes were several sessions running it at the same
time on a machine with under 1 GB of free memory: each pytest process committed about 600 MB (360 MB of it
numpy's thread buffers, see `memory.md`) and the disk paged. The fixes that matter most are therefore
fewer and smaller runs, not faster tests.

## After

| | Before | After |
|---|---:|---:|
| Whole suite (`pytest --slow`) | 68 to 95 s | 58 s before the 13 s collection check was added, 70 to 105 s with it (1,158 tests: 16 were added) |
| Fast tier (`pytest -q`, the default) | the whole suite | 45 to 49 s (1,147 run, the 11 slow ones skipped) |
| Changed-area run (`scripts/test_changed.py`) | none | 18 s of tests (31 s with start-up) for a change to the Stage 4 page and the forecast engine: 193 tests |
| Database set-up, all tests | about 10.5 s in set-ups over 50 ms | 2.1 s |
| Collection | 8.6 s | 6.5 s (same imports; the machine was quieter) |
| Committed memory of one pytest process | about 600 MB | 207 to 224 MB |
| Peak resident memory | 236 to 280 MB | 225 to 242 MB |

## What changed

- **One migrated database per run, copied per test** (`tests/conftest.py`, `_migrated_db` and
  `db_url`). Every test still gets a private, empty, fully migrated database;
  `test_each_test_gets_a_database_equal_to_a_freshly_migrated_one` compares the copy's schema with a
  fresh migration.
- **A slow marker and two tiers.** `uv run pytest -q` skips tests marked `slow` (they show as skipped,
  with the reason); `--slow` runs everything; `-m slow` runs only those; a slow test named on the command
  line runs. Markers are strict: a mistyped marker is an error.
- **`scripts/test_changed.py`** runs the tests for the files that differ from `origin/main` (by an area
  table, and every test file that imports the changed module), slow ones included, plus a smoke set.
  Shared code (database, domain models, fixtures, dependencies) or a source file no rule knows runs
  everything.
- **`scripts/prepush.py`** is the one command before a push: ruff, format check, mypy, the fast tier,
  then the slow tests of the changed areas.
- **No test can reach the network.** A fixture refuses every connection that is not to this computer and
  fails the test that tried, even if the code caught the error. The whole suite passes under it: no test
  was calling SEC, Yahoo or Hugging Face. (The FinBERT tests already used a keyword stand-in.)
- **`OPENBLAS_NUM_THREADS=1`** (set in `erw/__init__.py` for the memory work) is why a pytest process
  now commits a third of what it did.

### Marked slow

| Test | Why | Time |
|---|---|---:|
| `perf/test_memory.py::test_memory_returns_to_baseline_after_uploads` | renders scanned pages, measures memory | 7.4 s |
| `perf/test_accept_speed.py::test_any_change_patches_to_exactly_the_new_list` | brute-force check of every patch | 4.2 s |
| `perf/test_accept_speed.py::test_one_decision_is_fast` | timing limit | under 0.1 s |
| `perf/test_accept_speed.py::test_accept_all_is_one_save_not_sixty` | timing limit | 0.2 s |
| `perf/test_page_speed.py::test_model_and_stage4_page_stay_fast` | timing limit | 0.3 s |
| `stage6/test_report_quality.py::test_scoring_is_fast_enough_to_run_on_every_edit_with_the_tab_open` | timing limit | 0.2 s |
| `stage3/test_segments.py::test_segment_lines_are_the_same_under_any_hash_seed` | starts five Python processes | 1.8 s |
| `exhibits/test_exhibits.py::test_pdf_embeds_exhibits_with_table_fallback` | PDF export | 0.8 s |
| `stage6/test_report_editor.py::test_pdf_export_handles_tables_claims_and_unicode` | PDF export | 0.2 s |
| `test_test_rules.py::test_collecting_the_suite_loads_no_model_browser_or_pdf_library` | collects the suite in a child process | 13 s |
| `nlp/test_finbert.py::test_real_finbert_ranks_clear_cases` | the real model (already off unless `ERW_FINBERT_TEST=1`) | minutes |

The timing limits are short tests, but a limit measured on a laptop that is paging fails for reasons that
have nothing to do with the change being pushed. They run in CI and whenever their area is changed.

No test was deleted and no assertion loosened. No duplicate tests were found (no two test functions with
the same body or the same name). `tests/property/` holds only a `.gitkeep`: `hypothesis` is a development
dependency with no property test using it yet.

### Looked at and left alone

- **Heavy imports at collection.** Collecting the suite imports plotly, openpyxl, reportlab, PIL and
  numpy, all through the app's own modules, which the server needs anyway. It does not import torch,
  transformers, kaleido, pypdfium2 or pypdf; a (slow) test now keeps it that way.
- **Building the Dash app once.** 18 tests call `create_app()`, about 0.3 s each after the first. Sharing
  one app between them would save about 5 s and couple tests that today each check a clean app.
- **Real sleeps.** There are none in the tests.
- **`pytest-xdist`.** Not installed and not in the default run: each worker is another 200 MB process on
  a machine that has none to spare. Opt in with `uv run --with pytest-xdist pytest -q -n 2`.

## CI

**CI has not run since 2026-11-20.** Every push from then on shows as failed after 2 to 5 seconds with
"The job was not started because recent account payments have failed or your spending limit needs to be
increased". The repository is private, so Actions minutes are limited (2,000 a month on the free plan), a
Windows minute counts as 2 and a macOS minute as 10. The old workflow ran six jobs on three systems for
every push: roughly 100 counted minutes a push, and 85 pushes on 19 and 20 November used the month. For
three days every push to `main` was red and nobody saw it, because red had become normal.

The workflow now:

| Trigger | Jobs | Counted minutes (estimate) |
|---|---|---:|
| Every push to `main`, every pull request | Linux: ruff, format check, mypy, **the whole suite with `--slow`** | 4 to 6 |
| Monday 06:00 UTC, or `gh workflow run CI -f matrix=true` | the same on Windows, and the setup scripts on Linux and Windows (macOS was dropped on 2026-12-29: it is not supported) | about 15 |
| Several pushes within a run | only the newest is tested (`concurrency`, cancel in progress) | |

- To put Windows and the setup scripts back on every push, set the repository variable `CI_FULL_MATRIX_ON_PUSH` to
  `true`. At about 15 counted minutes a push, the free plan covers roughly 130 pushes a month.
- **A failed run on `main` opens an issue "CI is red on main"** (or adds a comment to the open one) and
  the next green run closes it.
- **`scripts/ci_status.py`** says green, red (job and step) or *not running* (exit code 2) from any
  checkout. That last case is the one the issue cannot report, since no job runs to report it.
- Each step lists skipped tests with their reasons (`-ra`), so a test that silently stopped running shows.

Until the billing limit is lifted or the month rolls over, nothing runs in CI: see AGENTS.md for what
sessions do in that case (`scripts/prepush.py --full` for shared code).

## Left

- The Linux job on every push is about 5 counted minutes, so the free plan covers roughly 350 pushes a
  month after the weekly matrix. This project has seen 40 a day. The options are the owner's: a spending
  limit, a public repository (Actions are free there), or CI on fewer pushes.
- A whole-suite run is still 58 s here because 1,150 small tests each cost 30 to 50 ms; nothing stands
  out any more. Splitting the largest test modules by area would make changed-area runs smaller still.
