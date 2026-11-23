"""One live server on http://127.0.0.1:8050 that always runs the latest ``origin/main``.

Start it with ``scripts\\start-live.cmd`` (Windows) or ``python scripts/live_server.py``; stop it with
``scripts\\stop-live.cmd`` or ``python scripts/live_server.py --stop``. Standard library only.

Layout (``--root``, default ``<main checkout>-live``, e.g. ``C:\\Users\\you\\WorkFlow-Optimizer-live``)::

    repo\\      clean clone of the GitHub repo, at the served commit (this script runs from here)
    a\\, b\\     two git worktrees ("slots"), each with its own .venv
    logs\\      live.log (supervisor) and app-a.log / app-b.log (each app's output)
    status.json current commit, last restart, last error

How it works:

* A small proxy owns port 8050 and forwards every request to the app in the active slot (8051/8052).
* Every ``--interval`` seconds it fetches ``origin/main``. When main moves it prepares the *idle* slot:
  checks out the new commit, ``uv sync``, backs up the database and runs the Alembic migrations if the
  schema changed, starts the app there and waits for ``/healthz`` to report the new commit and the page
  layout to build. Only then does the proxy switch over and the old app stop. Nobody sees a restart.
* If the new commit fails to start, the old one keeps serving and the error goes to the log and
  ``status.json``; that commit is not retried until main moves again.
* On every check it also reads the app's memory from ``/healthz``. Past ``--memory-limit-mb`` (600 by
  default; ``ERW_LIVE_MEMORY_LIMIT_MB``; 0 turns it off) it starts a fresh copy of the same commit in the
  idle slot and switches over, exactly like a deploy, so nobody sees a restart; the old copy is stopped
  once the requests it is still answering have finished. At most one such restart every
  ``MEMORY_COOLDOWN_S``, each logged with the figure that set it off.
* The data stays the user's own: the apps run with ``ERW_HOME=<main checkout>`` so ``.env``,
  ``data/erw.db`` and ``data/cache`` come from there (see ``erw.config``). Nothing is copied. Backups go
  to ``<main checkout>/data/backups/erw-live-*.db`` (the newest 10 are kept).
* No session edits the live folders. A second supervisor refuses to start while one is running.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import logging
import logging.handlers
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
SLOTS = {"a": 8051, "b": 8052}
HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
}
KEEP_BACKUPS = 10
START_TIMEOUT_S = 240
MEMORY_LIMIT_MB = 600  # the app holds 150 to 250 MB in normal use (docs/perf/memory.md)
MEMORY_COOLDOWN_S = 600  # never restart for memory more often than this
DRAIN_TIMEOUT_S = 180  # how long a replaced app may finish the requests it is answering

log = logging.getLogger("live")


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ------------------------------------------------------------------ status


@dataclass
class Status:
    state: str = "starting"  # starting | serving | deploying | down
    commit: str = ""  # full hash being served
    commit_time: str = ""
    slot: str = ""
    app_port: int = 0
    app_pid: int = 0
    proxy_port: int = 8050
    origin_main: str = ""
    last_restart: str = ""
    last_check: str = ""
    last_error: str = ""
    failed_commit: str = ""
    memory_mb: float = 0.0  # what the app holds (the larger of resident and private memory)
    memory_limit_mb: int = 0
    memory_restarts: int = 0
    last_memory_restart: str = ""
    supervisor_pid: int = field(default_factory=os.getpid)
    supervisor_started: str = field(default_factory=now)


class Supervisor:
    def __init__(self, args: argparse.Namespace) -> None:
        self.root: Path = args.root
        self.home: Path = args.home
        self.port: int = args.port
        self.interval: int = args.interval
        self.repo = self.root / "repo"
        self.logs = self.root / "logs"
        self.memory_limit: int = max(0, int(getattr(args, "memory_limit_mb", 0) or 0))
        self.status = Status(proxy_port=self.port, memory_limit_mb=self.memory_limit)
        self.in_flight: dict[int, int] = {}  # app port -> requests the proxy is waiting on
        self.flight_lock = threading.Lock()
        self.last_memory_restart = 0.0
        self.procs: dict[str, subprocess.Popen[bytes]] = {}
        self.lock = threading.Lock()
        self.backed_up_this_run = False
        self.uv = find_uv()

    # -------------------------------------------------------------- bookkeeping

    def save(self, **changes: Any) -> None:
        with self.lock:
            for k, v in changes.items():
                setattr(self.status, k, v)
            tmp = self.root / "status.json.tmp"
            tmp.write_text(json.dumps(asdict(self.status), indent=2), encoding="utf-8")
            os.replace(tmp, self.root / "status.json")

    def backend_port(self) -> int:
        return self.status.app_port if self.status.state in ("serving", "deploying") else 0

    # -------------------------------------------------------------- git

    def git(self, *args: str, cwd: Path | None = None) -> str:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        out = subprocess.run(
            ["git", *args], cwd=cwd or self.repo, capture_output=True, text=True, env=env, timeout=300
        )
        if out.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {(out.stderr or out.stdout).strip()[-600:]}")
        return out.stdout.strip()

    def origin_main(self) -> str:
        self.git("fetch", "--quiet", "origin", "main")
        return self.git("rev-parse", "origin/main")

    # -------------------------------------------------------------- deploy

    def idle_slot(self) -> str:
        return "b" if self.status.slot == "a" else "a"

    def deploy(self, sha: str, why: str = "") -> bool:
        """Start ``sha`` in the idle slot and switch to it once it is healthy. True when it now serves."""
        slot = self.idle_slot()
        path = self.root / slot
        short = sha[:7]
        log.info("%s %s into slot %s", why or "deploying", short, slot)
        self.save(state="deploying" if self.status.commit else "starting")
        old_sha = self.status.commit
        try:
            if (path / ".git").exists():
                self.git("checkout", "--quiet", "--detach", "--force", sha, cwd=path)
            else:
                self.git("worktree", "prune")
                self.git("worktree", "add", "--quiet", "--detach", "--force", str(path), sha)
            self.run_step(path, [self.uv, "sync", "--frozen"], "uv sync")
            python = slot_python(path)
            prepare = [str(python), str(path / "scripts" / "live_server.py"), "--prepare-db"]
            if not self.backed_up_this_run:
                prepare.append("--force-backup")
            self.run_step(path, prepare, "database backup and migrations")
            self.backed_up_this_run = True
            port = free_port(SLOTS[slot], avoid={self.port, self.status.app_port})
            proc = self.start_app(path, slot, port, sha)
            self.wait_healthy(proc, port, short)
        except Exception as exc:
            self.stop_slot(slot)
            msg = f"{short} did not start: {exc}"
            log.error(msg)
            if old_sha:
                log.error("still serving %s", old_sha[:7])
            self.save(
                state="serving" if old_sha else "down",
                last_error=f"{now()} {msg}",
                # a restart of the commit already being served must not mark that commit as failed
                failed_commit=sha if sha != old_sha else self.status.failed_commit,
            )
            return False
        old_slot, old_port = self.status.slot, self.status.app_port
        self.save(
            state="serving",
            commit=sha,
            commit_time=self.git("log", "-1", "--format=%cI", sha),
            slot=slot,
            app_port=port,
            app_pid=proc.pid,
            last_restart=now(),
            failed_commit="",
        )
        log.info("now serving %s from slot %s (port %s)", short, slot, port)
        if old_slot and old_slot != slot:
            self.drain(old_port)  # let requests already sent to the old app finish
            self.stop_slot(old_slot)
        with contextlib.suppress(RuntimeError):  # keep repo\ (and this script on disk) at the served commit
            self.git("checkout", "--quiet", "--detach", "--force", sha)
        return True

    # -------------------------------------------------------------- requests in flight, memory

    def flight(self, port: int, change: int) -> None:
        with self.flight_lock:
            self.in_flight[port] = max(0, self.in_flight.get(port, 0) + change)

    def drain(self, port: int, timeout: float = DRAIN_TIMEOUT_S) -> None:
        """Wait until the proxy has no request left with the app on ``port`` (new ones already go to the
        other app), at least two seconds and at most ``timeout``: an upload or an agent run that was
        under way is answered, not cut off."""
        time.sleep(2)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.flight_lock:
                left = self.in_flight.get(port, 0)
            if left <= 0:
                return
            time.sleep(0.5)
        log.warning("stopping the old app with %s request(s) still unanswered after %ss", left, int(timeout))

    def app_memory(self) -> float | None:
        """What the serving app holds, in MB, from its ``/healthz``; None when it does not say."""
        port = self.backend_port()
        if not port:
            return None
        try:
            figures = json.loads(http_get(port, "/healthz")).get("memory") or {}
        except (OSError, ValueError, http.client.HTTPException, RuntimeError):
            return None
        values = [
            float(figures[k]) for k in ("rss_mb", "private_mb") if isinstance(figures.get(k), int | float)
        ]
        return max(values) if values else None

    def check_memory(self) -> bool:
        """Restart the app (same commit, fresh process) when it holds more than the limit. True if it did."""
        held = self.app_memory()
        if held is None:
            return False
        self.save(memory_mb=round(held, 1))
        if not self.memory_limit or held <= self.memory_limit or not self.status.commit:
            return False
        since = time.monotonic() - self.last_memory_restart
        if self.last_memory_restart and since < MEMORY_COOLDOWN_S:
            return False
        self.last_memory_restart = time.monotonic()
        log.warning(
            "the app holds %.0f MB, over the %s MB limit: starting a fresh copy", held, self.memory_limit
        )
        if not self.deploy(self.status.commit, why="memory restart of"):
            return False
        self.save(
            memory_restarts=self.status.memory_restarts + 1,
            last_memory_restart=f"{now()} at {held:.0f} MB (limit {self.memory_limit} MB)",
        )
        fresh = self.app_memory()
        if fresh is not None:
            self.save(memory_mb=round(fresh, 1))
            log.info("memory restart done: %.0f MB before, %.0f MB now", held, fresh)
        return True

    def run_step(self, cwd: Path, cmd: list[str], what: str) -> None:
        env = app_env(self.home)
        out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env, timeout=1800)
        if out.returncode != 0:
            tail = (out.stderr or out.stdout).strip()[-1500:]
            raise RuntimeError(f"{what} failed (exit {out.returncode}): {tail}")
        for line in (out.stdout or "").strip().splitlines()[-5:]:
            log.info("  %s: %s", what, line)

    def start_app(self, path: Path, slot: str, port: int, sha: str) -> subprocess.Popen[bytes]:
        self.logs.mkdir(parents=True, exist_ok=True)
        env = app_env(self.home)
        env.update(
            ERW_DEBUG="0",
            ERW_HOST="127.0.0.1",
            ERW_PORT=str(port),
            ERW_COMMIT=sha,
            ERW_COMMIT_TIME=self.git("log", "-1", "--format=%cI", sha),
        )
        out = open(self.logs / f"app-{slot}.log", "wb")  # noqa: SIM115 - handed to the child
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0  # type: ignore[attr-defined]
        proc = subprocess.Popen(
            [str(slot_python(path)), "-m", "app"],
            cwd=path,
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
        self.procs[slot] = proc
        log.info("started app pid %s on port %s", proc.pid, port)
        return proc

    def wait_healthy(self, proc: subprocess.Popen[bytes], port: int, short: str) -> None:
        deadline = time.monotonic() + START_TIMEOUT_S
        last = "no answer yet"
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"the app exited with code {proc.returncode} (see logs)")
            try:
                health = json.loads(http_get(port, "/healthz"))
                if health.get("commit") != short:
                    raise RuntimeError(f"/healthz reports commit {health.get('commit')!r}, wanted {short}")
                http_get(port, "/")
                http_get(port, "/_dash-layout")  # builds every page's layout: catches import/layout errors
                return
            except (OSError, ValueError, http.client.HTTPException, RuntimeError) as exc:
                last = str(exc)
                time.sleep(2)
        raise RuntimeError(f"not healthy after {START_TIMEOUT_S}s: {last}")

    def stop_slot(self, slot: str) -> None:
        proc = self.procs.pop(slot, None)
        if proc is None or proc.poll() is not None:
            return
        log.info("stopping app pid %s (slot %s)", proc.pid, slot)
        kill_tree(proc.pid)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=15)

    def stop_all(self) -> None:
        for slot in list(self.procs):
            self.stop_slot(slot)

    # -------------------------------------------------------------- main loop

    def run(self) -> None:
        self.save(state="starting")
        cleanup_orphans(self.root)
        start_proxy(self)
        log.info("proxy listening on http://127.0.0.1:%s", self.port)
        while True:
            try:
                target = self.origin_main()
                self.save(origin_main=target, last_check=now())
                current = self.procs.get(self.status.slot)
                died = bool(self.status.commit) and (current is None or current.poll() is not None)
                if died:
                    log.error("the app on slot %s stopped; starting it again", self.status.slot)
                    msg = f"{now()} the app on slot {self.status.slot} stopped"
                    self.save(state="down", last_error=msg, commit="", failed_commit="")
                if target != self.status.commit and target != self.status.failed_commit:
                    self.deploy(target)
                elif not died:
                    self.check_memory()
            except Exception as exc:  # noqa: BLE001 - keep serving whatever happens
                log.exception("check failed")
                self.save(last_error=f"{now()} {exc}")
            time.sleep(self.interval)


# ------------------------------------------------------------------ proxy


def start_proxy(sup: Supervisor) -> None:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _forward(self) -> None:
            port = sup.backend_port()
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            if not port:
                return self._unavailable()
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS}
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=900)
            sup.flight(port, +1)  # counted so a replaced app is stopped only when it has answered
            try:
                conn.request(self.command, self.path, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
            except (OSError, http.client.HTTPException):
                return self._unavailable()
            finally:
                conn.close()
                sup.flight(port, -1)
            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() not in HOP_HEADERS:
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _unavailable(self) -> None:
            st = sup.status
            text = (
                "<!doctype html><meta http-equiv=refresh content=5><title>Starting</title>"
                "<body style='font-family:sans-serif;padding:2em'><h3>The workbench is starting</h3>"
                f"<p>State: {st.state}. This page retries every 5 seconds.</p>"
                f"<p style='color:#a33'>{st.last_error}</p>"
            ).encode()
            self.send_response(503)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(text)))
            self.send_header("Retry-After", "5")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(text)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _forward

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = False  # on Windows SO_REUSEADDR lets two servers share 8050: never

        def server_bind(self) -> None:
            if WINDOWS:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # type: ignore[attr-defined]
            super().server_bind()

    try:
        server = Server(("127.0.0.1", sup.port), Handler)
    except OSError as exc:
        raise SystemExit(
            f"Port {sup.port} is in use ({exc}). Stop the other server first "
            f"(PowerShell: Get-NetTCPConnection -LocalPort {sup.port} -State Listen)."
        ) from exc
    threading.Thread(target=server.serve_forever, name="proxy", daemon=True).start()


# ------------------------------------------------------------------ helpers


def find_uv() -> str:
    uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / ("uv.exe" if WINDOWS else "uv"))
    if not Path(uv).exists() and not shutil.which(uv):
        raise SystemExit("uv not found. Install it (see README) and start again.")
    return uv


def slot_python(path: Path) -> Path:
    return path / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def app_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")}
    for k in [k for k in env if k.startswith("ERW_")]:
        del env[k]  # settings come from <home>/.env, as for the user's own runs
    env.update(ERW_HOME=str(home), PYTHONUTF8="1")
    return env


def http_get(port: int, path: str) -> str:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", "replace")
    finally:
        conn.close()
    if resp.status != 200:
        raise RuntimeError(f"GET {path} -> {resp.status}")
    return body


def port_free(port: int) -> bool:
    with socket.socket() as s:
        if WINDOWS:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # type: ignore[attr-defined]
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def free_port(preferred: int, avoid: set[int]) -> int:
    for port in [preferred, *range(8053, 8060)]:
        if port not in avoid and port_free(port):
            return port
    raise RuntimeError("no free port in 8051-8059 for the app")


def kill_tree(pid: int) -> None:
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(os.getpgid(pid), signal.SIGTERM)


def cleanup_orphans(root: Path) -> None:
    """Stop apps a previous supervisor left behind (killed without cleaning up): any python whose command
    line runs from <root>\a or <root>\b. Nothing outside the live folder is touched."""
    if not WINDOWS:
        return
    slots = [str(root / s) for s in SLOTS]
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        'ForEach-Object { "$($_.ProcessId)`t$($_.CommandLine)" }'
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60
    ).stdout
    for line in out.splitlines():
        pid, _, cmd = line.partition("	")
        if pid.strip().isdigit() and int(pid) != os.getpid() and any(s.lower() in cmd.lower() for s in slots):
            if "-m app" in cmd:
                log.info("stopping a left-over app, pid %s", pid)
                kill_tree(int(pid))


def setup_logging(logs: Path) -> None:
    logs.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    handler = logging.handlers.RotatingFileHandler(
        logs / "live.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    console = logging.StreamHandler(sys.stdout)
    for h in (handler, console):
        h.setFormatter(fmt)
        log.addHandler(h)
    log.setLevel(logging.INFO)


@contextlib.contextmanager
def single_instance(root: Path):  # type: ignore[no-untyped-def]
    """Hold <root>/supervisor.lock for the whole run; a second supervisor stops at once."""
    lock_path = root / "supervisor.lock"
    fh = open(lock_path, "a+")  # noqa: SIM115 - held open for the whole run
    try:
        if WINDOWS:
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit(f"A live server is already running (see {root / 'status.json'}).") from None
    (root / "supervisor.pid").write_text(str(os.getpid()), encoding="utf-8")
    try:
        yield
    finally:
        fh.close()
        with contextlib.suppress(OSError):
            (root / "supervisor.pid").unlink()


# ------------------------------------------------------------------ database step (runs in a slot's venv)


def prepare_db(force_backup: bool) -> None:
    """Back up the database when the schema is about to change (or when asked), then migrate.

    Runs with the slot's own Python so it uses the same code and migrations as the app about to start.
    """
    import sqlite3

    import sqlalchemy as sa
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    from erw.config import home, settings
    from erw.db.session import alembic_config, init_db

    url = settings().db_url
    heads = set(ScriptDirectory.from_config(alembic_config(url)).get_heads())
    engine = sa.create_engine(url)
    with engine.connect() as conn:
        current = set(MigrationContext.configure(conn).get_current_heads())
    engine.dispose()
    changes = current != heads
    db_file = Path(url.removeprefix("sqlite:///")) if url.startswith("sqlite:///") else None
    if db_file and db_file.exists() and (changes or force_backup):
        backups = home() / "data" / "backups"
        backups.mkdir(parents=True, exist_ok=True)
        dest = backups / f"erw-live-{datetime.now():%Y%m%d-%H%M%S}.db"
        src, dst = sqlite3.connect(db_file), sqlite3.connect(dest)
        with dst:
            src.backup(dst)  # consistent copy even while the old app is writing
        src.close()
        dst.close()
        print(f"backed up the database to {dest.name}")
        for old in sorted(backups.glob("erw-live-*.db"))[:-KEEP_BACKUPS]:
            old.unlink()
    if changes:
        init_db(url)
        print(f"migrated the database to {', '.join(sorted(heads))}")
    else:
        print("database schema already current")


# ------------------------------------------------------------------ entry points


def bootstrap(root: Path, home: Path) -> Path:
    """Create <root>/repo as a clean clone of the same GitHub repo, if it isn't there yet."""
    repo = root / "repo"
    if not (repo / ".git").exists():
        url = subprocess.run(
            ["git", "remote", "get-url", "origin"], cwd=home, capture_output=True, text=True, check=True
        ).stdout.strip()
        root.mkdir(parents=True, exist_ok=True)
        print(f"Cloning {url} into {repo} ...")
        subprocess.run(["git", "clone", "--quiet", "--no-checkout", url, str(repo)], check=True)
        subprocess.run(["git", "checkout", "--quiet", "--detach", "origin/main"], cwd=repo, check=True)
    return repo / "scripts" / "live_server.py"


def stop(root: Path) -> None:
    pid_file = root / "supervisor.pid"
    if not pid_file.exists():
        print("No live server is running.")
        return
    pid = int(pid_file.read_text(encoding="utf-8").strip())
    kill_tree(pid)  # the supervisor and both apps
    print(f"Stopped the live server (pid {pid}).")


def default_home() -> Path:
    """ERW_LIVE_HOME, else the main checkout: <X> when this copy runs from <X>-live/repo, else this repo."""
    if os.environ.get("ERW_LIVE_HOME"):
        return Path(os.environ["ERW_LIVE_HOME"])
    if HERE.name == "repo" and HERE.parent.name.endswith("-live"):
        return HERE.parent.with_name(HERE.parent.name.removesuffix("-live"))
    return HERE


def parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, help="the user's main checkout (holds .env and data/)")
    p.add_argument("--root", type=Path, help="live folder (default: <home>-live)")
    p.add_argument("--port", type=int, default=8050)
    p.add_argument("--interval", type=int, default=45, help="seconds between checks of origin/main")
    p.add_argument(
        "--memory-limit-mb",
        type=int,
        default=int(os.environ.get("ERW_LIVE_MEMORY_LIMIT_MB") or MEMORY_LIMIT_MB),
        help="restart the app when it holds more than this (0 = never); default %(default)s",
    )
    p.add_argument("--stop", action="store_true", help="stop the running live server")
    p.add_argument("--status", action="store_true", help="print status.json")
    p.add_argument("--prepare-db", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--force-backup", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    if args.prepare_db:
        return args
    args.home = (args.home or default_home()).resolve()
    args.root = (args.root or args.home.with_name(args.home.name + "-live")).resolve()
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse(sys.argv[1:] if argv is None else argv)
    if args.prepare_db:
        prepare_db(args.force_backup)
        return 0
    if args.stop:
        stop(args.root)
        return 0
    if args.status:
        status = args.root / "status.json"
        print(status.read_text(encoding="utf-8") if status.exists() else "No status yet.")
        return 0
    if not (args.home / ".git").exists():
        raise SystemExit(f"{args.home} is not a git checkout; pass --home")
    if HERE != args.root / "repo":
        # Started from a working copy: run the copy in <root>/repo instead, which tracks origin/main.
        script = bootstrap(args.root, args.home)
        cmd = [sys.executable, str(script), "--home", str(args.home), "--root", str(args.root)]
        cmd += ["--port", str(args.port), "--interval", str(args.interval)]
        cmd += ["--memory-limit-mb", str(args.memory_limit_mb)]
        try:
            return subprocess.call(cmd)
        except KeyboardInterrupt:
            return 0
    setup_logging(args.root / "logs")
    with single_instance(args.root):
        sup = Supervisor(args)
        log.info("live server: home %s, root %s", args.home, args.root)
        log.info("memory limit for the app: %s", f"{sup.memory_limit} MB" if sup.memory_limit else "off")
        try:
            sup.run()
        except KeyboardInterrupt:
            log.info("stopping")
        finally:
            sup.stop_all()
            sup.save(state="down", app_pid=0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
