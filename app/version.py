"""Which commit this server runs, for the footer line and the ``/healthz`` check.

The live-server supervisor (``scripts/live_server.py``) sets ``ERW_COMMIT`` and ``ERW_COMMIT_TIME``;
otherwise git is asked once, when the app starts. Read once per process: a server keeps showing the
commit it started on, which is the point.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Version:
    commit: str  # short hash, "" when unknown
    committed: str  # "2026-11-20 14:03" local time, "" when unknown
    started: str  # when this server process started
    dirty: bool  # uncommitted edits in the folder it runs from

    def line(self) -> str:
        if not self.commit:
            return f"Running an unknown commit (started {self.started})"
        when = f"committed {self.committed}, " if self.committed else ""
        edits = " + uncommitted edits" if self.dirty else ""
        return f"Running commit {self.commit}{edits} ({when}started {self.started})"


def _git(*args: str) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip()


def _local(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""


@cache
def current() -> Version:
    started = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    commit = os.environ.get("ERW_COMMIT", "").strip()
    if commit:
        committed = _local(os.environ.get("ERW_COMMIT_TIME", "").strip())
        return Version(commit[:7], committed, started, dirty=False)
    commit = _git("rev-parse", "--short=7", "HEAD")
    committed = _local(_git("log", "-1", "--format=%cI")) if commit else ""
    dirty = bool(commit and _git("status", "--porcelain", "--untracked-files=no"))
    return Version(commit, committed, started, dirty)
