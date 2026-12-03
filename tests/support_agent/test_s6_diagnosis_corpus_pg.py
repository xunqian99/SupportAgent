"""L6a clones actual PG vectors/terms into an isolated diagnosis schema.

The documents, passwords and 1024-dimensional vectors are explicit fixtures.
No model or external tool is used; only root runs this file against port
15434's research_test. All source/destination scopes below are test-owned.
"""

from __future__ import annotations

import builtins
import hashlib
import importlib
import io
import json
import os
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.orm import sessionmaker

from techresearch.storage import (
    Base,
    SupportArtifact,
    SupportChunk,
    SupportSource,
    SupportSourceVersion,
    User,
)
from techresearch.support.index_snapshot import SupportIndexSnapshotService
from techresearch.support.ingestion import IngestionService

from .test_s2_index_build import PROFILE, Counter


@pytest.fixture
def diagnosis_corpus_driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return importlib.import_module("support_diagnosis_corpus")

PASSWORD = "fixture-source-password-hash-must-not-be-copied"


def scoped_sessions(engine, schema):
    return sessionmaker(engine.execution_options(schema_translate_map={None: schema}), expire_on_commit=False)


def state(engine, schema, root):
    with engine.connect() as connection:
        names = connection.scalars(text(
            "SELECT tablename FROM pg_tables WHERE schemaname=:schema ORDER BY tablename"
        ), {"schema": schema}).all()
        rows = {name: connection.scalars(text(
            f'SELECT to_jsonb(r)::text FROM "{schema}"."{name}" r ORDER BY to_jsonb(r)::text'
        )).all() for name in names}
    files = {path.relative_to(root).as_posix(): {
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "mtime_ns": path.stat().st_mtime_ns,
    } for path in root.rglob("*") if path.is_file()}
    return {"tables": rows, "files": files}


def schema_exists(engine, schema):
    with engine.connect() as connection:
        return connection.scalar(text("SELECT 1 FROM pg_namespace WHERE nspname=:schema"), {"schema": schema}) == 1


@pytest.fixture
def diagnosis_corpus(session_factory, tmp_path):
    engine = session_factory.kw["bind"]
    if engine.url.database != "research_test" or engine.url.port != 15434 or engine.url.host != "127.0.0.1":
        pytest.fail("L6a corpus tests require explicit local research_test:15434")
    source_schema = "b07l6src_" + uuid4().hex
    target_schema = "b07l6a_" + uuid4().hex
    source_root, target_root = tmp_path / "source-corpus", tmp_path / "target-corpus"
    source_root.mkdir()
    with engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{source_schema}"')
        Base.metadata.create_all(connection.execution_options(schema_translate_map={None: source_schema}))
    sessions = scoped_sessions(engine, source_schema)
    try:
        with sessions.begin() as session:
            owner = User(username="l6a-owner-" + uuid4().hex, password_hash=PASSWORD)
            other = User(username="l6a-other-" + uuid4().hex, password_hash="fixture-other-password")
            session.add_all([owner, other])
            session.flush()
            owner_id, other_id, username = owner.id, other.id, owner.username
        ingestion = IngestionService(sessions, source_root, counter=Counter())
        jobs = []
        for index, user_id in enumerate((owner_id, owner_id, other_id)):
            raw = (f"# 任务手册 {index} 🚀\n\nworker queue 当前消费状态。\n\n"
                   f"socket_timeout 的排障证据 {index}。\n").encode()
            job = ingestion.create_job(
                user_id, f"self://diagnosis-fixture/{index}", f"诊断资料 {index}", raw,
                "text/markdown", idempotency_key=uuid4().hex,
            )
            ingestion.run(job.id)
            with sessions.begin() as session:
                version = session.get(SupportSourceVersion, job.version_id)
                chunks = list(session.scalars(select(SupportChunk).where(
                    SupportChunk.version_id == job.version_id,
                ).order_by(SupportChunk.ordinal)))
                for chunk in chunks:
                    chunk.embedding = [0.125 + chunk.ordinal * 0.0625] * 1024
                version.index_status = "ready"
                version.embedding_profile = deepcopy(PROFILE)
                version.indexed_chunk_count = len(chunks)
            jobs.append(job)
        versions = sorted(job.version_id for job in jobs[:2])
        service = SupportIndexSnapshotService(sessions, source_root, profile=PROFILE)
        bundle = service.capture_bundle(owner_id, versions)
        yield {
            "engine": engine, "sessions": sessions, "source_schema": source_schema,
            "target_schema": target_schema, "source_root": source_root, "target_root": target_root,
            "owner_id": owner_id, "other_id": other_id, "username": username,
            "version_ids": versions, "foreign_version": jobs[2].version_id, "bundle": bundle,
        }
    finally:
        for schema in (target_schema, source_schema):
            with engine.begin() as connection:
                connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def clone(driver, case, **changes):
    arguments = {
        "source_schema": case["source_schema"], "source_data_root": case["source_root"],
        "target_schema": case["target_schema"], "target_data_root": case["target_root"],
        "owner_id": case["owner_id"], "username": case["username"],
        "expected_index": case["bundle"]["index_snapshot"],
        **changes,
    }
    return driver.clone_diagnosis_corpus(case["engine"], **arguments)


def assert_source_and_failed_target(case, before):
    assert state(case["engine"], case["source_schema"], case["source_root"]) == before
    assert not schema_exists(case["engine"], case["target_schema"])
    assert not case["target_root"].exists()


def test_clone_preserves_owner_corpus_vectors_terms_and_only_rebases_artifacts(
    diagnosis_corpus_driver, diagnosis_corpus,
):
    case = diagnosis_corpus
    before = state(case["engine"], case["source_schema"], case["source_root"])
    result = clone(diagnosis_corpus_driver, case)
    assert isinstance(result, dict)
    assert PASSWORD not in json.dumps(result, ensure_ascii=False)
    assert state(case["engine"], case["source_schema"], case["source_root"]) == before
    target_sessions = scoped_sessions(case["engine"], case["target_schema"])
    assert SupportIndexSnapshotService(target_sessions, case["target_root"], profile=PROFILE).capture_bundle(
        case["owner_id"], case["version_ids"],
    ) == case["bundle"]
    target = state(case["engine"], case["target_schema"], case["target_root"])
    assert set(target["tables"]) == set(Base.metadata.tables)
    assert len(target["tables"]) == 26
    nonempty = {name for name, rows in target["tables"].items() if rows}
    assert nonempty == {"users", "support_sources", "support_source_versions", "support_artifacts", "support_chunks"}
    with target_sessions() as session:
        users = list(session.scalars(select(User)))
        assert len(users) == 1 and users[0].id == case["owner_id"] and users[0].username == case["username"]
        assert users[0].password_hash != PASSWORD
        assert session.get(User, case["other_id"]) is None
        assert session.get(SupportSourceVersion, case["foreign_version"]) is None
        assert session.scalar(select(func.count()).select_from(SupportSource)) == 2
        artifacts = list(session.scalars(select(SupportArtifact)))
        assert len(artifacts) == 4
        for artifact in artifacts:
            saved = Path(artifact.path)
            resolved = saved if saved.is_absolute() else case["target_root"] / saved
            relative = resolved.resolve().relative_to(case["target_root"].resolve())
            assert resolved.read_bytes() == (case["source_root"] / relative).read_bytes()
            assert hashlib.sha256(resolved.read_bytes()).hexdigest() == artifact.sha256
    expected_files = {name: identity for name, identity in before["files"].items() if name.startswith(case["owner_id"] + "/")}
    assert set(target["files"]) == set(expected_files)
    assert all(target["files"][name]["sha256"] == identity["sha256"] for name, identity in expected_files.items())


def test_clone_uses_one_writable_repeatable_read_view_for_source_and_target_verification(
    diagnosis_corpus_driver, diagnosis_corpus, monkeypatch,
):
    case = diagnosis_corpus
    original = SupportIndexSnapshotService.capture_in_session
    captures = []

    def observe(service, session, owner_id, version_ids, **kwargs):
        connection = session.connection()
        captures.append((connection, connection.get_transaction(),
                         session.scalar(text("SHOW transaction_isolation")),
                         session.scalar(text("SHOW transaction_read_only"))))
        return original(service, session, owner_id, version_ids, **kwargs)

    monkeypatch.setattr(SupportIndexSnapshotService, "capture_in_session", observe)
    clone(diagnosis_corpus_driver, case)
    assert len(captures) == 2
    assert captures[0][0] is captures[1][0] and captures[0][1] is captures[1][1]
    assert all(isolation == "repeatable read" and read_only == "off" for _, _, isolation, read_only in captures)


@pytest.mark.parametrize("failure", ["bad-source-file", "stale-vector", "wrong-owner"])
def test_source_verification_failure_rolls_back_without_touching_source(
    diagnosis_corpus_driver, diagnosis_corpus, failure,
):
    case = diagnosis_corpus
    changes = {}
    if failure == "bad-source-file":
        with case["sessions"]() as session:
            artifact = session.scalar(select(SupportArtifact).where(SupportArtifact.version_id == case["version_ids"][0]))
            Path(artifact.path).write_bytes(b"fixture damaged before clone")
    elif failure == "stale-vector":
        with case["sessions"].begin() as session:
            chunk = session.scalar(select(SupportChunk).where(SupportChunk.version_id == case["version_ids"][0]))
            chunk.embedding = [0.75] * 1024
    else:
        changes["owner_id"] = case["other_id"]
    before = state(case["engine"], case["source_schema"], case["source_root"])
    with pytest.raises(ValueError):
        clone(diagnosis_corpus_driver, case, **changes)
    assert_source_and_failed_target(case, before)


def test_existing_target_schema_is_rejected_before_copy_and_preserved(
    diagnosis_corpus_driver, diagnosis_corpus,
):
    case = diagnosis_corpus
    with case["engine"].begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{case["target_schema"]}"')
        connection.exec_driver_sql(f'CREATE TABLE "{case["target_schema"]}".operator_marker (note text)')
        connection.exec_driver_sql(f'INSERT INTO "{case["target_schema"]}".operator_marker VALUES (\'preserve\')')
    before = state(case["engine"], case["source_schema"], case["source_root"])
    with pytest.raises(FileExistsError):
        clone(diagnosis_corpus_driver, case)
    assert state(case["engine"], case["source_schema"], case["source_root"]) == before
    with case["engine"].connect() as connection:
        assert connection.scalar(text(f'SELECT note FROM "{case["target_schema"]}".operator_marker')) == "preserve"
    assert not case["target_root"].exists()


def test_sql_copy_failure_rolls_back_new_schema_and_owned_files(diagnosis_corpus_driver, diagnosis_corpus):
    case = diagnosis_corpus
    before = state(case["engine"], case["source_schema"], case["source_root"])
    injected = []

    def fail_chunk_insert(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT") and case["target_schema"] in statement and "support_chunks" in statement:
            injected.append(statement)
            raise RuntimeError("fixture SQL corpus copy failure")

    event.listen(case["engine"], "before_cursor_execute", fail_chunk_insert)
    try:
        with pytest.raises((ValueError, RuntimeError)):
            clone(diagnosis_corpus_driver, case)
    finally:
        event.remove(case["engine"], "before_cursor_execute", fail_chunk_insert)
    assert injected
    assert_source_and_failed_target(case, before)


def test_second_file_copy_failure_cleans_only_new_files_and_rolls_back_schema(
    diagnosis_corpus_driver, diagnosis_corpus, monkeypatch,
):
    case = diagnosis_corpus
    before = state(case["engine"], case["source_schema"], case["source_root"])
    target = case["target_root"].resolve()
    writes = []
    original_builtin, original_io, original_os = builtins.open, io.open, os.open

    def check(file, writing):
        if writing and isinstance(file, (str, os.PathLike)) and Path(file).resolve().is_relative_to(target):
            writes.append(Path(file))
            if len(writes) == 2:
                raise OSError("fixture second artifact copy failure")

    def builtin_open(file, mode="r", *args, **kwargs):
        check(file, any(flag in mode for flag in "wax+"))
        return original_builtin(file, mode, *args, **kwargs)

    def io_open(file, mode="r", *args, **kwargs):
        check(file, any(flag in mode for flag in "wax+"))
        return original_io(file, mode, *args, **kwargs)

    def os_open(file, flags, *args, **kwargs):
        check(file, bool(flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR)))
        return original_os(file, flags, *args, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(builtins, "open", builtin_open)
        context.setattr(io, "open", io_open)
        context.setattr(os, "open", os_open)
        with pytest.raises((ValueError, OSError)):
            clone(diagnosis_corpus_driver, case)
    assert len(writes) == 2
    assert_source_and_failed_target(case, before)

