import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_TMP = Path(tempfile.mkdtemp(prefix="cm-test-"))
os.environ["CM_DATA_DIR"] = str(_TMP)
# CI runs the same suite a second time against Postgres; everything else
# gets SQLite, which needs no service container.
os.environ["CM_DATABASE_URL"] = os.environ.get(
    "CM_TEST_DATABASE_URL", f"sqlite:///{_TMP / 'test.db'}"
)
os.environ["CM_MODE"] = "assist"
# The existing suite exercises the API as a trusted client. Auth behaviour is
# covered in test_auth.py, which enables it explicitly.
os.environ["CM_AUTH_ENABLED"] = "false"
# The built-in timer must not create real incidents during the test suite.
os.environ["CM_MONITOR_ENABLED"] = "false"


@pytest.fixture(autouse=True)
def fresh_db():
    from changemedic.db import Base, engine, init_db

    Base.metadata.drop_all(engine)
    init_db()
    yield


@pytest.fixture()
def db():
    from changemedic.db import SessionLocal

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def offline_collector(monkeypatch):
    """Background investigations must never reach for a real cluster in tests."""
    import changemedic.pipeline as pipeline

    monkeypatch.setattr(
        pipeline,
        "default_collector",
        lambda namespace, service, selector, **_kwargs: pipeline.Snapshot(),
    )


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    from changemedic.main import app

    with TestClient(app) as c:
        yield c
