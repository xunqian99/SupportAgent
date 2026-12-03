"""Persistent run limits; estimated lease time is not supplier billing."""

from datetime import timedelta


def time_budget_reason(run, audit, instant):
    active = run.active_ms
    if audit.status == "running" and audit.ended_at is None:
        elapsed = min(instant, audit.lease_until) - audit.heartbeat_at
        microseconds = elapsed // timedelta(microseconds=1)
        active += (microseconds + 999) // 1000
    if active >= run.max_active_ms:
        return "active_budget_exceeded"
    if instant - run.first_started_at >= timedelta(milliseconds=run.max_wall_ms):
        return "wall_budget_exceeded"
    return None
