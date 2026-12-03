"""Durable remote-call identities without inventing historical usage.

Revision ID: 7a9c2e4f6b81
Revises: e6f7a8b9c0d1
"""

import sqlalchemy as sa
from alembic import op

revision = "7a9c2e4f6b81"
down_revision = "e6f7a8b9c0d1"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("support_runs", sa.Column(
        "call_budget_state", sa.String(24), nullable=False, server_default="tracked",
    ))
    # Earlier tracked time/zero counters do not establish a call ledger.
    op.execute("UPDATE support_runs SET call_budget_state = 'legacy_unknown'")
    op.create_check_constraint(
        "ck_support_run_call_budget_state", "support_runs", "call_budget_state IN ('tracked', 'legacy_unknown')",
    )
    op.create_table(
        "support_call_reservations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("invocation_key", sa.String(100), nullable=False),
        sa.Column("operation_key", sa.String(100), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("category", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="reserved"),
        sa.Column("reserved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id", "attempt"], ["support_run_attempts.run_id", "support_run_attempts.attempt"],
            name="fk_support_call_attempt",
        ),
        sa.UniqueConstraint("run_id", "invocation_key", name="uq_support_call_invocation"),
        sa.CheckConstraint("invocation_key ~ '^[A-Za-z0-9][A-Za-z0-9:._-]{0,99}$'", name="ck_support_call_invocation_key"),
        sa.CheckConstraint("operation_key ~ '^[A-Za-z0-9][A-Za-z0-9:._-]{0,99}$'", name="ck_support_call_operation_key"),
        sa.CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_support_call_fingerprint"),
        sa.CheckConstraint("category IN ('decide', 'compose', 'retrieve', 'mcp')", name="ck_support_call_category"),
        sa.CheckConstraint("status IN ('reserved', 'succeeded', 'failed')", name="ck_support_call_status"),
        sa.CheckConstraint(
            "(status = 'reserved' AND finished_at IS NULL) OR "
            "(status IN ('succeeded', 'failed') AND finished_at IS NOT NULL AND finished_at >= reserved_at)",
            name="ck_support_call_finished",
        ),
    )
    op.create_index("ix_support_calls_operation", "support_call_reservations", ["run_id", "operation_key"])
    op.create_index("uq_support_call_compose_attempt", "support_call_reservations", ["run_id", "attempt"],
                    unique=True, postgresql_where=sa.text("category = 'compose'"))


def downgrade():
    op.drop_table("support_call_reservations")
    op.drop_constraint("ck_support_run_call_budget_state", "support_runs", type_="check")
    op.drop_column("support_runs", "call_budget_state")
