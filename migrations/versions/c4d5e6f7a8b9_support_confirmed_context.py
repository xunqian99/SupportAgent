"""Confirmed conversation context and immutable run input scope.

Revision ID: c4d5e6f7a8b9
Revises: b3c4d5e6f7a8
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c4d5e6f7a8b9"
down_revision = "b3c4d5e6f7a8"
branch_labels = None
depends_on = None


def upgrade():
    # Server defaults support existing rows and older writers without guessing
    # which conditions a user intended in historical free-form messages.
    op.add_column("support_conversations", sa.Column(
        "confirmed_context", postgresql.JSONB(), nullable=False, server_default="{}",
    ))
    op.add_column("support_conversations", sa.Column(
        "context_revision", sa.Integer(), nullable=False, server_default="0",
    ))
    op.add_column("support_runs", sa.Column(
        "context_snapshot", postgresql.JSONB(), nullable=False, server_default="{}",
    ))
    op.add_column("support_runs", sa.Column(
        "context_revision", sa.Integer(), nullable=False, server_default="0",
    ))
    # Legacy runs have no accepted-request digest; never invent one from a later
    # version of the conversation's context.
    op.add_column("support_runs", sa.Column("request_fingerprint", sa.String(64), nullable=True))


def downgrade():
    op.drop_column("support_runs", "request_fingerprint")
    op.drop_column("support_runs", "context_revision")
    op.drop_column("support_runs", "context_snapshot")
    op.drop_column("support_conversations", "context_revision")
    op.drop_column("support_conversations", "confirmed_context")
