"""support run outbox for durable worker dispatch

Revision ID: a1b2c3d4e5f6
Revises: f7a8b9c0d1e2
"""

import sqlalchemy as sa
from alembic import op

revision = "a1b2c3d4e5f6"
down_revision = "f7a8b9c0d1e2"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "support_run_outbox",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["support_runs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_support_run_outbox_run_id",
        "support_run_outbox",
        ["run_id"],
        if_not_exists=True,
    )


def downgrade():
    op.drop_index("ix_support_run_outbox_run_id", table_name="support_run_outbox")
    op.drop_table("support_run_outbox")
