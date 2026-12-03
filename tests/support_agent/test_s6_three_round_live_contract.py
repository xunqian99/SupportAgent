"""Three-round live entry contracts; never model, DB, Docker or live history.

Neutral guard/execute entry failures are infrastructure scaffolding evidence,
not independently observed business reds. Root runs the tests and then adds
the opt-in execution path after its behavioral contracts are written.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

IMAGE = "sha256:" + "a" * 64


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return importlib.import_module("support_bailian_three_round_check")


@pytest.fixture
def s6_root(driver, tmp_path, monkeypatch):
    root = tmp_path / "artifacts" / "support-agent" / "S6"
    root.mkdir(parents=True)
    monkeypatch.setattr(driver, "S6", root)
    return root


def test_initial_smoke_receipt_does_not_claim_execution_or_quality(driver):
    value = driver.initial_receipt()
    assert value["schema_version"] == "support-bailian-three-round-live-v1"
    assert value["status"] == "not_run"
    assert value["actual_model_calls"] is False and value["resources_created"] is False
    assert value["human_review_performed"] is False
    assert value["formal_quality_evaluation"] is False and value["gold_selected"] is False
    assert value["actual_broker_dispatch"] is False
    changed = driver.initial_receipt()
    changed["actual_model_calls"] = True
    assert driver.initial_receipt()["actual_model_calls"] is False


def test_default_dry_run_imports_no_resource_or_local_execution_modules(driver, tmp_path):
    code = f"""
import builtins, runpy, sys
original = builtins.__import__
forbidden = {{'techresearch', 'sqlalchemy', 'psycopg', 'httpx', 'langchain', 'langchain_openai', 'docker',
              'support_diagnosis_lab', 'support_diagnosis_lab_check', 'support_runtime_config_v2_check',
              'support_bailian_recording', 'support_three_round_assertions'}}
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in forbidden:
        raise RuntimeError('dry_run_loaded_execution_dependencies')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
sys.argv = ['support_bailian_three_round_check.py', '--prepared', 'absent-owned.json',
            '--image', 'absent-image', '--output', 'must-not-exist']
runpy.run_path({str(Path(driver.__file__).resolve())!r}, run_name='__main__')
"""
    process = subprocess.run([sys.executable, "-"], input=code, cwd=tmp_path,
                             capture_output=True, text=True, encoding="utf-8", timeout=15, check=False)
    assert process.returncode == 0, process.stderr
    value = json.loads(process.stdout)
    assert value["status"] == "dry_run_no_resources_created"
    assert value["actual_model_calls"] is False and value["resources_created"] is False
    assert value["human_review_performed"] is False and value["formal_quality_evaluation"] is False
    assert value["gold_selected"] is False and value["actual_broker_dispatch"] is False
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("arguments", [
    ["--execute"],
    ["--execute", "--prepared", "owned.json", "--image", IMAGE],
    ["--execute", "--prepared", "owned.json", "--output", "fresh"],
    ["--execute", "--image", IMAGE, "--output", "fresh"],
])
def test_execute_requires_explicit_prepared_image_output_before_resource_entry(driver, monkeypatch, arguments):
    monkeypatch.setattr(driver, "execute", lambda *args: pytest.fail("resource entry"))
    with pytest.raises(SystemExit) as result:
        driver.main(arguments)
    assert result.value.code == 2


@pytest.mark.parametrize("image", ["latest", "support-agent:local", "sha256:abc", "a" * 64,
                                   "sha256:" + "A" * 64])
def test_execute_rejects_mutable_or_incomplete_image_id_before_resource_entry(driver, monkeypatch, image):
    monkeypatch.setattr(driver, "execute", lambda *args: pytest.fail("resource entry"))
    with pytest.raises(SystemExit) as result:
        driver.main(["--execute", "--prepared", "owned.json", "--image", image, "--output", "fresh"])
    assert result.value.code == 2


def test_explicit_execute_dispatches_paths_full_image_and_exit_status(driver, monkeypatch):
    calls = []

    def planned(prepared, image, output):
        calls.append((prepared, image, output))
        return 7

    monkeypatch.setattr(driver, "execute", planned)
    assert driver.main(["--execute", "--prepared", "owned.json", "--image", IMAGE,
                        "--output", "fresh"]) == 7
    assert calls == [(Path("owned.json"), IMAGE, Path("fresh"))]


def test_new_configuration_can_be_supplied_without_rewriting_historical_config(driver, monkeypatch):
    calls = []
    monkeypatch.setattr(driver, "execute", lambda *args: calls.append(args) or 0)
    assert driver.main(["--execute", "--prepared", "owned.json", "--image", IMAGE,
                        "--config", "new/config.json", "--output", "fresh"]) == 0
    assert calls == [(Path("owned.json"), IMAGE, Path("fresh"), Path("new/config.json"))]


@pytest.mark.parametrize("key", ["", None])
def test_missing_model_key_stops_before_output_database_or_docker_factory(driver, monkeypatch, tmp_path, capsys, key):
    import sqlalchemy

    from techresearch import config

    calls = []

    def no_resource(*args, **kwargs):
        calls.append("resource")
        pytest.fail("Missing model credentials must stop before resource construction")

    lab = ModuleType("support_diagnosis_lab")
    lab.make_diagnosis_lab = no_resource
    monkeypatch.setitem(sys.modules, "support_diagnosis_lab", lab)
    monkeypatch.setattr(config, "settings", lambda: SimpleNamespace(dashscope_api_key=key))
    monkeypatch.setattr(sqlalchemy, "create_engine", no_resource)
    monkeypatch.setattr(driver, "guard_output_directory", no_resource)
    requested = tmp_path / "no-resources"
    assert driver.execute(tmp_path / "unread-owned.json", IMAGE, requested) == 2
    assert calls == [] and not requested.exists()
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "blocked_configuration"
    assert output["actual_model_calls"] is False and output["resources_created"] is False


def test_guard_creates_one_fresh_direct_s6_child(driver, s6_root):
    requested = s6_root / "new-three-round"
    assert driver.guard_output_directory(requested) == requested.resolve()
    assert requested.is_dir() and list(requested.iterdir()) == []


@pytest.mark.parametrize("kind", ["directory", "file"])
def test_existing_output_is_never_overwritten(driver, s6_root, kind):
    requested = s6_root / "operator-owned"
    marker = requested
    if kind == "directory":
        requested.mkdir()
        marker = requested / "keep.txt"
    marker.write_bytes(b"historical operator evidence")
    with pytest.raises(FileExistsError):
        driver.guard_output_directory(requested)
    assert marker.read_bytes() == b"historical operator evidence"


@pytest.mark.parametrize("kind", ["root", "outside", "historical-child", "missing-parent"])
def test_output_guard_rejects_nondirect_or_missing_parent_scope(driver, s6_root, kind):
    historical = s6_root / "historical"
    historical.mkdir()
    (historical / "keep.txt").write_bytes(b"saved evidence")
    target = {"root": s6_root, "outside": s6_root.parent / "outside",
              "historical-child": historical / "new", "missing-parent": s6_root / "missing" / "child"}[kind]
    with pytest.raises((ValueError, FileExistsError)):
        driver.guard_output_directory(target)
    assert (historical / "keep.txt").read_bytes() == b"saved evidence"

