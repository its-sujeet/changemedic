"""The generic replay: method, path, body and error boundary.

The demo workload has ``POST /charge``, but a project that does not must still
be measurable. These tests run a real (tiny) HTTP server so the request that
leaves the client is the thing under test, not a mock of it.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from changemedic.replay import replay_requests

RECORDS: list[tuple[str, str, dict]] = []


class _Handler(BaseHTTPRequestHandler):
    def _reply(self, status: int, body: bytes = b"") -> None:
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {}
        RECORDS.append((self.command, self.path, payload))
        self.send_response(status)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        if self.path == "/healthz":
            self._reply(200)
        elif self.path == "/missing":
            self._reply(404)
        elif self.path == "/moved":
            self.send_response(302)
            self.send_header("location", "/healthz")
            self.send_header("content-length", "0")
            self.end_headers()
        else:
            self._reply(500, b"broken")

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self._reply(500, b'{"detail":"total exceeds configured limit"}')

    def log_message(self, *args) -> None:  # silence the test output
        pass


@pytest.fixture()
def server():
    RECORDS.clear()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_get_healthz_is_five_requests_and_no_errors(server):
    from changemedic.config import Settings

    result = replay_requests(
        server, requests=5, method="GET", path="/healthz", expect_status_below=400
    )
    assert result["total"] == 5
    assert result["errors"] == 0
    assert result["error_rate"] == 0.0
    assert result["status_counts"] == {"200": 5}
    assert result["request"] == {"method": "GET", "path": "/healthz", "expect_status_below": 400}
    assert len(RECORDS) == 5
    assert all(record[0] == "GET" and record[1] == "/healthz" for record in RECORDS)
    assert isinstance(Settings(), Settings)


def test_five_hundreds_are_errors_and_the_body_is_kept(server):
    result = replay_requests(
        server, requests=3, method="GET", path="/boom", expect_status_below=400
    )
    assert result["errors"] == 3
    assert result["error_rate"] == 1.0
    assert result["first_error_body"] == "broken"


def test_error_boundary_is_set_by_the_probe(server):
    tolerant = replay_requests(
        server, requests=2, method="GET", path="/moved", expect_status_below=400
    )
    assert tolerant["errors"] == 0, "a redirect is below the probe's error boundary"

    strict = replay_requests(
        server, requests=2, method="GET", path="/moved", expect_status_below=300
    )
    assert strict["errors"] == 2


def test_a_4xx_from_a_misconfigured_probe_is_visible(server):
    """404 means the probe points at nothing: a broken measurement, not health."""
    result = replay_requests(
        server, requests=2, method="GET", path="/missing", expect_status_below=400
    )
    assert result["errors"] == 2
    assert result["error_rate"] == 1.0


def test_post_body_is_sent_as_json(server):
    replay_requests(
        server,
        requests=1,
        method="POST",
        path="/charge",
        body={"amount": 42},
        expect_status_below=400,
    )
    method, path, payload = RECORDS[0]
    assert (method, path) == ("POST", "/charge")
    assert payload == {"amount": 42}
