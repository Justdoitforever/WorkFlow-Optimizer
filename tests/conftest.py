"""Shared fixtures, the fast and slow tiers, and the rule that no test reaches the network.

Tiers (AGENTS.md, docs/perf/tests.md):

* ``uv run pytest -q`` is the fast tier: tests marked ``slow`` are skipped (and counted as skipped).
* ``uv run pytest -q --slow`` runs everything; CI does this on every push to ``main``.
* A slow test named on the command line (``pytest path/test_x.py::test_name``) runs without ``--slow``,
  and ``-m slow`` runs only the slow ones.
"""

from __future__ import annotations

import os
import socket
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from erw.db.session import get_sessionmaker, init_db
from erw.services import RunService, StageWorkflow, events


# ------------------------------------------------------------------ tiers
def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--slow",
        action="store_true",
        default=os.environ.get("ERW_SLOW_TESTS") == "1",
        help="also run the tests marked slow (CI does; the default run skips them)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--slow") or config.getoption("-m"):
        return
    skip = pytest.mark.skip(reason="slow: run with --slow (CI runs these on every push to main)")
    for item in items:
        if "slow" in item.keywords and not named_on_command_line(item.nodeid, config.args):
            item.add_marker(skip)


def named_on_command_line(nodeid: str, args: list[str]) -> bool:
    """Whether a test was asked for by name (``path::test`` or ``path::Class``), not just by its file or
    folder: then it runs even when it is slow."""
    asked = [a.replace("\\", "/") for a in args if "::" in a]
    return any(nodeid == a or nodeid.startswith((a + "::", a + "[")) for a in asked)


# ------------------------------------------------------------------ no network
LOCAL = {"127.0.0.1", "::1", "localhost", "0.0.0.0", ""}  # noqa: S104 - compared with, never bound to


class NetworkBlocked(RuntimeError):
    pass


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """A test that tries to reach another machine (SEC EDGAR, Yahoo, Hugging Face) fails at once with the
    address, instead of passing or failing with the weather. Loopback is allowed: some tests start a
    local server. Tests pass a stub client or a fixture file instead (tests/fixtures/sec)."""
    tried: list[str] = []
    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def host_of(address: object) -> str:
        return str(address[0]) if isinstance(address, tuple) and address else ""

    def connect(self: socket.socket, address: object) -> object:
        if self.family in (socket.AF_INET, socket.AF_INET6) and host_of(address) not in LOCAL:
            tried.append(f"connect to {address!r}")
            raise NetworkBlocked(f"a test tried to connect to {address!r}: stub the client instead")
        return real_connect(self, address)  # type: ignore[arg-type]

    def getaddrinfo(host: object, *args: object, **kwargs: object) -> object:
        name = host.decode() if isinstance(host, bytes) else str(host or "")
        if name not in LOCAL and not name.startswith("127."):
            tried.append(f"look up {name!r}")
            raise NetworkBlocked(f"a test tried to look up {name!r}: stub the client instead")
        return real_getaddrinfo(host, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    yield tried
    # Code that reads a source usually catches the failure and carries on without it (as it should), so
    # the attempt would go unnoticed: the test fails here instead.
    if tried:
        pytest.fail("the test reached for the network: " + "; ".join(sorted(set(tried))[:5]), pytrace=False)


# ------------------------------------------------------------------ database
@pytest.fixture(scope="session")
def _migrated_db(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """An empty database at the newest schema, migrated once per test run.

    Each test gets its own copy (:func:`db_url`), so tests stay isolated exactly as when every test ran
    the migrations itself; that took about 45 ms a test, the copy takes under 2 ms."""
    path = tmp_path_factory.mktemp("schema") / "template.db"
    init_db(f"sqlite:///{path.as_posix()}")
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # everything into the one file before it is read
    finally:
        conn.close()
    return path.read_bytes()


@pytest.fixture
def db_url(tmp_path: Path, _migrated_db: bytes) -> str:
    path = tmp_path / "test.db"
    path.write_bytes(_migrated_db)
    return f"sqlite:///{path.as_posix()}"


@pytest.fixture
def session_factory(db_url):
    return get_sessionmaker(db_url)


@pytest.fixture
def wf(session_factory):
    events.clear()
    yield StageWorkflow(session_factory, analyst="tester")
    events.clear()


@pytest.fixture
def runs(session_factory):
    return RunService(session_factory)


@pytest.fixture(autouse=True)
def _own_documents_folder(monkeypatch, tmp_path_factory):
    """Tests never read or write this computer's uploaded documents (``data/documents``,
    erw.services.research_docs): each test gets an empty folder of its own, made the first time it is
    asked for. Otherwise a broker report uploaded here changes what a test sees (Street sources, KPIs),
    and tests leave files behind. Tests that need documents put them there or pass ``base``."""
    from erw.services import research_docs

    made: list[Path] = []

    def root() -> Path:
        if not made:
            made.append(tmp_path_factory.mktemp("documents"))
        return made[0]

    monkeypatch.setattr(research_docs, "root", root)


@pytest.fixture(autouse=True)
def _no_price_downloads(monkeypatch):
    """Tests never call out for share prices (erw.ingest.prices_yahoo); tests that need prices pass them. An
    empty key also keeps the owner's Tiingo key in .env from being read."""
    monkeypatch.setenv("ERW_PRICES_YAHOO", "0")
    monkeypatch.setenv("ERW_TIINGO_KEY", "")


@pytest.fixture(autouse=True)
def _no_cached_company_list(monkeypatch):
    """The document screen (erw.services.doc_screen) reads SEC's company list from the cache when it is
    there; tests run the same with or without one on this computer. Tests of the list pass it."""
    monkeypatch.setenv("ERW_SCREEN_COMPANY_LIST", "0")


@pytest.fixture(autouse=True)
def _no_peer_downloads(monkeypatch):
    """Tests never load peers' financials from SEC EDGAR in the background (erw.services.peer_data);
    tests of the loader turn it on with a stubbed client."""
    monkeypatch.setenv("ERW_PEER_FETCH", "0")


@pytest.fixture(autouse=True)
def _no_cached_call_scan(monkeypatch):
    """The Stage 2 agent never reads this computer's cached earnings-call competitor scans, and opening a
    run starts no scan (erw.services.competitor_scan). Tests of the scan pass ``cache_base`` and call it."""
    monkeypatch.setenv("ERW_CALL_SCAN", "0")


@pytest.fixture(autouse=True)
def _no_public_data(monkeypatch):
    """The Stage 2 public-data agent (erw.agents.stage2_data: FRED, BLS, ClinicalTrials.gov, ...) is off in
    a run's agent pass; its own tests build it with a stub HTTP client and call ``run``."""
    monkeypatch.setenv("ERW_PUBLIC_DATA", "0")
