"""L5d3: collect runtime v2 without a provider or access to a model key.

All database, saved-source and tokenizer values are explicit component fixtures.
Only root executes these tests; this file never requires an external resource.
"""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from techresearch import cli
from techresearch.support import tokenization
from techresearch.support.experiment_config import validate_retrieval_experiment_config
from techresearch.support.experiment_config_v2 import validate_runtime_experiment_config
from techresearch.support.index_snapshot import build_index_snapshot

from .experiment_config_fixture import LEXICAL, PROFILE, full_config
from .test_s6_experiment_config_v2 import runtime_config

OWNER = "fixture-runtime-owner"
VERSION_IDS = ["version-a", "version-b"]
TOKENIZER = {
    "tokenizer_id": "qwen3-sizing-estimate-fixture",
    "counting_method": "fixture-tokenizer-count",
}


def base_config():
    value = full_config()
    indexed = build_index_snapshot(
        OWNER, VERSION_IDS, "a" * 64, PROFILE, LEXICAL,
        [{"version_id": version_id, "chunks": [
            {"chunk_id": version_id + "-chunk", "ordinal": 0,
             "embedding_text": "Fixture document", "embedding": [0.25] * 1024,
             "terms": "'fixture':1 'document':2"},
        ]} for version_id in VERSION_IDS],
    )
    value["owner_id"] = OWNER
    value["corpus"] = {"snapshot_fingerprint": "a" * 64, "index_snapshot": indexed}
    runtime = runtime_config()
    for role in ("chat", "embedding", "rerank"):
        value["models"][role]["endpoint_sha256"] = sha256(
            runtime["models"][role + "_endpoint"].encode("utf-8")
        ).hexdigest()
    value["prompts"] = deepcopy(runtime["prompts"])
    return value


@pytest.fixture
def runtime_v2_command(tmp_path, monkeypatch):
    output = tmp_path / "runtime-v2.json"
    data_root = tmp_path / "support-data"
    data_root.mkdir()
    calls, collector_calls, snapshot_calls, base_collector_calls = [], [], [], []
    engine = SimpleNamespace(disposed=0)

    def dispose():
        engine.disposed += 1

    engine.dispose = dispose
    sessions = SimpleNamespace(kw={"bind": engine})

    class Config:
        chat_model = "fixture-chat"
        embedding_model = "fixture-embedding"
        embedding_dimensions = 1024
        model_base_url = "https://fixture.invalid/v1"
        rerank_model = "fixture-rerank"
        rerank_url = "https://fixture.invalid/rerank"

        @property
        def dashscope_api_key(self):
            pytest.fail("runtime metadata collection must not access the model key")

    config = Config()

    def fake_settings():
        calls.append("settings")
        return config

    def fake_sessions(selected):
        assert selected is config
        calls.append("sessions")
        return sessions

    def fake_owner(selected, username):
        assert selected is sessions and username == "fixture-user"
        calls.append("owner")
        return OWNER

    class Snapshot:
        def __init__(self, selected, root, *, profile):
            assert selected is sessions and root == data_root
            assert profile == {"model": "fixture-embedding", "dimensions": 1024,
                               "profile_version": "bailian-v1"}

        def capture_bundle(self, owner_id, version_ids):
            assert owner_id == OWNER and version_ids == VERSION_IDS
            snapshot_calls.append((owner_id, list(version_ids)))
            return {
                "snapshot": {"owner_id": OWNER, "version_ids": list(VERSION_IDS),
                             "fingerprint": "a" * 64},
                "index_snapshot": base_config()["corpus"]["index_snapshot"],
            }

    def base_collector(settings, bundle, source_root, *, compose_system, citation_validation):
        assert settings is config and Path(source_root).resolve() == Path.cwd().resolve()
        assert set(bundle) == {"snapshot", "index_snapshot"}
        assert bundle["snapshot"]["owner_id"] == OWNER
        assert bundle["index_snapshot"] == base_config()["corpus"]["index_snapshot"]
        assert compose_system and citation_validation
        base_collector_calls.append({"bundle": deepcopy(bundle), "compose_system": compose_system,
                                     "citation_validation": citation_validation})
        return base_config()

    def collector(settings, source_root, citation_validation, tokenizer_metadata, *, owner_id):
        assert settings is config and Path(source_root).resolve() == Path.cwd().resolve()
        assert type(citation_validation) is str and citation_validation.strip()
        assert tokenizer_metadata == TOKENIZER
        assert owner_id == OWNER
        collector_calls.append({"source_root": Path(source_root),
                                "citation_validation": citation_validation,
                                "tokenizer_metadata": deepcopy(tokenizer_metadata)})
        return runtime_config()

    def load_counter(cls, path):
        assert Path(path) == tokenization.DEFAULT_RESOURCE_DIR
        calls.append("tokenizer")
        return SimpleNamespace(**TOKENIZER)

    def forbidden(*args, **kwargs):
        pytest.fail("runtime v2 collection reached a provider or the old research path")

    monkeypatch.setattr(cli, "settings", fake_settings)
    monkeypatch.setattr(cli, "make_sessions", fake_sessions)
    monkeypatch.setattr(cli, "owner", fake_owner)
    monkeypatch.setattr(cli, "SupportIndexSnapshotService", Snapshot, raising=False)
    monkeypatch.setattr(cli, "collect_runtime_experiment_config", collector, raising=False)
    monkeypatch.setattr(cli, "collect_retrieval_experiment_config", base_collector, raising=False)
    monkeypatch.setattr(tokenization.QwenSizingCounter, "from_directory", classmethod(load_counter))
    for name in ("Bailian", "Library", "ResearchGraph", "experiment_config", "run_experiment"):
        monkeypatch.setattr(cli, name, forbidden, raising=False)

    def invoke(*, version_ids=None, output_path=output):
        ids = VERSION_IDS if version_ids is None else version_ids
        argv = ["support-agent", "support-runtime-config-v2", "--username", "fixture-user",
                "--data-root", str(data_root), "--output", str(output_path)]
        for version_id in ids:
            argv.extend(["--version-id", version_id])
        monkeypatch.setattr(sys, "argv", argv)
        cli.main()

    return SimpleNamespace(invoke=invoke, output=output, calls=calls, engine=engine,
                           collector_calls=collector_calls, snapshot_calls=snapshot_calls,
                           base_collector_calls=base_collector_calls)


def test_runtime_v2_cli_routes_current_sources_tokenizer_and_runtime_metadata(runtime_v2_command, capsys):
    runtime_v2_command.invoke()
    saved = json.loads(runtime_v2_command.output.read_text(encoding="utf-8"))
    assert set(saved) == {"schema_version", "base_config", "runtime"}
    assert saved["schema_version"] == "support-retrieval-experiment-config-v2"
    assert validate_retrieval_experiment_config(saved["base_config"]) == base_config()
    assert validate_runtime_experiment_config(saved["runtime"]) == runtime_config()
    assert saved["base_config"]["owner_id"] == saved["runtime"]["owner_id"] == OWNER
    assert saved["runtime"]["answer_method"] == "stream_text"
    assert "dashscope_api_key" not in json.dumps(saved, ensure_ascii=False)
    assert runtime_v2_command.calls[:3] == ["settings", "sessions", "owner"]
    assert runtime_v2_command.snapshot_calls == [(OWNER, VERSION_IDS)]
    assert len(runtime_v2_command.collector_calls) == 1
    assert len(runtime_v2_command.base_collector_calls) == 1
    assert (runtime_v2_command.base_collector_calls[0]["citation_validation"]
            == runtime_v2_command.collector_calls[0]["citation_validation"])
    assert runtime_v2_command.engine.disposed == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "configuration_validated"
    assert result["output"] == str(runtime_v2_command.output) and result["versions"] == 2


@pytest.mark.parametrize("version_ids", [["version-a", "version-a"], [""], []])
def test_runtime_v2_cli_rejects_invalid_versions_before_external_dependencies(
    runtime_v2_command, capsys, version_ids,
):
    with pytest.raises(SystemExit) as raised:
        runtime_v2_command.invoke(version_ids=version_ids)
    assert raised.value.code == 2 and runtime_v2_command.calls == []
    assert runtime_v2_command.snapshot_calls == [] and runtime_v2_command.collector_calls == []
    assert not runtime_v2_command.output.exists()
    assert "Traceback" not in capsys.readouterr().err


def test_runtime_v2_cli_preserves_existing_output_before_settings_or_database(runtime_v2_command, capsys):
    runtime_v2_command.output.write_bytes(b"operator-owned metadata")
    with pytest.raises(SystemExit) as raised:
        runtime_v2_command.invoke()
    assert raised.value.code == 2 and runtime_v2_command.calls == []
    assert runtime_v2_command.output.read_bytes() == b"operator-owned metadata"
    assert "Traceback" not in capsys.readouterr().err


def test_runtime_v2_cli_reports_database_failure_safely_without_publishing(
    runtime_v2_command, monkeypatch, capsys,
):
    def unavailable(config):
        raise RuntimeError("private DSN and Authorization secret must not be echoed")

    monkeypatch.setattr(cli, "make_sessions", unavailable)
    with pytest.raises(SystemExit) as raised:
        runtime_v2_command.invoke()
    assert raised.value.code == 2 and not runtime_v2_command.output.exists()
    assert runtime_v2_command.calls == ["settings"]
    assert runtime_v2_command.snapshot_calls == [] and runtime_v2_command.collector_calls == []
    error = capsys.readouterr().err
    assert error.strip() and "private DSN" not in error and "Authorization" not in error
    assert "Traceback" not in error


def test_runtime_v2_cli_releases_engine_when_snapshot_verification_fails(
    runtime_v2_command, monkeypatch, capsys,
):
    class UnavailableSnapshot:
        def __init__(self, *args, **kwargs):
            pass

        def capture_bundle(self, *args, **kwargs):
            raise RuntimeError("private corpus storage location")

    monkeypatch.setattr(cli, "SupportIndexSnapshotService", UnavailableSnapshot)
    with pytest.raises(SystemExit) as raised:
        runtime_v2_command.invoke()
    assert raised.value.code == 2 and not runtime_v2_command.output.exists()
    assert runtime_v2_command.engine.disposed == 1
    assert runtime_v2_command.collector_calls == []
    error = capsys.readouterr().err
    assert "private corpus" not in error and "Traceback" not in error


def test_runtime_v2_cli_cannot_publish_runtime_and_base_with_different_owners(
    runtime_v2_command, monkeypatch, capsys,
):
    def mismatched_collector(*args, **kwargs):
        value = runtime_config()
        value["owner_id"] = "different-owner"
        return value

    monkeypatch.setattr(cli, "collect_runtime_experiment_config", mismatched_collector)
    with pytest.raises(SystemExit) as raised:
        runtime_v2_command.invoke()
    assert raised.value.code == 2 and not runtime_v2_command.output.exists()
    assert runtime_v2_command.engine.disposed == 1
    assert "Traceback" not in capsys.readouterr().err
