"""Read-only protection posture: signed upatch state + unsigned-load attempts.

ChangeMedic never loads, signs or builds a Shirudo upatch. It only displays the
operator's attested state file and counts unsigned-loader attempts in Loki.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from .config import Settings


def _http_get(url: str, timeout: float):
    def get(path: str, params: dict[str, str]) -> dict[str, Any]:
        r = httpx.get(url.rstrip("/") + path, params=params, timeout=timeout)
        r.raise_for_status()
        return r.json()

    return get


def _age(iso: str) -> int | None:
    try:
        stamp = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        return int((datetime.now(UTC) - stamp).total_seconds() // 60)
    except (TypeError, ValueError):
        return None


def posture(settings: Settings, *, get: Any = None) -> dict[str, Any]:
    state: dict[str, Any] = {}
    path = settings.shirudo_state_path.strip()
    if path and Path(path).exists():
        try:
            state = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            state = {"error": "state file is not valid JSON"}
    installed = bool(state.get("upatches"))
    attested = bool(state.get("attestation_verified"))
    age = _age(str(state.get("measured_at") or "")) if installed else None

    attempts = 0
    query = 'sum(count_over_time({namespace="kube-system"} |= "unsigned loader" [24h]))'
    if settings.loki_url:
        try:
            payload = (get or _http_get(settings.loki_url, 4.0))(
                "/loki/api/v1/query", {"query": query}
            )
            results = (payload.get("data") or {}).get("result") or []
            attempts = sum(int(float(x.get("value", [0, 0])[1])) for x in results)
        except Exception:  # noqa: BLE001 - no Loki means no claim
            attempts = -1
    return {
        "source": "operator-supplied attestation + loki",
        "shirudo_installed": installed,
        "upatches": state.get("upatches") or [],
        "attestation_verified": attested,
        "attestation_age_minutes": age,
        "unsigned_loader_attempts_24h": attempts,
        "detail": state.get("error") or (
            "no Shirudo state file configured" if not path else ""
        ),
    }
