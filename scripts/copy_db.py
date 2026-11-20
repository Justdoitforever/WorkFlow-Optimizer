r"""Copy the user's real database into this worktree, for a throwaway UI check on port 8060+.

    uv run python scripts/copy_db.py          # -> <this worktree>/data/erw.db (a copy; safe to break)
    $env:ERW_PORT = "8061"; $env:ERW_DEBUG = "0"; uv run python -m app

The source is the main checkout (the first entry of ``git worktree list``, normally
``C:\Users\you\WorkFlow-Optimizer``), or ``--from <path to erw.db>``. Uses SQLite's backup API, so the
copy is consistent while the live server is writing. Refuses to overwrite the source itself.
"""

from __future__ import annotations

import argparse
import sqlite3
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


def main_checkout() -> Path:
    out = subprocess.run(
        ["git", "worktree", "list", "--porcelain"], cwd=HERE, capture_output=True, text=True, check=True
    ).stdout
    return Path(out.splitlines()[0].removeprefix("worktree ").strip())


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--from", dest="src", type=Path, help="database to copy (default: main checkout's)")
    p.add_argument("--to", dest="dst", type=Path, default=HERE / "data" / "erw.db")
    args = p.parse_args()
    src = (args.src or main_checkout() / "data" / "erw.db").resolve()
    dst = args.dst.resolve()
    if src == dst:
        print("This is the main checkout: its database is the real one, not a copy. Nothing done.")
        return 1
    if not src.exists():
        print(f"No database at {src}.")
        return 1
    dst.parent.mkdir(parents=True, exist_ok=True)
    for extra in (dst.with_name(dst.name + "-wal"), dst.with_name(dst.name + "-shm")):
        extra.unlink(missing_ok=True)
    source, target = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True), sqlite3.connect(dst)
    with target:
        source.backup(target)
    source.close()
    target.close()
    print(f"Copied {src} -> {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
