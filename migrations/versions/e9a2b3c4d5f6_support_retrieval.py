"""support retrieval profiles and pgvector/full-text columns

Revision ID: e9a2b3c4d5f6
Revises: d8f1a3c4b5e6
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision = "e9a2b3c4d5f6"
down_revision = "d8f1a3c4b5e6"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    version_columns = {column["name"] for column in inspector.get_columns("support_source_versions")}
    chunk_columns = {column["name"] for column in inspector.get_columns("support_chunks")}
    if "index_status" not in version_columns:
        op.add_column(
            "support_source_versions",
            sa.Column("index_status", sa.String(length=30), nullable=False, server_default="pending"),
        )
    if "embedding_profile" not in version_columns:
        op.add_column(
            "support_source_versions",
            sa.Column("embedding_profile", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        )
    if "indexed_chunk_count" not in version_columns:
        op.add_column(
            "support_source_versions",
            sa.Column("indexed_chunk_count", sa.Integer(), nullable=False, server_default="0"),
        )
    if "embedding" not in chunk_columns:
        op.add_column("support_chunks", sa.Column("embedding", Vector(1024), nullable=True))
    if "terms" not in chunk_columns:
        op.add_column("support_chunks", sa.Column("terms", postgresql.TSVECTOR(), nullable=True))
    indexes = {index["name"] for index in inspector.get_indexes("support_chunks")}
    if "support_chunks_terms_gin" not in indexes:
        op.create_index(
            "support_chunks_terms_gin", "support_chunks", ["terms"], unique=False, postgresql_using="gin"
        )
    if "support_chunks_vector_hnsw" not in indexes:
        op.create_index(
            "support_chunks_vector_hnsw",
            "support_chunks",
            ["embedding"],
            unique=False,
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        )


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    indexes = {index["name"] for index in inspector.get_indexes("support_chunks")}
    if "support_chunks_vector_hnsw" in indexes:
        op.drop_index("support_chunks_vector_hnsw", table_name="support_chunks")
    if "support_chunks_terms_gin" in indexes:
        op.drop_index("support_chunks_terms_gin", table_name="support_chunks")
    chunk_columns = {column["name"] for column in inspector.get_columns("support_chunks")}
    version_columns = {column["name"] for column in inspector.get_columns("support_source_versions")}
    if "terms" in chunk_columns:
        op.drop_column("support_chunks", "terms")
    if "embedding" in chunk_columns:
        op.drop_column("support_chunks", "embedding")
    if "indexed_chunk_count" in version_columns:
        op.drop_column("support_source_versions", "indexed_chunk_count")
    if "embedding_profile" in version_columns:
        op.drop_column("support_source_versions", "embedding_profile")
    if "index_status" in version_columns:
        op.drop_column("support_source_versions", "index_status")
