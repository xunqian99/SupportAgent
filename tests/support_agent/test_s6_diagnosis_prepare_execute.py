"""Controlled execute routes for L6a preparation; no real DB/model/Docker.

Temporary paths and explicit adapter doubles exercise the real execute body.
The declaration validator and clone are independent seams tested elsewhere;
their use here never authenticates a human review or a live lab instance.
"""

from __future__ import annotations

import importlib
import json
import sys
from copy import deepcopy
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import sqlalchemy
import sqlalchemy.orm

from techresearch.storage import Base
from techresearch.support import experiment_config_v2, index_snapshot

OWNER = "11111111-1111-4111-8111-111111111111"
SOURCE_SCHEMA = "b07l4d_" + "1" * 32


@pytest.fixture
def route(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    driver = importlib.import_module("support_diagnosis_prepare_check")
    facts = importlib.import_module("support_runtime_config_v2_check")
    helper = importlib.import_module("support_diagnosis_corpus")
    root = tmp_path / "project"
    s6 = root / "artifacts" / "support-agent" / "S6"
    s6.mkdir(parents=True)
    source_root = root / "retained-sources"
    source_root.mkdir()
    ownership = {
        "database": "research_test", "port": 15434, "schema": SOURCE_SCHEMA,
        "owner_id": OWNER, "username": "controlled-diagnosis-owner", "data_root": str(source_root),
    }
    versions = [f"controlled-version-{number:02d}" for number in range(21)]
    expected = {
        "owner_id": OWNER, "version_ids": versions,
        "fingerprint": "b" * 64, "corpus_snapshot_fingerprint": "a" * 64,
        "embedding_profile": {"model": "controlled-embedding", "dimensions": 1024,
                              "profile_version": "controlled-profile"},
        "versions": [{"version_id": version, "chunk_count": 361 + (number < 15)}
                     for number, version in enumerate(versions)],
    }
    source_tree = {f"controlled-file-{number:02d}.bin": {
        "sha256": "c" * 64, "byte_size": number + 1, "mtime_ns": number + 100,
    } for number in range(42)}
    sources = {"src/controlled.py": "d" * 64}
    declared = {"schema_version": "support-retrieval-experiment-config-v2",
                "base_config": {"owner_id": OWNER,
                                "corpus": {"index_snapshot": expected},
                                "implementation": {"source_sha256": sources}}, "runtime": {}}
    table_names = list(Base.metadata.tables)
    assert len(table_names) == 26
    database_state = {"database": "research_test", "schema": SOURCE_SCHEMA,
                      "owner_id": OWNER, "index_snapshot": deepcopy(expected),
                      "corpus_snapshot_fingerprint": expected["corpus_snapshot_fingerprint"],
                      "table_digests": {name: {"rows": 0, "sha256": "e" * 64} for name in table_names}}
    state = SimpleNamespace(
        driver=driver, facts=facts, root=root, s6=s6, source_root=source_root,
        output=s6 / "new-prepare", ownership=ownership, expected=expected, declared=declared,
        source_tree=source_tree, database_state=database_state, sources=sources,
        engines=[], calls=[], clone_error=None, checkpoint_error=None, target_error=None,
        target_table_count=30, source_drift=False, tree_drift=False, inputs_drift=False,
        source_hash_drift=False, cloned=False, saver_exits=0, clone_arguments=None,
    )
    monkeypatch.setattr(driver, "ROOT", root)
    monkeypatch.setattr(driver, "S6", s6)
    monkeypatch.setattr(facts, "ROOT", root)
    monkeypatch.setattr(facts, "OWNERSHIP", s6 / "retained" / "ownership.json")
    monkeypatch.setattr(facts, "CANDIDATES", root / "candidates.jsonl")
    monkeypatch.setattr(facts, "UNSIGNED_PACKET", root / "unsigned-packet.json")

    def read_json(path):
        path = Path(path)
        state.calls.append(("read_json", path.name))
        if path == facts.OWNERSHIP:
            return deepcopy(ownership)
        if path.name == "config.json":
            return deepcopy(declared)
        pytest.fail("Controlled preparation read an unexpected input")

    def validate(value):
        state.calls.append(("validate_config", None))
        assert value == declared
        return deepcopy(value)

    def tree_inventory(path):
        path = Path(path)
        state.calls.append(("tree", "source" if path == source_root else "target"))
        value = deepcopy(source_tree)
        if path == source_root and state.cloned and state.tree_drift:
            value[next(iter(value))]["sha256"] = "f" * 64
        return value

    def capture(*args):
        state.calls.append(("capture_source", None))
        value = deepcopy(database_state)
        if state.cloned and state.source_drift:
            value["table_digests"][table_names[0]]["sha256"] = "f" * 64
        return value

    def file_identity(path):
        state.calls.append(("input_identity", Path(path).name))
        return {"sha256": "f" * 64 if state.cloned and state.inputs_drift else "9" * 64,
                "byte_size": 20, "mtime_ns": 100}

    def source_hashes():
        state.calls.append(("source_hashes", None))
        return {key: "f" * 64 for key in sources} if state.cloned and state.source_hash_drift else deepcopy(sources)

    class Engine:
        def __init__(self, url):
            self.url = url
            self.disposed = 0
            self.pool = SimpleNamespace(checkedout=lambda: 0)

        def dispose(self):
            self.disposed += 1

    def create_engine(url, **kwargs):
        state.calls.append(("create_engine", url))
        value = Engine(url)
        state.engines.append(value)
        return value

    class SnapshotService:
        def __init__(self, sessions, data_root, *, profile):
            self.data_root = Path(data_root)
            assert profile == expected["embedding_profile"]

        def capture_bundle(self, owner_id, version_ids):
            state.calls.append(("capture_target", None))
            assert owner_id == OWNER and version_ids == versions
            if state.target_error is not None:
                raise state.target_error
            return {"snapshot": {"fingerprint": expected["corpus_snapshot_fingerprint"]},
                    "index_snapshot": deepcopy(expected)}

    def clone(engine, **arguments):
        state.calls.append(("clone", None))
        state.cloned = True
        state.clone_arguments = deepcopy(arguments)
        if state.clone_error is not None:
            raise state.clone_error
        Path(arguments["target_data_root"]).mkdir()
        return {"schema": arguments["target_schema"], "owner_id": OWNER,
                "username": ownership["username"], "version_ids": list(versions),
                "corpus_snapshot_fingerprint": expected["corpus_snapshot_fingerprint"],
                "index_snapshot_fingerprint": expected["fingerprint"],
                "versions": 21, "chunks": 7596, "files": 42, "tables": 26,
                "jobs": 0, "outbox": 0}

    class SaverContext:
        def __enter__(self):
            return self

        def setup(self):
            state.calls.append(("checkpoint_setup", None))
            if state.checkpoint_error is not None:
                raise state.checkpoint_error

        def __exit__(self, *args):
            state.saver_exits += 1

    class Saver:
        @classmethod
        def from_conn_string(cls, connection):
            state.calls.append(("checkpoint_connection", connection))
            return SaverContext()

    checkpoint_module = ModuleType("langgraph.checkpoint.postgres")
    checkpoint_module.PostgresSaver = Saver
    clone_module = ModuleType("techresearch.support.diagnosis_corpus")
    clone_module.clone_diagnosis_corpus = clone
    monkeypatch.setitem(sys.modules, "langgraph.checkpoint.postgres", checkpoint_module)
    monkeypatch.setitem(sys.modules, "techresearch.support.diagnosis_corpus", clone_module)
    monkeypatch.setattr(helper, "clone_diagnosis_corpus", clone)
    monkeypatch.setattr(facts, "read_json", read_json)
    monkeypatch.setattr(facts, "capture_database", capture)
    monkeypatch.setattr(facts, "tree_inventory", tree_inventory)
    monkeypatch.setattr(facts, "file_identity", file_identity)
    monkeypatch.setattr(facts, "source_hashes", source_hashes)
    monkeypatch.setattr(sqlalchemy, "create_engine", create_engine)
    monkeypatch.setattr(sqlalchemy.orm, "sessionmaker", lambda engine, **kwargs: SimpleNamespace(kw={"bind": engine}))
    monkeypatch.setattr(sqlalchemy, "inspect", lambda engine: SimpleNamespace(
        get_table_names=lambda **kwargs: table_names + ["checkpoint_migrations", "checkpoint_blobs", "checkpoint_writes", "checkpoints"]
        if state.target_table_count == 30 else ["controlled_table"] * state.target_table_count,
    ))
    monkeypatch.setattr(index_snapshot, "SupportIndexSnapshotService", SnapshotService)
    monkeypatch.setattr(experiment_config_v2, "validate_bound_runtime_config", validate)
    return state


def receipt(route):
    return json.loads((route.output / "acceptance.json").read_text(encoding="utf-8"))


def test_prepare_calls_final_validator_and_writes_explicit_postgres_ownership(route, monkeypatch):
    calls = []
    validate = route.driver.check_prepared

    def checked(value):
        calls.append(deepcopy(value))
        return validate(value)

    monkeypatch.setattr(route.driver, "check_prepared", checked)
    assert route.driver.execute(route.output) == 0
    assert len(calls) == 1 and calls[0]["status"] == "prepared"
    value = receipt(route)
    ownership_path = route.output / "ownership.json"
    assert ownership_path.is_file(), "Next diagnosis must use explicit retained scope metadata"
    saved = json.loads(ownership_path.read_text(encoding="utf-8"))
    assert saved["database"] == "research_test" and saved["port"] == 15434
    assert saved["owner_id"] == OWNER and saved["username"] == route.ownership["username"]
    assert saved["schema"] == value["target"]["schema"] == value["checkpoint"]["schema"]
    assert saved["checkpoint_schema"] == saved["schema"]
    assert Path(saved["data_root"]) == route.output / "sources"
    assert saved["scope_kind"] == "postgresql_schema" and saved["lab_instance_id"] is None
    assert saved.get("physical_instance_id") != saved.get("lab_instance_id")
    assert all(engine.disposed == 1 for engine in route.engines)


def test_preparation_can_bind_an_explicit_current_config_without_reading_old_default(route, monkeypatch):
    chosen = route.s6 / "current-source-config" / "config.json"
    read = route.facts.read_json
    selected = []

    def capture(path):
        if Path(path).name == "config.json":
            selected.append(Path(path))
        return read(path)

    monkeypatch.setattr(route.facts, "read_json", capture)
    assert route.driver.execute(route.output, config_path=chosen) == 0
    assert selected == [chosen]
    assert receipt(route)["preservation"]["inputs_unchanged"] is True


@pytest.mark.parametrize("field,value", [
    ("database", "research"), ("port", 55433), ("port", True),
    ("schema", "public"), ("owner_id", "99999999-9999-4999-8999-999999999999"),
])
def test_bad_retained_identity_fails_before_any_database_connection(route, field, value):
    route.ownership[field] = value
    assert route.driver.execute(route.output) == 1
    assert route.engines == [] and not route.cloned
    assert receipt(route)["status"] == "failed"


def test_source_root_outside_project_is_rejected_before_database_connection(route, tmp_path):
    outside = tmp_path / "outside-corpus"
    outside.mkdir()
    route.ownership["data_root"] = str(outside)
    assert route.driver.execute(route.output) == 1
    assert route.engines == [] and not route.cloned
    assert list(outside.iterdir()) == []


def test_inconsistent_expected_index_owner_is_rejected_before_database_connection(route):
    route.expected["owner_id"] = "99999999-9999-4999-8999-999999999999"
    assert route.driver.execute(route.output) == 1
    assert route.engines == [] and not route.cloned


@pytest.mark.parametrize("kind", ["versions", "chunks", "source-tables", "source-files"])
def test_unexpected_source_counts_fail_before_clone(route, kind):
    if kind == "versions":
        route.expected["version_ids"].pop()
    elif kind == "chunks":
        route.expected["versions"][0]["chunk_count"] -= 1
    elif kind == "source-tables":
        route.database_state["table_digests"].popitem()
    else:
        route.source_tree.popitem()
    assert route.driver.execute(route.output) == 1
    assert not route.cloned
    assert all(engine.disposed == 1 for engine in route.engines)


def test_clone_failure_still_checks_source_database_files_inputs_and_source_hashes(route):
    private = "postgresql://private-user:private-password@private-host"
    route.clone_error = RuntimeError(private)
    assert route.driver.execute(route.output) == 1
    value = receipt(route)
    preservation = value["preservation"]
    assert sum(name == "capture_source" for name, _ in route.calls) >= 2
    assert preservation["database_unchanged"] is True
    assert preservation["corpus_files_unchanged"] is True
    assert preservation["inputs_unchanged"] is True
    assert preservation["source_files_unchanged"] is True
    assert private not in json.dumps(value)
    assert all(engine.disposed == 1 for engine in route.engines)


@pytest.mark.parametrize("kind", ["database", "files", "inputs", "source-hashes"])
def test_failure_path_records_observed_source_drift_instead_of_silent_success(route, kind):
    route.clone_error = RuntimeError("controlled clone failure")
    setattr(route, {"database": "source_drift", "files": "tree_drift", "inputs": "inputs_drift",
                    "source-hashes": "source_hash_drift"}[kind], True)
    assert route.driver.execute(route.output) == 1
    value = receipt(route)
    field = {"database": "database_unchanged", "files": "corpus_files_unchanged",
             "inputs": "inputs_unchanged", "source-hashes": "source_files_unchanged"}[kind]
    assert value["status"] == "failed" and value["complete"] is False
    assert value["preservation"][field] is False


def test_checkpoint_setup_failure_closes_saver_and_rechecks_retained_source(route):
    route.checkpoint_error = RuntimeError("controlled checkpoint setup failure")
    assert route.driver.execute(route.output) == 1
    assert route.saver_exits == 1
    assert sum(name == "capture_source" for name, _ in route.calls) >= 2
    assert receipt(route)["preservation"]["database_unchanged"] is True
    assert all(engine.disposed == 1 for engine in route.engines)


def test_target_capture_failure_disposes_both_engines_and_retains_safe_receipt(route):
    route.target_error = RuntimeError("private target database failure")
    assert route.driver.execute(route.output) == 1
    assert len(route.engines) == 2 and all(engine.disposed == 1 for engine in route.engines)
    assert receipt(route)["status"] == "failed"
    assert sum(name == "capture_source" for name, _ in route.calls) >= 2


def test_final_receipt_validation_failure_cannot_be_published_as_prepared(route, monkeypatch):
    def reject(value):
        raise ValueError("controlled receipt validation failure")

    monkeypatch.setattr(route.driver, "check_prepared", reject)
    assert route.driver.execute(route.output) == 1
    assert receipt(route)["status"] == "failed" and receipt(route)["complete"] is False
    assert not (route.output / "ownership.json").exists()


def test_receipt_publication_error_is_safe_at_cli_boundary_after_resource_disposal(route, monkeypatch, capsys):
    private = "private-user:private-password@private-host"
    real_open = Path.open

    def open_path(path, *args, **kwargs):
        if path == route.output / "acceptance.json":
            raise OSError(private)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    assert route.driver.main(["--execute", "--output", str(route.output)]) == 1
    output = capsys.readouterr()
    assert private not in output.out + output.err
    assert all(engine.disposed == 1 for engine in route.engines)
