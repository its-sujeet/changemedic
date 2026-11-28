"""Stage 8's regression suite.

Stage 8 has two jobs, and they are not the same:

  * prove the *observed* fault is gone (pods Ready, or the probe's error rate
    back under threshold). That is what ``remediation.verify`` does.
  * prove the *fix* did not break the rest of the service. That is what a
    regression suite is for, and it is what this module runs.

A project can therefore register a list of HTTP checks — the same shape a CI
smoke test uses — and ChangeMedic replays them after every remediation:

    [{"name": "health",  "path": "/healthz", "expect_status": 200},
     {"name": "charge",  "method": "POST", "path": "/charge",
      "body": "{\\"amount\\": 1}", "expect_status": 200,
      "body_contains": "charged"}]

No check configured means no regression claim: the stage reports
"no regression checks configured" instead of pretending the suite passed. A
check is a contract, and an empty contract is not evidence.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, field
from typing import Any

import httpx

DEFAULT_TIMEOUT = 5.0


class CheckError(ValueError):
    """The check document cannot be turned into a request."""


@dataclass(frozen=True)
class Check:
    name: str
    method: str = "GET"
    path: str = "/healthz"
    expect_status: int = 200
    body_contains: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    # A dict/list is sent as JSON; a string is sent verbatim. A JSON-looking
    # string is coerced to the object it describes, so a check written with
    # `--data '{"amount":1}'` replays the way its author meant.
    body: Any = None
    timeout: float = DEFAULT_TIMEOUT
    # A log check asserts that a signature is absent in a recent Loki window.
    # It needs no service URL and is useful when a rollback removes 5xx but
    # leaves the same exception in the logs.
    log_absent: str = ""

    def as_dict(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "name": self.name,
            "method": self.method,
            "path": self.path,
            "expect_status": self.expect_status,
        }
        if self.body_contains:
            document["body_contains"] = self.body_contains
        if self.headers:
            document["headers"] = self.headers
        if self.body is not None:
            document["body"] = self.body
        if self.log_absent:
            document["log_absent"] = self.log_absent
        return document

    def describe(self) -> str:
        if self.log_absent:
            return f'logs do not contain "{self.log_absent}" in the last 5m'
        return f"{self.method} {self.path} -> {self.expect_status}"


def _coerce(entry: Any, index: int) -> Check:
    if not isinstance(entry, dict):
        raise CheckError(f"check {index} is not an object")
    name = str(entry.get("name") or f"check-{index + 1}").strip()
    path = str(entry.get("path") or "/").strip()
    log_absent = str(entry.get("log_absent") or "").strip()
    if not log_absent and not path.startswith("/"):
        raise CheckError(f"check '{name}': path must start with '/'")
    try:
        status = int(entry.get("expect_status", 200))
    except (TypeError, ValueError) as exc:
        raise CheckError(f"check '{name}': expect_status is not a number") from exc
    headers = entry.get("headers") or {}
    if not isinstance(headers, dict):
        raise CheckError(f"check '{name}': headers must be an object")
    body = entry.get("body")
    if isinstance(body, str):
        with contextlib.suppress(json.JSONDecodeError):
            body = json.loads(body)
    return Check(
        name=name,
        method=str(entry.get("method") or "GET").upper(),
        path=path,
        expect_status=status,
        body_contains=str(entry.get("body_contains") or ""),
        headers={str(k): str(v) for k, v in headers.items()},
        body=body,
        timeout=float(entry.get("timeout") or DEFAULT_TIMEOUT),
        log_absent=log_absent,
    )


def parse_checks(document: Any) -> list[Check]:
    """Accept a bare list or ``{"checks": [...]}`` and validate every entry."""
    if document is None or document == "" or document == []:
        return []
    if isinstance(document, str):
        try:
            document = json.loads(document)
        except json.JSONDecodeError as exc:
            raise CheckError(f"regression checks are not valid JSON: {exc}") from exc
    if isinstance(document, dict):
        document = document.get("checks", [])
    if not isinstance(document, list):
        raise CheckError("regression checks must be a list of check objects")
    checks = [_coerce(entry, index) for index, entry in enumerate(document)]
    names = [check.name for check in checks]
    if len(set(names)) != len(names):
        raise CheckError("regression check names must be unique")
    return checks


def parse_checks_text(text: str) -> list[Check]:
    if not text.strip():
        return []
    return parse_checks(text)


def run_checks(
    checks: list[Check],
    base_url: str,
    *,
    client: httpx.Client | None = None,
    loki_get: Any | None = None,
    namespace: str = "demo",
) -> list[dict[str, Any]]:
    """Execute every check once. One failing check never hides the others."""
    results: list[dict[str, Any]] = []
    owns_client = client is None
    client = client or httpx.Client(timeout=DEFAULT_TIMEOUT)
    root = base_url.rstrip("/")
    try:
        for check in checks:
            entry: dict[str, Any] = {
                "name": check.name,
                "request": check.describe(),
                "ok": False,
            }
            if check.log_absent:
                try:
                    if loki_get is None:
                        # The caller may not thread a getter through the plan;
                        # fall back to the same environment the log watcher uses.
                        import os

                        import httpx

                        url = os.environ.get("CM_LOKI_URL", "")
                        if not url:
                            raise RuntimeError("Loki is not configured for a log check")

                        def loki_get(path: str, params: dict[str, str]):
                            response = httpx.get(
                                url.rstrip("/") + path, params=params, timeout=4.0
                            )
                            response.raise_for_status()
                            return response.json()

                    expr = (
                        f'sum(count_over_time({{namespace="{namespace}"}} '
                        f'|= "{check.log_absent}" [30s]))'
                    )
                    payload = loki_get("/loki/api/v1/query", {"query": expr})
                    hits = sum(
                        float(x.get("value", [0, 0])[1])
                        for x in (payload.get("data") or {}).get("result") or []
                    )
                    entry["hits"] = int(hits)
                    entry["detail"] = "ok" if hits == 0 else f"{int(hits)} log line(s) still match"
                    entry["ok"] = hits == 0
                except Exception as exc:  # noqa: BLE001 - a broken log check fails
                    entry["detail"] = f"{type(exc).__name__}: {exc}"
                results.append(entry)
                continue
            try:
                payload: dict[str, Any] = {}
                body = check.body
                if isinstance(body, str):
                    with contextlib.suppress(json.JSONDecodeError):
                        body = json.loads(body)
                if body is not None:
                    payload = (
                        {"json": body}
                        if isinstance(body, (dict, list))
                        else {"content": str(body)}
                    )
                response = client.request(
                    check.method,
                    root + check.path,
                    headers=check.headers or None,
                    timeout=check.timeout,
                    **payload,
                )
                entry["status"] = response.status_code
                detail = ""
                if response.status_code != check.expect_status:
                    detail = f"expected {check.expect_status}, got {response.status_code}"
                elif check.body_contains and check.body_contains not in response.text:
                    detail = f"body does not contain {check.body_contains!r}"
                entry["ok"] = not detail
                entry["detail"] = detail or "ok"
                if detail:
                    entry["body"] = response.text[:300]
            except Exception as exc:  # noqa: BLE001 - a broken check is a failed check
                entry["detail"] = f"{type(exc).__name__}: {exc}"
            results.append(entry)
    finally:
        if owns_client:
            client.close()
    return results


def verdict(results: list[dict[str, Any]], configured: int | None = None) -> tuple[bool, str]:
    """Pure roll-up, so the wording of "checks passed" is tested, not trusted."""
    if configured == 0 or not results:
        return (False, "no regression checks configured")
    passed = sum(1 for item in results if item.get("ok"))
    total = len(results)
    if passed == total:
        return (True, f"{passed}/{total} regression checks passed")
    failed = [item for item in results if not item.get("ok")]
    names = ", ".join(str(item.get("name")) for item in failed[:4])
    return (False, f"{passed}/{total} regression checks passed; failed: {names}")
