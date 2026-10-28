"""Regression snapshot: v1.1.0 shipped a 100x fee bug.

Kept as real code (not a runtime flag) so that S5 reproduces a genuine code
regression: the pod is Running and Ready, and only replaying traffic exposes it.

Diff from app/fee.py: FEE_DIVISOR is 100 instead of 10000.
"""

from __future__ import annotations


def compute_total(amount: float, bps: int) -> float:
    return round(amount + (amount * bps / 100), 2)
