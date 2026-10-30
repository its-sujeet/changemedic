"""Traffic replay against ``/charge``.

The reproduction and verification stages must use the *same* measurement, or
"the fix worked" is not comparable to "the fault was real". ``e2e/replay.py`` is
the operator-facing wrapper; this module is the implementation it and the
service share.

A replay is a summary, never an assertion: callers decide what error rate means
"failing", because the threshold is part of the scenario definition.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from dataclasses import dataclass, field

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

    def as_dict(self, *, max_error_rate: float = 0.2) -> dict[str, object]:
        return {
            "passed": self.error_rate <= max_error_rate,
            "total": self.total,
            "errors": self.errors,
            "error_rate": round(self.error_rate, 4),
            "p95_ms": self.p95,
            "mean_ms": round(statistics.fmean(self.latencies), 1) if self.latencies else 0,
            "status_counts": {str(k): v for k, v in sorted(self.status_counts.items())},
            "first_error_body": self.first_error_body,
        }


async def _worker(
    client: httpx.AsyncClient, url: str, amount: float, count: int, summary: ReplaySummary
) -> None:
    for _ in range(count):
        started = time.perf_counter()
        try:
            resp = await client.post(url, json={"amount": amount, "currency": "USD"})
            sample = _Sample(resp.status_code, (time.perf_counter() - started) * 1000, resp.text[:300])
        except Exception as exc:  # noqa: BLE001 - transport failures are part of the signal
            sample = _Sample(0, (time.perf_counter() - started) * 1000, repr(exc))

        summary.total += 1
        summary.latencies.append(sample.latency_ms)
        summary.status_counts[sample.status] = summary.status_counts.get(sample.status, 0) + 1
        if sample.status < 200 or sample.status >= 300:
            summary.errors += 1
            if not summary.first_error_body:
                summary.first_error_body = sample.body


async def replay(
    base_url: str, requests: int, concurrency: int, amount: float, path: str = "/charge"
) -> ReplaySummary:
    url = base_url.rstrip("/") + path
    # Exact request count: a replay that silently sends fewer requests than asked
    # is not a measurement of the fault.
    workers = max(1, min(concurrency, requests))
    per_worker, extra = divmod(requests, workers)
    summary = ReplaySummary()
    async with httpx.AsyncClient(timeout=5.0) as client:
        await asyncio.gather(
            *[
                _worker(client, url, amount, per_worker + (1 if i < extra else 0), summary)
                for i in range(workers)
            ]
        )
    return summary


def replay_charge(
    base_url: str,
    *,
    requests: int = 20,
    amount: float = 5000,
    concurrency: int = 4,
    path: str = "/charge",
    max_error_rate: float = 0.2,
) -> dict[str, object]:
    """Synchronous convenience wrapper returning the JSON-ready summary."""
    summary = asyncio.run(replay(base_url, requests, concurrency, amount, path))
    payload = summary.as_dict(max_error_rate=max_error_rate)
    payload["max_error_rate"] = max_error_rate
    return payload
