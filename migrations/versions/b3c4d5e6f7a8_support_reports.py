"""immutable SupportAgent report versions

Revision ID: b3c4d5e6f7a8
Revises: a1b2c3d4e5f6
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b3c4d5e6f7a8"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "support_reports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("operation_key", sa.String(length=100), nullable=True),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("markdown", sa.Text(), nullable=False),
        sa.Column("html", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["support_conversations.id"]),
        sa.ForeignKeyConstraint(["run_id"], ["support_runs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "version"),
        sa.UniqueConstraint("run_id", "operation_key"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_support_reports_run_id", "support_reports", ["run_id"], if_not_exists=True
    )
    op.create_index(
        "ix_support_reports_conversation_id",
        "support_reports",
        ["conversation_id"],
        if_not_exists=True,
    )


def downgrade():
    op.drop_index("ix_support_reports_conversation_id", table_name="support_reports")
    op.drop_index("ix_support_reports_run_id", table_name="support_reports")
    op.drop_table("support_reports")
