"""Distributed mutual exclusion: two replicas must not run the same job."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


def test_only_one_holder_at_a_time(db):
    from changemedic import worker_lease

    assert worker_lease.acquire("monitor", "a", db=db) is True
    assert worker_lease.acquire("monitor", "b", db=db) is False
    assert worker_lease.renew("monitor", "a", db=db) is True
    assert worker_lease.renew("monitor", "b", db=db) is False


def test_release_then_reacquire(db):
    from changemedic import worker_lease

    assert worker_lease.acquire("logwatch", "a", db=db)
    worker_lease.release("logwatch", "a", db=db)
    assert worker_lease.acquire("logwatch", "b", db=db)


def test_an_expired_lease_can_be_taken_over(db):
    from sqlalchemy import text

    from changemedic import worker_lease
    from changemedic.models import WorkerLease

    assert worker_lease.acquire("remediation", "dead-replica", db=db)
    db.execute(
        text(
            "UPDATE worker_leases SET expires_at = :past WHERE name = 'remediation'"
        ),
        {"past": datetime.now(UTC) - timedelta(seconds=1)},
    )
    db.commit()
    assert worker_lease.acquire("remediation", "live-replica", db=db)
    row = db.scalars(
        __import__("sqlalchemy").select(WorkerLease).where(WorkerLease.name == "remediation")
    ).one()
    assert row.holder == "live-replica"


def test_reproduce_and_remediate_hold_separate_leases(db):
    from changemedic import worker_lease

    assert worker_lease.acquire("reproduction", "a", db=db)
    assert worker_lease.acquire("remediation", "a", db=db)  # independent jobs
