"""FinBERT in a process of its own, so its memory goes back to the system when it is done.

torch, transformers and the model take 500 to 700 MB once loaded, and a process that has imported torch
never gives all of that back: after ``FinBertBackend.unload`` the app server still held about 200 MB more
than before, for as long as it ran (docs/perf/memory.md). :class:`WorkerBackend` has the same methods as
:class:`erw.nlp.finbert.FinBertBackend` but runs them in a child process (``python -m
erw.nlp.finbert_worker``), started on first use and stopped by :meth:`WorkerBackend.unload` or after
``ERW_FINBERT_IDLE_S`` seconds without a request (two minutes by default: the child holds about 870 MB
while it lives, and starting it again takes seconds once the model is on disk). The scores are the same
numbers: the child runs the same ``FinBertBackend``, and floats cross the pipe as JSON, which is exact.

One request and one answer per line of JSON over the child's stdin and stdout. Anything a library prints
goes to stderr, so it cannot corrupt an answer. When the server exits, the child's stdin closes and it
exits too. ``ERW_FINBERT_INPROCESS=1`` goes back to loading the model in the calling process.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

IDLE_S = 120.0


def idle_seconds() -> float:
    try:
        return float(os.environ.get("ERW_FINBERT_IDLE_S") or IDLE_S)
    except ValueError:
        return IDLE_S


class WorkerBackend:
    """A :class:`erw.nlp.finbert.SentimentBackend` whose model lives in a child process."""

    def __init__(self, model_id: str | None = None, batch_size: int = 16) -> None:
        from erw.nlp.finbert import DEFAULT_MODEL

        self.model_id = model_id or os.environ.get("ERW_FINBERT_MODEL", DEFAULT_MODEL)
        self.batch_size = batch_size
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.RLock()
        self._timer: threading.Timer | None = None

    # ``call_auto`` asks whether the model was already loaded (``_pipe is None`` = not loaded) before
    # deciding who unloads it; the worker being alive is the same question.
    @property
    def _pipe(self) -> Any:
        proc = self._proc
        return proc if proc is not None and proc.poll() is None else None

    def command(self) -> list[str]:
        return [sys.executable, "-m", "erw.nlp.finbert_worker", self.model_id, str(self.batch_size)]

    def _start(self) -> subprocess.Popen[str]:
        proc = self._pipe
        if proc is not None:
            return proc
        import erw

        env = dict(os.environ)
        src = str(Path(erw.__file__).resolve().parents[1])  # works from a checkout that is not installed
        env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONIOENCODING"] = "utf-8"
        self._proc = subprocess.Popen(  # noqa: S603 - our own interpreter and module
            self.command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return self._proc

    def _ask(self, request: dict[str, Any]) -> Any:
        with self._lock:
            self._cancel_timer()
            proc = self._start()
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(json.dumps(request) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
            except OSError as exc:
                self.unload()
                raise RuntimeError(f"The FinBERT process stopped: {exc}") from exc
            if not line:
                code = proc.poll()
                self.unload()
                raise RuntimeError(f"The FinBERT process stopped without an answer (exit code {code}).")
            answer = json.loads(line)
            self._arm_timer()
            if not answer.get("ok"):
                raise RuntimeError(str(answer.get("error") or "FinBERT failed."))
            return answer["result"]

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _arm_timer(self) -> None:
        self._cancel_timer()
        self._timer = threading.Timer(idle_seconds(), self._idle)
        self._timer.daemon = True
        self._timer.start()

    def _idle(self) -> None:
        if self._lock.acquire(blocking=False):  # a request in flight keeps the worker
            try:
                self.unload()
            finally:
                self._lock.release()

    def score(self, texts: Sequence[str]) -> list[dict[str, float]]:
        if not texts:
            return []
        return [dict(row) for row in self._ask({"op": "score", "texts": list(texts)})]

    def attribute(self, text: str, steps: int = 24) -> list[tuple[str, float]]:
        return [(str(w), float(v)) for w, v in self._ask({"op": "attribute", "text": text, "steps": steps})]

    def unload(self) -> None:
        """Stop the child process: all of the model's memory goes back to the system."""
        with self._lock:
            self._cancel_timer()
            proc, self._proc = self._proc, None
            if proc is None:
                return
            try:
                if proc.stdin is not None:
                    proc.stdin.close()  # the worker's loop ends when its input does
                proc.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
            finally:
                if proc.stdout is not None:
                    proc.stdout.close()


def serve(backend: Any, lines: Any, out: Any) -> None:
    """Answer requests until the input ends. One JSON object per line each way."""
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
            if req["op"] == "score":
                result: Any = backend.score(req["texts"])
            elif req["op"] == "attribute":
                result = backend.attribute(req["text"], int(req.get("steps") or 24))
            else:
                raise ValueError(f"unknown request {req['op']!r}")
            answer = {"ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001 - sent back and raised in the server
            answer = {"ok": False, "error": str(exc) or type(exc).__name__}
        out.write(json.dumps(answer) + "\n")
        out.flush()


def main(argv: list[str]) -> int:
    from erw.nlp.finbert import FinBertBackend

    answers = sys.stdout
    sys.stdout = sys.stderr  # whatever a library prints must not land among the answers
    for stream in (sys.stdin, answers):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    backend = FinBertBackend(argv[1] if len(argv) > 1 else None, int(argv[2]) if len(argv) > 2 else 16)
    serve(backend, sys.stdin, answers)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
