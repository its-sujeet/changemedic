"""Developer onboarding: the repository connection, the push receiver, the agent.

These tests never touch the network: `github._request` is the seam for the GitHub
API and `github.dispatch` for the workflow call, so what is asserted is the
decision — which project a push belongs to, whether it is trusted, and whether a
deploy was started — not GitHub's behaviour.
"""

from __future__ import annotations

import json

import pytest

from changemedic import github


def connect(client, slug, **fields):
    payload = {"repo": "acme/orders-api", "branch": "main", "workflow": "deploy.yml"}
    payload.update(fields)
    return client.put(f"/projects/{slug}/github", json=payload)


def push_body(sha: str = "a" * 40, ref: str = "refs/heads/main", repo: str = "acme/orders-api"):
    return {
        "ref": ref,
        "repository": {"full_name": repo},
        "head_commit": {
            "id": sha,
            "message": "fee: multiply by 100\n\nand some body",
            "author": {"name": "dev"},
            "url": f"https://github.com/{repo}/commit/{sha}",
        },
    }


def post_push(client, payload, secret: str = ""):
    body = json.dumps(payload).encode()
    headers = {"x-github-event": "push", "content-type": "application/json"}
    if secret:
        headers["x-hub-signature-256"] = github.signature(secret, body)
    return client.post("/webhooks/github", content=body, headers=headers)


# -- repository names ---------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "acme/orders-api",
        "https://github.com/acme/orders-api",
        "https://github.com/acme/orders-api.git",
        "https://github.com/acme/orders-api/tree/main/deploy",
        "git@github.com:acme/orders-api.git",
        "  acme/orders-api/  ",
    ],
)
def test_the_same_repo_can_be_pasted_six_ways(raw):
    assert github.normalise_repo(raw) == "acme/orders-api"


@pytest.mark.parametrize("raw", ["", "orders-api", "https://github.com/", "acme/orders api"])
def test_a_repo_that_is_not_owner_name_is_refused(raw):
    with pytest.raises(github.GitHubError):
        github.normalise_repo(raw)


def test_the_workflow_accepts_a_path_or_a_file_name():
    assert github.normalise_workflow(".github/workflows/deploy.yml") == "deploy.yml"
    # GitHub dispatches by file name, never by path; a pasted directory is
    # dropped rather than sent and refused later.
    assert github.normalise_workflow("ci/deploy.yaml") == "deploy.yaml"
    assert github.normalise_workflow("./deploy.yml") == "deploy.yml"
    assert github.normalise_workflow("") == ""
    with pytest.raises(github.GitHubError):
        github.normalise_workflow("deploy")


# -- connection ---------------------------------------------------------------


def test_connecting_a_repo_stores_the_token_and_never_returns_it(client):
    r = connect(client, "payments-api-demo", token="ghp_secret_value")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["connected"] is True
    assert body["repo"] == "acme/orders-api"
    assert body["has_token"] is True
    assert body["webhook_url"].endswith("/webhooks/github")
    assert "ghp_secret_value" not in r.text

    again = client.get("/projects/payments-api-demo/github").json()
    assert again["has_token"] is True
    assert "ghp_secret_value" not in json.dumps(again)


def test_omitting_the_token_keeps_it_and_an_empty_one_clears_it(client):
    connect(client, "payments-api-demo", token="ghp_keep")
    assert client.get("/projects/payments-api-demo/github").json()["has_token"] is True

    # The console cannot send back what it never received, so an absent field
    # must mean "unchanged" — otherwise every save would delete the credential.
    assert connect(client, "payments-api-demo").json()["has_token"] is True
    assert connect(client, "payments-api-demo", token="").json()["has_token"] is False


def test_connecting_a_repo_that_is_not_owner_name_is_a_422(client):
    r = connect(client, "payments-api-demo", repo="https://github.com/")
    assert r.status_code == 422
    assert "not a repository" in r.json()["detail"]


def test_connecting_an_unknown_project_is_a_404(client):
    assert connect(client, "nope").status_code == 404


def test_the_connection_test_reads_the_repo_with_the_token(client, monkeypatch):
    connect(client, "payments-api-demo", token="ghp_ok")

    class Response:
        status_code = 200

        def json(self):
            return {"full_name": "acme/orders-api", "private": True, "default_branch": "main"}

    seen = {}

    def fake_request(method, path, token, payload=None):
        seen.update(method=method, path=path, token=token)
        return Response()

    monkeypatch.setattr(github, "_request", fake_request)
    body = client.post("/projects/payments-api-demo/github/test").json()

    assert body["ok"] is True
    assert "acme/orders-api" in body["detail"]
    assert "private" in body["detail"]
    assert seen["token"] == "ghp_ok"
    assert client.get("/projects/payments-api-demo/github").json()["checked_at"] is not None


def test_the_connection_test_explains_a_rejected_token(client, monkeypatch):
    connect(client, "payments-api-demo", token="ghp_bad")

    class Response:
        status_code = 401
        text = "Bad credentials"

        def json(self):
            return {}

    monkeypatch.setattr(github, "_request", lambda *a, **k: Response())
    body = client.post("/projects/payments-api-demo/github/test").json()
    assert body["ok"] is False
    assert "token rejected" in body["detail"]


# -- push receiver ------------------------------------------------------------


def test_a_push_records_the_commit_and_starts_the_workflow(client, monkeypatch):
    connect(client, "payments-api-demo", token="ghp_ok", secret="s3cret")
    calls = []
    monkeypatch.setattr(
        github,
        "dispatch",
        lambda conn, ref: (calls.append((conn.project_id, ref)) or (True, "dispatched")),
    )

    r = post_push(client, push_body(), secret="s3cret")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["received"] == ["payments-api-demo"]
    assert body["dispatched"] == ["payments-api-demo: dispatched"]
    assert calls == [("payments-api-demo", "main")]

    commits = client.get("/projects/payments-api-demo/commits").json()
    assert len(commits) == 1
    assert commits[0]["short"] == "aaaaaaa"
    # The subject line, not the body: this is a list, not a mail client.
    assert commits[0]["message"] == "fee: multiply by 100"

    # A redelivery of the same push must not duplicate the row.
    post_push(client, push_body(), secret="s3cret")
    assert len(client.get("/projects/payments-api-demo/commits").json()) == 1


def test_a_push_with_the_wrong_signature_is_rejected_before_anything_is_stored(
    client, monkeypatch
):
    connect(client, "payments-api-demo", token="ghp_ok", secret="s3cret")
    monkeypatch.setattr(github, "dispatch", lambda conn, ref: (True, "dispatched"))

    body = json.dumps(push_body()).encode()
    r = client.post(
        "/webhooks/github",
        content=body,
        headers={"x-github-event": "push", "x-hub-signature-256": "sha256=deadbeef"},
    )
    assert r.status_code == 401
    assert client.get("/projects/payments-api-demo/commits").json() == []


def test_a_repo_nobody_connected_is_ignored_not_rejected(client):
    r = post_push(client, push_body(repo="someone/else"))
    assert r.status_code == 200
    assert "ignored" in r.json()


def test_a_push_to_another_branch_is_skipped(client, monkeypatch):
    connect(client, "payments-api-demo", token="ghp_ok")
    monkeypatch.setattr(github, "dispatch", lambda conn, ref: (True, "dispatched"))

    body = post_push(client, push_body(ref="refs/heads/feature/fees")).json()
    assert body["received"] == []
    assert "feature/fees" in body["skipped"][0]
    assert client.get("/projects/payments-api-demo/commits").json() == []


def test_a_push_without_a_token_records_the_commit_but_starts_nothing(client, monkeypatch):
    connect(client, "payments-api-demo")
    body = post_push(client, push_body()).json()
    assert body["received"] == ["payments-api-demo"]
    assert body["dispatched"] == []
    assert body["errors"] == []


def test_a_ping_answers_without_recording_a_commit(client):
    connect(client, "payments-api-demo", secret="s3cret")
    body = json.dumps({"repository": {"full_name": "acme/orders-api"}}).encode()
    r = client.post(
        "/webhooks/github",
        content=body,
        headers={
            "x-github-event": "ping",
            "x-hub-signature-256": github.signature("s3cret", body),
        },
    )
    assert r.status_code == 200
    assert r.json()["pong"] is True


# -- agent --------------------------------------------------------------------


def test_the_agent_manifest_is_scoped_to_one_service(client):
    body = client.get("/projects/payments-api-demo/agent").json()
    text = body["manifest"]

    assert "kind: PrometheusRule" in text
    assert "kind: ConfigMap" in text
    assert "namespace: demo" in text
    # Alert labels are what make an alert routable to this project.
    assert "service: payments-api" in text
    # Pod-state rules join on the same label the collector uses.
    assert 'label_app_kubernetes_io_name="payments-api"' in text
    # The probe travels with the file, and it is the project's own probe.
    assert '"path": "/charge"' in text
    assert "PaymentsApiHighErrorRate" in body["alerts"]
    assert body["filename"].endswith(".yaml")


def test_the_agent_manifest_says_when_there_is_no_probe(client):
    client.patch("/projects/payments-api-demo", json={"probe": None})
    body = client.get("/projects/payments-api-demo/agent").json()
    assert body["probe"] is None
    assert any("No probe is configured" in note for note in body["notes"])
    assert "kubectl apply" in body["manifest"]


def test_pulse_without_a_probe_measures_nothing_and_says_so(client):
    client.patch("/projects/payments-api-demo", json={"probe": None})
    body = client.get("/projects/payments-api-demo/pulse").json()
    assert body["available"] is False
    assert "no probe configured" in body["detail"]
    assert body["reading"] is None


def test_a_body_with_no_repository_is_a_400_not_a_crash(client):
    # GitHub's own ping includes the repository; a body without one means the
    # webhook is subscribed to something else, and the delivery log should say
    # so rather than showing a 500.
    r = client.post(
        "/webhooks/github",
        content=json.dumps({"zen": "Keep it logically awesome."}).encode(),
        headers={"x-github-event": "push"},
    )
    assert r.status_code == 400
    assert "repository" in r.json()["detail"]


def test_the_same_repo_can_feed_two_projects(client, monkeypatch):
    client.post(
        "/projects",
        json={"id": "orders-api-orders", "service": "orders-api", "namespace": "orders"},
    )
    connect(client, "payments-api-demo", token="ghp_one", secret="s3cret")
    client.put(
        "/projects/orders-api-orders/github",
        json={
            "repo": "acme/orders-api",
            "branch": "main",
            "workflow": "deploy.yml",
            "token": "ghp_two",
            "secret": "s3cret",
        },
    )
    monkeypatch.setattr(github, "dispatch", lambda conn, ref: (True, "dispatched"))

    body = post_push(client, push_body(), secret="s3cret").json()
    assert sorted(body["received"]) == ["orders-api-orders", "payments-api-demo"]
    assert len(body["dispatched"]) == 2
    assert len(client.get("/projects/payments-api-demo/commits").json()) == 1
    assert len(client.get("/projects/orders-api-orders/commits").json()) == 1


def test_commit_history_links_the_release_and_nearby_incidents(client):
    """The history view answers 'what happened to this push?' without guessing."""
    connect(client, "payments-api-demo")
    assert post_push(client, push_body(sha="c" * 40)).status_code == 200
    assert client.post(
        "/webhooks/deploy",
        json={
            "project": "payments-api-demo",
            "image": "ghcr.io/acme/orders-api:2",
            "commit_sha": "c" * 40,
            "helm_revision": 7,
            "status": "deployed",
        },
    ).status_code == 201
    assert client.post(
        "/incidents",
        json={"project": "payments-api-demo", "title": "500s after the release"},
    ).status_code == 201

    rows = client.get("/projects/payments-api-demo/commits?limit=5").json()
    row = next(r for r in rows if r["sha"] == "c" * 40)
    assert row["deployments"][0]["revision"] == 7
    assert row["deployments"][0]["status"] == "deployed"
    assert row["incidents"][0]["title"] == "500s after the release"
    # A commit is evidence, never a promotion: the ledger still owns health.
    assert row["deployments"][0]["status"] != "healthy"


# -- console ------------------------------------------------------------------


def test_the_console_wires_the_developer_surface(client):
    """One static file: if a surface is not in it, it does not exist for a developer."""
    html = client.get("/").text
    assert "/github" in html
    assert "/pulse" in html
    assert "github-card" in html
    assert "function githubCard" in html
    assert "function agentCard" in html
    assert "function pulseCard" in html
    # Still no build step and no CDN.
    assert "cdn." not in html
    assert "<script src=" not in html


def test_an_oversized_body_is_refused_before_parsing(client):
    body = b'{"padding": "' + b"x" * 1_000_010 + b'"}'
    r = client.post(
        "/webhooks/github",
        content=body,
        headers={"x-github-event": "push", "content-type": "application/json"},
    )
    assert r.status_code == 413
