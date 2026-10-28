"""Fee arithmetic for payments-api.

This is the file that regresses in scenario S5: v1.1.0 ships
``FEE_DIVISOR = 100`` instead of ``10000``, so fees are inflated 100x and
``/charge`` starts failing its total cap check. The buggy snapshot lives in
``variants/v1.1.0/fee.py`` and is selected at image build time.
"""

from __future__ import annotations


def compute_total(amount: float, bps: int) -> float:
    """Return amount + fee, where ``bps`` is basis points of the amount."""
    return round(amount + (amount * bps / 10000), 2)
