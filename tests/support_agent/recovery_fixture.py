"""Synthetic expiry for deterministic takeover tests, never product recovery.

Shift only known lease times together instead of sleeping or treating a stale
business timestamp as a lease. These fixtures do not measure a real outage.
"""

from datetime import timedelta

from sqlalchemy import func, select

from techresearch.storage import SupportRun, SupportRunAttempt


def expire_run(sessions, run_id):
    with sessions.begin() as session:
        assert session.get_bind().url.database == "research_test"
        run = session.scalar(select(SupportRun).where(SupportRun.id == run_id).with_for_update())
        attempt = session.scalar(select(SupportRunAttempt).where(
            SupportRunAttempt.run_id == run_id, SupportRunAttempt.attempt == run.attempt,
        ).with_for_update())
        assert run.status == "running" and attempt.status == "running"
        assert attempt.lease_token == run.lease_token and attempt.lease_until == run.lease_until
        target = session.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
        shift = run.lease_until - target
        run.first_started_at -= shift
        run.lease_until = target
        attempt.started_at -= shift
        attempt.heartbeat_at -= shift
        attempt.lease_until = target
