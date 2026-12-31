"""The news check's schedule: one quiet thread inside the app, no second process.

The thread wakes every :data:`TICK_S`, asks :func:`erw.services.news.plan` whether a check is due and,
when it is, runs it. All the state is in the database (when the last check succeeded, the chosen
frequency), so:

* starting the app after the computer was off for days runs the check at once (it is overdue), and each
  company is read from its own last successful check;
* two copies of the app during a deploy do not both check (the running claim in ``news_state``);
* between checks the thread holds nothing: no client, no documents, no model.

It starts on its own only in the real app: on the live port, or when ``ERW_HOME`` points at the user's
data (:func:`enabled`). A throwaway test server on another port checks only when "Check now" is pressed,
or with ``ERW_NEWS_SCHEDULE=1``. ``ERW_NEWS_SCHEDULE=0`` turns the schedule off everywhere.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from erw.domain.models import utcnow
from erw.services import news

log = logging.getLogger(__name__)
TICK_S = 300.0
FIRST_S = 25.0  # after start-up: let the app answer its health check and first page before any reading
LIVE_PORT = 8050


def enabled(port: int, env: dict[str, str] | None = None) -> bool:
    env = dict(os.environ) if env is None else env
    choice = (env.get("ERW_NEWS_SCHEDULE") or "").strip()
    if choice in ("0", "1"):
        return choice == "1"
    return port == LIVE_PORT or bool((env.get("ERW_HOME") or "").strip())


class Scheduler:
    def __init__(
        self,
        session_factory: Callable[[], Any],
        *,
        run: Callable[..., dict[str, Any]] = news.run_check,
        clock: Callable[[], datetime] = utcnow,
        tick_s: float = TICK_S,
        first_s: float = FIRST_S,
    ) -> None:
        self._factory = session_factory
        self._run = run
        self._clock = clock
        self._tick_s, self._first_s = tick_s, first_s
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._manual: threading.Thread | None = None
        self._guard = threading.Lock()
        self.error = ""  # why the last tick itself failed (not a company's failure: those are stored)

    # ---- one decision (what the loop does each time it wakes)
    def tick(self) -> dict[str, Any] | None:
        """Run the check if one is due. Returns the run's record, or None when nothing was due."""
        factory = self._factory()
        what = news.plan(
            news.frequency(factory),
            news.last_run(factory),
            str(news.get_state(factory, "last_ok") or ""),
            self._clock(),
            news.get_state(factory, "running"),
        )
        if not what:
            return None
        return self._run(factory, only=what, trigger="schedule")

    def _safe_tick(self) -> None:
        try:
            self.tick()
            self.error = ""
        except Exception as exc:  # noqa: BLE001 - the loop must survive anything; the bubble shows it
            self.error = f"{type(exc).__name__}: {exc}"
            log.exception("news check failed")

    def _loop(self) -> None:
        if self._stop.wait(self._first_s):
            return
        while not self._stop.is_set():
            self._safe_tick()
            self._wake.wait(self._tick_s)
            self._wake.clear()

    def start(self) -> bool:
        """Start the background loop (once). Returns whether this call started it."""
        with self._guard:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="news-schedule", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    # ---- "Check now"
    def check_now(self) -> bool:
        """Check every company now, in the background. False when a check is already running."""
        with self._guard:
            if self.busy():
                return False

            def work() -> None:
                try:
                    self._run(self._factory(), only="all", trigger="manual")
                    self.error = ""
                except Exception as exc:  # noqa: BLE001
                    self.error = f"{type(exc).__name__}: {exc}"
                    log.exception("news check failed")

            self._manual = threading.Thread(target=work, name="news-check", daemon=True)
            self._manual.start()
            return True

    def busy(self) -> bool:
        if self._manual is not None and self._manual.is_alive():
            return True
        return news.running(self._factory(), self._clock()) is not None


__all__ = ["FIRST_S", "TICK_S", "Scheduler", "enabled"]
