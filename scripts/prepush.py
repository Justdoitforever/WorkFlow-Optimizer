"""Everything a session runs before pushing to ``main``, in order, stopping at the first failure.

    uv run python scripts/prepush.py

1. ``ruff check .`` and ``ruff format --check .``
2. ``mypy``
3. ``pytest -q``: the fast tier, every test except those marked ``slow`` (about a minute)
4. ``scripts/test_changed.py --slow-only``: the slow tests of the areas this branch changed

The whole suite, slow tests included, runs in GitHub Actions on every push to ``main``
(``scripts/ci_status.py`` says whether it is green, red or not running). ``--full`` runs it here instead
of steps 3 and 4: do that for changes to shared code when CI is not running. Standard library only.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
PY = sys.executable


def steps(full: bool, base: str) -> list[tuple[str, list[str]]]:
    lint = [
        ("ruff check", [PY, "-m", "ruff", "check", "."]),
        ("ruff format --check", [PY, "-m", "ruff", "format", "--check", "."]),
        ("mypy", [PY, "-m", "mypy"]),
    ]
    if full:
        return [*lint, ("pytest, the whole suite", [PY, "-m", "pytest", "-q", "--slow"])]
    return [
        *lint,
        ("pytest, fast tier", [PY, "-m", "pytest", "-q"]),
        ("slow tests of the changed areas", [PY, "scripts/test_changed.py", "--slow-only", "--base", base]),
    ]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--full", action="store_true", help="run the whole suite, slow tests included")
    p.add_argument("--base", default="origin/main", help="what the branch is compared with")
    args = p.parse_args(sys.argv[1:] if argv is None else argv)
    started = time.perf_counter()
    for name, cmd in steps(args.full, args.base):
        print(f"== {name}", flush=True)
        code = subprocess.call(cmd, cwd=HERE)
        if code != 0:
            print(f"== FAILED: {name} (exit {code}). Not ready to push.", flush=True)
            return code
    print(f"== all checks passed in {time.perf_counter() - started:.0f} s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
