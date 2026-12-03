"""L5b CLI routing tests: current Support configuration only.

The tests use an in-memory bundle/collector double. They must never construct a
legacy Library/ResearchGraph, call a provider, or connect to PostgreSQL.
"""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from techresearch import cli

from .experiment_config_fixture import full_config

OWNER = "fixture-runtime-owner"


@pytest.fixture
def runtime_command(tmp_path, monkeypatch):
    output = tmp_path / "runtime-config.json"
    data_root = tmp_path / "support-data"
    data_root.mkdir()
    settings_calls = []
    collector_calls = []
    config = SimpleNamespace(
        dashscope_api_key="",
        embedding_model="fixture-embedding",
        embedding_dimensions=1024,
        chat_model="fixture-chat",
        rerank_model="fixture-rerank",
        model_base_url="https://fixture.invalid/v1",
        rerank_url="https://fixture.invalid/rerank",
    )
    sessions = object()

    def fake_settings():
        settings_calls.append("settings")
        return config

    def fake_sessions(selected):
        assert selected is config
        settings_calls.append("sessions")
        return sessions

    def fake_owner(selected, username):
        assert selected is sessions and username == "fixture-user"
        settings_calls.append("owner")
        return OWNER

    class Snapshot:
        def __init__(self, selected, root, *, profile):
            assert selected is sessions and root == data_root
            settings_calls.append(("snapshot", profile))

        def capture_bundle(self, owner_id, version_ids):
            assert owner_id == OWNER and version_ids == ["version-a", "version-b"]
            settings_calls.append(("bundle", list(version_ids)))
            declared = full_config()
            return {
                "snapshot": {
                    "schema_version": "support-corpus-snapshot-v1",
                    "owner_id": OWNER,
                    "version_ids": list(version_ids),
                    "fingerprint": declared["corpus"]["snapshot_fingerprint"],
                },
                "index_snapshot": declared["corpus"]["index_snapshot"],
            }

    def collector(settings_like, bundle, root, *, compose_system, citation_validation):
        assert settings_like is config and root == Path.cwd().resolve()
        assert set(bundle) == {"snapshot", "index_snapshot"}
        assert compose_system and citation_validation
        collector_calls.append(deepcopy(bundle))
        return full_config()

    monkeypatch.setattr(cli, "settings", fake_settings)
    monkeypatch.setattr(cli, "make_sessions", fake_sessions)
    monkeypatch.setattr(cli, "owner", fake_owner)
    # The production CLI may import these symbols lazily; expose the same
    # seam either way so the test remains a routing contract.
    monkeypatch.setattr(cli, "SupportIndexSnapshotService", Snapshot, raising=False)
    monkeypatch.setattr(cli, "collect_retrieval_experiment_config", collector, raising=False)
    for name in ("Bailian", "Library", "ResearchGraph", "experiment_config", "run_experiment"):
        monkeypatch.setattr(
            cli, name, lambda *args, _name=name, **kwargs: pytest.fail(f"legacy path: {_name}"), raising=False,
        )

    def invoke(*, version_ids=None, output=output, extra=None):
        ids = ["version-a", "version-b"] if version_ids is None else version_ids
        argv = [
            "support-agent", "support-runtime-config", "--username", "fixture-user",
            "--data-root", str(data_root), "--output", str(output),
        ]
        for version_id in ids:
            argv.extend(["--version-id", version_id])
        if extra:
            argv.extend(extra)
        monkeypatch.setattr(sys, "argv", argv)
        cli.main()

    return SimpleNamespace(
        invoke=invoke, output=output, data_root=data_root,
        settings_calls=settings_calls, collector_calls=collector_calls, config=config,
    )


def test_runtime_config_routes_current_bundle_and_writes_no_secret(runtime_command, capsys):
    runtime_command.invoke()
    assert runtime_command.settings_calls[:3] == ["settings", "sessions", "owner"]
    saved = json.loads(runtime_command.output.read_text(encoding="utf-8"))
    assert saved == full_config()
    assert runtime_command.config.dashscope_api_key == ""
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "configuration_validated"
    assert result["output"] == str(runtime_command.output)
    assert result["versions"] == 2


@pytest.mark.parametrize("version_ids", [["version-a", "version-a"], []])
def test_runtime_config_rejects_duplicate_or_empty_versions_before_settings(runtime_command, capsys, version_ids):
    with pytest.raises(SystemExit) as exc:
        runtime_command.invoke(version_ids=version_ids)
    assert exc.value.code == 2
    assert runtime_command.settings_calls == []
    assert not runtime_command.output.exists()
    assert capsys.readouterr().err.strip()


def test_runtime_config_rejects_existing_output_before_settings_or_database(runtime_command, capsys):
    runtime_command.output.write_bytes(b"operator-owned")
    with pytest.raises(SystemExit) as exc:
        runtime_command.invoke()
    assert exc.value.code == 2
    assert runtime_command.settings_calls == []
    assert runtime_command.output.read_bytes() == b"operator-owned"
    assert capsys.readouterr().err.strip()


def test_runtime_config_database_failure_is_safe_and_does_not_publish(runtime_command, monkeypatch, capsys):
    def unavailable(_):
        raise RuntimeError("private DSN and password must not be echoed")

    monkeypatch.setattr(cli, "make_sessions", unavailable)
    with pytest.raises(SystemExit) as exc:
        runtime_command.invoke()
    assert exc.value.code == 2 and not runtime_command.output.exists()
    error = capsys.readouterr().err
    assert "private DSN" not in error and "password" not in error and "Traceback" not in error


@pytest.mark.asyncio
async def test_execute_refuses_reviewed_fixture_until_new_support_executor_is_connected(monkeypatch, tmp_path):
    from techresearch.cli import support_evaluate

    dataset = tmp_path / "reviewed-fixture.jsonl"
    case = {
        "id": "fixture-reviewed", "family": "fixture-family", "split": "dev",
        "category": "doc_qa", "question": "fixture question",
        "required_points": ["fixture point"], "reference_sources": ["fixture-source"],
        "expected_chunk_ids": ["fixture-chunk"], "candidate_generated": True,
        "human_reviewed": True, "reviewer": "fixture-reviewer",
        "reviewed_at": "2026-01-01T00:00:00Z",
    }
    dataset.write_text(json.dumps(case, ensure_ascii=False) + "\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(cli, "settings", lambda: calls.append("settings"), raising=False)
    args = SimpleNamespace(
        dataset=dataset, split="dev", freeze=None, actual=None, allow_unreviewed=False,
        execute=True, username="fixture-user", scheme="all", ablation="none",
        output=str(tmp_path / "result.json"), case_id=None,
    )
    with pytest.raises(ValueError, match="尚未接通"):
        await support_evaluate(args)
    assert calls == []


@pytest.mark.asyncio
async def test_execute_rejects_existing_output_before_settings_dataset_or_provider(monkeypatch, tmp_path):
    from techresearch.cli import support_evaluate

    output = tmp_path / "operator-result.json"
    output.write_bytes(b"preserve")
    calls = []
    monkeypatch.setattr(cli, "settings", lambda: calls.append("settings"), raising=False)
    args = SimpleNamespace(
        dataset=tmp_path / "missing-dataset.jsonl", split="dev", freeze=None,
        actual=tmp_path / "actual.json", allow_unreviewed=False, execute=True,
        username="fixture-user", scheme="all", ablation="none", output=str(output), case_id=None,
        data_root=tmp_path / "data",
    )
    with pytest.raises(ValueError, match="输出目标已存在"):
        await support_evaluate(args)
    assert calls == [] and output.read_bytes() == b"preserve"
