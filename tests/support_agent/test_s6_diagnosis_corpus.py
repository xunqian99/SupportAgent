"""L6a corpus clone preflight: local parameters only, never connect to a DB."""

from __future__ import annotations

import importlib
from copy import deepcopy
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event

from techresearch.support.index_snapshot import build_index_snapshot

OWNER = "11111111-1111-4111-8111-111111111111"
VERSION = "22222222-2222-4222-8222-222222222222"
SOURCE_SCHEMA = "b07l4d_" + "1" * 32
TARGET_SCHEMA = "b07l6a_" + "2" * 32
TEST_URL = "postgresql+psycopg://research:research@127.0.0.1:15434/research_test"


@pytest.fixture
def diagnosis_corpus_driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return importlib.import_module("support_diagnosis_corpus")


def declared_index():
    return build_index_snapshot(
        OWNER, [VERSION], "a" * 64,
        {"model": "fixture-embedding", "dimensions": 1024, "profile_version": "fixture-v1"},
        {"language": "simple", "tokenizer": "jieba", "tokenizer_version": "fixture"},
        [{"version_id": VERSION, "chunks": [{
            "chunk_id": "33333333-3333-4333-8333-333333333333", "ordinal": 0,
            "embedding_text": "worker", "embedding": [0.25] * 1024, "terms": "'worker':1",
        }]}],
    )


@pytest.fixture
def clone_arguments(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "keep.txt").write_bytes(b"source operator material")
    return {
        "source_schema": SOURCE_SCHEMA, "source_data_root": source,
        "target_schema": TARGET_SCHEMA, "target_data_root": tmp_path / "target",
        "owner_id": OWNER, "username": "diagnosis-fixture", "expected_index": declared_index(),
    }


def cannot_connect(engine):
    def reject(*args, **kwargs):
        raise AssertionError("Invalid clone input must be rejected before database connection")
    event.listen(engine, "do_connect", reject)


@pytest.mark.parametrize("field,value", [
    ("source_schema", "public"), ("source_schema", "unsafe; DROP SCHEMA public"),
    ("source_schema", TARGET_SCHEMA), ("target_schema", "public"),
    ("target_schema", "b07l6a_bad"), ("target_schema", 'b07l6a_";SELECT 1'),
    ("owner_id", ""), ("owner_id", "not-a-uuid"), ("owner_id", None),
    ("username", ""), ("username", " leading-space"), ("username", "x" * 121),
])
def test_invalid_clone_parameters_are_rejected_before_connect(
    diagnosis_corpus_driver, clone_arguments, field, value,
):
    engine = create_engine(TEST_URL)
    cannot_connect(engine)
    arguments = {**clone_arguments, field: value}
    try:
        with pytest.raises(ValueError):
            diagnosis_corpus_driver.clone_diagnosis_corpus(engine, **arguments)
    finally:
        engine.dispose()
    assert not clone_arguments["target_data_root"].exists()
    assert (clone_arguments["source_data_root"] / "keep.txt").read_bytes() == b"source operator material"


@pytest.mark.parametrize("url", [
    "postgresql+psycopg://research:research@127.0.0.1:15434/research",
    "postgresql+psycopg://research:research@127.0.0.1:55433/research_test",
    "postgresql+psycopg://research:research@remote.invalid:15434/research_test",
    "sqlite:///:memory:",
])
def test_clone_rejects_nonisolated_database_before_connect(diagnosis_corpus_driver, clone_arguments, url):
    engine = create_engine(url)
    cannot_connect(engine)
    try:
        with pytest.raises(ValueError):
            diagnosis_corpus_driver.clone_diagnosis_corpus(engine, **clone_arguments)
    finally:
        engine.dispose()
    assert not clone_arguments["target_data_root"].exists()


@pytest.mark.parametrize("relation", ["same", "target-inside-source", "source-inside-target", "missing-source"])
def test_clone_roots_must_exist_be_distinct_and_not_overlap(
    diagnosis_corpus_driver, clone_arguments, relation, tmp_path,
):
    source = clone_arguments["source_data_root"]
    arguments = deepcopy(clone_arguments)
    if relation == "same":
        arguments["target_data_root"] = source
    elif relation == "target-inside-source":
        arguments["target_data_root"] = source / "new"
    elif relation == "source-inside-target":
        arguments["target_data_root"] = tmp_path
    else:
        arguments["source_data_root"] = tmp_path / "missing-source"
    engine = create_engine(TEST_URL)
    cannot_connect(engine)
    try:
        with pytest.raises((ValueError, FileExistsError)):
            diagnosis_corpus_driver.clone_diagnosis_corpus(engine, **arguments)
    finally:
        engine.dispose()
    assert (source / "keep.txt").read_bytes() == b"source operator material"


def test_clone_refuses_existing_target_without_changing_operator_files(
    diagnosis_corpus_driver, clone_arguments,
):
    target = clone_arguments["target_data_root"]
    target.mkdir()
    marker = target / "keep.txt"
    marker.write_bytes(b"owned by operator")
    engine = create_engine(TEST_URL)
    cannot_connect(engine)
    try:
        with pytest.raises(FileExistsError):
            diagnosis_corpus_driver.clone_diagnosis_corpus(engine, **clone_arguments)
    finally:
        engine.dispose()
    assert marker.read_bytes() == b"owned by operator"
    assert list(target.iterdir()) == [marker]


@pytest.mark.parametrize("changed", ["fingerprint", "owner_id"])
def test_index_identity_drift_is_rejected_before_connect(
    diagnosis_corpus_driver, clone_arguments, changed,
):
    arguments = deepcopy(clone_arguments)
    arguments["expected_index"][changed] = "0" * 64 if changed == "fingerprint" else "other-owner"
    engine = create_engine(TEST_URL)
    cannot_connect(engine)
    try:
        with pytest.raises(ValueError):
            diagnosis_corpus_driver.clone_diagnosis_corpus(engine, **arguments)
    finally:
        engine.dispose()
    assert not clone_arguments["target_data_root"].exists()

