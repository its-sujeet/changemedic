"""GitHub as the developer's side of onboarding.

A project can be attached by hand (`POST /projects`) or by the first deploy that
mentions it. Neither tells ChangeMedic *who* changed the code, and neither can
start a deploy. This module adds the two things a developer expects from a
monitoring tool they connect once:

  * a repository connection — `owner/name`, branch, and (optionally) a token
    that may dispatch the deploy workflow;
  * a push receiver — `POST /webhooks/github`, HMAC-verified, which records the
    commit against the project and, when a workflow is configured, starts it.

The commit is evidence, not a deploy: it never marks a revision healthy. The
ledger still learns about releases from `POST /webhooks/deploy`, because only CI
knows the Helm revision that actually reached the cluster.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import crypto
from .config import get_settings
from .models import Commit, GitHubConnection

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_WORKFLOW_RE = re.compile(r"^[A-Za-z0-9_.-]+\.ya?ml$")


class GitHubError(ValueError):
    """A connection field the API should reject with 422."""


def normalise_repo(value: str) -> str:
    """`owner/name` from whatever the developer pasted.

    Accepts a clone URL, a browser URL, an SSH remote or the bare slug: people
    connect a repo by copying whichever one is on screen.
    """
    text = (value or "").strip()
    if not text:
        raise GitHubError("repo is required (owner/name)")
    if text.startswith("git@"):
        _, _, path = text.partition(":")
        text = path
    elif "://" in text:
        path = urlsplit(text).path
        text = path.lstrip("/")
    text = text.removesuffix(".git").strip("/")
    if text.count("/") > 1:
        # https://github.com/owner/name/tree/main/... — keep the first two parts.
        owner, name, *_ = text.split("/")
        text = f"{owner}/{name}"
    if not _REPO_RE.match(text):
        raise GitHubError(f"not a repository: {value!r} (expected owner/name)")
    return text


def normalise_branch(value: str) -> str:
    text = (value or "").strip() or "main"
    if "/" in text and text.startswith("refs/heads/"):
        text = text[len("refs/heads/") :]
    return text


def normalise_workflow(value: str) -> str:
    """A workflow file name, `.github/workflows/` stripped.

    GitHub's dispatch endpoint takes the file name (or its numeric id), never a
    path — workflows live at the root of `.github/workflows/`. Whatever directory
    a developer pastes along with it is dropped here, once, with the rest.
    """
    text = (value or "").strip()
    while text.startswith("./"):
        text = text[2:]
    text = text.removeprefix(".github/workflows/").lstrip("/")
    text = text.rsplit("/", 1)[-1]
    if not text:
        return ""
    if not _WORKFLOW_RE.match(text):
        raise GitHubError(
            f"not a workflow file: {value!r} (expected deploy.yml or .github/workflows/deploy.yml)"
        )
    return text


def signature(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """Constant-time check of `X-Hub-Signature-256`.

    A connection without a secret is accepted when the install has no default
    secret either — that is a deliberate, documented mode for a lab, not an
    accident, and it is reported by `GET /projects/{slug}/github`.
    """
    if not secret:
        return True
    if not header:
        return False
    return hmac.compare_digest(signature(secret, body), header.strip())


def connection(db: Session, project_id: str) -> GitHubConnection | None:
    return db.get(GitHubConnection, project_id)


def connections_for_repo(db: Session, repo: str) -> list[GitHubConnection]:
    stmt = select(GitHubConnection).where(GitHubConnection.repo == repo)
    return list(db.scalars(stmt))


def secret_for(conn: GitHubConnection) -> str:
    return crypto.decrypt(conn.secret) or get_settings().github_secret


def out(conn: GitHubConnection) -> dict[str, Any]:
    """The connection as the console sees it: never the token, never the secret."""
    settings = get_settings()
    return {
        "project_id": conn.project_id,
        "repo": conn.repo,
        "branch": conn.branch,
        "workflow": conn.workflow,
        "dispatch": conn.dispatch,
        "has_token": bool(conn.token),
        "verified": bool(secret_for(conn)) or None,
        "checked_at": conn.checked_at.isoformat(timespec="seconds") if conn.checked_at else None,
        "check_detail": conn.check_detail,
        "webhook_url": settings.external_url.rstrip("/") + "/webhooks/github",
        "webhook_events": ["push"],
        "content_type": "application/json",
    }


def commits(db: Session, project_id: str, limit: int = 20) -> list[Commit]:
    stmt = (
        select(Commit)
        .where(Commit.project_id == project_id)
        .order_by(Commit.received_at.desc(), Commit.id.desc())
        .limit(limit)
    )
    return list(db.scalars(stmt))


def record_push(db: Session, project_id: str, payload: dict[str, Any]) -> Commit | None:
    """Store the head commit of a push. Idempotent on (project, sha)."""
    repo = (payload.get("repository") or {}).get("full_name") or ""
    head = payload.get("head_commit") or {}
    sha = (head.get("id") or "")[:64]
    if not sha:
        return None
    existing = db.scalars(
        select(Commit).where(Commit.project_id == project_id, Commit.sha == sha)
    ).first()
    if existing is not None:
        return existing
    commit = Commit(
        project_id=project_id,
        repo=repo,
        sha=sha,
        ref=(payload.get("ref") or "")[:256],
        message=(head.get("message") or "").splitlines()[0][:1000],
        author=((head.get("author") or {}).get("name") or "")[:200],
        url=head.get("url") or "",
    )
    db.add(commit)
    db.commit()
    return commit


def commit_out(commit: Commit) -> dict[str, Any]:
    return {
        "sha": commit.sha,
        "short": commit.sha[:7],
        "repo": commit.repo,
        "ref": commit.ref,
        "message": commit.message,
        "author": commit.author,
        "url": commit.url,
        "received_at": commit.received_at.isoformat(timespec="seconds"),
    }


# -- GitHub API ---------------------------------------------------------------


def _request(method: str, path: str, token: str, payload: dict[str, Any] | None = None):
    settings = get_settings()
    headers = {
        "accept": "application/vnd.github+json",
        "x-github-api-version": "2022-11-28",
        "user-agent": "changemedic",
    }
    if token:
        headers["authorization"] = f"Bearer {token}"
    url = settings.github_api_url.rstrip("/") + path
    return httpx.request(
        method,
        url,
        headers=headers,
        json=payload,
        timeout=settings.github_timeout,
    )


def check(conn: GitHubConnection) -> tuple[bool, str]:
    """Read the repository with the stored token: the connection's smoke test.

    A public repository answers without a token, so "connected" does not imply
    "can dispatch" — the message says which of the two it proved.
    """
    try:
        response = _request("GET", f"/repos/{conn.repo}", crypto.decrypt(conn.token))
    except Exception as exc:  # noqa: BLE001 - a network error is a result
        return False, f"{type(exc).__name__}: {exc}"
    if response.status_code == 401:
        return False, "token rejected (401): check that it is valid and not expired"
    if response.status_code == 404:
        return False, (
            "repository not found (404): the token cannot see it — it needs "
            "'repo' scope, or the repository is private"
        )
    if response.status_code >= 400:
        return False, f"GitHub answered {response.status_code}: {response.text[:200]}"
    try:
        body = response.json()
    except json.JSONDecodeError:
        return False, "GitHub answered with something that is not JSON"
    default_branch = body.get("default_branch") or ""
    detail = f"ok: {body.get('full_name') or conn.repo}"
    if body.get("private"):
        detail += " (private)"
    if default_branch:
        detail += f", default branch {default_branch}"
    if conn.workflow:
        detail += f", dispatch {conn.workflow}"
    return True, detail


def dispatch(conn: GitHubConnection, ref: str) -> tuple[bool, str]:
    """Start the deploy workflow for this push. 204 is success for this call."""
    token = crypto.decrypt(conn.token)
    if not token:
        return False, "no token stored: GitHub cannot be asked to start a workflow"
    if not conn.workflow:
        return False, "no workflow configured"
    try:
        response = _request(
            "POST",
            f"/repos/{conn.repo}/actions/workflows/{conn.workflow}/dispatches",
            token,
            {"ref": ref},
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    if response.status_code == 204:
        return True, f"workflow {conn.workflow} dispatched on {ref}"
    if response.status_code == 404:
        return False, (
            f"workflow {conn.workflow} not found (404): it must exist on {ref} "
            "and the token needs the 'workflow' scope"
        )
    if response.status_code == 422:
        return False, f"GitHub refused the dispatch (422): {response.text[:200]}"
    return False, f"GitHub answered {response.status_code}: {response.text[:200]}"
