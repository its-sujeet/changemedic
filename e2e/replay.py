#!/usr/bin/env python3
"""Replay /charge traffic and summarise the outcome.

The reproduction and verification stages use the *same* invocation: it must
produce failures on the faulty revision and no failures on the fixed one.
A fix is only "verified" when this script flips from failing to passing.

    python e2e/replay.py --base-url http://localhost:8001 --requests 40 \
        --amount 5000 --max-error-rate 0.2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from dataclasses import dataclass, field

import httpx


@dataclass
class Sample:
    status: int
    latency_ms: float
    body: str = ""


@dataclass
class Summary:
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


async def _worker(
    client: httpx.AsyncClient, url: str, amount: float, count: int, summary: Summary
) -> None:
    for _ in range(count):
        t0 = time.perf_counter()
        try:
            resp = await client.post(url, json={"amount": amount, "currency": "USD"})
            sample = Sample(resp.status_code, (time.perf_counter() - t0) * 1000, resp.text[:300])
        except Exception as exc:  # noqa: BLE001 - transport failures are part of the signal
            sample = Sample(0, (time.perf_counter() - t0) * 1000, repr(exc))

        summary.total += 1
        summary.latencies.append(sample.latency_ms)
        summary.status_counts[sample.status] = summary.status_counts.get(sample.status, 0) + 1
        if sample.status < 200 or sample.status >= 300:
            summary.errors += 1
            if not summary.first_error_body:
                summary.first_error_body = sample.body


async def replay(base_url: str, requests: int, concurrency: int, amount: float) -> Summary:
    url = base_url.rstrip("/") + "/charge"
    per_worker = max(1, requests // concurrency)
    summary = Summary()
    async with httpx.AsyncClient(timeout=5.0) as client:
        await asyncio.gather(
            *[_worker(client, url, amount, per_worker, summary) for _ in range(concurrency)]
        )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8001")
    parser.add_argument("--requests", type=int, default=40)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--amount", type=float, default=5000)
    parser.add_argument(
        "--max-error-rate",
        type=float,
        default=0.2,
        help="fail the run above this error rate (default 0.2 = 20%%)",
    )
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()

    summary = asyncio.run(
        replay(args.base_url, args.requests, args.concurrency, args.amount)
    )
    result = {
        "passed": summary.error_rate <= args.max_error_rate,
        "total": summary.total,
        "errors": summary.errors,
        "error_rate": round(summary.error_rate, 4),
        "p95_ms": summary.p95,
        "mean_ms": round(statistics.fmean(summary.latencies), 1) if summary.latencies else 0,
        "status_counts": {str(k): v for k, v in sorted(summary.status_counts.items())},
        "first_error_body": summary.first_error_body,
    }
    print(json.dumps(result, indent=2))
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
