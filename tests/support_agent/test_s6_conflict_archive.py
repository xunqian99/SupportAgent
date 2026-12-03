"""Archive adapters retain input provenance without choosing an answer key."""

import hashlib
import importlib
import json
from copy import deepcopy
from pathlib import Path

import pytest


@pytest.fixture
def archive(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("prepare_support_conflict_index")


def saved_inputs():
    version = {"uri": "fixture://same-original-address", "source_id": "source", "source_version_id": "version",
               "sha256": hashlib.sha256(b"explicit synthetic fixture").hexdigest(),
               "saved_at": "2026-11-30T00:00:00Z", "source_kind": "self_authored_evaluation_fixture",
               "body": "explicit synthetic fixture", "ai_note": "PRIVATE_EXPECTED_CONCLUSION"}
    return {"cases": {
        "dev-gap-05": {"versions": [deepcopy(version), deepcopy(version)]},
        "holdout-gap-05": {"versions": [deepcopy(version), deepcopy(version)],
            "report": {"origin": "intentionally_constructed_evaluation_report_no_model", "body": "synthetic mismatch"}},
        "dev-gap-06": {"runtime": {"tool_name": "get_worker_status", "observed_at": "2026-11-30T00:00:00Z"}, "package_id": "fixture-package"},
        "holdout-gap-04": {"observations": [{"observed_at": "first"}, {"observed_at": "second"}]},
        "holdout-gap-06": {"run": {"id": "fixture-run", "status": "partial", "PRIVATE_STATE": "PRIVATE_EXPECTED_CONCLUSION"},
            "draft": {"content": "explicit synthetic draft", "status": "partial", "run_id": "fixture-run"}, "source_sha256": "a" * 64}}}


def test_archived_payload_has_original_identity_and_no_review_conclusions(archive):
    inputs = saved_inputs()
    before = deepcopy(inputs)
    rows = archive.archive_payloads(inputs)
    assert len(rows) == 10 and len({r["alias"] for r in rows}) == 10
    assert rows[0]["payload"]["uri"] == rows[1]["payload"]["uri"]
    assert "PRIVATE_EXPECTED_CONCLUSION" not in json.dumps(rows) and inputs == before
    run = next(r for r in rows if r["alias"] == "archive-interrupted-run")
    assert run["payload"]["record"]["status"] == "partial"


def test_changed_raw_version_cannot_enter_archive(archive):
    inputs = saved_inputs()
    inputs["cases"]["dev-gap-05"]["versions"][0]["body"] = "changed"
    with pytest.raises(ValueError, match="fixture_version_hash_mismatch"):
        archive.archive_payloads(inputs)


def test_prepared_archive_uses_distinct_storage_uris_and_explicit_original_metadata(archive, tmp_path):
    from techresearch.support.local_corpus import prepare_local_manifest

    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    output.mkdir()
    archive.write(source / "conflicts.json", saved_inputs())
    archive.write(source / "manifest.json", {"conflicts.json": archive.digest(source / "conflicts.json")})
    manifest, _ = archive.prepare_files(output, source)
    prepared = prepare_local_manifest(manifest, output / "archived-inputs", archive.ROOT)
    assert len(prepared.originals) == 10 and len({s["uri"] for s in manifest["sources"]}) == 10
    assert all("不是官方说明、生产配置、当前运行采样或新模型输出" in raw.decode() for raw in prepared.originals)


def test_prefetch_sources_bind_even_when_not_existing_reference_aliases(archive):
    aliases = {"mappings": [{"reference_alias": "supportlab-observation-policy", "targets": []}]}
    records = [{"fingerprint": "fixture-official", "sources": [{"alias": "celery-configuration"}, {"alias": "celery-optimizing"}]}]
    extended = archive.extend_policy_alias(aliases, records, {"fingerprint": "fixture-import"}, [{"alias": "fixture-archive"}])
    targets = extended["mappings"][0]["targets"]
    assert {r["source_alias"] for r in targets} == {"celery-configuration", "celery-optimizing", "fixture-archive"}
    assert aliases["mappings"][0]["targets"] == []


def test_default_dry_run_never_reads_configuration_or_evidence(archive, monkeypatch, capsys):
    monkeypatch.setattr(archive, "read", lambda *_: pytest.fail("dry-run read"))
    assert archive.main([]) == 0 and json.loads(capsys.readouterr().out)["actual_model_calls"] is False


def test_workbook_archive_candidates_keep_exact_codepoint_ranges_without_gold(archive):
    workbook = importlib.import_module("prepare_support_evidence_bundle")
    body = "归档🧪原文"
    version = {"title": "explicit synthetic archive", "source_id": "source", "artifacts": {"parsed": {"id": "parsed"}},
               "body": body, "chunks": [{"id": "chunk", "start": 2, "end": len(body), "text": body[2:]}]}
    before = deepcopy(version)
    refs = workbook.archive_references("case", {"version": version}, {"case": ["version"]})
    assert len(refs) == 1 and refs[0]["quote"] == "🧪原文" and refs[0]["start"] == 2
    assert refs[0]["origin"].endswith("candidate_not_gold") and version == before


def test_only_past_public_mcp_samples_enter_comparison_history(archive):
    workbook = importlib.import_module("prepare_support_evidence_bundle")
    packages = [{"phase": phase, "package": {"package_id": phase, "fingerprint": phase + "-hash", "environment_id": "fixture-env",
        "started_at": "2026-11-30T00:00:00+00:00", "finished_at": f"2026-11-30T00:00:0{i+1}+00:00",
        "observations": [{"kind": "tool", "observation_id": phase + "-observation", "tool_name": "get_worker_status",
                           "arguments": {"environment_id": "fixture-env"}, "result": {"reachable": i != 0},
                           "observed_at": f"2026-11-30T00:00:0{i}+00:00", "captured_at": f"2026-11-30T00:00:0{i}+00:00"}], "private_controller_root_cause": "PRIVATE"}}
        for i, phase in enumerate(("earlier", "chosen", "future"))]
    history = workbook.public_package_history(packages, "chosen")
    assert len(history) == 1 and history[0]["package_id"] == "earlier"
    assert history[0]["observations"][0]["result"] == {"reachable": False}
    assert "PRIVATE" not in json.dumps(history)


def test_recovery_http_attachment_filters_out_private_database_rows(archive):
    workbook = importlib.import_module("prepare_support_evidence_bundle")
    public = workbook.public_provided_evidence({"http_status": 200, "http_body": {"id": "fixture-task", "status": "completed",
        "result": {"actual": "business result"}, "input_text": "unneeded"}, "pg_row": {"id": "PRIVATE"}, "worker_stopped": True})
    assert public["recorded_http_response"]["body"] == {"id": "fixture-task", "status": "completed"}
    assert "PRIVATE" not in json.dumps(public) and "worker_stopped" not in json.dumps(public)


def test_original_task_empty_result_and_actual_celery_error_survive_recovery_attachment(archive):
    workbook = importlib.import_module("prepare_support_evidence_bundle")
    public = workbook.public_provided_evidence({
        "original_api_read": {"status": 200, "body": {"id": "old", "status": "running", "result": None}},
        "original_celery_result": {"task_id": "old", "state": "FAILURE", "error_type": "TimeLimitExceeded", "backend_db": 1,
                                   "private_controller_setup": "PRIVATE"}})
    assert public["recorded_original_http_query"]["recorded_http_response"]["body"]["result"] is None
    assert public["recorded_original_celery_query"]["error_type"] == "TimeLimitExceeded"
    assert "PRIVATE" not in json.dumps(public)


@pytest.mark.parametrize("change", [None, "missing_manifest_binding", "stop_forwarded", "incomplete_content"])
def test_complete_looking_draft_archive_requires_its_actual_transport_receipt(archive, tmp_path, change):
    module = importlib.import_module("prepare_support_complete_draft_archive")
    files = {
        "acceptance.json": {"status": "passed_actual_complete_content_transport_cut"},
        "conflict-input.json": {"run": {"status": "partial"}, "draft": {"status": "partial", "content": "fixture complete sentence."}},
        "transport.json": {"forwarded_content": "fixture complete sentence.", "stop_observed": True,
                           "stop_forwarded": False, "tcp_aborted": True, "terminal_frame_has_content": False}}
    if change == "stop_forwarded":
        files["transport.json"]["stop_forwarded"] = True
    elif change == "incomplete_content":
        files["transport.json"]["terminal_frame_has_content"] = True
    for name, value in files.items():
        archive.write(tmp_path / name, value)
    manifest = {name: archive.digest(tmp_path / name) for name in files}
    if change == "missing_manifest_binding":
        manifest.pop("transport.json")
    archive.write(tmp_path / "manifest.json", manifest)
    if change:
        with pytest.raises(ValueError):
            module.cut_payloads(tmp_path)
    else:
        assert len(module.cut_payloads(tmp_path)) == 3
