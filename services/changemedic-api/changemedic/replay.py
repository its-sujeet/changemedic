"""Traffic replay.

The reproduction and verification stages must use the *same* measurement, or
"the fix worked" is not comparable to "the fault was real". ``e2e/replay.py`` is
the operator-facing wrapper; this module is the implementation it and the
service share.

A replay is a summary, never an assertion: callers decide what error rate means
"failing", because the threshold is part of the scenario definition. The shape
of a request (method, path, headers, body, which statuses count as errors) comes
from the project's probe spec, so a service that does not expose
``POST /charge`` is measured on its own contract rather than on the demo's.

``expect_status_below`` is the error boundary: a request is an error when its
status is outside ``2xx`` *or* at or above this value. The default of 300 keeps
the original replay's meaning ("2xx is success"). The probe default of 400
counts a 4xx as an error too — deliberately: a 404 from a probe pointed at the
wrong path is a broken measurement, and a broken measurement must be visible,
not reported as a healthy service.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass
class _Sample:
    status: int
    latency_ms: float
    body: str = ""


@dataclass
class ReplaySummary:
    total: int = 0
    errors: int = 0
    latencies: list[float] = field(default_factory=list)
    status_counts: dict[int, int] = field(default_factory=dict)
    first_error_body: str = ""

    @property
    def error_rate(self) -> float:
        return self.errors / self.total if self.total else 1.0

    @property
    def p95(self) -> float:
        if not self.latencies:
            return 0.0
        ordered = sorted(self.latencies)
        idx = max(0, int(round(0.95 * len(ordered))) - 1)
        return round(ordered[idx], 1)

    def as_dict(
        self, *, max_error_rate: float = 0.2, request: dict[str, Any] | None = None
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "passed": self.error_rate <= max_error_rate,
            "total": self.total,
            "errors": self.errors,
            "error_rate": round(self.error_rate, 4),
            "p95_ms": self.p95,
            "mean_ms": round(statistics.fmean(self.latencies), 1) if self.latencies else 0,
            "status_counts": {str(k): v for k, v in sorted(self.status_counts.items())},
            "first_error_body": self.first_error_body,
        }
        if request is not None:
            payload["request"] = request
        return payload


async def _worker(
    client: httpx.AsyncClient,
    *,
    method: str,
    url: str,
    body: Any,
    headers: dict[str, str] | None,
    expect_status_below: int,
    count: int,
    summary: ReplaySummary,
) -> None:
    for _ in range(count):
        started = time.perf_counter()
        try:
            resp = await client.request(method, url, json=body, headers=headers or None)
            sample = _Sample(resp.status_code, (time.perf_counter() - started) * 1000, resp.text[:300])
        except Exception as exc:  # noqa: BLE001 - transport failures are part of the signal
            sample = _Sample(0, (time.perf_counter() - started) * 1000, repr(exc))

        summary.total += 1
        summary.latencies.append(sample.latency_ms)
        summary.status_counts[sample.status] = summary.status_counts.get(sample.status, 0) + 1
        if sample.status < 200 or sample.status >= expect_status_below:
            summary.errors += 1
            if not summary.first_error_body:
                summary.first_error_body = sample.body


async def _replay(
    base_url: str,
    requests: int,
    concurrency: int,
    *,
    method: str,
    path: str,
    body: Any,
    headers: dict[str, str] | None,
    expect_status_below: int,
    timeout: float,
) -> ReplaySummary:
    url = base_url.rstrip("/") + path
    # Exact request count: a replay that silently sends fewer requests than asked
    # is not a measurement of the fault.
    workers = max(1, min(concurrency, requests))
    per_worker, extra = divmod(requests, workers)
    summary = ReplaySummary()
    async with httpx.AsyncClient(timeout=timeout) as client:
        await asyncio.gather(
            *[
                _worker(
                    client,
                    method=method,
                    url=url,
                    body=body,
                    headers=headers,
                    expect_status_below=expect_status_below,
                    count=per_worker + (1 if i < extra else 0),
                    summary=summary,
                )
                for i in range(workers)
            ]
        )
    return summary


async def replay(
    base_url: str, requests: int, concurrency: int, amount: float, path: str = "/charge"
) -> ReplaySummary:
    """The original demo replay: ``POST /charge`` with an amount."""
    return await _replay(
        base_url,
        requests,
        concurrency,
        method="POST",
        path=path,
        body={"amount": amount, "currency": "USD"},
        headers=None,
        expect_status_below=300,
        timeout=5.0,
    )


def replay_requests(
    base_url: str,
    *,
    requests: int = 20,
    method: str = "GET",
    path: str = "/",
    headers: dict[str, str] | None = None,
    body: Any = None,
    expect_status_below: int = 400,
    concurrency: int = 4,
    max_error_rate: float = 0.2,
    timeout: float = 5.0,
) -> dict[str, object]:
    """Replay whatever the project's probe describes, and summarise it.

    This is the generic form used by stage 2 (probe measurement), stage 6
    (reproduction) and stage 8 (verification), so all three send the same
    request and count the same responses.
    """
    summary = asyncio.run(
        _replay(
            base_url,
            requests,
            concurrency,
            method=method.upper(),
            path=path,
            body=body,
            headers=headers,
            expect_status_below=expect_status_below,
            timeout=timeout,
        )
    )
    payload = summary.as_dict(
        max_error_rate=max_error_rate,
        request={
            "method": method.upper(),
            "path": path,
            "expect_status_below": expect_status_below,
        },
    )
    payload["max_error_rate"] = max_error_rate
    return payload


def replay_charge(
    base_url: str,
    *,
    requests: int = 20,
    amount: float = 5000,
    concurrency: int = 4,
    path: str = "/charge",
    max_error_rate: float = 0.2,
) -> dict[str, object]:
    """The demo workload's replay, kept for ``e2e/replay.py`` and old callers."""
    summary = asyncio.run(replay(base_url, requests, concurrency, amount, path))
    payload = summary.as_dict(max_error_rate=max_error_rate)
    payload["max_error_rate"] = max_error_rate
    return payload
