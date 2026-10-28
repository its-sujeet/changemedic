import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_TMP = Path(tempfile.mkdtemp(prefix="cm-test-"))
os.environ["CM_DATA_DIR"] = str(_TMP)
os.environ["CM_DATABASE_URL"] = f"sqlite:///{_TMP / 'test.db'}"
os.environ["CM_MODE"] = "assist"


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


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    from changemedic.main import app

    with TestClient(app) as c:
        yield c
