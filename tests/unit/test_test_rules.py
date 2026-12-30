"""The rules the test suite itself runs under (tests/conftest.py, scripts/test_changed.py,
scripts/ci_status.py; docs/perf/tests.md): no network, one migrated database copied per test, slow tests
out of the default run, and the right tests chosen for a change."""

from __future__ import annotations

import importlib.util
import socket
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

from tests import conftest

ROOT = Path(__file__).resolve().parents[2]


def _script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


# ------------------------------------------------------------------ no network
def test_reaching_another_machine_is_refused_and_recorded(_no_network):
    with pytest.raises(conftest.NetworkBlocked, match="sec.gov"):
        socket.getaddrinfo("www.sec.gov", 443)
    with pytest.raises(conftest.NetworkBlocked):
        socket.create_connection(("192.0.2.10", 443), timeout=1)  # a documentation-only address
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(conftest.NetworkBlocked):
            sock.connect(("192.0.2.10", 443))
    finally:
        sock.close()
    assert len(_no_network) == 3 and "www.sec.gov" in _no_network[0]
    _no_network.clear()  # otherwise this test fails, as any test that reaches out does


def test_a_caught_network_error_still_fails_the_test(_no_network):
    """Code that reads a source catches the failure and carries on; the attempt is what is recorded."""
    try:
        import urllib.request

        urllib.request.urlopen("https://data.sec.gov/submissions/CIK0000000001.json", timeout=1)  # noqa: S310
    except Exception:  # noqa: BLE001 - as application code does
        pass
    assert _no_network and "data.sec.gov" in _no_network[0]
    _no_network.clear()


def test_loopback_is_allowed():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        client = socket.create_connection(("127.0.0.1", server.getsockname()[1]), timeout=5)
        client.close()
    finally:
        server.close()


# ------------------------------------------------------------------ database
def _schema(path: Path) -> list[tuple[str, str]]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name"
        ).fetchall()
        version = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    finally:
        conn.close()
    return [*rows, ("alembic_version rows", str(version))]


def test_each_test_gets_a_database_equal_to_a_freshly_migrated_one(db_url, tmp_path):
    from erw.db.session import init_db

    fresh = tmp_path / "fresh.db"
    init_db(f"sqlite:///{fresh.as_posix()}")
    mine = Path(db_url.removeprefix("sqlite:///"))
    assert mine.parent == tmp_path and _schema(mine) == _schema(fresh)
    conn = sqlite3.connect(mine)
    try:
        assert conn.execute("SELECT count(*) FROM research_run").fetchone() == (0,)
    finally:
        conn.close()


def test_a_write_in_one_test_database_does_not_reach_another(db_url, _migrated_db, runs):
    runs.start("Widget Corp", "WDGT")
    other = Path(db_url.removeprefix("sqlite:///")).with_name("other.db")
    other.write_bytes(_migrated_db)
    conn = sqlite3.connect(other)
    try:
        assert conn.execute("SELECT count(*) FROM research_run").fetchone() == (0,)
    finally:
        conn.close()


# ------------------------------------------------------------------ tiers
def test_a_slow_test_runs_when_it_is_named():
    named = conftest.named_on_command_line
    slow = "tests/unit/perf/test_memory.py::test_memory_returns_to_baseline_after_uploads"
    assert named(slow, [slow])
    assert named(slow, ["tests\\unit\\perf\\test_memory.py::test_memory_returns_to_baseline_after_uploads"])
    assert named("tests/x.py::TestA::test_b", ["tests/x.py::TestA"])
    assert named("tests/x.py::test_b[case1]", ["tests/x.py::test_b"])
    assert not named(slow, ["tests/unit/perf/test_memory.py"])  # its file or folder is not enough
    assert not named(slow, ["tests/unit/perf", "tests/unit/perf/test_memory.py::test_bounded_keeps"])
    assert not named("tests/x.py::test_bc", ["tests/x.py::test_b"])


def test_slow_marker_is_declared_and_used():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"slow:' in text and "--strict-markers" in text
    marked = [
        p for p in (ROOT / "tests").rglob("test_*.py") if "@pytest.mark.slow" in p.read_text(encoding="utf-8")
    ]
    assert len(marked) >= 5


# ------------------------------------------------------------------ scripts/test_changed.py
@pytest.fixture(scope="module")
def changed():
    return _script("test_changed")


def test_a_stage_page_runs_its_stage_and_the_smoke_set(changed):
    chosen, why, everything = changed.select(["app/pages/stage4_forecast.py"])
    assert not everything and "tests/unit/stage4" in chosen
    assert all(s in chosen or any(s.startswith(c + "/") for c in chosen) for s in changed.SMOKE)
    assert "tests/unit/stage4" in why["app/pages/stage4_forecast.py"]
    assert "tests/unit/stage2" not in chosen


def test_a_module_finds_the_tests_that_import_it(changed):
    tests = {
        "tests/unit/street/test_street.py": "from erw.services import street\n",
        "tests/unit/stage5/test_chips.py": "from erw.services import (\n    peer_data,\n    street,\n)\n",
        "tests/unit/stage4/test_lazy.py": "def test_x():\n    import erw.services.street as st\n",
        "tests/unit/stage1/test_brief.py": "a main street address, and from erw.ingest import street_ciq\n",
        "tests/unit/stage2/test_other.py": "from erw.services import streets\n",
        "tests/unit/test_rules.py": "ci = _script('ci_status')\n",
    }
    assert set(changed.by_name("src/erw/services/street.py", tests)) == {
        "tests/unit/street/test_street.py",
        "tests/unit/stage5/test_chips.py",
        "tests/unit/stage4/test_lazy.py",
    }
    assert changed.by_name("scripts/ci_status.py", tests) == ["tests/unit/test_rules.py"]
    assert changed.by_name("app/assets/theme.css", tests) == []


def test_shared_code_and_unknown_files_run_everything(changed):
    for path in (
        "tests/conftest.py",
        "pyproject.toml",
        "uv.lock",
        "src/erw/db/tables.py",
        "src/erw/domain/models.py",
    ):
        assert changed.select([path], {})[2], path
    assert changed.select(["src/erw/brand_new_module.py"], {})[2]
    assert not changed.select(["docs/perf/tests.md", "AGENTS.md", ".github/workflows/ci.yml"], {})[2]


def test_docs_only_changes_run_just_the_smoke_set(changed):
    chosen, why, everything = changed.select(["docs/perf/tests.md", "README.md"], {})
    assert not everything and why == {}
    assert chosen == changed.minimal(sorted(changed.SMOKE))


def test_a_changed_test_file_runs_itself_and_folders_swallow_their_files(changed):
    chosen, _why, _all = changed.select(
        ["tests/unit/street/test_consensus.py", "tests/unit/perf/test_page_speed.py"], {}
    )
    existing = [p for p in ("tests/unit/street/test_consensus.py",) if (ROOT / p).exists()]
    assert all(p in chosen for p in existing)
    assert changed.minimal(["tests/unit/layout", "tests/unit/layout/test_stage_layout.py"]) == [
        "tests/unit/layout"
    ]
    assert changed.select(["tests/unit/gone/test_deleted.py"], {})[1] == {
        "tests/unit/gone/test_deleted.py": []
    }


def test_every_area_and_smoke_path_exists(changed):
    for _pattern, targets in changed.AREAS:
        for t in targets:
            assert (ROOT / t).exists(), t
    for s in changed.SMOKE:
        assert (ROOT / s).exists(), s


# ------------------------------------------------------------------ scripts/ci_status.py
def test_ci_status_tells_red_from_not_running():
    ci = _script("ci_status")
    step = {"name": "Run uv run pytest -q --slow -ra", "conclusion": "failure"}
    ok = {
        "name": "test (ubuntu-latest)",
        "conclusion": "success",
        "steps": [{"name": "x", "conclusion": "success"}],
    }
    red = {"name": "test (ubuntu-latest)", "conclusion": "failure", "steps": [step]}
    unstarted = {"name": "test (windows-latest)", "conclusion": "failure", "steps": []}
    skipped = {"name": "setup script (windows-latest)", "conclusion": "skipped", "steps": []}

    assert ci.classify([ok, skipped])[0] == ci.OK
    code, lines = ci.classify([red, ok])
    assert code == ci.FAILED and "pytest" in lines[0] and "test (ubuntu-latest)" in lines[0]
    code, lines = ci.classify([unstarted, {**unstarted, "name": "setup script (ubuntu-latest)"}])
    assert code == ci.NOT_RUNNING and lines[0].startswith("NOT RUNNING")  # billing: nothing was tested
    code, lines = ci.classify([red, unstarted])
    assert code == ci.FAILED and any("did not start" in line for line in lines)


# ------------------------------------------------------------------ collection stays light
@pytest.mark.slow
def test_collecting_the_suite_loads_no_model_browser_or_pdf_library():
    """Importing every test module must not import torch, transformers, kaleido, pypdfium2 or pypdf: they
    are loaded by the few tests that use them, when those run. (plotly, openpyxl and reportlab come with
    the app's own modules.)"""
    import subprocess

    code = (
        "import sys, pytest\n"
        "pytest.main(['--collect-only', '-q', '-p', 'no:cacheprovider'])\n"
        "names = ('torch', 'transformers', 'kaleido', 'pypdfium2', 'pypdf')\n"
        "heavy = [m for m in names if m in sys.modules]\n"
        "print('HEAVY=' + ','.join(heavy), file=sys.stderr)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    marker = [line for line in done.stderr.splitlines() if line.startswith("HEAVY=")]
    assert marker == ["HEAVY="], (marker, done.stderr[-300:])
