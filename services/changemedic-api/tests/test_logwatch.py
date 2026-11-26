"""Log-signal detection: scoped queries, thresholds, dedupe and outages."""

from __future__ import annotations

import pytest

from changemedic.config import Settings


@pytest.fixture()
def settings(monkeypatch):
    monkeypatch.setenv("CM_AUTH_ENABLED", "false")
    from changemedic.config import get_settings

    get_settings.cache_clear()
    yield Settings(
        loki_url="http://loki.test:3100",
        logwatch_min_events=5,
        logwatch_window="2m",
        logwatch_dedupe_minutes=15,
    )
    get_settings.cache_clear()


def fake_loki(hits: float = 7):
    queries: list[str] = []

    def get(path: str, params: dict[str, str]):
        assert path == "/loki/api/v1/query"
        queries.append(params["query"])
        return {"data": {"result": [{"value": [1700000000, str(hits)]}]}}

    return get, queries


@pytest.fixture()
def project():
    from changemedic.db import SessionLocal
    from changemedic.projects import ensure_default_project

    with SessionLocal() as session:
        return ensure_default_project(session).id


def test_logwatch_opens_an_incident_from_the_project_namespace(project, db, settings):
    from changemedic.logwatch import check_project

    get, queries = fake_loki()
    found = check_project("payments-api-demo", settings, get=get, now=1700000000)
    assert found["pattern"] in {name for name, _, _ in __import__("changemedic.logwatch", fromlist=["PATTERNS"]).PATTERNS}
    assert found["hits"] == 7
    # The selector comes from the project row; no caller-supplied namespace.
    assert all('namespace="demo"' in q for q in queries)
    assert any('|= "panic"' in q for q in queries)
    assert any("[2m]" in q for q in queries)

    incidents = db.execute(__import__("sqlalchemy").text("select * from incidents")).fetchall()
    # All three patterns crossed the threshold; each has its own fingerprint.
    assert len(incidents) == 3


def test_logwatch_dedupes_the_same_fingerprint(project, db, settings):
    from changemedic.logwatch import check_project

    get, _ = fake_loki()
    first = check_project("payments-api-demo", settings, get=get, now=1700000000)
    second = check_project("payments-api-demo", settings, get=get, now=1700000060)
    assert first["id"]
    assert second == {}


def test_below_threshold_is_silent(project, db, settings):
    from changemedic.logwatch import check_project

    get, _ = fake_loki(hits=4)
    assert check_project("payments-api-demo", settings, get=get) == {}


def test_a_loki_outage_is_a_warning_not_an_incident(project, db, settings):
    from changemedic.logwatch import check_project

    def boom(path: str, params: dict[str, str]):
        raise ConnectionError("loki down")

    assert check_project("payments-api-demo", settings, get=boom) == {}


def test_an_unsafe_stored_namespace_is_refused(project, db, settings):
    from changemedic.db import SessionLocal
    from changemedic.logwatch import check_project
    from changemedic.models import Project

    with SessionLocal() as session:
        session.add(
            Project(id="bad-ns", service="api", namespace='demo"} |= ".*', environment="demo")
        )
        session.commit()
    get, queries = fake_loki()
    assert check_project("bad-ns", settings, get=get) == {}
    assert queries == []
