from __future__ import annotations

import pytest

from erw.db.session import get_sessionmaker, init_db
from erw.services import RunService, StageWorkflow, events


@pytest.fixture
def db_url(tmp_path):
    url = f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    init_db(url)
    return url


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
