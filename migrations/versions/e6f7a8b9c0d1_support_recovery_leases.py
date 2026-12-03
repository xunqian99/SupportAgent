"""Explicit leases, attempts, persistent budgets and retry identities.

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
"""

import sqlalchemy as sa
from alembic import op

revision = "e6f7a8b9c0d1"
down_revision = "d5e6f7a8b9c0"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("support_runs", sa.Column("lease_token", sa.String(64), nullable=True))
    op.add_column("support_runs", sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("support_runs", sa.Column("first_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("support_runs", sa.Column("active_ms", sa.BigInteger(), nullable=False, server_default="0"))
    op.add_column("support_runs", sa.Column("decision_calls", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("support_runs", sa.Column("budget_state", sa.String(24), nullable=False, server_default="tracked"))
    op.add_column("support_runs", sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="2"))
    op.add_column("support_runs", sa.Column("max_active_ms", sa.BigInteger(), nullable=False, server_default="300000"))
    op.add_column("support_runs", sa.Column("max_wall_ms", sa.BigInteger(), nullable=False, server_default="900000"))
    op.add_column("support_runs", sa.Column("max_decisions", sa.Integer(), nullable=False, server_default="12"))
    op.add_column("support_runs", sa.Column("max_tool_calls", sa.Integer(), nullable=False, server_default="20"))
    op.add_column("support_runs", sa.Column("parent_run_id", sa.String(36), nullable=True))
    op.add_column("support_runs", sa.Column("retry_request_id", sa.String(100), nullable=True))
    op.add_column("support_runs", sa.Column("retry_fingerprint", sa.String(64), nullable=True))
    op.create_foreign_key("fk_support_run_parent", "support_runs", "support_runs", ["parent_run_id"], ["id"])
    op.create_index("ix_support_runs_recovery", "support_runs", ["status", "lease_until"])
    # Existing zeros are placeholders, never reconstructed historical usage.
    # No start timestamps, attempt rows or fresh leases are fabricated.
    op.execute("UPDATE support_runs SET budget_state = 'legacy_unknown'")
    op.create_unique_constraint("uq_support_run_retry_request", "support_runs", ["conversation_id", "retry_request_id"])
    op.create_check_constraint("ck_support_run_active_ms", "support_runs", "active_ms >= 0")
    op.create_check_constraint("ck_support_run_decisions", "support_runs", "decision_calls >= 0")
    op.create_check_constraint("ck_support_run_budget_state", "support_runs", "budget_state IN ('tracked', 'legacy_unknown')")
    op.create_check_constraint("ck_support_run_lease_pair", "support_runs", "(lease_token IS NULL) = (lease_until IS NULL)")
    op.create_check_constraint(
        "ck_support_run_limits", "support_runs",
        "max_attempts BETWEEN 1 AND 2 AND max_active_ms BETWEEN 1 AND 300000 "
        "AND max_wall_ms BETWEEN 1 AND 900000 AND max_decisions BETWEEN 1 AND 12 "
        "AND max_tool_calls BETWEEN 0 AND 20",
    )
    op.create_check_constraint(
        "ck_support_run_retry_identity", "support_runs",
        "(parent_run_id IS NULL AND retry_request_id IS NULL AND retry_fingerprint IS NULL) OR "
        "(parent_run_id IS NOT NULL AND retry_request_id IS NOT NULL AND retry_fingerprint IS NOT NULL)",
    )
    op.create_check_constraint("ck_support_run_retry_parent", "support_runs", "parent_run_id IS NULL OR parent_run_id <> id")
    op.create_table(
        "support_run_attempts",
        sa.Column("run_id", sa.String(36), sa.ForeignKey("support_runs.id"), primary_key=True),
        sa.Column("attempt", sa.Integer(), primary_key=True),
        sa.Column("lease_token", sa.String(64), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("active_ms", sa.BigInteger(), nullable=False, server_default="0"),
        sa.UniqueConstraint("lease_token", name="uq_support_attempt_lease_token"),
        sa.CheckConstraint("attempt >= 1", name="ck_support_attempt_positive"),
        sa.CheckConstraint("active_ms >= 0", name="ck_support_attempt_active_ms"),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'partial', 'failed', 'cancelled', 'timed_out', 'expired', 'awaiting_input')",
            name="ck_support_attempt_status",
        ),
        sa.CheckConstraint(
            "heartbeat_at >= started_at AND lease_until >= heartbeat_at "
            "AND (ended_at IS NULL OR ended_at >= heartbeat_at)",
            name="ck_support_attempt_clock_order",
        ),
    )


def downgrade():
    op.drop_table("support_run_attempts")
    op.drop_index("ix_support_runs_recovery", table_name="support_runs")
    op.drop_constraint("fk_support_run_parent", "support_runs", type_="foreignkey")
    op.drop_constraint("uq_support_run_retry_request", "support_runs", type_="unique")
    for name in (
        "ck_support_run_active_ms", "ck_support_run_decisions", "ck_support_run_budget_state",
        "ck_support_run_lease_pair", "ck_support_run_limits", "ck_support_run_retry_identity",
        "ck_support_run_retry_parent",
    ):
        op.drop_constraint(name, "support_runs", type_="check")
    for column in (
        "retry_fingerprint", "retry_request_id", "parent_run_id", "max_tool_calls", "max_decisions",
        "max_wall_ms", "max_active_ms", "max_attempts", "budget_state", "decision_calls", "active_ms",
        "first_started_at", "lease_until", "lease_token",
    ):
        op.drop_column("support_runs", column)
