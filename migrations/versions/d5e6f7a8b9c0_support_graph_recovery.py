"""Accepted graph checkpoint pointers and idempotent logical operations.

Revision ID: d5e6f7a8b9c0
Revises: c4d5e6f7a8b9
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "d5e6f7a8b9c0"
down_revision = "c4d5e6f7a8b9"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("support_runs", sa.Column("graph_thread_id", sa.String(160), nullable=True))
    op.add_column("support_runs", sa.Column("graph_checkpoint_id", sa.String(64), nullable=True))
    op.add_column("support_runs", sa.Column("graph_version", sa.String(40), nullable=True))
    op.create_table(
        "support_graph_operations",
        sa.Column("run_id", sa.String(36), sa.ForeignKey("support_runs.id"), primary_key=True),
        sa.Column("operation_key", sa.String(100), primary_key=True),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("support_graph_operations")
    op.drop_column("support_runs", "graph_version")
    op.drop_column("support_runs", "graph_checkpoint_id")
    op.drop_column("support_runs", "graph_thread_id")
