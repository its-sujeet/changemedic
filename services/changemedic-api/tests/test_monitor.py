"""The built-in watcher: a pure threshold decision and its status endpoint."""

from __future__ import annotations

from changemedic.config import get_settings
from changemedic.monitor import failing


def test_failing_requires_enough_requests_and_a_high_error_rate():
    settings = get_settings()
    settings.monitor_min_requests = 10
    settings.monitor_error_rate = 0.2

    assert failing({"source": "probe", "requests": 20, "errors": 5}, settings)
    assert not failing({"source": "probe", "requests": 20, "errors": 3}, settings)
    assert not failing({"source": "probe", "requests": 5, "errors": 5}, settings)
    assert not failing({"source": "prometheus", "requests": 20, "errors": 20}, settings)
    assert not failing(None, settings)


def test_monitor_status_endpoint(client):
    body = client.get("/monitor").json()
    assert body["enabled"] is False  # conftest disables the timer for tests
    assert body["interval_seconds"] > 0
    assert 0 < body["error_rate_threshold"] <= 1
