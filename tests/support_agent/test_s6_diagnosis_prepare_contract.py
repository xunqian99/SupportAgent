"""L6a diagnosis preparation contracts without external resources."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest


@pytest.fixture
def driver(monkeypatch):
    project = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(project / "live"))
    return importlib.import_module("support_diagnosis_prepare_check")


@pytest.fixture
def s6_root(driver, tmp_path, monkeypatch):
    root = tmp_path / "artifacts" / "support-agent" / "S6"
    root.mkdir(parents=True)
    monkeypatch.setattr(driver, "S6", root)
    return root


def prepared_receipt():
    owner = "11111111-1111-4111-8111-111111111111"
    counts = {"versions": 21, "chunks": 7596, "files": 42, "tables": 30}
    corpus, index = "a" * 64, "b" * 64
    schema = "b07l6a_" + "2" * 32
    return {
        "schema_version": "support-diagnosis-prepare-v1", "status": "prepared",
        "complete": True, "no_models": True, "owner_id": owner,
        "physical_instance_id": "pg-instance-b07l6a-222222222222",
        "source": {"owner_id": owner, "physical_instance_id": "pg-retained-source",
                   "corpus_snapshot_fingerprint": corpus,
                   "index_snapshot_fingerprint": index,
                   "counts": {"versions": 21, "chunks": 7596, "files": 42}},
        "target": {"owner_id": owner, "physical_instance_id": "pg-instance-b07l6a-222222222222",
                   "schema": schema, "corpus_snapshot_fingerprint": corpus,
                   "index_snapshot_fingerprint": index, "counts": deepcopy(counts)},
        "checkpoint": {"schema_version": "support-diagnosis-checkpoint-v1",
                        "schema": schema, "table_count": 30},
        "counts": counts,
    }


def test_valid_prepared_receipt_is_accepted_without_mutation(driver):
    value = prepared_receipt()
    before = deepcopy(value)
    assert driver.check_prepared(value) is None
    assert value == before


@pytest.mark.parametrize("field", ["status", "complete", "no_models"])
def test_bad_completion_flags_are_rejected(driver, field):
    value = prepared_receipt()
    value[field] = {"status": "running", "complete": False, "no_models": False}[field]
    with pytest.raises(ValueError):
        driver.check_prepared(value)


@pytest.mark.parametrize("field", ["corpus_snapshot_fingerprint", "index_snapshot_fingerprint"])
def test_source_and_target_share_frozen_corpus_and_index(driver, field):
    value = prepared_receipt()
    value["target"][field] = "c" * 64
    with pytest.raises(ValueError):
        driver.check_prepared(value)


def test_owner_and_physical_instance_are_distinct_boundaries(driver):
    value = prepared_receipt()
    value["target"]["owner_id"] = "99999999-9999-4999-8999-999999999999"
    with pytest.raises(ValueError):
        driver.check_prepared(value)
    value = prepared_receipt()
    value["physical_instance_id"] = value["owner_id"]
    value["target"]["physical_instance_id"] = value["owner_id"]
    with pytest.raises(ValueError):
        driver.check_prepared(value)


def test_checkpoint_must_be_new_schema_and_bound_to_target(driver):
    value = prepared_receipt()
    value["checkpoint"]["schema_version"] = "support-agent-checkpoint-v1"
    with pytest.raises(ValueError):
        driver.check_prepared(value)
    value = prepared_receipt()
    value["checkpoint"]["schema"] = "other_schema"
    with pytest.raises(ValueError):
        driver.check_prepared(value)


@pytest.mark.parametrize("name", ["versions", "chunks", "files", "tables"])
def test_prepared_counts_match_declared_target(name, driver):
    value = prepared_receipt()
    value["target"]["counts"][name] += 1
    with pytest.raises(ValueError):
        driver.check_prepared(value)
    value = prepared_receipt()
    value["counts"][name] -= 1
    with pytest.raises(ValueError):
        driver.check_prepared(value)


@pytest.mark.parametrize("kind", ["root", "outside", "existing", "missing-parent"])
def test_output_guard_requires_fresh_direct_s6_child(driver, s6_root, kind):
    historical = s6_root / "historical"
    historical.mkdir()
    (historical / "keep.txt").write_bytes(b"operator evidence")
    requested = {"root": s6_root, "outside": s6_root.parent / "outside",
                 "existing": s6_root / "existing", "missing-parent": s6_root / "missing" / "child"}[kind]
    if kind == "existing":
        requested.mkdir()
    with pytest.raises((ValueError, FileExistsError)):
        driver.guard_output_directory(requested)
    assert (historical / "keep.txt").read_bytes() == b"operator evidence"


def test_default_dry_run_is_stdlib_only_and_creates_no_resources(driver, tmp_path):
    code = f"""
import builtins, json, runpy, sys
original = builtins.__import__
forbidden = {{'techresearch', 'sqlalchemy', 'psycopg', 'httpx', 'langchain', 'langchain_openai', 'docker'}}
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in forbidden:
        raise RuntimeError('dry_run_imported_resource_module')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
sys.argv = ['support_diagnosis_prepare_check.py']
runpy.run_path({str(Path(driver.__file__).resolve())!r}, run_name='__main__')
"""
    process = subprocess.run([sys.executable, "-"], input=code, cwd=tmp_path,
                             capture_output=True, text=True, encoding="utf-8", timeout=15, check=False)
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout)
    assert result["status"] == "dry_run_no_resources_created"
    assert result["actual_model_calls"] is False and result["resources_created"] is False
    assert result["formal_quality_evaluation"] is False
    assert result["human_review_performed"] is False and result["gold_selected"] is False
    assert list(tmp_path.iterdir()) == []


def test_explicit_execute_dispatches_output_without_implicit_resources(driver, monkeypatch, tmp_path):
    requested = tmp_path / "new-diagnosis"
    calls = []
    monkeypatch.setattr(driver, "execute", lambda output: calls.append(output) or 7)
    assert driver.main(["--execute", "--output", str(requested)]) == 7
    assert calls == [requested]


def test_explicit_execute_requires_output_before_resource_entry(driver, monkeypatch):
    monkeypatch.setattr(driver, "execute", lambda output: pytest.fail("resource entry"))
    with pytest.raises(SystemExit) as result:
        driver.main(["--execute"])
    assert result.value.code == 2

