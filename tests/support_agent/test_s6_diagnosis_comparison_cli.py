"""Execution gates use synthetic declarations, never human review or live billing."""

import importlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def command(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("run_support_diagnosis_comparison")


def test_default_dry_run_does_not_read_configuration(command, monkeypatch, capsys):
    monkeypatch.setattr(command, "read", lambda *_: pytest.fail("dry-run must not read"))
    assert command.main([]) == 0
    assert json.loads(capsys.readouterr().out)["actual_model_calls"] is False


def test_experiment_identity_binds_both_replay_composer_routes(command, tmp_path):
    source = tmp_path / "review.json"
    source.write_text("{}", encoding="utf-8")
    reviewed = tmp_path / "reviewed.json"
    reviewed.write_text("{}", encoding="utf-8")
    cases = [{"case": {"id": "dev-diag-01"}}]
    packages = {"dev-diag-01": {"fingerprint": "p" * 64}}

    identity = command.experiment_identity(source.parent, reviewed, {"config": "fixture"}, cases, packages)

    assert set(identity["compose_routes"]) == {"fixed_workflow", "react"}
    assert all(route["route"] == "legacy_free_text" for route in identity["compose_routes"].values())
    assert len({route["system_sha256"] for route in identity["compose_routes"].values()}) == 1


async def test_unsigned_review_is_rejected_before_actual_config_or_output(command, monkeypatch, tmp_path):
    def reject(*_, **__):
        raise ValueError("human_review_required")

    monkeypatch.setattr(command, "load_reviewed", reject)
    monkeypatch.setattr(command, "read", lambda *_: pytest.fail("configuration loaded before review"))
    output = tmp_path / "never-created"
    with pytest.raises(ValueError, match="human_review_required"):
        await command.execute(SimpleNamespace(source_bundle=tmp_path, reviewed=tmp_path, split="dev", case_id=None, output=output))
    assert not output.exists()


def dev_fixture(command, tmp_path):
    cases = [{"case": {"id": f"{split}-diag-{i:02}", "split": split}} for split in ("dev", "holdout") for i in range(1, 13)]
    ids = [c["case"]["id"] for c in cases]
    identity = {"selected_case_ids": ids, "case_fingerprints": {v: v for v in ids},
                "package_fingerprints": {v: v for v in ids}, "configuration": {"fixture": "explicit synthetic test"}}
    conditions = deepcopy(identity)
    for key in ("selected_case_ids", "case_fingerprints", "package_fingerprints"):
        conditions[key] = ([v for v in ids if v.startswith("dev-")] if key == "selected_case_ids"
                           else {k: v for k, v in identity[key].items() if k.startswith("dev-")})
    result = {"schema_version": "support-diagnosis-raw-comparison-v1", "split": "dev", "conditions": conditions,
              "conditions_fingerprint": command.fingerprint(conditions), "actual_model_calls": True,
              "actual_mcp_transport_calls": 0, "formal_quality_evaluation": False,
              "rows": [{"case_id": v, "arm": arm, "status": "failed"} for v in conditions["selected_case_ids"]
                       for arm in ("fixed_workflow", "react")]}
    path = tmp_path / "result.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    (tmp_path / "answer-review.json").write_text("{}", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(json.dumps({name: command.sha(tmp_path / name)
        for name in ("result.json", "answer-review.json")}), encoding="utf-8")
    return cases, identity, result, path


def test_freeze_binds_complete_dev_run_and_keeps_failure_denominator(command, tmp_path):
    cases, identity, _, path = dev_fixture(command, tmp_path)
    assert command.validate_dev_result(path, identity, cases) == command.sha(path)


@pytest.mark.parametrize("change", ["subset", "duplicate", "config", "not_actual", "holdout"])
def test_partial_changed_or_nonactual_dev_cannot_freeze(command, tmp_path, change):
    cases, identity, result, path = dev_fixture(command, tmp_path)
    if change == "subset":
        result["rows"].pop()
    elif change == "duplicate":
        result["rows"][-1] = result["rows"][0]
    elif change == "config":
        result["conditions"]["configuration"] = {"changed": True}
    elif change == "not_actual":
        result["actual_model_calls"] = False
    else:
        result["split"] = "holdout"
    path.write_text(json.dumps(result), encoding="utf-8")
    with pytest.raises(ValueError):
        command.validate_dev_result(path, identity, cases)


def test_freeze_without_bound_dev_hash_is_rejected(command):
    identity = {"fixture": True}
    declaration = {"schema_version": "support-diagnosis-freeze-v1", "conditions": identity,
                   "fingerprint": command.fingerprint(identity)}
    with pytest.raises(ValueError, match="diagnosis_freeze_mismatch"):
        command.require_freeze(declaration, identity)


@pytest.mark.parametrize("change", ["no_manifest", "changed_result", "incomplete_bundle"])
def test_dev_freeze_requires_a_complete_unchanged_result_bundle(command, tmp_path, change):
    cases, identity, result, path = dev_fixture(command, tmp_path)
    if change == "no_manifest":
        (tmp_path / "manifest.json").unlink()
    elif change == "changed_result":
        result["rows"][0]["status"] = "completed"
        path.write_text(json.dumps(result), encoding="utf-8")
    else:
        (tmp_path / "manifest.json").write_text(json.dumps({"result.json": command.sha(path)}), encoding="utf-8")
    with pytest.raises((ValueError, OSError)):
        command.validate_dev_result(path, identity, cases)


def test_unsigned_workbook_stays_unsigned_and_unchanged(command, tmp_path):
    source = tmp_path
    cases = [{"case": {"id": str(i), "split": "dev", "category": "diagnosis" if i < 24 else "doc_qa",
                       "required_points": ["explicit synthetic test point"]}, "actual_runtime_packages": [],
              "review": {"human_reviewed": False}} for i in range(60)]
    command.write_new(source / "review.json", {"schema_version": "support-60-evidence-review-workbook-v1", "cases": cases})
    command.write_new(source / "manifest.json", {"review.json": command.sha(source / "review.json")})
    before = command.sha(source / "review.json")
    with pytest.raises(ValueError, match="human_review_required"):
        command.load_reviewed(source, source / "review.json", split="dev")
    assert command.sha(source / "review.json") == before


def test_bundle_manifest_cannot_reference_an_external_file(command, tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    external = tmp_path / "external.json"
    external.write_text("{}", encoding="utf-8")
    (bundle / "manifest.json").write_text(json.dumps({"../external.json": command.sha(external)}), encoding="utf-8")
    with pytest.raises(ValueError, match="source_bundle_manifest_incomplete"):
        command.load_reviewed(bundle, external)
