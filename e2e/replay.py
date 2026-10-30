#!/usr/bin/env python3
"""Replay /charge traffic and summarise the outcome.

Thin CLI over ``changemedic.replay`` — the same code stage 6 (reproduction) and
stage 8 (verification) run inside the service, so "failing" means the same thing
everywhere.

    python e2e/replay.py --base-url http://localhost:8001 --requests 40 \
        --amount 5000 --max-error-rate 0.2
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "services" / "changemedic-api"))

from changemedic.replay import replay_charge  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8001")
    parser.add_argument("--requests", type=int, default=40)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--amount", type=float, default=5000)
    parser.add_argument("--path", default="/charge")
    parser.add_argument(
        "--max-error-rate",
        type=float,
        default=0.2,
        help="fail the run above this error rate (default 0.2 = 20%%)",
    )
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()

    result = replay_charge(
        args.base_url,
        requests=args.requests,
        amount=args.amount,
        concurrency=args.concurrency,
        path=args.path,
        max_error_rate=args.max_error_rate,
    )
    print(json.dumps(result, indent=2))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
