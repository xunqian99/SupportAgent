"""L6a failure ownership and uncertain commit boundaries on real PostgreSQL.

The inherited fixture owns both schemas and all corpus paths. Models and
external tools are never called; root executes these checks serially.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from sqlalchemy import event

from techresearch.support.index_snapshot import SupportIndexSnapshotService

from .test_s2_index_build import PROFILE
from .test_s6_diagnosis_corpus_pg import (
    assert_source_and_failed_target,
    clone,
    schema_exists,
    scoped_sessions,
    state,
)
from .test_s6_diagnosis_corpus_pg import diagnosis_corpus as diagnosis_corpus
from .test_s6_diagnosis_corpus_pg import diagnosis_corpus_driver as diagnosis_corpus_driver


def test_actual_commit_then_lost_response_preserves_committed_corpus_and_files(
    diagnosis_corpus_driver, diagnosis_corpus, monkeypatch,
):
    case = diagnosis_corpus
    before = state(case["engine"], case["source_schema"], case["source_root"])
    original_commit = case["engine"].dialect.do_commit
    committed = []

    def commit_then_lose_response(connection):
        original_commit(connection)
        committed.append(True)
        raise RuntimeError("fixture commit response lost after actual database commit")

    with monkeypatch.context() as context:
        context.setattr(case["engine"].dialect, "do_commit", commit_then_lose_response)
        with pytest.raises((ValueError, RuntimeError)):
            clone(diagnosis_corpus_driver, case)

    assert committed == [True]
    assert schema_exists(case["engine"], case["target_schema"])
    target_sessions = scoped_sessions(case["engine"], case["target_schema"])
    assert SupportIndexSnapshotService(target_sessions, case["target_root"], profile=PROFILE).capture_bundle(
        case["owner_id"], case["version_ids"],
    ) == case["bundle"]
    assert state(case["engine"], case["source_schema"], case["source_root"]) == before


class PartialFailingWriter:
    def __init__(self, stream, injected):
        self.stream, self.injected = stream, injected

    def __enter__(self):
        self.stream.__enter__()
        return self

    def __exit__(self, *args):
        return self.stream.__exit__(*args)

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def write(self, value):
        self.stream.write(value[:max(1, len(value) // 2)])
        self.injected.append(True)
        raise OSError("fixture partial artifact write failure")


def test_partial_first_artifact_write_is_owned_and_removed_after_rollback(
    diagnosis_corpus_driver, diagnosis_corpus, monkeypatch,
):
    case = diagnosis_corpus
    before = state(case["engine"], case["source_schema"], case["source_root"])
    original_open = io.open
    target = case["target_root"].resolve()
    injected = []

    def open_with_partial_write(file, mode="r", *args, **kwargs):
        stream = original_open(file, mode, *args, **kwargs)
        if ("x" in mode and isinstance(file, (str, Path))
                and Path(file).resolve().is_relative_to(target) and not injected):
            return PartialFailingWriter(stream, injected)
        return stream

    with monkeypatch.context() as context:
        context.setattr(io, "open", open_with_partial_write)
        with pytest.raises((ValueError, OSError)):
            clone(diagnosis_corpus_driver, case)

    assert injected == [True]
    assert not schema_exists(case["engine"], case["target_schema"])
    assert not case["target_root"].exists()
    assert state(case["engine"], case["source_schema"], case["source_root"]) == before


def test_rollback_preserves_unknown_directory_created_beside_owned_files(
    diagnosis_corpus_driver, diagnosis_corpus, monkeypatch,
):
    case = diagnosis_corpus
    before = state(case["engine"], case["source_schema"], case["source_root"])
    original_open = io.open
    target = case["target_root"].resolve()
    foreign_directory = target / "operator-empty-directory"
    writes = []

    def open_then_fail(file, mode="r", *args, **kwargs):
        if ("x" in mode and isinstance(file, (str, Path))
                and Path(file).resolve().is_relative_to(target)):
            writes.append(Path(file))
            if len(writes) == 2:
                foreign_directory.mkdir()
                raise OSError("fixture second file failed after operator added directory")
        return original_open(file, mode, *args, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(io, "open", open_then_fail)
        with pytest.raises((ValueError, OSError)):
            clone(diagnosis_corpus_driver, case)

    assert len(writes) == 2
    assert not schema_exists(case["engine"], case["target_schema"])
    assert foreign_directory.is_dir()
    assert list(foreign_directory.iterdir()) == []
    assert not [path for path in target.rglob("*") if path.is_file()]
    assert state(case["engine"], case["source_schema"], case["source_root"]) == before


def test_actual_owner_username_mismatch_is_rejected_without_copy(
    diagnosis_corpus_driver, diagnosis_corpus,
):
    case = diagnosis_corpus
    before = state(case["engine"], case["source_schema"], case["source_root"])
    with pytest.raises(ValueError):
        clone(diagnosis_corpus_driver, case, username="different-declared-username")
    assert_source_and_failed_target(case, before)


def test_actual_vector_copy_uses_qualified_insert_select_without_python_values(
    diagnosis_corpus_driver, diagnosis_corpus,
):
    case = diagnosis_corpus
    statements = []

    def observe_copy(connection, cursor, statement, parameters, context, executemany):
        if (statement.lstrip().upper().startswith("INSERT")
                and case["target_schema"] in statement and "support_chunks" in statement):
            statements.append((statement, executemany))

    event.listen(case["engine"], "before_cursor_execute", observe_copy)
    try:
        clone(diagnosis_corpus_driver, case)
    finally:
        event.remove(case["engine"], "before_cursor_execute", observe_copy)
    assert len(statements) == 1
    sql, executemany = statements[0]
    assert "SELECT" in sql.upper()
    assert case["source_schema"] in sql
    assert not executemany

