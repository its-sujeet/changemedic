"""Loki log lines are scoped to the project and bounded."""

from __future__ import annotations

from changemedic.config import Settings
from changemedic.logs import recent


def test_recent_logs_are_scoped_and_bounded():
    sent = {}

    def fake(path, params):
        sent.update(params)
        return {
            "data": {
                "result": [
                    {
                        "stream": {"pod": "checkout-api-1", "container": "checkout-api"},
                        "values": [
                            ["100", "status=500 charge_rejected"],
                            ["200", "ready"],
                        ],
                    }
                ]
            }
        }

    out = recent("demo", "checkout-api", Settings(loki_url="http://loki.test"), get=fake, limit=1)
    assert out["available"] is True
    assert len(out["lines"]) == 1
    assert out["lines"][0]["line"] == "ready"  # newest Loki sample first
    assert sent["query"] == '{namespace="demo", pod=~"checkout-api-.*"}'


def test_no_loki_reports_unavailable():
    out = recent("demo", "svc", Settings(loki_url=""))
    assert out["available"] is False
    assert "not configured" in out["detail"]
