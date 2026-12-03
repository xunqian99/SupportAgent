import os

import psycopg
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture(autouse=True)
def isolate_external_credentials(monkeypatch):
    """Default tests cannot inherit deploy-time credentials from .env or shell."""
    from techresearch.config import settings

    for key in (
        "DASHSCOPE_API_KEY", "TAVILY_API_KEY", "GITHUB_PERSONAL_ACCESS_TOKEN",
        "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY",
    ):
        monkeypatch.setenv(key, "")
    settings.cache_clear()
    yield
    settings.cache_clear()


@pytest.fixture
def support_sizing_counter():
    """Explicit test-only sizing; product callers must load verified resources."""
    class Counter:
        tokenizer_id = "test-character-sizing-v1"
        counting_method = "test-only-characters"

        def count(self, text):
            return len(text)

    return Counter()


@pytest.fixture
def support_worker_sizing_counter(monkeypatch, support_sizing_counter):
    from techresearch.support.tokenization import QwenSizingCounter

    monkeypatch.setattr(
        QwenSizingCounter, "from_directory",
        classmethod(lambda cls, path: support_sizing_counter),
    )
    return support_sizing_counter


@pytest.fixture(scope="session")
def session_factory():
    from techresearch.storage import Base

    url = os.getenv(
        "RESEARCH_TEST_DATABASE_URL",
        "postgresql+psycopg://research:research@127.0.0.1:55433/research_test",
    )
    if not url.endswith("/research_test"):
        raise RuntimeError("测试仅允许独立 research_test 数据库")
    with psycopg.connect(
        url.replace("postgresql+psycopg", "postgresql").rsplit("/", 1)[0] + "/postgres",
        autocommit=True,
        connect_timeout=5,
    ) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname='research_test'").fetchone():
            conn.execute("CREATE DATABASE research_test")
    engine = create_engine(url, connect_args={"connect_timeout": 5})
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    # Explicitly prepare the official saver schema for formal worker tests.
    # The product worker never performs DDL or falls back to in-memory storage.
    from langgraph.checkpoint.postgres import PostgresSaver

    with PostgresSaver.from_conn_string(url.replace("postgresql+psycopg", "postgresql", 1)) as saver:
        saver.setup()
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def users(session_factory):
    from uuid import uuid4

    from techresearch.storage import User

    with session_factory.begin() as session:
        a, b = (
            User(username=str(uuid4()), password_hash="test"),
            User(username=str(uuid4()), password_hash="test"),
        )
        session.add_all([a, b])
        session.flush()
        return a.id, b.id
