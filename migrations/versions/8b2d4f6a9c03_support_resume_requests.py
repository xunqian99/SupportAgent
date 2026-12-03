"""Durable owner-requested continuation authorization; never backfill grants.

Revision ID: 8b2d4f6a9c03
Revises: 7a9c2e4f6b81
"""

import sqlalchemy as sa
from alembic import op

revision = "8b2d4f6a9c03"
down_revision = "7a9c2e4f6b81"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "support_resume_requests",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("client_request_id", sa.String(36), nullable=False),
        sa.Column("from_attempt", sa.Integer(), nullable=False),
        sa.Column("target_attempt", sa.Integer(), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("source_status", sa.String(30), nullable=False),
        sa.Column("source_event_seq", sa.Integer(), nullable=False),
        sa.Column("queued_event_seq", sa.Integer(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")),
        sa.ForeignKeyConstraint(
            ["run_id", "from_attempt"], ["support_run_attempts.run_id", "support_run_attempts.attempt"],
            name="fk_support_resume_attempt",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "source_event_seq"], ["support_run_events.run_id", "support_run_events.seq"],
            name="fk_support_resume_source_event",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "queued_event_seq"], ["support_run_events.run_id", "support_run_events.seq"],
            name="fk_support_resume_queued_event",
        ),
        sa.UniqueConstraint("run_id", "client_request_id", name="uq_support_resume_request"),
        sa.UniqueConstraint("run_id", "target_attempt", name="uq_support_resume_target"),
        sa.CheckConstraint("from_attempt >= 1 AND target_attempt = from_attempt + 1 AND target_attempt <= 2", name="ck_support_resume_attempts"),
        sa.CheckConstraint("source_status IN ('failed', 'partial', 'timed_out')", name="ck_support_resume_source_status"),
        sa.CheckConstraint("source_event_seq >= 1 AND queued_event_seq = source_event_seq + 1", name="ck_support_resume_event_order"),
        sa.CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_support_resume_fingerprint"),
        sa.CheckConstraint("client_request_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'", name="ck_support_resume_request_id"),
    )


def downgrade():
    op.drop_table("support_resume_requests")
