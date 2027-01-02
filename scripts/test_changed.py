"""Run the tests for what you changed, plus a small smoke set. Standard library only.

    uv run python scripts/test_changed.py            # changes since origin/main (committed or not)
    uv run python scripts/test_changed.py --list     # only print which tests would run, and why
    uv run python scripts/test_changed.py app/pages/stage4_forecast.py src/erw/engine/forecast.py

How a changed file finds its tests (every rule that fits is used):

* a changed test file is run itself;
* **by area** (:data:`AREAS`): ``app/pages/stage4_forecast.py`` -> ``tests/unit/stage4``, and so on;
* **by import**: every test file that imports the changed module (``erw.services.street`` written
  out, or ``street`` in a ``from erw.services import ...`` line), with no table to keep up to date;
* a file that everything depends on (:data:`EVERYTHING`: the database, the domain models, the test
  fixtures, ``pyproject.toml``, ``uv.lock``), or a source file no rule knows, runs the whole suite.

The slow tests of the chosen areas are included (``--slow``): they are skipped only by the plain fast
run (``uv run pytest -q``). The smoke set (:data:`SMOKE`) always runs: the app builds, one run goes
through all six stages, the page-speed limits hold.

While working, this is the quick check (10 to 30 s). Before a push run ``scripts/prepush.py``, which
runs lint, types, the fast tier and then ``test_changed.py --slow-only`` (AGENTS.md). Other arguments are
passed to pytest after ``--`` (``scripts/test_changed.py -- -x``).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
TESTS = HERE / "tests"

SMOKE = [
    "tests/unit/test_app_smoke.py",
    "tests/unit/test_pipeline.py",
    "tests/unit/layout",
    "tests/unit/perf/test_page_speed.py",
]

# Changed path (regular expression, forward slashes) -> test paths. First column is matched with search().
AREAS: list[tuple[str, list[str]]] = [
    (r"stage1|company_identity|company\.py|autofill", ["tests/unit/stage1"]),
    (r"stage2|peer|industry|kpi_|sentiment", ["tests/unit/stage2"]),
    (r"stage3|history|statements|filing|xbrl|segments|line_(match|edits)|bloomberg", ["tests/unit/stage3"]),
    (r"stage4|forecast|driver|model3|scenarios|consensus", ["tests/unit/stage4"]),
    (r"stage5|valuation|discount|comps|methods|target|market_data|prices", ["tests/unit/stage5"]),
    (r"stage6|report|exhibit|scorecard|gap_audit", ["tests/unit/stage6", "tests/unit/exhibits"]),
    (
        r"target_decoder|target_method|target_xlsx|broker_targets|expectations",
        ["tests/unit/target_decoder", "tests/unit/engine/test_expectations.py"],
    ),
    (r"src/erw/engine/", ["tests/unit/engine", "tests/property"]),
    (
        r"src/erw/exhibits/|app/components/(exhibit|charts|valuation_charts)",
        ["tests/unit/exhibits", "tests/unit/charts"],
    ),
    (r"src/erw/export/", ["tests/unit/export", "tests/unit/exhibits"]),
    (r"src/erw/nlp/|call_(auto|sentiment)|finbert|transcript", ["tests/unit/nlp"]),
    (r"src/erw/ingest/", ["tests/unit/ingest", "tests/unit/research_docs"]),
    (
        r"research_docs|doc_(flow|store|profile|formats|agents)|pdf_pages|research_extract",
        ["tests/unit/research_docs"],
    ),
    (r"news", ["tests/unit/news"]),
    (r"street", ["tests/unit/street"]),
    (r"coverage", ["tests/unit/coverage"]),
    (r"site_lab", ["tests/unit/site_lab"]),
    (r"scorecard", ["tests/unit/scorecard"]),
    (r"agent_(panel|dropdown|runs)|approvals|verify|triage", ["tests/unit/agent_panel", "tests/unit/perf"]),
    (r"table_editor|line_edits|version_diff", ["tests/unit/editing"]),
    (r"inherited", ["tests/unit/inherited"]),
    (r"app/components/|app/assets/", ["tests/unit/components", "tests/unit/layout"]),
    (
        r"app/(main|registry|services|version)\.py|app/pages/research\.py",
        ["tests/unit/layout", "tests/unit/perf"],
    ),
    (r"delta|memory|bounded|live_server|finbert_worker", ["tests/unit/perf"]),
    (r"src/erw/config\.py", ["tests/unit/test_config.py"]),
    (r"version\.py", ["tests/unit/test_version.py"]),
]

# A change here can break anything: run the whole suite.
EVERYTHING = re.compile(
    r"^(pyproject\.toml|uv\.lock|tests/conftest\.py|tests/fixtures_payloads\.py|tests/fixtures/|"
    r"src/erw/db/|src/erw/domain/models\.py|src/erw/domain/stages/base\.py|src/erw/agents/base\.py|"
    r"src/erw/services/(repository|runs|events|stale|__init__)\.py|src/erw/__init__\.py)"
)
# Changes that have no tests to run.
NO_TESTS = re.compile(
    r"\.(md|txt|cmd|ps1|sh|yml|yaml|json|css|svg|png|ico|gitignore|gitattributes)$|^docs/|^\.github/"
)


def git(*args: str) -> list[str]:
    out = subprocess.run(["git", *args], cwd=HERE, capture_output=True, text=True)
    return [line.strip() for line in out.stdout.splitlines() if line.strip()] if out.returncode == 0 else []


def changed_paths(base: str) -> list[str]:
    """Files that differ from ``base`` (its merge base with HEAD), committed or not, plus new files."""
    paths = set(git("diff", "--name-only", f"{base}...HEAD"))
    paths |= set(git("diff", "--name-only", "HEAD"))
    paths |= set(git("ls-files", "--others", "--exclude-standard"))
    return sorted(p.replace("\\", "/") for p in paths)


def test_files() -> dict[str, str]:
    return {
        p.relative_to(HERE).as_posix(): p.read_text(encoding="utf-8", errors="replace")
        for p in TESTS.rglob("test_*.py")
    }


def by_name(path: str, tests: dict[str, str]) -> list[str]:
    """Test files that import the changed module: ``erw.engine.forecast`` written out, or ``forecast``
    in a ``from erw.engine import ...`` line. (The bare word "forecast" is in half the suite.) A script
    is looked for by its file name or quoted name, since tests load scripts by path."""
    p = Path(path)
    if p.suffix != ".py" or p.stem.startswith("__"):
        return []
    parts = list(p.with_suffix("").parts)
    if parts[0] == "src":
        parts = parts[1:]
    if parts[0] not in ("erw", "app"):
        quoted = re.compile(rf"""["']{re.escape(p.stem)}["']|\b{re.escape(p.name)}""")
        return [name for name, text in tests.items() if quoted.search(text)]
    dotted, package, stem = ".".join(parts), ".".join(parts[:-1]), parts[-1]
    whole = re.compile(rf"\b{re.escape(dotted)}\b")
    from_import = re.compile(rf"from\s+{re.escape(package)}\s+import\s+(\([^)]*\)|[^\n]*)")
    word = re.compile(rf"\b{re.escape(stem)}\b")
    found = []
    for name, text in tests.items():
        if whole.search(text) or any(word.search(m.group(1)) for m in from_import.finditer(text)):
            found.append(name)
    return found


def select(
    paths: list[str], tests: dict[str, str] | None = None
) -> tuple[list[str], dict[str, list[str]], bool]:
    """(test paths to run, why: changed path -> its tests, whether the whole suite is needed)."""
    tests = test_files() if tests is None else tests
    why: dict[str, list[str]] = {}
    everything = False
    for path in paths:
        path = path.replace("\\", "/")
        if path.startswith("tests/") and Path(path).name.startswith("test_") and path.endswith(".py"):
            # a deleted test file has nothing to run
            why[path] = [path] if (HERE / path).exists() else []
            continue
        if EVERYTHING.search(path):
            why[path] = ["(everything)"]
            everything = True
            continue
        if NO_TESTS.search(path):
            continue
        found = [t for pattern, targets in AREAS if re.search(pattern, path) for t in targets]
        found += by_name(path, tests)
        if not found and path.endswith(".py") and path.startswith(("src/", "app/", "tests/")):
            why[path] = ["(everything: no rule covers this file)"]
            everything = True
            continue
        why[path] = sorted(set(found))
    chosen = {t for found in why.values() for t in found if not t.startswith("(")}
    return minimal(sorted(chosen | set(SMOKE))), why, everything


def minimal(paths: list[str]) -> list[str]:
    """Drop files that sit inside a chosen folder, and anything that no longer exists."""
    folders = [p for p in paths if not p.endswith(".py")]
    keep = [p for p in paths if not any(p != f and p.startswith(f + "/") for f in folders)]
    return [p for p in keep if (HERE / p).exists()]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("paths", nargs="*", help="changed files (default: what differs from --base)")
    p.add_argument("--base", default="origin/main", help="compare with this ref (default: origin/main)")
    p.add_argument("--list", action="store_true", help="print the selection and stop")
    p.add_argument(
        "--slow-only",
        action="store_true",
        help="run only the slow tests of the selection (after a fast-tier run, which ran the rest)",
    )
    args, extra = p.parse_known_args(sys.argv[1:] if argv is None else argv)
    extra = [a for a in extra if a != "--"]
    paths = [a.replace("\\", "/") for a in args.paths] or changed_paths(args.base)
    chosen, why, everything = select(paths)
    if not paths:
        print(f"Nothing differs from {args.base}: running the smoke set only.")
    for path, found in why.items():
        print(f"  {path} -> {', '.join(found) if found else 'no tests'}")
    target = ["tests"] if everything else chosen
    print(("Whole suite: " if everything else "Running: ") + " ".join(target), flush=True)
    if args.list:
        return 0
    tier = ["-m", "slow"] if args.slow_only else ["--slow"]
    code = subprocess.call([sys.executable, "-m", "pytest", "-q", *tier, *target, *extra], cwd=HERE)
    # 5 = nothing collected: the selection has no slow test, which is fine after a fast-tier run
    return 0 if args.slow_only and code == 5 else code


if __name__ == "__main__":
    sys.exit(main())
