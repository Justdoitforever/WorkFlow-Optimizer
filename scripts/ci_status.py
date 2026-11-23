"""Say plainly whether CI on ``main`` is green, red, or not running at all. Needs the ``gh`` CLI.

    uv run python scripts/ci_status.py          # the latest finished run on main
    uv run python scripts/ci_status.py --sha    # ... and the run for this checkout's HEAD, if any

Exit code 0: the latest finished run passed. 1: it failed (the failing jobs and steps are listed).
2: GitHub did not start the jobs (no step ran: billing, spending limit or a broken workflow file), so
**nothing is being tested there**; or CI could not be read at all. A red result that nobody looks at is
how the full matrix sat unrun from 2026-11-20 with every push marked failed (docs/perf/tests.md).

The full suite, slow tests included, runs in CI on every push to ``main``. A session pushes after the
fast tier and the changed-area tests (AGENTS.md), then checks here that the push it built on was green.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parents[1]
OK, FAILED, NOT_RUNNING = 0, 1, 2


def gh(*args: str) -> Any:
    out = subprocess.run(["gh", *args], cwd=HERE, capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout).strip()[-400:] or f"gh {' '.join(args)} failed")
    return json.loads(out.stdout)


def classify(jobs: list[dict[str, Any]]) -> tuple[int, list[str]]:
    """(exit code, lines) for one finished run's jobs."""
    failed = [j for j in jobs if j.get("conclusion") not in ("success", "skipped", "neutral")]
    if not failed:
        return OK, [f"passed: {len(jobs)} job(s)"]
    ran = [j for j in jobs if j.get("steps")]
    if not ran:
        return NOT_RUNNING, [
            "NOT RUNNING: GitHub started none of the jobs (no step ran in any of them).",
            "Usual cause: the account's included Actions minutes are used up, or a payment failed",
            "(GitHub: Settings > Billing and plans). Until that is fixed nothing is tested in CI:",
            "run the whole suite here before pushing shared code (uv run python scripts/prepush.py --full).",
        ]
    lines = []
    for j in failed:
        steps = [s["name"] for s in j.get("steps") or [] if s.get("conclusion") == "failure"]
        what = ", ".join(steps) if steps else "did not start"
        lines.append(f"FAILED: {j.get('name')}: {what}")
    return FAILED, lines


def report(run: dict[str, Any]) -> int:
    jobs = gh("run", "view", str(run["databaseId"]), "--json", "jobs")["jobs"]
    code, lines = classify(jobs)
    print(f"CI for {run['headSha'][:7]} ({run['displayTitle'][:70]}), {run['createdAt']}:")
    for line in lines:
        print("  " + line)
    if code == FAILED:
        print(f"  Log of the failing steps: gh run view {run['databaseId']} --log-failed")
    return code


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sha", action="store_true", help="also report the run for this checkout's HEAD")
    args = p.parse_args(sys.argv[1:] if argv is None else argv)
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(errors="replace")  # a commit title may hold characters the console cannot print
    fields = "databaseId,headSha,status,conclusion,displayTitle,createdAt"
    try:
        runs = gh("run", "list", "--branch", "main", "--workflow", "CI", "--limit", "20", "--json", fields)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"CI could not be read ({exc}). Nothing is known about it: not a pass.")
        return NOT_RUNNING
    done = [r for r in runs if r.get("status") == "completed"]
    if not done:
        print("No finished CI run on main yet.")
        return NOT_RUNNING
    code = report(done[0])
    waiting = [r for r in runs if r.get("status") != "completed"]
    if waiting:
        print(f"  ({len(waiting)} newer run(s) still in progress)")
    if args.sha:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=HERE, capture_output=True, text=True
        ).stdout.strip()
        mine = next((r for r in runs if r.get("headSha") == head), None)
        if mine is None:
            print(f"No CI run for HEAD {head[:7]} (not pushed to main, or older than the last 20 runs).")
        elif mine.get("status") != "completed":
            print(f"CI for HEAD {head[:7]} is still running.")
        elif mine is not done[0]:
            code = max(code, report(mine))
    return code


if __name__ == "__main__":
    sys.exit(main())
