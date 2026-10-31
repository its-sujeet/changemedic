from __future__ import annotations

from changemedic.ledger import (
    last_good_deployment,
    latest_deployment,
    parse_image,
    record_deployment,
)
from changemedic.schemas import DeployEvent


def test_parse_image_with_tag():
    assert parse_image("ghcr.io/acme/payments:1.0.0") == (
        "ghcr.io/acme/payments",
        "1.0.0",
        "",
    )


def test_parse_image_with_digest():
    repo, tag, digest = parse_image("ghcr.io/acme/payments@sha256:abc123")
    assert repo == "ghcr.io/acme/payments"
    assert digest == "sha256:abc123"
    assert tag == "1.0.0" or tag == "digest"


def test_parse_image_registry_port():
    assert parse_image("localhost:5000/payments") == ("localhost:5000/payments", "latest", "")


def test_previous_deployment_becomes_last_good(db):
    first = record_deployment(
        db, DeployEvent(image="ghcr.io/acme/payments:1.0.0", helm_revision=7, commit_sha="aaa")
    )
    assert first.is_last_good is False
    assert last_good_deployment(db, "payments-api", "demo") is None

    second = record_deployment(
        db, DeployEvent(image="ghcr.io/acme/payments:1.1.0", helm_revision=8, commit_sha="bbb")
    )
    good = last_good_deployment(db, "payments-api", "demo")
    assert good is not None
    assert good.id == first.id
    assert good.status == "healthy"
    assert latest_deployment(db, "payments-api", "demo").id == second.id


def test_failed_deployment_never_becomes_last_good(db):
    record_deployment(db, DeployEvent(image="ghcr.io/acme/payments:1.0.0", helm_revision=7))
    failed = record_deployment(
        db, DeployEvent(image="ghcr.io/acme/payments:2.0.0", helm_revision=8, status="failed")
    )
    assert failed.status == "failed"
    assert failed.is_last_good is False
    record_deployment(db, DeployEvent(image="ghcr.io/acme/payments:2.1.0", helm_revision=9))
    assert last_good_deployment(db, "payments-api", "demo") is not None


def test_restored_deployment_retires_the_revision_it_replaced(db):
    """A manual rollback must not leave the broken release as last-good."""
    good = record_deployment(
        db, DeployEvent(image="ghcr.io/acme/payments:1.0.0", helm_revision=7)
    )
    record_deployment(
        db, DeployEvent(image="ghcr.io/acme/payments:1.1.0-broken", helm_revision=8)
    )
    broken = latest_deployment(db, "payments-api", "demo")
    assert last_good_deployment(db, "payments-api", "demo").id == good.id

    healed = record_deployment(
        db,
        DeployEvent(
            image="ghcr.io/acme/payments:1.0.0",
            helm_revision=9,
            status="restored",
            deployed_by="heal.sh",
        ),
    )

    assert healed.status == "healthy"
    assert healed.is_last_good is True
    assert healed.deployed_by == "heal.sh"
    db.refresh(broken)
    assert broken.status == "failed"
    assert broken.is_last_good is False
    assert latest_deployment(db, "payments-api", "demo").id == healed.id
    assert last_good_deployment(db, "payments-api", "demo").id == healed.id


def test_restore_does_not_retire_a_release_that_was_already_healthy(db):
    healthy = record_deployment(
        db, DeployEvent(image="ghcr.io/acme/payments:1.0.0", helm_revision=7)
    )
    record_deployment(db, DeployEvent(image="ghcr.io/acme/payments:1.1.0", helm_revision=8))
    assert healthy.status == "healthy"

    record_deployment(
        db,
        DeployEvent(
            image="ghcr.io/acme/payments:1.0.0", helm_revision=9, status="restored"
        ),
    )

    db.refresh(healthy)
    assert healthy.status == "healthy"
    assert healthy.is_last_good is True
