from alembic import context
from sqlalchemy import create_engine

from techresearch.config import settings
from techresearch.storage import Base


def render_item(type_, obj, autogen_context):
    if type_ == "type" and obj.__class__.__name__ == "VECTOR":
        autogen_context.imports.add("from pgvector.sqlalchemy import Vector")
        return f"Vector({obj.dim})"
    return False


def include_object(obj, name, type_, reflected, compare_to):
    # LangGraph owns its checkpoint tables and migrations independently.
    return type_ != "table" or name in Base.metadata.tables


with create_engine(settings().database_url).connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, render_item=render_item, include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()
